"""Native canvas transport. Coordinates are content-relative macOS points, top-left.

Only discover_native_target(ios=<bundle id>) launches a target, explicitly requested
by its caller. Importing, compiling and self-testing never create GUI windows.
Source matches are conservative: ambiguous labels remain unresolved.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import sys
import tempfile
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse, urlunparse
from urllib.request import urlopen

TOOL = Path(__file__).resolve().parent
SIMULATOR_OWNERS = frozenset({"simulator", "device hub", "devicehub"})


def is_simulator_owner(owner_name: str) -> bool:
    return owner_name.casefold() in SIMULATOR_OWNERS


class NativeBridgeError(RuntimeError):
    pass


def _run(args: list[str], *, timeout: float = 30) -> str:
    try:
        return subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=timeout
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise NativeBridgeError(f"{args[0]} failed: {detail}") from exc


def ensure_canvas_glass_binary() -> Path:
    source = (TOOL.parent / "agent-glass" / "app_glass.swift").resolve()
    # Swift #filePath anchors sibling assets to this exact checkout.
    digest = hashlib.sha256(
        str(source).encode("utf-8") + b"\0" + source.read_bytes()
    ).hexdigest()[:12]
    cache = Path.home() / ".agent-do/cache/design"
    cache.mkdir(parents=True, exist_ok=True)
    binary = cache / f"canvas-glass-{digest}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    fd, name = tempfile.mkstemp(prefix=".canvas-glass-", dir=cache)
    os.close(fd)
    temporary = Path(name)
    try:
        if sys.stderr.isatty():
            print("Compiling native Glass companion...", file=sys.stderr, flush=True)
        _run(["xcrun", "swiftc", "-O", str(source), "-o", str(temporary)], timeout=180)
        temporary.chmod(0o755)
        temporary.replace(binary)
    finally:
        temporary.unlink(missing_ok=True)
    return binary


@dataclass(frozen=True)
class NativeTarget:
    window_id: int
    pid: int
    owner_name: str
    title: str
    bounds: dict[str, float]
    udid: str | None = None
    name: str | None = None
    runtime: str | None = None
    metro_url: str | None = None
    screen_bounds: dict[str, float] | None = None

    def arguments(self) -> list[str]:
        return ["--pid", str(self.pid), "--window-id", str(self.window_id)]


def discover_native_target(
    *,
    ios: bool | str = False,
    app: str | int | None = None,
    window_id: int | None = None,
    metro_url: str | None = None,
) -> NativeTarget:
    if ios and app is not None:
        raise NativeBridgeError("Choose ios or app, not both")
    args = [str(ensure_canvas_glass_binary()), "--list-windows"]
    if app is not None:
        args += ["--pid" if str(app).isdigit() else "--app", str(app)]
    windows = json.loads(_run(args))
    if ios:
        windows = [w for w in windows if is_simulator_owner(w.get("owner_name", ""))]
    if window_id is not None:
        windows = [w for w in windows if w["window_id"] == window_id]
    device: dict[str, Any] = {}
    if ios or (
        app is not None
        and len(windows) == 1
        and is_simulator_owner(windows[0].get("owner_name", ""))
    ):
        try:
            data = json.loads(
                _run(["xcrun", "simctl", "list", "devices", "booted", "-j"])
            )
        except (NativeBridgeError, json.JSONDecodeError):
            if ios:
                raise
            data = {"devices": {}}
        devices = [
            dict(d, runtime=runtime)
            for runtime, rows in data["devices"].items()
            for d in rows
            if d.get("state") == "Booted"
        ]
        pairs = [
            (w, d)
            for w in windows
            for d in devices
            if d["name"].casefold() in w["title"].casefold()
        ]
        if len(pairs) == 1:
            windows, device = [pairs[0][0]], pairs[0][1]
        elif len(devices) == 1 and len(windows) == 1:
            device = devices[0]
        elif ios:
            raise NativeBridgeError(
                "No unambiguous booted Simulator/window pair; specify window_id"
            )
    if len(windows) != 1:
        raise NativeBridgeError(
            f"Expected one target window, found {len(windows)}; specify window_id"
        )
    if isinstance(ios, str) and ios:
        _run(["xcrun", "simctl", "launch", device["udid"], ios])
    return NativeTarget(
        **windows[0],
        udid=device.get("udid"),
        name=device.get("name"),
        runtime=device.get("runtime"),
        metro_url=metro_url,
    )


def png_dimensions(path: Path) -> tuple[int, int]:
    with path.open("rb") as stream:
        header = stream.read(24)
    if (
        len(header) != 24
        or header[:8] != b"\x89PNG\r\n\x1a\n"
        or header[8:16] != b"\x00\x00\x00\rIHDR"
    ):
        raise NativeBridgeError("Capture is not a PNG with an IHDR header")
    width, height = struct.unpack(">II", header[16:24])
    if not width or not height:
        raise NativeBridgeError("PNG has empty dimensions")
    return width, height


def capture_target_screenshot(target: NativeTarget, out_path: Path) -> dict[str, Any]:
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if target.udid:
        _run(["xcrun", "simctl", "io", target.udid, "screenshot", str(out_path)])
        hierarchy = json.loads(
            _run([str(ensure_canvas_glass_binary()), "--dump-ax", *target.arguments()])
        )
        logical_width = hierarchy["content_bounds"]["width"]
    else:
        _run(["screencapture", "-l", str(target.window_id), "-x", "-o", str(out_path)])
        logical_width = target.bounds["width"]
    width, height = png_dimensions(out_path)
    if logical_width <= 0:
        raise NativeBridgeError("Target has no measurable content viewport")
    return {
        "path": str(out_path),
        "pixel_width": width,
        "pixel_height": height,
        "scale": width / logical_width,
    }


def normalize_box(frame: dict[str, float], bounds: dict[str, float]) -> list[int]:
    """frame is already relative to content origin; bounds supplies its dimensions."""
    w, h = bounds["width"], bounds["height"]
    values = [frame[k] for k in ("x", "y", "width", "height")] + [w, h]
    if not all(math.isfinite(v) for v in values) or min(w, h) <= 0:
        raise NativeBridgeError("Invalid viewport geometry")
    x, y, fw, fh = values[:4]
    if min(fw, fh) < 0:
        raise NativeBridgeError("Negative frame size")
    return [
        round(max(0, min(1000, v)))
        for v in (y / h * 1000, x / w * 1000, (y + fh) / h * 1000, (x + fw) / w * 1000)
    ]


def hit_test_element(elements: list[dict], x: float, y: float) -> dict | None:
    hits = [
        e
        for e in elements
        if (f := e.get("frame"))
        and f["width"] > 0
        and f["height"] > 0
        and f["x"] <= x <= f["x"] + f["width"]
        and f["y"] <= y <= f["y"] + f["height"]
    ]
    return min(
        hits, key=lambda e: e["frame"]["width"] * e["frame"]["height"], default=None
    )


def hit_test_marquee(elements: list[dict], rect: dict[str, float]) -> list[dict]:
    x, y, w, h = (rect[k] for k in ("x", "y", "width", "height"))
    left, right = sorted((x, x + w))
    top, bottom = sorted((y, y + h))
    return [
        e
        for e in elements
        if (f := e.get("frame"))
        and f["width"] > 0
        and f["height"] > 0
        and min(right, f["x"] + f["width"]) > max(left, f["x"])
        and min(bottom, f["y"] + f["height"]) > max(top, f["y"])
    ]


_BASE64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _vlq(segment: str) -> list[int]:
    result, value, shift = [], 0, 0
    for char in segment:
        digit = _BASE64.index(char)
        value |= (digit & 31) << shift
        if digit & 32:
            shift += 5
            if shift > 35:
                raise ValueError("SourceMap VLQ exceeds 32 bits")
        else:
            result.append(-(value >> 1) if value & 1 else value >> 1)
            value, shift = 0, 0
    if shift:
        raise ValueError("Truncated SourceMap VLQ")
    return result


class SourceMap:
    """V3 basic and indexed maps; input lines are one-based, columns zero-based."""

    def __init__(self, data: dict[str, Any]):
        if data.get("version") != 3:
            raise ValueError("Expected V3 SourceMap")
        self.data = data
        self.sections = [
            (s["offset"], SourceMap(s["map"])) for s in data.get("sections", [])
        ]
        self.lines: list[list[tuple[int, dict | None]]] = []
        source = original_line = original_column = name = 0
        for line in data.get("mappings", "").split(";"):
            generated = 0
            rows = []
            for segment in filter(None, line.split(",")):
                fields = _vlq(segment)
                if len(fields) not in (1, 4, 5):
                    raise ValueError("Invalid SourceMap segment")
                generated += fields[0]
                location = None
                if len(fields) >= 4:
                    source += fields[1]
                    original_line += fields[2]
                    original_column += fields[3]
                    if source < 0 or original_line < 0 or original_column < 0:
                        raise ValueError("Negative SourceMap position")
                    source_file = data["sources"][source]
                    root = data.get("sourceRoot", "")
                    location = {
                        "source_file": root.rstrip("/") + "/" + source_file
                        if root
                        else source_file,
                        "source_line": original_line + 1,
                        "source_column": original_column,
                        "component_name": None,
                    }
                    if len(fields) == 5:
                        name += fields[4]
                        if name < 0:
                            raise ValueError("Negative SourceMap name index")
                        location["component_name"] = data["names"][name]
                rows.append((generated, location))
            self.lines.append(rows)

    def resolve(self, line: int, column: int = 0) -> dict | None:
        if line < 1 or column < 0:
            return None
        if self.sections:
            candidates = [
                (o, m)
                for o, m in self.sections
                if (o["line"], o["column"]) <= (line - 1, column)
            ]
            if not candidates:
                return None
            offset, child = candidates[-1]
            return child.resolve(
                line - offset["line"],
                column - offset["column"] if line - 1 == offset["line"] else column,
            )
        if line > len(self.lines):
            return None
        candidates = [loc for col, loc in self.lines[line - 1] if col <= column]
        return candidates[-1] if candidates else None


class MetroInspectorClient:
    def __init__(
        self,
        metro_url: str = "http://localhost:8081",
        *,
        project_root: Path | None = None,
        timeout: float = 2,
    ):
        self.url = metro_url.rstrip("/")
        self.project_root = Path(project_root).resolve() if project_root else None
        self.timeout = timeout
        self.maps: dict[str, SourceMap] = {}
        self.index: dict[tuple[str, str], list[dict]] = {}
        self.diagnostics: list[str] = []

    def _fetch(self, url: str) -> bytes:
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("Metro requests require HTTP(S)")
        try:
            with urlopen(url, timeout=self.timeout) as response:
                data = response.read(32 * 1024 * 1024 + 1)
        except HTTPError as exc:
            exc.close()
            raise
        if len(data) > 32 * 1024 * 1024:
            raise ValueError("Metro response exceeds 32 MiB")
        return data

    def probe(self) -> dict[str, Any]:
        try:
            running = (
                self._fetch(self.url + "/status").decode().strip()
                == "packager-status:running"
            )
            targets = json.loads(self._fetch(self.url + "/json")) if running else []
            if not isinstance(targets, list):
                raise ValueError("Metro /json must return an array")
            return {"running": running, "targets": targets}
        except (OSError, URLError, ValueError) as exc:
            self.diagnostics.append(f"Metro unavailable: {exc}")
            return {"running": False, "targets": []}

    def load_source_map(self, bundle_url: str) -> SourceMap | None:
        parsed = urlparse(urljoin(self.url + "/", bundle_url))
        map_url = urlunparse(
            parsed._replace(path=re.sub(r"\.(bundle|js)$", ".map", parsed.path))
        )
        try:
            source_map = SourceMap(json.loads(self._fetch(map_url)))
            self.maps[bundle_url] = source_map
            self._index_map(source_map)
            return source_map
        except (OSError, ValueError, KeyError, IndexError) as exc:
            self.diagnostics.append(f"SourceMap unavailable for {bundle_url}: {exc}")
            return None

    def _relative_source(self, name: str) -> str | None:
        if not self.project_root:
            return None
        path = unquote(name).removeprefix("file://").removeprefix("webpack:///")
        candidate = Path(path)
        candidate = (self.project_root / candidate).resolve()
        try:
            return str(candidate.relative_to(self.project_root))
        except ValueError:
            return None

    def _index_map(self, source_map: SourceMap) -> None:
        for _, child in source_map.sections:
            self._index_map(child)
        data = source_map.data
        for name, content in zip(
            data.get("sources", []), data.get("sourcesContent", [])
        ):
            root = data.get("sourceRoot", "")
            relative = self._relative_source(
                root.rstrip("/") + "/" + name if root else name
            )
            if relative and isinstance(content, str):
                # Current workspace contents outrank a stale bundle's embedded source.
                path = self.project_root / relative
                self._index_source(
                    relative, path.read_text() if path.is_file() else content
                )

    def _index_source(self, relative: str, content: str) -> None:
        component = None
        declaration = re.compile(r"\b(?:function|class|const|let|struct)\s+([A-Z]\w*)")
        identifiers = re.compile(
            r"""(?:testID|accessibilityIdentifier)\s*(?:=\s*\{?\s*|\(\s*)["']([^"']+)["']"""
        )
        text = re.compile(
            r""">([^<>{}\n]+)<|\b(?:Text|Button|Label)\(\s*["']([^"']+)["']|(?:accessibilityLabel|label|title)\s*[=:]\s*["']([^"']+)["']"""
        )
        for line, value in enumerate(content.splitlines(), 1):
            if match := declaration.search(value):
                component = match[1]
            location = {
                "source_file": relative,
                "source_line": line,
                "component_name": component,
            }
            keys = [("identifier", m[1]) for m in identifiers.finditer(value)]
            keys += [
                ("text", next(x for x in m.groups() if x).strip())
                for m in text.finditer(value)
            ]
            if match := declaration.search(value):
                keys.append(("component", match[1]))
            for key in keys:
                bucket = self.index.setdefault(key, [])
                if location not in bucket:
                    bucket.append(location)

    def index_workspace(self) -> None:
        if not self.project_root:
            return
        for folder in ("app", "src", "components", "screens"):
            for path in sorted((self.project_root / folder).rglob("*")):
                if (
                    path.suffix not in (".tsx", ".jsx", ".swift")
                    or not path.is_file()
                    or not path.resolve().is_relative_to(self.project_root)
                    or "node_modules" in path.parts
                ):
                    continue
                self._index_source(
                    str(path.relative_to(self.project_root)),
                    path.read_text(errors="replace"),
                )
        for folder in (".expo", "build"):
            for path in sorted((self.project_root / folder).rglob("*.map"))[:100]:
                if (
                    path.stat().st_size > 32 * 1024 * 1024
                    or not path.resolve().is_relative_to(self.project_root)
                ):
                    continue
                try:
                    source_map = SourceMap(json.loads(path.read_text()))
                    self.maps[str(path)] = source_map
                    self._index_map(source_map)
                except (OSError, ValueError, KeyError, IndexError) as exc:
                    self.diagnostics.append(
                        f"Invalid cached SourceMap {path.name}: {exc}"
                    )

    def resolve_element(self, element: dict) -> dict:
        if element.get("bundle_url") in self.maps and element.get("generated_line"):
            result = self.maps[element["bundle_url"]].resolve(
                element["generated_line"], element.get("generated_column", 0)
            )
            if result and (relative := self._relative_source(result["source_file"])):
                return dict(result, source_file=relative, source_resolution="sourcemap")
        for kind, value in [
            ("identifier", element.get("identifier")),
            ("text", element.get("label")),
            ("text", element.get("title")),
            ("text", element.get("value")),
        ]:
            if not value:
                continue
            candidates = self.index.get((kind, str(value).strip()), [])
            if len(candidates) == 1:
                return dict(candidates[0], source_resolution=kind)
            if len(candidates) > 1:
                return {
                    "source_resolution": "ambiguous",
                    "source_candidates": candidates,
                }
        return {"source_resolution": "unresolved"}


def inspect_native_hierarchy(
    target: NativeTarget,
    *,
    project_root: Path | None = None,
    metro_url: str | None = "http://localhost:8081",
) -> dict[str, Any]:
    result = json.loads(
        _run([str(ensure_canvas_glass_binary()), "--dump-ax", *target.arguments()])
    )
    bounds = result["content_bounds"]
    # AX permission and target selection errors are never hidden by another device's tree.
    # agent-ios tree currently selects the first booted device, so it is not a safe fallback.
    client = MetroInspectorClient(
        target.metro_url or metro_url or "http://localhost:8081",
        project_root=project_root,
    )
    if metro_url is not None or target.metro_url:
        metro = client.probe()
        for entry in metro["targets"]:
            bundle = entry.get("bundleUrl") or entry.get("url")
            if bundle and urlparse(bundle).path.endswith((".bundle", ".js")):
                client.load_source_map(bundle)
    else:
        metro = {"running": False, "targets": []}
    client.index_workspace()
    for element in result["elements"]:
        element["box_2d"] = normalize_box(element["frame"], bounds)
        element.update(client.resolve_element(element))
    result.update(metro=metro, diagnostics=client.diagnostics)
    return result


class GlassHudProcess:
    """Explicit GUI lifecycle; receive() is bounded and close() reaps the child."""

    def __init__(self, target: NativeTarget):
        self.target = target
        self.process: subprocess.Popen | None = None
        self._buffer = b""

    def __enter__(self) -> GlassHudProcess:
        if self.process is not None:
            raise NativeBridgeError("HUD context is already entered")
        self._buffer = b""
        self.process = subprocess.Popen(
            [str(ensure_canvas_glass_binary()), "--hud", *self.target.arguments()],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=0,
        )
        return self

    def send(self, command: dict[str, Any]) -> None:
        if not self.process or self.process.poll() is not None:
            raise NativeBridgeError("HUD is not running")
        assert self.process.stdin
        payload = memoryview((json.dumps(command, allow_nan=False) + "\n").encode())
        if len(payload) > 16 * 1024 * 1024:
            raise NativeBridgeError("HUD command exceeds 16 MiB")
        while payload:
            written = self.process.stdin.write(payload)
            if not written:
                raise NativeBridgeError("HUD input closed")
            payload = payload[written:]
        self.process.stdin.flush()

    def receive(self, timeout: float = 1) -> dict | None:
        if not self.process or not self.process.stdout:
            raise NativeBridgeError("HUD is not running")
        if b"\n" not in self._buffer:
            if not select.select([self.process.stdout], [], [], timeout)[0]:
                return None
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data:
                raise NativeBridgeError("HUD output closed")
            self._buffer += data
            if len(self._buffer) > 16 * 1024 * 1024:
                raise NativeBridgeError("HUD event exceeds 16 MiB")
        if b"\n" not in self._buffer:
            return None
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line)

    def close(self) -> None:
        if not self.process:
            return
        try:
            if self.process.poll() is None:
                try:
                    self.send({"type": "quit"})
                    self.process.wait(timeout=3)
                except (BrokenPipeError, NativeBridgeError, subprocess.TimeoutExpired):
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait()
        finally:
            for pipe in (self.process.stdin, self.process.stdout):
                if pipe:
                    pipe.close()
            self.process = None

    def __exit__(self, *_: Any) -> None:
        self.close()

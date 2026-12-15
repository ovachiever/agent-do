"""Shadow-DOM live design canvas HUD, React 18/19 V3 SourceMap bridge, and token-snapped CSS drags."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable
from urllib.parse import unquote, urlparse
import uuid

from design_browser import DesignError
from design_spec import parse_design_md

TOOL = Path(__file__).resolve().parent
ROOT = TOOL.parent.parent
AGENT_BROWSE_BIN = ROOT / "tools" / "agent-browse" / "agent-browse"
OVERLAY_JS_PATH = TOOL / "inspect-overlay.js"
BINDING_NAME = "__agentDoCanvasEmit"
DEFAULT_SESSION = "design-canvas"
TEST_PATCHER_ENV = "AGENT_DO_CANVAS_TEST_PATCHER"
# Provider keys hydrated from `agent-do creds` for live edits. OPENAI_API_KEY is
# deliberately absent: it is never exported implicitly (see tests/test_creds.py).
LIVE_EDIT_CRED_KEYS = ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY")
SOURCE_EXTENSIONS = (".tsx", ".ts", ".jsx", ".js", ".vue", ".svelte", ".astro")
SOURCE_SCAN_DIRS = ("src", "app", "components", "pages", "lib")
SKIPPED_SOURCE_DIRS = {
    "node_modules",
    ".next",
    "dist",
    "build",
    ".git",
    ".turbo",
    ".svelte-kit",
    ".nuxt",
    ".output",
    "coverage",
}
LIVE_EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "search": {"type": "string"},
                    "replace": {"type": "string"},
                },
                "required": ["search", "replace"],
                "additionalProperties": False,
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["edits", "summary"],
    "additionalProperties": False,
}
LIVE_EDIT_SYSTEM_PROMPT = (
    "You are a precise front-end source editor wired to a live design canvas. "
    "The designer just acted on a rendered element; change the source file so the "
    "running app reflects that intent after hot reload. Return JSON only: "
    '{"edits": [{"search": "...", "replace": "..."}], "summary": "..."}. '
    "Every `search` must be copied verbatim from the file (exact whitespace, at least "
    "one full line, long enough to be unique near the target line). Keep edits minimal: "
    "touch only the element described, preserve formatting and imports, and prefer the "
    "project's DESIGN.md tokens (CSS custom properties or their Tailwind classes) over "
    "raw values. `summary` is one short plain sentence describing the change."
)


def _kebab(value: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", str(value).strip())
    return re.sub(r"[^a-zA-Z0-9-]+", "-", s).strip("-").lower()


def _flatten_token_tree(
    prefix: str,
    node: Any,
    out_tokens: dict[str, str],
) -> None:
    if not isinstance(node, dict):
        return
    if "$value" in node or (
        "value" in node
        and isinstance(node.get("value"), (str, int, float))
        and len(node) <= 4
    ):
        raw_val = str(node.get("$value", node.get("value"))).strip()
        if prefix:
            out_tokens[f"--{prefix}"] = raw_val
        return
    for raw_key, child in node.items():
        key_str = str(raw_key).strip()
        if key_str.startswith("$"):
            continue
        if key_str.startswith("--") and isinstance(child, (str, int, float)):
            out_tokens[key_str] = str(child).strip()
            continue
        kebab_key = _kebab(key_str)
        next_prefix = f"{prefix}-{kebab_key}" if prefix else kebab_key
        if isinstance(child, (str, int, float)) and not isinstance(child, bool):
            out_tokens[f"--{next_prefix}"] = str(child).strip()
        elif isinstance(child, dict):
            _flatten_token_tree(next_prefix, child, out_tokens)


def _extract_css_custom_properties(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for match in re.finditer(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;\n}]+)", text):
        prop = match.group(1).strip()
        val = match.group(2).strip()
        if prop and val:
            found[prop] = val
    return found


def _discover_proto_routes(
    target_url: str, project_root: Path, yaml_docs: list[dict[str, Any]]
) -> list[str]:
    routes: set[str] = set()
    parsed = urlparse(target_url)
    path = parsed.path or "/"
    proto_match = re.match(r"^(.*?/proto-)(\d+)(/.*)?$", path)
    if proto_match:
        prefix, idx_str, suffix = (
            proto_match.group(1),
            proto_match.group(2),
            proto_match.group(3) or "",
        )
        upper = max(3, int(idx_str))
        for i in range(1, upper + 1):
            routes.add(f"{prefix}{i}{suffix}")

    for doc in yaml_docs:
        for key in ("proto_routes", "protoRoutes", "prototypes", "routes"):
            raw = doc.get(key)
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, str) and "/proto-" in item:
                        routes.add(item if item.startswith("/") else f"/{item}")
                    elif isinstance(item, dict) and isinstance(item.get("route"), str):
                        r = item["route"]
                        routes.add(r if r.startswith("/") else f"/{r}")

    for rel_base in (
        "app",
        "src/app",
        "pages",
        "src/pages",
        "src/routes",
        ".design/protos",
    ):
        base_dir = project_root / rel_base
        if not base_dir.is_dir():
            continue
        for entry in base_dir.iterdir():
            if re.match(r"^proto-\d+(?:\.[a-z0-9]+)?$", entry.name):
                slug = entry.name.split(".", 1)[0]
                routes.add(f"/{slug}")

    def _sort_key(route: str) -> tuple[int, str]:
        m = re.search(r"/proto-(\d+)", route)
        return (int(m.group(1)) if m else 999, route)

    return sorted(routes, key=_sort_key)


def load_design_context(
    design_arg: Path | None, target_url: str, *, cwd: Path | None = None
) -> dict[str, Any]:
    """Load DESIGN.md tokens, Code-Connect primitives, and /proto-* routes."""
    work_dir = (cwd or Path.cwd()).resolve()
    if design_arg is not None:
        design_path = (
            design_arg if design_arg.is_absolute() else (work_dir / design_arg)
        )
        if not design_path.is_file():
            raise DesignError(f"DESIGN.md not found at {design_path}")
        project_root = design_path.resolve().parent
    else:
        candidate = work_dir / "DESIGN.md"
        design_path = candidate if candidate.is_file() else None
        project_root = work_dir

    tokens: dict[str, str] = {}
    primitives: dict[str, Any] = {}
    yaml_docs: list[dict[str, Any]] = []

    for candidate_css in (
        project_root / ".design" / "tokens.css",
        project_root / "tokens.css",
    ):
        if candidate_css.is_file():
            tokens.update(
                _extract_css_custom_properties(
                    candidate_css.read_text(encoding="utf-8")
                )
            )

    if design_path is not None and design_path.is_file():
        raw_md = design_path.read_text(encoding="utf-8")
        tokens.update(_extract_css_custom_properties(raw_md))
        parsed_spec = parse_design_md(raw_md, source=design_path, strict_yaml=True)
        doc = parsed_spec["tokens"]
        if isinstance(doc, dict) and doc:
            yaml_docs.append(doc)
            category_prefixes = {
                "spacing": "space",
                "space": "space",
                "colors": "color",
                "color": "color",
                "rounded": "radius",
                "radius": "radius",
                "radii": "radius",
                "motion": "motion",
            }
            for key, css_prefix in category_prefixes.items():
                if isinstance(doc.get(key), dict):
                    _flatten_token_tree(css_prefix, doc[key], tokens)
            typo = doc.get("typography")
            if isinstance(typo, dict):
                for sub_key, sub_val in typo.items():
                    low = str(sub_key).lower()
                    if low in (
                        "sizes",
                        "fontsize",
                        "font_size",
                        "font-size",
                        "scale",
                    ) and isinstance(sub_val, dict):
                        _flatten_token_tree("text", sub_val, tokens)
                    elif low in (
                        "lineheights",
                        "line_height",
                        "line-height",
                        "leading",
                    ) and isinstance(sub_val, dict):
                        _flatten_token_tree("leading", sub_val, tokens)
                    elif isinstance(sub_val, dict):
                        if "fontSize" in sub_val or "size" in sub_val:
                            sz = str(
                                sub_val.get("fontSize") or sub_val.get("size")
                            ).strip()
                            tokens[f"--text-{_kebab(sub_key)}"] = sz
                        if "lineHeight" in sub_val or "leading" in sub_val:
                            lh = str(
                                sub_val.get("lineHeight") or sub_val.get("leading")
                            ).strip()
                            tokens[f"--leading-{_kebab(sub_key)}"] = lh
                    elif isinstance(sub_val, (str, int, float)) and re.search(
                        r"(px|rem|em|clamp\()", str(sub_val)
                    ):
                        tokens[f"--text-{_kebab(sub_key)}"] = str(sub_val).strip()
            raw_tokens = doc.get("tokens")
            if isinstance(raw_tokens, dict):
                _flatten_token_tree("", raw_tokens, tokens)

            raw_prims = doc.get("primitives")
            if isinstance(raw_prims, dict):
                for comp_name, spec in raw_prims.items():
                    if isinstance(spec, (str, dict)):
                        primitives[str(comp_name)] = spec
            raw_comps = doc.get("components")
            if isinstance(raw_comps, dict):
                for comp_name, spec in raw_comps.items():
                    if isinstance(spec, dict) and (
                        "import" in spec or "primitive" in spec
                    ):
                        primitives[str(comp_name)] = spec.get("import") or spec.get(
                            "primitive"
                        )

    proto_routes = _discover_proto_routes(target_url, project_root, yaml_docs)

    return {
        "design_path": str(design_path.resolve()) if design_path else None,
        "project_root": project_root,
        "tokens": tokens,
        "primitives": primitives,
        "proto_routes": proto_routes,
    }


class BrowseDaemonClient:
    """Direct Unix-socket JSON client for `tools/agent-browse/daemon.js`."""

    def __init__(self, session: str) -> None:
        self.session = session
        self.socket_path = Path(tempfile.gettempdir()) / f"agent-browser-{session}.sock"

    def ping(self, timeout: float = 1.0) -> dict[str, Any] | None:
        if not self.socket_path.is_socket():
            return None
        try:
            resp = self.raw_send(
                {"id": "ping", "action": "ping"}, timeout=timeout, raise_on_error=False
            )
        except OSError:
            return None
        if resp.get("success") is True and resp.get("session") == self.session:
            return resp
        return None

    def ensure_started(self, *, headed: bool, cdp_port: int | None) -> None:
        if self.ping() is None:
            env = os.environ.copy()
            env["AGENT_BROWSER_SESSION"] = self.session
            env["AGENT_BROWSER_HEADED"] = "1" if headed else "0"
            if cdp_port is not None:
                env["AGENT_BROWSER_CDP_PORT"] = str(cdp_port)
            else:
                env.pop("AGENT_BROWSER_CDP_PORT", None)
            cmd = [
                str(AGENT_BROWSE_BIN),
                "--session",
                self.session,
                "--json",
            ]
            if headed:
                cmd.append("--headed")
            if cdp_port is not None:
                cmd.extend(["--cdp", str(cdp_port)])
            cmd.append("launch")
            proc = subprocess.run(cmd, env=env, text=True, capture_output=True)
            if proc.returncode != 0:
                detail = proc.stderr.strip() or proc.stdout.strip()
                raise DesignError(f"agent-browse launch failed: {detail}")

        launch_payload: dict[str, Any] = {
            "action": "launch",
            "headless": not headed,
        }
        if cdp_port is not None:
            launch_payload["cdpPort"] = int(cdp_port)
        self.request(launch_payload, timeout=30.0)

    def raw_send(
        self,
        payload: dict[str, Any],
        *,
        timeout: float = 30.0,
        raise_on_error: bool = True,
    ) -> dict[str, Any]:
        message = dict(payload)
        message.setdefault("id", f"canvas-{uuid.uuid4().hex[:12]}")
        encoded = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(str(self.socket_path))
            sock.sendall(encoded)
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        finally:
            try:
                sock.close()
            except OSError:
                pass

        raw_line = (
            b"".join(chunks)
            .split(b"\n", 1)[0]
            .decode("utf-8", errors="replace")
            .strip()
        )
        if not raw_line:
            raise DesignError(
                f"empty response from agent-browse daemon on {self.socket_path}"
            )
        try:
            parsed = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise DesignError(
                f"invalid JSON from agent-browse daemon: {raw_line[:200]}"
            ) from exc
        if raise_on_error and parsed.get("success") is False:
            raise DesignError(str(parsed.get("error") or "agent-browse command failed"))
        return parsed

    def request(
        self, payload: dict[str, Any], *, timeout: float = 30.0
    ) -> dict[str, Any]:
        resp = self.raw_send(payload, timeout=timeout, raise_on_error=True)
        data = resp.get("data")
        return data if isinstance(data, dict) else {"result": data}


def build_configured_overlay_script(config: dict[str, Any]) -> str:
    if not OVERLAY_JS_PATH.is_file():
        raise DesignError(f"missing overlay script at {OVERLAY_JS_PATH}")
    overlay_js = OVERLAY_JS_PATH.read_text(encoding="utf-8")
    if "\t" in overlay_js:
        overlay_js = overlay_js.expandtabs(2)
    return (
        "window.__AGENT_DO_CANVAS_CONFIG = "
        + json.dumps(config, separators=(",", ":"))
        + ";\n"
        + overlay_js
    )


def format_human_event(event: dict[str, Any]) -> str:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return f"[event #{event.get('seq', '?')}] {json.dumps(payload)}"
    kind = payload.get("kind") or "event"
    mode = payload.get("captureMode")
    tag = f"{kind}:{mode}" if mode and mode != kind else str(kind)
    source = (
        payload.get("sourceFile")
        or payload.get("elementPath")
        or payload.get("url")
        or ""
    )
    comps = payload.get("reactComponents") or ""
    header = " ".join(part for part in (f"[{tag}]", str(source), str(comps)) if part)

    if kind == "proto_action":
        action = payload.get("proto_action") or payload.get("action") or "unknown"
        route = payload.get("activeRoute") or payload.get("pathname") or ""
        return (
            f"[proto_action:{action}] proto={payload.get('activeProto')} route={route}"
        )

    if kind == "token_tweak":
        diffs = payload.get("tokenDiff") or []
        summary = ", ".join(
            f"{d.get('property')}: {d.get('from')} -> {d.get('to')} ({d.get('tailwind', '')})"
            for d in diffs
            if isinstance(d, dict)
        )
        return f"{header} — {summary}" if summary else header

    if kind == "layout_reorder":
        od = payload.get("orderDiff") or {}
        return (
            f"{header} — moved {od.get('movedElement')} "
            f"{od.get('fromIndex')} -> {od.get('toIndex')}"
        )

    if kind == "animation_freeze":
        state_word = "paused" if payload.get("frozen") else "resumed"
        return f"[animation_freeze] {state_word} ({payload.get('pausedCount', 0)} animations)"

    extra = ""
    if mode == "text_range" and isinstance(payload.get("textRange"), dict):
        tr = payload["textRange"]
        extra = f' quote="{tr.get("quote", "")}" [{tr.get("startOffset")}:{tr.get("endOffset")}]'
    elif mode in ("marquee", "multi_select"):
        extra = f" elements={payload.get('elementCount', 0)} union={json.dumps(payload.get('boundingUnion'))}"

    comment = payload.get("comment")
    note = f' — "{comment}"' if comment else ""
    prim = f" [{payload['primitive']}]" if payload.get("primitive") else ""
    return f"{header}{extra}{prim}{note}"


# ── live source editing ───────────────────────────────────────────────────────────


class LiveEditError(DesignError):
    """A live canvas edit could not be resolved or applied; the watch loop continues."""


@dataclass
class ResolvedSource:
    path: Path
    line: int | None
    tier: str


@dataclass
class LiveEditSession:
    """State for live source edits during `design canvas --watch`."""

    project_root: Path
    cwd: Path
    tokens: dict[str, str] = field(default_factory=dict)
    design_path: str | None = None
    undo_stack: list[tuple[Path, bytes, int]] = field(default_factory=list)
    patcher: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    browser_eval: Callable[[str], Any] | None = None
    emit: Callable[[str, bool], None] | None = None
    creds_hydrated: bool = False


_GIT_TOPLEVEL_CACHE: dict[str, Path | None] = {}


def _git_toplevel(start: Path) -> Path | None:
    key = str(start)
    if key not in _GIT_TOPLEVEL_CACHE:
        top: Path | None = None
        try:
            proc = subprocess.run(
                ["git", "-C", key, "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                top = Path(proc.stdout.strip()).resolve()
        except (OSError, subprocess.SubprocessError):
            top = None
        _GIT_TOPLEVEL_CACHE[key] = top
    return _GIT_TOPLEVEL_CACHE[key]


def _allowed_roots(project_root: Path, cwd: Path) -> list[Path]:
    roots: list[Path] = []
    for candidate in (
        project_root.resolve(),
        cwd.resolve(),
        _git_toplevel(project_root.resolve()),
    ):
        if candidate is not None and candidate not in roots:
            roots.append(candidate)
    return roots


def _is_rejected_path(path: Path) -> bool:
    posix = "/" + path.as_posix().lstrip("/")
    return (
        "/node_modules/" in posix
        or "/.next/" in posix
        or "/dist/" in posix
        or path.name == "webpack.js"
    )


def _contained_file(candidate: Path, roots: list[Path]) -> Path | None:
    """Return the resolved file when it exists inside an allowed root and is not build output."""
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    if not resolved.is_file():
        return None
    for root in roots:
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        if not _is_rejected_path(Path("/") / rel):
            return resolved
    return None


def split_source_location(raw: str) -> tuple[str, int | None]:
    """Strip bundler prefixes and a trailing `:line(:col)` from an overlay sourceFile."""
    text = unquote(str(raw or "").strip())
    text = re.sub(r"^(?:webpack-internal:///|webpack:///|webpack://|file://)", "", text)
    text = text.split("?", 1)[0]
    line: int | None = None
    match = re.match(r"^(.*?):(\d+)(?::(\d+))?$", text)
    if match:
        text = match.group(1)
        line = int(match.group(2)) or None
    text = re.sub(r"^(?:\([^)]+\)/)+", "", text)
    while text.startswith("./"):
        text = text[2:]
    return text, line


def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i = 0
    in_str = False
    while i < len(text):
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _load_compiler_options(project_root: Path) -> tuple[Path, dict[str, list[str]]]:
    for name in ("tsconfig.json", "jsconfig.json"):
        cfg_path = project_root / name
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(_strip_jsonc(cfg_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        opts = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(opts, dict):
            continue
        base = project_root / str(opts.get("baseUrl") or ".")
        raw_paths = opts.get("paths") if isinstance(opts.get("paths"), dict) else {}
        paths = {
            str(k): [str(v) for v in vals if isinstance(v, str)]
            for k, vals in raw_paths.items()
            if isinstance(vals, list)
        }
        return base, paths
    return project_root, {}


def _expand_module_file(base: Path) -> list[Path]:
    candidates = [base]
    candidates.extend(base.with_name(base.name + ext) for ext in SOURCE_EXTENSIONS)
    candidates.extend(base / f"index{ext}" for ext in SOURCE_EXTENSIONS)
    return candidates


def _primitive_specifier(primitive: Any) -> str | None:
    if isinstance(primitive, dict):
        primitive = primitive.get("import") or primitive.get("path") or primitive.get("snippet")
    if not isinstance(primitive, str) or not primitive.strip():
        return None
    match = re.search(r"\bfrom\s+['\"]([^'\"]+)['\"]", primitive) or re.search(
        r"\bimport\s+['\"]([^'\"]+)['\"]", primitive
    )
    if match:
        return match.group(1)
    text = primitive.strip()
    if re.match(r"^(?:@/|~/|\./|\.\./|/)", text) and " " not in text:
        return text
    return None


def resolve_module_specifier(spec: str, project_root: Path) -> list[Path]:
    """Candidate files for an import specifier via tsconfig/jsconfig baseUrl + paths."""
    base_url, paths = _load_compiler_options(project_root)
    bases: list[Path] = []
    if spec.startswith(("./", "../")):
        bases.append(project_root / spec)
    else:
        for pattern, targets in paths.items():
            if pattern.endswith("*"):
                prefix = pattern[:-1]
                if not spec.startswith(prefix):
                    continue
                rest = spec[len(prefix):]
                bases.extend(base_url / t.replace("*", rest) for t in targets)
            elif spec == pattern:
                bases.extend(base_url / t for t in targets)
        for alias in ("@/", "~/"):
            if spec.startswith(alias):
                rest = spec[len(alias):]
                bases.append(project_root / "src" / rest)
                bases.append(project_root / rest)
        if not spec.startswith(("@/", "~/")):
            bases.append(base_url / spec)
    out: list[Path] = []
    for base in bases:
        out.extend(_expand_module_file(base))
    return out


def _iter_source_files(project_root: Path):
    scan_roots = [project_root / d for d in SOURCE_SCAN_DIRS if (project_root / d).is_dir()]
    if not scan_roots:
        scan_roots = [project_root]
    for scan_root in scan_roots:
        for dirpath, dirnames, filenames in os.walk(scan_root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIPPED_SOURCE_DIRS and not d.startswith(".")
            )
            for filename in sorted(filenames):
                if filename.endswith(SOURCE_EXTENSIONS):
                    yield Path(dirpath) / filename


def _component_names(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("reactComponents") or ""
    if isinstance(raw, list):
        names = [str(n) for n in raw]
    else:
        names = re.findall(r"<\s*([A-Za-z_$][\w$.]*)\s*>", str(raw)) or str(raw).split()
    pascal = [n.split(".")[-1] for n in names if re.match(r"^[A-Z][A-Za-z0-9_]*$", n.split(".")[-1])]
    pascal.reverse()  # innermost first
    return pascal


def _find_component_file(comp: str, project_root: Path, roots: list[Path]) -> ResolvedSource | None:
    stems = {comp, _kebab(comp)}
    definition = re.compile(
        r"(?:function\s+" + re.escape(comp) + r"\b|(?:const|let|var|class)\s+" + re.escape(comp) + r"\b)"
    )
    files = list(_iter_source_files(project_root))
    for path in files:
        stem = path.name.split(".", 1)[0]
        if stem in stems:
            hit = _contained_file(path, roots)
            if hit is not None:
                return ResolvedSource(hit, None, "component-file")
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        match = definition.search(text)
        if match:
            hit = _contained_file(path, roots)
            if hit is not None:
                line = text.count("\n", 0, match.start()) + 1
                return ResolvedSource(hit, line, "component-definition")
    return None


def _route_candidates(pathname: str, project_root: Path) -> list[Path]:
    route = "/".join(seg for seg in str(pathname or "/").split("?", 1)[0].split("/") if seg)
    out: list[Path] = []
    for app_dir in ("app", "src/app"):
        base = project_root / app_dir / route if route else project_root / app_dir
        out.extend(base / f"page{ext}" for ext in SOURCE_EXTENSIONS)
    for pages_dir in ("pages", "src/pages", "src/routes"):
        base = project_root / pages_dir
        if route:
            out.extend((base / route).with_name((base / route).name + ext) for ext in SOURCE_EXTENSIONS)
            out.extend(base / route / f"index{ext}" for ext in SOURCE_EXTENSIONS)
            out.extend(base / route / f"+page{ext}" for ext in (".svelte",))
        else:
            out.extend(base / f"index{ext}" for ext in SOURCE_EXTENSIONS)
            out.append(base / "+page.svelte")
    return out


def resolve_target_source_file(
    payload: dict[str, Any], project_root: Path, cwd: Path
) -> ResolvedSource | None:
    """Map a canvas packet to one editable source file inside the project.

    Tier 1: explicit `sourceFile` (or marquee/multi-select `elements[*].sourceFile`).
    Tier 2: Code-Connect `primitive` import specifier via tsconfig/jsconfig paths.
    Tier 3: innermost PascalCase component in `reactComponents`, then the route file
    for `pathname`. Every hit must sit inside project_root, cwd, or the git toplevel
    and outside node_modules/.next/dist/webpack.js.
    """
    project_root = project_root.resolve()
    cwd = cwd.resolve()
    roots = _allowed_roots(project_root, cwd)
    git_top = _git_toplevel(project_root)

    raw_sources: list[str] = []
    if isinstance(payload.get("sourceFile"), str):
        raw_sources.append(payload["sourceFile"])
    for element in payload.get("elements") or []:
        if isinstance(element, dict) and isinstance(element.get("sourceFile"), str):
            raw_sources.append(element["sourceFile"])
    od = payload.get("orderDiff")
    if isinstance(od, dict) and isinstance(od.get("containerSourceFile"), str):
        raw_sources.append(od["containerSourceFile"])

    bases = [project_root, cwd]
    if git_top is not None:
        bases.append(git_top)
    bases.extend([project_root / "src", project_root / "app"])
    for raw in raw_sources:
        rel, line = split_source_location(raw)
        if not rel:
            continue
        rel_path = Path(rel)
        candidates = [rel_path] if rel_path.is_absolute() else [b / rel_path for b in bases]
        if rel_path.is_absolute():
            # Bundlers sometimes emit project-relative paths with a leading slash.
            candidates.extend(b / rel.lstrip("/") for b in bases)
        for candidate in candidates:
            hit = _contained_file(candidate, roots)
            if hit is not None:
                return ResolvedSource(hit, line, "sourceFile")

    spec = _primitive_specifier(payload.get("primitive"))
    if spec:
        for candidate in resolve_module_specifier(spec, project_root):
            hit = _contained_file(candidate, roots)
            if hit is not None:
                return ResolvedSource(hit, None, "primitive")

    for comp in _component_names(payload):
        found = _find_component_file(comp, project_root, roots)
        if found is not None:
            return found

    pathname = payload.get("pathname")
    if isinstance(pathname, str):
        for candidate in _route_candidates(pathname, project_root):
            hit = _contained_file(candidate, roots)
            if hit is not None:
                return ResolvedSource(hit, None, "route")
    return None


def hydrate_live_edit_credentials(
    runner: Callable[[str], subprocess.CompletedProcess[str]] | None = None,
) -> list[str]:
    """Fill missing ANTHROPIC/GOOGLE/OPENROUTER keys from `agent-do creds`; never OPENAI."""

    def _default_runner(key: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(ROOT / "agent-do"), "creds", "get", key, "--reveal"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )

    run = runner or _default_runner
    hydrated: list[str] = []
    for key in LIVE_EDIT_CRED_KEYS:
        if (os.environ.get(key) or "").strip():
            continue
        try:
            completed = run(key)
        except (OSError, subprocess.SubprocessError):
            continue
        value = (completed.stdout or "").strip() if completed.returncode == 0 else ""
        if value and "\n" not in value:
            os.environ[key] = value
            hydrated.append(key)
    return hydrated


def _llm_patcher(session: LiveEditSession) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def _patch(request: dict[str, Any]) -> dict[str, Any]:
        if not session.creds_hydrated:
            hydrate_live_edit_credentials()
            session.creds_hydrated = True
        lib_dir = str(ROOT / "lib")
        if lib_dir not in sys.path:
            sys.path.insert(0, lib_dir)
        import ai_router  # noqa: PLC0415 - lazy: only live edits need providers

        response = ai_router.llm_call(
            "code", request["messages"], json_schema=LIVE_EDIT_SCHEMA
        )
        parsed = ai_router._extract_json(response.text)
        if parsed is None:
            raise LiveEditError("code model returned no JSON edit plan")
        return parsed

    return _patch


def _env_test_patcher(spec: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Deterministic patcher for tests: a JSON file holding one plan or a list consumed in order."""
    path = Path(spec).expanduser()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DesignError(f"{TEST_PATCHER_ENV} must name a JSON edit plan file: {exc}") from exc
    queue = list(loaded) if isinstance(loaded, list) else [loaded]

    def _patch(_request: dict[str, Any]) -> dict[str, Any]:
        if not queue:
            raise LiveEditError(f"{TEST_PATCHER_ENV} plan exhausted")
        plan = queue.pop(0) if len(queue) > 1 else queue[0]
        if not isinstance(plan, dict):
            raise LiveEditError(f"{TEST_PATCHER_ENV} plan entries must be objects")
        return plan

    return _patch


def _is_edit_packet(payload: dict[str, Any]) -> bool:
    kind = payload.get("kind")
    if kind == "annotation":
        return bool(str(payload.get("comment") or "").strip())
    if kind == "token_tweak":
        return bool(payload.get("tokenDiff"))
    if kind == "layout_reorder":
        od = payload.get("orderDiff")
        return isinstance(od, dict) and od.get("fromIndex") != od.get("toIndex")
    return False


def _merge_token_diffs(first: list[Any], later: list[Any]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for diff in list(first) + list(later):
        if not isinstance(diff, dict):
            continue
        prop = str(diff.get("property") or "")
        if prop in merged:
            original_from = merged[prop].get("from")
            merged[prop] = {**diff, "from": original_from}
        else:
            merged[prop] = dict(diff)
            order.append(prop)
    return [merged[p] for p in order]


def coalesce_live_events(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reduce one drain batch to the packets that act on source, oldest first.

    Rapid `token_tweak` packets on the same (sourceFile, elementPath) merge into one
    whose `tokenDiff` keeps the first `from` and the latest values per property.
    An `undo_edit` packet is a barrier: tweaks never merge across it.
    """
    out: list[dict[str, Any]] = []
    open_tweaks: dict[tuple[Any, Any], int] = {}
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        kind = payload.get("kind")
        if kind == "undo_edit":
            out.append(payload)
            open_tweaks.clear()
            continue
        if not _is_edit_packet(payload):
            continue
        if kind == "token_tweak":
            key = (payload.get("sourceFile"), payload.get("elementPath"))
            if key in open_tweaks:
                idx = open_tweaks[key]
                prior = out[idx]
                out[idx] = {
                    **payload,
                    "tokenDiff": _merge_token_diffs(
                        prior.get("tokenDiff") or [], payload.get("tokenDiff") or []
                    ),
                    "coalesced": int(prior.get("coalesced") or 1) + 1,
                }
                continue
            open_tweaks[key] = len(out)
        out.append(payload)
    return out


def _describe_intent(payload: dict[str, Any]) -> str:
    kind = payload.get("kind")
    if kind == "token_tweak":
        parts = [
            f"{d.get('property')}: {d.get('from')} -> {d.get('to')}"
            + (f" (token {d.get('token')})" if d.get("token") else "")
            + (f" (tailwind {d.get('tailwind')})" if d.get("tailwind") else "")
            for d in payload.get("tokenDiff") or []
            if isinstance(d, dict)
        ]
        return "Apply these token-snapped style changes to the element: " + "; ".join(parts)
    if kind == "layout_reorder":
        od = payload.get("orderDiff") or {}
        return (
            f"Reorder children of {od.get('containerSelector')}: move {od.get('movedElement')} "
            f"from index {od.get('fromIndex')} to {od.get('toIndex')} "
            f"(before {od.get('beforeOrder')}, after {od.get('afterOrder')})."
        )
    return f"Designer note on this element: {str(payload.get('comment') or '').strip()}"


def build_live_edit_messages(
    payload: dict[str, Any],
    rel_path: str,
    content: str,
    line: int | None,
    tokens: dict[str, str],
) -> list[dict[str, Any]]:
    context_keys = (
        "kind",
        "captureMode",
        "element",
        "elementPath",
        "sourceFile",
        "reactComponents",
        "primitive",
        "cssClasses",
        "nearbyText",
        "tokenDiff",
        "orderDiff",
        "textRange",
        "comment",
        "activeTokens",
        "pathname",
    )
    context = {k: payload.get(k) for k in context_keys if payload.get(k) not in (None, "", [], {})}
    token_lines = "\n".join(f"{name}: {value}" for name, value in sorted(tokens.items()))
    user = (
        f"Intent: {_describe_intent(payload)}\n\n"
        f"Canvas packet:\n{json.dumps(context, indent=2, default=str)}\n\n"
        f"DESIGN.md tokens:\n{token_lines or '(none declared)'}\n\n"
        f"File: {rel_path}"
        + (f" (element near line {line})" if line else "")
        + f"\n<<<FILE\n{content}\nFILE>>>"
    )
    return [
        {"role": "system", "content": LIVE_EDIT_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def apply_search_replace(content: str, edits: list[Any], line: int | None) -> str:
    """Apply verbatim search/replace edits, choosing the occurrence nearest `line`."""
    if not isinstance(edits, list) or not edits:
        raise LiveEditError("edit plan contains no edits")
    updated = content
    for edit in edits:
        if not isinstance(edit, dict):
            raise LiveEditError("edit entries must be objects with search/replace")
        search = edit.get("search")
        replace = edit.get("replace")
        if not isinstance(search, str) or not isinstance(replace, str) or not search:
            raise LiveEditError("each edit needs a non-empty search string and a replace string")
        starts = [m.start() for m in re.finditer(re.escape(search), updated)]
        if not starts:
            raise LiveEditError("edit search text was not found verbatim in the file")
        if len(starts) > 1 and line:
            starts.sort(key=lambda pos: abs((updated.count("\n", 0, pos) + 1) - line))
        pos = starts[0]
        updated = updated[:pos] + replace + updated[pos + len(search):]
    if updated == content:
        raise LiveEditError("edit plan made no change to the file")
    return updated


def atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    """Write via a sibling temp file + os.replace, preserving the file mode."""
    if mode is None:
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".agent-do-tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _rel(path: Path, session: LiveEditSession) -> str:
    for root in _allowed_roots(session.project_root, session.cwd):
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            continue
    return path.as_posix()


def _push_hud(session: LiveEditSession, method: str, arg: dict[str, Any]) -> None:
    if session.browser_eval is None:
        return
    script = (
        "window.__AGENT_DO_CANVAS__ && typeof window.__AGENT_DO_CANVAS__."
        + method
        + ' === "function" && window.__AGENT_DO_CANVAS__.'
        + method
        + "("
        + json.dumps(arg, separators=(",", ":"))
        + ");"
    )
    try:
        session.browser_eval(script)
    except Exception:  # noqa: BLE001 - HUD updates are best effort
        pass


def _emit(session: LiveEditSession, line: str, *, error: bool = False) -> None:
    if session.emit is not None:
        session.emit(line, error)
    else:
        print(line, file=sys.stderr, flush=True)


def _undo_last(session: LiveEditSession) -> dict[str, Any]:
    if not session.undo_stack:
        _push_hud(session, "setLiveStatus", {"state": "idle", "message": "Nothing to undo", "canUndo": False})
        _emit(session, "[live_edit] Nothing to undo")
        return {"action": "undo", "ok": False, "reason": "empty"}
    path, old_bytes, old_mode = session.undo_stack.pop()
    atomic_write_bytes(path, old_bytes, old_mode)
    rel = _rel(path, session)
    can_undo = len(session.undo_stack) > 0
    _push_hud(session, "setLiveStatus", {"state": "saved", "message": "Reverted " + rel, "canUndo": can_undo})
    _emit(session, f"[live_edit] Reverted {rel}")
    return {"action": "undo", "ok": True, "file": rel, "canUndo": can_undo}


def _apply_edit(payload: dict[str, Any], session: LiveEditSession) -> dict[str, Any]:
    target = resolve_target_source_file(payload, session.project_root, session.cwd)
    if target is None:
        raise LiveEditError("could not resolve a source file for this element")
    rel = _rel(target.path, session)
    _push_hud(
        session,
        "setLiveStatus",
        {"state": "applying", "message": "Editing " + rel + "...", "canUndo": bool(session.undo_stack)},
    )
    old_bytes = target.path.read_bytes()
    old_mode = stat.S_IMODE(target.path.stat().st_mode)
    try:
        content = old_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LiveEditError(f"{rel} is not UTF-8 text") from exc
    messages = build_live_edit_messages(payload, rel, content, target.line, session.tokens)
    patcher = session.patcher or _llm_patcher(session)
    plan = patcher(
        {
            "payload": payload,
            "file": rel,
            "path": str(target.path),
            "line": target.line,
            "tier": target.tier,
            "content": content,
            "tokens": session.tokens,
            "messages": messages,
        }
    )
    if not isinstance(plan, dict):
        raise LiveEditError("edit plan must be a JSON object")
    updated = apply_search_replace(content, plan.get("edits"), target.line)
    session.undo_stack.append((target.path, old_bytes, old_mode))
    atomic_write_bytes(target.path, updated.encode("utf-8"), old_mode)
    summary = str(plan.get("summary") or "source updated").strip()
    _push_hud(
        session,
        "onLiveApplied",
        {"file": rel, "summary": summary, "clearSelector": payload.get("elementPath"), "canUndo": True},
    )
    _push_hud(session, "setLiveStatus", {"state": "saved", "message": "Saved " + rel, "canUndo": True})
    _emit(session, f"[live_edit] Updated {rel}: {summary}")
    return {"action": "edit", "ok": True, "file": rel, "summary": summary, "tier": target.tier}


def apply_live_canvas_event(payload: dict[str, Any], session: LiveEditSession) -> dict[str, Any] | None:
    """Apply one (already coalesced) canvas packet to source; never raises.

    Returns None for packets that do not edit source (proto_action, animation_freeze,
    empty annotations), otherwise a result dict with `ok` and either `file` or `error`.
    """
    if not isinstance(payload, dict):
        return None
    try:
        if payload.get("kind") == "undo_edit":
            return _undo_last(session)
        if not _is_edit_packet(payload):
            return None
        return _apply_edit(payload, session)
    except Exception as exc:  # noqa: BLE001 - errors must never stop the watch loop
        message = str(exc) or exc.__class__.__name__
        _push_hud(
            session,
            "setLiveStatus",
            {"state": "error", "message": message, "canUndo": bool(session.undo_stack)},
        )
        _emit(session, f"[live_edit] Error: {message}", error=True)
        return {"action": "error", "ok": False, "error": message}


def apply_live_canvas_batch(
    events: list[dict[str, Any]], session: LiveEditSession
) -> list[dict[str, Any]]:
    payloads = [e.get("payload") for e in events if isinstance(e, dict)]
    results: list[dict[str, Any]] = []
    for payload in coalesce_live_events([p for p in payloads if isinstance(p, dict)]):
        result = apply_live_canvas_event(payload, session)
        if result is not None:
            results.append(result)
    return results


def _is_lock_event(event: dict[str, Any]) -> bool:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return False
    return payload.get("proto_action") == "lock" or (
        payload.get("kind") == "proto_action" and payload.get("action") == "lock"
    )


def run_canvas(args: argparse.Namespace) -> int:
    url = str(getattr(args, "url", "") or "").strip()
    if not url:
        raise DesignError("canvas requires a target URL")

    cdp_port: int | None = getattr(args, "cdp", None)
    session = (
        getattr(args, "session", None)
        or os.environ.get("AGENT_BROWSER_SESSION")
        or DEFAULT_SESSION
    )
    watch = bool(getattr(args, "watch", False))
    passive = bool(getattr(args, "passive", False))
    if bool(getattr(args, "apply", False)) and not watch:
        raise DesignError("--apply edits source live and requires --watch")
    live_edit = bool(watch and not passive)
    as_json = bool(getattr(args, "json", False))
    design_arg: Path | None = getattr(args, "design", None)

    headed_env = os.environ.get("AGENT_BROWSER_HEADED")
    headed = (headed_env != "0") if headed_env is not None else (cdp_port is None)

    design_ctx = load_design_context(design_arg, url)
    project_root: Path = design_ctx["project_root"]

    sink_override = os.environ.get("AGENT_DO_CANVAS_SINK")
    sink_path = (
        Path(sink_override).resolve()
        if sink_override
        else (project_root / ".dev" / "design" / "canvas-events.jsonl").resolve()
    )
    sink_path.parent.mkdir(parents=True, exist_ok=True)
    sink_path.touch(exist_ok=True)

    overlay_config = {
        "bindingName": BINDING_NAME,
        "tokens": design_ctx["tokens"],
        "primitives": design_ctx["primitives"],
        "protoRoutes": design_ctx["proto_routes"],
        "repoRoot": str(project_root),
        "showProtoBar": bool(design_ctx["proto_routes"]),
        "liveEdit": live_edit,
    }
    configured_script = build_configured_overlay_script(overlay_config)

    client = BrowseDaemonClient(session)
    client.ensure_started(headed=headed, cdp_port=cdp_port)

    bind_info = client.request(
        {
            "action": "expose",
            "name": BINDING_NAME,
            "mode": "binding",
            "sinkPath": str(sink_path),
        }
    )
    since_seq = int(bind_info.get("lastSeq") or 0)

    client.request(
        {
            "action": "addinitscript",
            "script": configured_script,
            "evalNow": True,
        }
    )

    current_url = ""
    if cdp_port is not None:
        try:
            url_data = client.request({"action": "url"})
            current_url = str(url_data.get("url") or "")
        except DesignError:
            current_url = ""

    if not (cdp_port is not None and current_url.rstrip("/") == url.rstrip("/")):
        nav_data = client.request(
            {"action": "navigate", "url": url, "waitUntil": "load"},
            timeout=60.0,
        )
        current_url = str(nav_data.get("url") or url)

    eval_resp = client.request(
        {
            "action": "evaluate",
            "script": configured_script
            + (";\nwindow.__AGENT_DO_CANVAS_WATCH_READY__ = true;" if watch else "")
            + ";\nwindow.__AGENT_DO_CANVAS__ ? window.__AGENT_DO_CANVAS__.getState() : null;",
        }
    )
    hud_state = eval_resp.get("result")
    if not isinstance(hud_state, dict):
        hud_state = {}

    receipt = {
        "success": True,
        "verb": "canvas",
        "session": session,
        "url": current_url or url,
        "socket": str(client.socket_path),
        "sink": str(sink_path),
        "cdp": cdp_port,
        "headed": headed,
        "design": design_ctx["design_path"],
        "tokens_loaded": len(design_ctx["tokens"]),
        "primitives_loaded": len(design_ctx["primitives"]),
        "proto_routes": design_ctx["proto_routes"],
        "hud_mounted": bool(hud_state.get("mounted")),
        "shadow_closed": bool(hud_state.get("shadowClosed")),
        "live_edit": live_edit,
    }

    if not watch:
        if as_json:
            print(json.dumps(receipt, indent=2), flush=True)
        else:
            print(
                f"Canvas HUD active on {receipt['url']}\n"
                f"  session:    {session}\n"
                f"  socket:     {receipt['socket']}\n"
                f"  sink:       {receipt['sink']}\n"
                f"  tokens:     {receipt['tokens_loaded']} loaded"
                f" ({receipt['primitives_loaded']} primitives)\n"
                f"  prototypes: {', '.join(receipt['proto_routes']) or 'none'}",
                flush=True,
            )
        return 0

    if not as_json:
        print(
            f"Watching live canvas on {receipt['url']} "
            f"(session={session}, sink={receipt['sink']}, "
            f"live edits={'on' if live_edit else 'off (passive)'})...",
            file=sys.stderr,
            flush=True,
        )

    live_session: LiveEditSession | None = None
    if live_edit:
        test_patcher = os.environ.get(TEST_PATCHER_ENV)

        def _browser_eval(script: str) -> Any:
            return client.request({"action": "evaluate", "script": script}, timeout=5.0)

        def _emit_line(line: str, is_error: bool) -> None:
            stream = sys.stderr if (as_json or is_error) else sys.stdout
            print(line, file=stream, flush=True)

        live_session = LiveEditSession(
            project_root=project_root,
            cwd=Path.cwd(),
            tokens=dict(design_ctx["tokens"]),
            design_path=design_ctx["design_path"],
            patcher=_env_test_patcher(test_patcher) if test_patcher else None,
            browser_eval=_browser_eval,
            emit=_emit_line,
        )
        _push_hud(live_session, "setLiveStatus", {"state": "idle", "message": "LIVE", "canUndo": False})

    stop_requested = False

    def _handle_stop(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    try:
        while not stop_requested:
            drained = client.request(
                {
                    "action": "expose",
                    "name": BINDING_NAME,
                    "mode": "drain",
                    "sinceSeq": since_seq,
                    "clear": True,
                },
                timeout=5.0,
            )
            events = drained.get("events") or []
            batch: list[dict[str, Any]] = []
            locked = False
            for event in events:
                if not isinstance(event, dict):
                    continue
                seq = int(event.get("seq") or 0)
                if seq > since_seq:
                    since_seq = seq
                if as_json:
                    print(json.dumps(event, separators=(",", ":")), flush=True)
                else:
                    print(format_human_event(event), flush=True)
                batch.append(event)
                if _is_lock_event(event):
                    locked = True
                    break
            if live_session is not None and batch:
                apply_live_canvas_batch(batch, live_session)
            if locked:
                return 0
            time.sleep(0.05)
    except KeyboardInterrupt:
        return 0
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)

    return 0

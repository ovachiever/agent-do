"""Live device/Preview inspection with confined, journaled project source edits.

UI/source matches are ranked evidence, never a claim of runtime source identity.
Verification is lexical structure (or XML/JSON parsing), not a compiler run.
"""

from __future__ import annotations

from collections import Counter
from html import escape
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

from glass_core import CitationPill, GlassConflictError, GlassError, TextPatchUnit
from glass_desktop_app import (
    DesktopDocumentAdapter,
    NativeTarget,
    capture_target_screenshot,
    inspect_native_hierarchy,
    list_cg_windows,
)
from surfaces import GlassSurfaceAdapter

# subprocess.run-compatible; receives argv, check, capture_output and timeout.
ADB_RUNNER = None
# Callable(session, *, images: bool) -> {elements, content_bounds, png?: bytes}.
PREVIEW_INSPECTOR = None
SOURCE_SUFFIXES = {".kt", ".java", ".xml", ".dart", ".tsx", ".jsx", ".swift", ".json"}
SKIP_DIRS = {"build", "node_modules", "Pods", "DerivedData", "vendor", "dist"}
MAX_SOURCE_BYTES = 1_048_576
MAX_CONTEXT_BYTES = 2_097_152


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise GlassError("A project-relative source path is required")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or ":" in value:
        raise GlassError("Source path must stay inside the project")
    return path.as_posix()


def _bounds(values):
    if len(values) != 4 or any(
        isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
        for x in values
    ):
        raise GlassError("Bounds require four finite coordinates")
    x1, y1, x2, y2 = values
    if min(values) < 0 or x2 < x1 or y2 < y1:
        raise GlassError("Bounds must be nonnegative and ordered")
    return list(values)


def parse_anchor(spec):
    value = spec.strip()
    if value.startswith("id:") and value[3:].strip():
        return {"widget_id": value[3:]}
    if re.fullmatch(r"node:\d+", value):
        return {"node_index": int(value[5:])}
    if value.startswith("bounds:"):
        try:
            return {"bounds": _bounds([int(x) for x in value[7:].split(",")])}
        except ValueError as exc:
            raise GlassError("Invalid widget bounds") from exc
    match = re.fullmatch(r"text:([\"'])(.*)\1", value, re.S)
    if match:
        return {"text": match[2]}
    match = re.fullmatch(r"(.+):([1-9]\d*)", value)
    if match:
        path = _relative(match[1])
        if Path(path).suffix.lower() in SOURCE_SUFFIXES:
            return {"path": path, "line": int(match[2])}
    raise GlassError(f"Invalid UI widget anchor: {spec}")


def extract_citation(label, token):
    value = token.strip().removeprefix("[").removesuffix("]")
    if value.startswith("Widget #") and value[8:]:
        return CitationPill(label, "ui_widget", {"widget_id": value[8:]})
    if value.startswith("View ") and value[5:]:
        return CitationPill(label, "ui_widget", {"view": value[5:]})
    if value.startswith("Bounds "):
        try:
            return CitationPill(label, "ui_widget", parse_anchor("bounds:" + value[7:]))
        except GlassError:
            return None
    return None


def _target(raw):
    uri = urlsplit(raw)
    if uri.query or uri.fragment or uri.scheme not in {"android", "xcode-preview"}:
        raise GlassError("Invalid extended UI target")
    if uri.scheme == "android":
        serial, package = unquote(uri.netloc), unquote(uri.path).lstrip("/")
        if serial and not re.fullmatch(r"[A-Za-z0-9_.:-]+", serial):
            raise GlassError("Invalid Android serial")
        if serial.startswith("-") or (package and not re.fullmatch(r"[\w.]+", package)):
            raise GlassError("Invalid Android target")
        if package and not serial:
            raise GlassError("A package target requires a device serial")
        return {"scheme": uri.scheme, "serial": serial, "package": package}
    source = unquote(uri.netloc + uri.path)
    if source:
        source = _relative(source)
        if not source.endswith(".swift"):
            raise GlassError("Preview target must name a Swift file")
    return {"scheme": uri.scheme, "source": source}


def match_target(raw, parsed):
    if parsed.scheme not in {"android", "xcode-preview"}:
        return None
    _target(raw)
    return "extended_ui"


def project_root(session):
    source = session.option("source")
    root = Path(source).expanduser().resolve() if source else session.project_root()
    if not root.is_dir():
        raise GlassError("Extended UI --source must be an existing project directory")
    return root.resolve()


def confined(root, value):
    if not isinstance(value, str) or not value or "\0" in value or "\\" in value:
        raise GlassError("Invalid source file path")
    path = Path(value)
    if ".." in path.parts:
        raise GlassError("Source path traversal is not allowed")
    path = path if path.is_absolute() else root / path
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or resolved == root or not resolved.is_file():
        raise GlassError("Source file must exist strictly inside the project")
    if resolved.suffix.lower() not in SOURCE_SUFFIXES:
        raise GlassError("Unsupported project source language")
    return resolved


def _read(path):
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise GlassError(f"Source file exceeds {MAX_SOURCE_BYTES} bytes: {path.name}")
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeError as exc:
        raise GlassError("Source files must be UTF-8") from exc


def _adb(session, *args):
    target = _target(session.target.raw_target)
    binary = shutil.which("adb")
    if not binary:
        candidate = Path.home() / "Library/Android/sdk/platform-tools/adb"
        if candidate.is_file():
            binary = str(candidate)
    if not binary and ADB_RUNNER is None:
        raise GlassError("adb is unavailable; install Android platform-tools")
    argv = [binary or "adb"]
    if target["serial"]:
        argv += ["-s", target["serial"]]
    try:
        result = (ADB_RUNNER or subprocess.run)(
            [*argv, *args], check=True, capture_output=True, timeout=30
        )
        if result.returncode:
            raise GlassError("Android inspection failed")
        return result.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise GlassError(f"Android inspection failed: {exc}") from exc


def png_size(data):
    if (
        not isinstance(data, bytes)
        or len(data) < 24
        or data[:16] != (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    ):
        raise GlassError("Inspection did not return a PNG image")
    width, height = struct.unpack(">II", data[16:24])
    if not width or not height:
        raise GlassError("Screenshot has empty dimensions")
    return width, height


def parse_android_xml(payload, package=""):
    text = payload.decode("utf-8") if isinstance(payload, bytes) else payload
    start, end = text.find("<hierarchy"), text.rfind("</hierarchy>")
    if start < 0 or end < start:
        raise GlassError("UIAutomator did not return a hierarchy")
    try:
        tree = ET.fromstring(text[start : end + len("</hierarchy>")])
    except ET.ParseError as exc:
        raise GlassError("Malformed UIAutomator hierarchy") from exc
    nodes = []
    for index, element in enumerate(tree.iter("node")):
        a = element.attrib
        match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", a.get("bounds", ""))
        if not match:
            raise GlassError("UIAutomator node has invalid bounds")
        node = {
            "node_index": index,
            "index": a.get("index", ""),
            "widget_id": a.get("resource-id", ""),
            "text": a.get("text", ""),
            "class": a.get("class", ""),
            "package": a.get("package", ""),
            "content_desc": a.get("content-desc", ""),
            "clickable": a.get("clickable") == "true",
            "enabled": a.get("enabled") == "true",
            "bounds": _bounds([int(x) for x in match.groups()]),
        }
        if not package or node["package"] == package:
            nodes.append(node)
    if package and not nodes:
        raise GlassError(
            "Requested Android package is not present on the active screen"
        )
    return nodes


def _windows(session, android=False):
    if sys.platform != "darwin":
        return []
    windows = list_cg_windows(
        label="Android Emulator" if android else "SwiftUI Preview"
    )
    result = []
    for window in windows:
        owner = window.get("owner_name", "")
        matches = (
            owner.startswith("qemu-system-") or owner == "Emulator"
            if android
            else owner in {"Xcode", "XCPreviewAgent"}
        )
        if matches and window.get("bounds", {}).get("width", 0) > 0:
            result.append(window)
    target = _target(session.target.raw_target)
    hint = target.get("serial") if android else Path(target.get("source") or "").stem
    if hint:
        exact = [w for w in result if hint in w.get("title", "")]
        if exact:
            result = exact
        elif android:
            # Never attach a serial-pinned device to an unrelated emulator window.
            result = []
    if not android:
        agents = [w for w in result if w["owner_name"] == "XCPreviewAgent"]
        if agents:
            result = agents
    return result


def _native_target(window):
    return NativeTarget(
        **{
            k: window[k]
            for k in (
                "window_id",
                "pid",
                "owner_name",
                "title",
                "bounds",
                "screen_bounds",
            )
            if k in window
        }
    )


def inspect_preview(session, *, images=False):
    windows = _windows(session)
    if len(windows) != 1:
        raise GlassError(
            "SwiftUI Preview needs one unambiguous existing Xcode/Preview window"
        )
    target = _native_target(windows[0])
    hierarchy = inspect_native_hierarchy(
        target, project_root=project_root(session), metro_url=None
    )
    if hierarchy.get("trusted") is False:
        raise GlassError("Preview accessibility permission is unavailable")
    if images:
        session.target.sidecar_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="preview-", dir=session.target.sidecar_path.parent
        ) as directory:
            path = Path(directory) / "screen.png"
            capture_target_screenshot(target, path)
            hierarchy["png"] = path.read_bytes()
    return hierarchy


def inspect_ui(session, *, images=False):
    target = _target(session.target.raw_target)
    if target["scheme"] == "android":
        nodes = parse_android_xml(
            _adb(session, "exec-out", "uiautomator", "dump", "/dev/tty"),
            target["package"],
        )
        # dumpsys is read-only; its activity component helps rank the source tree.
        activity = _adb(session, "shell", "dumpsys", "activity", "activities").decode(
            "utf-8"
        )
        active = [
            line.strip()
            for line in activity.splitlines()
            if any(
                key in line
                for key in (
                    "mResumedActivity",
                    "topResumedActivity",
                    "mFocusedActivity",
                )
            )
        ]
        result = {"nodes": nodes, "activity": "\n".join(active), "target": target}
        if images:
            result["png"] = _adb(session, "exec-out", "screencap", "-p")
    else:
        hierarchy = (PREVIEW_INSPECTOR or inspect_preview)(session, images=images)
        nodes = []
        for index, element in enumerate(hierarchy["elements"]):
            f = element["frame"]
            values = [f[k] for k in ("x", "y", "width", "height")]
            if any(not math.isfinite(x) for x in values) or min(values[2:]) < 0:
                raise GlassError("Invalid Preview element geometry")
            x, y, w, h = values
            nodes.append(
                {
                    "node_index": index,
                    "widget_id": element.get("identifier") or element.get("id", ""),
                    "text": element.get("title")
                    or element.get("label")
                    or element.get("value", ""),
                    "class": element.get("role", ""),
                    "enabled": element.get("enabled", True),
                    "bounds": _bounds(
                        [max(0, x), max(0, y), max(0, x + w), max(0, y + h)]
                    ),
                }
            )
        result = {
            "nodes": nodes,
            "target": target,
            "content_bounds": hierarchy["content_bounds"],
        }
        if images:
            result["png"] = hierarchy.get("png")
    if images:
        result["image_size"] = png_size(result["png"])
    return result


def _source_files(root, preview):
    for parent, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".")
            and d not in SKIP_DIRS
            and not (Path(parent) / d).is_symlink()
        )
        for name in sorted(names):
            path = Path(parent) / name
            if name.startswith(".") or path.is_symlink():
                continue
            suffix = path.suffix.lower()
            if suffix not in (
                {".swift"} if preview else SOURCE_SUFFIXES - {".swift", ".json"}
            ):
                continue
            if suffix == ".xml" and not any(
                p == "res"
                and i + 1 < len(path.parts)
                and path.parts[i + 1].split("-")[0] in {"layout", "values"}
                for i, p in enumerate(path.parts)
            ):
                continue
            yield path


def source_candidates(session, inspection, locator=None):
    root, target = project_root(session), inspection["target"]
    locator = locator or {}
    nodes = selected_nodes(inspection["nodes"], locator)
    terms = set()
    for node in nodes:
        terms.update(
            t
            for t in (
                node["widget_id"].rsplit("/", 1)[-1],
                node["text"],
                node.get("content_desc", ""),
            )
            if t
        )
    requested = target.get("source", "")
    paths = list(_source_files(root, target["scheme"] == "xcode-preview"))
    if locator.get("path"):
        selected = confined(root, locator["path"])
        if selected not in paths:
            paths.append(selected)
    entries = []
    for path in paths:
        text = _read(path)
        relative = path.relative_to(root).as_posix()
        score, reasons = 0, []
        for term in sorted(terms):
            if term in text:
                score += 10
                reasons.append(term)
        if path.stem in inspection.get("activity", ""):
            score += 30
            reasons.append("active activity")
        if "@Composable" in text:
            score += 2
            reasons.append("Compose")
        if "#Preview" in text or re.search(r":\s*PreviewProvider\b", text):
            score += 3
            reasons.append("SwiftUI preview")
        if requested and (relative == requested or path.name == requested):
            score += 40
            reasons.append("target view file")
        if locator.get("view") == path.stem:
            score += 40
            reasons.append("view citation")
        if locator.get("path") == relative:
            score += 100
            reasons.append("selected source")
        entries.append(
            {"path": relative, "score": score, "matches": reasons, "text": text}
        )
    return sorted(entries, key=lambda e: (-e["score"], e["path"]))


def selected_nodes(nodes, locator):
    if "widget_id" in locator:
        key = locator["widget_id"]
        return [
            n
            for n in nodes
            if n["widget_id"] == key or n["widget_id"].rsplit("/", 1)[-1] == key
        ]
    if "node_index" in locator:
        return [n for n in nodes if n["node_index"] == locator["node_index"]]
    if "text" in locator:
        return [n for n in nodes if n["text"] == locator["text"]]
    if "bounds" in locator:
        x1, y1, x2, y2 = _bounds(locator["bounds"])
        return [
            n
            for n in nodes
            if n["bounds"][0] < x2
            and n["bounds"][2] > x1
            and n["bounds"][1] < y2
            and n["bounds"][3] > y1
        ]
    return nodes


def build_context(session, anchor, question="", *, images=False, **kwargs):
    inspection = inspect_ui(session, images=images)
    selected = selected_nodes(inspection["nodes"], anchor.locator)
    if (
        any(k in anchor.locator for k in ("widget_id", "node_index", "text", "bounds"))
        and not selected
    ):
        raise GlassError("Selected UI widget or region is no longer present")
    candidates = source_candidates(session, inspection, anchor.locator)
    sources, used = {}, 0
    for entry in candidates:
        size = len(entry["text"].encode())
        if used + size <= MAX_CONTEXT_BYTES:
            sources[entry["path"]] = entry["text"]
            used += size
    return {
        **{k: v for k, v in inspection.items() if k != "png"},
        "selection": anchor.locator,
        "selected_nodes": selected,
        "sources": sources,
        "source_candidates": [
            {k: v for k, v in e.items() if k != "text"} for e in candidates
        ],
        "omitted_sources": len(candidates) - len(sources),
        "source_mapping": "ranked candidates, not runtime source identity",
        "project_root": str(project_root(session)),
    }, [inspection["png"]] if images else []


def verify_syntax(text, suffix):
    """Deterministic delimiter lexer; never executes a compiler or project code."""
    if suffix in {".xml", ".json"}:
        try:
            (ET.fromstring if suffix == ".xml" else json.loads)(text)
        except (ET.ParseError, ValueError) as exc:
            raise GlassError(f"Malformed {suffix} candidate: {exc}") from exc
        return
    stack, i = [], 0
    while i < len(text):
        if text.startswith("//", i):
            end = text.find("\n", i + 2)
            i = len(text) if end < 0 else end + 1
            continue
        if text.startswith("/*", i):
            depth, i = 1, i + 2
            while i < len(text) and depth:
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise GlassError("Unclosed source comment")
            continue
        # Swift raw strings (#"..."#), ordinary/triple strings, JS templates,
        # and Kotlin backtick identifiers all shield their literal delimiters.
        raw = re.match(r'#+(?=")', text[i:]) if suffix == ".swift" else None
        hashes = raw[0] if raw else ""
        start = i + len(hashes)
        if start < len(text) and text[start] in "\"'`":
            quote = text[start]
            opening = quote * 3 if text.startswith(quote * 3, start) else quote
            closing = opening + hashes
            raw_literal = (
                bool(hashes)
                or (suffix == ".kt" and len(opening) == 3)
                or (
                    suffix == ".dart"
                    and start > 0
                    and text[start - 1] == "r"
                    and (
                        start == 1
                        or not (text[start - 2].isalnum() or text[start - 2] == "_")
                    )
                )
            )
            i = start + len(opening)
            while i < len(text):
                if text.startswith(closing, i):
                    i += len(closing)
                    break
                if text[i] == "\\" and not raw_literal:
                    i += 2
                else:
                    i += 1
            else:
                raise GlassError("Unclosed source string")
            continue
        c = text[i]
        if c in "{([":
            stack.append(c)
        elif c in "})]":
            if not stack or stack.pop() != {"}": "{", ")": "(", "]": "["}[c]:
                raise GlassError("Unbalanced source delimiters")
        i += 1
    if stack:
        raise GlassError("Unbalanced source delimiters")


EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op", "file", "search", "replace"],
    "properties": {
        "op": {"type": "string", "enum": ["patch_source"]},
        "file": {"type": "string"},
        "search": {"type": "string"},
        "replace": {"type": "string"},
    },
}


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    _verify_history_paths(session)
    root = project_root(session)
    if str(root) != context.get("project_root"):
        raise GlassConflictError("Source project changed while the edit was planned")
    before, after, requested = {}, {}, {}
    for edit in plan.get("edits", []):
        if (
            not isinstance(edit, dict)
            or edit.get("op") != "patch_source"
            or any(
                not isinstance(edit.get(k), str) for k in ("file", "search", "replace")
            )
        ):
            raise GlassError(
                "Expected patch_source with file, search and replace strings"
            )
        path = confined(root, edit["file"])
        name = path.relative_to(root).as_posix()
        if name not in context.get("sources", {}):
            raise GlassError("Only inspected source files may be patched")
        current = _read(path)
        if current != context["sources"][name]:
            raise GlassConflictError("Source changed while the edit was planned")
        before.setdefault(path, current)
        text = after.get(path, current)
        if not edit["search"] or text.count(edit["search"]) != 1:
            raise GlassError("Source search must match exactly once")
        after[path] = text.replace(edit["search"], edit["replace"], 1)
        requested[edit["file"]] = path
    if not after:
        raise GlassError("An edit requires at least one source patch")
    for path, text in after.items():
        verify_syntax(text, path.suffix.lower())

    def verify(prepared):
        for name, path in requested.items():
            if confined(root, name) != path:
                raise GlassConflictError("Source path changed while staging the edit")
        for path, text in after.items():
            actual = prepared[str(path)].read_bytes().decode("utf-8")
            if actual != text:
                raise GlassError("Staged source differs from verified candidate")
            verify_syntax(actual, path.suffix.lower())
        return {"ok": True, "syntax_structure": True, "compiler_executed": False}

    return {
        "units": [
            TextPatchUnit(str(path), before[path], text) for path, text in after.items()
        ],
        "verifier": verify,
        "verifications": {
            "confined_sources": True,
            "unique_matches": True,
            "syntax_structure": True,
            "compiler_executed": False,
        },
    }


def _verify_history_paths(session):
    """Remote target histories must never restore a different source project."""
    root, data = project_root(session), session.journal.read()
    paths = set(data.get("origin", {}).get("files", {}))
    for checkpoint in data.get("checkpoints", []):
        paths.update(checkpoint["files"])
    for transaction in data.get("transactions", []):
        paths.update(unit["path"] for unit in transaction["units"])
    for name in paths:
        if confined(root, name) != Path(name):
            raise GlassConflictError(
                "Journal source was redirected; restoration refused"
            )


def undo(session, tx_id=None):
    _verify_history_paths(session)
    active = [t for t in session.journal.list_transactions() if t["status"] == "active"]
    if not active:
        raise GlassError("No active source transaction to undo")

    def verify(prepared):
        _verify_history_paths(session)
        for name, path in prepared.items():
            verify_syntax(path.read_bytes().decode("utf-8"), Path(name).suffix.lower())
        return {"ok": True, "syntax_structure": True}

    return {
        "transaction": session.journal.undo(
            tx_id or active[-1]["tx_id"], verifier=verify
        )
    }


def revert_to(session, target_id):
    _verify_history_paths(session)
    return {**session.journal.revert_to(target_id), **session.history()}


def revert_all(session, *, clear_threads=False, lock_baseline=False):
    _verify_history_paths(session)
    reverted = session.journal.revert_all()
    return {
        "reverted": reverted,
        "reverted_count": len(reverted),
        "cleared_threads": session.store.clear_threads() if clear_threads else 0,
        "cleared_transactions": session.journal.lock_baseline() if lock_baseline else 0,
        **session.history(),
    }


def save_checkpoint(session, label=None):
    _verify_history_paths(session)
    root = project_root(session)
    target = _target(session.target.raw_target)
    paths = list(_source_files(root, target["scheme"] == "xcode-preview"))
    return {
        "checkpoint": session.journal.save_checkpoint(label, tracked_paths=paths),
        **session.history(),
    }


def studio_media(session, query):
    return inspect_ui(session, images=True)["png"], "image/png", {}


def studio_state(session):
    inspection = inspect_ui(session, images=True)
    width, height = inspection["image_size"]
    logical = inspection.get("content_bounds", {"width": width, "height": height})
    lw, lh = logical["width"], logical["height"]
    if min(lw, lh) <= 0:
        raise GlassError("UI viewport has empty dimensions")
    counts = Counter(n["widget_id"] for n in inspection["nodes"])
    boxes = []
    for node in inspection["nodes"]:
        x1, y1, x2, y2 = node["bounds"]
        if x2 <= x1 or y2 <= y1:
            continue
        select = (
            "id:" + node["widget_id"]
            if node["widget_id"] and counts[node["widget_id"]] == 1
            else f"node:{node['node_index']}"
        )
        label = node["class"] + " · " + node["text"]
        boxes.append(
            f'<button type="button" data-glass-select="{escape(select, quote=True)}" data-glass-label="{escape(label, quote=True)}" aria-label="{escape(label, quote=True)}" title="{escape(label, quote=True)}" style="position:absolute;left:{100 * x1 / lw}%;top:{100 * y1 / lh}%;width:{100 * (x2 - x1) / lw}%;height:{100 * (y2 - y1) / lh}%;border:1px solid #2273b7;background:transparent;cursor:pointer"></button>'
        )
    files = source_candidates(session, inspection)
    source_html = "".join(
        f'<li><button type="button" data-glass-select="{escape(e["path"], quote=True)}:1">{escape(e["path"])}</button></li>'
        for e in files
    )
    return {
        "title": session.target.raw_target,
        "subtitle": "Live UI and matching project sources",
        "health": "Source edits are verified structurally; app rebuild is separate",
        "view_html": '<div style="display:flex;flex-wrap:wrap;gap:24px;padding:20px"><div style="position:relative;max-width:620px;width:100%;align-self:flex-start">'
        + '<img src="/api/media" alt="Active device or Preview screen" style="display:block;width:100%">'
        + "".join(boxes)
        + "</div><aside><h2>Source candidates</h2><ul>"
        + source_html
        + "</ul></aside></div>",
    }


class XcodePreviewDesktopAdapter(DesktopDocumentAdapter):
    target_hint = "Select a Preview view or source file"
    quick_start = [
        ["Target", "Select a widget or view in the existing application window."],
        ["Edit", "Patch project source; rebuild the app to see runtime changes."],
    ]
    android = False

    def __init__(self, session):
        self.session = session
        self._selection = None

    def is_available(self):
        try:
            return len(_windows(self.session, self.android)) == 1
        except GlassError:
            return False

    def open_and_target(self, path, *, sheet=None):
        windows = _windows(self.session, self.android)
        if len(windows) != 1:
            raise GlassError("No unambiguous existing application window")
        return _native_target(windows[0])

    def flush_unsaved_changes(self, target, path):
        # This surface edits disk sources; it never saves or mutates IDE buffers.
        return False

    def read_selection(self, target, path):
        return self._selection

    def inspect_elements(self, target, path):
        return inspect_native_hierarchy(
            target, project_root=project_root(self.session), metro_url=None
        )["elements"]

    def navigate_citation(self, target, path, citation):
        pill = extract_citation(citation, citation)
        try:
            locator = pill.locator if pill else parse_anchor(citation.strip("[]"))
        except GlassError:
            return False
        self._selection = {"label": citation, "locator": locator}
        return True

    def reload_from_disk(self, target, path):
        # Retarget only. Preview auto-refresh/build is owned by Xcode/the project.
        return self.open_and_target(path)

    def visual_anchor(self, session, anchor_id, shot, event, **kwargs):
        anchor = session.anchor()
        anchor.anchor_id = anchor_id
        element = event.get("element") or {}
        identifier = element.get("identifier") or element.get("id")
        if identifier and event.get("capture_mode") != "marquee":
            anchor.locator = {"widget_id": identifier}
            anchor.label = element.get("title") or element.get("label") or identifier
        elif event.get("rect"):
            rect = event["rect"]
            anchor.locator = {
                "bounds": _bounds(
                    [
                        rect["x"],
                        rect["y"],
                        rect["x"] + rect["width"],
                        rect["y"] + rect["height"],
                    ]
                )
            }
            anchor.label = "Selected Preview region"
        anchor.provenance["image_path"] = shot["path"]
        return anchor


class AndroidEmulatorDesktopAdapter(XcodePreviewDesktopAdapter):
    android = True
    target_hint = "Select Android device widgets or a region"

    def inspect_elements(self, target, path):
        inspection = inspect_ui(self.session, images=True)
        width, height = inspection["image_size"]
        host = inspect_native_hierarchy(target, metro_url=None)
        # Device pixels and host points have different origins/scales. Require
        # an AX-declared display viewport with the device's current aspect ratio.
        frames = set()
        for node in host["elements"]:
            description = " ".join(
                str(node.get(k, "")) for k in ("identifier", "title", "label")
            ).lower()
            frame = node["frame"]
            x, y, w, h = (frame[k] for k in ("x", "y", "width", "height"))
            if (
                node.get("role") in {"AXImage", "AXGroup"}
                and any(word in description for word in ("display", "screen", "canvas"))
                and all(math.isfinite(v) for v in (x, y, w, h))
                and min(x, y) >= 0
                and w > 0
                and h > 0
                and abs((w / h) / (width / height) - 1) <= 0.02
            ):
                frames.add((x, y, w, h))
        if len(frames) != 1:
            raise GlassError(
                "Cannot identify an unambiguous Emulator display viewport; use the device studio"
            )
        x, y, w, h = frames.pop()
        self._viewport = (x, y, w, h, width, height)
        return [
            {
                "id": f"android:{n['node_index']}",
                "role": n["class"],
                "label": n["text"],
                "identifier": n["widget_id"],
                "ui_locator": {"node_index": n["node_index"]},
                "ui_node": n,
                "enabled": n["enabled"],
                "interactive": n["clickable"],
                "frame": {
                    "x": x + n["bounds"][0] * w / width,
                    "y": y + n["bounds"][1] * h / height,
                    "width": (n["bounds"][2] - n["bounds"][0]) * w / width,
                    "height": (n["bounds"][3] - n["bounds"][1]) * h / height,
                },
            }
            for n in inspection["nodes"]
        ]

    def visual_anchor(self, session, anchor_id, shot, event, **kwargs):
        anchor = session.anchor()
        anchor.anchor_id = anchor_id
        element = event.get("element") or {}
        # Resolve the current canonical hierarchy, never trust a UI-provided path.
        target = self.open_and_target(None)
        elements = self.inspect_elements(target, None)
        if event.get("capture_mode") == "click":
            matches = [
                e
                for e in elements
                if e["id"] == element.get("id")
                and e["ui_node"] == element.get("ui_node")
            ]
            if len(matches) != 1:
                raise GlassError("Selected Android widget is no longer present")
            anchor.locator = matches[0]["ui_locator"]
            anchor.label = matches[0]["label"] or matches[0]["role"]
        else:
            x, y, w, h, width, height = self._viewport
            rect = event["rect"]
            x1, y1 = (rect["x"] - x) * width / w, (rect["y"] - y) * height / h
            x2, y2 = x1 + rect["width"] * width / w, y1 + rect["height"] * height / h
            if x2 <= 0 or y2 <= 0 or x1 >= width or y1 >= height:
                raise GlassError("Selected region is outside the Android display")
            anchor.locator = {
                "bounds": _bounds(
                    [max(0, x1), max(0, y1), min(width, x2), min(height, y2)]
                )
            }
            anchor.label = "Selected Android region"
        # Build context captures device PNG bytes, not the surrounding host chrome.
        return anchor


def desktop_adapter(session, args):
    if _target(session.target.raw_target)["scheme"] == "android":
        return AndroidEmulatorDesktopAdapter(session)
    return XcodePreviewDesktopAdapter(session)


SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="extended_ui",
    anchor_kind="ui_widget",
    schemes=("android", "xcode-preview"),
    match_target=match_target,
    requires_local_file=False,
    can_export=False,
    whole_label="Active screen",
    target_hint="Select a widget, view, or source file",
    subject_singular="selected widget",
    subject_plural="UI widgets and project sources",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    edit_schemas={"extended_ui": EDIT_SCHEMA},
    default_schema_key="extended_ui",
    grammar="Use patch_source edits with op, file, search, replace. Only supplied source files may change. Search must be exact and unique. Source mapping is ranked evidence; ask when ambiguous. Structural checks do not compile or reload the app.",
    build_context=build_context,
    apply_edits=apply_edits,
    undo=undo,
    revert_to=revert_to,
    revert_all=revert_all,
    save_checkpoint=save_checkpoint,
    studio_state=studio_state,
    studio_media=studio_media,
    desktop_adapter_factory=desktop_adapter,
    needs_visual_evidence=lambda session, anchor, prompt, editing: True,
)

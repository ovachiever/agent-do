"""Shadow-DOM live design canvas HUD, React 18/19 V3 SourceMap bridge, and token-snapped CSS drags."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from functools import cached_property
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
PAGE_EDIT_EXTENSIONS = SOURCE_EXTENSIONS + (".css",)
PAGE_STYLESHEETS = (
    ".design/tokens.css",
    "app/globals.css",
    "src/app/globals.css",
    "src/index.css",
)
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
PAGE_EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "search": {"type": "string"},
                    "replace": {"type": "string"},
                },
                "required": ["file", "search", "replace"],
                "additionalProperties": False,
            },
        },
        "create_files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["file", "content"],
                "additionalProperties": False,
            },
        },
        "summary": {"type": "string"},
    },
    # Strict-schema providers refuse an object whose `required` omits a property.
    "required": ["edits", "create_files", "summary"],
    "additionalProperties": False,
}
PAGE_MODEL_OVERRIDES = frozenset(
    {
        "anthropic/claude-opus-5-5",
        "google/gemini-4-neon",
        "openrouter/openai/gpt-6.2-sol",
        "anthropic/claude-sonnet-5-5",
    }
)
MAX_PAGE_PLAN_ATTEMPTS = 2
PAGE_EDIT_SYSTEM_PROMPT = (
    "You are a senior front-end engineer and visual art director wired to a live design "
    "canvas. The designer is talking to the whole page (and when a live viewport PNG is "
    "attached, you can see the current rendered page directly). Change its source files so "
    "the running app reflects the direction after hot reload. Return JSON only: "
    '{"edits": [{"file": "...", "search": "...", "replace": "..."}], '
    '"create_files": [{"file": "...", "content": "..."}], "summary": "..."}.\n'
    "Edits & Coupled Completeness: `file` is a path exactly as given in a <<<FILE path=...>>> "
    "header. Every `search` is copied verbatim from that file (exact whitespace, at least one "
    "full line) and is long enough to occur exactly once in it. Edits to one file apply in "
    "order. All edits land together or not at all: NEVER add a custom CSS class name or "
    "animation name in JSX/HTML unless you also define its CSS rule and `@keyframes` in an "
    "edited stylesheet (such as `app/globals.css`) or a newly created and imported `.css` "
    "file within the SAME JSON plan (or express it directly with valid Tailwind utilities, "
    "inline `style`, or inline `<svg>`). Use `create_files` only for new files that an edit "
    "imports or renders; never to rewrite a file that exists.\n"
    "Layout Physics & Decorative Layers: inspect the landmark map's `display` and "
    "`gridTemplateColumns` before inserting wrapper nodes. Inside any CSS Grid or Flex "
    "container, every normal-flow direct child occupies a grid cell or flex slot and shifts "
    "sibling columns; any ambient background, canvas, gradient wash, or floating decorative "
    "layer MUST be taken out of normal flow (`pointer-events-none absolute inset-0 "
    "overflow-hidden` inside a `relative isolate` container, with foreground content panels "
    "kept `relative z-10`) so it never displaces layout columns. Render requested "
    "illustrations, motifs, or floating objects as crisp inline `<svg>` vector artwork with "
    "real shapes/gradients rather than empty unstyled `<span>` boxes.\n"
    "Design Baseline vs. Explicit Overrides: by default, use the project's DESIGN.md tokens "
    "(CSS custom properties or their Tailwind classes), semantic grids, `cards_policy` "
    "interactive-only, and 150-220ms UI control transitions. HOWEVER, explicit designer "
    "visual/creative direction ALWAYS overrides default token or motion restraint: if the "
    "designer asks for a specific color, expressive/psychedelic palette, illustration, or "
    "continuous ambient animation, build it vividly and tastefully while keeping interactive "
    "controls legible and usable. Write finished code and copy: no placeholders, lorem "
    "ipsum, TODOs or invented data.\n"
    "Change only what the direction asks for and preserve the rest. `summary` is one short "
    "plain sentence telling the designer what changed."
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

    if kind == "page_prompt":
        return (
            f"[page_prompt] {payload.get('pathname') or ''} "
            f"({len(payload.get('sourceFiles') or [])} mounted files) "
            f'- "{_page_prompt_text(payload)}"'
        )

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


FileState = tuple[Path, "bytes | None", int]


class UndoFrame(list[FileState]):
    """One undoable transaction: `(path, old_bytes, old_mode)` per touched file.

    `old_bytes is None` means the transaction created the file. `page_turn` is set (to the
    HUD turn reference) when the frame came from a `page_prompt`.
    """

    page_turn: dict[str, Any] | None = None


@dataclass
class LiveEditSession:
    """State for live source edits during `design canvas --watch`."""

    project_root: Path
    cwd: Path
    tokens: dict[str, str] = field(default_factory=dict)
    design_path: str | None = None
    undo_stack: list[UndoFrame] = field(default_factory=list)
    page_history: list[dict[str, Any]] = field(default_factory=list)
    patcher: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    browser_eval: Callable[[str], Any] | None = None
    browser_screenshot: Callable[[], dict[str, Any] | None] | None = None
    emit: Callable[[str, bool], None] | None = None
    creds_hydrated: bool = False
    last_model_used: str | None = None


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


def _page_editable_path(candidate: Path, roots: list[Path]) -> Path | None:
    """Resolve a page-edit target (existing or new) inside an allowed root, else None."""
    if candidate.suffix not in PAGE_EDIT_EXTENSIONS:
        return None
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved.suffix not in PAGE_EDIT_EXTENSIONS:
        return None
    for root in roots:
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        if SKIPPED_SOURCE_DIRS.isdisjoint(rel.parts) and not _is_rejected_path(rel):
            return resolved
        return None
    return None


def split_source_location(raw: str) -> tuple[str, int | None]:
    """Strip chained RSC/bundler URI prefixes and a trailing `:line(:col)` from an overlay sourceFile."""
    text = unquote(str(raw or "").strip())
    for _ in range(4):
        prev = text
        text = re.sub(r"^(?:about|rsc)://React/[^/]+/", "", text, flags=re.IGNORECASE)
        text = re.sub(
            r"^(?:webpack-internal:///|turbopack:///|webpack://[^/]*/|webpack://|vite://[^/]*/|file://)",
            "",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"^(?:\([^)]+\)/)+", "", text)
        while text.startswith("./"):
            text = text[2:]
        if text == prev:
            break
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


class _SourceScan:
    """A project's source files, walked once and read at most once each."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self._texts: dict[Path, str] = {}

    @cached_property
    def files(self) -> list[Path]:
        return list(_iter_source_files(self.project_root))

    def text(self, path: Path) -> str:
        if path not in self._texts:
            try:
                self._texts[path] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                self._texts[path] = ""
        return self._texts[path]


def _find_component_file(comp: str, scan: _SourceScan, roots: list[Path]) -> ResolvedSource | None:
    stems = {comp, _kebab(comp)}
    definition = re.compile(
        r"(?:function\s+" + re.escape(comp) + r"\b|(?:const|let|var|class)\s+" + re.escape(comp) + r"\b)"
    )
    for path in scan.files:
        stem = path.name.split(".", 1)[0]
        if stem in stems:
            hit = _contained_file(path, roots)
            if hit is not None:
                return ResolvedSource(hit, None, "component-file")
    for path in scan.files:
        text = scan.text(path)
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


def _layout_candidates(pathname: str, project_root: Path) -> list[Path]:
    """Next.js App Router layouts wrapping `pathname`, outermost first."""
    segments = [seg for seg in str(pathname or "/").split("?", 1)[0].split("/") if seg]
    out: list[Path] = []
    for app_dir in ("app", "src/app"):
        base = project_root / app_dir
        for depth in range(len(segments) + 1):
            directory = base.joinpath(*segments[:depth])
            out.extend(directory / f"layout{ext}" for ext in SOURCE_EXTENSIONS)
    return out


def _locate_raw_source(
    raw: str, project_root: Path, cwd: Path, roots: list[Path]
) -> tuple[Path, int | None] | None:
    """Find the project file an overlay `sourceFile` names, with its line when present."""
    rel, line = split_source_location(raw)
    if not rel:
        return None
    git_top = _git_toplevel(project_root)
    bases = [project_root, cwd]
    if git_top is not None:
        bases.append(git_top)
    bases.extend([project_root / "src", project_root / "app"])
    rel_path = Path(rel)
    candidates = [rel_path] if rel_path.is_absolute() else [b / rel_path for b in bases]
    if rel_path.is_absolute():
        # Bundlers sometimes emit project-relative paths with a leading slash.
        candidates.extend(b / rel.lstrip("/") for b in bases)
    for candidate in candidates:
        hit = _contained_file(candidate, roots)
        if hit is not None:
            return hit, line
    return None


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

    raw_sources: list[str] = []
    if isinstance(payload.get("sourceFile"), str):
        raw_sources.append(payload["sourceFile"])
    for element in payload.get("elements") or []:
        if isinstance(element, dict) and isinstance(element.get("sourceFile"), str):
            raw_sources.append(element["sourceFile"])
    od = payload.get("orderDiff")
    if isinstance(od, dict) and isinstance(od.get("containerSourceFile"), str):
        raw_sources.append(od["containerSourceFile"])

    for raw in raw_sources:
        located = _locate_raw_source(raw, project_root, cwd, roots)
        if located is not None:
            return ResolvedSource(located[0], located[1], "sourceFile")

    spec = _primitive_specifier(payload.get("primitive"))
    if spec:
        for candidate in resolve_module_specifier(spec, project_root):
            hit = _contained_file(candidate, roots)
            if hit is not None:
                return ResolvedSource(hit, None, "primitive")

    scan = _SourceScan(project_root)
    for comp in _component_names(payload):
        found = _find_component_file(comp, scan, roots)
        if found is not None:
            return found

    pathname = payload.get("pathname")
    if isinstance(pathname, str):
        for candidate in _route_candidates(pathname, project_root):
            hit = _contained_file(candidate, roots)
            if hit is not None:
                return ResolvedSource(hit, None, "route")
    return None


def resolve_page_source_files(
    payload: dict[str, Any], project_root: Path, cwd: Path
) -> list[Path]:
    """Every editable file behind a `page_prompt`: mounted sources, route, layouts, stylesheets.

    Each `sourceFiles`/`selectedElements` entry contributes its `sourceFile` and its
    Code-Connect `primitive` module; `reactComponents` names are searched only when
    neither resolves.
    """
    project_root = project_root.resolve()
    cwd = cwd.resolve()
    roots = _allowed_roots(project_root, cwd)
    scan = _SourceScan(project_root)
    component_hits: dict[str, ResolvedSource | None] = {}
    found: list[Path] = []

    def add(candidate: Path) -> bool:
        path = _page_editable_path(candidate, roots)
        if path is None or not path.is_file():
            return False
        if path not in found:
            found.append(path)
        return True

    for key in ("sourceFiles", "selectedElements"):
        for entry in payload.get(key) or []:
            if not isinstance(entry, dict):
                continue
            raw = entry.get("sourceFile")
            located = (
                _locate_raw_source(raw, project_root, cwd, roots)
                if isinstance(raw, str)
                else None
            )
            resolved = located is not None and add(located[0])
            spec = _primitive_specifier(entry.get("primitive"))
            if spec and any(add(c) for c in resolve_module_specifier(spec, project_root)):
                resolved = True
            if resolved:
                continue
            for comp in _component_names(entry):
                if comp not in component_hits:
                    component_hits[comp] = _find_component_file(comp, scan, roots)
                hit = component_hits[comp]
                if hit is not None and add(hit.path):
                    break

    pathname = payload.get("pathname")
    if isinstance(pathname, str):
        any(add(c) for c in _route_candidates(pathname, project_root))
        for candidate in _layout_candidates(pathname, project_root):
            add(candidate)
    for rel in PAGE_STYLESHEETS:
        add(project_root / rel)
    return found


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

        role = str(request.get("role") or "code")
        kwargs: dict[str, Any] = {"json_schema": request["schema"]}
        if request.get("images"):
            kwargs["images"] = request["images"]
        if request.get("model_override"):
            kwargs["model_override"] = request["model_override"]
        response = ai_router.llm_call(role, request["messages"], **kwargs)
        session.last_model_used = f"{response.provider}/{response.model}"
        parsed = ai_router._extract_json(response.text)
        if parsed is None:
            raise LiveEditError(f"{role} model returned no JSON edit plan")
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
    if kind == "page_prompt":
        return bool(_page_prompt_text(payload))
    return False


def _page_prompt_text(payload: dict[str, Any]) -> str:
    return str(payload.get("prompt") or payload.get("comment") or "").strip()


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
    `undo_edit` and `page_prompt` packets are barriers: tweaks never merge across them.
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
        if kind == "page_prompt":
            out.append(payload)
            open_tweaks.clear()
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


def build_page_edit_messages(
    payload: dict[str, Any],
    files: list[tuple[str, str]],
    tokens: dict[str, str],
    history: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Messages for one whole-page turn; `files` is `(path, content)` for each mounted file."""
    context_keys = (
        "pathname",
        "title",
        "viewport",
        "sourceFiles",
        "landmarks",
        "selectedElements",
    )
    context = {k: payload.get(k) for k in context_keys if payload.get(k) not in (None, "", [], {})}
    token_lines = "\n".join(f"{name}: {value}" for name, value in sorted(tokens.items()))
    sections = [f"Direction for the whole page: {_page_prompt_text(payload)}"]
    if payload.get("selectedElements"):
        sections.append(
            "The designer attached the elements in `selectedElements`; words like "
            '"this" or "these" refer to them.'
        )
    if history:
        sections.append(
            "Earlier turns in this conversation, oldest first (the files below already "
            f"include them):\n{json.dumps(history, indent=2)}"
        )
    sections.append(f"Live page blueprint:\n{json.dumps(context, indent=2, default=str)}")
    sections.append(f"DESIGN.md tokens:\n{token_lines or '(none declared)'}")
    sections.extend(
        f'<<<FILE path="{path}">>>\n{content}\n<<<END_FILE>>>' for path, content in files
    )
    return [
        {"role": "system", "content": PAGE_EDIT_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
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


def _stage_bytes(path: Path, data: bytes, mode: int) -> str:
    """Write `data` to a synced sibling temp file, ready for os.replace onto `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".agent-do-tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return tmp_name


def write_transaction(writes: list[FileState]) -> UndoFrame:
    """Put every file in the given state, all or nothing, and return the frame that reverts it.

    `None` bytes means the file must not exist. Every new file is staged beside its target
    before the first one is replaced; if a replacement then fails, the files already
    replaced are put back. The frame lists files in reverse write order, so reverting
    removes a created file only after the files that import it are restored.
    """
    before = UndoFrame()
    for path, _, mode in writes:
        if path.exists():
            before.append((path, path.read_bytes(), stat.S_IMODE(path.stat().st_mode)))
        else:
            before.append((path, None, mode))
    staged: list[str | None] = []
    done = 0
    try:
        for path, data, mode in writes:
            staged.append(None if data is None else _stage_bytes(path, data, mode))
        for (path, _, _), tmp_name in zip(writes, staged):
            if tmp_name is None:
                path.unlink(missing_ok=True)
            else:
                os.replace(tmp_name, path)
            done += 1
    except BaseException:
        for tmp_name in staged[done:]:
            if tmp_name is not None:
                Path(tmp_name).unlink(missing_ok=True)
        if done:
            write_transaction(before[:done][::-1])
        raise
    before.reverse()
    return before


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


def _files_label(rels: list[str]) -> str:
    return rels[0] if len(rels) == 1 else f"{len(rels)} files"


def _undo_last(session: LiveEditSession) -> dict[str, Any]:
    if not session.undo_stack:
        _push_hud(session, "setLiveStatus", {"state": "idle", "message": "Nothing to undo", "canUndo": False})
        _emit(session, "[live_edit] Nothing to undo")
        return {"action": "undo", "ok": False, "reason": "empty"}
    frame = session.undo_stack[-1]
    write_transaction(frame)
    session.undo_stack.pop()
    rels = [_rel(path, session) for path, _, _ in frame]
    label = _files_label(rels)
    can_undo = bool(session.undo_stack)
    status = {"state": "saved", "message": "Reverted " + label, "canUndo": can_undo}
    if frame.page_turn is not None:
        session.page_history.pop()
        status.update(frame.page_turn, reverted=True)
    _push_hud(session, "setLiveStatus", status)
    detail = "" if len(rels) == 1 else ": " + ", ".join(rels)
    _emit(session, f"[live_edit] Reverted {label}{detail}")
    return {"action": "undo", "ok": True, "files": rels, "canUndo": can_undo}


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
            "schema": LIVE_EDIT_SCHEMA,
        }
    )
    if not isinstance(plan, dict):
        raise LiveEditError("edit plan must be a JSON object")
    updated = apply_search_replace(content, plan.get("edits"), target.line)
    session.undo_stack.append(
        write_transaction([(target.path, updated.encode("utf-8"), old_mode)])
    )
    summary = str(plan.get("summary") or "source updated").strip()
    _push_hud(
        session,
        "onLiveApplied",
        {"file": rel, "summary": summary, "clearSelector": payload.get("elementPath"), "canUndo": True},
    )
    _push_hud(session, "setLiveStatus", {"state": "saved", "message": "Saved " + rel, "canUndo": True})
    _emit(session, f"[live_edit] Updated {rel}: {summary}")
    return {"action": "edit", "ok": True, "file": rel, "summary": summary, "tier": target.tier}


class UnresolvedCssClassesError(LiveEditError):
    """Raised when JSX/HTML adds custom CSS classes with no stylesheet definition in the transaction."""


_TAILWIND_COLORS = frozenset(
    {
        "slate",
        "gray",
        "zinc",
        "neutral",
        "stone",
        "red",
        "orange",
        "amber",
        "yellow",
        "lime",
        "green",
        "emerald",
        "teal",
        "cyan",
        "sky",
        "blue",
        "indigo",
        "violet",
        "purple",
        "fuchsia",
        "pink",
        "rose",
    }
)
_TAILWIND_SHADES = frozenset(
    {"50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950"}
)
_TAILWIND_SEMANTIC_COLORS = frozenset(
    {
        "inherit",
        "current",
        "transparent",
        "black",
        "white",
        "background",
        "foreground",
        "card",
        "card-foreground",
        "popover",
        "popover-foreground",
        "primary",
        "primary-foreground",
        "secondary",
        "secondary-foreground",
        "muted",
        "muted-foreground",
        "accent",
        "accent-foreground",
        "destructive",
        "destructive-foreground",
        "border",
        "input",
        "ring",
        "surface",
        "on-surface",
        "canvas",
        "sheet",
        "ink",
        "rule",
        "subtle",
        "brand",
        "success",
        "warning",
        "danger",
        "info",
    }
)
_TAILWIND_EXACT_UTILITIES = frozenset(
    {
        "block",
        "inline-block",
        "inline",
        "flex",
        "inline-flex",
        "table",
        "inline-table",
        "table-caption",
        "table-cell",
        "table-column",
        "table-column-group",
        "table-footer-group",
        "table-header-group",
        "table-row-group",
        "table-row",
        "flow-root",
        "grid",
        "inline-grid",
        "contents",
        "list-item",
        "hidden",
        "static",
        "fixed",
        "absolute",
        "relative",
        "sticky",
        "isolate",
        "isolation-auto",
        "visible",
        "invisible",
        "collapse",
        "truncate",
        "antialiased",
        "subpixel-antialiased",
        "italic",
        "not-italic",
        "underline",
        "overline",
        "line-through",
        "no-underline",
        "uppercase",
        "lowercase",
        "capitalize",
        "normal-case",
        "sr-only",
        "not-sr-only",
        "container",
        "prose",
        "group",
        "peer",
        "border",
        "rounded",
        "shadow",
        "ring",
        "outline",
        "blur",
        "drop-shadow",
        "grayscale",
        "invert",
        "sepia",
        "backdrop-blur",
        "backdrop-grayscale",
        "backdrop-invert",
        "backdrop-sepia",
        "transition",
        "transform",
        "transform-gpu",
        "transform-none",
        "resize",
        "grow",
        "shrink",
        "border-collapse",
        "border-separate",
        "table-auto",
        "table-fixed",
        "tabular-nums",
        "lining-nums",
        "oldstyle-nums",
        "proportional-nums",
        "slashed-zero",
        "ordinal",
        "diagonal-fractions",
        "stacked-fractions",
        "normal-nums",
    }
)
_TAILWIND_BUILTIN_ANIMATIONS = frozenset(
    {"animate-none", "animate-spin", "animate-ping", "animate-pulse", "animate-bounce"}
)
_TAILWIND_COLOR_PREFIXES = (
    "bg-",
    "from-",
    "via-",
    "to-",
    "fill-",
    "stroke-",
    "ring-",
    "divide-",
    "accent-",
    "caret-",
    "decoration-",
)
_TAILWIND_BG_KEYWORDS = frozenset(
    {
        "none",
        "auto",
        "cover",
        "contain",
        "fixed",
        "local",
        "scroll",
        "clip-border",
        "clip-padding",
        "clip-content",
        "clip-text",
        "origin-border",
        "origin-padding",
        "origin-content",
        "bottom",
        "center",
        "left",
        "left-bottom",
        "left-top",
        "right",
        "right-bottom",
        "right-top",
        "top",
        "repeat",
        "no-repeat",
        "repeat-x",
        "repeat-y",
        "repeat-round",
        "repeat-space",
        "radial",
        "conic",
    }
)
_TAILWIND_STRUCTURAL_PREFIXES = (
    "p-",
    "px-",
    "py-",
    "pt-",
    "pr-",
    "pb-",
    "pl-",
    "ps-",
    "pe-",
    "m-",
    "mx-",
    "my-",
    "mt-",
    "mr-",
    "mb-",
    "ml-",
    "ms-",
    "me-",
    "space-x-",
    "space-y-",
    "w-",
    "min-w-",
    "max-w-",
    "h-",
    "min-h-",
    "max-h-",
    "size-",
    "gap-",
    "inset-",
    "top-",
    "right-",
    "bottom-",
    "left-",
    "start-",
    "end-",
    "z-",
    "flex-",
    "grow-",
    "shrink-",
    "basis-",
    "order-",
    "grid-cols-",
    "grid-rows-",
    "grid-flow-",
    "col-",
    "row-",
    "auto-cols-",
    "auto-rows-",
    "justify-",
    "items-",
    "content-",
    "self-",
    "place-",
    "aspect-",
    "columns-",
    "break-",
    "box-",
    "float-",
    "clear-",
    "object-",
    "overflow-",
    "overscroll-",
    "font-",
    "text-",
    "tracking-",
    "leading-",
    "line-clamp-",
    "list-",
    "underline-offset-",
    "indent-",
    "align-",
    "whitespace-",
    "wrap-",
    "hyphens-",
    "rounded-",
    "border-",
    "outline-",
    "shadow-",
    "inset-shadow-",
    "inset-ring-",
    "text-shadow-",
    "opacity-",
    "mix-blend-",
    "bg-blend-",
    "blur-",
    "brightness-",
    "contrast-",
    "drop-shadow-",
    "grayscale-",
    "hue-rotate-",
    "invert-",
    "saturate-",
    "sepia-",
    "backdrop-",
    "border-spacing-",
    "caption-",
    "transition-",
    "duration-",
    "ease-",
    "delay-",
    "scale-",
    "rotate-",
    "translate-",
    "skew-",
    "origin-",
    "appearance-",
    "cursor-",
    "pointer-events-",
    "resize-",
    "scroll-",
    "snap-",
    "touch-",
    "select-",
    "will-change-",
    "forced-color-adjust-",
    "scheme-",
    "mask-",
    "perspective-",
    "backface-",
    "transform-",
)
_CLASS_ATTR_LITERAL_RE = re.compile(
    r"""\b(?:className|class)\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.DOTALL,
)
_CLASS_ATTR_EXPR_RE = re.compile(
    r"""\b(?:className|class)\s*=\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}""",
    re.DOTALL,
)
_STRING_IN_EXPR_RE = re.compile(r"""(?:"([^"\\]*(?:\\.[^"\\]*)*)"|'([^'\\]*(?:\\.[^'\\]*)*)')""")
_TEMPLATE_IN_EXPR_RE = re.compile(r"`([^`]*)`", re.DOTALL)
_VALID_CLASS_TOKEN_RE = re.compile(r"^[!-]?[A-Za-z_\[][A-Za-z0-9_:/.\[\]%(),#+-]*$")


def _split_class_tokens(chunk: str) -> set[str]:
    out: set[str] = set()
    for raw in chunk.split():
        tok = raw.strip()
        if len(tok) < 2 or "${" in tok:
            continue
        if _VALID_CLASS_TOKEN_RE.match(tok):
            out.add(tok)
    return out


def _extract_markup_classes(text: str) -> set[str]:
    """Extract literal CSS class tokens from JSX/HTML className and class attributes."""
    found: set[str] = set()
    for match in _CLASS_ATTR_LITERAL_RE.finditer(text):
        val = match.group(1) if match.group(1) is not None else (match.group(2) or "")
        found.update(_split_class_tokens(val))
    for match in _CLASS_ATTR_EXPR_RE.finditer(text):
        expr = match.group(1) or ""
        for str_match in _STRING_IN_EXPR_RE.finditer(expr):
            lit = str_match.group(1) if str_match.group(1) is not None else (str_match.group(2) or "")
            found.update(_split_class_tokens(lit))
        for tpl_match in _TEMPLATE_IN_EXPR_RE.finditer(expr):
            tpl = tpl_match.group(1) or ""
            for sub in re.findall(r"\$\{([^{}]*)\}", tpl):
                for str_match in _STRING_IN_EXPR_RE.finditer(sub):
                    lit = (
                        str_match.group(1)
                        if str_match.group(1) is not None
                        else (str_match.group(2) or "")
                    )
                    found.update(_split_class_tokens(lit))
            static_only = re.sub(r"\$\{[^{}]*\}", " ", tpl)
            found.update(_split_class_tokens(static_only))
    return found


def _strip_tailwind_variants_and_opacity(token: str) -> str:
    """Reduce `lg:hover:!bg-fuchsia-500/30` to its core utility `bg-fuchsia-500`."""
    depth = 0
    last_colon = -1
    for idx, ch in enumerate(token):
        if ch == "[":
            depth += 1
        elif ch == "]" and depth > 0:
            depth -= 1
        elif ch == ":" and depth == 0:
            last_colon = idx
    core = token[last_colon + 1 :] if last_colon >= 0 else token
    if core.startswith("!"):
        core = core[1:]
    if core.startswith("-") and not core.startswith("--"):
        core = core[1:]
    # Strip `/opacity` only outside arbitrary `[...]` segments.
    depth = 0
    for idx, ch in enumerate(core):
        if ch == "[":
            depth += 1
        elif ch == "]" and depth > 0:
            depth -= 1
        elif ch == "/" and depth == 0:
            core = core[:idx]
            break
    return core


def _is_tailwind_color_value(suffix: str) -> bool:
    if suffix in _TAILWIND_SEMANTIC_COLORS:
        return True
    if "-" in suffix:
        family, shade = suffix.rsplit("-", 1)
        if family in _TAILWIND_COLORS and shade in _TAILWIND_SHADES:
            return True
    return False


def _is_tailwind_utility(token: str, defined_symbols: set[str]) -> bool:
    """Return True if `token` is a defined CSS class/utility or valid Tailwind v3/v4 utility."""
    if token in defined_symbols:
        return True
    core = _strip_tailwind_variants_and_opacity(token)
    if not core:
        return True
    if core in defined_symbols or ("[" in core and "]" in core):
        return True
    if core in _TAILWIND_EXACT_UTILITIES or core in _TAILWIND_BUILTIN_ANIMATIONS:
        return True
    if core.startswith(("group/", "peer/")):
        return True
    if core.startswith("animate-"):
        return False
    for prefix in _TAILWIND_COLOR_PREFIXES:
        if core.startswith(prefix):
            suffix = core[len(prefix) :]
            if _is_tailwind_color_value(suffix):
                return True
            if prefix == "bg-":
                if (
                    suffix in _TAILWIND_BG_KEYWORDS
                    or suffix.startswith(
                        ("gradient-to-", "linear-to-", "blend-", "size-", "position-")
                    )
                    or re.match(r"^linear-\d+$", suffix)
                ):
                    return True
            elif prefix == "ring-":
                if suffix in {"0", "1", "2", "4", "8", "inset"} or suffix.startswith("offset-"):
                    return True
            elif prefix == "divide-":
                if suffix in {"x", "y", "solid", "dashed", "dotted", "double", "none", "x-reverse", "y-reverse"} or re.match(r"^[xy]-\d+$", suffix):
                    return True
            elif prefix == "stroke-":
                if suffix in {"0", "1", "2", "3"}:
                    return True
            elif prefix == "decoration-":
                if suffix in {"solid", "double", "dotted", "dashed", "wavy", "auto", "from-font", "0", "1", "2", "4", "8"}:
                    return True
            elif prefix in ("from-", "via-", "to-"):
                if re.match(r"^\d+%$", suffix):
                    return True
            return False
    return core.startswith(_TAILWIND_STRUCTURAL_PREFIXES)


def _register_css_var_utilities(var_name: str, symbols: set[str]) -> None:
    """Map Tailwind v4 `@theme` / DESIGN.md custom properties onto generated utility classes."""
    clean = var_name.lstrip("-")
    if clean.endswith("-lch"):
        clean = clean[:-4]
    for prefix in ("color-", "colors-"):
        if clean.startswith(prefix):
            stem = clean[len(prefix) :]
            if stem:
                for util in (
                    "bg",
                    "text",
                    "border",
                    "ring",
                    "outline",
                    "fill",
                    "stroke",
                    "from",
                    "via",
                    "to",
                    "divide",
                    "decoration",
                    "accent",
                    "caret",
                    "shadow",
                ):
                    symbols.add(f"{util}-{stem}")
            return
    if clean.startswith("font-"):
        symbols.add(clean)
        return
    if clean.startswith("animate-"):
        symbols.add(clean)
        return
    if clean.startswith("radius-"):
        symbols.add("rounded-" + clean[len("radius-") :])
        return
    if clean.startswith("shadow-"):
        symbols.add(clean)
        return
    for sp_prefix in ("space-", "spacing-"):
        if clean.startswith(sp_prefix):
            stem = clean[len(sp_prefix) :]
            if stem:
                for util in (
                    "p",
                    "px",
                    "py",
                    "pt",
                    "pr",
                    "pb",
                    "pl",
                    "ps",
                    "pe",
                    "m",
                    "mx",
                    "my",
                    "mt",
                    "mr",
                    "mb",
                    "ml",
                    "ms",
                    "me",
                    "gap",
                    "gap-x",
                    "gap-y",
                    "space-x",
                    "space-y",
                    "w",
                    "h",
                    "size",
                    "inset",
                ):
                    symbols.add(f"{util}-{stem}")
            return


def _extract_css_symbols(css_text: str, symbols: set[str]) -> None:
    stripped = re.sub(r"/\*.*?\*/", " ", css_text, flags=re.DOTALL)
    for match in re.finditer(r"\.([A-Za-z_-](?:[A-Za-z0-9_-]|\\.)*)", stripped):
        raw_cls = match.group(1).replace("\\", "")
        if raw_cls:
            symbols.add(raw_cls)
    for match in re.finditer(r"@utility\s+([A-Za-z_-][A-Za-z0-9_-]*)", stripped):
        symbols.add(match.group(1))
    for match in re.finditer(r"--([A-Za-z0-9_-]+)\s*:", stripped):
        _register_css_var_utilities(match.group(1), symbols)


def _iter_project_css_files(project_root: Path):
    for dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in SKIPPED_SOURCE_DIRS and (d == ".design" or not d.startswith("."))
        )
        for filename in sorted(filenames):
            if filename.endswith(".css"):
                yield Path(dirpath) / filename


def find_unresolved_custom_classes(
    *,
    before_markup: dict[Path, str],
    after_markup: dict[Path, str],
    candidate_css: dict[Path, str],
    project_root: Path,
    tokens: dict[str, str],
) -> list[str]:
    """Return sorted newly added JSX/HTML class tokens lacking CSS or Tailwind definitions."""
    added_tokens: set[str] = set()
    preexisting_tokens: set[str] = set()
    for path, before_text in before_markup.items():
        preexisting_tokens.update(_extract_markup_classes(before_text))
    for path, after_text in after_markup.items():
        before_set = _extract_markup_classes(before_markup.get(path, ""))
        after_set = _extract_markup_classes(after_text)
        added_tokens.update(after_set - before_set)

    added_tokens -= preexisting_tokens
    if not added_tokens:
        return []

    symbols: set[str] = set(preexisting_tokens)
    for tok_name in tokens:
        _register_css_var_utilities(tok_name, symbols)

    seen_css: set[Path] = set()
    for css_path, css_text in candidate_css.items():
        resolved_css = css_path.resolve()
        seen_css.add(resolved_css)
        _extract_css_symbols(css_text, symbols)
    for css_path in _iter_project_css_files(project_root):
        resolved_css = css_path.resolve()
        if resolved_css in seen_css:
            continue
        try:
            _extract_css_symbols(resolved_css.read_text(encoding="utf-8"), symbols)
        except (OSError, UnicodeDecodeError):
            continue
    for after_text in after_markup.values():
        for style_block in re.findall(r"<style\b[^>]*>(.*?)</style>", after_text, flags=re.DOTALL | re.IGNORECASE):
            _extract_css_symbols(style_block, symbols)
    for tw_cfg in ("tailwind.config.ts", "tailwind.config.js", "tailwind.config.mjs", "tailwind.config.cjs"):
        cfg_path = project_root / tw_cfg
        if cfg_path.is_file():
            try:
                cfg_text = cfg_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                cfg_text = ""
            for key_match in re.finditer(r"""['"]([a-zA-Z][a-zA-Z0-9_-]*)['"]\s*:""", cfg_text):
                stem = key_match.group(1)
                for util in ("bg", "text", "border", "ring", "font", "animate", "rounded", "shadow", "p", "m", "gap"):
                    symbols.add(f"{util}-{stem}")

    return sorted(tok for tok in added_tokens if not _is_tailwind_utility(tok, symbols))


def _page_turn_ref(payload: dict[str, Any]) -> dict[str, Any]:
    """The HUD's id for a page turn, echoed back so replies land on the right history row."""
    turn_id = payload.get("turnId")
    return {} if turn_id is None else {"turnId": turn_id}


def _page_plan_path(raw: Any, labels: dict[str, Path], roots: list[Path]) -> Path:
    """Map a path from a page edit plan to an editable project file (existing or new)."""
    text = raw.strip() if isinstance(raw, str) else ""
    if text in labels:
        return labels[text]
    rel = Path(text)
    candidates = [rel] if rel.is_absolute() else [root / rel for root in roots]
    allowed = [p for p in (_page_editable_path(c, roots) for c in candidates) if p is not None]
    if not allowed:
        raise LiveEditError(f"{text or '(empty path)'} is not an editable source file in this project")
    for path in allowed:
        if path.is_file():
            return path
    return next((p for p in allowed if p.parent.is_dir()), allowed[0])


def plan_page_writes(
    plan: dict[str, Any],
    labels: dict[str, Path],
    session: LiveEditSession,
    line_hints: dict[Path, int] | None = None,
) -> list[FileState]:
    """Validate a whole page edit plan and compute its file buffers without writing anything."""
    edits = plan.get("edits") or []
    creates = plan.get("create_files") or []
    if not isinstance(edits, list) or not isinstance(creates, list):
        raise LiveEditError("edit plan `edits` and `create_files` must be lists")
    if not edits and not creates:
        summary = str(plan.get("summary") or "").strip()
        raise LiveEditError("edit plan contains no edits" + (f": {summary}" if summary else ""))
    roots = _allowed_roots(session.project_root, session.cwd)

    created: dict[Path, bytes] = {}
    for entry in creates:
        content = entry.get("content") if isinstance(entry, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LiveEditError("create_files entries need a file path and non-empty content")
        path = _page_plan_path(entry.get("file"), labels, roots)
        rel = _rel(path, session)
        if path in created:
            raise LiveEditError(f"{rel} is created twice in one plan")
        if path.exists():
            raise LiveEditError(f"{rel} already exists and cannot be created")
        created[path] = content.encode("utf-8")

    grouped: dict[Path, list[dict[str, Any]]] = {}
    for edit in edits:
        if not isinstance(edit, dict):
            raise LiveEditError("edit entries must be objects with file/search/replace")
        path = _page_plan_path(edit.get("file"), labels, roots)
        if not path.is_file():
            raise LiveEditError(f"{_rel(path, session)} does not exist")
        grouped.setdefault(path, []).append(edit)

    updated: list[FileState] = []
    before_markup: dict[Path, str] = {}
    after_markup: dict[Path, str] = {}
    candidate_css: dict[Path, str] = {}
    for path, data in created.items():
        decoded = data.decode("utf-8")
        if path.suffix == ".css":
            candidate_css[path] = decoded
        else:
            after_markup[path] = decoded

    for path, file_edits in grouped.items():
        rel = _rel(path, session)
        try:
            content = path.read_bytes().decode("utf-8")
            text = apply_search_replace(content, file_edits, (line_hints or {}).get(path))
        except UnicodeDecodeError as exc:
            raise LiveEditError(f"{rel} is not UTF-8 text") from exc
        except LiveEditError as exc:
            raise LiveEditError(f"{rel}: {exc}") from exc
        if path.suffix == ".css":
            candidate_css[path] = text
        else:
            before_markup[path] = content
            after_markup[path] = text
        updated.append((path, text.encode("utf-8"), stat.S_IMODE(path.stat().st_mode)))

    unresolved = find_unresolved_custom_classes(
        before_markup=before_markup,
        after_markup=after_markup,
        candidate_css=candidate_css,
        project_root=session.project_root.resolve(),
        tokens=session.tokens,
    )
    if unresolved:
        missing_list = ", ".join("." + cls for cls in unresolved)
        raise UnresolvedCssClassesError(
            f"Unresolved custom CSS classes added in JSX without matching stylesheet rules: "
            f"{missing_list}. Define every custom class and @keyframes in an edited .css file "
            f"(such as app/globals.css) or a created & imported .css file in the same JSON plan, "
            f"or use valid Tailwind utilities / inline styles / inline <svg>."
        )

    # New modules and stylesheets land before the components that use them.
    updated.sort(key=lambda state: state[0].suffix != ".css")
    return [(path, data, 0o644) for path, data in created.items()] + updated


def _validated_page_model_override(payload: dict[str, Any]) -> str | None:
    raw = str(payload.get("model") or "").strip()
    return raw if raw in PAGE_MODEL_OVERRIDES else None


def _is_repairable_page_plan_error(exc: LiveEditError) -> bool:
    if isinstance(exc, UnresolvedCssClassesError):
        return True
    msg = str(exc)
    return "not found verbatim" in msg or "does not exist" in msg


def _capture_hud_free_viewport(session: LiveEditSession) -> list[dict[str, Any]]:
    if session.browser_screenshot is None:
        return []
    try:
        image = session.browser_screenshot()
    except Exception:  # noqa: BLE001 - screenshot eyes are best effort
        return []
    if isinstance(image, dict) and image.get("base64"):
        return [image]
    return []


def _apply_page_prompt(payload: dict[str, Any], session: LiveEditSession) -> dict[str, Any]:
    prompt = _page_prompt_text(payload)
    turn = _page_turn_ref(payload)
    session.last_model_used = None
    labels: dict[str, Path] = {}
    files: list[tuple[str, str]] = []
    for path in resolve_page_source_files(payload, session.project_root, session.cwd):
        try:
            content = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        # Two roots can give two files the same relative path; the second keeps its full path.
        label = _rel(path, session)
        label = path.as_posix() if label in labels else label
        labels[label] = path
        files.append((label, content))
    if not files:
        raise LiveEditError("could not resolve any source files for this page")
    _push_hud(
        session,
        "setLiveStatus",
        {
            "state": "applying",
            "message": f"Editing page ({len(files)} mounted file{'' if len(files) == 1 else 's'})...",
            "canUndo": bool(session.undo_stack),
            **turn,
        },
    )
    project_root, cwd = session.project_root.resolve(), session.cwd.resolve()
    roots = _allowed_roots(project_root, cwd)
    line_hints: dict[Path, int] = {}
    for element in payload.get("selectedElements") or []:
        raw = element.get("sourceFile") if isinstance(element, dict) else None
        located = _locate_raw_source(raw, project_root, cwd, roots) if isinstance(raw, str) else None
        if located is not None and located[1] is not None:
            line_hints.setdefault(located[0], located[1])

    images = _capture_hud_free_viewport(session)
    model_override = _validated_page_model_override(payload)
    messages = build_page_edit_messages(payload, files, session.tokens, session.page_history)
    patcher = session.patcher or _llm_patcher(session)

    writes: list[FileState] | None = None
    plan: dict[str, Any] = {}
    last_plan_err: LiveEditError | None = None
    for attempt in range(MAX_PAGE_PLAN_ATTEMPTS):
        req: dict[str, Any] = {
            "role": "page_edit",
            "payload": payload,
            "files": files,
            "tokens": session.tokens,
            "messages": list(messages),
            "schema": PAGE_EDIT_SCHEMA,
        }
        if images:
            req["images"] = images
        if model_override:
            req["model_override"] = model_override
        try:
            candidate_plan = patcher(req)
        except AssertionError:
            # Single-plan unit-test mocks raise AssertionError when their queue ends on retry.
            if attempt > 0 and last_plan_err is not None:
                raise last_plan_err from None
            raise
        if not isinstance(candidate_plan, dict):
            raise LiveEditError("edit plan must be a JSON object")
        plan = candidate_plan
        try:
            writes = plan_page_writes(plan, labels, session, line_hints)
            break
        except LiveEditError as exc:
            last_plan_err = exc
            if attempt + 1 >= MAX_PAGE_PLAN_ATTEMPTS or not _is_repairable_page_plan_error(exc):
                raise
            _push_hud(
                session,
                "setLiveStatus",
                {
                    "state": "applying",
                    "message": "Completing coupled styles & edits...",
                    "canUndo": bool(session.undo_stack),
                    **turn,
                },
            )
            messages = list(messages) + [
                {"role": "assistant", "content": json.dumps(plan)},
                {
                    "role": "user",
                    "content": (
                        "Your edit plan failed pre-write validation and was NOT written to disk:\n"
                        f"{exc}\n\n"
                        "Return a complete corrected JSON plan against the original <<<FILE>>> "
                        "contents above. Ensure every custom CSS class or @keyframes referenced "
                        "in JSX is defined in an edited or newly created .css file in this same "
                        "plan (or expressed with valid Tailwind utilities / inline style / inline "
                        "<svg>), and every `search` block matches verbatim."
                    ),
                },
            ]

    assert writes is not None
    frame = write_transaction(writes)
    frame.page_turn = turn
    session.undo_stack.append(frame)
    rels = [_rel(path, session) for path, _, _ in writes]
    summary = str(plan.get("summary") or "page updated").strip()
    session.page_history.append({"prompt": prompt, "files": rels, "summary": summary})

    label = _files_label(rels)
    applied_payload: dict[str, Any] = {
        "files": rels,
        "summary": summary,
        "prompt": prompt,
        "canUndo": True,
        **turn,
    }
    if session.last_model_used:
        applied_payload["model"] = session.last_model_used
    _push_hud(session, "onLiveApplied", applied_payload)
    _push_hud(session, "setLiveStatus", {"state": "saved", "message": "Saved " + label, "canUndo": True})
    model_note = f" [{session.last_model_used}]" if session.last_model_used else ""
    _emit(session, f"[live_edit] Updated {', '.join(rels)}{model_note}: {summary}")
    result: dict[str, Any] = {"action": "page_edit", "ok": True, "files": rels, "summary": summary}
    if session.last_model_used:
        result["model"] = session.last_model_used
    return result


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
        if payload.get("kind") == "page_prompt":
            return _apply_page_prompt(payload, session)
        return _apply_edit(payload, session)
    except Exception as exc:  # noqa: BLE001 - errors must never stop the watch loop
        message = str(exc) or exc.__class__.__name__
        _push_hud(
            session,
            "setLiveStatus",
            {
                "state": "error",
                "message": message,
                "canUndo": bool(session.undo_stack),
                **(_page_turn_ref(payload) if payload.get("kind") == "page_prompt" else {}),
            },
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

        def _browser_screenshot() -> dict[str, Any] | None:
            hide_js = (
                "(() => { const h = document.querySelector("
                + json.dumps(HOST_TAG if "HOST_TAG" in globals() else "agent-do-canvas")
                + "); if (!h) return false; h.style.setProperty('visibility', 'hidden', 'important'); return true; })()"
            )
            show_js = (
                "(() => { const h = document.querySelector("
                + json.dumps(HOST_TAG if "HOST_TAG" in globals() else "agent-do-canvas")
                + "); if (h) h.style.removeProperty('visibility'); return true; })()"
            )
            hid = False
            try:
                resp = client.request({"action": "evaluate", "script": hide_js}, timeout=3.0)
                hid = bool((resp or {}).get("result"))
                shot = client.request({"action": "screenshot"}, timeout=10.0)
                b64 = str((shot or {}).get("base64") or "").strip()
                return {"mime_type": "image/png", "base64": b64} if b64 else None
            finally:
                if hid:
                    try:
                        client.request({"action": "evaluate", "script": show_js}, timeout=3.0)
                    except Exception:  # noqa: BLE001
                        pass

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
            browser_screenshot=_browser_screenshot,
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

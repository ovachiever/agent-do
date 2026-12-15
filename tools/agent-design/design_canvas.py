"""Zero-MCP live Shadow-DOM design canvas HUD, React 18/19 V3 SourceMap bridge, and token-snapped CSS drags."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import urlparse
import uuid

from design_browser import DesignError

TOOL = Path(__file__).resolve().parent
ROOT = TOOL.parent.parent
AGENT_BROWSE_BIN = ROOT / "tools" / "agent-browse" / "agent-browse"
OVERLAY_JS_PATH = TOOL / "inspect-overlay.js"
BINDING_NAME = "__agentDoCanvasEmit"
DEFAULT_SESSION = "design-canvas"

try:
    import yaml as _yaml
except ModuleNotFoundError:  # pragma: no cover - stdlib fallback for bare python3
    _yaml = None


def _parse_minimal_yaml(text: str) -> dict[str, Any]:
    """Minimal indentation-aware YAML mapping parser when PyYAML is absent."""
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw_line in text.splitlines():
        stripped_comment = raw_line.split("#", 1)[0].rstrip()
        if not stripped_comment.strip() or stripped_comment.lstrip().startswith("- "):
            continue
        indent = len(stripped_comment) - len(stripped_comment.lstrip(" "))
        line = stripped_comment.strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = key.strip().strip("'\"")
        val = val.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not val:
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            if (val.startswith('"') and val.endswith('"')) or (
                val.startswith("'") and val.endswith("'")
            ):
                val = val[1:-1]
            parent[key] = val
    return root


def _load_yaml_blocks(markdown_text: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    fm_match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", markdown_text, re.DOTALL)
    candidates: list[str] = []
    if fm_match:
        candidates.append(fm_match.group(1))
    for fenced in re.finditer(
        r"```(?:yaml|yml)\s*\n(.*?)```", markdown_text, re.DOTALL | re.IGNORECASE
    ):
        candidates.append(fenced.group(1))
    for block in candidates:
        parsed: Any = None
        if _yaml is not None:
            try:
                parsed = _yaml.safe_load(block)
            except Exception:
                parsed = None
        if parsed is None:
            parsed = _parse_minimal_yaml(block)
        if isinstance(parsed, dict):
            blocks.append(parsed)
    return blocks


def _kebab(value: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", str(value).strip())
    return re.sub(r"[^a-zA-Z0-9-]+", "-", s).strip("-").lower()


def _flatten_token_tree(
    prefix: str,
    node: Any,
    out_tokens: dict[str, str],
    dtcg_lookup: dict[str, str],
    dot_prefix: str = "",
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
        if dot_prefix:
            dtcg_lookup[dot_prefix] = raw_val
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
        next_dot = f"{dot_prefix}.{key_str}" if dot_prefix else key_str
        if isinstance(child, (str, int, float)):
            val_str = str(child).strip()
            out_tokens[f"--{next_prefix}"] = val_str
            dtcg_lookup[next_dot] = val_str
        elif isinstance(child, dict):
            _flatten_token_tree(next_prefix, child, out_tokens, dtcg_lookup, next_dot)


def _resolve_dtcg_refs(
    tokens: dict[str, str], dtcg_lookup: dict[str, str]
) -> dict[str, str]:
    ref_re = re.compile(r"^\{([a-zA-Z0-9_.-]+)\}$")
    resolved: dict[str, str] = {}
    for name, value in tokens.items():
        curr = value
        for _ in range(6):
            match = ref_re.match(curr)
            if not match:
                break
            ref_path = match.group(1)
            if ref_path in dtcg_lookup:
                curr = dtcg_lookup[ref_path]
                continue
            css_candidate = "--" + _kebab(ref_path.replace(".", "-"))
            if css_candidate in tokens:
                curr = tokens[css_candidate]
                continue
            break
        resolved[name] = curr
    return resolved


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
    dtcg_lookup: dict[str, str] = {}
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
        yaml_docs = _load_yaml_blocks(raw_md)
        category_prefixes = {
            "spacing": ("space", "spacing"),
            "space": ("space", "space"),
            "colors": ("color", "colors"),
            "color": ("color", "color"),
            "rounded": ("radius", "rounded"),
            "radius": ("radius", "radius"),
            "radii": ("radius", "radii"),
            "motion": ("motion", "motion"),
        }
        for doc in yaml_docs:
            for key, (css_prefix, dot_root) in category_prefixes.items():
                if isinstance(doc.get(key), dict):
                    _flatten_token_tree(
                        css_prefix, doc[key], tokens, dtcg_lookup, dot_root
                    )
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
                        _flatten_token_tree(
                            "text",
                            sub_val,
                            tokens,
                            dtcg_lookup,
                            f"typography.{sub_key}",
                        )
                    elif low in (
                        "lineheights",
                        "line_height",
                        "line-height",
                        "leading",
                    ) and isinstance(sub_val, dict):
                        _flatten_token_tree(
                            "leading",
                            sub_val,
                            tokens,
                            dtcg_lookup,
                            f"typography.{sub_key}",
                        )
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
                _flatten_token_tree("", raw_tokens, tokens, dtcg_lookup, "tokens")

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

    tokens = _resolve_dtcg_refs(tokens, dtcg_lookup)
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
            f"(session={session}, sink={receipt['sink']})...",
            file=sys.stderr,
            flush=True,
        )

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
                if _is_lock_event(event):
                    return 0
            time.sleep(0.05)
    except KeyboardInterrupt:
        return 0
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)

    return 0

"""Drop-in Glass surface contracts, discovery, and the shared loopback studio.

Plugins export SURFACE_ADAPTER or SURFACE_ADAPTERS. Importing a plugin must not
open documents, start services, or call models. All work belongs in its hooks.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
import copy
import importlib
import importlib.util
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
from typing import Any, Callable
from urllib.parse import SplitResult, parse_qs, quote, unquote, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import webbrowser

from glass_core import (
    ANCHOR_KINDS,
    CitationPill,
    GlassAnchor,
    GlassError,
    GlassTarget,
    extract_citations,
)


@dataclass
class GlassSurfaceAdapter:
    kind: str
    anchor_kind: str
    suffixes: tuple[str, ...] = ()
    schemes: tuple[str, ...] = ()
    match_target: Callable[[str, SplitResult], GlassTarget | str | None] | None = None
    requires_local_file: bool = True
    allows_package_dir: bool = False
    can_export: bool = True
    whole_label: str = "Whole target"
    target_hint: str = "Whole target · Click an element to target"
    quick_start: list[list[str]] = field(
        default_factory=lambda: [
            ["Target", "Select an element or region, or use the whole target."],
            ["Ask", "Ask about the content and its references."],
            ["Edit live", "Describe a change. Undo any edit in History."],
        ]
    )
    subject_singular: str = "selected region"
    subject_plural: str = "document sections"
    verify_step_label: str = "Verifying and applying changes"
    citation_step_label: str = "Verifying references"
    edit_schemas: dict[str, dict[str, Any]] = field(default_factory=dict)
    default_schema_key: str | None = None
    grammar: str = ""
    parse_anchor: Callable[[str], dict[str, Any]] | None = None
    extract_citation: (
        Callable[[str, str], CitationPill | dict[str, Any] | None] | None
    ) = None
    default_anchor: Callable[[Any, str | None], GlassAnchor] | None = None
    target_briefing: Callable[[Any], dict[str, Any]] | None = None
    needs_visual_evidence: Callable[[Any, GlassAnchor, str, bool], bool] | None = None
    build_context: Callable[..., tuple[dict[str, Any], list[bytes]]] | None = None
    edit_context: Callable[..., tuple[dict, list[bytes], str, str]] | None = None
    apply_edits: Callable[..., dict[str, Any]] | None = None
    rebuild_callback: Callable[[Any, dict[str, str], Path], None] | None = None
    undo: Callable[[Any, str | None], dict[str, Any]] | None = None
    export_copy: Callable[..., dict[str, Any]] | None = None
    snapshot_backend_factory: Callable[[Any], Any] | None = None
    save_checkpoint: Callable[..., dict[str, Any]] | None = None
    revert_to: Callable[..., dict[str, Any]] | None = None
    revert_all: Callable[..., dict[str, Any]] | None = None
    desktop_adapter_factory: Callable[[Any, Any], Any] | None = None
    studio_state: Callable[[Any], dict[str, Any]] | None = None
    studio_media: (
        Callable[[Any, dict[str, str]], tuple[bytes, str, dict[str, str]] | Path | None]
        | None
    ) = None
    open_document: Callable[[Any, Any], int] | None = None


_registry: dict[str, GlassSurfaceAdapter] = {}
_discovered = False
_discovering = False
_registry_lock = threading.RLock()


def _validated_registry(adapters):
    from glass_session import EDIT_ITEM_SCHEMAS

    result = {}
    owners = {
        "kind": {k: "built-in" for k in ("pdf", "excel", "doc", "web", "native_app")},
        "anchor_kind": {k: "built-in" for k in ANCHOR_KINDS},
        "schemes": {},
        "suffixes": {},
        "edit_schemas": {k: "built-in" for k in EDIT_ITEM_SCHEMAS},
    }
    for adapter in adapters:
        if not isinstance(adapter, GlassSurfaceAdapter):
            raise GlassError("Surface exports must be GlassSurfaceAdapter instances")
        if not all(
            isinstance(value, str) and value
            for value in (adapter.kind, adapter.anchor_kind)
        ):
            raise GlassError("Surface kind and anchor_kind must be nonempty")
        if any(not re.fullmatch(r"[a-z][a-z0-9+.-]*", s) for s in adapter.schemes):
            raise GlassError(f"Invalid schemes for surface {adapter.kind}")
        if any(
            not s.startswith(".") or s != s.lower() or len(s) < 2
            for s in adapter.suffixes
        ):
            raise GlassError(f"Invalid suffixes for surface {adapter.kind}")
        if (
            adapter.default_schema_key is not None
            and adapter.default_schema_key not in adapter.edit_schemas
        ):
            raise GlassError(f"Missing default edit schema for surface {adapter.kind}")
        for field_name, index in owners.items():
            values = (
                (getattr(adapter, field_name),)
                if field_name in {"kind", "anchor_kind"}
                else getattr(adapter, field_name)
            )
            for value in values:
                if value in index:
                    raise GlassError(
                        f"Duplicate surface {field_name}: {value} ({index[value]}, {adapter.kind})"
                    )
                index[value] = adapter.kind
        result[adapter.kind] = adapter
    return result


def discover_surfaces():
    """Import in filename order and publish only a completely valid registry."""
    global _registry, _discovered, _discovering
    with _registry_lock:
        if _discovered or _discovering:
            return tuple(_registry.values())
        _discovering = True
        try:
            adapters = list(_registry.values())
            for path in sorted(Path(__file__).resolve().parent.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                module = importlib.import_module(f"{__name__}.{path.stem}")
                single = getattr(module, "SURFACE_ADAPTER", None)
                many = getattr(module, "SURFACE_ADAPTERS", ())
                if single is not None:
                    adapters.append(single)
                adapters.extend(many)
            _registry = _validated_registry(adapters)
            _discovered = True
        except GlassError:
            raise
        except Exception as exc:
            raise GlassError(f"Surface discovery failed: {exc}") from exc
        finally:
            _discovering = False
        return tuple(_registry.values())


def registered_surfaces():
    return discover_surfaces()


def surface_for_kind(kind):
    return next((s for s in registered_surfaces() if s.kind == kind), None)


def surface_for_anchor_kind(anchor_kind):
    return next(
        (s for s in registered_surfaces() if s.anchor_kind == anchor_kind), None
    )


def registered_anchor_kinds():
    return {s.anchor_kind for s in registered_surfaces()}


def registered_edit_schemas():
    return {
        key: value
        for s in registered_surfaces()
        for key, value in s.edit_schemas.items()
    }


def register_surface(adapter, *, replace=False):
    global _registry
    if not isinstance(adapter, GlassSurfaceAdapter):
        raise GlassError("Surface exports must be GlassSurfaceAdapter instances")
    with _registry_lock:
        discover_surfaces()
        candidates = [
            s for s in _registry.values() if not (replace and s.kind == adapter.kind)
        ]
        _registry = _validated_registry([*candidates, adapter])
    return adapter


@contextmanager
def temporary_surfaces(*adapters, include_discovered=True):
    """Isolated test registry; restore even after a failed registration or test."""
    global _registry, _discovered
    with _registry_lock:
        previous, discovered = _registry, _discovered
        try:
            base = list(discover_surfaces()) if include_discovered else []
            _registry = _validated_registry([*base, *adapters])
            _discovered = True
        except BaseException:
            _registry, _discovered = previous, discovered
            raise
    try:
        yield tuple(_registry.values())
    finally:
        with _registry_lock:
            _registry, _discovered = previous, discovered


@lru_cache(maxsize=1)
def _deai_module():
    path = Path(__file__).resolve().parents[2] / "agent-deai/deai.py"
    spec = importlib.util.spec_from_file_location("glass_surface_deai", path)
    if spec is None or spec.loader is None:
        raise GlassError("deai module is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def lint_prose_delta(
    before_text, after_text, *, register="auto", filename="surface.md"
):
    """Reject newly introduced occurrences, preserving the existing prose baseline."""
    module = _deai_module()
    catalog, packs = module.load()
    if Path(filename).name != filename or filename in {"", ".", ".."}:
        raise GlassError("Prose lint filename must be a basename")
    with tempfile.TemporaryDirectory(prefix="glass-prose-") as directory:
        path = Path(directory) / filename
        findings = []
        for content in (before_text, after_text):
            path.write_text(content)
            files, _ = module.lint_paths([str(path)], register, catalog, packs)
            findings.append([f for file in files for f in file["findings"]])

    def counts(rows):
        return Counter(
            (f["rule"], hit["text"].casefold())
            for f in rows
            for hit in f["occurrences"]
        )

    remaining = counts(findings[1]) - counts(findings[0])
    regressions = []
    for finding in findings[1]:
        for occurrence in finding["occurrences"]:
            key = (finding["rule"], occurrence["text"].casefold())
            if remaining[key] > 0:
                regressions.append({"rule": key[0], **occurrence})
                remaining[key] -= 1
    if after_text.count("\u2014") > before_text.count("\u2014"):
        regressions.append(
            {
                "rule": "em-dash-regression",
                "text": "\u2014",
                "count": after_text.count("\u2014") - before_text.count("\u2014"),
            }
        )
    return {
        "ok": not regressions,
        "regressions": regressions,
        "after_findings": findings[1],
    }


@dataclass(frozen=True)
class _FileRegion:
    path: Path
    start: int
    length: int


class SurfaceStudioServer:
    """One serial session owner, with progress reads independent of its lock.

    The adapter is trusted installed code. Viewer HTML and media must be prepared
    by the adapter, never passed through from untrusted document markup verbatim.
    start()/close() perform no desktop or model operations.
    """

    def __init__(self, session, adapter=None):
        self.session = session
        self.adapter = adapter or surface_for_kind(session.target.kind)
        if self.adapter is None:
            raise GlassError("No surface adapter registered for this target")
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self._last_progress = {
            "active": False,
            "elapsed_ms": 0,
            "boss_mode": False,
            "boss_name": "",
            "boss_hp": 0.0,
            "thought": "",
            "steps": [],
        }
        self.server = self.worker = None

    @property
    def url(self):
        if self.server is None:
            raise RuntimeError("Server is not started")
        return f"http://127.0.0.1:{self.server.server_port}"

    def progress(self):
        # Writers replace the complete snapshot; readers never acquire the
        # session lock held during a slow model call or artifact transaction.
        return copy.deepcopy(self._last_progress)

    @contextmanager
    def _progress_turn(self, prompt, anchor, request_id=None, *, mode="interact"):
        from glass_session import _TurnProgress

        def publish(snapshot):
            self._last_progress = {**snapshot, "request_id": request_id}

        failed = True
        try:
            with _TurnProgress(
                publish,
                self.session,
                prompt,
                anchor,
                mode=mode,
                passive=self.session.option("passive", False),
            ) as update:
                yield update
                failed = False
        finally:
            self._last_progress = {
                **self._last_progress,
                "active": False,
                "failed": failed,
            }

    def state(self):
        session, adapter = self.session, self.adapter
        blade = session.blade_state()
        for item in blade["chat_items"]:
            for turn in item.get("turns", []):
                turn["citation_pills"] = extract_citations(
                    turn["answer"], turn.get("citations", [])
                )
        return {
            **blade,
            "target_kind": session.target.kind,
            "name": session.path.name if session.path else session.target.raw_target,
            "whole_label": adapter.whole_label,
            "target_hint": adapter.target_hint,
            "quick_start": adapter.quick_start,
            "model_controls": {
                "harness": session.router._requested_harness,
                "model": session.router.model,
                "effort": session.router.effort,
                "effort_explicit": session.router._requested_effort is not None,
            },
            "surface": adapter.studio_state(session) if adapter.studio_state else {},
        }

    def _anchor(self, body):
        anchor = self.session.anchor(body.get("select"))
        if "locator" in body:
            if not isinstance(body["locator"], dict):
                raise GlassError("Selection locator must be an object")
            anchor.locator.update(body["locator"])
        if "label" in body:
            if not isinstance(body["label"], str):
                raise GlassError("Selection label must be a string")
            anchor.label = body["label"]
        anchor.__post_init__()
        return anchor

    def dispatch(self, action, body):
        session = self.session
        if session.option("passive", False) and action in {
            "apply",
            "undo",
            "revert_to",
            "revert_all",
            "start_over",
            "lock_baseline",
        }:
            raise GlassError("Passive mode does not permit edits or baseline changes")
        if action in {"interact", "ask", "apply"}:
            prompt = body.get(
                "prompt", body.get("question" if action == "ask" else "instruction")
            )
            if not isinstance(prompt, str) or not prompt.strip():
                raise GlassError("A prompt is required")
            if any(key in body for key in ("model", "harness", "effort")):
                session.router = session.model_router(body)
            anchor = self._anchor(body)
            with self._progress_turn(
                prompt, anchor, body.get("progress_id"), mode=action
            ) as update:
                kwargs = {"anchor": anchor, "on_progress": update}
                if action != "apply":
                    kwargs["thread_id"] = body.get("thread_id")
                result = getattr(session, action)(prompt, **kwargs)
        elif action == "undo":
            result = session.undo(body.get("transaction_id"))
        elif action == "new_chat":
            result = session.new_chat()
        elif action == "save_checkpoint":
            result = session.save_checkpoint(body.get("label"))
        elif action == "revert_to":
            result = session.revert_to(body["target_id"])
        elif action == "delete_thread":
            result = session.dismiss_thread(body["thread_id"])
        elif action == "clear_threads":
            result = session.clear_threads()
        elif action in {"revert_all", "start_over"}:
            result = session.revert_all(
                clear_threads=action == "start_over",
                lock_baseline=action == "start_over",
            )
        elif action == "lock_baseline":
            result = session.lock_baseline()
        elif action == "export":
            result = session.export_copy(
                body["path"], source_id=body.get("source_id", "current")
            )
        else:
            raise GlassError("Unknown endpoint")
        return {**result, "state": self.state(), "progress": self.progress()}

    def media(self, query, range_header=None):
        content = (
            self.adapter.studio_media(self.session, query)
            if self.adapter.studio_media
            else None
        )
        if content is None:
            return 404, b"", "application/octet-stream", {}
        if isinstance(content, Path):
            size = content.stat().st_size
            mime, headers = (
                mimetypes.guess_type(content.name)[0] or "application/octet-stream",
                {},
            )
        else:
            payload, mime, headers = content
            size = len(payload)
        start, end, code = 0, size - 1, 200
        headers = {**headers, "Accept-Ranges": "bytes"}
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not match or not any(match.groups()) or size == 0:
                return 416, b"", mime, {"Content-Range": f"bytes */{size}"}
            if match[1]:
                start = int(match[1])
                end = min(int(match[2]), size - 1) if match[2] else size - 1
            else:
                start = max(0, size - int(match[2]))
            if start > end or start >= size:
                return 416, b"", mime, {"Content-Range": f"bytes */{size}"}
            code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if isinstance(content, Path):
            payload = _FileRegion(content, start, end - start + 1)
        else:
            payload = payload[start : end + 1]
        return code, payload, mime, headers

    def export_download(self, source_id):
        session = self.session
        name = session.path.name if session.path else self.adapter.kind
        # Journal exports must be fresh copies outside the reserved history vault.
        root = (
            session.path.parent
            if session.path
            else Path(__file__).resolve().parents[3] / ".dev/glass-downloads"
        )
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="download-", dir=root) as directory:
            path = Path(directory) / name
            session.export_copy(path, source_id=source_id)
            content = path.read_bytes()
        filename = Path(name).stem + "-copy" + Path(name).suffix
        return (
            content,
            mimetypes.guess_type(name)[0] or "application/octet-stream",
            {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
        )

    def start(self):
        from glass_sprites import resolve_sprite_file

        if self.server is not None:
            return self
        studio = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(
                self, code, payload, content_type="application/json", headers=None
            ):
                content = (
                    json.dumps(payload, allow_nan=False).encode()
                    if isinstance(payload, (dict, list))
                    else payload
                )
                extra = dict(headers or {})
                if any(
                    "\r" in str(k) + str(v) or "\n" in str(k) + str(v)
                    for k, v in extra.items()
                ):
                    raise GlassError("Invalid media headers")
                self.send_response(code)
                for key, value in {
                    **extra,
                    "Content-Type": content_type,
                    "Content-Length": str(
                        content.length
                        if isinstance(content, _FileRegion)
                        else len(content)
                    ),
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                }.items():
                    self.send_header(key, value)
                self.end_headers()
                if isinstance(content, _FileRegion):
                    with content.path.open("rb") as stream:
                        stream.seek(content.start)
                        remaining = content.length
                        while remaining:
                            chunk = stream.read(min(remaining, 256 * 1024))
                            if not chunk:
                                raise OSError("Media changed during transfer")
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                else:
                    self.wfile.write(content)

            def handle_request(self, post=False):
                if self.headers.get("Host") != urlsplit(studio.url).netloc:
                    return self.reply(403, {"error": "Invalid Host"})
                if self.headers.get("Origin") not in {None, studio.url}:
                    return self.reply(403, {"error": "Invalid Origin"})
                if post:
                    if self.headers.get("X-Glass-Token") != studio.token:
                        return self.reply(403, {"error": "Invalid session token"})
                    if (
                        self.headers.get("Content-Type", "").split(";")[0].strip()
                        != "application/json"
                    ):
                        return self.reply(415, {"error": "JSON required"})
                try:
                    parsed = urlsplit(self.path)
                    if post:
                        length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < length <= 1_048_576:
                            return self.reply(
                                413, {"error": "Request must be 1 byte to 1 MiB"}
                            )
                        body = json.loads(self.rfile.read(length))
                        if not isinstance(body, dict):
                            raise GlassError("Request must be an object")
                    else:
                        body = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                    if not post and parsed.path == "/api/progress":
                        return self.reply(200, studio.progress())
                    if not post and parsed.path.startswith("/assets/sprites/"):
                        sprite = resolve_sprite_file(
                            unquote(parsed.path.removeprefix("/assets/sprites/"))
                        )
                        return (
                            self.reply(200, sprite.read_bytes(), "image/png")
                            if sprite
                            else self.reply(404, {"error": "Unknown sprite"})
                        )
                    with studio.lock:
                        if not post and parsed.path == "/":
                            html = (
                                Path(__file__).with_name("_studio_ui.html").read_text()
                            )
                            return self.reply(
                                200,
                                html.replace("__GLASS_TOKEN__", studio.token).encode(),
                                "text/html; charset=utf-8",
                            )
                        if not post and parsed.path == "/api/state":
                            return self.reply(200, studio.state())
                        if not post and parsed.path == "/api/media":
                            return self.reply(
                                *studio.media(body, self.headers.get("Range"))
                            )
                        if not post and parsed.path == "/api/export_download":
                            return self.reply(
                                200,
                                *studio.export_download(
                                    body.get("source_id", "current")
                                ),
                            )
                        if post and parsed.path in {
                            "/api/" + action
                            for action in (
                                "interact",
                                "ask",
                                "apply",
                                "undo",
                                "new_chat",
                                "save_checkpoint",
                                "revert_to",
                                "delete_thread",
                                "clear_threads",
                                "revert_all",
                                "start_over",
                                "lock_baseline",
                                "export",
                            )
                        }:
                            return self.reply(
                                200,
                                studio.dispatch(parsed.path.rsplit("/", 1)[1], body),
                            )
                        return self.reply(404, {"error": "Unknown endpoint"})
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    self.reply(400, {"error": str(exc)})
                except Exception:
                    self.reply(500, {"error": "Surface operation failed"})

            def do_GET(self):
                self.handle_request()

            def do_POST(self):
                self.handle_request(True)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.worker.join(timeout=5)
            self.server = self.worker = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()


def open_surface_document(session, args, adapter):
    if adapter.open_document:
        return adapter.open_document(session, args)
    backend = (
        os.environ.get(
            f"AGENT_DO_GLASS_{adapter.kind.upper()}_BACKEND",
            os.environ.get("AGENT_DO_GLASS_BACKEND", "auto"),
        )
        .strip()
        .lower()
    )
    if backend not in {"auto", "native", "web"}:
        raise GlassError("Glass surface backend must be auto, native, or web")
    if backend == "native" or (backend == "auto" and adapter.desktop_adapter_factory):
        from glass_desktop_app import open_native_document

        desktop = (
            adapter.desktop_adapter_factory(session, args)
            if adapter.desktop_adapter_factory
            else None
        )
        if desktop is not None and desktop.is_available():
            return open_native_document(session, args, desktop)
        if backend == "native":
            raise GlassError(f"Native desktop adapter unavailable for {adapter.kind}")
    with SurfaceStudioServer(session, adapter) as server:
        print(json.dumps({"success": True, "url": server.url}), flush=True)
        if sys.stdout.isatty() and os.environ.get("AGENT_DO_GLASS_NO_BROWSER") != "1":
            webbrowser.open(server.url)
        try:
            server.worker.join()
        except KeyboardInterrupt:
            pass
    return 0

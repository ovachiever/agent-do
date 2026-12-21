"""Native document companion hosts. Importing this module never opens an app."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Protocol
import uuid

from glass_core import GlassAnchor, GlassError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent-design"))
from design_native_bridge import (  # noqa: E402
    GlassHudProcess,
    NativeBridgeError,
    NativeTarget,
    capture_target_screenshot,
    ensure_canvas_glass_binary,
    inspect_native_hierarchy,
)


class DesktopDocumentAdapter(Protocol):
    target_hint: str
    quick_start: str

    def is_available(self) -> bool: ...
    def open_and_target(
        self, path: Path, *, sheet: str | None = None
    ) -> NativeTarget: ...
    def flush_unsaved_changes(self, target: NativeTarget, path: Path) -> bool: ...
    def read_selection(
        self, target: NativeTarget, path: Path
    ) -> dict[str, Any] | None: ...
    def navigate_citation(
        self, target: NativeTarget, path: Path, citation: str
    ) -> bool: ...
    def reload_from_disk(self, target: NativeTarget, path: Path) -> NativeTarget: ...


# Every user-controlled string travels in argv. Workbook lookup uses the full
# POSIX/HFS path, never a same-named workbook from another directory.
_FIND_WORKBOOK = """
on findWorkbook(filePath)
    set hfsPath to (POSIX file filePath) as text
    tell application id "com.microsoft.Excel"
        repeat with candidate in workbooks
            set candidatePath to full name of candidate
            if candidatePath is filePath or candidatePath is hfsPath then return contents of candidate
        end repeat
    end tell
    error "The target workbook is no longer open"
end findWorkbook
"""

OPEN_SCRIPT = """
on run argv
    set filePath to item 1 of argv
    set sheetName to item 2 of argv
    tell application id "com.microsoft.Excel"
        activate
        set wb to open workbook workbook file name filePath
        if sheetName is not "" then activate object worksheet sheetName of wb
        set visible of window 1 of wb to true
        return (name of wb) & linefeed & (caption of window 1 of wb)
    end tell
end run
"""

FLUSH_SCRIPT = (
    _FIND_WORKBOOK
    + """
on run argv
    set wb to my findWorkbook(item 1 of argv)
    tell application id "com.microsoft.Excel"
        if saved of wb is false then
            save wb
            if saved of wb is false then error "Excel did not save the workbook"
            return "saved"
        end if
        return "unchanged"
    end tell
end run
"""
)

SELECTION_SCRIPT = (
    _FIND_WORKBOOK
    + """
on run argv
    set wb to my findWorkbook(item 1 of argv)
    tell application id "com.microsoft.Excel"
        set win to window 1 of wb
        set sheetName to name of active sheet of win
        set cellAddress to get address (range selection of win) without row absolute and column absolute
        return sheetName & linefeed & cellAddress
    end tell
end run
"""
)

NAVIGATE_SCRIPT = (
    _FIND_WORKBOOK
    + """
on run argv
    set wb to my findWorkbook(item 1 of argv)
    set sheetName to item 2 of argv
    set cellAddress to item 3 of argv
    tell application id "com.microsoft.Excel"
        activate
        if sheetName is "" then set sheetName to name of active sheet of window 1 of wb
        activate object worksheet sheetName of wb
        select range cellAddress of worksheet sheetName of wb
        return "selected"
    end tell
end run
"""
)

RELOAD_SCRIPT = (
    _FIND_WORKBOOK
    + """
on run argv
    set filePath to item 1 of argv
    set wb to my findWorkbook(filePath)
    tell application id "com.microsoft.Excel"
        -- Never discard typing that happened while Glass was working.
        if saved of wb is false then error "Workbook changed in Excel during the Glass turn; refresh stopped"
        set win to window 1 of wb
        set savedLeft to left position of win
        set savedTop to top of win
        set savedWidth to width of win
        set savedHeight to height of win
        set savedSheet to name of active sheet of win
        set savedRow to missing value
        set savedColumn to missing value
        set savedAddr to missing value
        try
            set savedRow to scroll row of active pane of win
            set savedColumn to scroll column of active pane of win
            set savedAddr to get address (range selection of win) without row absolute and column absolute
        end try
        close wb saving no
        set wb2 to open workbook workbook file name filePath
        set win2 to window 1 of wb2
        set visible of win2 to true
        try
            set left position of win2 to savedLeft
            set top of win2 to savedTop
            set width of win2 to savedWidth
            set height of win2 to savedHeight
        end try
        try
            activate object worksheet savedSheet of wb2
            if savedAddr is not missing value then select range savedAddr of worksheet savedSheet of wb2
            if savedRow is not missing value then set scroll row of active pane of win2 to savedRow
            if savedColumn is not missing value then set scroll column of active pane of win2 to savedColumn
        end try
        return (name of wb2) & linefeed & (caption of win2)
    end tell
end run
"""
)


def _find_excel() -> bool:
    return any(
        path.is_dir()
        for path in (
            Path("/Applications/Microsoft Excel.app"),
            Path.home() / "Applications/Microsoft Excel.app",
        )
    )


def _osascript(script: str, argv: list[str]) -> str:
    try:
        return subprocess.run(
            ["osascript", "-", *argv],
            input=script,
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise GlassError(
            f"Excel AppleEvent failed: {getattr(exc, 'stderr', None) or exc}"
        ) from exc


def _windows() -> list[dict[str, Any]]:
    try:
        result = subprocess.run(
            [str(ensure_canvas_glass_binary()), "--list-windows"],
            text=True,
            capture_output=True,
            check=True,
            timeout=10,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise GlassError(f"Cannot discover Excel windows: {exc}") from exc


class ExcelDesktopAdapter:
    bundle_id = "com.microsoft.Excel"
    target_hint = "this workbook"
    quick_start = "Select cells in Excel, then ask a question or describe a change."

    def __init__(self, *, app_finder=None, osascript_runner=None, window_lister=None):
        self.app_finder = app_finder or _find_excel
        self.run = osascript_runner or _osascript
        self.windows = window_lister or _windows

    def is_available(self) -> bool:
        return sys.platform == "darwin" and bool(self.app_finder())

    def _target(
        self, path: Path, description: str, *, previous_window_id=None
    ) -> NativeTarget:
        titles = {path.name, path.stem, *description.strip().splitlines()}
        titles.discard("")
        deadline = time.monotonic() + 5
        while True:
            windows = [
                w for w in self.windows() if w["owner_name"] == "Microsoft Excel"
            ]
            matched = [w for w in windows if w["title"] in titles]
            candidates = matched or (windows if len(windows) == 1 else [])
            candidates = [w for w in candidates if w["window_id"] != previous_window_id]
            if len(candidates) == 1:
                return NativeTarget(**candidates[0])
            if time.monotonic() >= deadline:
                raise GlassError(f"No unambiguous Excel window for {path.name}")
            time.sleep(0.1)

    def open_and_target(self, path: Path, *, sheet: str | None = None) -> NativeTarget:
        if not self.is_available():
            raise GlassError("Native Excel requires Microsoft Excel.app on macOS")
        path = path.expanduser().resolve()
        description = self.run(OPEN_SCRIPT, [str(path), sheet or ""])
        return self._target(path, description)

    def flush_unsaved_changes(self, target: NativeTarget, path: Path) -> bool:
        result = self.run(FLUSH_SCRIPT, [str(path.expanduser().resolve())]).strip()
        if result not in {"saved", "unchanged"}:
            raise GlassError("Excel returned an invalid save acknowledgement")
        return result == "saved"

    def read_selection(self, target: NativeTarget, path: Path) -> dict[str, Any] | None:
        try:
            sheet, addr = (
                self.run(SELECTION_SCRIPT, [str(path.expanduser().resolve())])
                .strip()
                .split("\n", 1)
            )
            # Range consumers accept rectangular A1 references only. Chart and
            # discontiguous selections must not invent a misleading cell scope.
            if not sheet or not re.fullmatch(
                r"[A-Za-z]+[1-9][0-9]*(?::[A-Za-z]+[1-9][0-9]*)?", addr
            ):
                return None
            return {
                "label": f"{sheet} · {addr}",
                "locator": {"sheet": sheet, "range": addr},
            }
        except (GlassError, OSError, ValueError, subprocess.SubprocessError):
            return None

    def navigate_citation(
        self, target: NativeTarget, path: Path, citation: str
    ) -> bool:
        reference = citation.strip()
        if reference.startswith("[") and reference.endswith("]"):
            reference = reference[1:-1]
        sheet, separator, addr = reference.rpartition("!")
        if not separator:
            sheet, addr = "", reference
        if sheet.startswith("'") and sheet.endswith("'"):
            sheet = sheet[1:-1].replace("''", "'")
        if not re.fullmatch(
            r"\$?[A-Za-z]+\$?[1-9][0-9]*(?::\$?[A-Za-z]+\$?[1-9][0-9]*)?", addr
        ):
            return False
        return (
            self.run(
                NAVIGATE_SCRIPT, [str(path.expanduser().resolve()), sheet, addr]
            ).strip()
            == "selected"
        )

    def reload_from_disk(self, target: NativeTarget, path: Path) -> NativeTarget:
        path = path.expanduser().resolve()
        description = self.run(RELOAD_SCRIPT, [str(path)])
        return self._target(path, description, previous_window_id=target.window_id)


def open_native_document(
    session, args, adapter: DesktopDocumentAdapter, *, hud_factory=GlassHudProcess
):
    """Run one serial document owner; only progress writes run off its thread."""
    from glass_session import _TurnProgress

    # Capture the origin before even Excel's first save can rewrite ZIP metadata.
    if not session.journal.read().get("origin"):
        session.save_checkpoint("Before Glass")
    target = adapter.open_and_target(session.path, sheet=getattr(args, "sheet", None))
    passive = bool(getattr(args, "passive", False))
    last_locator = suppressed_locator = None
    current_sheet = getattr(args, "sheet", None)
    synchronized = True
    with hud_factory(target) as hud:
        send_lock = threading.RLock()

        def send(message):
            with send_lock:
                hud.send(message)

        def refresh():
            send(
                {
                    "type": "blade_state",
                    **session.blade_state(),
                    "target_hint": adapter.target_hint,
                    "quick_start": adapter.quick_start,
                }
            )

        def selection():
            nonlocal last_locator, suppressed_locator, current_sheet
            selected = adapter.read_selection(target, session.path)
            locator = selected["locator"] if selected else None
            if locator:
                current_sheet = locator["sheet"]
                if suppressed_locator is not None and locator != suppressed_locator:
                    suppressed_locator = None
            visible = selected if locator != suppressed_locator else None
            effective = visible["locator"] if visible else None
            if effective != last_locator:
                send(
                    {
                        "type": "host_selection",
                        "label": visible["label"] if visible else None,
                        "locator": effective,
                        "target_hint": adapter.target_hint,
                    }
                )
                last_locator = effective
            return visible

        def flush():
            if not synchronized:
                raise GlassError(
                    "Excel refresh failed; reopen Glass before further workbook operations"
                )
            if adapter.flush_unsaved_changes(target, session.path):
                session._invalidate_cache()

        def reload():
            nonlocal target, synchronized
            synchronized = False
            send({"type": "tracking", "paused": True})
            try:
                target = adapter.reload_from_disk(target, session.path)
                send(
                    {
                        "type": "retarget",
                        "target": {
                            key: getattr(target, key)
                            for key in (
                                "window_id",
                                "pid",
                                "owner_name",
                                "title",
                                "bounds",
                            )
                        },
                    }
                )
                synchronized = True
            finally:
                session._invalidate_cache()
                if not synchronized:
                    send({"type": "tracking", "paused": False})

        refresh()
        try:
            while True:
                event = hud.receive(timeout=0.35)
                if event is None:
                    selection()
                    continue
                kind = event.get("kind")
                if kind in {"closed", "quit"}:
                    return 0
                try:
                    if kind == "ready":
                        refresh()
                        selection()
                    elif kind == "request_elements":
                        hierarchy = inspect_native_hierarchy(target, metro_url=None)
                        send({"type": "elements", "items": hierarchy["elements"]})
                    elif kind == "clear_host_selection":
                        selected = adapter.read_selection(target, session.path)
                        suppressed_locator = (
                            selected["locator"] if selected else last_locator
                        )
                        last_locator = None
                        send(
                            {
                                "type": "host_selection",
                                "label": None,
                                "locator": None,
                                "target_hint": adapter.target_hint,
                            }
                        )
                    elif kind == "navigate_citation":
                        if not adapter.navigate_citation(
                            target, session.path, event.get("citation", "")
                        ):
                            raise GlassError(
                                "Citation is not a worksheet cell reference"
                            )
                        selection()
                    elif kind == "model_controls":
                        session.router = session.model_router(event)
                        refresh()
                    elif kind in {
                        "interact",
                        "undo_entry",
                        "revert_to",
                        "save_checkpoint",
                        "export_copy",
                        "new_chat",
                        "delete_thread",
                    }:
                        saved = False
                        if passive and kind in {"undo_entry", "revert_to"}:
                            raise GlassError("Passive mode does not permit edits")
                        if kind in {
                            "interact",
                            "undo_entry",
                            "revert_to",
                            "save_checkpoint",
                            "export_copy",
                        }:
                            flush()
                        if kind == "interact":
                            selected = selection()
                            locator = event.get("host_selection")
                            if event.get("capture_mode"):
                                anchor_id = uuid.uuid4().hex
                                shot = capture_target_screenshot(
                                    target,
                                    session.target.sidecar_path.parent
                                    / "context"
                                    / f"{anchor_id}.png",
                                )
                                anchor = GlassAnchor(
                                    anchor_id,
                                    "sheet_range",
                                    "Workbook region",
                                    {
                                        "sheet": current_sheet
                                        or session.anchor().locator["sheet"],
                                        "visual_context": {
                                            "image": {
                                                k: v
                                                for k, v in shot.items()
                                                if k != "path"
                                            },
                                            **{
                                                k: event[k]
                                                for k in (
                                                    "capture_mode",
                                                    "rect",
                                                    "element",
                                                )
                                                if k in event
                                            },
                                        },
                                    },
                                    {
                                        "target": str(session.path),
                                        "image_path": shot["path"],
                                    },
                                )
                            elif (
                                isinstance(locator, dict)
                                and locator.get("sheet")
                                and locator.get("range")
                            ):
                                anchor = session.anchor(
                                    f"{locator['sheet']}!{locator['range']}"
                                )
                            elif selected:
                                locator = selected["locator"]
                                anchor = session.anchor(
                                    f"{locator['sheet']}!{locator['range']}"
                                )
                            else:
                                anchor = GlassAnchor(
                                    uuid.uuid4().hex,
                                    "whole_target",
                                    "Whole workbook",
                                    {
                                        "sheet": current_sheet
                                        or session.anchor().locator["sheet"]
                                    },
                                    {"target": str(session.path)},
                                )
                            prompt = event.get("prompt", "")
                            session.router = session.model_router(event)
                            send({"type": "status", "state": "editing"})
                            with _TurnProgress(
                                send,
                                session,
                                prompt,
                                anchor,
                                mode="interact",
                                passive=passive,
                            ) as on_progress:
                                result = session.interact(
                                    prompt,
                                    anchor=anchor,
                                    thread_id=event.get("threadId"),
                                    passive=passive,
                                    on_progress=on_progress,
                                )
                            saved = result["intent"] == "apply"
                        elif kind == "undo_entry":
                            session.undo(event["tx_id"])
                            saved = True
                        elif kind == "revert_to":
                            session.revert_to(event["target_id"])
                            saved = True
                        elif kind == "save_checkpoint":
                            session.save_checkpoint(event.get("label"))
                        elif kind == "export_copy":
                            session.export_copy(
                                event["path"],
                                source_id=event.get("source_id", "current"),
                            )
                        elif kind == "new_chat":
                            session.new_chat()
                        elif kind == "delete_thread":
                            session.dismiss_thread(event["threadId"])
                        if saved:
                            reload()
                        send({"type": "progress", "active": False, "steps": []})
                        refresh()
                        send({"type": "status", "state": "saved" if saved else "idle"})
                except (
                    GlassError,
                    NativeBridgeError,
                    OSError,
                    ValueError,
                    KeyError,
                ) as exc:
                    send({"type": "progress", "active": False, "steps": []})
                    refresh()
                    send({"type": "status", "state": "error", "message": str(exc)})
        except KeyboardInterrupt:
            return 0

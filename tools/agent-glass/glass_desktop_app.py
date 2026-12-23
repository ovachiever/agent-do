"""Native document companion hosts. Importing this module never opens an app."""

from __future__ import annotations

import json
from pathlib import Path
from functools import partial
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
    quick_start: list[list[str]]

    def is_available(self) -> bool: ...
    def open_and_target(
        self, path: Path | None, *, sheet: str | None = None
    ) -> NativeTarget: ...
    def flush_unsaved_changes(
        self, target: NativeTarget, path: Path | None
    ) -> bool: ...
    def read_selection(
        self, target: NativeTarget, path: Path | None
    ) -> dict[str, Any] | None: ...
    def navigate_citation(
        self, target: NativeTarget, path: Path | None, citation: str
    ) -> bool: ...
    def reload_from_disk(
        self, target: NativeTarget, path: Path | None
    ) -> NativeTarget: ...


# Every user-controlled string travels in argv. Workbook lookup uses the full
# POSIX/HFS path, never a same-named workbook from another directory.
_FIND_WORKBOOK = """
on findWorkbookOrMissing(filePath)
    set hfsPath to (POSIX file filePath) as text
    tell application id "com.microsoft.Excel"
        repeat with idx from 1 to (count of workbooks)
            set candidate to workbook idx
            set candidatePath to full name of candidate
            if candidatePath is filePath or candidatePath is hfsPath then return candidate
        end repeat
    end tell
    return missing value
end findWorkbookOrMissing

on findWorkbook(filePath)
    set wb to my findWorkbookOrMissing(filePath)
    if wb is missing value then error "The target workbook is no longer open"
    return wb
end findWorkbook
"""

# Excel panes are inside CGWindow frames. Keep their rank and geometry together.
_DESCRIBE_WINDOW = """
on describeWorkbook(wb)
    tell application id "com.microsoft.Excel"
        set win to window 1 of wb
        set visible of win to true
        try
            set collapsed of win to false
        end try
        try
            activate object win
        end try
        set winCaption to caption of win
        set targetEntry to entry_index of win
        set onscreenRank to 0
        set onscreenCount to 0
        set paneDescriptions to ""
        repeat with idx from 1 to (count of windows)
            set candidateWin to window idx
            if visible of candidateWin is true and collapsed of candidateWin is false then
                set onscreenCount to onscreenCount + 1
                set isTarget to 0
                if caption of candidateWin is winCaption and entry_index of candidateWin is targetEntry then
                    set onscreenRank to onscreenCount
                    set isTarget to 1
                end if
                set paneDescriptions to paneDescriptions & linefeed & "pane:" & isTarget & ":" & (left position of candidateWin) & ":" & (top of candidateWin) & ":" & (width of candidateWin) & ":" & (height of candidateWin)
            end if
        end repeat
        set winLeft to left position of win
        set winTop to top of win
        set winWidth to width of win
        set winHeight to height of win
        return (name of wb) & linefeed & winCaption & linefeed & onscreenRank & linefeed & onscreenCount & linefeed & winLeft & linefeed & winTop & linefeed & winWidth & linefeed & winHeight & paneDescriptions
    end tell
end describeWorkbook
"""

PROBE_WORKBOOK_SCRIPT = (
    _FIND_WORKBOOK
    + _DESCRIBE_WINDOW
    + """
on run argv
    set filePath to item 1 of argv
    set sheetName to item 2 of argv
    if application id "com.microsoft.Excel" is not running then return "missing"
    set wb to my findWorkbookOrMissing(filePath)
    if wb is missing value then return "missing"
    tell application id "com.microsoft.Excel"
        if (count of windows of wb) < 1 then return "missing"
        activate
        set visible of window 1 of wb to true
        set collapsed of window 1 of wb to false
        activate object window 1 of wb
        if sheetName is not "" then activate object worksheet sheetName of wb
    end tell
    return my describeWorkbook(wb)
end run
"""
)

FIT_WINDOW_SCRIPT = (
    _FIND_WORKBOOK
    + _DESCRIBE_WINDOW
    + """
on run argv
    set wb to my findWorkbook(item 1 of argv)
    tell application id "com.microsoft.Excel"
        set width of window 1 of wb to (item 2 of argv as real)
    end tell
    return my describeWorkbook(wb)
end run
"""
)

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
    + _DESCRIBE_WINDOW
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
        open workbook workbook file name filePath
        set wb2 to my findWorkbook(filePath)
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
        return my describeWorkbook(wb2)
    end tell
end run
"""
)


def find_mac_app(*app_names: str) -> Path | None:
    for name in app_names:
        filename = name if name.endswith(".app") else name + ".app"
        for root in (
            Path("/Applications"),
            Path.home() / "Applications",
            Path("/System/Applications"),
        ):
            path = root / filename
            if path.is_dir():
                return path
    return None


def launch_mac_app(
    app_path: Path, target_path: Path | None = None, *, label: str = "application"
) -> None:
    command = ["/usr/bin/open", "-a", str(app_path)]
    if target_path is not None:
        command.append(str(target_path))
    try:
        subprocess.run(command, text=True, capture_output=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GlassError(
            f"Cannot open {label}: {getattr(exc, 'stderr', None) or exc}"
        ) from exc


def run_osascript(script: str, argv: list[str], *, label: str = "AppleEvent") -> str:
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
            f"{label} failed: {getattr(exc, 'stderr', None) or exc}"
        ) from exc


def list_cg_windows(*, label: str = "application") -> list[dict[str, Any]]:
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
        raise GlassError(f"Cannot discover {label} windows: {exc}") from exc


class ExcelDesktopAdapter:
    bundle_id = "com.microsoft.Excel"
    target_hint = "Whole workbook · Click or drag cells to target"
    quick_start = [
        [
            "Target",
            "Click any cell or drag a range in the sheet (click × for the whole workbook).",
        ],
        ["Ask", "Question formulas, totals, drivers, or cross-sheet assumptions."],
        [
            "Edit live",
            "Describe formula, table, or style changes. Undo any edit in History.",
        ],
    ]

    def __init__(
        self,
        *,
        app_finder=None,
        osascript_runner=None,
        window_lister=None,
        app_launcher=None,
        open_timeout: float = 60.0,
    ):
        self.app_finder = app_finder or partial(find_mac_app, "Microsoft Excel")
        self.run = osascript_runner or partial(run_osascript, label="Excel AppleEvent")
        self.windows = window_lister or partial(list_cg_windows, label="Excel")
        self.launch_app = app_launcher or partial(
            launch_mac_app, label="workbook in Microsoft Excel"
        )
        self.open_timeout = open_timeout

    def is_available(self) -> bool:
        return sys.platform == "darwin" and bool(self.app_finder())

    def _target(
        self, path: Path, description: str, *, previous_window_id=None
    ) -> NativeTarget:
        lines = description.strip().splitlines()
        titles = {path.name, path.stem, *lines[:2]} - {""}
        rank = onscreen_count = 0
        pane = None
        panes = []
        if len(lines) >= 8:
            try:
                rank, onscreen_count = map(int, lines[2:4])
                pane = tuple(map(float, lines[4:8]))
                for line in lines[8:]:
                    label, is_target, *geometry = line.split(":")
                    if (
                        label != "pane"
                        or is_target not in {"0", "1"}
                        or len(geometry) != 4
                    ):
                        raise ValueError("Invalid workbook pane")
                    panes.append((is_target == "1", tuple(map(float, geometry))))
            except ValueError as exc:
                raise GlassError("Invalid Excel window geometry") from exc
        deadline = time.monotonic() + 5
        while True:
            windows = [
                w
                for w in self.windows()
                if w["owner_name"] == "Microsoft Excel"
                and w["window_id"] != previous_window_id
            ]
            titled = [w for w in windows if w.get("title") and w["title"] in titles]
            if len(titled) == 1:
                return self._make_target(titled[0])
            if pane:
                enclosed = [w for w in titled or windows if self._encloses(w, pane)]
                tight = [
                    w for w in enclosed if abs(w["bounds"]["width"] - pane[2]) <= 64
                ]
                geom = tight or enclosed
                if len(geom) == 1:
                    return self._make_target(geom[0])
                if len(geom) > 1:
                    overlapping = [
                        is_target
                        for is_target, other in panes
                        if any(self._encloses(w, other) for w in geom)
                    ]
                    if overlapping.count(True) == 1 and len(overlapping) == len(geom):
                        same_geom_rank = overlapping.index(True) + 1
                        return self._make_target(geom[same_geom_rank - 1])
                    workbook_windows = (
                        [
                            w
                            for w in windows
                            if any(self._encloses(w, other) for _, other in panes)
                        ]
                        if panes
                        else windows
                    )
                    if (
                        len(workbook_windows) == onscreen_count
                        and 1 <= rank <= len(workbook_windows)
                        and workbook_windows[rank - 1] in geom
                    ):
                        return self._make_target(workbook_windows[rank - 1])
                    if rank == 1:
                        return self._make_target(geom[0])
            if pane is None and len(windows) == 1:
                return self._make_target(windows[0])
            if time.monotonic() >= deadline:
                raise GlassError(f"No unambiguous Excel window for {path.name}")
            time.sleep(0.1)

    @staticmethod
    def _encloses(window, pane) -> bool:
        left, top, width, height = pane
        b = window["bounds"]
        return (
            b["x"] <= left + 24
            and abs(b["x"] - left) <= 64
            and b["y"] <= top + 16
            and top - b["y"] <= 280
            and b["width"] >= width - 24
            and b["x"] + b["width"] >= left + width - 24
            and b["y"] + b["height"] >= top + height - 24
        )

    @staticmethod
    def _make_target(window) -> NativeTarget:
        return NativeTarget(
            **{
                key: window[key]
                for key in (
                    "window_id",
                    "pid",
                    "owner_name",
                    "title",
                    "bounds",
                    "screen_bounds",
                )
                if key in window
            }
        )

    def open_and_target(self, path: Path, *, sheet: str | None = None) -> NativeTarget:
        if not self.is_available():
            raise GlassError("Native Excel requires Microsoft Excel.app on macOS")
        path = path.expanduser().resolve()
        argv = [str(path), sheet or ""]
        description = self.run(PROBE_WORKBOOK_SCRIPT, argv)
        if description.strip() == "missing":
            excel_app_path = self.app_finder()
            if not isinstance(excel_app_path, (str, Path)):
                raise GlassError(
                    "Cannot resolve Microsoft Excel.app for LaunchServices"
                )
            self.launch_app(Path(excel_app_path), path)
            started = time.monotonic()
            notified = False
            while description.strip() == "missing":
                elapsed = time.monotonic() - started
                if elapsed >= self.open_timeout:
                    raise GlassError(
                        f"Timed out waiting for Microsoft Excel to open {path.name}; approve any prompt in Excel and retry"
                    )
                if elapsed >= 2.5 and not notified:
                    print(
                        f"Waiting for Microsoft Excel to open {path.name} (approve any prompt in Excel if shown)...",
                        file=sys.stderr,
                        flush=True,
                    )
                    notified = True
                time.sleep(min(0.25, self.open_timeout - elapsed))
                description = self.run(PROBE_WORKBOOK_SCRIPT, argv)
        target = self._target(path, description)
        lines = description.strip().splitlines()
        if target.screen_bounds and len(lines) >= 8:
            sb, tb = target.screen_bounds, target.bounds
            reach = 332.0
            excess = tb["x"] + tb["width"] + reach - sb["x"] - sb["width"]
            new_width = float(lines[6]) - excess
            if excess > 4 and tb["x"] - reach < sb["x"] and new_width >= 720:
                description = self.run(
                    FIT_WINDOW_SCRIPT, [str(path), str(round(new_width, 1))]
                )
                deadline = time.monotonic() + 1.5
                expected_width = tb["width"] - excess
                while True:
                    known = next(
                        (
                            w
                            for w in self.windows()
                            if w["window_id"] == target.window_id
                        ),
                        None,
                    )
                    if known is not None:
                        target = self._make_target(known)
                        if abs(target.bounds["width"] - expected_width) <= 4:
                            break
                    if time.monotonic() >= deadline:
                        if known is None:
                            target = self._target(path, description)
                        break
                    time.sleep(0.1)
        return target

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

    if hud_factory is GlassHudProcess:
        ensure_canvas_glass_binary()

    # Opening is read-only; preserve pre-save bytes without creating history.
    initial_bytes = (
        session.path.read_bytes()
        if getattr(session, "path", None) is not None and session.path.is_file()
        else None
    )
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
                if "sheet" in locator:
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
                    getattr(
                        adapter,
                        "refresh_failed_error",
                        "Excel refresh failed; reopen Glass before further workbook operations",
                    )
                )
            if adapter.flush_unsaved_changes(target, session.path):
                with session.journal.locked() as data:
                    if initial_bytes is not None and not data.get("origin"):
                        session.journal._capture_origin(
                            data, {str(session.path): initial_bytes}
                        )
                        session.journal.save(data)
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
                        elements = (
                            adapter.inspect_elements(target, session.path)
                            if hasattr(adapter, "inspect_elements")
                            else inspect_native_hierarchy(target, metro_url=None)[
                                "elements"
                            ]
                        )
                        send({"type": "elements", "items": elements})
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
                                getattr(
                                    adapter,
                                    "citation_error",
                                    "Citation is not a worksheet cell reference",
                                )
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
                                if hasattr(adapter, "visual_anchor"):
                                    anchor = adapter.visual_anchor(
                                        session,
                                        anchor_id,
                                        shot,
                                        event,
                                        current_sheet=current_sheet,
                                    )
                                elif getattr(session, "_surface", None) is not None:
                                    anchor = session.anchor(None)
                                    anchor.anchor_id = anchor_id
                                    anchor.label = "Selected region"
                                    anchor.locator.update(
                                        {
                                            k: event[k]
                                            for k in ("capture_mode", "rect", "element")
                                            if k in event
                                        }
                                    )
                                    anchor.locator["visual_context"] = {
                                        "image": {
                                            k: v for k, v in shot.items() if k != "path"
                                        }
                                    }
                                    anchor.provenance["image_path"] = shot["path"]
                                else:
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
                            elif locator or selected:
                                if hasattr(adapter, "selection_anchor"):
                                    anchor = adapter.selection_anchor(
                                        session, locator, selected
                                    )
                                else:
                                    loc = locator or selected["locator"]
                                    if "spec" in loc:
                                        anchor = session.anchor(loc["spec"])
                                    elif getattr(session, "_surface", None) is not None:
                                        anchor = GlassAnchor(
                                            uuid.uuid4().hex,
                                            session._surface.anchor_kind,
                                            (selected or {}).get(
                                                "label", "Selected region"
                                            ),
                                            loc,
                                            {"target": session.target.raw_target},
                                        )
                                    else:
                                        anchor = session.anchor(
                                            f"{loc['sheet']}!{loc['range']}"
                                        )
                            elif hasattr(adapter, "whole_anchor"):
                                anchor = adapter.whole_anchor(
                                    session, current_sheet=current_sheet
                                )
                            elif getattr(session, "_surface", None) is not None:
                                anchor = session.anchor(None)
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

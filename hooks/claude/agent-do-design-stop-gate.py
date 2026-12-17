#!/usr/bin/env python3
"""Universal turn-end Design Invariant Stop gate across Claude, Codex, Cursor, and Antigravity.

Contract:
1. Peeks `touch_ledger` for THIS session (`0ms` silent `exit 0` when zero UI files
   were edited by this agent — never inspects `git status`, so other lanes' edits
   and untracked files never false-positive).
2. Verifies `~/.agent-do/design/receipts/<session_key>.json` written by
   `agent-do design audit <url|html>`:
   - If `clean == True` AND `audited_at >= max(mtime(f) for f in existing_ui_files)`,
     consumes the session ledger and exits `0`.
3. Otherwise:
   - If `stop_hook_active`, `continuationActive`, or Cursor `loop_count > 0` is
     already true, consumes the ledger and exits `0` so an offline/no-server turn
     can NEVER infinite-loop.
   - Else emits a one-shot `{"decision": "block", "reason": ...}` instructing the
     agent to run `agent-do design audit <localhost-url|html>` across 375/768/1440
     and fix every reported `file:line` defect until `exit 0`.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

# Cap listed UI filenames in the Stop reason so large component refactors stay concise.
MAX_FILES_LISTED = 6


def _load_is_ui_file():
    sibling = Path(__file__).resolve().parent / "agent-do-design-check.py"
    spec = importlib.util.spec_from_file_location("agent_do_design_check", sibling)
    if spec is None or spec.loader is None:
        raise RuntimeError("unable to load agent-do-design-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.is_ui_file


def _receipt_path(session_key: str) -> Path:
    home = Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do"))
    return home / "design" / "receipts" / f"{session_key}.json"


def _already_continuing(payload: dict) -> bool:
    if bool(payload.get("stop_hook_active")) or bool(payload.get("continuationActive")):
        return True
    try:
        if int(payload.get("loop_count") or 0) > 0:
            return True
    except (TypeError, ValueError):
        pass
    status = payload.get("status")
    if isinstance(status, str) and status.lower() in {"aborted", "error"}:
        return True
    return False


def _resolve_cwd(payload: dict) -> Path:
    raw = payload.get("cwd")
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip()).resolve()
    roots = payload.get("workspace_roots") or payload.get("workspacePaths")
    if isinstance(roots, list) and roots and isinstance(roots[0], str):
        return Path(roots[0]).resolve()
    return Path.cwd().resolve()


def run(payload: object) -> None:
    if not isinstance(payload, dict):
        return
    event = str(payload.get("hook_event_name") or "Stop")
    if event not in {"Stop", "stop"}:
        return

    import touch_ledger

    key, _ = touch_ledger.session_key(payload)
    entries = touch_ledger.peek(key)
    if not entries:
        return

    cwd = _resolve_cwd(payload)
    is_ui_file = _load_is_ui_file()

    seen: set[Path] = set()
    touched_ui: list[Path] = []
    for entry in entries:
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        candidate = Path(raw_path)
        entry_cwd = (
            Path(entry["cwd"])
            if isinstance(entry.get("cwd"), str) and entry.get("cwd")
            else cwd
        )
        if not is_ui_file(candidate, cwd=entry_cwd):
            continue
        if candidate not in seen:
            seen.add(candidate)
            touched_ui.append(candidate)

    # Zero UI files touched this turn -> 0ms silent exit 0 without touching receipts.
    if not touched_ui:
        return

    existing_ui = [p for p in touched_ui if p.is_file()]
    if not existing_ui:
        touch_ledger.read_and_consume(key)
        return

    latest_mtime = max(p.stat().st_mtime for p in existing_ui)
    receipt_file = _receipt_path(key)
    why_failed = "no design audit receipt recorded for this session"

    if receipt_file.is_file():
        try:
            receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            receipt = None
        if isinstance(receipt, dict):
            audited_at = float(receipt.get("audited_at") or 0.0)
            is_clean = receipt.get("clean") is True
            # Allow 5ms filesystem timestamp quantization tolerance when audit runs in the same tick.
            if is_clean and audited_at + 0.005 >= latest_mtime:
                touch_ledger.read_and_consume(key)
                return
            if not is_clean:
                errs = int(receipt.get("error_count") or 0)
                why_failed = f"last design audit failed with {errs} error(s)"
            elif audited_at + 0.005 < latest_mtime:
                why_failed = "UI files were modified after the last design audit"

    # Single-bounce safety lock: never trap an agent in an infinite Stop loop.
    if _already_continuing(payload):
        touch_ledger.read_and_consume(key)
        return

    rel_names: list[str] = []
    for path in existing_ui:
        try:
            rel_names.append(path.relative_to(cwd).as_posix())
        except ValueError:
            rel_names.append(path.name)

    shown = rel_names[:MAX_FILES_LISTED]
    file_summary = ", ".join(shown)
    if len(rel_names) > len(shown):
        file_summary += f" (+{len(rel_names) - len(shown)} more)"

    native_ui = any(path.suffix.lower() == ".swift" for path in existing_ui)
    audit_scope = "native" if native_ui else "375/768/1440"
    reason = (
        f"Touched UI files ({file_summary}) lack a passing post-edit {audit_scope} design audit "
        f"({why_failed}). Run `agent-do design audit <localhost-url-or-html>` "
        "(native UI: `agent-do design audit --ios` or `agent-do design audit --app NAME_OR_PID`) "
        f"(include `--routes /proto-1,/proto-2,/proto-3` when exploring prototype routes), "
        f"fix every reported `file:line` defect, and re-run until `exit 0`."
    )

    output: dict[str, object] = {"decision": "block", "reason": reason}
    if event == "stop":
        output["followup_message"] = reason
    print(json.dumps(output))


def main() -> None:
    if os.environ.get("AGENT_DO_DESIGN_STOP_GATE", "").strip() == "0":
        return
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    try:
        run(payload)
    except Exception:
        return


if __name__ == "__main__":
    main()

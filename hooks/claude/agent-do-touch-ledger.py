#!/usr/bin/env python3
"""Record session-owned file changes without linting or blocking a tool.

Prompt and pre-tool events initialize hygiene snapshots; post-tool events
record the delta. The design touch ledger still records explicit edits only.
Both ledgers live under AGENT_DO_HOME and use the runtime's session identity.
Malformed payloads and recording errors do not interrupt a completed tool.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    repo_lib = Path(__file__).resolve().parents[2] / "lib"
    sys.path.insert(0, str(repo_lib))
    try:
        import touch_ledger  # type: ignore
    except Exception:
        return
    # The runtime label is provenance, so it is stated or inferred, never
    # defaulted: the env var when a shim set it (hooks/codex/ does), else the
    # identity each runtime exports to its hook subprocesses, else left empty.
    runtime = os.environ.get("AGENT_DO_HOOK_RUNTIME", "")
    if not runtime:
        if os.environ.get("CODEX_THREAD_ID"):
            runtime = "codex"
        elif os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDECODE"):
            runtime = "claude"
        elif os.environ.get("CURSOR_TRACE_ID") or os.environ.get("CURSOR_SESSION_ID"):
            runtime = "cursor"
    try:
        import hygiene_turn_ledger
        hygiene_turn_ledger.record(payload)
    except Exception:
        pass
    if payload.get("hook_event_name") in {"UserPromptSubmit", "PreInvocation", "beforeSubmitPrompt", "PreToolUse", "preToolUse"}:
        return
    try:
        touch_ledger.record(payload, runtime=runtime)
    except Exception:
        return


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Cursor sessionStart hook adapter for agent-do."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cursor_compat import (  # noqa: E402
    claude_to_cursor_output,
    normalize_cwd,
    resolve_agent_do_dir,
    resolve_repo,
    run_canonical_hook,
)


def main() -> None:
    try:
        raw = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    if not isinstance(raw, dict):
        sys.exit(0)

    repo = resolve_repo()
    if repo is None:
        sys.exit(0)

    payload = dict(raw)
    payload["cwd"] = normalize_cwd(raw)

    sys.path.insert(0, str(repo / "lib"))
    from hook_identity import complete_pin, cursor_session, session_updates

    host_session = cursor_session(raw)
    updates = session_updates(host_session, os.environ, "cursor")
    # Exactly one id drives the returned environment and the shared hook.
    payload["session_id"] = updates["AGENT_DO_COORD_SESSION"]

    claude_output = run_canonical_hook(repo, "hooks/claude/agent-do-session-start.sh", payload)
    cursor_output = claude_to_cursor_output(claude_output)

    env = cursor_output.setdefault("env", {})
    env.update(updates)
    if complete_pin(os.environ):
        env["MANNA_SESSION_ID"] = os.environ["MANNA_SESSION_ID"]
        env["MANNA_SESSION_TOKEN"] = os.environ["MANNA_SESSION_TOKEN"]

    agent_do_dir = resolve_agent_do_dir()
    if agent_do_dir:
        current_path = os.environ.get("PATH", "")
        if agent_do_dir not in current_path.split(os.pathsep):
            env["PATH"] = f"{agent_do_dir}{os.pathsep}{current_path}"

    if cursor_output:
        print(json.dumps(cursor_output))

    sys.exit(0)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Codex PreToolUse hook wrapper for the checked-in agent-do router.

Codex supports `hookSpecificOutput.additionalContext` on PreToolUse as of
the May 2026 hooks release, so this wrapper runs the repo's hook directly
with stdin/stdout pass-through via `runpy.run_path`. The agent sees the
nudge identically to how Claude Code sees it.

Install:
    cp hooks/codex/agent-do-pretooluse-check.py ~/.codex/hooks/

The repo location is resolved in priority order:
    1. AGENT_DO_REPO env var
    2. AGENT_DO_HOME/install-path (or ~/.agent-do/install-path) breadcrumb
    3. Path(__file__).resolve().parents[2] (when invoked from a repo checkout)
    4. Resolved target of `agent-do` on PATH
"""

from __future__ import annotations

import os
import runpy
import shutil
import sys
from pathlib import Path


def candidate_roots() -> list[Path]:
    roots: list[Path] = []

    env_root = os.environ.get("AGENT_DO_REPO")
    if env_root:
        roots.append(Path(env_root).expanduser())

    agent_home = Path(
        os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do")
    ).expanduser()
    for breadcrumb in (
        agent_home / "install-path",
        Path.home() / ".agent-do" / "install-path",
    ):
        if breadcrumb.is_file():
            try:
                text = breadcrumb.read_text(encoding="utf-8").strip()
                if text:
                    roots.append(Path(text).expanduser())
            except OSError:
                pass

    here = Path(__file__).resolve()
    if len(here.parents) >= 3:
        roots.append(here.parents[2])

    which_bin = shutil.which("agent-do")
    if which_bin:
        try:
            roots.append(Path(which_bin).resolve().parent)
        except OSError:
            pass

    return roots


def main() -> None:
    seen: set[Path] = set()
    for root in candidate_roots():
        if root in seen:
            continue
        seen.add(root)
        hook = root / "hooks" / "claude" / "agent-do-pretooluse-check.py"
        if hook.is_file():
            sys.path.insert(0, str(root / "lib"))
            os.environ["AGENT_DO_HOOK_RUNTIME"] = "codex"
            runpy.run_path(str(hook), run_name="__main__")
            return


if __name__ == "__main__":
    main()

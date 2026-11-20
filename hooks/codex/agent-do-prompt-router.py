#!/usr/bin/env python3
"""Codex UserPromptSubmit hook wrapper for the checked-in agent-do router.

Runs the repo's `hooks/claude/agent-do-prompt-router.py` with stdin/stdout
pass-through via `runpy.run_path`. The agent sees the same routing nudges
Claude Code sees: AI-classified coord requirements, tool suggestions,
docs-retrieval / design-toolkit / completion-check context.

Install:
    cp hooks/codex/agent-do-prompt-router.py ~/.codex/hooks/

Repo resolution order:
    1. AGENT_DO_REPO env var
    2. ~/.agent-do/install-path breadcrumb
    3. ~/Custom-Coding/agent-do (default fallback; edit if needed)
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path


def candidate_roots() -> list[Path]:
    roots: list[Path] = []

    env_root = os.environ.get("AGENT_DO_REPO")
    if env_root:
        roots.append(Path(env_root).expanduser())

    breadcrumb = Path.home() / ".agent-do" / "install-path"
    if breadcrumb.exists():
        try:
            roots.append(Path(breadcrumb.read_text().strip()).expanduser())
        except OSError:
            pass

    roots.append(Path.home() / "Custom-Coding" / "agent-do")
    return roots


def main() -> None:
    for root in candidate_roots():
        hook = root / "hooks" / "claude" / "agent-do-prompt-router.py"
        if hook.exists():
            sys.path.insert(0, str(root / "lib"))
            # The shared router names its coord and Manna children after the
            # session in the payload, and what that means depends on the
            # runtime: under Codex the thread id Codex itself exports stays
            # the Manna identity (mn-5eb799).
            os.environ["AGENT_DO_HOOK_RUNTIME"] = "codex"
            runpy.run_path(str(hook), run_name="__main__")
            return


if __name__ == "__main__":
    main()

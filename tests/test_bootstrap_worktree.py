#!/usr/bin/env python3
"""Regression tests for linked Git worktree resolution in agent-do bootstrap (mn-b0a28e)."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP = REPO_ROOT / "bin" / "bootstrap"


def run_git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )


def test_linked_worktree_inherits_bootstrapped_primary_root() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        primary = base / "primary-repo"
        primary.mkdir()
        run_git(primary, "init", "-b", "main")
        run_git(primary, "config", "user.email", "test@example.com")
        run_git(primary, "config", "user.name", "Test")
        (primary / "AGENTS.md").write_text(
            "Uses agent-do zpc and agent-do manna.\n", encoding="utf-8"
        )
        run_git(primary, "add", "AGENTS.md")
        run_git(primary, "commit", "-m", "init")

        wt = primary / ".dev" / "worktrees" / "manna-mn-123456"
        run_git(primary, "worktree", "add", "-b", "manna/mn-123456", str(wt))

        # Before primary has .zpc/.manna, recommend from worktree points at primary root (never worktree)
        pre = subprocess.run(
            ["bash", str(BOOTSTRAP), "--recommend", "--json", "--cwd", str(wt)],
            check=True,
            capture_output=True,
            text=True,
        )
        pre_data = json.loads(pre.stdout)
        assert pre_data["project_root"] == str(primary), pre_data
        assert pre_data["project_name"] == "primary-repo", pre_data
        assert pre_data["needs_bootstrap"] is True, pre_data

        # Once primary is bootstrapped (.zpc + strict v2 .manna + .handoff), worktree needs zero bootstrap
        (primary / ".zpc").mkdir()
        (primary / ".manna").mkdir()
        (primary / ".handoff").mkdir()
        (primary / ".manna" / "board.yaml").write_text(
            "workflow: strict\n", encoding="utf-8"
        )
        (primary / ".manna" / "workflow.yaml").write_text(
            "version: 2\n", encoding="utf-8"
        )
        (primary / ".manna" / "federation.yaml").write_text(
            "version: 1\n", encoding="utf-8"
        )
        (primary / ".handoff" / "README.md").write_text(
            "# Handoffs\n", encoding="utf-8"
        )

        post = subprocess.run(
            ["bash", str(BOOTSTRAP), "--recommend", "--json", "--cwd", str(wt)],
            check=True,
            capture_output=True,
            text=True,
        )
        post_data = json.loads(post.stdout)
        assert post_data["project_root"] == str(primary), post_data
        assert post_data["needs_bootstrap"] is False, post_data
        assert post_data["pending_actions"] == [], post_data
        assert post_data["ask_prompt"] == "", post_data


if __name__ == "__main__":
    test_linked_worktree_inherits_bootstrapped_primary_root()
    print("OK: test_linked_worktree_inherits_bootstrapped_primary_root")

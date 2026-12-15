#!/usr/bin/env python3
"""Regression coverage for ZPC v2 Phase 1 (mn-bbe674, docs/ZPC-V2.md).

Verifies:
1. Claude SessionStart hook (`hooks/claude/agent-do-session-start.sh`) injects
   zero ZPC lessons, decisions, or global preferences even when `.zpc/memory/`
   and `global-lessons.jsonl` are populated, and writes no `session-*.baseline`
   markers.
2. Codex SessionStart hook (`hooks/codex/agent-do-session-start.py`) injects
   zero ZPC lessons, decisions, or global preferences.
3. The Stop write-nudge hook (`agent-do-zpc-write-nudge.sh`) is removed from
   the repository, from `install.sh` registration/hook specs, and from
   the shared runner's `STOP_HOOKS` (Antigravity and OpenCode).
4. ZPC templates carry no mandatory lesson-logging quotas or startup-inject
   instructions.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ZPCPhase1ZeroStartupAndNoNagTests(unittest.TestCase):
    def test_write_nudge_removed_everywhere(self) -> None:
        self.assertFalse(
            (ROOT / "hooks" / "claude" / "agent-do-zpc-write-nudge.sh").exists(),
            "agent-do-zpc-write-nudge.sh must be deleted",
        )
        install_text = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("Stop||agent-do-zpc-write-nudge.sh", install_text)
        self.assertNotIn("hooks/claude/agent-do-zpc-write-nudge.sh", install_text)

        # The Antigravity and OpenCode adapters run the runner's tables.
        runner_text = (ROOT / "lib" / "hook_runner.py").read_text(encoding="utf-8")
        self.assertIn("STOP_HOOKS = (", runner_text)
        for source in (ROOT / "lib" / "hook_runner.py", *(ROOT / "hooks" / "antigravity").glob("*.py"), *(ROOT / "hooks" / "opencode").iterdir()):
            if source.is_file():
                self.assertNotIn("agent-do-zpc-write-nudge.sh", source.read_text(encoding="utf-8"), source)

    def test_templates_omit_lesson_quotas_and_startup_inject(self) -> None:
        tmpl_dir = ROOT / "tools" / "agent-zpc" / "templates"
        for path in sorted(tmpl_dir.glob("*.tmpl")):
            body = path.read_text(encoding="utf-8")
            self.assertNotIn("Lessons logged:", body, path.name)
            self.assertNotIn("error-resolution pairs", body.lower(), path.name)

    def test_claude_and_codex_session_start_emit_zero_zpc_dump(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zpc-v2-start-") as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            (repo / ".zpc" / "memory").mkdir(parents=True)
            (repo / ".zpc" / "memory" / "lessons.jsonl").write_text(
                json.dumps(
                    {
                        "id": "les-deadbeef",
                        "date": "2026-12-01",
                        "takeaway": "SECRET_SENTINEL_PROJECT_LESSON_DO_NOT_INJECT",
                        "tags": ["test"],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (repo / ".zpc" / "memory" / "decisions.jsonl").write_text(
                json.dumps(
                    {
                        "id": "dec-deadbeef",
                        "date": "2026-12-01",
                        "chosen": "SECRET_SENTINEL_DECISION_DO_NOT_INJECT",
                        "rationale": "stale",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            home = tmp / "home"
            (home / ".agent-do" / "zpc").mkdir(parents=True)
            (home / ".agent-do" / "zpc" / "global-lessons.jsonl").write_text(
                json.dumps(
                    {
                        "id": "les-global01",
                        "date": "2026-12-01",
                        "takeaway": "SECRET_SENTINEL_GLOBAL_PREF_DO_NOT_INJECT",
                        "tags": ["preference"],
                        "when": [{"kind": "always", "match": ""}],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["HOME"] = str(home)
            env["AGENT_DO_HOME"] = str(home / ".agent-do")
            env["AGENT_DO_BOOTSTRAP_PROMPT_MODE"] = "disabled"
            env["PATH"] = f"{ROOT}:{env.get('PATH', '/usr/bin:/bin')}"

            payload = json.dumps(
                {"cwd": str(repo), "session_id": "11111111-2222-4333-8444-555555555555"}
            )

            # 1. Claude SessionStart hook
            claude_res = subprocess.run(
                ["bash", str(ROOT / "hooks" / "claude" / "agent-do-session-start.sh")],
                input=payload,
                cwd=repo,
                env=env,
                text=True,
                capture_output=True,
                timeout=15,
                check=True,
            )
            claude_ctx = json.loads(claude_res.stdout)["hookSpecificOutput"][
                "additionalContext"
            ]
            for sentinel in (
                "SECRET_SENTINEL_PROJECT_LESSON_DO_NOT_INJECT",
                "SECRET_SENTINEL_DECISION_DO_NOT_INJECT",
                "SECRET_SENTINEL_GLOBAL_PREF_DO_NOT_INJECT",
                "## ZPC Project Memory",
                "## ZPC Memory Available",
                "## ZPC Preferences",
            ):
                self.assertNotIn(sentinel, claude_ctx)

            state_dir = repo / ".zpc" / ".state"
            baselines = (
                list(state_dir.glob("session-*.baseline")) if state_dir.exists() else []
            )
            self.assertEqual(
                baselines, [], "SessionStart must not write Stop-nudge baseline files"
            )

            # 2. Codex SessionStart hook
            codex_res = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "hooks" / "codex" / "agent-do-session-start.py"),
                ],
                input=payload,
                cwd=repo,
                env=env,
                text=True,
                capture_output=True,
                timeout=15,
                check=True,
            )
            codex_ctx = json.loads(codex_res.stdout)["hookSpecificOutput"][
                "additionalContext"
            ]
            for sentinel in (
                "SECRET_SENTINEL_PROJECT_LESSON_DO_NOT_INJECT",
                "SECRET_SENTINEL_DECISION_DO_NOT_INJECT",
                "SECRET_SENTINEL_GLOBAL_PREF_DO_NOT_INJECT",
                "## ZPC Project Memory",
                "## ZPC Memory Available",
                "## ZPC Preferences",
            ):
                self.assertNotIn(sentinel, codex_ctx)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)

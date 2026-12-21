#!/usr/bin/env python3
"""Verify overseer Lead boundaries on Manna claims, subagent PreToolUse, and Coord stopped revival."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRETOOL_HOOK = ROOT / "hooks" / "claude" / "agent-do-pretooluse-check.py"

_spec = importlib.util.spec_from_file_location(
    "git_integration_fixtures", ROOT / "tests" / "test_git_integration.py"
)
assert _spec is not None and _spec.loader is not None
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


class OverseerBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.base = dict(os.environ)
        for key in (
            *fx.THREAD_ENV_KEYS,
            "ANTIGRAVITY_CONVERSATION_ID",
            "AGY_SESSION_ID",
            "CURSOR_SESSION_ID",
            "DROID_SESSION_ID",
            "AMP_THREAD_ID",
            "OPENCODE_SESSION_ID",
            "AGENT_DO_COORD_SESSION",
            "MANNA_SESSION_ID",
            "MANNA_SESSION_TOKEN",
            "CLAUDE_SESSION_ID",
        ):
            self.base.pop(key, None)
        self.base["HOME"] = str(self.root / "home")
        self.base["AGENT_DO_HOME"] = str(self.root / "agent-do-home")
        self.base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
        self.base["AGENT_DO_HOOK_AI"] = "off"
        self.base["MANNA_OPERATOR"] = "0"
        self.estate = fx.Estate(self.root, "overseer-bounds", self.base, enable=False)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_pretool(self, payload: dict, env: dict[str, str]) -> dict:
        proc = subprocess.run(
            [sys.executable, str(PRETOOL_HOOK)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            cwd=str(self.estate.primary),
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def test_overseer_cannot_claim_worker_items_until_role_is_builder(self) -> None:
        lead = fx.Session(self.base, "lead-lane")
        fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
        fx.coord_json(
            ["role", "set", "overseer", "--territory", "."],
            cwd=self.estate.primary,
            env=lead.env,
        )

        item = self.estate.create("Worker implementation item")
        refused = subprocess.run(
            [str(fx.MANNA), "claim", item],
            cwd=str(self.estate.primary),
            env=lead.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        combined = refused.stdout + refused.stderr
        self.assertIn("overseer", combined)
        self.assertIn("agent-do manna dispatch", combined)

        fx.coord_json(
            ["role", "set", "builder", "--territory", "."],
            cwd=self.estate.primary,
            env=lead.env,
        )
        allowed = subprocess.run(
            [str(fx.MANNA), "claim", item],
            cwd=str(self.estate.primary),
            env=lead.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stdout or allowed.stderr)

    def test_pretooluse_denies_manna_work_order_subagents_and_overseer_builders(
        self,
    ) -> None:
        lead = fx.Session(self.base, "overseer-subagent-lead")
        touched = fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
        session_id = touched["agent"]["session"]
        fx.coord_json(
            ["role", "set", "overseer", "--territory", "."],
            cwd=self.estate.primary,
            env=lead.env,
        )

        # 1. Any subagent carrying a Manna item id / .handoff/ work order is denied across harnesses.
        for tool_name, tool_input in (
            (
                "invoke_subagent",
                {
                    "TypeName": "self",
                    "Role": "Builder A1",
                    "Prompt": "Execute mn-bdaab5 from .handoff/",
                },
            ),
            (
                "Agent",
                {
                    "subagent_type": "general-purpose",
                    "prompt": "Claim and build mn-bdaab5",
                },
            ),
            (
                "invoke_subagent",
                {
                    "TypeName": "research",
                    "Role": "Reader",
                    "Prompt": "Implement .handoff/mn-bdaab5.md",
                },
            ),
        ):
            out = self._run_pretool(
                {
                    "cwd": str(self.estate.primary),
                    "session_id": session_id,
                    "tool_name": tool_name,
                    "tool_input": tool_input,
                },
                lead.env,
            )
            specific = out.get("hookSpecificOutput", {})
            self.assertEqual(specific.get("permissionDecision"), "deny", out)
            self.assertIn(
                "agent-do manna dispatch", specific.get("permissionDecisionReason", "")
            )

        # 2. Even without an mn-id in the prompt, an overseer Lead cannot spawn a self/builder subagent.
        builder_sub = self._run_pretool(
            {
                "cwd": str(self.estate.primary),
                "session_id": session_id,
                "tool_name": "invoke_subagent",
                "tool_input": {
                    "TypeName": "self",
                    "Role": "Code Builder",
                    "Prompt": "Refactor the star catalog module",
                },
            },
            lead.env,
        )
        self.assertEqual(
            builder_sub.get("hookSpecificOutput", {}).get("permissionDecision"),
            "deny",
            builder_sub,
        )

        # 3. Read-only research/Explore discovery without Manna work orders and image-generator remain allowed.
        for allowed_input in (
            {
                "TypeName": "research",
                "Role": "Explorer",
                "Prompt": "Survey existing parser entrypoints",
            },
            {
                "TypeName": "image-generator",
                "Role": "Icon",
                "Prompt": "Generate a monochrome badge",
            },
        ):
            allowed = self._run_pretool(
                {
                    "cwd": str(self.estate.primary),
                    "session_id": session_id,
                    "tool_name": "invoke_subagent",
                    "tool_input": allowed_input,
                },
                lead.env,
            )
            self.assertNotEqual(
                allowed.get("hookSpecificOutput", {}).get("permissionDecision"),
                "deny",
                allowed,
            )

    def test_stopped_coord_session_stays_stopped_on_polls_and_revives_on_live_turn_or_touch(
        self,
    ) -> None:
        anchor = subprocess.Popen(["sleep", "60"])
        try:
            lead = fx.Session(self.base, "revival-lead", anchor=anchor)
            lead.env.pop("AGENT_DO_COORD_SESSION", None)
            seeded = fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
            session_id = seeded["agent"]["session"]
            agent_id = seeded["agent_id"]
            lead.env["AGENT_DO_COORD_SESSION"] = session_id

            reader = fx.Session(self.base, "reader-peer")
            fx.coord_json(
                ["stop", "--note", "done for tonight"],
                cwd=self.estate.primary,
                env=lead.env,
            )

            def status_of() -> str:
                peers = fx.coord_json(
                    ["peers", "--all"], cwd=self.estate.primary, env=reader.env
                )["peers"]
                return {p["agent_id"]: p["status"] for p in peers}[agent_id]

            self.assertEqual(status_of(), "stopped")

            # Passive polls from the same live anchor must NOT undo explicit retirement.
            fx.coord_json(["peers", "--all"], cwd=self.estate.primary, env=lead.env)
            fx.coord_json(
                ["interrupts", "--mark-seen"], cwd=self.estate.primary, env=lead.env
            )
            self.assertEqual(status_of(), "stopped")

            # A new user turn (PreInvocation / UserPromptSubmit) on the still-alive anchor revives presence.
            pulse_proc = subprocess.run(
                [str(fx.COORD), "pulse", "record", "--from-hook"],
                input=json.dumps(
                    {
                        "hook_event_name": "PreInvocation",
                        "session_id": session_id,
                        "cwd": str(self.estate.primary),
                        "prompt": "how's it looking today",
                    }
                ),
                text=True,
                capture_output=True,
                cwd=str(self.estate.primary),
                env=lead.env,
                check=False,
            )
            self.assertEqual(pulse_proc.returncode, 0)
            self.assertEqual(status_of(), "active")

            # Explicit touch on a still-alive stopped session also revives it.
            fx.coord_json(["stop"], cwd=self.estate.primary, env=lead.env)
            self.assertEqual(status_of(), "stopped")
            fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
            self.assertEqual(status_of(), "active")

            # Once the anchor process actually dies, neither touch nor pulse with same_anchor may revive it.
            anchor.terminate()
            anchor.wait()
            fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
            self.assertEqual(status_of(), "dead")
        finally:
            if anchor.poll() is None:
                anchor.terminate()
                anchor.wait()


if __name__ == "__main__":
    unittest.main()

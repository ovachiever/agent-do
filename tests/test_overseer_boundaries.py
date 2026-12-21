#!/usr/bin/env python3
"""Verify overseer Lead boundaries across Manna claims, all 7 harness PreToolUse subagent seams, and Coord stopped revival."""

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
CODEX_PRETOOL_HOOK = ROOT / "hooks" / "codex" / "agent-do-pretooluse-check.py"
CURSOR_PRETOOL_HOOK = ROOT / "hooks" / "cursor" / "agent-do-pretooluse-check.py"
OPENCODE_HOOK = ROOT / "hooks" / "opencode" / "agent-do-opencode-hook.py"
DROID_PRETOOL_HOOK = ROOT / "hooks" / "droid" / "agent-do-pretooluse-check.py"
AMP_HOOK = ROOT / "hooks" / "amp" / "agent-do-amp-hook.py"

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
        self.base["AGENT_DO_REPO"] = str(ROOT)
        self.base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
        self.base["AGENT_DO_HOOK_AI"] = "off"
        self.base["MANNA_OPERATOR"] = "0"
        self.estate = fx.Estate(self.root, "overseer-bounds", self.base, enable=False)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_hook(
        self,
        script: Path,
        payload: dict,
        env: dict[str, str],
        args: list[str] | None = None,
    ) -> dict:
        proc = subprocess.run(
            [sys.executable, str(script), *(args or [])],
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

    def test_role_and_custody_laws_allow_builder_and_lead_read_only_searches_while_denying_worker_subagents(
        self,
    ) -> None:
        lead = fx.Session(self.base, "overseer-subagent-lead")
        touched = fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
        lead_session_id = touched["agent"]["session"]
        fx.coord_json(
            ["role", "set", "overseer", "--territory", "."],
            cwd=self.estate.primary,
            env=lead.env,
        )

        # 1. Overseer Lead cannot spawn write-capable subagents (with or without an mn-id in the prompt).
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
                "invoke_subagent",
                {
                    "TypeName": "self",
                    "Role": "Code Builder",
                    "Prompt": "Refactor the star catalog module",
                },
            ),
            (
                "Agent",
                {
                    "subagent_type": "general-purpose",
                    "prompt": "Implement the parser changes",
                },
            ),
        ):
            out = self._run_hook(
                PRETOOL_HOOK,
                {
                    "cwd": str(self.estate.primary),
                    "session_id": lead_session_id,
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

        # 2. Overseer Lead CAN use read-only research/Explore subagents even when referencing mn-ids / .handoff/ for planning,
        #    and CAN use image-generator, UNLESS delegating `agent-do manna claim|done|submit`.
        for allowed_input in (
            {
                "TypeName": "research",
                "Role": "Explorer",
                "Prompt": "Read .handoff/mn-bdaab5.md and list all call sites",
            },
            {
                "subagent_type": "Explore",
                "prompt": "Survey files needed to plan mn-bdaab5",
            },
            {
                "TypeName": "image-generator",
                "Role": "Icon",
                "Prompt": "Generate a monochrome badge",
            },
        ):
            allowed = self._run_hook(
                PRETOOL_HOOK,
                {
                    "cwd": str(self.estate.primary),
                    "session_id": lead_session_id,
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

        custody_denied = self._run_hook(
            PRETOOL_HOOK,
            {
                "cwd": str(self.estate.primary),
                "session_id": lead_session_id,
                "tool_name": "invoke_subagent",
                "tool_input": {
                    "TypeName": "research",
                    "Role": "Proxy",
                    "Prompt": "Run agent-do manna claim mn-bdaab5",
                },
            },
            lead.env,
        )
        self.assertEqual(
            custody_denied.get("hookSpecificOutput", {}).get("permissionDecision"),
            "deny",
            custody_denied,
        )

        # 3. A Builder worker CAN mention its own mn-id and .handoff/ in read-only or internal helpers,
        #    while still forbidden from telling an in-process subagent to run `agent-do manna claim/done`.
        builder = fx.Session(self.base, "builder-worker")
        builder_touch = fx.coord_json(
            ["touch"], cwd=self.estate.primary, env=builder.env
        )
        builder_sid = builder_touch["agent"]["session"]
        fx.coord_json(
            ["role", "set", "builder", "--territory", "."],
            cwd=self.estate.primary,
            env=builder.env,
        )
        for builder_input in (
            {
                "subagent_type": "Explore",
                "prompt": "Read .handoff/mn-bdaab5.md and find every caller",
            },
            {
                "subagent_type": "general-purpose",
                "prompt": "Draft unit tests for mn-bdaab5 helper module",
            },
        ):
            ok = self._run_hook(
                PRETOOL_HOOK,
                {
                    "cwd": str(self.estate.primary),
                    "session_id": builder_sid,
                    "tool_name": "Agent",
                    "tool_input": builder_input,
                },
                builder.env,
            )
            self.assertNotEqual(
                ok.get("hookSpecificOutput", {}).get("permissionDecision"), "deny", ok
            )

        # 4. An unassigned fresh Lead (no coord role set yet) still cannot delegate an mn-id work order to a write-capable subagent.
        unassigned = fx.Session(self.base, "fresh-unassigned-lead")
        unassigned_denied = self._run_hook(
            PRETOOL_HOOK,
            {
                "cwd": str(self.estate.primary),
                "session_id": "fresh-unassigned-session",
                "tool_name": "Agent",
                "tool_input": {
                    "subagent_type": "general-purpose",
                    "prompt": "Build mn-bdaab5 from .handoff/mn-bdaab5.md",
                },
            },
            unassigned.env,
        )
        self.assertEqual(
            unassigned_denied.get("hookSpecificOutput", {}).get("permissionDecision"),
            "deny",
            unassigned_denied,
        )

    def test_all_harness_adapters_enforce_overseer_subagent_denial(self) -> None:
        def make_overseer(session_id: str) -> dict[str, str]:
            env = dict(
                self.base,
                AGENT_DO_COORD_SESSION=session_id,
                CLAUDE_SESSION_ID=session_id,
            )
            fx.coord_json(["touch"], cwd=self.estate.primary, env=env)
            fx.coord_json(
                ["role", "set", "overseer", "--territory", "."],
                cwd=self.estate.primary,
                env=env,
            )
            return env

        # Codex adapter
        codex_sid = "codex-lead-123456"
        codex_env = make_overseer(codex_sid)
        codex_out = self._run_hook(
            CODEX_PRETOOL_HOOK,
            {
                "cwd": str(self.estate.primary),
                "session_id": codex_sid,
                "tool_name": "spawn_agent",
                "tool_input": {"prompt": "Build feature"},
            },
            codex_env,
        )
        self.assertEqual(
            codex_out.get("hookSpecificOutput", {}).get("permissionDecision"),
            "deny",
            codex_out,
        )

        # Cursor adapter
        cursor_sid = "cursor-lead-123456"
        cursor_env = make_overseer(cursor_sid)
        cursor_out = self._run_hook(
            CURSOR_PRETOOL_HOOK,
            {
                "cwd": str(self.estate.primary),
                "conversation_id": cursor_sid,
                "tool_name": "Task",
                "tool_input": {"prompt": "Build feature"},
            },
            cursor_env,
        )
        self.assertEqual(cursor_out.get("permission"), "deny", cursor_out)

        # OpenCode adapter
        oc_sid = "ses_opencodelead1234"
        oc_env = make_overseer(oc_sid)
        oc_out = self._run_hook(
            OPENCODE_HOOK,
            {
                "cwd": str(self.estate.primary),
                "sessionID": oc_sid,
                "tool": "task",
                "input": {"prompt": "Build feature"},
            },
            oc_env,
            args=["PreToolUse"],
        )
        self.assertIn("agent-do manna dispatch", oc_out.get("deny", ""), oc_out)

        # Droid adapter
        droid_sid = "droid-lead-123456"
        droid_env = make_overseer(droid_sid)
        droid_out = self._run_hook(
            DROID_PRETOOL_HOOK,
            {
                "cwd": str(self.estate.primary),
                "session_id": droid_sid,
                "tool_name": "Task",
                "tool_input": {"prompt": "Build feature"},
            },
            droid_env,
        )
        self.assertEqual(
            droid_out.get("hookSpecificOutput", {}).get("permissionDecision"),
            "deny",
            droid_out,
        )

        # Amp adapter (Amp thread IDs start with T-)
        amp_sid = "T-amplead12345678"
        amp_env = make_overseer(amp_sid)
        amp_out = self._run_hook(
            AMP_HOOK,
            {
                "cwd": str(self.estate.primary),
                "sessionID": amp_sid,
                "tool": "Task",
                "input": {"prompt": "Build feature"},
            },
            amp_env,
            args=["PreToolUse"],
        )
        self.assertIn("agent-do manna dispatch", amp_out.get("deny", ""), amp_out)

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

            fx.coord_json(["peers", "--all"], cwd=self.estate.primary, env=lead.env)
            fx.coord_json(
                ["interrupts", "--mark-seen"], cwd=self.estate.primary, env=lead.env
            )
            self.assertEqual(status_of(), "stopped")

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

            fx.coord_json(["stop"], cwd=self.estate.primary, env=lead.env)
            self.assertEqual(status_of(), "stopped")
            fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
            self.assertEqual(status_of(), "active")

            anchor.terminate()
            anchor.wait()
            fx.coord_json(["touch"], cwd=self.estate.primary, env=lead.env)
            self.assertEqual(status_of(), "dead")
        finally:
            if anchor.poll() is None:
                anchor.terminate()
                anchor.wait()

    def test_high_signal_first_principles_tripwire_and_first_edit_audit(self) -> None:
        quote = (
            "no duct tape, I don't seek to be pleased by next turn, "
            "I am only pleased by first principles, long horizon engineering"
        )
        touch_hook = ROOT / "hooks" / "claude" / "agent-do-touch-ledger.py"
        env = dict(self.base, CLAUDE_SESSION_ID="fp-tripwire-sess")

        # 1. Routine prompts stay silent while arming the turn stamp.
        for routine in (
            "yes",
            "go",
            "how's it going",
            "1. yes 2. option 1",
            "The ledger has entries concerning you; run `agent-do coord interrupts`.",
        ):
            out = self._run_hook(
                touch_hook,
                {
                    "hook_event_name": "UserPromptSubmit",
                    "cwd": str(self.estate.primary),
                    "session_id": "fp-tripwire-sess",
                    "prompt": routine,
                },
                env,
            )
            self.assertEqual(out, {}, routine)

        # 2. Docs/HTML edits do not fire or consume the code-edit audit.
        doc_out = self._run_hook(
            touch_hook,
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(self.estate.primary),
                "session_id": "fp-tripwire-sess",
                "tool_name": "Write",
                "tool_input": {"file_path": str(self.estate.primary / "docs/notes.md")},
            },
            env,
        )
        self.assertEqual(doc_out, {})

        # 3. First source-code edit of the armed turn fires once with the exact verbatim quote.
        first_edit = self._run_hook(
            touch_hook,
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(self.estate.primary),
                "session_id": "fp-tripwire-sess",
                "tool_name": "Edit",
                "tool_input": {"file_path": str(self.estate.primary / "src/engine.py")},
            },
            env,
        )
        self.assertIn(
            quote,
            first_edit.get("hookSpecificOutput", {}).get("additionalContext", ""),
            first_edit,
        )

        # 4. Subsequent code edits in the same turn stay silent.
        second_edit = self._run_hook(
            touch_hook,
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(self.estate.primary),
                "session_id": "fp-tripwire-sess",
                "tool_name": "Edit",
                "tool_input": {"file_path": str(self.estate.primary / "src/worker.rs")},
            },
            env,
        )
        self.assertEqual(second_edit, {})

        # 5. High-signal bug / screenshot / diagnosis prompts emit the exact verbatim quote at turn start.
        for high_signal in (
            "why is this agent-do lead/worker seemingly not communicating /tmp/CleanShot.png",
            "fix the race condition in notify_verify",
        ):
            fired = self._run_hook(
                touch_hook,
                {
                    "hook_event_name": "UserPromptSubmit",
                    "cwd": str(self.estate.primary),
                    "session_id": "fp-tripwire-sess",
                    "prompt": high_signal,
                },
                env,
            )
            self.assertIn(
                quote,
                fired.get("hookSpecificOutput", {}).get("additionalContext", ""),
                high_signal,
            )


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Execute Cursor adapters from a user-hook directory against real canonical gates.

No model calls, desktop launches, or installed configuration changes. Runtime
ancestry uses the repository's process fixture; Manna and Coord are real tools.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks/cursor"))
sys.path.insert(0, str(ROOT / "lib"))
import cursor_compat as compat
import hygiene_turn_ledger as hygiene
import test_session_identity_inheritance as fixtures

TEMPLATE = json.loads((ROOT / "hooks/cursor/hooks.json.example").read_text())


class Translation(unittest.TestCase):
    def test_event_specific_permission_and_stop_responses(self):
        denied = {
            "hookSpecificOutput": {
                "permissionDecision": "deny",
                "permissionDecisionReason": "Fix the check",
            }
        }
        self.assertEqual(
            compat.claude_to_cursor_output(denied, event="preToolUse"),
            {"permission": "deny", "agent_message": "Fix the check"},
        )
        self.assertEqual(
            compat.claude_to_cursor_output(denied, event="beforeSubmitPrompt"),
            {"continue": False, "user_message": "Fix the check"},
        )
        self.assertEqual(
            compat.claude_to_cursor_output(
                {"decision": "block", "reason": "Repair"}, event="stop"
            ),
            {"followup_message": "Repair"},
        )
        self.assertEqual(compat.claude_to_cursor_output({}, event="stop"), {})

    def test_receipt_does_not_restart_turn_or_leak_claude_fields(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            answer = compat.claude_to_cursor_output(
                {"systemMessage": "Released with findings"}, event="stop"
            )
        self.assertEqual(answer, {})
        self.assertIn("Released with findings", stderr.getvalue())
        answer = compat.claude_to_cursor_output(
            {
                "hookSpecificOutput": {"additionalContext": "Advice", "junk": 1},
                "decision": "approve",
                "junk": 2,
            },
            event="afterFileEdit",
        )
        self.assertEqual(answer, {"additional_context": "Advice"})

    def test_failed_shell_and_continuation_normalization(self):
        payload = compat.normalize_payload(
            {
                "command": "false",
                "exit_code": 1,
                "output": "failed",
                "workspace_roots": ["/project"],
                "conversation_id": "native",
            },
            "afterShellExecution",
        )
        self.assertEqual(payload["tool_name"], "Bash")
        self.assertEqual(payload["tool_input"], {"command": "false"})
        self.assertTrue(payload["tool_response"]["is_error"])
        self.assertEqual(payload["cwd"], "/project")
        self.assertTrue(
            compat.normalize_payload({"loop_count": 1}, "stop")["stop_hook_active"]
        )

    def test_all_stop_findings_survive_and_long_gates_keep_their_budget(self):
        calls = []

        def hook(repo, name, payload, *, timeout):
            calls.append((name, timeout))
            return {"decision": "block", "reason": name}

        with patch.object(compat, "run_canonical_hook", side_effect=hook):
            answer = compat.run_event({"conversation_id": "native"}, "stop", ROOT)
        self.assertEqual(len(calls), 3)
        self.assertEqual([timeout for _, timeout in calls], [4, 28, 28])
        for name, _ in calls:
            self.assertIn(name, answer["followup_message"])
        self.assertEqual(set(answer), {"followup_message"})

    def test_infrastructure_failure_cannot_turn_gate_green(self):
        for event, field, expected in [
            ("sessionStart", "continue", False),
            ("beforeSubmitPrompt", "continue", False),
            ("preToolUse", "permission", "deny"),
            ("stop", "followup_message", "failed"),
        ]:
            with (
                self.subTest(event=event),
                patch.object(
                    compat, "run_canonical_hook", side_effect=compat.HookError("failed")
                ),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                answer = compat.run_event(
                    {"conversation_id": "native", "tool_name": "Shell"}, event, ROOT
                )
                self.assertEqual(
                    answer[field],
                    expected if event != "stop" else "failed\n\nfailed\n\nfailed",
                )
                self.assertNotIn("env", answer)

    def test_canonical_transport_rejects_crashes_malformed_json_and_timeouts(self):
        payload = {"session_id": "native", "cwd": str(ROOT)}
        for code, stdout in [(1, ""), (0, "not json"), (0, "[]")]:
            with (
                self.subTest(code=code, stdout=stdout),
                patch.object(
                    compat.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess([], code, stdout, ""),
                ),
            ):
                with self.assertRaises(compat.HookError):
                    compat.run_canonical_hook(
                        ROOT, "hooks/claude/agent-do-pretooluse-check.py", payload
                    )
        with patch.object(
            compat.subprocess, "run", side_effect=subprocess.TimeoutExpired("hook", 8)
        ):
            with self.assertRaises(compat.HookError):
                compat.run_canonical_hook(
                    ROOT, "hooks/claude/agent-do-pretooluse-check.py", payload
                )
        with patch.object(
            compat.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 2, "", "private diagnostic"),
        ):
            answer = compat.run_canonical_hook(
                ROOT, "hooks/claude/agent-do-pretooluse-check.py", payload
            )
            self.assertEqual(answer["decision"], "block")
            self.assertNotIn("private diagnostic", json.dumps(answer))

    def test_malformed_host_payload_never_crashes_or_leaks_foreign_fields(self):
        for event, raw in [
            ("preToolUse", "[1]"),
            ("sessionStart", "not json"),
            (None, '{"hook_event_name": []}'),
        ]:
            with (
                self.subTest(event=event),
                patch.object(sys, "stdin", io.StringIO(raw)),
                contextlib.redirect_stdout(io.StringIO()) as output,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                compat.main(event)
            answer = json.loads(output.getvalue())
            self.assertNotIn("hookSpecificOutput", answer)
            if event == "preToolUse":
                self.assertEqual(answer["permission"], "deny")
            elif event == "sessionStart":
                self.assertFalse(answer["continue"])
        payload = compat.normalize_payload(
            {"tool_name": [], "tool_input": []}, "preToolUse"
        )
        self.assertEqual(payload["tool_input"], {})
        self.assertEqual(
            compat.claude_to_cursor_output(
                {"hookSpecificOutput": {"permissionDecision": []}}, event="preToolUse"
            ),
            {"permission": "allow"},
        )

    def test_failed_post_tool_check_remains_visible(self):
        with (
            patch.object(
                compat, "run_canonical_hook", side_effect=compat.HookError("unchecked")
            ),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            answer = compat.run_event(
                {"conversation_id": "native"}, "afterFileEdit", ROOT
            )
        self.assertIn("unchecked", answer["additional_context"])
        self.assertEqual(set(answer), {"additional_context"})


class CursorHooks(unittest.TestCase):
    def setUp(self):
        # Prose deliberately excludes .dev and every descendant. Like the
        # canonical prose suite, use an ordinary temporary project here.
        temporary = tempfile.TemporaryDirectory(prefix="cursor-hooks-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.cursor = self.home / ".cursor"
        (self.cursor / "hooks").mkdir(parents=True)
        for source in (ROOT / "hooks/cursor").glob("*.py"):
            shutil.copy2(source, self.cursor / "hooks" / source.name)
        self.env = {k: v for k, v in os.environ.items() if k not in fixtures.SCRUBBED}
        self.env.update(
            HOME=str(self.home),
            AGENT_DO_HOME=str(self.root / "state"),
            AGENT_DO_REPO=str(ROOT),
            PATH=str(ROOT) + os.pathsep + os.environ.get("PATH", ""),
            AGENT_DO_TELEMETRY_SUPPRESS="1",
            AGENT_DO_HOOK_AI="off",
            AGENT_DO_SUGGEST_AI="off",
            AGENT_DO_ZPC_INJECT="0",
            AGENT_DO_ZPC_AUTOINIT="0",
            AGENT_DO_BOOTSTRAP_PROMPT_MODE="disabled",
            AGENT_DO_COORD_ISOLATION_NUDGE="0",
            AGENT_DO_PROSE_LINT="1",
            AGENT_DO_HYGIENE="1",
            AGENT_DO_DESIGN_STOP_GATE="1",
            MANNA_OPERATOR="0",
        )
        self.project = fixtures.fx.Estate(
            self.root, "project", self.env, enable=False
        ).primary
        (self.project / ".gitignore").write_text(".dev/\n")
        fixtures.fx.git(self.project, "add", ".gitignore")
        fixtures.fx.git(self.project, "commit", "-qm", "fixture ignore")
        self.session = str(uuid.uuid4())
        self.runtime = fixtures.runtime_fx.Runtime(
            self.root, self.env, ["cursor-agent"], "cursor"
        )
        self.addCleanup(self.runtime.end)

    def invoke(self, event, *, native=True, env=None, **fields):
        payload = {
            "hook_event_name": event,
            "workspace_roots": [str(self.project)],
            **fields,
        }
        if native:
            payload["conversation_id"] = self.session
        commands = TEMPLATE["hooks"][event]
        self.assertEqual(len(commands), 1)
        argv = shlex.split(commands[0]["command"])
        argv[0] = sys.executable
        self.assertTrue((self.cursor / argv[1]).is_file())
        result = self.runtime.run(
            argv,
            cwd=self.cursor,
            env=env or self.env,
            stdin=json.dumps(payload),
            hook=True,
        )
        self.assertEqual(result["code"], 0, result["stderr"])
        answer = json.loads(result["stdout"])
        self.assertNotIn("hookSpecificOutput", answer)
        self.assertNotIn("decision", answer)
        return answer, result["stderr"]

    def shell_json(self, args, env):
        result = self.runtime.run(args, cwd=self.project, env=env)
        self.assertEqual(result["code"], 0, result["stderr"])
        return json.loads(result["stdout"])

    def test_template_has_only_native_adapters_and_supported_events(self):
        self.assertEqual(TEMPLATE["version"], 1)
        self.assertEqual(set(TEMPLATE["hooks"]), set(compat.EVENTS))
        for event in TEMPLATE["hooks"]:
            self.assertTrue(
                (
                    self.cursor / shlex.split(TEMPLATE["hooks"][event][0]["command"])[1]
                ).is_file()
            )

    def test_session_start_native_identity_and_command_hook_parity(self):
        inherited = {
            key: "launcher-session"
            for key, _ in json.loads((ROOT / "lib/runtimes.json").read_text())[
                "identity_variables"
            ]
            if key != "CURSOR_SESSION_ID"
        }
        parent_file = self.root / "parent-env"
        parent_file.write_text("parent untouched\n")
        env = dict(
            self.env,
            **inherited,
            CLAUDE_ENV_FILE=str(parent_file),
            AGENT_DO_COORD_SESSION="launcher",
        )
        answer, _ = self.invoke("sessionStart", env=env)
        self.assertTrue(answer["continue"])
        exports = answer["env"]
        self.assertEqual(exports["CURSOR_SESSION_ID"], self.session)
        self.assertEqual(exports["AGENT_DO_COORD_SESSION"], self.session)
        for name in inherited:
            self.assertEqual(exports.get(name), "", name)
        self.assertEqual(parent_file.read_text(), "parent untouched\n")
        merged = dict(env, **exports)
        identity = self.shell_json([fixtures.fx.MANNA, "identity", "--json"], merged)
        expected = self.shell_json(
            [fixtures.fx.MANNA, "identity", "--json"],
            dict(self.env, CURSOR_SESSION_ID=self.session),
        )
        self.assertEqual(identity["proof"], expected["proof"])
        self.assertEqual(
            identity["session"], "cursor-" + self.session.replace("-", "")[:16]
        )
        who = self.shell_json([fixtures.fx.COORD, "whoami", "--json"], merged)
        self.assertEqual(who["agent_id"], identity["session"])
        self.assertEqual(who["identity_source"], "CURSOR_SESSION_ID")
        self.assertTrue(who["identity_health"]["ready"])
        self.assertEqual(who["identity_health"]["runtime_identity"]["id"], self.session)
        self.assertEqual(who["manna"]["proof"], identity["proof"])
        answer2, _ = self.invoke("sessionStart", env=merged)
        self.assertEqual(answer2["env"]["CURSOR_SESSION_ID"], self.session)

    def test_preminted_id_survives_payload_omission_across_all_stages(self):
        # create-chat emits a UUID; the environment is the dispatch contract.
        env = dict(self.env, CURSOR_SESSION_ID=self.session)
        start, _ = self.invoke("sessionStart", native=False, env=env)
        self.assertTrue(start["continue"])
        self.assertEqual(start["env"]["CURSOR_SESSION_ID"], self.session)
        env.update(start["env"])
        prompt, _ = self.invoke(
            "beforeSubmitPrompt", native=False, env=env, prompt="fix src/app.txt"
        )
        self.assertTrue(prompt["continue"])
        pre, _ = self.invoke(
            "preToolUse",
            native=False,
            env=env,
            tool_name="Shell",
            tool_input={"command": "cat src/app.txt"},
        )
        self.assertEqual(pre["permission"], "allow")
        self.invoke(
            "afterShellExecution",
            native=False,
            env=env,
            command="cat src/app.txt",
            output="app v1",
            exit_code=0,
        )
        self.invoke(
            "afterFileEdit",
            native=False,
            env=env,
            file_path=str(self.project / "src/app.txt"),
            edits=[],
        )
        stop, _ = self.invoke(
            "stop", native=False, env=env, status="completed", loop_count=0
        )
        self.assertEqual(stop, {})

    def test_complete_pin_is_preserved_beside_native_id(self):
        env = dict(
            self.env,
            MANNA_SESSION_ID="fixture-pinned-lane",
            MANNA_SESSION_TOKEN="fixture-" * 8,
            AGENT_DO_COORD_SESSION="fixture-pinned-coord",
        )
        answer, _ = self.invoke("sessionStart", env=env)
        self.assertTrue(answer["continue"])
        for name in (
            "MANNA_SESSION_ID",
            "MANNA_SESSION_TOKEN",
            "AGENT_DO_COORD_SESSION",
        ):
            self.assertEqual(answer["env"][name], env[name])
        self.assertEqual(answer["env"]["CURSOR_SESSION_ID"], self.session)
        merged = dict(env, **answer["env"])
        identity = self.shell_json([fixtures.fx.MANNA, "identity", "--json"], merged)
        expected = self.shell_json([fixtures.fx.MANNA, "identity", "--json"], env)
        self.assertEqual(identity["proof"], expected["proof"])
        self.assertEqual(
            self.shell_json([fixtures.fx.COORD, "whoami", "--json"], merged)["manna"][
                "proof"
            ],
            identity["proof"],
        )

    def test_missing_identity_blocks_session_and_prompt(self):
        for event in ("sessionStart", "beforeSubmitPrompt"):
            answer, _ = self.invoke(event, native=False, prompt="build")
            self.assertFalse(answer["continue"])
            if event == "sessionStart":
                self.assertEqual(answer["env"]["CURSOR_SESSION_ID"], "")
            else:
                self.assertNotIn("env", answer)

    def test_file_edit_reaches_design_ledger_and_stop_gate(self):
        self.invoke("beforeSubmitPrompt", prompt="build a page")
        target = self.project / "page.html"
        self.invoke(
            "preToolUse", tool_name="Write", tool_input={"file_path": str(target)}
        )
        target.write_text("<!doctype html><html><body><p>Page</p></body></html>\n")
        self.invoke(
            "afterFileEdit",
            file_path=str(target),
            edits=[{"old_string": "", "new_string": "Page"}],
        )
        with patch.dict(os.environ, self.env, clear=True):
            payload = compat.normalize_payload(
                {
                    "conversation_id": self.session,
                    "workspace_roots": [str(self.project)],
                },
                "stop",
            )
            _, manifest = hygiene.manifest(hygiene.session_key(payload))
            self.assertIn("page.html", manifest["created_untracked"])
        stop, _ = self.invoke("stop", status="completed", loop_count=0)
        self.assertIn("design audit", stop["followup_message"])
        self.assertEqual(set(stop), {"followup_message"})
        continued, _ = self.invoke("stop", status="completed", loop_count=1)
        self.assertNotIn("followup_message", continued)

    def test_shell_snapshot_and_hygiene_gate_from_cursor_working_directory(self):
        self.invoke("beforeSubmitPrompt", prompt="write code")
        command = "generate-fixture"
        self.invoke("preToolUse", tool_name="Shell", tool_input={"command": command})
        (self.project / "debug_tmp.py").write_text("value = 1\n")
        self.invoke("afterShellExecution", command=command, output="", exit_code=0)
        stop, _ = self.invoke("stop", status="completed", loop_count=0)
        self.assertIn("debug_tmp.py", stop["followup_message"])
        self.assertIn("Hygiene gate", stop["followup_message"])
        (self.project / ".dev").mkdir(exist_ok=True)
        (self.project / "debug_tmp.py").rename(self.project / ".dev/debug_tmp.py")
        clean, _ = self.invoke("stop", status="completed", loop_count=1)
        self.assertEqual(clean, {})

    def test_prose_gate_receives_prompt_and_file_edit(self):
        self.invoke("beforeSubmitPrompt", prompt="write documentation")
        target = self.project / "guide.md"
        self.invoke(
            "preToolUse", tool_name="Write", tool_input={"file_path": str(target)}
        )
        target.write_text(
            "# Guide\n\n"
            + "It is important to note that we delve into the tapestry of innovation. "
            * 12
            + "\n"
        )
        self.invoke("afterFileEdit", file_path=str(target), edits=[])
        stop, _ = self.invoke("stop", status="completed", loop_count=0)
        self.assertIn("guide.md", stop["followup_message"])
        self.assertIn("Prose", stop["followup_message"])
        self.invoke("beforeSubmitPrompt", prompt=stop["followup_message"])
        released, diagnostic = self.invoke("stop", status="completed", loop_count=1)
        self.assertEqual(released, {})
        self.assertIn("residual prose", diagnostic)

    def test_missing_pretool_owner_denies_shell_instead_of_allowing(self):
        broken = self.root / "broken-repo"
        broken.mkdir()
        (broken / "lib").symlink_to(ROOT / "lib", target_is_directory=True)
        answer, _ = self.invoke(
            "preToolUse",
            env=dict(self.env, AGENT_DO_REPO=str(broken)),
            tool_name="Shell",
            tool_input={"command": "echo safe"},
        )
        self.assertEqual(answer["permission"], "deny")
        self.assertIn("missing", answer["agent_message"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

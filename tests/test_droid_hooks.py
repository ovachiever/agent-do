#!/usr/bin/env python3
"""Droid adapter contract plus real canonical ledger/gate integration.

Recorder fixtures test response translation, including explicit refusals.
Real-hook cases execute the checked-in scripts in isolated homes/projects.
No Droid session, model request, installation, or desktop app is started.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "hooks/droid")]
import droid_compat as adapter
import hook_runner

SCRIPTS = {
    "SessionStart": "agent-do-session-start.py",
    "SessionEnd": "agent-do-session-start.py",
    "UserPromptSubmit": "agent-do-prompt-router.py",
    "PreToolUse": "agent-do-pretooluse-check.py",
    "PostToolUse": "agent-do-posttooluse.py",
    "Stop": "agent-do-stop-gate.py",
}
SESSION = "droid-session-123"
PIN = {"MANNA_SESSION_ID": "explicit-lane", "MANNA_SESSION_TOKEN": "fixture-pin-" * 4}
RECORD = r'''import json, os, sys
name = os.environ.get("RECORDER_NAME") or os.path.basename(sys.argv[0])
body = json.load(sys.stdin)
keys = json.loads(os.environ["RECORDER_KEYS"])
with open(os.environ["RECORDER_LOG"], "a") as log:
    log.write(json.dumps({"script": name, "payload": body,
                         "env": {key: os.environ.get(key) for key in keys}}) + "\n")
answer = json.loads(os.environ["RECORDER_ANSWERS"]).get(name)
if answer is not None:
    print(json.dumps(answer))
'''


def context(value):
    return {"hookSpecificOutput": {"additionalContext": value}}


class DroidHooks(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="droid-hooks-")
        self.addCleanup(self.scratch.cleanup)
        self.base = Path(self.scratch.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.project = self.base / "project"
        self.project.mkdir()
        self.shadow = self.base / "agent-do"
        (self.shadow / "hooks/claude").mkdir(parents=True)
        (self.shadow / "lib").symlink_to(ROOT / "lib")
        (self.shadow / "record.py").write_text(RECORD)
        hooks = (hook_runner.SESSION_START_HOOK, hook_runner.SESSION_END_HOOK,
                 *hook_runner.PROMPT_HOOKS, *hook_runner.COMMAND_HOOKS,
                 *hook_runner.EDIT_HOOKS, *hook_runner.SHELL_POST_HOOKS, *hook_runner.STOP_HOOKS)
        for name, _ in hooks:
            body = RECORD if name.endswith(".py") else (
                f'#!/bin/bash\nRECORDER_NAME="{name}" exec "{sys.executable}" "{self.shadow / "record.py"}"\n'
            )
            (self.shadow / "hooks/claude" / name).write_text(body)
        self.log = self.base / "record.jsonl"
        self.env = {
            "HOME": str(self.home), "PATH": os.environ["PATH"],
            "AGENT_DO_HOME": str(self.home / ".agent-do"), "AGENT_DO_REPO": str(self.shadow),
            "AGENT_DO_TELEMETRY_SUPPRESS": "1", "AGENT_DO_HOOK_AI": "off",
            "AGENT_DO_BOOTSTRAP_PROMPT_MODE": "disabled",
            "RECORDER_LOG": str(self.log),
            "RECORDER_KEYS": json.dumps([
                *[row["name"] for row in json.loads((ROOT / "lib/launch-identity.json").read_text())["clear"]],
                "FACTORY_ENV_FILE", "CLAUDE_ENV_FILE", "MANNA_OPERATOR", "TMUX", "TMUX_PANE",
            ]),
        }

    def call(self, event, extra=None, *, answers=None, env=None, raw=None, real=False):
        self.log.unlink(missing_ok=True)
        body = {"session_id": SESSION, "cwd": str(self.project), "hook_event_name": event, **(extra or {})}
        child_env = {**self.env, "RECORDER_ANSWERS": json.dumps(answers or {}), **(env or {})}
        if real:
            child_env["AGENT_DO_REPO"] = str(ROOT)
        result = subprocess.run(
            [sys.executable, str(ROOT / "hooks/droid" / SCRIPTS[event])],
            input=raw if raw is not None else json.dumps(body), env=child_env,
            cwd=self.project, text=True, capture_output=True, timeout=90,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return json.loads(result.stdout) if result.stdout.strip() else {}, rows

    def test_session_identity_exports_and_child_binding(self):
        for extra in ({}, {"CLAUDE_SESSION_ID": "parent", "CLAUDECODE": "1", "CODEX_THREAD_ID": "parent",
                           "OPENCODE_SESSION_ID": "parent", "CURSOR_SESSION_ID": "parent", "AMP_THREAD_ID": "parent",
                           "AGENT_DO_COORD_SESSION": "parent", "MANNA_SESSION_ID": "half"}):
            with self.subTest(extra=extra):
                export = self.base / "exports"
                export.write_text("")
                answer, rows = self.call("SessionStart", env={**extra, "CLAUDE_ENV_FILE": str(export)},
                                         answers={"agent-do-session-start.sh": context("welcome")})
                self.assertEqual(answer["hookSpecificOutput"], {"hookEventName": "SessionStart", "additionalContext": "welcome"})
                child = rows[0]
                self.assertEqual(child["payload"]["session_id"], SESSION)
                self.assertEqual(child["env"]["DROID_SESSION_ID"], SESSION)
                self.assertEqual(child["env"]["AGENT_DO_COORD_SESSION"], SESSION)
                self.assertEqual(child["env"]["AGENT_DO_HOOK_RUNTIME"], "droid")
                self.assertIsNone(child["env"]["CLAUDE_ENV_FILE"])
                for name in extra.keys() - {"AGENT_DO_COORD_SESSION"}:
                    self.assertFalse(child["env"][name], name)
                applied = subprocess.run(["bash", "-c", 'source "$1"; printf "%s|%s" "$DROID_SESSION_ID" "$AGENT_DO_COORD_SESSION"',
                                          "exports", str(export)], capture_output=True, text=True, check=True)
                self.assertEqual(applied.stdout, f"{SESSION}|{SESSION}")

    def test_complete_pin_preserved_privately_and_foreign_markers_cleared(self):
        for coord in (None, "pinned-coord"):
            export = self.base / "exports"
            export.write_text("")
            env = {**PIN, "CLAUDE_SESSION_ID": "parent", "CODEX_THREAD_ID": "parent", "FACTORY_ENV_FILE": str(export)}
            if coord:
                env["AGENT_DO_COORD_SESSION"] = coord
            answer, rows = self.call("SessionStart", env=env)
            child = rows[0]["env"]
            self.assertEqual({name: child[name] for name in PIN}, PIN)
            self.assertEqual(child["AGENT_DO_COORD_SESSION"], coord or PIN["MANNA_SESSION_ID"])
            self.assertEqual(child["DROID_SESSION_ID"], SESSION)
            self.assertFalse(child["CLAUDE_SESSION_ID"])
            self.assertFalse(child["CODEX_THREAD_ID"])
            self.assertNotIn(PIN["MANNA_SESSION_TOKEN"], json.dumps(answer) + export.read_text())
            self.assertNotIn("MANNA_SESSION_TOKEN=", export.read_text())

    def test_native_id_aliases_environment_fallback_and_export_quoting(self):
        for key in ("session_id", "sessionId", "conversation_id"):
            body = {key: "payload-wins", "cwd": str(self.project)}
            _, rows = self.call("SessionStart", raw=json.dumps(body), env={"DROID_SESSION_ID": "inherited"})
            self.assertEqual(rows[0]["env"]["DROID_SESSION_ID"], "payload-wins")
        for name in ("DROID_SESSION_ID", "FACTORY_SESSION_ID"):
            _, rows = self.call("SessionStart", raw=json.dumps({"cwd": str(self.project)}), env={name: "from-env"})
            self.assertEqual(rows[0]["payload"]["session_id"], "from-env")
        export = self.base / "quoted exports"
        marker = self.base / "must-not-exist"
        own = f"droid-'$(touch {marker})'"
        self.call("SessionStart", {"session_id": own}, env={"FACTORY_ENV_FILE": str(export), "CLAUDE_ENV_FILE": str(export)})
        result = subprocess.run(["bash", "-c", 'source "$1"; printf "%s" "$DROID_SESSION_ID"', "exports", str(export)],
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout, own)
        self.assertFalse(marker.exists())
        self.assertEqual(export.read_text().count("export DROID_SESSION_ID="), 1)

    def test_each_event_delegates_to_canonical_owners(self):
        for event, extra, names in (
            ("UserPromptSubmit", {"prompt": "build"}, ["agent-do-prompt-router.py", "agent-do-prose-lint.py", "agent-do-touch-ledger.py"]),
            ("PreToolUse", {"tool_name": "Execute", "tool_input": {"command": "pwd"}}, ["agent-do-pretooluse-check.py", "agent-do-touch-ledger.py"]),
            ("PreToolUse", {"tool_name": "Edit", "tool_input": {"file_path": "a.py"}}, ["agent-do-touch-ledger.py"]),
            ("PostToolUse", {"tool_name": "Execute", "tool_input": {"command": "pwd"}}, ["agent-do-prose-lint.py", "agent-do-touch-ledger.py"]),
            ("Stop", {"stop_hook_active": True}, ["agent-do-design-stop-gate.py", "agent-do-prose-stop-gate.py", "agent-do-hygiene-stop-gate.py"]),
            ("SessionEnd", {}, ["agent-do-coord-stop.sh"]),
        ):
            with self.subTest(event=event, extra=extra):
                answer, rows = self.call(event, extra)
                self.assertEqual(answer, {})
                self.assertEqual([row["script"] for row in rows], names)
                for row in rows:
                    self.assertEqual(row["payload"]["hook_event_name"], event)
                    self.assertEqual(row["payload"]["session_id"], SESSION)
                    if "tool_name" in extra:
                        self.assertEqual(row["payload"]["tool_name"], "Bash" if extra["tool_name"] == "Execute" else "Edit")

    def test_edit_create_and_patch_preserve_inputs_and_run_all_post_checks(self):
        for tool, translated in (("Edit", "Edit"), ("Create", "Write"), ("Write", "Write"), ("MultiEdit", "MultiEdit"), ("ApplyPatch", "apply_patch")):
            body = {"file_path": "a.tsx", "content": "fixture", "patch": "*** Add File: a.tsx\n+x"}
            answer, rows = self.call("PostToolUse", {"tool_name": tool, "tool_input": body, "tool_response": {"ok": True}},
                                     answers={"agent-do-design-check.py": context("design"), "agent-do-prose-lint.py": context("prose")})
            self.assertEqual([row["script"] for row in rows], [row[0] for row in hook_runner.EDIT_HOOKS])
            for row in rows:
                self.assertEqual(row["payload"]["tool_name"], translated)
                self.assertEqual(row["payload"]["tool_input"], body)
                self.assertEqual(row["payload"]["tool_response"], {"ok": True})
            self.assertEqual(answer["hookSpecificOutput"]["additionalContext"], "design\n\n---\n\nprose")

    def test_explicit_preflight_deny_allow_and_legacy_block(self):
        body = {"tool_name": "Execute", "tool_input": {"command": "fixture-command"}}
        for permission in ("deny", "allow", "ask"):
            answer, rows = self.call("PreToolUse", body, answers={"agent-do-pretooluse-check.py": {
                "hookSpecificOutput": {"permissionDecision": permission, "permissionDecisionReason": "fixture ruling"}}})
            self.assertEqual(answer["hookSpecificOutput"]["permissionDecision"], permission)
            self.assertEqual(len(rows), 1 if permission == "deny" else 2)
        answer, _ = self.call("PreToolUse", body, answers={"agent-do-pretooluse-check.py": {"decision": "block", "reason": "fixture block"}})
        self.assertEqual(answer["hookSpecificOutput"]["permissionDecision"], "deny")
        answer, _ = self.call("PreToolUse", body, answers={"agent-do-pretooluse-check.py": {"hookSpecificOutput": {"permissionDecision": []}}})
        self.assertEqual(answer, {})

    def test_stop_combines_blocks_without_turning_receipts_into_blocks(self):
        answer, rows = self.call("Stop", answers={
            "agent-do-design-stop-gate.py": {"decision": "block", "reason": "design"},
            "agent-do-prose-stop-gate.py": {"decision": "block", "reason": "prose"},
            "agent-do-hygiene-stop-gate.py": {"systemMessage": "waiver receipt"},
        })
        self.assertEqual(answer, {"decision": "block", "reason": "design\n\nprose", "systemMessage": "waiver receipt"})
        self.assertEqual(len(rows), 3)
        answer, _ = self.call("Stop", answers={"agent-do-hygiene-stop-gate.py": {"systemMessage": "waiver receipt"}})
        self.assertEqual(answer, {"systemMessage": "waiver receipt"})
        self.assertEqual(self.call("Stop")[0], {})

    def test_malformed_missing_repo_and_unwritable_exports_are_silent(self):
        for raw in ("", "{", "[]", "null", '{"hook_event_name": []}', '{"session_id": "\\u0000"}', '{}'):
            self.assertEqual(self.call("SessionStart", raw=raw), ({}, []))
        self.assertEqual(self.call("SessionStart", env={"AGENT_DO_REPO": str(self.base / "missing")}), ({}, []))
        self.assertEqual(self.call("SessionStart", {"cwd": "relative"}), ({}, []))
        _, rows = self.call("SessionStart", env={"CLAUDE_ENV_FILE": str(self.base / "absent/exports")})
        self.assertEqual(len(rows), 1)
        for value in (None, [], "bad"):
            self.assertEqual(self.call("PreToolUse", {"tool_name": "Execute", "tool_input": value}), ({}, []))
        self.assertEqual(self.call("PreToolUse", {"tool_name": "Execute", "tool_input": {"command": 42}}), ({}, []))

    def test_canonical_runner_is_bounded_and_missing_or_invalid_hooks_are_silent(self):
        name = "agent-do-session-start.sh"
        with patch.dict(os.environ, self.env, clear=True), patch.object(hook_runner.subprocess, "run", side_effect=subprocess.TimeoutExpired("fixture", 10)) as invoke:
            self.assertEqual(adapter.run("SessionStart", {"session_id": SESSION, "cwd": str(self.project)}, self.shadow), {})
            self.assertEqual(invoke.call_args.kwargs["timeout"], 10)
        (self.shadow / "hooks/claude" / name).write_text("#!/bin/bash\nprintf 'not-json'; printf 'noise' >&2; exit 1\n")
        self.assertEqual(self.call("SessionStart")[0], {})
        (self.shadow / "hooks/claude" / name).unlink()
        self.assertEqual(self.call("SessionStart")[0], {})

    def test_reference_configuration_covers_events_tools_and_time_budgets(self):
        config = json.loads((ROOT / "hooks/droid/settings.hooks.example.json").read_text())["hooks"]
        expected = {"SessionStart": 10, "SessionEnd": 10, "UserPromptSubmit": 20,
                    "PreToolUse": 10, "PostToolUse": 20, "Stop": 65}
        self.assertEqual(set(config), set(SCRIPTS))
        for event, seconds in expected.items():
            hook = config[event][0]["hooks"][0]
            self.assertEqual(hook["type"], "command")
            self.assertIn(SCRIPTS[event], hook["command"])
            self.assertGreater(hook["timeout"], seconds)
        for tool in ("Execute", "Bash", "Edit", "Create", "Write", "MultiEdit", "ApplyPatch"):
            matcher = config["PostToolUse"][0]["matcher"]
            self.assertIn(tool, matcher.split("|"))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)

    def test_real_preflight_preserves_advisory_and_safe_command_behavior(self):
        body = {"tool_name": "Execute", "tool_input": {"command": "git status"}}
        self.assertEqual(self.call("PreToolUse", body, real=True)[0], {})
        body["tool_input"]["command"] = "curl https://docs.python.org/3/"
        answer, _ = self.call("PreToolUse", body, real=True)
        self.assertIn("agent-do context", answer["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("permissionDecision", answer["hookSpecificOutput"])

    def test_real_ledgers_design_gate_and_continuation(self):
        self.git("init", "-q")
        self.call("UserPromptSubmit", {"prompt": "build the component"}, real=True)
        target = self.project / "Component.tsx"
        body = {"tool_name": "Create", "tool_input": {"file_path": str(target), "content": "export const x = 1;\n"}}
        self.call("PreToolUse", body, real=True)
        target.write_text(body["tool_input"]["content"])
        answer, _ = self.call("PostToolUse", body, real=True)
        entries = [json.loads(line) for line in (self.home / ".agent-do/hooks/touched" / f"{SESSION}.jsonl").read_text().splitlines()]
        self.assertEqual(entries[-1]["runtime"], "droid")
        self.assertEqual(entries[-1]["path"], str(target))
        self.assertIn("design", answer["hookSpecificOutput"]["additionalContext"].lower())
        hygiene = list((self.home / ".agent-do/hooks/hygiene").glob("*.json"))
        self.assertEqual(len(hygiene), 1)
        answer, _ = self.call("Stop", real=True)
        self.assertEqual(answer["decision"], "block")
        self.assertIn("design audit", answer["reason"])
        answer, _ = self.call("Stop", {"stop_hook_active": True}, real=True)
        self.assertNotIn("decision", answer)

    def test_real_prose_edit_records_and_checks_document(self):
        self.git("init", "-q")
        self.call("UserPromptSubmit", {"prompt": "edit the note"}, real=True)
        target = self.project / "notes.md"
        target.write_text("# Notes\n\nUse the documented command.\n")
        self.call("PostToolUse", {"tool_name": "Edit", "tool_input": {"file_path": str(target)}}, real=True)
        state = json.loads((self.home / ".agent-do/hooks/prose-turns" / f"{SESSION}.json").read_text())
        self.assertIn("notes.md", json.dumps(state))
        self.assertNotIn("decision", self.call("Stop", real=True)[0])

    def test_real_shell_hygiene_blocks_new_scratch_and_clears_after_repair(self):
        self.git("init", "-q")
        (self.project / ".gitignore").write_text(".dev/\n")
        self.call("UserPromptSubmit", {"prompt": "generate a file"}, real=True)
        body = {"tool_name": "Execute", "tool_input": {"command": "generate-fixture"}}
        self.call("PreToolUse", body, real=True)
        target = self.project / "debug_tmp.py"
        target.write_text("value = 1\n")
        self.call("PostToolUse", body, real=True)
        answer, _ = self.call("Stop", real=True)
        self.assertEqual(answer["decision"], "block")
        self.assertIn("Hygiene gate", answer["reason"])
        self.assertIn("debug_tmp.py", answer["reason"])
        (self.project / ".dev").mkdir()
        target.rename(self.project / ".dev/debug_tmp.py")
        self.assertNotIn("decision", self.call("Stop", {"stop_hook_active": True}, real=True)[0])

    def test_real_hooks_and_shell_share_one_coord_identity_until_session_end(self):
        self.git("init", "-q")
        child_env = {**self.env, "DROID_SESSION_ID": SESSION, "AGENT_DO_REPO": str(ROOT), "MANNA_OPERATOR": "0"}
        subprocess.run([str(ROOT / "tools/agent-coord"), "touch", "--json"],
                       cwd=self.project, env=child_env, check=True, capture_output=True)
        inherited = {"CLAUDE_SESSION_ID": "parent", "AGENT_DO_COORD_SESSION": "parent"}
        self.call("SessionStart", env=inherited, real=True)
        self.call("UserPromptSubmit", {"prompt": "hello"}, env=inherited, real=True)
        store = next((self.project / ".git/agent-do").rglob("agents.json"))
        label = "droid-" + re.sub(r"[^A-Za-z0-9]", "", SESSION).lower()[:16]
        rows = json.loads(store.read_text())
        self.assertEqual(list(rows.get("agents", rows)), [label])
        self.call("SessionEnd", env=inherited, real=True)
        rows = json.loads(store.read_text())
        self.assertEqual(list(rows.get("agents", rows)), [label])
        row = rows.get("agents", rows)[label]
        self.assertTrue(row.get("stopped_at") or row.get("stopped"), row)

    def test_real_nonrepo_session_start_and_end(self):
        export = self.base / "exports"
        answer, _ = self.call("SessionStart", env={"CLAUDE_ENV_FILE": str(export)}, real=True)
        self.assertIn("additionalContext", answer["hookSpecificOutput"])
        self.assertIn(f"export DROID_SESSION_ID={SESSION}", export.read_text())
        self.assertEqual(self.call("SessionEnd", real=True)[0], {})
        self.assertFalse((self.project / ".manna").exists())


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""mn-dace0f: the OpenCode plugin, its adapter and its installer.

Nothing here runs OpenCode or touches this machine's configuration. The
adapter runs over recorders standing where agent-do's hook scripts are; the
plugin runs in Node against a stand-in for OpenCode's plugin context, shaped
like the events OpenCode 2.5.1 sends; the installer writes to throwaway homes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import hook_runner  # noqa: E402

ADAPTER = ROOT / "hooks/opencode/agent-do-opencode-hook.py"
PLUGIN = ROOT / "hooks/opencode/agent-do.ts"
CLEAR = [row["name"] for row in json.loads((ROOT / "lib/launch-identity.json").read_text())["clear"]]
SESSION = "ses_d8537b495ffeysZDEUueHfw6d1"
PIN = {"MANNA_SESSION_ID": "lane", "MANNA_SESSION_TOKEN": "t" * 40}
RECORDER = r'''#!/usr/bin/env python3
import json, os, sys
name = os.environ.pop("RECORDER_NAME", None) or os.path.basename(sys.argv[0])
body = json.loads(sys.stdin.read())
with open(os.environ["RECORDER_LOG"], "a") as log:
    log.write(json.dumps({"script": name, "payload": body, "env": dict(os.environ)}) + "\n")
answer = json.loads(os.environ.get("RECORDER_ANSWERS", "{}")).get(name)
if answer is not None:
    print(json.dumps(answer))
'''


def context(text: str) -> dict:
    return {"hookSpecificOutput": {"additionalContext": text}}


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="opencode-hooks-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()


class Adapter(Scratch):
    def setUp(self) -> None:
        super().setUp()
        self.shadow = self.root / "shadow"
        (self.shadow / "hooks/claude").mkdir(parents=True)
        (self.shadow / "hooks/opencode").mkdir()
        for name in ("lib", "tools"):
            (self.shadow / name).symlink_to(ROOT / name)
        self.adapter = self.shadow / "hooks/opencode" / ADAPTER.name
        shutil.copy(ADAPTER, self.adapter)
        program = self.shadow / "recorder.py"
        program.write_text(RECORDER)
        tables = (hook_runner.SESSION_START_HOOK, hook_runner.SESSION_END_HOOK, hook_runner.PULSE_HOOK, *hook_runner.PROMPT_HOOKS,
                  *hook_runner.COMMAND_HOOKS, *hook_runner.FILE_HOOKS, *hook_runner.EDIT_HOOKS, *hook_runner.STOP_HOOKS)
        for name, _seconds in tables:
            target = self.shadow / "hooks/claude" / name
            target.write_text(RECORDER if name.endswith(".py") else f'#!/bin/bash\nRECORDER_NAME="{name}" exec "{sys.executable}" "{program}"\n')
        self.log = self.root / "log"

    def call(self, event: str, payload: object = None, answers: dict | None = None, env: dict | None = None, raw: str | None = None) -> tuple[dict, list[dict]]:
        self.log.unlink(missing_ok=True)
        body = {"sessionID": SESSION, "cwd": str(self.project), "model": "openai/gpt-6-astra", **(payload or {})} if raw is None else raw
        done = subprocess.run(
            [sys.executable, str(self.adapter), event], input=raw if raw is not None else json.dumps(body), text=True, capture_output=True, check=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home), "RECORDER_LOG": str(self.log), "RECORDER_ANSWERS": json.dumps(answers or {}), **(env or {})})
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return json.loads(done.stdout), rows

    def scripts(self, rows: list[dict]) -> list[str]:
        return [row["script"] for row in rows if row["script"] != hook_runner.PULSE_HOOK[0]]

    def test_each_event_runs_its_scripts_with_claude_payloads(self) -> None:
        names = lambda hooks: [name for name, _seconds in hooks]
        shell = {"tool": "shell", "input": {"command": "ls -la"}}
        cases = [
            ("SessionStart", {}, names([hook_runner.SESSION_START_HOOK]), "SessionStart", {}),
            ("UserPromptSubmit", {"prompt": "hi"}, names(hook_runner.PROMPT_HOOKS), "UserPromptSubmit", {"prompt": "hi"}),
            ("PreToolUse", shell, names(hook_runner.COMMAND_HOOKS), "PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls -la"}}),
            ("PreToolUse", {"tool": "read", "input": {"path": "a/b.ts"}}, names(hook_runner.FILE_HOOKS), "PreToolUse",
             {"tool_name": "Read", "tool_input": {"file_path": str(self.project / "a/b.ts")}}),
            ("PreToolUse", {"tool": "grep", "input": {"pattern": "x"}}, [], None, {}),
            ("PostToolUse", {"tool": "write", "input": {"path": "/abs/x.css", "content": "secret body"}}, names(hook_runner.EDIT_HOOKS), "PostToolUse",
             {"tool_name": "Write", "tool_input": {"file_path": "/abs/x.css"}}),
            ("PostToolUse", {"tool": "patch", "input": {"patchText": "*** Add File: a.ts\n+x"}}, names(hook_runner.EDIT_HOOKS), "PostToolUse",
             {"tool_name": "apply_patch", "tool_input": {"patch": "*** Add File: a.ts\n+x"}}),
            ("PostToolUse", shell, names(hook_runner.SHELL_POST_HOOKS), "PostToolUse",
             {"tool_name": "Bash", "tool_input": {"command": "ls -la"}}),
            ("PostToolUse", {"tool": "grep", "input": {"pattern": "x"}}, [], None, {}),
            ("Stop", {"outcome": "succeeded"}, names(hook_runner.STOP_HOOKS), "Stop", {"stop_hook_active": False}),
            ("Stop", {"outcome": "succeeded", "stopHookActive": True}, ["agent-do-hygiene-stop-gate.py"], "Stop", {"stop_hook_active": True}),
            ("Stop", {"outcome": "failed"}, [], None, {}),
            ("SessionEnd", {}, names([hook_runner.SESSION_END_HOOK]), "SessionEnd", {}),
        ]
        for event, extra, expected, claude_event, fields in cases:
            with self.subTest(event=event, extra=extra):
                answer, rows = self.call(event, extra)
                self.assertEqual(answer, {})
                self.assertEqual(self.scripts(rows), expected)
                for row in rows:
                    if row["script"] == hook_runner.PULSE_HOOK[0]:
                        continue
                    self.assertEqual((row["payload"]["session_id"], row["payload"]["cwd"], row["payload"]["hook_event_name"]), (SESSION, str(self.project), claude_event))
                    for key, value in fields.items():
                        self.assertEqual(row["payload"][key], value)

    def test_pulse_reports_the_model_and_how_the_turn_ended(self) -> None:
        pulse = lambda event, extra: [row["payload"] for row in self.call(event, extra)[1] if row["script"] == hook_runner.PULSE_HOOK[0]]
        for event, extra, name in (("UserPromptSubmit", {"prompt": "x"}, "UserPromptSubmit"), ("PreToolUse", {"tool": "grep", "input": {}}, "PreToolUse"),
                                   ("Stop", {"outcome": "succeeded"}, "Stop"), ("Stop", {"outcome": "interrupted"}, "Stop"), ("Stop", {"outcome": "failed"}, "StopFailure")):
            with self.subTest(event=event, extra=extra):
                rows = pulse(event, extra)
                self.assertEqual([(row["hook_event_name"], row["model"], row["session_id"]) for row in rows], [(name, "openai/gpt-6-astra", SESSION)])
        # One written after `coord stop` would revive the session that just ended.
        self.assertEqual(pulse("SessionEnd", {}), [])

    def test_answers(self) -> None:
        answer, _ = self.call("UserPromptSubmit", {"prompt": "x"}, {hook_runner.PROMPT_HOOKS[0][0]: context("one"), hook_runner.PROMPT_HOOKS[1][0]: context("two")})
        self.assertEqual(answer, {"context": "one\n\n---\n\ntwo"})
        shell = {"tool": "shell", "input": {"command": "x"}}
        check = hook_runner.COMMAND_HOOKS[0][0]
        deny = {check: {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "use agent-do"}}}
        answer, rows = self.call("PreToolUse", shell, deny)
        self.assertEqual((answer, self.scripts(rows)), ({"deny": "use agent-do"}, [check]))
        self.assertEqual(self.call("PreToolUse", shell, {check: {"hookSpecificOutput": {"permissionDecision": "allow", "additionalContext": "hint"}}})[0], {"context": "hint"})
        bell = {hook_runner.STOP_HOOKS[0][0]: {"decision": "block", "reason": "read coord"}}
        self.assertEqual(self.call("Stop", {"outcome": "succeeded"}, bell)[0], {"continue": "read coord"})
        # A receipt without decision=="block" (a clean prose waiver) never continues the turn.
        receipt = {hook_runner.STOP_HOOKS[-1][0]: {"systemMessage": "clean waiver"}}
        self.assertNotIn("continue", self.call("Stop", {"outcome": "succeeded"}, receipt)[0])
        for outcome in ("failed", "interrupted"):
            self.assertEqual(self.call("Stop", {"outcome": outcome}, bell)[0], {})

    def test_children_are_the_session_and_nobody_a_launcher_left(self) -> None:
        leaked = {name: "leaked" for name in CLEAR} | {"TMUX": "/nowhere,1,0", "TMUX_PANE": "%1"}
        _, rows = self.call("SessionStart", env=leaked)
        env = rows[0]["env"]
        self.assertEqual(env["OPENCODE_SESSION_ID"], SESSION)
        self.assertEqual((env["AGENT_DO_COORD_RUNTIME"], env["AGENT_DO_HOOK_RUNTIME"], env["MANNA_OPERATOR"]), ("opencode", "opencode", "0"))
        self.assertEqual([name for name, value in env.items() if "leaked" in value or name.startswith("TMUX")], [])
        _, rows = self.call("SessionStart", env=leaked | PIN)
        self.assertEqual({name: rows[0]["env"].get(name) for name in PIN}, PIN)
        self.assertNotIn("CLAUDE_SESSION_ID", rows[0]["env"])
        _, rows = self.call("SessionStart", env={"MANNA_SESSION_ID": "half"})
        self.assertNotIn("MANNA_SESSION_ID", rows[0]["env"])

    def test_contract(self) -> None:
        answer, _ = self.call("Contract")
        self.assertEqual(answer["contract"], re.search(r'const CONTRACT = "(.+)"', PLUGIN.read_text())[1])
        self.assertEqual(answer["clear"], [name for name in CLEAR if not name.startswith("OPENCODE")])
        self.assertIsNone(answer["pane"])
        for event, hooks in (("SessionStart", [hook_runner.SESSION_START_HOOK]), ("UserPromptSubmit", hook_runner.PROMPT_HOOKS), ("PreToolUse", hook_runner.COMMAND_HOOKS),
                             ("PostToolUse", max(hook_runner.EDIT_HOOKS, hook_runner.SHELL_POST_HOOKS, key=lambda rows: sum(s for _n, s in rows))), ("Stop", hook_runner.STOP_HOOKS), ("SessionEnd", [hook_runner.SESSION_END_HOOK])):
            self.assertGreater(answer["budgets_ms"][event], 1000 * sum(seconds for _name, seconds in hooks))

    def test_unusable_input_answers_nothing(self) -> None:
        for raw in ("", "{", "[]", "null", json.dumps({"cwd": str(self.project)}), json.dumps({"sessionID": SESSION}), json.dumps({"sessionID": SESSION, "cwd": "relative"})):
            with self.subTest(raw=raw):
                self.assertEqual(self.call("SessionStart", raw=raw), ({}, []))
        self.assertEqual(self.call("Unknown"), ({}, []))
        for script in (self.shadow / "hooks/claude").iterdir():
            script.unlink()
        self.assertEqual(self.call("UserPromptSubmit", {"prompt": "x"}), ({}, []))

    def test_real_scripts_make_one_coord_row_and_end_it(self) -> None:
        git = lambda *args: subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        git("init", "-q")
        env = {"PATH": f"{ROOT}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.home), "AGENT_DO_REPO": str(ROOT), "OPENCODE_SESSION_ID": SESSION,
               "AGENT_DO_TELEMETRY_SUPPRESS": "1", "AGENT_DO_BOOTSTRAP_PROMPT_MODE": "disabled", "AGENT_DO_ZPC_INJECT": "0", "MANNA_OPERATOR": "0"}
        coord = lambda *args: subprocess.run([str(ROOT / "tools/agent-coord"), *args, "--json"], cwd=self.project, env=env, text=True, capture_output=True, check=True)
        coord("touch")  # the session's own shell
        launcher = {key: value for key, value in env.items() if key != "OPENCODE_SESSION_ID"} | {"CLAUDE_SESSION_ID": "launcher", "AGENT_DO_COORD_SESSION": "launcher"}

        def hook(event: str, **extra: object) -> dict:
            done = subprocess.run([sys.executable, str(ADAPTER), event], text=True, capture_output=True, check=True, env=launcher,
                                  input=json.dumps({"sessionID": SESSION, "cwd": str(self.project), "model": "stub/m1", **extra}))
            return json.loads(done.stdout)

        hook("SessionStart")
        hook("UserPromptSubmit", prompt="hello")
        hook("Stop", outcome="succeeded")
        store = next((self.project / ".git/agent-do").rglob("agents.json"))
        label = "opencode-" + SESSION.replace("_", "").lower()[:16]
        rows = json.loads(store.read_text())
        self.assertEqual(list(rows.get("agents", rows)), [label])
        hook("SessionEnd")
        rows = json.loads(store.read_text())
        record = rows.get("agents", rows)[label]
        self.assertEqual(list(rows.get("agents", rows)), [label])
        self.assertTrue(record.get("stopped_at") or record.get("stopped"), record)


class Panes(unittest.TestCase):
    """OpenCode's session runs in a child of the process that holds the terminal."""

    def verify(self, chain: list[tuple[str, str]], executable: str = "opencode") -> tuple[hook_runner.Pane | None, str]:
        rows = [{"pid": 100 - index, "ppid": 99 - index, "tty": tty, "lstart": "x", "name": name} for index, (name, tty) in enumerate(chain)]
        pane_pid = next(row["pid"] for row in reversed(rows) if row["name"] != "tmux")
        facts = {"pane_id": "%1", "pane_tty": "/dev/ttys001", "pane_pid": str(pane_pid), "pid": "7"}
        with tempfile.NamedTemporaryFile() as socket, patch.object(hook_runner, "ancestry", return_value=rows), patch.object(hook_runner, "tmux_facts", return_value=facts):
            return hook_runner.verify_pane({"TMUX": f"{socket.name},7,0", "TMUX_PANE": "%1"}, 100, executable)

    def test_standalone_child_is_measured_at_the_process_with_the_terminal(self) -> None:
        for shell in ([], [("zsh", "ttys001")]):
            pane, why = self.verify([("python3", "??"), ("opencode", "??"), ("opencode", "ttys001"), *shell, ("tmux", "??")])
            self.assertIsNotNone(pane, why)
            self.assertEqual(pane.runtime_pid, 98)

    def test_a_service_or_another_runtimes_pane_is_not_the_sessions(self) -> None:
        self.assertIsNone(self.verify([("python3", "??"), ("opencode", "??")])[0])
        pane, why = self.verify([("python3", "??"), ("opencode", "??"), ("opencode", "ttys001"), ("zsh", "ttys001"), ("claude", "ttys001"), ("tmux", "??")])
        self.assertIsNone(pane)
        self.assertIn("beneath claude", why)

    def test_a_nested_agy_is_still_a_nested_session(self) -> None:
        self.assertIsNone(self.verify([("python3", "ttys001"), ("agy", "ttys001"), ("agy", "ttys001"), ("tmux", "??")], "agy")[0])


DRIVER = r'''
import plugin from "./agent-do.ts"
import { appendFileSync, readFileSync, existsSync } from "node:fs"
const hooks = {}, sent = [], listeners = []
let wake
const infos = {
  root: { id: "root", location: { directory: process.env.CWD }, model: { id: "m", providerID: "p" } },
  child: { id: "child", parentID: "root", location: { directory: process.env.CWD } },
  second: { id: "second", location: { directory: process.env.CWD } },
}
const ctx = {
  location: { directory: process.env.CWD },
  session: {
    hook: async (name, fn) => { hooks["session." + name] = fn },
    get: async ({ sessionID }) => { if (!infos[sessionID]) throw new Error("not found"); return infos[sessionID] },
    synthetic: async (message) => { sent.push(message) },
  },
  shell: { hook: async (name, fn) => { hooks["shell." + name] = fn } },
  tool: { hook: async (name, fn) => { hooks["tool." + name] = fn } },
  event: {
    async *subscribe({ signal }) {
      signal.addEventListener("abort", () => wake?.())
      while (!signal.aborted) {
        if (listeners.length) yield listeners.shift()
        else await new Promise((resolve) => (wake = resolve))
      }
    },
  },
}
const emit = async (type, sessionID, directory = process.env.CWD) => { listeners.push({ type, location: { directory }, data: { sessionID } }); wake?.(); await settle() }
const calls = () => existsSync(process.env.CALLS) ? readFileSync(process.env.CALLS, "utf8").trim().split("\n").filter(Boolean).map((line) => JSON.parse(line)) : []
// Every call the plugin makes is a process; wait until the record stops growing.
const settle = async () => { for (let last = -1, n = calls().length; last !== n; last = n, n = calls().length) await new Promise((r) => setTimeout(r, Number(process.env.QUIET_MS))) }
const prompt = (sessionID, text) => hooks["session.prompt"]({ sessionID, prompt: { text } })
const step = async (sessionID) => { const event = { sessionID, model: { id: "m2", providerID: "p" }, system: [{ type: "text", text: "base" }], messages: ["mine"] }; await hooks["session.context"](event); return event }
const shell = async (env) => { const event = { command: "x", env }; await hooks["shell.create.before"](event); return event.env }
const tool = (when, sessionID, extra = {}) => hooks["tool.execute." + when]({ sessionID, tool: "shell", input: { command: "ls" }, ...extra })
const dispose = await plugin.setup(ctx)
const out = await (async () => { SCENARIO })()
dispose()
console.log(JSON.stringify({ out, sent, calls: calls(), id: plugin.id }))
'''
FAKE_ADAPTER = r'''#!/usr/bin/env python3
import json, os, sys, time
event, body = sys.argv[1], json.load(sys.stdin)
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps([event, body]) + "\n")
answers = json.loads(os.environ["ANSWERS"])
if event == "Contract":
    print(json.dumps(answers.get("Contract", {"contract": "agent-do-opencode/1", "clear": ["CLAUDE_SESSION_ID", "MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"],
        "pin": {"names": ["MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"], "token_min_bytes": 32}, "pane": None,
        "budgets_ms": {name: 20000 for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionEnd")}})))
else:
    answer = answers.get(event, {})
    if answer == "hang":
        time.sleep(600)
    print(answer if isinstance(answer, str) else json.dumps(answer))
'''
# Longer than one stand-in adapter process takes to start and write its line.
QUIET_MS = 700


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PluginInNode(Scratch):
    def run_plugin(self, scenario: str, answers: dict | None = None, adapter: bool = True) -> dict:
        work = self.root / "plugin"
        package = work / "node_modules/@opencode/plugin"
        package.mkdir(parents=True, exist_ok=True)
        (work / "package.json").write_text('{"type":"module"}')
        (package / "package.json").write_text('{"name":"@opencode/plugin","type":"module","exports":"./index.js"}')
        (package / "index.js").write_text("export const Plugin = { define: (plugin) => plugin }\n")
        fake = self.root / "adapter.py"
        fake.unlink(missing_ok=True)
        if adapter:
            fake.write_text(FAKE_ADAPTER)
            fake.chmod(0o755)
        source = PLUGIN.read_text()
        self.assertEqual(source.count('const STAMPED_ADAPTER = ""\n'), 1)
        (work / "agent-do.ts").write_text(source.replace('const STAMPED_ADAPTER = ""', f"const STAMPED_ADAPTER = {json.dumps(str(fake))}"))
        (work / "driver.mjs").write_text(DRIVER.replace("SCENARIO", scenario))
        calls = self.root / "calls"
        calls.unlink(missing_ok=True)
        done = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", "driver.mjs"], cwd=work, text=True, capture_output=True,
                              env={"PATH": os.environ["PATH"], "HOME": str(self.home), "CWD": str(self.project), "CALLS": str(calls),
                                   "QUIET_MS": str(QUIET_MS), "ANSWERS": json.dumps(answers or {})})
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        result["events"] = [name for name, _body in result["calls"] if name != "Contract"]
        return result

    def test_context_reaches_the_system_text_and_never_the_history(self) -> None:
        result = self.run_plugin("""
            await prompt("root", "hi"); await settle(); const one = await step("root"), two = await step("root")
            await emit("session.execution.succeeded", "root")
            await prompt("root", "again"); return [one, two, await step("root")]""",
            {"SessionStart": {"context": "S"}, "UserPromptSubmit": {"context": "P"}})
        self.assertEqual(result["id"], "agent-do")
        for step in result["out"]:
            self.assertEqual([row["text"] for row in step["system"]], ["base", "S", "P"])
            self.assertEqual(step["messages"], ["mine"])
        self.assertEqual(result["events"], ["SessionStart", "UserPromptSubmit", "Stop", "UserPromptSubmit"])
        bodies = dict((name, body) for name, body in result["calls"])
        self.assertEqual((bodies["SessionStart"]["model"], bodies["Stop"]["model"], bodies["Stop"]["outcome"]), ("p/m", "p/m2", "succeeded"))

    def test_subagents_are_ignored(self) -> None:
        result = self.run_plugin("""
            await prompt("child", "x"); const seen = await step("child"); await tool("before", "child"); await tool("after", "child")
            await emit("session.execution.succeeded", "child"); await emit("session.deleted", "child"); await tool("before", "missing"); return seen""",
            {"PreToolUse": {"deny": "no"}})
        self.assertEqual(result["calls"], [])
        self.assertEqual(len(result["out"]["system"]), 1)

    def test_only_a_refusal_stops_a_tool(self) -> None:
        attempt = 'try { await tool("before", "root"); return "ran" } catch (error) { return error.message }'
        self.assertEqual(self.run_plugin(attempt, {"PreToolUse": {"deny": "use agent-do"}})["out"], "use agent-do")
        for answers, adapter in (({"PreToolUse": "not json"}, True), ({"PreToolUse": {"context": "hint"}}, True), ({"Contract": {"contract": "other/9"}}, True), ({}, False)):
            with self.subTest(answers=answers, adapter=adapter):
                self.assertEqual(self.run_plugin(attempt, answers, adapter)["out"], "ran")

    def test_a_hanging_adapter_is_killed_and_the_session_goes_on(self) -> None:
        contract = json.loads(subprocess.run([sys.executable, "-c", FAKE_ADAPTER, "Contract"], input="{}", text=True, capture_output=True, check=True,
                                             env={"CALLS": os.devnull, "ANSWERS": "{}"}).stdout)
        contract["budgets_ms"]["PreToolUse"] = 300
        result = self.run_plugin('await tool("before", "root"); return "ran"', {"Contract": contract, "PreToolUse": "hang"})
        self.assertEqual(result["out"], "ran")

    def test_one_stop_per_turn_and_one_continuation(self) -> None:
        result = self.run_plugin("""
            await prompt("root", "x"); await step("root")
            await emit("session.execution.succeeded", "root"); await emit("session.idle", "root")
            await step("root"); await emit("session.execution.succeeded", "root")
            await prompt("root", "y"); await emit("session.execution.failed", "root"); await emit("session.execution.interrupted", "root")""",
            {"Stop": {"continue": "read coord"}})
        stops = [(body["outcome"], body["stopHookActive"]) for name, body in result["calls"] if name == "Stop"]
        self.assertEqual(stops, [("succeeded", False), ("succeeded", True), ("failed", False)])
        self.assertEqual(result["sent"][0], {"sessionID": "root", "text": "read coord", "description": "agent-do"})

    def test_edits_and_partial_failures_are_recorded_before_stop(self) -> None:
        result = self.run_plugin("""
            await prompt("root", "x"); await tool("after", "root", { tool: "edit", status: "completed" }); await tool("after", "root", { status: "error" })
            await emit("session.execution.succeeded", "root"); await emit("session.deleted", "root"); await emit("session.deleted", "root")""")
        self.assertEqual(result["events"], ["SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUse", "Stop", "SessionEnd"])

    def test_hygiene_continuations_have_a_two_block_ceiling(self) -> None:
        result = self.run_plugin("""
            await prompt("root", "build"); await step("root")
            await emit("session.execution.succeeded", "root")
            await step("root"); await emit("session.execution.succeeded", "root")
            await step("root"); await emit("session.execution.succeeded", "root")
            await step("root"); await emit("session.execution.succeeded", "root")""",
            {"Stop": {"continue": "Hygiene gate (agent-do hygiene): findings", "hygieneContinuation": True}})
        self.assertEqual(len(result["sent"]), 2)

    def test_post_tool_queue_finishes_before_next_snapshot(self) -> None:
        result = self.run_plugin("""
            await prompt("root", "build")
            await tool("after", "root", {tool: "edit", status: "completed"})
            await tool("before", "root", {tool: "shell", input: {command: "pwd"}})
            await emit("session.execution.succeeded", "root")""")
        events = result["events"]
        self.assertLess(events.index("PostToolUse"), events.index("PreToolUse"))

    def test_shell_environment(self) -> None:
        env = json.dumps({"CLAUDE_SESSION_ID": "leak", "MANNA_SESSION_ID": "half", "TMUX": "t", "TMUX_PANE": "%9", "KEEP": "1"})
        pinned = json.dumps(PIN | {"CLAUDE_SESSION_ID": "leak", "OPENCODE_SESSION_ID": "inherited"})
        result = self.run_plugin(f"""
            const before = await shell({pinned})
            await emit("session.created", "second", "/elsewhere"); await emit("session.created", "child"); await emit("session.created", "root")
            const one = await shell({env}); const pin = await shell({pinned})
            await emit("session.created", "second"); return [before, one, pin, await shell({pinned})]""")
        self.assertEqual(result["out"], [PIN, {"KEEP": "1", "OPENCODE_SESSION_ID": "root"}, PIN | {"OPENCODE_SESSION_ID": "root"}, PIN])


class Installer(Scratch):
    def setUp(self) -> None:
        super().setUp()
        self.adapter = self.home / ".agent-do/hooks/opencode" / ADAPTER.name
        self.plugin = self.home / ".config/opencode/plugins/agent-do.ts"
        (self.home / ".agent-do").mkdir()
        (self.home / ".agent-do/install-path").write_text(str(ROOT))
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def opencode(self, version: str) -> None:
        program = self.bin / "opencode"
        program.write_text(f'#!/bin/sh\necho "{version}"\n')
        program.chmod(0o755)

    def install(self, *args: str, expected: int = 0, **env: str) -> str:
        # The interpreter running this suite, which the installer's Python steps need.
        path = os.pathsep.join([str(self.bin), str(Path(sys.executable).parent), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
        done = subprocess.run([str(ROOT / "install.sh"), *args], text=True, capture_output=True, stdin=subprocess.DEVNULL, env={"HOME": str(self.home), "PATH": path, **env})
        self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
        return done.stdout

    def test_only_writes_the_adapter_and_the_stamped_plugin(self) -> None:
        self.opencode("opencode v2.5.1")
        self.install("--opencode-only")
        # `runtime/bin` is the installer's own supported bash, made by every mode.
        written = sorted(name for name in (str(path.relative_to(self.home)) for path in self.home.rglob("*") if path.is_file()) if "/runtime/bin/" not in name)
        self.assertEqual(written, [".agent-do/hooks/opencode/" + ADAPTER.name, ".agent-do/install-path", ".config/opencode/plugins/agent-do.ts"])
        self.assertIn(f"const STAMPED_ADAPTER = {json.dumps(str(self.adapter))}\n", self.plugin.read_text())
        self.assertTrue(os.access(self.adapter, os.X_OK))
        answer = subprocess.run([str(self.adapter), "Contract"], input="{}", text=True, capture_output=True, env={"HOME": str(self.home), "PATH": os.environ["PATH"]})
        self.assertEqual(json.loads(answer.stdout)["contract"], "agent-do-opencode/1", answer.stderr)
        first = self.plugin.read_bytes()
        self.install("--opencode-only")
        self.assertEqual(self.plugin.read_bytes(), first)
        self.plugin.write_text(self.plugin.read_text() + "// from an earlier version\n")
        self.install("--opencode-only")
        self.assertEqual(self.plugin.read_bytes(), first)

    def test_config_directories(self) -> None:
        self.install("--opencode-only", XDG_CONFIG_HOME=str(self.root / "xdg"))
        self.assertTrue((self.root / "xdg/opencode/plugins/agent-do.ts").is_file())
        self.install("--opencode-only", XDG_CONFIG_HOME=str(self.root / "unused"), OPENCODE_CONFIG_DIR=str(self.root / "own"))
        self.assertTrue((self.root / "own/plugins/agent-do.ts").is_file())
        self.assertFalse((self.root / "unused").exists() or self.plugin.exists())

    def test_refuses_without_writing(self) -> None:
        self.opencode("1.14.3")
        self.assertIn("2.0.0 or later", self.install("--opencode-only", expected=1))
        self.assertFalse(self.plugin.exists() or self.adapter.exists())
        self.opencode("opencode v2.5.1")
        self.plugin.parent.mkdir(parents=True)
        self.plugin.write_text("export default {}\n")
        self.assertIn("not agent-do's", self.install("--opencode-only", expected=1))
        self.assertEqual(self.plugin.read_text(), "export default {}\n")
        self.assertFalse(self.adapter.exists())
        self.plugin.unlink()
        (self.home / ".agent-do/install-path").write_text("/somewhere/else")
        self.assertIn("does not name this checkout", self.install("--opencode-only", expected=1))
        self.assertFalse(self.plugin.exists())

    def test_uninstall_removes_only_its_own_plugin(self) -> None:
        self.install("--opencode-only")
        self.install("--uninstall")
        self.assertFalse(self.plugin.exists() or self.adapter.exists())
        self.plugin.write_text("export default {}\n")
        self.assertIn("not ours", self.install("--uninstall"))
        self.assertTrue(self.plugin.exists())


class Registration(unittest.TestCase):
    def test_timeouts_are_the_installers(self) -> None:
        block = (ROOT / "install.sh").read_text().split("CLAUDE_SETTINGS_SPECS=(")[1].split("\n)")[0]
        specs = {}
        for line in re.findall(r'"([^"]+)"', block):
            event, rest = line.split("|", 1)
            rest, seconds = rest.rsplit("|", 1)
            specs[(event, rest.rsplit("|", 1)[1])] = int(seconds)
        for event, hooks in (("SessionEnd", [hook_runner.SESSION_END_HOOK]), ("Stop", [*hook_runner.STOP_HOOKS, hook_runner.PULSE_HOOK]), ("UserPromptSubmit", hook_runner.PROMPT_HOOKS)):
            for name, seconds in hooks:
                self.assertEqual(specs[(event, name)], seconds, (event, name))


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""mn-60c5c4: Amp adapter and executable plugin contract tests.

The adapter executes canonical hook dispatch over fixture recorders. Node executes
the actual TypeScript plugin against the installed Amp API event shapes. Shell
identity tests execute the real Manna and Coord tools in an isolated repository.
"""

from __future__ import annotations

import json
import os
import re
import runpy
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

ADAPTER = ROOT / "hooks/amp/agent-do-amp-hook.py"
PLUGIN = ROOT / "hooks/amp/agent-do.ts"
CLEAR = [row["name"] for row in json.loads((ROOT / "lib/launch-identity.json").read_text())["clear"]]
SESSION = "T-d8537b49-5ffe-1234-5678-90abcdefabcd"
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
        (ROOT / ".dev").mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(prefix="amp-hooks-", dir=ROOT / ".dev")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)


class Adapter(Scratch):
    def setUp(self) -> None:
        super().setUp()
        self.shadow = self.root / "shadow"
        (self.shadow / "hooks/claude").mkdir(parents=True)
        (self.shadow / "hooks/amp").mkdir()
        for name in ("lib",):
            (self.shadow / name).symlink_to(ROOT / name)
        (self.shadow / "tools").mkdir()
        coord = self.shadow / "tools/agent-coord"
        coord.write_text("#!/bin/sh\nprintf '{}\\n'\n")
        coord.chmod(0o755)
        self.adapter = self.shadow / "hooks/amp" / ADAPTER.name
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
        shell = {"tool": "shell_command", "input": {"command": "ls -la"}}
        cases = [
            ("SessionStart", {}, names([hook_runner.SESSION_START_HOOK]), "SessionStart", {}),
            ("UserPromptSubmit", {"prompt": "hi"}, names(hook_runner.PROMPT_HOOKS), "UserPromptSubmit", {"prompt": "hi"}),
            ("PreToolUse", shell, names(hook_runner.COMMAND_HOOKS), "PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls -la"}}),
            ("PreToolUse", {"tool": "Read", "input": {"path": "a/b.ts"}}, names(hook_runner.FILE_HOOKS), "PreToolUse",
             {"tool_name": "Read", "tool_input": {"file_path": str(self.project / "a/b.ts")}}),
            ("PreToolUse", {"tool": "grep", "input": {"pattern": "x"}}, [], None, {}),
            ("PostToolUse", {"tool": "create_file", "input": {"path": "/abs/x.css", "content": "secret body"}}, names(hook_runner.EDIT_HOOKS), "PostToolUse",
             {"tool_name": "Write", "tool_input": {"file_path": "/abs/x.css"}}),
            ("PostToolUse", {"tool": "apply_patch", "input": {"patch": "*** Add File: a.ts\n+x"}}, names(hook_runner.EDIT_HOOKS), "PostToolUse",
             {"tool_name": "apply_patch", "tool_input": {"patch": "*** Add File: a.ts\n+x"}}),
            ("PostToolUse", shell, names(hook_runner.SHELL_POST_HOOKS), "PostToolUse",
             {"tool_name": "Bash", "tool_input": {"command": "ls -la"}}),
            ("PostToolUse", {"tool": "grep", "input": {"pattern": "x"}}, [], None, {}),
            ("Stop", {"outcome": "succeeded"}, names(hook_runner.STOP_HOOKS), "Stop", {"stop_hook_active": False}),
            ("Stop", {"outcome": "succeeded", "stopHookActive": True}, ["agent-do-hygiene-stop-gate.py"], "Stop", {"stop_hook_active": True}),
            ("Stop", {"outcome": "failed"}, [], None, {}),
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
        shell = {"tool": "shell_command", "input": {"command": "x"}}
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
        self.assertEqual(env["AMP_THREAD_ID"], SESSION)
        self.assertEqual((env["AGENT_DO_COORD_RUNTIME"], env["AGENT_DO_HOOK_RUNTIME"], env["MANNA_OPERATOR"]), ("amp", "amp", "0"))
        self.assertEqual([name for name, value in env.items() if "leaked" in value or name.startswith("TMUX")], [])
        _, rows = self.call("SessionStart", env=leaked | PIN)
        self.assertEqual({name: rows[0]["env"].get(name) for name in PIN}, PIN)
        self.assertNotIn("CLAUDE_SESSION_ID", rows[0]["env"])
        _, rows = self.call("SessionStart", env={"MANNA_SESSION_ID": "half"})
        self.assertNotIn("MANNA_SESSION_ID", rows[0]["env"])

    def test_contract(self) -> None:
        answer, _ = self.call("Contract")
        self.assertEqual(answer["contract"], re.search(r'const CONTRACT = "(.+)"', PLUGIN.read_text())[1])
        self.assertEqual(answer["clear"], CLEAR)
        self.assertIsNone(answer["pane"])
        for event, hooks in (("SessionStart", [hook_runner.SESSION_START_HOOK]), ("UserPromptSubmit", hook_runner.PROMPT_HOOKS), ("PreToolUse", hook_runner.COMMAND_HOOKS),
                             ("PostToolUse", max(hook_runner.EDIT_HOOKS, hook_runner.SHELL_POST_HOOKS, key=lambda rows: sum(s for _n, s in rows))), ("Stop", hook_runner.STOP_HOOKS)):
            self.assertGreater(answer["budgets_ms"][event], 1000 * sum(seconds for _name, seconds in hooks))

    def test_bash_workdir_and_hygiene_continuation(self) -> None:
        other = self.project / 'nested'
        other.mkdir()
        _, rows = self.call('PreToolUse', {'tool': 'Bash', 'input': {'cmd': 'cat input', 'cwd': str(other)}})
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row['payload']['cwd'], str(other))
            self.assertEqual(row['payload']['tool_input'], {'command': 'cat input'})
        answer, _ = self.call('Stop', {'outcome': 'succeeded', 'stopHookActive': True},
                             {'agent-do-hygiene-stop-gate.py': {'decision': 'block', 'reason': 'repair'}})
        self.assertEqual(answer, {'continue': 'repair', 'hygieneContinuation': True})

    def test_pane_verification_delegates_to_canonical_owner(self) -> None:
        adapter = runpy.run_path(str(ADAPTER))
        with patch.object(hook_runner, 'verify_pane', return_value=(None, 'foreign pane')) as verify:
            with patch.dict(os.environ, {'TMUX': '/foreign,1,0', 'TMUX_PANE': '%1'}):
                env = adapter['child_env'](SESSION)
                self.assertNotIn('TMUX', env)
                self.assertNotIn('TMUX_PANE', env)
                self.assertEqual(verify.call_args.args[2], 'amp')
        pane = hook_runner.Pane('/owned,123,0', '/owned', '%4')
        with patch.object(hook_runner, 'verify_pane', return_value=(pane, 'verified')):
            self.assertEqual(adapter['describe']()['pane'], {'TMUX': '/owned,123,0', 'TMUX_PANE': '%4'})

    def test_unusable_input_answers_nothing(self) -> None:
        for raw in ("", "{", "[]", "null", json.dumps({"cwd": str(self.project)}), json.dumps({"sessionID": SESSION}), json.dumps({"sessionID": SESSION, "cwd": "relative"})):
            with self.subTest(raw=raw):
                self.assertEqual(self.call("SessionStart", raw=raw), ({}, []))
        self.assertEqual(self.call("Unknown"), ({}, []))
        for script in (self.shadow / "hooks/claude").iterdir():
            script.unlink()
        self.assertEqual(self.call("UserPromptSubmit", {"prompt": "x"}), ({}, []))


DRIVER = r'''
import plugin from './agent-do.ts'
import { readFileSync, existsSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
const handlers = {}
plugin({
  system: { workspaceRoot: 'file://' + process.env.CWD },
  helpers: {
    filePathFromURI: (uri) => new URL(uri).pathname,
    shellCommandFromToolCall: (e) => ['Bash', 'shell_command'].includes(e.tool)
      ? { command: e.input.command ?? e.input.cmd, dir: e.input.workdir ?? e.input.cwd } : null,
  },
  on: (name, fn) => { handlers[name] = fn },
})
const id = 'T-d8537b49-5ffe-1234-5678-90abcdefabcd'
const emit = (name, extra = {}, thread = id) => handlers[name]({ thread: { id: thread }, ...extra })
const shell = (command, tool = 'shell_command') => emit('tool.call', { toolUseID: 'call1', tool,
  input: tool === 'Bash' ? { cmd: command, cwd: process.env.CWD } : { command, workdir: process.env.CWD, timeout_ms: 123 } })
const start = (message = 'hello', thread = id) => emit('agent.start', { message, id: 'msg1' }, thread)
const end = (status = 'done', thread = id) => emit('agent.end', { status, id: 'msg1', message: 'hello', messages: [] }, thread)
const result = await (async () => { SCENARIO })()
const calls = existsSync(process.env.CALLS) ? readFileSync(process.env.CALLS, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse) : []
console.log(JSON.stringify({ result, calls, handlers: Object.keys(handlers) }))
'''
FAKE_ADAPTER = r'''#!/usr/bin/env python3
import json, os, sys, time, subprocess
event, body = sys.argv[1], json.load(sys.stdin)
with open(os.environ['CALLS'], 'a') as log:
    log.write(json.dumps([event, body]) + '\n')
answers = json.loads(os.environ['ANSWERS'])
if event == 'Contract':
    print(json.dumps(answers.get('Contract', {
        'contract': 'agent-do-amp/1', 'clear': json.loads(os.environ['CLEAR']),
        'pin': {'names': ['MANNA_SESSION_ID', 'MANNA_SESSION_TOKEN'], 'token_min_bytes': 32},
        'pane': None, 'budgets_ms': {name: 300 for name in ('SessionStart','UserPromptSubmit','PreToolUse','PostToolUse','Stop')}
    })))
else:
    answer = answers.get(event, {})
    if answer == 'hang':
        subprocess.Popen([sys.executable, '-c', "import time,pathlib; time.sleep(1); pathlib.Path(" + repr(os.environ['MARKER']) + ").write_text('survived')"])
        time.sleep(10)
    print(answer if isinstance(answer, str) else json.dumps(answer))
'''


class Plugin(Scratch):
    def run_plugin(self, scenario: str, answers: dict | None = None, adapter: bool = True) -> dict:
        work = self.root / 'plugin'
        work.mkdir(exist_ok=True)
        fake = work / 'adapter.py'
        if adapter:
            fake.write_text(FAKE_ADAPTER)
            fake.chmod(0o755)
        source = PLUGIN.read_text()
        self.assertEqual(source.count('const STAMPED_ADAPTER = ""\n'), 1)
        (work / 'agent-do.ts').write_text(source.replace('const STAMPED_ADAPTER = ""', 'const STAMPED_ADAPTER = ' + json.dumps(str(fake))))
        (work / 'driver.mjs').write_text(DRIVER.replace('SCENARIO', scenario))
        log = work / 'calls'
        log.unlink(missing_ok=True)
        done = subprocess.run(['node', '--no-warnings', 'driver.mjs'], cwd=work, text=True, capture_output=True, timeout=20,
                              env={'PATH': os.environ['PATH'], 'HOME': str(self.home), 'CWD': str(self.project),
                                   'CALLS': str(log), 'ANSWERS': json.dumps(answers or {}), 'CLEAR': json.dumps(CLEAR), 'MARKER': str(self.root / 'survived')})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_lifecycle_context_thread_isolation_and_post_before_stop(self) -> None:
        answer = self.run_plugin('''
            const session = emit('session.start'); const first = start(); await session;
            const one = await first; const two = await start('other', 'T-other');
            await shell('echo hi');
            const post = emit('tool.result', {toolUseID:'call1',tool:'shell_command',input:{command:'modified'},status:'error'});
            const stop = end(); await post; await stop;
            return [one, two, await start('again')]
        ''', {'SessionStart': {'context': 'session context'}, 'UserPromptSubmit': {'context': 'prompt context'}, 'PostToolUse': {'context': 'post context'}})
        one, two, three = answer['result']
        self.assertEqual(one['message']['content'], 'session context\n\nprompt context')
        self.assertEqual(two['message']['content'], 'prompt context')
        self.assertEqual(three['message']['content'], 'post context\n\nprompt context')
        names = [name for name, _ in answer['calls']]
        self.assertLess(names.index('PostToolUse'), names.index('Stop'))
        post = next(body for name, body in answer['calls'] if name == 'PostToolUse')
        self.assertEqual(post['input']['command'], 'echo hi')
        self.assertEqual(set(answer['handlers']), {'session.start', 'agent.start', 'tool.call', 'tool.result', 'agent.end'})

    def test_refusal_and_non_shell_allow(self) -> None:
        result = self.run_plugin("return await shell('blocked')", {'PreToolUse': {'deny': 'use canonical tool'}})
        self.assertEqual(result['result'], {'action': 'reject-and-continue', 'message': 'use canonical tool'})
        result = self.run_plugin("return await emit('tool.call', {tool:'Read',toolUseID:'r',input:{path:'/x'}})")
        self.assertEqual(result['result'], {'action': 'allow'})

    def test_shell_identity_pins_stdin_status_and_input_fields(self) -> None:
        result = self.run_plugin(r'''
            const command = `python3 -c 'import os,json,sys; print(json.dumps({"env":dict(os.environ),"stdin":sys.stdin.read()})); sys.exit(17)'`
            const out = []
            for (const tool of ['shell_command','Bash']) {
              const modified = await shell(command, tool)
              for (const pin of [{}, {MANNA_SESSION_ID:'lane',MANNA_SESSION_TOKEN:'t'.repeat(40)}, {MANNA_SESSION_ID:'half'},
                                 {MANNA_SESSION_ID:'  ',MANNA_SESSION_TOKEN:'t'.repeat(40)}, {MANNA_SESSION_ID:'lane',MANNA_SESSION_TOKEN:' '.repeat(40)}]) {
                const env = {...process.env, CODEX_THREAD_ID:'foreign', CLAUDE_SESSION_ID:'foreign', AGENT_DO_COORD_SESSION:'foreign', TMUX:'foreign', ...pin}
                const ran = spawnSync('/bin/sh',['-c',modified.input.command ?? modified.input.cmd], {env,input:'untouched stdin',encoding:'utf8'})
                out.push({tool,input:modified.input,status:ran.status,...JSON.parse(ran.stdout)})
              }
            }
            return out
        ''')
        for index, row in enumerate(result['result']):
            with self.subTest(index=index):
                env = row['env']
                self.assertEqual(row['status'], 17)
                self.assertEqual(row['stdin'], 'untouched stdin')
                self.assertEqual(env['AMP_THREAD_ID'], SESSION)
                self.assertEqual(env['CODEX_THREAD_ID'], '')
                self.assertEqual(env['CLAUDE_SESSION_ID'], '')
                self.assertEqual(env['TMUX'], '')
                self.assertEqual(env['AGENT_DO_COORD_SESSION'], 'lane' if index % 5 == 1 else SESSION)
                self.assertEqual(env['MANNA_SESSION_ID'], 'lane' if index % 5 == 1 else '')
                self.assertNotIn('t' * 40, row['input'].get('command', row['input'].get('cmd', '')))
                if row['tool'] == 'shell_command':
                    self.assertEqual(row['input']['timeout_ms'], 123)
                    self.assertEqual(row['input']['workdir'], str(self.project))

    def test_hygiene_cap_reset_and_failed_turns(self) -> None:
        result = self.run_plugin('''
            await start(); const results = [];
            for (let n=0;n<3;n++) { const r=await end(); results.push(r ?? null); if(r) await start(r.userMessage) }
            await start('new user'); results.push(await end()); results.push(await end('error')); results.push(await end('cancelled'));
            return results
        ''', {'Stop': {'continue': 'Hygiene gate (agent-do hygiene): repair', 'hygieneContinuation': True}})
        rows = result['result']
        self.assertEqual([bool(x) for x in rows], [True, True, False, True, False, False])
        stops = [body for name, body in result['calls'] if name == 'Stop']
        self.assertEqual([x['stopHookActive'] for x in stops[:4]], [False, True, True, False])
        result = self.run_plugin("await start(); const r=await end(); await start(r.userMessage); return [r, await end()]", {'Stop': {'continue': 'design gate'}})
        self.assertIsNone(result['result'][1])

    def test_missing_malformed_and_timed_out_adapter_fail_open(self) -> None:
        result = self.run_plugin("return await shell('echo ok')", adapter=False)
        self.assertEqual(result['result'], {'action': 'allow'})
        result = self.run_plugin("return await shell('echo ok')", {'PreToolUse': 'not json'})
        self.assertEqual(result['result']['action'], 'modify')
        result = self.run_plugin("return await shell('echo ok')", {'PreToolUse': 'hang'})
        self.assertEqual(result['result']['action'], 'modify')
        import time
        time.sleep(1.1)
        self.assertFalse((self.root / 'survived').exists(), 'timed-out adapter descendant survived')
        result = self.run_plugin("return await shell('echo ok')", {'Contract': {'contract': 'wrong'}})
        self.assertEqual(result['result'], {'action': 'allow'})

    def test_real_manna_and_coord_identity_from_modified_shell(self) -> None:
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        scenario = '''
            const modified = await shell(COMMAND)
            const ran = spawnSync('/bin/sh',['-c',modified.input.command], {cwd:process.env.CWD,encoding:'utf8',env:{...process.env,
              CODEX_THREAD_ID:'foreign',CLAUDE_SESSION_ID:'foreign', AGENT_DO_COORD_SESSION:'foreign', MANNA_OPERATOR:'0'}})
            return {status:ran.status, stdout:ran.stdout, stderr:ran.stderr}
        '''
        command = str(ROOT / 'agent-do') + ' manna identity --json && ' + str(ROOT / 'agent-do') + ' coord whoami --json'
        result = self.run_plugin(scenario.replace('COMMAND', json.dumps(command)))['result']
        self.assertEqual(result['status'], 0, result)
        self.assertIn('amp-' + re.sub('[^a-z0-9]', '', SESSION.lower())[:16], result['stdout'])
        self.assertNotIn('foreign', result['stdout'])


if __name__ == '__main__':
    unittest.main()

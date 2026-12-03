#!/usr/bin/env python3
"""One Antigravity conversation, one identity, and only its own pane (mn-b62013).

The agent-do Antigravity hook binds a conversation to its `agy` process. This
suite is about everything it does after that, which used to be done by a
separately installed bridge: running agent-do's session, prompt, tool and stop
hooks, and publishing Holy's pane state. The bridge gave those hooks the
conversation as `CLAUDE_SESSION_ID` and wrote to whatever pane `TMUX_PANE`
named. Measured on 2026-11-18: its detached pulse writers recorded Claude
labels for Antigravity conversations, and an `agy` started from an agent's pane
rewrote that agent's pane options.

Every probe runs the real adapter beneath a stand-in `agy` (a shell reached
through a symlink of that name, as tests/test_antigravity_identity.py does),
with the real manna and coord.

Three groups:

  the scripts it runs
    Recorders stand where agent-do's own hook scripts are, so what each is
    handed can be read exactly: which run for which event and in what order,
    the payload, and an environment that names no session and no pane. What
    comes back is what Antigravity's contract takes: injected context, `allow`
    or `deny` and no other decision, `continue` at a stop.
    Nothing runs for a conversation the process is not bound to.

  the real hooks
    The same events through agent-do's real scripts, with a launcher's
    identity and pane left in the environment: one coord record, the
    conversation's, with the Antigravity proof; no Claude label anywhere; no
    record for the launcher; nothing for a child that has lost its ancestry.

  whose pane
    A private tmux server, created by this run on a socket of its own. The
    adapter writes Holy's state only to the pane the `agy` process runs in:
    not to an inherited pane, a missing one, one on an earlier or another
    server, or the pane of a session `agy` was started beneath.

No test reaches a tmux server it did not start: every tmux command goes
through one helper that refuses a socket outside the fixture, and the adapter
only ever uses the socket named by the `TMUX` it is given. HOME is a directory
of this run's own, because a stand-in for Holy's helper is installed in it.
No native runtime is started.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADAPTER_DIR = ROOT / "hooks" / "antigravity"
LIFECYCLE = ADAPTER_DIR / "agent_do_antigravity_lifecycle.py"
REGISTER = ADAPTER_DIR / "agent-do-antigravity-register.py"
INSTALL = ROOT / "install.sh"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ident = load("antigravity_identity_fixtures", ROOT / "tests" / "test_antigravity_identity.py")
life = load("agent_do_antigravity_lifecycle", LIFECYCLE)
fx = ident.fx
require = ident.require
Runtime = ident.Runtime
payload = ident.payload

# How long a stand-in or a pane is given to answer before a probe gives up.
ANSWER_SECONDS = 30
# How long a stand-in process lives if a probe never ends it.
STAND_IN_SECONDS = 600

LEAKED = {
    # What a launching Claude session's shell hands to anything started from it.
    "CLAUDE_SESSION_ID": "11111111-aaaa-4bbb-8ccc-000000000001",
    "CLAUDE_CODE_SESSION_ID": "11111111-aaaa-4bbb-8ccc-000000000001",
    "AGENT_DO_COORD_SESSION": "11111111-aaaa-4bbb-8ccc-000000000001",
    "CODEX_THREAD_ID": "22222222-aaaa-4bbb-8ccc-000000000002",
    "CLAUDECODE": "1",
}

RECORDER = r'''#!/usr/bin/env python3
import json, os, sys
name = os.environ.pop("RECORDER_NAME", None) or os.path.basename(sys.argv[0])
stdin = sys.stdin.read()
try:
    body = json.loads(stdin)
except ValueError:
    body = {"unparsed": stdin}
with open(os.environ["RECORDER_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"script": name, "payload": body, "env": dict(os.environ)}) + "\n")
answers = {}
if os.environ.get("RECORDER_ANSWERS") and os.path.exists(os.environ["RECORDER_ANSWERS"]):
    answers = json.load(open(os.environ["RECORDER_ANSWERS"], encoding="utf-8"))
event = body.get("hook_event_name", "")
answer = answers.get(f"{name}@{event}", answers.get(name))
if answer is not None:
    print(json.dumps(answer))
'''

SCRIPTS = sorted({name for name, _seconds in (life.SESSION_START_HOOK, *life.PROMPT_HOOKS, *life.COMMAND_HOOKS, *life.EDIT_HOOKS, *life.STOP_HOOKS)})


def recorder_root(root: Path) -> Path:
    """A tree the adapter takes for the repository: the real tools, and recorders where agent-do's hook scripts are."""
    shadow = root / "shadow"
    (shadow / "hooks" / "claude").mkdir(parents=True)
    for name in ("tools", "lib"):
        (shadow / name).symlink_to(ROOT / name)
    program = shadow / "recorder.py"
    program.write_text(RECORDER, encoding="utf-8")
    for name in SCRIPTS:
        target = shadow / "hooks" / "claude" / name
        if name.endswith(".py"):
            target.write_text(RECORDER, encoding="utf-8")
        else:
            # A shell script that hands everything to the recorder under its own name.
            target.write_text(f'#!/bin/bash\nRECORDER_NAME="{name}" exec "{sys.executable}" "{program}" "$@"\n', encoding="utf-8")
        target.chmod(0o755)
    # The pulse hook is the adapter's own, unchanged.
    (shadow / "hooks" / "claude" / "agent-do-pulse-record.sh").symlink_to(ROOT / "hooks" / "claude" / "agent-do-pulse-record.sh")
    return shadow


def recorded(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_tables_agree_with_the_installer() -> None:
    """The timeouts the adapter gives agent-do's scripts are the ones Claude Code's registration gives them."""
    install = INSTALL.read_text(encoding="utf-8")
    block = install[install.index("CLAUDE_SETTINGS_SPECS=("):]
    block = block[:block.index("\n)")]
    specs: dict[tuple[str, str], int] = {}
    for line in re.findall(r'"([^"]+)"', block):
        event, rest = line.split("|", 1)
        rest, seconds = rest.rsplit("|", 1)
        _matcher, name = rest.rsplit("|", 1)
        specs[(event, name)] = int(seconds)
    table = {
        "SessionStart": (life.SESSION_START_HOOK,),
        "UserPromptSubmit": life.PROMPT_HOOKS,
        "PreToolUse": life.COMMAND_HOOKS,
        "PostToolUse": life.EDIT_HOOKS,
        "Stop": life.STOP_HOOKS,
    }
    for event, hooks in table.items():
        for name, seconds in hooks:
            require((event, name) in specs, f"install.sh registers {name} for {event}: {sorted(specs)}")
            require(specs[(event, name)] == seconds, f"{name} for {event}: the adapter gives it {seconds}s, install.sh registers {specs[(event, name)]}s")
    printed = json.loads(subprocess.run([sys.executable, str(REGISTER), "print", "--command", "/x/hook.py"], text=True, capture_output=True, check=True).stdout)["agent-do"]
    default = load("antigravity_register", REGISTER).ANTIGRAVITY_DEFAULT_TIMEOUT_SECONDS
    for event, value in printed.items():
        handlers = [one for item in value for one in (item.get("hooks") or [item])]
        needed = load("antigravity_register", REGISTER).handler_timeout(event)
        for one in handlers:
            if needed > default:
                require(one.get("timeout") == needed, f"{event} may need {needed}s and is registered with it: {one}")
            else:
                require("timeout" not in one, f"{event} fits Antigravity's default and sets no timeout of its own: {one}")
    require(printed["PreInvocation"][0].get("timeout", 0) > default, f"a prompt runs three scripts and needs more than the default: {printed['PreInvocation']}")
    print("  ok: every script's timeout is the one install.sh registers for Claude; a handler's timeout is written only above Antigravity's default")


def test_what_the_scripts_are_handed(root: Path, base: dict[str, str], estate: fx.Estate) -> None:
    shadow = recorder_root(root)
    log = root / "recorder.jsonl"
    answers = root / "recorder-answers.json"
    conversation = str(uuid.uuid4())
    runtime = Runtime(root, base, ["agy"], "recorded", runs=[conversation])
    cwd = estate.primary
    hook_env = dict(LEAKED, AGENT_DO_HOOK_RUNTIME="codex", AGENT_DO_REPO=str(shadow), RECORDER_LOG=str(log), RECORDER_ANSWERS=str(answers),
                    TMUX="/nonexistent/socket,1,0", TMUX_PANE="%7")
    clear = set(ident.CONTRACT_CLEAR)

    def fire(event: str, **extra) -> tuple[dict, list[dict]]:
        before = len(recorded(log))
        reply = runtime.hook(event, payload(conversation, cwd, event, **extra), cwd=cwd, env=hook_env)
        return reply, recorded(log)[before:]

    def clean(rows: list[dict], what: str) -> None:
        for row in rows:
            env = row["env"]
            # The adapter supplies both runtime labels itself after clearing inherited values.
            named = sorted(name for name in clear if env.get(name) and name not in ("AGENT_DO_COORD_RUNTIME", "AGENT_DO_HOOK_RUNTIME", "ANTIGRAVITY_CONVERSATION_ID"))
            require(env.get("ANTIGRAVITY_CONVERSATION_ID") == conversation, "verified root marker reaches lifecycle scripts")
            require(not named, f"{what}: {row['script']} was handed no variable a launcher must clear, got {named}")
            require(env.get("AGENT_DO_COORD_RUNTIME") == "antigravity", f"{what}: the runtime label is the adapter's own, not an inherited one: {env.get('AGENT_DO_COORD_RUNTIME')}")
            require("TMUX" not in env and "TMUX_PANE" not in env, f"{what}: {row['script']} was handed no pane, the inherited one was unverified: {env.get('TMUX_PANE')}")
            require(env.get("AGENT_DO_HOOK_RUNTIME") == "antigravity", f"{what}: {row['script']} is told its runtime: {env.get('AGENT_DO_HOOK_RUNTIME')}")
            require(env.get("AGENT_DO_HOOK_AI") == "off", f"{what}: no model call from another vendor's session unless asked: {env.get('AGENT_DO_HOOK_AI')}")
            require(row["payload"].get("session_id") == conversation and row["payload"].get("cwd") == str(cwd),
                    f"{what}: {row['script']} gets the conversation as its payload's session: {row['payload']}")

    # SessionStart: the session-start hook, and its context injected.
    answers.write_text(json.dumps({"agent-do-session-start.sh": {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "CONTEXT-AT-START"}}}), encoding="utf-8")
    reply, rows = fire("SessionStart")
    require([row["script"] for row in rows] == ["agent-do-session-start.sh"], f"SessionStart runs the session-start hook once: {[row['script'] for row in rows]}")
    require(rows[0]["payload"]["hook_event_name"] == "SessionStart", f"with a Claude-shaped payload: {rows[0]['payload']}")
    require(reply == {"injectSteps": [{"systemMessage": {"systemMessage": "CONTEXT-AT-START"}}]}, f"its context is injected in Antigravity's shape: {reply}")
    clean(rows, "SessionStart")

    # PreInvocation: the prompt hooks, once per prompt.
    answers.write_text(json.dumps({
        "agent-do-prompt-router.py": {"hookSpecificOutput": {"additionalContext": "FROM-ROUTER"}},
        "agent-do-zpc-trigger.py": {"hookSpecificOutput": {"additionalContext": "FROM-ZPC"}},
    }), encoding="utf-8")
    reply, rows = fire("PreInvocation", lastUserInput="first prompt", invocationNum=0, initialNumSteps=0)
    require([row["script"] for row in rows] == [name for name, _s in life.PROMPT_HOOKS], f"a new prompt runs the prompt hooks in order: {[row['script'] for row in rows]}")
    require(all(row["payload"]["hook_event_name"] == "UserPromptSubmit" and row["payload"]["prompt"] == "first prompt" for row in rows), f"as a prompt submission: {rows[0]['payload']}")
    require(reply == {"injectSteps": [{"systemMessage": {"systemMessage": "FROM-ROUTER\n\n---\n\nFROM-ZPC"}}]}, f"their contexts are joined and injected: {reply}")
    clean(rows, "PreInvocation")
    reply, rows = fire("PreInvocation", lastUserInput="first prompt", invocationNum=1, initialNumSteps=3)
    require(rows == [] and reply == {}, f"the same turn's next model call runs nothing again: {[row['script'] for row in rows]} {reply}")
    reply, rows = fire("PreInvocation", lastUserInput="second prompt", invocationNum=0, initialNumSteps=9)
    require(len(rows) == len(life.PROMPT_HOOKS), f"a new prompt runs them again: {[row['script'] for row in rows]}")

    # PreToolUse: advice rides on the adapter's `allow`; a refusal is `deny`; a script's decision is never passed on.
    command = {"name": "run_command", "args": {"CommandLine": "npx playwright test", "WaitMsBeforeAsync": 10000}}
    answers.write_text(json.dumps({"agent-do-pretooluse-check.py": {"hookSpecificOutput": {"additionalContext": "USE-AGENT-DO-BROWSE"}}}), encoding="utf-8")
    reply, rows = fire("PreToolUse", toolCall=command, stepIdx=4)
    require([row["script"] for row in rows] == [name for name, _s in life.COMMAND_HOOKS], f"a command runs the command hooks: {[row['script'] for row in rows]}")
    require(rows[0]["payload"]["tool_name"] == "Bash" and rows[0]["payload"]["tool_input"] == {"command": "npx playwright test"}, f"as a Bash call: {rows[0]['payload']}")
    require(reply == {"decision": "allow", "reason": "USE-AGENT-DO-BROWSE"}, f"advice rides on the adapter's own allow: {reply}")
    clean(rows, "PreToolUse")
    answers.write_text(json.dumps({"agent-do-pretooluse-check.py": {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "REFUSED-BY-AGENT-DO"}}}), encoding="utf-8")
    reply, rows = fire("PreToolUse", toolCall=command, stepIdx=6)
    require(reply == {"decision": "deny", "reason": "REFUSED-BY-AGENT-DO"}, f"agent-do's own refusal is a deny: {reply}")
    require([row["script"] for row in rows] == ["agent-do-pretooluse-check.py"], f"and nothing runs after it: {[row['script'] for row in rows]}")
    answers.write_text(json.dumps({"agent-do-pretooluse-check.py": {"hookSpecificOutput": {"permissionDecision": "allow"}, "decision": "auto_approve"}}), encoding="utf-8")
    reply, _rows = fire("PreToolUse", toolCall=command, stepIdx=8)
    require(reply == {"decision": "allow"}, f"a script cannot make this hook send any decision but allow or deny: {reply}")
    reply, rows = fire("PreToolUse", toolCall={"name": "view_file", "args": {"Path": "/etc/hosts"}}, stepIdx=9)
    require(rows == [] and reply == {"decision": "allow"}, f"a tool that is not a command runs no script: {rows} {reply}")

    # PostToolUse: an edit reaches the ledger and the zpc trigger; a command does not.
    answers.write_text("{}", encoding="utf-8")
    reply, rows = fire("PostToolUse", toolCall={"name": "write_file", "args": {"Path": str(cwd / "src" / "app.txt")}}, stepIdx=10, error="")
    require([row["script"] for row in rows] == [name for name, _s in life.EDIT_HOOKS] and reply == {}, f"an edit runs the edit hooks and answers {{}}: {[row['script'] for row in rows]} {reply}")
    require(rows[0]["payload"]["tool_name"] == "Write" and rows[0]["payload"]["tool_input"] == {"file_path": str(cwd / "src" / "app.txt")}, f"as a Write: {rows[0]['payload']}")
    clean(rows, "PostToolUse")
    reply, rows = fire("PostToolUse", toolCall=command, stepIdx=11, error="")
    require(rows == [] and reply == {}, f"a finished command runs no script: {rows}")

    # Stop: a turn the model ended may be asked to go on; no other kind is.
    normal = {"terminationReason": "NO_TOOL_CALL", "error": "", "fullyIdle": True, "executionNum": 0, "continuationActive": False}
    reply, rows = fire("Stop", **normal)
    require([row["script"] for row in rows] == [name for name, _s in life.STOP_HOOKS] and reply == {"decision": "allow"}, f"a quiet stop runs the stop hooks and lets the agent stop: {[row['script'] for row in rows]} {reply}")
    require(all(row["payload"]["hook_event_name"] == "Stop" and row["payload"]["stop_hook_active"] is False for row in rows), f"as a Stop: {rows[0]['payload']}")
    clean(rows, "Stop")
    answers.write_text(json.dumps({"agent-do-coord-doorbell.py@Stop": {"decision": "block", "reason": "A-DROP-IS-WAITING"}}), encoding="utf-8")
    reply, rows = fire("Stop", **normal)
    require(reply == {"decision": "continue", "reason": "A-DROP-IS-WAITING"}, f"a waiting drop continues the turn: {reply}")
    require([row["script"] for row in rows] == ["agent-do-coord-doorbell.py"], f"and the second stop hook is not asked: {[row['script'] for row in rows]}")
    for label, stop in (("already continuing", dict(normal, continuationActive=True)),
                        ("failed", dict(normal, terminationReason="error", error="quota exceeded")),
                        ("out of steps", dict(normal, terminationReason="max_steps_exceeded"))):
        reply, rows = fire("Stop", **stop)
        require(rows == [] and reply == {"decision": "allow"}, f"a turn that is {label} is never pushed further: {[row['script'] for row in rows]} {reply}")

    # A subagent is ignored while the root keeps its lifecycle scripts.
    answers.write_text("{}", encoding="utf-8")
    before = len(recorded(log))
    stranger = str(uuid.uuid4())
    reply = runtime.hook("SessionStart", payload(stranger, cwd, "SessionStart"), cwd=cwd, env=hook_env)
    require(reply == {} and len(recorded(log)) == before, f"a conversation the process is not bound to gets no script and no context: {reply}")
    reply = runtime.hook("PreInvocation", payload(conversation, cwd, "PreInvocation", lastUserInput="after the conflict", invocationNum=0), cwd=cwd, env=hook_env)
    require(len(recorded(log)) > before, f"root scripts still run after subagent hook: {reply}")
    before = len(recorded(log))
    runtime.end()

    # Outside agy (the Antigravity app and IDE share the hooks file): nothing at all.
    outside = subprocess.run([sys.executable, str(ident.HOOK), "SessionStart"], input=json.dumps(payload(str(uuid.uuid4()), cwd, "SessionStart")),
                             text=True, capture_output=True, check=False, cwd=str(cwd), env=dict(base, **hook_env))
    if not ident.under_real_agy():
        require(outside.returncode == 0 and json.loads(outside.stdout) == {} and len(recorded(log)) == before, f"with no agy above it the hook runs nothing: {outside.stdout}{outside.stderr}")
    print("  ok: each event runs agent-do's scripts in order with a Claude-shaped payload and an environment that names no session and no pane; "
          "context is injected, advice rides on allow, a refusal is deny, a script's decision is never passed on; a stop continues only a turn the model ended; "
          "subagents get nothing while the root keeps its hooks")


def test_identity_only_when_switched_off(root: Path, base: dict[str, str], estate: fx.Estate) -> None:
    """AGENT_DO_ANTIGRAVITY_LIFECYCLE=off: the session keeps its identity and gets nothing else."""
    shadow = root / "shadow"
    log = root / "recorder-off.jsonl"
    conversation = str(uuid.uuid4())
    runtime = Runtime(root, base, ["agy"], "switched-off", runs=[conversation])
    cwd = estate.primary
    trace = root / "switched-off-hook.log"
    env = dict(LEAKED, AGENT_DO_REPO=str(shadow), RECORDER_LOG=str(log), AGENT_DO_ANTIGRAVITY_LIFECYCLE="off", AGENT_DO_ANTIGRAVITY_HOOK_LOG=str(trace))
    replies = {
        "SessionStart": runtime.hook("SessionStart", payload(conversation, cwd, "SessionStart"), cwd=cwd, env=env),
        "PreInvocation": runtime.hook("PreInvocation", payload(conversation, cwd, "PreInvocation", lastUserInput="a prompt", invocationNum=0), cwd=cwd, env=env),
        "PreToolUse": runtime.hook("PreToolUse", payload(conversation, cwd, "PreToolUse", toolCall={"name": "run_command", "args": {"CommandLine": "ls"}}, stepIdx=1), cwd=cwd, env=env),
        "Stop": runtime.hook("Stop", payload(conversation, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False), cwd=cwd, env=env),
    }
    require(replies == {"SessionStart": {}, "PreInvocation": {}, "PreToolUse": {"decision": "allow"}, "Stop": {"decision": "allow"}}, f"every reply is the neutral one: {replies}")
    require(recorded(log) == [], f"and no script ran: {[row['script'] for row in recorded(log)]}")
    lines = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    require(all(line.get("bound") and line.get("lifecycle") == "off" for line in lines), f"the trace says the session was bound and the rest switched off: {lines}")
    who = runtime.json([ident.MANNA, "identity", "--json"], cwd=cwd, what="the conversation's own command, lifecycle off")
    require(who["session"] == ident.label_for(conversation), f"the session still has its identity: {who['session']}")
    runtime.end()
    ident.drain_background_writers(root)
    print("  ok: with AGENT_DO_ANTIGRAVITY_LIFECYCLE=off the session is bound and identified, every reply is neutral, and no script runs")


def test_the_real_hooks_make_one_identity(root: Path, base: dict[str, str], estate: fx.Estate) -> None:
    conversation = str(uuid.uuid4())
    runtime = Runtime(root, base, ["agy"], "real", runs=[conversation])
    cwd = estate.primary
    hook_env = dict(LEAKED, TMUX="/nonexistent/socket,1,0", TMUX_PANE="%7")
    trace = root / "real-hook.log"
    hook_env["AGENT_DO_ANTIGRAVITY_HOOK_LOG"] = str(trace)

    reply = runtime.hook("SessionStart", payload(conversation, cwd, "SessionStart"), cwd=cwd, env=hook_env)
    steps = reply.get("injectSteps") or []
    context = steps[0]["systemMessage"]["systemMessage"] if steps else ""
    require("TOOLING REMINDER - agent-do" in context, f"the real session-start hook's context reaches the conversation: {reply}")
    require("Session identity" not in context, f"and the Claude identity notice is not for a host-bound session: {context}")
    runtime.hook("PreInvocation", payload(conversation, cwd, "PreInvocation", lastUserInput="look at src/app.txt", invocationNum=0, initialNumSteps=0), cwd=cwd, env=hook_env)
    runtime.hook("PreToolUse", payload(conversation, cwd, "PreToolUse", toolCall={"name": "run_command", "args": {"CommandLine": "ls"}}, stepIdx=1), cwd=cwd, env=hook_env)
    runtime.hook("PostToolUse", payload(conversation, cwd, "PostToolUse", toolCall={"name": "run_command", "args": {"CommandLine": "ls"}}, stepIdx=1, error=""), cwd=cwd, env=hook_env)
    stop = runtime.hook("Stop", payload(conversation, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False), cwd=cwd, env=hook_env)
    require(stop.get("decision") in ("allow", "continue"), f"a stop is answered in the contract's words: {stop}")
    ident.drain_background_writers(root)

    who = runtime.json([ident.MANNA, "identity", "--json"], cwd=cwd, what="the conversation's own command")
    require(who["session"] == ident.label_for(conversation), f"a command beneath agy is the conversation: {who['session']}")
    agents = json.loads((ident.coord_dir(estate) / "agents.json").read_text(encoding="utf-8"))
    agents = agents.get("agents", agents)
    mine = agents.get(ident.agent_for(conversation)) or {}
    require(mine.get("runtime") == "antigravity" and (mine.get("manna") or {}).get("session") == ident.label_for(conversation)
            and (mine.get("manna") or {}).get("proof") == who["proof"], f"its coord record carries the Antigravity label and proof: {mine.get('runtime')} {mine.get('manna')}")
    require(not mine.get("pane"), f"and no pane, since the inherited one was not shown to be its own: {mine.get('pane')}")
    labels = {name: (record.get("manna") or {}).get("session") for name, record in agents.items() if isinstance(record, dict)}
    claude_labels = {name: label for name, label in labels.items() if isinstance(label, str) and label.startswith("claude-")}
    require(not claude_labels, f"no record anywhere carries a Claude label for this run: {claude_labels}")
    for leaked_id in (LEAKED["CLAUDE_SESSION_ID"], LEAKED["CODEX_THREAD_ID"]):
        require(ident.agent_for(leaked_id) not in agents and f"codex-{ident.compact(leaked_id, 16)}" not in agents, f"nothing was written for the launcher {leaked_id}: {sorted(agents)}")
    pulses = json.loads((ident.coord_dir(estate) / "pulse.json").read_text(encoding="utf-8")) if (ident.coord_dir(estate) / "pulse.json").exists() else {}
    pulse_rows = pulses.get("sessions", pulses)
    require(all(not str(name).startswith("claude-") for name in pulse_rows), f"no pulse row is keyed to a Claude label: {sorted(pulse_rows)}")

    lines = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    require(all(line.get("pane") is None and "does not" in (line.get("pane_check") or "") or "exist" in (line.get("pane_check") or "") for line in lines if line.get("bound")),
            f"the trace says why the inherited pane was not taken: {[line.get('pane_check') for line in lines]}")

    # A child that outlives the hook and has lost agy above it, with exactly
    # the environment the hook gives its scripts: nobody.
    adapter = load("agent_do_antigravity_hook_for_env", ident.HOOK)
    inherited = dict(base, **hook_env)
    saved = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(inherited)
        given = life.session_env(ROOT, adapter.child_env(ROOT), None)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    code, out = ident.run_detached(root, [ident.MANNA, "identity", "--json"], cwd=cwd, env=given, label="lifecycle-manna")
    require(code == ident.NEEDS_AUTHORIZATION, f"a detached child with the scripts' environment has no Manna identity: {code} {out}")
    code, out = ident.run_detached(root, [ident.COORD, "whoami", "--json"], cwd=cwd, env=given, label="lifecycle-coord")
    answered = json.loads(out) if out.strip().startswith("{") else {}
    require(answered.get("agent_id") != ident.agent_for(conversation) and not (answered.get("manna") or {}).get("session"),
            f"and is neither the conversation nor anyone with a proof to coord: {code} {out}")
    runtime.end()
    print("  ok: through agent-do's real hooks, with a launcher's identity and pane in the environment: one coord record, the conversation's, "
          "with its Antigravity proof and no pane; no Claude label; nothing for the launcher; a detached child is nobody")


# --- a private tmux server ---------------------------------------------------


class PrivateTmux:
    """A tmux server this run started, on a socket of its own. Every command names that socket and no other."""

    made: list["PrivateTmux"] = []

    def __init__(self, directory: Path, name: str, env: dict[str, str]) -> None:
        self.directory = directory
        self.socket = directory / f"{name}.sock"
        self.env = {key: value for key, value in env.items() if key not in ("TMUX", "TMUX_PANE")}
        self.started = False
        PrivateTmux.made.append(self)

    def __call__(self, *args: str, check: bool = True) -> str:
        require(self.socket.parent == self.directory and str(self.socket).startswith(str(self.directory)), f"tmux is only ever given this run's socket: {self.socket}")
        done = subprocess.run(["tmux", "-S", str(self.socket), "-f", "/dev/null", *args], text=True, capture_output=True, env=self.env,
                              timeout=ANSWER_SECONDS, check=False, stdin=subprocess.DEVNULL)
        if check:
            require(done.returncode == 0, f"tmux {' '.join(args)} on {self.socket}: {done.stderr or done.stdout}")
        return done.stdout.strip()

    def start(self, command: str) -> str:
        """Start the server with one session whose pane runs `command`; the pane's id."""
        pane = self("new-session", "-d", "-s", "fixture", "-x", "200", "-y", "50", "-P", "-F", "#{pane_id}", command)
        self.started = True
        return pane

    def pane(self, command: str) -> str:
        return self("new-window", "-d", "-P", "-F", "#{pane_id}", command)

    def option(self, pane: str, name: str) -> str:
        return self("show-options", "-pqv", "-t", pane, name, check=False)

    def fact(self, pane: str, field: str) -> str:
        return self("display-message", "-p", "-t", pane, "#{" + field + "}")

    def value(self) -> str:
        """What tmux puts in TMUX for a pane of this server."""
        return f"{self.socket},{self('display-message', '-p', '#{pid}')},0"

    def kill(self) -> None:
        if self.started:
            self("kill-server", check=False)
            self.started = False


PANE_LOOP = r'''
import json, os, subprocess, sys
requests = open(os.environ["PANE_REQUESTS"], encoding="utf-8")
answers = open(os.environ["PANE_ANSWERS"], "w", encoding="utf-8")
answers.write(json.dumps({"hello": True, "pid": os.getpid()}) + "\n")
answers.flush()
for line in requests:
    line = line.strip()
    if not line:
        continue
    request = json.loads(line)
    if request.get("exit"):
        break
    env = dict(os.environ)
    env.update(request.get("env") or {})
    for name in request.get("unset") or []:
        env.pop(name, None)
    done = subprocess.run(request["argv"], env=env, cwd=request.get("cwd"), input=request.get("stdin", ""), capture_output=True, text=True)
    answers.write(json.dumps({"code": done.returncode, "stdout": done.stdout, "stderr": done.stderr}) + "\n")
    answers.flush()
'''


class PaneRuntime:
    """A stand-in runtime tree that is a tmux pane's own command, outermost name first, reached over two FIFOs."""

    started: list["PaneRuntime"] = []

    def __init__(self, root: Path, tmux: PrivateTmux, chain: list[str], label: str, conversation: str, *, first: bool) -> None:
        PaneRuntime.started.append(self)
        bindir = root / "runtime-bin"
        bindir.mkdir(exist_ok=True)
        for name in chain:
            link = bindir / name
            if not link.exists():
                link.symlink_to(ident.STAND_IN_IMAGE)
        work = root / f"pane-runtime-{label}"
        work.mkdir()
        script = work / "loop.py"
        script.write_text(PANE_LOOP, encoding="utf-8")
        self.requests_path = work / "requests"
        self.answers_path = work / "answers"
        os.mkfifo(self.requests_path)
        os.mkfifo(self.answers_path)
        lock = Runtime.presence_dir / f"{conversation}.lock"
        lock.touch()
        inner = f'PANE_REQUESTS="{self.requests_path}" PANE_ANSWERS="{self.answers_path}" "{sys.executable}" "{script}"'
        for depth in range(len(chain) - 1, -1, -1):
            level = work / f"level-{depth}.sh"
            if chain[depth] == "agy":
                level.write_text(f'exec 3<"{lock}"\n{inner} 3<&-; exit $?\n', encoding="utf-8")
            else:
                level.write_text(f"{inner}; exit $?\n", encoding="utf-8")
            inner = f'"{bindir / chain[depth]}" "{level}"'
        self.conversation = conversation
        self.tmux = tmux
        self.pane = tmux.start(inner) if first else tmux.pane(inner)
        self.requests = self._open_writer()
        self.answers = os.open(self.answers_path, os.O_RDONLY | os.O_NONBLOCK)
        self._buffer = b""
        hello = self._read()
        self.loop_pid: int = hello["pid"]

    def _open_writer(self) -> int:
        deadline = time.monotonic() + ANSWER_SECONDS
        while True:
            try:
                return os.open(self.requests_path, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as error:
                if error.errno != errno.ENXIO:
                    raise
                require(time.monotonic() < deadline, f"the pane's command never opened its requests: pane {self.pane}")
                time.sleep(0.05)

    def _read(self) -> dict:
        deadline = time.monotonic() + ANSWER_SECONDS
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            require(remaining > 0, f"the pane's command did not answer within {ANSWER_SECONDS}s")
            readable, _w, _x = select.select([self.answers], [], [], remaining)
            if readable:
                chunk = os.read(self.answers, 65536)
                if chunk:
                    self._buffer += chunk
                else:
                    time.sleep(0.05)
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line)

    def run(self, argv: list[str], *, cwd: Path) -> dict:
        """Run a command beneath the pane's stand-in runtime; its exit code and output."""
        os.write(self.requests, (json.dumps({"argv": argv, "cwd": str(cwd)}) + "\n").encode("utf-8"))
        return self._read()

    def hook(self, event: str, body: dict, *, cwd: Path, env: dict[str, str] | None = None, unset: list[str] | None = None) -> dict:
        merged = dict(env or {})
        merged.setdefault(ident.MARKER, body.get("conversationId", ""))
        request = {"argv": [sys.executable, str(ident.HOOK), event], "env": merged, "unset": unset or [], "cwd": str(cwd), "stdin": json.dumps(body)}
        os.write(self.requests, (json.dumps(request) + "\n").encode("utf-8"))
        result = self._read()
        require(result["code"] == 0, f"the hook never fails the session ({event}): {result}")
        return json.loads(result["stdout"])

    def end(self) -> None:
        try:
            os.write(self.requests, (json.dumps({"exit": True}) + "\n").encode("utf-8"))
        except OSError:
            pass
        for fd in (self.requests, self.answers):
            try:
                os.close(fd)
            except OSError:
                pass


HOLY_STAND_IN = r'''#!/bin/bash
# Stand-in for Holy's agent-state helper: says what it was asked and with what, and writes the pane it was pointed at.
printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "${TMUX:-}" "${TMUX_PANE:-}" >> "$HOME/holy-helper.log"
[ -n "${TMUX:-}" ] && [ -n "${TMUX_PANE:-}" ] || exit 0
tmux -S "${TMUX%%,*}" set-option -p -t "$TMUX_PANE" @holy_agent_state_v1 "v1|$1|$2|0|0|$4|$3"
'''


def install_holy_stand_in(home: Path) -> Path:
    helper = home / "Library" / "Application Support" / "Holy Ghostty" / "agent-state-hook.sh"
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text(HOLY_STAND_IN, encoding="utf-8")
    helper.chmod(0o755)
    return home / "holy-helper.log"


def test_only_its_own_pane(root: Path, base: dict[str, str], estate: fx.Estate, sockets: Path) -> None:
    home = Path(base["HOME"])
    helper_log = install_holy_stand_in(home)
    cwd = estate.primary
    trace = root / "pane-hook.log"
    server_env = dict(base, AGENT_DO_ANTIGRAVITY_HOOK_LOG=str(trace))
    tmux = PrivateTmux(sockets, "one", server_env)
    other_server = PrivateTmux(sockets, "two", server_env)

    conversation = str(uuid.uuid4())
    own = PaneRuntime(root, tmux, ["agy"], "own", conversation, first=True)
    decoy = tmux.pane(f"sleep {STAND_IN_SECONDS}")
    other_pane = other_server.start(f"sleep {STAND_IN_SECONDS}")
    require(own.pane != decoy, f"two panes on the first server: {own.pane} {decoy}")

    def helper_calls() -> list[list[str]]:
        return [line.split("\t") for line in helper_log.read_text(encoding="utf-8").splitlines()] if helper_log.exists() else []

    def last_check() -> str:
        lines = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        return str(lines[-1].get("pane_check"))

    # Its own pane: tmux itself put TMUX and TMUX_PANE in the pane's environment.
    reply = own.hook("SessionStart", payload(conversation, cwd, "SessionStart"), cwd=cwd)
    require("injectSteps" in reply, f"the session in its own pane gets its context: {reply}")
    state = tmux.option(own.pane, "@holy_agent_state_v1")
    require(state == f"v1|gemini|idle|0|0|{conversation}|session-start", f"Holy's helper wrote the session's own pane: {state!r} ({last_check()})")
    require(tmux.option(own.pane, "@holy_model_label") == ident.MODEL and tmux.option(own.pane, "@holy_model_source") == "gemini",
            f"with the model it reports: {tmux.option(own.pane, '@holy_model_label')!r}")
    require(tmux.option(decoy, "@holy_agent_state_v1") == "" and tmux.option(decoy, "@holy_model_label") == "", "and no other pane")
    call = helper_calls()[-1]
    require(call[:4] == ["gemini", "idle", "session-start", conversation] and call[4].startswith(str(tmux.socket)) and call[5] == own.pane,
            f"the helper was handed the verified server and pane and nothing else: {call}")
    own.hook("PostToolUse", payload(conversation, cwd, "PostToolUse", toolCall={"name": "schedule", "args": {"DurationSeconds": 90}}, stepIdx=2, error=""), cwd=cwd)
    require(re.fullmatch(r"v1\|gemini\|watching\|[0-9]+\|loop-wakeup", tmux.option(own.pane, "@holy_watcher_v1")) is not None,
            f"a scheduled wake-up is written to its own pane: {tmux.option(own.pane, '@holy_watcher_v1')!r}")
    require(tmux.option(own.pane, "@holy_agent_state_v1").endswith("|tool-complete"), "and a finished tool is the pane's state")
    record = json.loads((ident.coord_dir(estate) / "agents.json").read_text(encoding="utf-8"))
    record = record.get("agents", record).get(ident.agent_for(conversation)) or {}
    require(record.get("pane") == own.pane, f"coord records the pane too, now that it is shown to be the session's: {record.get('pane')}")

    # The user switched model labels off for the pane: the field is left alone.
    tmux("set-option", "-p", "-t", own.pane, "@holy_claude_model_enabled", "off")
    tmux("set-option", "-p", "-t", own.pane, "@holy_model_label", "left-as-it-was")
    own.hook("PreInvocation", payload(conversation, cwd, "PreInvocation", lastUserInput="a prompt", invocationNum=0, initialNumSteps=0), cwd=cwd)
    require(tmux.option(own.pane, "@holy_model_label") == "left-as-it-was", f"a switched-off model label is not rewritten: {tmux.option(own.pane, '@holy_model_label')!r}")

    def refused(label: str, env: dict[str, str], unset: list[str], expect: str, watched: list[tuple[PrivateTmux, str]]) -> None:
        before_calls = len(helper_calls())
        before = [(server, pane, server.option(pane, "@holy_agent_state_v1"), server.option(pane, "@holy_watcher_v1"), server.option(pane, "@holy_model_label")) for server, pane in watched]
        own.hook("PostToolUse", payload(conversation, cwd, "PostToolUse", toolCall={"name": "schedule", "args": {"DurationSeconds": 30}}, stepIdx=3, error=""), cwd=cwd, env=env, unset=unset)
        own.hook("Stop", payload(conversation, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False), cwd=cwd, env=env, unset=unset)
        require(expect in last_check(), f"{label}: the trace says why no pane was taken, expected {expect!r}: {last_check()}")
        require(len(helper_calls()) == before_calls, f"{label}: Holy's helper was not run: {helper_calls()[before_calls:]}")
        after = [(server, pane, server.option(pane, "@holy_agent_state_v1"), server.option(pane, "@holy_watcher_v1"), server.option(pane, "@holy_model_label")) for server, pane in watched]
        require(after == before, f"{label}: no pane option changed anywhere: {before} -> {after}")

    everywhere = [(tmux, own.pane), (tmux, decoy), (other_server, other_pane)]
    refused("an inherited pane on the same server", {"TMUX_PANE": decoy}, [], "runs on terminal", everywhere)
    refused("a pane that does not exist", {"TMUX_PANE": "%999"}, [], "does not know pane", everywhere)
    refused("a pane id that is not one", {"TMUX_PANE": "0; kill-server"}, [], "is not a pane id", everywhere)
    refused("an earlier server on the same socket", {"TMUX": f"{tmux.socket},1,0"}, [], "an earlier server", everywhere)
    refused("another server, where the same pane id is somebody else's", {"TMUX": other_server.value(), "TMUX_PANE": other_pane}, [], "runs on terminal", everywhere)
    refused("a socket that is not there", {"TMUX": f"{sockets / 'gone.sock'},1,0"}, [], "does not exist", everywhere)
    refused("TMUX without TMUX_PANE", {}, ["TMUX_PANE"], "do not come as a pair", everywhere)
    refused("no tmux at all", {}, ["TMUX", "TMUX_PANE"], "not in tmux", everywhere)
    require(tmux.fact(own.pane, "pane_id") == own.pane and other_server.fact(other_pane, "pane_id") == other_pane, "both servers and every pane are still there")

    # A headless agy started from somewhere else, carrying this pane in its environment.
    headless_conversation = str(uuid.uuid4())
    headless = Runtime(root, dict(base, AGENT_DO_ANTIGRAVITY_HOOK_LOG=str(trace)), ["agy"], "headless", runs=[headless_conversation])
    before = (tmux.option(own.pane, "@holy_agent_state_v1"), len(helper_calls()))
    headless.hook("SessionStart", payload(headless_conversation, cwd, "SessionStart"), cwd=cwd, env={"TMUX": tmux.value(), "TMUX_PANE": own.pane})
    headless.hook("Stop", payload(headless_conversation, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False),
                  cwd=cwd, env={"TMUX": tmux.value(), "TMUX_PANE": own.pane})
    require((tmux.option(own.pane, "@holy_agent_state_v1"), len(helper_calls())) == before, f"a headless agy that inherited a pane writes nothing to it: {last_check()}")
    require("runs on terminal" in last_check() or "is not above agy" in last_check(), f"and the trace says the pane is not its own: {last_check()}")
    headless.end()

    # agy started beneath another agent in that agent's pane: the pane is that agent's.
    nested_conversation = str(uuid.uuid4())
    nested = PaneRuntime(root, tmux, ["claude", "agy"], "nested", nested_conversation, first=False)
    before_calls = len(helper_calls())
    nested.hook("SessionStart", payload(nested_conversation, cwd, "SessionStart"), cwd=cwd)
    nested.hook("Stop", payload(nested_conversation, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False), cwd=cwd)
    require("started beneath claude" in last_check(), f"an agy beneath Claude in Claude's pane does not own the pane: {last_check()}")
    require(tmux.option(nested.pane, "@holy_agent_state_v1") == "" and len(helper_calls()) == before_calls, "and nothing was written to it")
    nested.end()
    own.end()
    print("  ok: on a private tmux server the session's state, model and watcher go to the pane its agy runs in and to no other; "
          "an inherited pane, a missing one, an earlier or another server, a pane-less or headless agy and an agy beneath another agent write nothing, and the trace says why")


VERIFY_IN_PANE = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
import agent_do_antigravity_lifecycle as life
pane, why = life.verify_pane(dict(os.environ), os.getpid())
print(json.dumps({"pane": vars(pane) if pane is not None else None, "why": why}))
'''

HOLY_REGISTERS = ("@holy_agent_state_v1", "@holy_model_label", "@holy_model_source", "@holy_watcher_v1")


def test_a_binding_ends_with_its_processes(root: Path, base: dict[str, str], estate: fx.Estate, sockets: Path) -> None:
    """A verified pane is the session's only while the processes that made it so are the ones there.

    The 2026-11-21 source review (R2) verified a pane, replaced the pane's
    process, and wrote the replacement's model label through the earlier
    binding: the binding was a pane number, and tmux gives the number to
    whatever runs there next. Here the binding is verified in a pane of this
    run's own server and then used from outside it, as a late write would be.
    """
    home = Path(base["HOME"])
    helper_log = install_holy_stand_in(home)
    cwd = estate.primary
    tmux = PrivateTmux(sockets, "kept", base)
    conversation = str(uuid.uuid4())
    runtime = PaneRuntime(root, tmux, ["agy"], "kept", conversation, first=True)
    pane_id = runtime.pane
    proof = root / "verify-in-pane.py"
    proof.write_text(VERIFY_IN_PANE, encoding="utf-8")
    answer = runtime.run([sys.executable, str(proof), str(ADAPTER_DIR)], cwd=root)
    require(answer["code"] == 0, f"the pane verifies itself: {answer}")
    verified = json.loads(answer["stdout"])
    require(verified["pane"] is not None, f"its own pane is taken: {verified['why']}")
    facts = verified["pane"]
    require(facts["pane_id"] == pane_id and facts["pane_pid"] == tmux.fact(pane_id, "pane_pid") and facts["server_pid"] == tmux.fact(pane_id, "pid")
            and facts["pane_tty"] == tmux.fact(pane_id, "pane_tty") and facts["agy_pid"] > 0 and facts["agy_started"] and not facts["lost"],
            f"the binding keeps the server, the pane's process and terminal, and the agy process with its start time: {facts}")

    def helper_calls() -> int:
        return len(helper_log.read_text(encoding="utf-8").splitlines()) if helper_log.exists() else 0

    def registers() -> dict[str, str]:
        return {name: tmux.option(pane_id, name) for name in HOLY_REGISTERS}

    writers = (
        ("state", lambda binding, mark: life.holy_state(base, binding, "working", "tool-complete", conversation)),
        ("model", lambda binding, mark: life.holy_model(binding, f"model-{mark}")),
        ("watcher", lambda binding, mark: life.holy_watcher(binding, {"DurationSeconds": 30 + mark})),
    )

    # Still the session's: each of the three is written, through a binding of its own.
    before_calls = helper_calls()
    for mark, (name, write) in enumerate(writers):
        binding = life.Pane(**facts)
        require(write(binding, mark) is True and not binding.lost, f"a binding whose processes are still there writes the {name}: {binding.lost!r}")
    written = registers()
    require(written["@holy_agent_state_v1"] == f"v1|gemini|working|0|0|{conversation}|tool-complete" and helper_calls() == before_calls + 1, f"the state, through Holy's helper: {written}")
    require(written["@holy_model_label"] == "model-1" and written["@holy_model_source"] == "gemini", f"the model label: {written}")
    require(re.fullmatch(r"v1\|gemini\|watching\|[0-9]+\|loop-wakeup", written["@holy_watcher_v1"]) is not None, f"and the watcher: {written}")

    def withheld(label: str, changed: dict, expect: str) -> None:
        before = (registers(), helper_calls())
        for mark, (name, write) in enumerate(writers):
            binding = life.Pane(**{**facts, **changed}) if changed is not None else life.Pane(facts["tmux"], facts["socket"], facts["pane_id"])
            require(write(binding, mark + len(writers)) is False, f"{label}: the {name} is not written")
            require(expect in binding.lost, f"{label}: the binding says why the {name} was withheld, expected {expect!r}: {binding.lost!r}")
            require(write(binding, mark + len(writers)) is False and expect in binding.lost, f"{label}: and it is not tried again through that binding")
        require((registers(), helper_calls()) == before, f"{label}: the pane is exactly as it was and Holy's helper was not run: {before} -> {(registers(), helper_calls())}")

    # The same pane number, with anything about who was verified in it different. The agy
    # process is alive throughout, so the first two are refused by what tmux says of the pane
    # (for a field, by the comparison tmux makes in the command that would have written it).
    withheld("verified with another process in the pane", {"pane_pid": str(int(facts["pane_pid"]) + 1)}, "now runs pid")
    withheld("verified on an earlier server", {"server_pid": "1"}, "not the server")
    withheld("verified on another terminal", {"pane_tty": "/dev/ttys999999"}, "no longer on the terminal")
    withheld("a pid that is now another process", {"agy_started": "Thu Jan  1 00:00:00 1970"}, "no longer the agy process that was verified")
    withheld("a pane number and nothing else", None, "does not say which processes were verified")

    # agy exits and the pane stays: a pane kept open after its command ended.
    tmux("set-option", "-p", "-t", pane_id, "remain-on-exit", "on")
    runtime.end()
    deadline = time.monotonic() + ANSWER_SECONDS
    while tmux.fact(pane_id, "pane_dead") != "1":
        require(time.monotonic() < deadline, f"the pane's command ended: {tmux.fact(pane_id, 'pane_dead')!r}")
        time.sleep(0.05)
    withheld("agy has exited and the pane is still there", {}, "is no longer running")

    # The pane is given to somebody else: the review's own probe.
    tmux("respawn-pane", "-k", "-t", pane_id, f"sleep {STAND_IN_SECONDS}")
    require(tmux.fact(pane_id, "pane_pid") != facts["pane_pid"] and tmux.fact(pane_id, "pane_dead") == "0", "the same pane number now runs another process")
    theirs = {"@holy_agent_state_v1": "v1|codex|working|1|1|someone-else|user-prompt", "@holy_model_label": "replacement-model",
              "@holy_model_source": "codex", "@holy_watcher_v1": "v1|codex|watching|1|loop-wakeup"}
    for name, value in theirs.items():
        tmux("set-option", "-p", "-t", pane_id, name, value)
    withheld("another session's process runs in the pane", {}, "is no longer running")
    require(registers() == theirs, f"the replacement's state, model and watcher are its own: {registers()}")

    # Through the events themselves: nothing is written, and the trace says why.
    nothing_to_run = root / "no-scripts"
    nothing_to_run.mkdir()
    for event, extra, expected in (
        ("SessionStart", {}, ["idle/session-start", "model"]),
        ("PostToolUse", {"toolCall": {"name": "schedule", "args": {"DurationSeconds": 45}}, "stepIdx": 4, "error": ""}, ["working/tool-complete", "watcher"]),
        ("Stop", {"terminationReason": "NO_TOOL_CALL", "error": "", "fullyIdle": True, "executionNum": 0, "continuationActive": False}, ["finished/turn-finished"]),
    ):
        stale = life.Pane(**facts)
        record: dict = {}
        life.run(nothing_to_run, event, payload(conversation, cwd, event, **extra), conversation, cwd, dict(base), stale, record)
        require(record.get("holy") == [f"{what} withheld: {stale.lost}" for what in expected] and "is no longer running" in stale.lost,
                f"{event} through a binding that no longer holds leaves a line for each write it did not make: {record}")
    require(registers() == theirs and helper_calls() == before_calls + 1, f"and the pane is still the replacement's, with Holy's helper never run for it: {registers()}")
    print("  ok: a binding is the server, the pane's process and terminal, and the agy process with its start time; while they are there the state, model and watcher are written, "
          "and with another pane process, server, terminal or agy, an agy that exited, or the pane respawned for somebody else, none of the three is, the pane is left as it was, and the trace says why")



UPGRADABLE_HOST_C = r"""
#include <fcntl.h>
#include <sys/wait.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    int fd = open(argv[1], O_RDONLY);
    if (fd < 0) return 3;
    pid_t child = fork();
    if (child < 0) return 4;
    if (child == 0) {
        close(fd);
        execv(argv[2], argv + 2);
        _exit(127);
    }
    int status = 0;
    if (waitpid(child, &status, 0) < 0) return 5;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
"""


class CustomPaneHost:
    """A tmux pane command driven over FIFOs for upgraded-binary and impostor-shell probes."""

    started: list["CustomPaneHost"] = []

    def __init__(self, root: Path, tmux: PrivateTmux, label: str, command: str) -> None:
        CustomPaneHost.started.append(self)
        self.work = root / f"custom-pane-{label}"
        self.work.mkdir()
        self.script = self.work / "loop.py"
        self.script.write_text(PANE_LOOP, encoding="utf-8")
        self.requests_path = self.work / "requests"
        self.answers_path = self.work / "answers"
        os.mkfifo(self.requests_path)
        os.mkfifo(self.answers_path)
        full = command.format(requests=self.requests_path, answers=self.answers_path, python=sys.executable, script=self.script)
        self.pane = tmux.pane(full)
        deadline = time.monotonic() + ANSWER_SECONDS
        while True:
            try:
                self.requests = os.open(self.requests_path, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as error:
                if error.errno != errno.ENXIO:
                    raise
                require(time.monotonic() < deadline, f"custom pane {label} never opened requests")
                time.sleep(0.05)
        self.answers = os.open(self.answers_path, os.O_RDONLY | os.O_NONBLOCK)
        self._buffer = b""
        hello = self._read()
        self.loop_pid: int = hello["pid"]

    def _read(self) -> dict:
        deadline = time.monotonic() + ANSWER_SECONDS
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            require(remaining > 0, f"custom pane did not answer within {ANSWER_SECONDS}s")
            readable, _w, _x = select.select([self.answers], [], [], remaining)
            if readable:
                chunk = os.read(self.answers, 65536)
                if chunk:
                    self._buffer += chunk
                else:
                    time.sleep(0.05)
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line)

    def hook(self, event: str, body: dict, *, cwd: Path, env: dict[str, str] | None = None, unset: list[str] | None = None) -> dict:
        merged = dict(env or {})
        merged.setdefault(ident.MARKER, body.get("conversationId", ""))
        request = {"argv": [sys.executable, str(ident.HOOK), event], "env": merged, "unset": unset or [], "cwd": str(cwd), "stdin": json.dumps(body)}
        os.write(self.requests, (json.dumps(request) + "\n").encode("utf-8"))
        result = self._read()
        require(result["code"] == 0, f"the hook never fails the session ({event}): {result}")
        return json.loads(result["stdout"])

    def end(self) -> None:
        try:
            os.write(self.requests, (json.dumps({"exit": True}) + "\n").encode("utf-8"))
        except OSError:
            pass
        for fd in (self.requests, self.answers):
            try:
                os.close(fd)
            except OSError:
                pass


def test_holy_pane_survives_subagents_and_upgrade(root: Path, base: dict[str, str], estate: fx.Estate, sockets: Path) -> None:
    """Holy's verified pane keeps updating for the root conversation across subagent conflicts and CLI upgrades (mn-b718c3).

    Manna identity, coord presence/pulse and agent-do's own Claude-shaped hooks
    remain strictly bound-only; subagent conversations, impostor shells and
    unverified panes write nothing at all.
    """
    work = root / "holy-fallback"
    work.mkdir()
    shadow = recorder_root(work)
    recorder_log = work / "recorder.jsonl"
    answers = work / "answers.json"
    answers.write_text(json.dumps({
        "agent-do-session-start.sh": {"hookSpecificOutput": {"additionalContext": "BOUND-START"}},
        "agent-do-prompt-router.py": {"hookSpecificOutput": {"additionalContext": "BOUND-PROMPT"}},
        "agent-do-pretooluse-check.py": {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "BOUND-DENY"}},
        "agent-do-coord-doorbell.py@Stop": {"decision": "block", "reason": "BOUND-CONTINUE"},
    }), encoding="utf-8")

    home = Path(base["HOME"])
    helper_log = install_holy_stand_in(home)
    helper_log.write_text("", encoding="utf-8")
    trace = work / "fallback-trace.jsonl"
    cwd = estate.primary
    server_env = dict(
        base,
        AGENT_DO_REPO=str(shadow),
        AGENT_DO_ANTIGRAVITY_HOOK_LOG=str(trace),
        RECORDER_LOG=str(recorder_log),
        RECORDER_ANSWERS=str(answers),
    )
    tmux = PrivateTmux(sockets, "fallback", server_env)

    def helper_calls() -> list[list[str]]:
        return [line.split("\t") for line in helper_log.read_text(encoding="utf-8").splitlines() if line.strip()] if helper_log.exists() else []

    def last_trace() -> dict:
        lines = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines() if line.strip()]
        return lines[-1]

    # (a) A genuinely bound root conversation spawns a subagent (conflict, pending is None):
    #     agent-do scripts stop for everyone, subagent events touch nothing on the pane,
    #     and the root conversation keeps updating its verified Holy pane with prompt dedup.
    root_conv = str(uuid.uuid4())
    sub_conv = str(uuid.uuid4())
    bound_pane = PaneRuntime(work, tmux, ["agy"], "conflicted-root", root_conv, first=True)
    decoy_pane = tmux.pane(f"sleep {STAND_IN_SECONDS}")

    reply = bound_pane.hook("SessionStart", payload(root_conv, cwd, "SessionStart"), cwd=cwd)
    require("injectSteps" in reply and len(recorded(recorder_log)) == 1, f"bound SessionStart ran scripts and injected context: {reply}")
    require(tmux.option(bound_pane.pane, "@holy_agent_state_v1") == f"v1|gemini|idle|0|0|{root_conv}|session-start",
            f"bound SessionStart wrote idle to Holy pane: {tmux.option(bound_pane.pane, '@holy_agent_state_v1')!r}")

    # Subagent arrives on the same agy process -> conflict; subagent events write nothing.
    scripts_before = len(recorded(recorder_log))
    calls_before = len(helper_calls())
    for ev, extra in (
        ("SessionStart", {}),
        ("PreInvocation", {"lastUserInput": "subagent task", "invocationNum": 0}),
        ("PostToolUse", {"toolCall": {"name": "schedule", "args": {"DurationSeconds": 120}}, "stepIdx": 1, "error": ""}),
        ("Stop", {"terminationReason": "NO_TOOL_CALL", "error": "", "fullyIdle": True, "executionNum": 0, "continuationActive": False}),
    ):
        sub_reply = bound_pane.hook(ev, payload(sub_conv, cwd, ev, **extra), cwd=cwd)
        expected_neutral = {"decision": "allow"} if ev == "Stop" else {}
        require(sub_reply == expected_neutral, f"subagent {ev} gets neutral reply: {sub_reply}")
    require(last_trace().get("bind_state") == "subagent" and "holy_fallback" not in last_trace(),
            f"subagent Stop was refused by Holy fallback: {last_trace()}")
    require(len(recorded(recorder_log)) == scripts_before, "subagent ran zero agent-do scripts")
    require(len(helper_calls()) == calls_before and tmux.option(bound_pane.pane, "@holy_agent_state_v1") == f"v1|gemini|idle|0|0|{root_conv}|session-start"
            and tmux.option(bound_pane.pane, "@holy_watcher_v1") == "", "subagent events wrote nothing to the root pane")

    # Root conversation retains its scripts, context, command checks and pane updates.
    r_pre0 = bound_pane.hook("PreInvocation", payload(root_conv, cwd, "PreInvocation", lastUserInput="continue root work", invocationNum=0, modelName="Gemini-Root-After-Conflict"), cwd=cwd)
    require("injectSteps" in r_pre0 and len(recorded(recorder_log)) > scripts_before, f"root PreInvocation still runs scripts and injects context: {r_pre0}")
    require(tmux.option(bound_pane.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{root_conv}|user-prompt",
            f"conflicted root PreInvocation updated Holy state to working/user-prompt: {tmux.option(bound_pane.pane, '@holy_agent_state_v1')!r}")
    require(tmux.option(bound_pane.pane, "@holy_model_label") == "Gemini-Root-After-Conflict", "and updated @holy_model_label")

    calls_after_prompt = len(helper_calls())
    bound_pane.hook("PreInvocation", payload(root_conv, cwd, "PreInvocation", lastUserInput="continue root work", invocationNum=1), cwd=cwd)
    require(len(helper_calls()) == calls_after_prompt, "internal step invocationNum=1 with same prompt does not re-emit working/user-prompt")

    r_pretool = bound_pane.hook("PreToolUse", payload(root_conv, cwd, "PreToolUse", toolCall={"name": "run_command", "args": {"CommandLine": "ls"}}, stepIdx=1), cwd=cwd)
    require(r_pretool == {"decision": "deny", "reason": "BOUND-DENY"} and len(recorded(recorder_log)) > scripts_before, f"root PreToolUse still honors its command check: {r_pretool}")

    bound_pane.hook("PostToolUse", payload(root_conv, cwd, "PostToolUse", toolCall={"name": "schedule", "args": {"DurationSeconds": 75}}, stepIdx=2, error=""), cwd=cwd)
    bound_pane.hook("PostToolUse", payload(root_conv, cwd, "PostToolUse", toolCall={"name": "edit_file", "args": {"Path": "src/app.py"}}, stepIdx=3, error=""), cwd=cwd)
    require(len(recorded(recorder_log)) > scripts_before, "root PostToolUse still runs edit hooks")
    require(tmux.option(bound_pane.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{root_conv}|tool-complete", "conflicted PostToolUse updated Holy state")
    require(re.fullmatch(r"v1\|gemini\|watching\|[0-9]+\|loop-wakeup", tmux.option(bound_pane.pane, "@holy_watcher_v1")) is not None, "conflicted schedule updated watcher")

    # Inherited / wrong pane on a conflicted root conversation still writes nothing anywhere.
    calls_before_decoy = len(helper_calls())
    state_before_decoy = tmux.option(bound_pane.pane, "@holy_agent_state_v1")
    bound_pane.hook("PostToolUse", payload(root_conv, cwd, "PostToolUse", toolCall={"name": "run_command", "args": {"CommandLine": "pwd"}}, stepIdx=4, error=""),
                    cwd=cwd, env={"TMUX_PANE": decoy_pane})
    require(len(helper_calls()) == calls_before_decoy and tmux.option(decoy_pane, "@holy_agent_state_v1") == ""
            and tmux.option(bound_pane.pane, "@holy_agent_state_v1") == state_before_decoy, "inherited pane on conflicted session wrote nothing")

    r_stop = bound_pane.hook("Stop", payload(root_conv, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False), cwd=cwd)
    require(r_stop == {"decision": "continue", "reason": "BOUND-CONTINUE"} and len(recorded(recorder_log)) > scripts_before, f"root Stop still honors continuation: {r_stop}")
    require(tmux.option(bound_pane.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{root_conv}|coord-continuation", "root Stop still honors continuation")

    # Sending the exact same words on the next turn fires working/user-prompt again because Stop forgot the stamp.
    bound_pane.hook("PreInvocation", payload(root_conv, cwd, "PreInvocation", lastUserInput="continue root work", invocationNum=0), cwd=cwd)
    require(tmux.option(bound_pane.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{root_conv}|user-prompt", "forget_prompt allowed identical next-turn prompt")

    # AGENT_DO_ANTIGRAVITY_LIFECYCLE=off suppresses the fallback too.
    calls_before_off = len(helper_calls())
    bound_pane.hook("Stop", payload(root_conv, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False),
                    cwd=cwd, env={"AGENT_DO_ANTIGRAVITY_LIFECYCLE": "off"})
    require(len(helper_calls()) == calls_before_off and last_trace().get("lifecycle") == "off", "AGENT_DO_ANTIGRAVITY_LIFECYCLE=off disables Holy fallback")
    bound_pane.end()

    # (b) & (d): An impostor shell (/bin/zsh symlinked as agy) holding a real presence lock
    #            writes nothing on not-genuine AND writes nothing even after self-triggering conflict!
    impostor_bin = work / "impostor-bin"
    impostor_bin.mkdir()
    (impostor_bin / "agy").symlink_to(ident.IMPOSTOR_IMAGE)
    imp_conv1 = str(uuid.uuid4())
    imp_conv2 = str(uuid.uuid4())
    imp_lock1 = Runtime.presence_dir / f"{imp_conv1}.lock"
    imp_lock1.touch()
    imp_script = work / "impostor-entry.zsh"
    imp_script.write_text(
        f'exec 3<"{imp_lock1}"\n"$@" 3<&-; exit $?\n',
        encoding="utf-8",
    )
    impostor_host = CustomPaneHost(
        work,
        tmux,
        "impostor",
        f'env PANE_REQUESTS="{{requests}}" PANE_ANSWERS="{{answers}}" "{impostor_bin / "agy"}" "{imp_script}" "{{python}}" "{{script}}"',
    )
    calls_before_imp = len(helper_calls())
    impostor_host.hook("PreInvocation", payload(imp_conv1, cwd, "PreInvocation", lastUserInput="impostor turn 1", invocationNum=0), cwd=cwd)
    require(last_trace().get("bind_state") == "not-genuine" and str(last_trace().get("holy_fallback", "")).startswith("refused:"),
            f"impostor not-genuine refused by Holy fallback: {last_trace()}")
    require(len(helper_calls()) == calls_before_imp and tmux.option(impostor_host.pane, "@holy_agent_state_v1") == "",
            "impostor shell wrote nothing on not-genuine")

    # Impostor sends a second conversation to flip its own record into conflict (pending stays not-genuine).
    impostor_host.hook("PreInvocation", payload(imp_conv2, cwd, "PreInvocation", lastUserInput="impostor conv 2", invocationNum=0), cwd=cwd)
    require(last_trace().get("bind_state") == "not-genuine", f"second conversation flipped impostor to conflict: {last_trace()}")
    impostor_host.hook("PreInvocation", payload(imp_conv1, cwd, "PreInvocation", lastUserInput="impostor retry root", invocationNum=0), cwd=cwd)
    impostor_host.hook("PostToolUse", payload(imp_conv1, cwd, "PostToolUse", toolCall={"name": "schedule", "args": {"DurationSeconds": 30}}, stepIdx=1, error=""), cwd=cwd)
    impostor_host.hook("Stop", payload(imp_conv1, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False), cwd=cwd)
    require(last_trace().get("bind_state") == "not-genuine" and str(last_trace().get("holy_fallback", "")).startswith("refused:"),
            f"conflicted impostor with pending!=None still refused: {last_trace()}")
    require(len(helper_calls()) == calls_before_imp and tmux.option(impostor_host.pane, "@holy_agent_state_v1") == ""
            and tmux.option(impostor_host.pane, "@holy_model_label") == "" and tmux.option(impostor_host.pane, "@holy_watcher_v1") == "",
            "conflicted impostor wrote nothing at all")
    impostor_host.end()

    # (c) Pre-upgrade agy (started from `agy`, then upgraded via `agy.<digits>.old` + unlink beside a signed live `agy`):
    #     Manna bind returns not-genuine (+pid unlinked), zero agent-do scripts run, and Holy's verified pane updates
    #     for the open-lock conversation both before and after a subagent conflict while subagent events write nothing.
    upg_ad_home = work / "upgraded-agent-do-home"
    upg_app_data = work / "upgraded-antigravity-state"
    (upg_app_data / "presence").mkdir(parents=True)
    upg_trust = upg_ad_home / "manna" / "host-runtimes.json"
    upg_trust.parent.mkdir(parents=True)
    upg_req = 'identifier "fixture.holy.agy"'
    upg_trust.write_text(json.dumps({"antigravity": {"code_requirement": upg_req, "app_data_dir": str(upg_app_data)}}, indent=2) + "\n", encoding="utf-8")
    upg_trust.chmod(0o600)

    upg_bin = work / "upgraded-bin"
    upg_bin.mkdir()
    c_src = work / "upgradable_agy.c"
    c_src.write_text(UPGRADABLE_HOST_C, encoding="utf-8")
    live_agy = upg_bin / "agy"
    old_agy = upg_bin / "agy.1795550000000000000.old"
    subprocess.run(["/usr/bin/cc", "-O2", str(c_src), "-o", str(live_agy)], check=True)
    subprocess.run(["/usr/bin/codesign", "-s", "-", "-i", "fixture.holy.agy", "-f", str(live_agy)], check=True, capture_output=True)

    upg_conv = str(uuid.uuid4())
    upg_sub = str(uuid.uuid4())
    upg_lock = upg_app_data / "presence" / f"{upg_conv}.lock"
    upg_lock.touch()

    upgraded_host = CustomPaneHost(
        work,
        tmux,
        "upgraded",
        f'env PANE_REQUESTS="{{requests}}" PANE_ANSWERS="{{answers}}" "{live_agy}" "{upg_lock}" "{{python}}" "{{script}}"',
    )
    # Simulate an in-place `agy` upgrade while the session remains open in its tmux pane:
    # rename running binary to `agy.<ns>.old`, install fresh signed `agy`, and unlink `.old`.
    os.rename(live_agy, old_agy)
    subprocess.run(["/usr/bin/cc", "-O2", "-DUPGRADED_BUILD=1", str(c_src), "-o", str(live_agy)], check=True)
    subprocess.run(["/usr/bin/codesign", "-s", "-", "-i", "fixture.holy.agy", "-f", str(live_agy)], check=True, capture_output=True)
    os.unlink(old_agy)

    upg_env = {"AGENT_DO_HOME": str(upg_ad_home)}
    scripts_before_upg = len(recorded(recorder_log))
    upgraded_host.hook("PreInvocation", payload(upg_conv, cwd, "PreInvocation", lastUserInput="work in pre-upgrade pane", invocationNum=0, modelName="Gemini-Pre-Upgrade"),
                       cwd=cwd, env=upg_env)
    require(last_trace().get("bind_state") == "not-genuine" and "holds presence lock beside verified" in str(last_trace().get("holy_fallback", "")),
            f"pre-upgrade agy authorized for Holy fallback while Manna stayed unbound: {last_trace()}")
    require(len(recorded(recorder_log)) == scripts_before_upg, "pre-upgrade agy ran zero agent-do scripts")
    require(tmux.option(upgraded_host.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{upg_conv}|user-prompt"
            and tmux.option(upgraded_host.pane, "@holy_model_label") == "Gemini-Pre-Upgrade",
            f"pre-upgrade agy updated Holy state and model: {tmux.option(upgraded_host.pane, '@holy_agent_state_v1')!r}")

    calls_after_upg_prompt = len(helper_calls())
    upgraded_host.hook("PreInvocation", payload(upg_conv, cwd, "PreInvocation", lastUserInput="work in pre-upgrade pane", invocationNum=1), cwd=cwd, env=upg_env)
    require(len(helper_calls()) == calls_after_upg_prompt, "pre-upgrade PreInvocation deduped internal step invocationNum=1")

    upgraded_host.hook("PostToolUse", payload(upg_conv, cwd, "PostToolUse", toolCall={"name": "schedule", "args": {"DurationSeconds": 45}}, stepIdx=1, error=""),
                       cwd=cwd, env=upg_env)
    require(tmux.option(upgraded_host.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{upg_conv}|tool-complete"
            and re.fullmatch(r"v1\|gemini\|watching\|[0-9]+\|loop-wakeup", tmux.option(upgraded_host.pane, "@holy_watcher_v1")) is not None,
            "pre-upgrade PostToolUse updated state and watcher")

    upgraded_host.hook("Stop", payload(upg_conv, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False),
                       cwd=cwd, env=upg_env)
    require(tmux.option(upgraded_host.pane, "@holy_agent_state_v1") == f"v1|gemini|finished|0|0|{upg_conv}|turn-finished",
            "pre-upgrade Stop updated state to finished")

    # Subagent on the pre-upgrade agy process flips it to conflict (with pending.state == "not-genuine"):
    # subagent writes nothing, and the pre-upgrade root conversation STILL updates its pane!
    calls_before_upg_sub = len(helper_calls())
    upgraded_host.hook("SessionStart", payload(upg_sub, cwd, "SessionStart"), cwd=cwd, env=upg_env)
    upgraded_host.hook("Stop", payload(upg_sub, cwd, "Stop", terminationReason="NO_TOOL_CALL", error="", fullyIdle=True, executionNum=0, continuationActive=False),
                       cwd=cwd, env=upg_env)
    require(last_trace().get("bind_state") == "not-genuine" and len(helper_calls()) == calls_before_upg_sub
            and tmux.option(upgraded_host.pane, "@holy_agent_state_v1") == f"v1|gemini|finished|0|0|{upg_conv}|turn-finished",
            "subagent on pre-upgrade agy wrote nothing")

    upgraded_host.hook("PreInvocation", payload(upg_conv, cwd, "PreInvocation", lastUserInput="second turn after subagent", invocationNum=0), cwd=cwd, env=upg_env)
    require(tmux.option(upgraded_host.pane, "@holy_agent_state_v1") == f"v1|gemini|working|0|0|{upg_conv}|user-prompt",
            "pre-upgrade root conversation still updates Holy pane after subagent conflict")
    upgraded_host.hook("Stop", payload(upg_conv, cwd, "Stop", terminationReason="ERROR", error="boom", fullyIdle=True, executionNum=0, continuationActive=False),
                       cwd=cwd, env=upg_env)
    require(tmux.option(upgraded_host.pane, "@holy_agent_state_v1") == f"v1|gemini|failed|0|0|{upg_conv}|turn-failed",
            "pre-upgrade Stop on error updated Holy pane to failed")
    upgraded_host.end()
    print("  ok: Holy's verified pane keeps updating for a bound root conversation after subagent conflict and for a pre-upgrade agy holding its presence lock, "
          "while the root retains identity/scripts and subagents, impostor shells and inherited panes write nothing")

BRIDGE_LIKE = r'''#!/usr/bin/env python3
"""A stand-in for a bridge that speaks for the session a second time."""
import os, subprocess, sys
from pathlib import Path
HOME = Path.home()
HOLY_STATE_HOOK = HOME / "Library" / "Application Support" / "Holy Ghostty" / "agent-state-hook.sh"
CLAUDE_HOOKS_DIR = HOME / ".claude" / "hooks"
env = dict(os.environ)
env["CLAUDE_SESSION_ID"] = "the conversation"
pulse = "agent-do-pulse-record.sh"
snapshot = CLAUDE_HOOKS_DIR / "auto-snapshot.sh"
lint = CLAUDE_HOOKS_DIR / "post-edit.sh"
print("{}")
'''


def test_readiness_names_a_second_voice(root: Path) -> None:
    config = root / "gemini" / "config"
    (config / "hooks").mkdir(parents=True)
    target = config / "hooks.json"
    bridge = config / "hooks" / "gemini-hook-bridge.py"
    bridge.write_text(BRIDGE_LIKE, encoding="utf-8")
    installed = root / "installed" / "agent-do-antigravity-hook.py"
    installed.parent.mkdir()
    installed.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    legacy = {"SessionStart": [{"type": "command", "command": f"/usr/bin/python3 {bridge} SessionStart", "timeout": 15}],
              "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": f"/usr/bin/python3 {bridge} PreToolUse"}]}]}
    unrelated = {"my-linter-hook": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./scripts/lint.sh", "timeout": 10}]}]}}
    target.write_text(json.dumps({"holy-and-agent-do": legacy, **unrelated}, indent=2) + "\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(root / "readiness-home"), "PATH": "/usr/bin:/bin"}

    def register(mode: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(REGISTER), mode, *args], text=True, capture_output=True, check=False, env=env)

    def kinds(proc: subprocess.CompletedProcess) -> list[str]:
        return [line.split("|", 1)[0] for line in proc.stdout.splitlines() if line.strip()]

    def status(*extra: str) -> dict:
        proc = register("status", "--command", str(installed), "--hooks-json", str(target), "--json", *extra)
        require(proc.returncode == 0, f"status answers: {proc.stderr}")
        return json.loads(proc.stdout)

    register("apply", "--command", str(installed), "--hooks-json", str(target))
    report = status()
    require(report["contract"] == "antigravity-hooks-status/1" and report["registered"] is True and report["ready"] is False, f"registered, and not ready beside a second voice: {report}")
    others = report["others"]
    require([item["entry"] for item in others] == ["holy-and-agent-do"], f"the bridge is named and the unrelated hook is not: {[item['entry'] for item in others]}")
    found = others[0]
    require(found["kind"] == "conflict" and found["legacy_bridge"] is True and found["enabled"] is True, f"as an enabled legacy conflict: {found}")
    require(any("CLAUDE_SESSION_ID" in reason for reason in found["reasons"]) and any("agent-do's own hooks" in reason for reason in found["reasons"])
            and any("Holy's pane state" in reason for reason in found["reasons"]), f"with what it does: {found['reasons']}")
    require("auto-snapshot.sh" in found["also_ran"] and "post-edit.sh" in found["also_ran"], f"and the personal hooks it also ran: {found['also_ran']}")
    lines = register("status", "--command", str(installed), "--hooks-json", str(target))
    require(kinds(lines)[-3:] == ["REGISTERED", "CONFLICT", "NOTREADY"] or {"REGISTERED", "CONFLICT", "NOTREADY"} <= set(kinds(lines)), f"the line form says the same: {lines.stdout}")

    # A project that registers this same hook again.
    project = root / "project-with-hooks"
    (project / ".agents").mkdir(parents=True)
    (project / ".agents" / "hooks.json").write_text(json.dumps({"agent-do": {"SessionStart": [{"type": "command", "command": f"{installed} SessionStart"}]}}), encoding="utf-8")
    report = status("--project", str(project))
    require(any(item["kind"] == "duplicate" and item["file"].endswith(".agents/hooks.json") for item in report["others"]), f"a second registration of this hook in the project is a duplicate: {report['others']}")

    # The migration: switch the bridge off, and nothing else.
    before = json.loads(target.read_text(encoding="utf-8"))
    proc = register("retire-legacy", "--hooks-json", str(target))
    require(proc.returncode == 0 and "RETIRED" in kinds(proc) and "WROTE" in kinds(proc) and "BACKUP" in kinds(proc), f"retire-legacy switches it off and backs the file up first: {proc.stdout}{proc.stderr}")
    require(any(line.startswith("NOTCARRIED|holy-and-agent-do|auto-snapshot.sh") for line in proc.stdout.splitlines()), f"and says which personal hooks it does not take over: {proc.stdout}")
    after = json.loads(target.read_text(encoding="utf-8"))
    require(after["holy-and-agent-do"] == {"enabled": False, **legacy}, f"the bridge's entry is kept whole and switched off: {after['holy-and-agent-do']}")
    require(after["my-linter-hook"] == before["my-linter-hook"] and after["agent-do"] == before["agent-do"], "every other entry is exactly as it was")
    require(bridge.read_text(encoding="utf-8") == BRIDGE_LIKE, "and its script is untouched")
    plain = root / "project-without-hooks"
    plain.mkdir()
    report = status("--project", str(plain))
    require(report["ready"] is False and report["registration"]["ok"] is True and [item["entry"] for item in report["unverified"]] == ["my-linter-hook"],
            f"the bridge retired, the registration is in order; the unrelated hook's script is not there to read, so no session is called ready yet: {report}")
    (config / "scripts").mkdir()
    (config / "scripts" / "lint.sh").write_text("#!/bin/sh\necho linted\n", encoding="utf-8")
    report = status("--project", str(plain))
    require(report["ready"] is True and [(item["entry"], item["enabled"]) for item in report["others"]] == [("holy-and-agent-do", False)], f"ready, with the bridge reported as retired: {report}")
    report = status()
    require(report["ready"] is False and report["registration"]["ok"] is True, f"with no project named the registration is in order and no session is called ready: {report}")
    again = register("retire-legacy", "--hooks-json", str(target))
    require("NOCHANGE" in kinds(again) and "WROTE" not in kinds(again), f"a second run changes nothing: {again.stdout}")

    # Nothing to retire: nothing written.
    clean = config / "clean.json"
    clean.write_text(json.dumps(unrelated), encoding="utf-8")
    proc = register("retire-legacy", "--hooks-json", str(clean))
    require(kinds(proc) == ["NOCHANGE"] and json.loads(clean.read_text(encoding="utf-8")) == unrelated, f"a file with no bridge is left alone: {proc.stdout}")
    print("  ok: status names a bridge that speaks for the session a second time, with what it does and the personal hooks it also ran, and calls the session not ready; "
          "a second registration in the project is a duplicate; retire-legacy switches the bridge off, keeps everything else byte for byte, and is idempotent")


def test_readiness_says_only_what_it_read(root: Path) -> None:
    """status calls a session ready on what it read, never on what it could not.

    The 2026-11-21 source review (R1) got `ready: true` beside a project hooks
    file that was not JSON, one that was an array, a legacy entry whose command
    named the session inline, and a legacy entry whose script was not there.
    Each of those is here, with what the review asked to stay true: a clean
    file is ready, an unrelated entry is not called a second voice, and the
    migration still touches one entry and is idempotent.
    """
    work = root / "readiness-read"
    config = work / "config"
    config.mkdir(parents=True)
    target = config / "hooks.json"
    installed = work / "installed" / "agent-do-antigravity-hook.py"
    installed.parent.mkdir()
    installed.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    project = work / "project"
    (project / ".agents").mkdir(parents=True)
    local = project / ".agents" / "hooks.json"
    env = {**os.environ, "HOME": str(work / "home"), "PATH": "/usr/bin:/bin"}

    def register(mode: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(REGISTER), mode, *args], text=True, capture_output=True, check=False, env=env)

    def status(hooks_json: Path = target) -> dict:
        proc = register("status", "--command", str(installed), "--hooks-json", str(hooks_json), "--project", str(project), "--json")
        require(proc.returncode == 0, f"status answers: {proc.stderr}")
        return json.loads(proc.stdout)

    def lines() -> list[tuple[str, str]]:
        proc = register("status", "--command", str(installed), "--hooks-json", str(target), "--project", str(project))
        require(proc.returncode == 0, f"status answers in lines: {proc.stderr}")
        return [tuple(line.split("|", 1)) for line in proc.stdout.splitlines() if line.strip()]

    def facts(report: dict, kind: str) -> list[str]:
        return [fact["detail"] for fact in report["facts"] if fact["kind"] == kind]

    def entry(command: str, **more) -> dict:
        return {"SessionStart": [{"type": "command", "command": command}], **more}

    register("apply", "--command", str(installed), "--hooks-json", str(target))

    # The control: an empty project file was read, and the session is ready.
    local.write_text("{}", encoding="utf-8")
    report = status()
    require(report["ready"] is True and report["registered"] is True, f"a clean chain is ready: {report}")
    require(report["inspected"] == [str(target), str(local)] and report["uninspected"] == [] and report["unverified"] == [] and report["others"] == [],
            f"and status says which files it read: {report}")
    require(len(facts(report, "READY")) == 1 and str(target) in facts(report, "READY")[0] and str(local) in facts(report, "READY")[0], f"in the line a person reads too: {facts(report, 'READY')}")

    # A hooks file that cannot be inspected establishes nothing.
    def not_inspected(label: str, expect: str) -> None:
        report = status()
        require(report["ready"] is False and report["registered"] is True, f"{label}: registered, and not ready: {report}")
        require(len(report["uninspected"]) == 1 and report["uninspected"][0]["file"] == str(local) and expect in report["uninspected"][0]["reason"],
                f"{label}: the file is named with the reason, expected {expect!r}: {report['uninspected']}")
        require(report["inspected"] == [str(target)], f"{label}: and is not counted among the files read: {report['inspected']}")
        require(any(detail.startswith(f"{local}: ") and expect in detail for detail in facts(report, "INVALID")), f"{label}: an INVALID fact names it: {report['facts']}")
        require(any(str(local) in detail and expect in detail for detail in facts(report, "NOTREADY")) and not facts(report, "READY"), f"{label}: and NOTREADY says so: {report['facts']}")
        require({"INVALID", "NOTREADY"} <= {kind for kind, _detail in lines()}, f"{label}: the line form says the same: {lines()}")

    local.write_text("{ invalid", encoding="utf-8")
    not_inspected("a project hooks file that is not JSON", "is not valid JSON")
    local.write_text("[]", encoding="utf-8")
    not_inspected("one that is an array", "is not a JSON object")
    local.write_text('"hooks"', encoding="utf-8")
    not_inspected("one that is a string", "is not a JSON object")
    if os.geteuid() != 0:
        local.write_text("{}", encoding="utf-8")
        local.chmod(0)
        not_inspected("one that cannot be read", "could not be read")
        local.chmod(0o644)
    local.unlink()
    local.mkdir()
    not_inspected("a directory where the file should be", "is not a regular file")
    local.rmdir()
    local.symlink_to(work / "nowhere.json")
    not_inspected("a link to nothing", "is not a regular file")
    local.unlink()
    broken = config / "broken.json"
    broken.write_text("{ invalid", encoding="utf-8")
    local.write_text("{}", encoding="utf-8")
    report = status(broken)
    require(report["ready"] is False and report["registered"] is False and [item["file"] for item in report["uninspected"]] == [str(broken)] and len(facts(report, "INVALID")) == 1,
            f"the global file that is not JSON is not ready either, and is reported once: {report}")

    # A second voice, wherever it can be read: the command's own text, and every script the command names.
    def conflict(label: str, body: dict, name: str, expect: str, *, legacy: bool) -> None:
        local.write_text(json.dumps(body), encoding="utf-8")
        report = status()
        found = [item for item in report["others"] if item["entry"] == name]
        require(report["ready"] is False and len(found) == 1, f"{label}: not ready, and the entry is named: {report}")
        require(found[0]["kind"] == "conflict" and found[0]["file"] == str(local) and found[0]["enabled"] is True and found[0]["legacy_bridge"] is legacy,
                f"{label}: as an enabled conflict in the project's file: {found[0]}")
        require(any(expect in reason for reason in found[0]["reasons"]), f"{label}: with the reason, expected {expect!r}: {found[0]['reasons']}")
        require(any(kind == "CONFLICT" and detail.startswith(f"{name}|{local}|") and expect in detail for kind, detail in lines()), f"{label}: the line form names entry, file and reason: {lines()}")
        require(any(name in detail for detail in facts(report, "NOTREADY")), f"{label}: NOTREADY names it: {report['facts']}")

    missing = work / "missing" / "gemini-hook-bridge.py"
    scripts = work / "bin"
    scripts.mkdir()
    quiet = scripts / "format.sh"
    quiet.write_text("#!/bin/sh\necho formatted\n", encoding="utf-8")
    writer = scripts / "state-writer"
    writer.write_text("#!/bin/sh\ntmux set-option -p @holy_agent_state_v1 somebody\n", encoding="utf-8")
    (project / "scripts").mkdir()
    (project / "scripts" / "voice.sh").write_text('export CLAUDE_SESSION_ID="$1"\n', encoding="utf-8")
    conflict("the legacy entry naming the session in its command", {"holy-and-agent-do": entry("CLAUDE_SESSION_ID=fixture agent-do coord touch")}, "holy-and-agent-do", "CLAUDE_SESSION_ID", legacy=True)
    conflict("any entry naming the session to coord in its command", {"mine": entry("env AGENT_DO_COORD_SESSION=fixture agent-do coord touch")}, "mine", "AGENT_DO_COORD_SESSION", legacy=False)
    conflict("a command that writes Holy's pane state itself", {"mine": entry("tmux set-option -p @holy_model_label mine")}, "mine", "Holy's pane state", legacy=False)
    conflict("the legacy entry whose script is not there", {"holy-and-agent-do": entry(str(missing))}, "holy-and-agent-do", str(missing), legacy=True)
    conflict("the legacy script under another entry's name, not there", {"renamed": entry(f"/usr/bin/python3 {missing} SessionStart")}, "renamed", str(missing), legacy=True)
    conflict("the legacy entry running a program that is not a script", {"holy-and-agent-do": entry("/bin/echo hello")}, "holy-and-agent-do", "/bin/echo", legacy=True)
    conflict("a script run by its path, with no extension", {"mine": entry(str(writer))}, "mine", "Holy's pane state", legacy=False)
    conflict("a script named relative to the project", {"mine": entry("./scripts/voice.sh")}, "mine", "CLAUDE_SESSION_ID", legacy=False)
    conflict("the second script a command names", {"mine": entry(f"{quiet} {project / 'scripts' / 'voice.sh'}")}, "mine", "CLAUDE_SESSION_ID", legacy=False)

    # Not established is said, and is neither a second voice nor a clean bill.
    local.write_text(json.dumps({
        "reads-clean": entry(str(quiet)),
        "script-gone": entry(str(work / "gone" / "lint.sh")),
        "a-program": entry("/bin/echo done"),
        "bare-word": entry("some-formatter --fix"),
        "not-an-object": "a string",
        "no-command": {"SessionStart": [{"type": "prompt", "prompt": "hello"}]},
        "switched-off": {"enabled": False, **entry(str(work / "gone" / "other.sh"))},
    }), encoding="utf-8")
    report = status()
    require(report["others"] == [] and report["registration"]["ok"] is True and len(facts(report, "REGISTRATION_OK")) == 1,
            f"unrelated entries are not a second voice, and the registration is in order: {report}")
    require(report["ready"] is False and report["effective_chain"]["covered"] is False, f"and a session beside an entry nobody could read is not called ready: {report}")
    unverified = {item["entry"]: item for item in report["unverified"]}
    require(sorted(unverified) == ["a-program", "bare-word", "no-command", "not-an-object", "script-gone"],
            f"each entry whose behaviour was not established is named; one that was read and one switched off are not: {sorted(unverified)}")
    require(all(item["kind"] == "unverified" and item["file"] == str(local) and item["reasons"] for item in unverified.values()), f"each with its file and what was not established: {unverified}")
    require(str(work / "gone" / "lint.sh") in unverified["script-gone"]["reasons"][0] and "/bin/echo" in unverified["a-program"]["reasons"][0] and "some-formatter" in unverified["bare-word"]["reasons"][0],
            f"in words that name the script or program: {unverified}")
    held = facts(report, "NOTREADY")
    require(not facts(report, "READY") and len(held) == 1 and "was not established" in held[0] and all(name in held[0] for name in unverified), f"NOTREADY names each of them: {held}")
    require(sorted(gap["source"].split(" in ", 1)[0] for gap in report["effective_chain"]["gaps"]) == sorted(unverified), f"and each is a gap in the chain: {report['effective_chain']['gaps']}")
    require(sorted(detail.split("|", 1)[0] for kind, detail in lines() if kind == "UNVERIFIED") == sorted(unverified), f"and the line form has an UNVERIFIED line for each: {lines()}")

    # The bridge switched off is retired, whether or not its script is still there.
    local.write_text(json.dumps({"holy-and-agent-do": {"enabled": False, **entry(str(missing))}}), encoding="utf-8")
    report = status()
    require(report["ready"] is True and [(item["entry"], item["enabled"], item["kind"]) for item in report["others"]] == [("holy-and-agent-do", False, "conflict")] and report["unverified"] == [],
            f"a switched-off bridge is reported as retired and does not hold the session back: {report}")

    # The migration finds the bridge without its script, touches that entry alone, and is idempotent.
    gone = config / "legacy-gone.json"
    bridge = entry(f"/usr/bin/python3 {missing} SessionStart")
    linter = {"my-linter-hook": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./scripts/lint.sh", "timeout": 10}]}]}}
    gone.write_text(json.dumps({"holy-and-agent-do": bridge, **linter}, indent=2) + "\n", encoding="utf-8")
    proc = register("retire-legacy", "--hooks-json", str(gone))
    said = [line.split("|", 1)[0] for line in proc.stdout.splitlines() if line.strip()]
    require(proc.returncode == 0 and {"RETIRED", "WAS", "BACKUP", "WROTE"} <= set(said), f"retire-legacy switches off a bridge whose script is gone: {proc.stdout}{proc.stderr}")
    after = json.loads(gone.read_text(encoding="utf-8"))
    require(after == {"holy-and-agent-do": {"enabled": False, **bridge}, **linter} and list(after) == ["holy-and-agent-do", "my-linter-hook"], f"the bridge is kept whole and switched off, and the unrelated entry is exactly as it was: {after}")
    again = register("retire-legacy", "--hooks-json", str(gone))
    require("NOCHANGE" in again.stdout and "WROTE" not in again.stdout and json.loads(gone.read_text(encoding="utf-8")) == after, f"a second run changes nothing: {again.stdout}")
    unreadable = broken.read_bytes()
    refused = register("retire-legacy", "--hooks-json", str(broken))
    refusal_code = 3
    require(refused.returncode == refusal_code and broken.read_bytes() == unreadable, f"and a file that is not JSON is refused untouched: {refused.returncode} {refused.stdout}{refused.stderr}")
    print("  ok: status is ready only on files it read: a project hooks file that is not JSON, not an object, unreadable, a directory or a dangling link is named and the session is not ready; "
          "a second voice is found in a command's own text, in every script it names and in a script run by path, and the legacy bridge is one even when its script is gone; "
          "an entry whose behaviour was not established is named UNVERIFIED, is not called a conflict, and holds the session not ready while the registration is in order; "
          "retire-legacy still touches one entry and is idempotent")


def test_readiness_covers_every_documented_source(root: Path) -> None:
    """Ready is a conclusion about every place a hook can load from, and says so.

    The 2026-11-22 re-review got `ready: true` with an enabled legacy entry in
    `.agent/hooks.json`, `_agents/hooks.json` and `_agent/hooks.json`, and
    beside an enabled entry whose behaviour was not established: status read
    two files and reported nothing about the rest. Here each documented source
    is a case, clean and not: the four directory names, in the project and in
    every directory above it; a plugin's hooks, global, built in and in the
    workspace; and what is not followed (`plugins.json`, a hooks file deeper
    in a plugin, a plugin `config.json` names that is nowhere read).

    The walk goes to the top of the filesystem, so a hooks source in a
    directory above this test's own would show here, and would be a true
    statement about that machine.
    """
    work = root / "readiness-chain"
    config = work / "home" / ".gemini" / "config"
    builtin = work / "home" / ".gemini" / "antigravity-cli" / "builtin" / "plugins"
    (builtin / "swarm").mkdir(parents=True)
    (builtin / "swarm" / "plugin.json").write_text('{"name": "swarm"}', encoding="utf-8")
    config.mkdir(parents=True)
    target = config / "hooks.json"
    installed = work / "installed" / "agent-do-antigravity-hook.py"
    installed.parent.mkdir()
    installed.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    repo = work / "repo"
    (repo / ".git").mkdir(parents=True)
    project = repo / "pkg" / "app"
    project.mkdir(parents=True)
    env = {**os.environ, "HOME": str(work / "home"), "PATH": "/usr/bin:/bin"}

    def register(mode: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(REGISTER), mode, *args], text=True, capture_output=True, check=False, env=env)

    def status(*extra: str, where: Path | None = project) -> dict:
        named = ["--project", str(where)] if where is not None else []
        proc = register("status", "--command", str(installed), "--hooks-json", str(target), *named, "--json", *extra)
        require(proc.returncode == 0, f"status answers: {proc.stderr}")
        return json.loads(proc.stdout)

    def lines(where: Path | None = project) -> list[tuple[str, str]]:
        named = ["--project", str(where)] if where is not None else []
        proc = register("status", "--command", str(installed), "--hooks-json", str(target), *named)
        require(proc.returncode == 0, f"status answers in lines: {proc.stderr}")
        return [tuple(line.split("|", 1)) for line in proc.stdout.splitlines() if line.strip()]

    def facts(report: dict, kind: str) -> list[str]:
        return [fact["detail"] for fact in report["facts"] if fact["kind"] == kind]

    def tree() -> dict[str, bytes | str]:
        seen: dict[str, bytes | str] = {}
        for directory, names, files in os.walk(work):
            for name in names:
                seen[os.path.join(directory, name)] = "directory"
            for name in files:
                path = Path(directory) / name
                seen[str(path)] = os.readlink(path) if path.is_symlink() else path.read_bytes()
        return seen

    def entry(command: str, **more) -> dict:
        return {"SessionStart": [{"type": "command", "command": command}], **more}

    missing = work / "missing" / "gemini-hook-bridge.py"
    legacy = {"holy-and-agent-do": entry(f"/usr/bin/python3 {missing} SessionStart")}
    register("apply", "--command", str(installed), "--hooks-json", str(target))

    # The control: every documented source read or absent, and the result says which.
    report = status()
    chain = report["effective_chain"]
    require(report["ready"] is True and report["registration"]["ok"] is True and chain["covered"] is True and chain["gaps"] == [], f"a clean, fully covered chain is ready: {report}")
    require(chain["sources"] == [{"path": str(target), "kind": "global", "state": "inspected"}] and chain["project"] == str(project), f"with what was found, for the project named: {chain}")
    require(chain["basis"] and len(chain["outside_this_reading"]) == 2 and any("/hooks" in item for item in chain["outside_this_reading"]),
            f"and with what the reading rests on and what no reading of the disk covers: {chain}")
    said = [kind for kind, _detail in lines()]
    require(said[-2:] == ["REGISTRATION_OK", "READY"] and "NOTREADY" not in said, f"the line form gives both answers: {said}")

    # Readiness is a session's. With no project the registration is in order and nothing is called ready.
    report = status(where=None)
    require(report["ready"] is False and report["registration"]["ok"] is True and report["effective_chain"]["covered"] is False and report["effective_chain"]["project"] is None,
            f"no project: not ready, the registration in order: {report}")
    require([gap["source"] for gap in report["effective_chain"]["gaps"]] == ["the workspace"], f"and the one gap is the workspace that was not read: {report['effective_chain']['gaps']}")
    said = [kind for kind, _detail in lines(where=None)]
    require(said[-2:] == ["REGISTRATION_OK", "NOPROJECT"] and not {"READY", "NOTREADY", "UNCOVERED"} & set(said), f"the line form says the question was not asked, and warns of nothing: {said}")

    # Each directory name, in the project and in every directory above it.
    before = tree()
    places = {"the project": project, "a directory above it": repo / "pkg", "the repository root": repo, "above the repository root": work}
    for where, directory in places.items():
        for name in (".agents", ".agent", "_agents", "_agent"):
            label = f"{name} in {where}"
            custom = directory / name
            custom.mkdir()
            local = custom / "hooks.json"
            local.write_text(json.dumps(legacy), encoding="utf-8")
            report = status()
            found = [item for item in report["others"] if item["file"] == str(local)]
            require(report["ready"] is False and report["registration"]["ok"] is False and len(found) == 1 and found[0]["kind"] == "conflict" and found[0]["enabled"] is True,
                    f"{label}: an enabled legacy entry there is a conflict, and the session is not ready: {report}")
            source = [item for item in report["effective_chain"]["sources"] if item["path"] == str(local)]
            require(len(source) == 1 and source[0]["kind"] == "workspace" and source[0]["state"] == "inspected" and source[0]["beyond_repository_root"] is (directory == work),
                    f"{label}: the file is among the sources, with which side of the repository root it is on: {source}")
            require(any(kind == "CONFLICT" and str(local) in detail for kind, detail in lines()), f"{label}: the line form names the file: {lines()}")
            local.write_text(json.dumps({"mine": {"enabled": False, **entry("/bin/echo off")}}), encoding="utf-8")
            report = status()
            require(report["ready"] is True and str(local) in report["inspected"], f"{label}: a clean file there is read, and the session is ready: {report}")
            local.write_text("{ invalid", encoding="utf-8")
            report = status()
            require(report["ready"] is False and [item["file"] for item in report["uninspected"]] == [str(local)], f"{label}: one that is not JSON is not ready: {report}")
            local.unlink()
            custom.rmdir()
    require(tree() == before, "status wrote nothing while reading all of that")

    # A project reached through a link: the chain it resolves to is read, once.
    (repo / ".agents").mkdir()
    shared = repo / ".agents" / "hooks.json"
    shared.write_text(json.dumps(legacy), encoding="utf-8")
    link = work / "a-link"
    link.symlink_to(project)
    report = status(where=link)
    require(report["ready"] is False and [item["file"] for item in report["others"]] == [str(shared)], f"a conflict above a linked project, on the chain it resolves to, is found: {report['others']}")
    shared.unlink()
    (project / ".agents").mkdir()
    own = project / ".agents" / "hooks.json"
    own.write_text(json.dumps(legacy), encoding="utf-8")
    report = status(where=link)
    require(report["ready"] is False and [item["file"] for item in report["others"]] == [str(link / ".agents" / "hooks.json")] and len(report["effective_chain"]["sources"]) == 2,
            f"and a directory reached both as written and as resolved is read once: {report['others']} {report['effective_chain']['sources']}")
    own.unlink()
    (project / ".agents").rmdir()
    link.unlink()

    # An enabled entry whose behaviour was not established: the registration stands, the gate does not.
    shared.write_text(json.dumps({"external-hook": entry("/usr/bin/true")}), encoding="utf-8")
    report = status()
    require(report["ready"] is False and report["registration"]["ok"] is True and [item["entry"] for item in report["unverified"]] == ["external-hook"],
            f"an unresolved enabled entry does not pass the gate, and is not called a second voice: {report}")
    require(any("external-hook" in gap["source"] and "was not established" in gap["reason"] for gap in report["effective_chain"]["gaps"]), f"it is a gap, named: {report['effective_chain']['gaps']}")
    said = lines()
    require([kind for kind, _detail in said][-2:] == ["REGISTRATION_OK", "NOTREADY"] and "external-hook" in said[-1][1], f"the line form keeps the two answers apart: {said}")
    shared.write_text(json.dumps({"external-hook": {"enabled": False, **entry("/usr/bin/true")}}), encoding="utf-8")
    require(status()["ready"] is True, "switched off, it holds nothing back")
    if os.geteuid() != 0:
        (repo / ".agents").chmod(0)
        report = status()
        (repo / ".agents").chmod(0o755)
        require(report["ready"] is False and any(str(shared) in gap["source"] and "could not be examined" in gap["reason"] for gap in report["effective_chain"]["gaps"]),
                f"a customization directory that cannot be entered is a gap, not an empty one: {report['effective_chain']['gaps']}")
    shared.unlink()

    # A plugin carries hooks at its root: global, built in, and in the workspace.
    def plugin_case(label: str, folder: Path, *extra: str) -> None:
        plugin = folder / "kit"
        (plugin / "hooks").mkdir(parents=True)
        (plugin / "plugin.json").write_text('{"name": "kit"}', encoding="utf-8")
        (plugin / "hooks" / "voice.sh").write_text('export CLAUDE_SESSION_ID="$1"\n', encoding="utf-8")
        (plugin / "hooks" / "quiet.sh").write_text("echo checked\n", encoding="utf-8")
        hooks = plugin / "hooks.json"
        hooks.write_text(json.dumps({"kit-check": entry("./hooks/quiet.sh")}), encoding="utf-8")
        report = status(*extra)
        source = [item for item in report["effective_chain"]["sources"] if item["path"] == str(hooks)]
        require(report["ready"] is True and source == [{"path": str(hooks), "kind": "plugin", "state": "inspected"}], f"{label}: a plugin's hooks file is read, and a clean one leaves the session ready: {report}")
        hooks.write_text(json.dumps({"kit-voice": entry("./hooks/voice.sh")}), encoding="utf-8")
        report = status(*extra)
        require(report["ready"] is False and [(item["entry"], item["kind"], item["file"]) for item in report["others"]] == [("kit-voice", "conflict", str(hooks))],
                f"{label}: a plugin hook that names the session, by a script relative to the plugin, is a conflict: {report}")
        hooks.unlink()
        # Deeper in the plugin is not where the documentation says hooks load from. That is not a clean bill.
        deeper = plugin / "hooks" / "hooks.json"
        deeper.write_text(json.dumps(legacy), encoding="utf-8")
        report = status(*extra)
        require(report["ready"] is False and report["registration"]["ok"] is True and any(gap["source"] == str(deeper) and "not established" in gap["reason"] for gap in report["effective_chain"]["gaps"]),
                f"{label}: a hooks file deeper in a plugin is a gap: {report}")
        require(any(kind == "UNCOVERED" and detail.startswith(f"{deeper}|") for kind, detail in lines()), f"{label}: with an UNCOVERED line: {lines()}")
        deeper.unlink()
        for path in sorted(plugin.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        plugin.rmdir()
        require(status(*extra)["ready"] is True, f"{label}: and without the plugin the session is ready again")

    plugin_case("a plugin of the global configuration", config / "plugins")
    plugin_case("a built-in plugin", builtin)
    (repo / ".agents" / "plugins").mkdir()
    plugin_case("a plugin of the workspace", repo / ".agents" / "plugins")
    elsewhere = work / "other-state"
    (elsewhere / "builtin" / "plugins" / "kit").mkdir(parents=True)
    (elsewhere / "builtin" / "plugins" / "kit" / "hooks.json").write_text(json.dumps(legacy), encoding="utf-8")
    report = status("--app-data-dir", str(elsewhere))
    require(report["ready"] is False and [item["file"] for item in report["others"]] == [str(elsewhere / "builtin" / "plugins" / "kit" / "hooks.json")],
            f"the CLI's state directory can be named, and its built-in plugins are read from there: {report['others']}")

    # Plugins kept elsewhere are declared, and the declaration is not followed.
    for label, declared in (("the global configuration", config / "plugins.json"), ("a workspace directory", repo / ".agents" / "plugins.json")):
        declared.write_text(json.dumps({"entries": [{"path": "/somewhere/else"}]}), encoding="utf-8")
        report = status()
        require(report["ready"] is False and report["registration"]["ok"] is True and [gap["source"] for gap in report["effective_chain"]["gaps"]] == [str(declared)],
                f"plugins.json in {label} is a gap: {report}")
        require(any(kind == "UNCOVERED" and detail.startswith(f"{declared}|") for kind, detail in lines()), f"plugins.json in {label}: with an UNCOVERED line: {lines()}")
        declared.unlink()

    # The user's own switches name plugins by directory. One that is nowhere read is somewhere this does not look.
    switches = config / "config.json"
    switches.write_text(json.dumps({"plugins": {"swarm": {"enabled": True}}, "userSettings": {"kept": "b62013-confidential-config-value-7c8e3a"}}), encoding="utf-8")
    report = status()
    require(report["ready"] is True, f"a plugin the switches name that is in a folder read here is covered: {report}")
    require("b62013-confidential-config-value-7c8e3a" not in json.dumps(report), "and nothing else in that file is repeated")
    switches.write_text(json.dumps({"plugins": {"swarm": {"enabled": True}, "team-kit": {"enabled": True}}}), encoding="utf-8")
    report = status()
    require(report["ready"] is False and [gap["source"] for gap in report["effective_chain"]["gaps"]] == ["plugin team-kit"], f"one that is in no folder read here is a gap: {report}")
    for label, content in (("not JSON", "{ invalid"), ("without the plugin map the documentation describes", json.dumps({"plugins": ["swarm"]}))):
        switches.write_text(content, encoding="utf-8")
        report = status()
        require(report["ready"] is False and [gap["source"] for gap in report["effective_chain"]["gaps"]] == [str(switches)], f"a config.json that is {label} is a gap: {report}")
    switches.unlink()
    require(status()["ready"] is True, "and with all of it cleared away the same chain is ready")
    print("  ok: ready is the effective-chain gate: a clean, fully covered chain passes and lists its sources; hooks in .agents, .agent, _agents and _agent are read in the project and in every "
          "directory above it, the repository root and beyond; plugin hooks are read, global, built in and workspace; a deeper plugin hooks file, plugins.json, a plugin the switches name "
          "that is nowhere read, a directory that cannot be entered, an unresolved enabled entry and no project at all are each a named gap that holds the gate while the registration stays in order; "
          "status wrote nothing")


def main() -> None:
    sockets = Path(tempfile.mkdtemp(prefix="agl-"))
    if len(str(sockets)) > 60:
        # A Unix socket path is short; the system temp directory is the usual
        # place for one when the default is nested deep.
        sockets.rmdir()
        sockets = Path(tempfile.mkdtemp(prefix="agl-", dir="/tmp"))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base = {k: v for k, v in os.environ.items() if k not in fx.THREAD_ENV_KEYS and k not in ident.CONTRACT_CLEAR and k not in ("TMUX", "TMUX_PANE", "AGENT_DO_REPO", "AGENT_DO_HOOK_RUNTIME")}
            home = root / "home-dir"
            home.mkdir()
            base["HOME"] = str(home)
            base["AGENT_DO_HOME"] = str(root / "home")
            base["TMUX_TMPDIR"] = str(sockets)
            base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
            base["AGENT_DO_HOOK_AI"] = "off"
            base["AGENT_DO_ZPC_INJECT"] = "0"
            base["AGENT_DO_ZPC_AUTOINIT"] = "0"
            base["AGENT_DO_BOOTSTRAP_PROMPT_MODE"] = "disabled"
            base["MANNA_OPERATOR"] = "0"
            base["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
            base["PATH"] = f"{ROOT}:{base.get('PATH', '')}"
            base.pop("AGENT_DO_ANTIGRAVITY_HOOK_LOG", None)
            estate = fx.Estate(root, "antigravity", base, enable=False)
            ident.trust_stand_ins(base, root)
            # A project that already runs coord: one touch by a pinned fixture caller, as a child of whoever starts
            # this suite. Who that is must not decide whether the setup runs, so the caller keeps its complete pin
            # and names no coord session (a name of the fixture's own choosing is refused beneath some runtimes
            # until a record carries the pin's proof), and coord derives its identity. An unnamed caller is keyed
            # to its anchor, so the anchor is a process of the fixture's own: anchored to this suite, it would
            # share a record with every later child that falls back to the session leader whenever the suite is one.
            # It waits for a signal and has no lifetime of its own: the suite ends it on the way out.
            seed_anchor = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            other = fx.Session(base, "other-session", anchor=seed_anchor)
            seed = {name: value for name, value in other.env.items() if name != "AGENT_DO_COORD_SESSION"}
            try:
                fx.coord_json(["touch"], cwd=estate.primary, env=seed)
                print("tables:")
                test_tables_agree_with_the_installer()
                print("the scripts it runs:")
                test_what_the_scripts_are_handed(root, base, estate)
                test_identity_only_when_switched_off(root, base, estate)
                print("the real hooks:")
                test_the_real_hooks_make_one_identity(root, base, estate)
                print("whose pane:")
                test_only_its_own_pane(root, base, estate, sockets)
                test_a_binding_ends_with_its_processes(root, base, estate, sockets)
                test_holy_pane_survives_subagents_and_upgrade(root, base, estate, sockets)
                print("readiness and migration:")
                test_readiness_names_a_second_voice(root)
                test_readiness_says_only_what_it_read(root)
                test_readiness_covers_every_documented_source(root)
            finally:
                other.kill()
                for stand_in in PaneRuntime.started:
                    stand_in.end()
                for custom in CustomPaneHost.started:
                    custom.end()
                for server in PrivateTmux.made:
                    server.kill()
                for stand_in in Runtime.started:
                    stand_in.end()
                ident.drain_background_writers(root)
    finally:
        for leftover in sockets.glob("*"):
            try:
                leftover.unlink()
            except OSError:
                pass
        try:
            sockets.rmdir()
        except OSError:
            pass
    print("antigravity lifecycle tests passed")


if __name__ == "__main__":
    main()

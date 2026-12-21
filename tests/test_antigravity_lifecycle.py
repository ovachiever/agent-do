#!/usr/bin/env python3
"""Isolated Antigravity identity, lifecycle, wake guidance and registration tests.

All runtime stand-ins, homes and project state belong to this run. No native
runtime, operator session, clipboard or application is controlled.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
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


ident = load(
    "antigravity_identity_fixtures", ROOT / "tests" / "test_antigravity_identity.py"
)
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

RECORDER = r"""#!/usr/bin/env python3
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
"""

SCRIPTS = sorted(
    {
        name
        for name, _seconds in (
            life.SESSION_START_HOOK,
            *life.PROMPT_HOOKS,
            *life.COMMAND_HOOKS,
            *life.EDIT_HOOKS,
            *life.SHELL_POST_HOOKS,
            *life.STOP_HOOKS,
        )
    }
)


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
            target.write_text(
                f'#!/bin/bash\nRECORDER_NAME="{name}" exec "{sys.executable}" "{program}" "$@"\n',
                encoding="utf-8",
            )
        target.chmod(0o755)
    # The pulse hook is the adapter's own, unchanged.
    (shadow / "hooks" / "claude" / "agent-do-pulse-record.sh").symlink_to(
        ROOT / "hooks" / "claude" / "agent-do-pulse-record.sh"
    )
    return shadow


def recorded(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_tables_agree_with_the_installer() -> None:
    """The timeouts the adapter gives agent-do's scripts are the ones Claude Code's registration gives them."""
    install = INSTALL.read_text(encoding="utf-8")
    block = install[install.index("CLAUDE_SETTINGS_SPECS=(") :]
    block = block[: block.index("\n)")]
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
        "PostToolUse": (*life.EDIT_HOOKS, *life.SHELL_POST_HOOKS),
        "Stop": life.STOP_HOOKS,
    }
    for event, hooks in table.items():
        for name, seconds in hooks:
            require(
                (event, name) in specs,
                f"install.sh registers {name} for {event}: {sorted(specs)}",
            )
            require(
                specs[(event, name)] == seconds,
                f"{name} for {event}: the adapter gives it {seconds}s, install.sh registers {specs[(event, name)]}s",
            )
    printed = json.loads(
        subprocess.run(
            [sys.executable, str(REGISTER), "print", "--command", "/x/hook.py"],
            text=True,
            capture_output=True,
            check=True,
        ).stdout
    )["agent-do"]
    default = load("antigravity_register", REGISTER).ANTIGRAVITY_DEFAULT_TIMEOUT_SECONDS
    for event, value in printed.items():
        handlers = [one for item in value for one in (item.get("hooks") or [item])]
        needed = load("antigravity_register", REGISTER).handler_timeout(event)
        for one in handlers:
            if needed > default:
                require(
                    one.get("timeout") == needed,
                    f"{event} may need {needed}s and is registered with it: {one}",
                )
            else:
                require(
                    "timeout" not in one,
                    f"{event} fits Antigravity's default and sets no timeout of its own: {one}",
                )
    require(
        printed["PreInvocation"][0].get("timeout", 0) > default,
        f"a prompt runs three scripts and needs more than the default: {printed['PreInvocation']}",
    )
    print(
        "  ok: every script's timeout is the one install.sh registers for Claude; a handler's timeout is written only above Antigravity's default"
    )


def test_what_the_scripts_are_handed(
    root: Path, base: dict[str, str], estate: fx.Estate
) -> None:
    shadow = recorder_root(root)
    log = root / "recorder.jsonl"
    answers = root / "recorder-answers.json"
    conversation = str(uuid.uuid4())
    runtime = Runtime(root, base, ["agy"], "recorded", runs=[conversation])
    cwd = estate.primary
    hook_env = dict(
        LEAKED,
        AGENT_DO_HOOK_RUNTIME="codex",
        AGENT_DO_REPO=str(shadow),
        RECORDER_LOG=str(log),
        RECORDER_ANSWERS=str(answers),
        TMUX="/nonexistent/socket,1,0",
        TMUX_PANE="%7",
    )
    clear = set(ident.CONTRACT_CLEAR)

    def fire(event: str, **extra) -> tuple[dict, list[dict]]:
        before = len(recorded(log))
        reply = runtime.hook(
            event, payload(conversation, cwd, event, **extra), cwd=cwd, env=hook_env
        )
        return reply, recorded(log)[before:]

    def clean(rows: list[dict], what: str) -> None:
        for row in rows:
            env = row["env"]
            # The adapter supplies both runtime labels itself after clearing inherited values.
            named = sorted(
                name
                for name in clear
                if env.get(name)
                and name
                not in (
                    "AGENT_DO_COORD_RUNTIME",
                    "AGENT_DO_HOOK_RUNTIME",
                    "ANTIGRAVITY_CONVERSATION_ID",
                )
            )
            require(
                env.get("ANTIGRAVITY_CONVERSATION_ID") == conversation,
                "verified root marker reaches lifecycle scripts",
            )
            require(
                not named,
                f"{what}: {row['script']} was handed no variable a launcher must clear, got {named}",
            )
            require(
                env.get("AGENT_DO_COORD_RUNTIME") == "antigravity",
                f"{what}: the runtime label is the adapter's own, not an inherited one: {env.get('AGENT_DO_COORD_RUNTIME')}",
            )
            require(
                "TMUX" not in env and "TMUX_PANE" not in env,
                f"{what}: {row['script']} was handed no pane, the inherited one was unverified: {env.get('TMUX_PANE')}",
            )
            require(
                env.get("AGENT_DO_HOOK_RUNTIME") == "antigravity",
                f"{what}: {row['script']} is told its runtime: {env.get('AGENT_DO_HOOK_RUNTIME')}",
            )
            require(
                env.get("AGENT_DO_HOOK_AI") == "off",
                f"{what}: no model call from another vendor's session unless asked: {env.get('AGENT_DO_HOOK_AI')}",
            )
            require(
                row["payload"].get("session_id") == conversation
                and row["payload"].get("cwd") == str(cwd),
                f"{what}: {row['script']} gets the conversation as its payload's session: {row['payload']}",
            )

    # SessionStart: the session-start hook, and its context injected.
    answers.write_text(
        json.dumps(
            {
                "agent-do-session-start.sh": {
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": "CONTEXT-AT-START",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    reply, rows = fire("SessionStart")
    require(
        [row["script"] for row in rows] == ["agent-do-session-start.sh"],
        f"SessionStart runs the session-start hook once: {[row['script'] for row in rows]}",
    )
    require(
        rows[0]["payload"]["hook_event_name"] == "SessionStart",
        f"with a Claude-shaped payload: {rows[0]['payload']}",
    )
    require(
        reply
        == {"injectSteps": [{"systemMessage": {"systemMessage": "CONTEXT-AT-START"}}]},
        f"its context is injected in Antigravity's shape: {reply}",
    )
    clean(rows, "SessionStart")

    # PreInvocation: the prompt hooks, once per prompt.
    answers.write_text(
        json.dumps(
            {
                "agent-do-prompt-router.py": {
                    "hookSpecificOutput": {"additionalContext": "FROM-ROUTER"}
                },
                "agent-do-zpc-trigger.py": {
                    "hookSpecificOutput": {"additionalContext": "FROM-ZPC"}
                },
            }
        ),
        encoding="utf-8",
    )
    reply, rows = fire(
        "PreInvocation",
        lastUserInput="first prompt",
        invocationNum=0,
        initialNumSteps=0,
    )
    require(
        [row["script"] for row in rows] == [name for name, _s in life.PROMPT_HOOKS],
        f"a new prompt runs the prompt hooks in order: {[row['script'] for row in rows]}",
    )
    require(
        all(
            row["payload"]["hook_event_name"] == "UserPromptSubmit"
            and row["payload"]["prompt"] == "first prompt"
            for row in rows
        ),
        f"as a prompt submission: {rows[0]['payload']}",
    )
    require(
        reply["injectSteps"][0]["systemMessage"]["systemMessage"].startswith(
            "FROM-ROUTER\n\n---\n\nFROM-ZPC\n\n---\n\nWake mode: standalone"
        ),
        f"their contexts and wake physics are joined and injected: {reply}",
    )
    clean(rows, "PreInvocation")
    reply, rows = fire(
        "PreInvocation",
        lastUserInput="first prompt",
        invocationNum=1,
        initialNumSteps=3,
    )
    require(
        rows == [] and reply == {},
        f"the same turn's next model call runs nothing again: {[row['script'] for row in rows]} {reply}",
    )
    reply, rows = fire(
        "PreInvocation",
        lastUserInput="second prompt",
        invocationNum=0,
        initialNumSteps=9,
    )
    require(
        len(rows) == len(life.PROMPT_HOOKS),
        f"a new prompt runs them again: {[row['script'] for row in rows]}",
    )

    # PreToolUse: advice rides on the adapter's `allow`; a refusal is `deny`; a script's decision is never passed on.
    command = {
        "name": "run_command",
        "args": {"CommandLine": "npx playwright test", "WaitMsBeforeAsync": 10000},
    }
    answers.write_text(
        json.dumps(
            {
                "agent-do-pretooluse-check.py": {
                    "hookSpecificOutput": {"additionalContext": "USE-AGENT-DO-BROWSE"}
                }
            }
        ),
        encoding="utf-8",
    )
    reply, rows = fire("PreToolUse", toolCall=command, stepIdx=4)
    require(
        [row["script"] for row in rows] == [name for name, _s in life.COMMAND_HOOKS],
        f"a command runs the command hooks: {[row['script'] for row in rows]}",
    )
    require(
        rows[0]["payload"]["tool_name"] == "Bash"
        and rows[0]["payload"]["tool_input"] == {"command": "npx playwright test"},
        f"as a Bash call: {rows[0]['payload']}",
    )
    require(
        reply == {"decision": "allow", "reason": "USE-AGENT-DO-BROWSE"},
        f"advice rides on the adapter's own allow: {reply}",
    )
    clean(rows, "PreToolUse")
    answers.write_text(
        json.dumps(
            {
                "agent-do-pretooluse-check.py": {
                    "hookSpecificOutput": {
                        "permissionDecision": "deny",
                        "permissionDecisionReason": "REFUSED-BY-AGENT-DO",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    reply, rows = fire("PreToolUse", toolCall=command, stepIdx=6)
    require(
        reply == {"decision": "deny", "reason": "REFUSED-BY-AGENT-DO"},
        f"agent-do's own refusal is a deny: {reply}",
    )
    require(
        [row["script"] for row in rows] == ["agent-do-pretooluse-check.py"],
        f"and nothing runs after it: {[row['script'] for row in rows]}",
    )
    answers.write_text(
        json.dumps(
            {
                "agent-do-pretooluse-check.py": {
                    "hookSpecificOutput": {"permissionDecision": "allow"},
                    "decision": "auto_approve",
                }
            }
        ),
        encoding="utf-8",
    )
    reply, _rows = fire("PreToolUse", toolCall=command, stepIdx=8)
    require(
        reply == {"decision": "allow"},
        f"a script cannot make this hook send any decision but allow or deny: {reply}",
    )
    reply, rows = fire(
        "PreToolUse",
        toolCall={"name": "view_file", "args": {"Path": "/etc/hosts"}},
        stepIdx=9,
    )
    require(
        rows == [] and reply == {"decision": "allow"},
        f"a tool that is not a command runs no script: {rows} {reply}",
    )
    subagent_call = {
        "name": "invoke_subagent",
        "args": {"TypeName": "self", "Role": "Builder", "Prompt": "Execute mn-bdaab5"},
    }
    answers.write_text(
        json.dumps(
            {
                "agent-do-pretooluse-check.py": {
                    "hookSpecificOutput": {
                        "permissionDecision": "deny",
                        "permissionDecisionReason": "USE-MANNA-DISPATCH",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    reply, rows = fire("PreToolUse", toolCall=subagent_call, stepIdx=9)
    require(
        [row["script"] for row in rows] == ["agent-do-pretooluse-check.py"]
        and reply == {"decision": "deny", "reason": "USE-MANNA-DISPATCH"},
        f"invoke_subagent passes through pretooluse-check and honors deny: {rows} {reply}",
    )

    # PostToolUse: an edit runs EDIT_HOOKS; a command runs SHELL_POST_HOOKS.
    answers.write_text("{}", encoding="utf-8")
    reply, rows = fire(
        "PostToolUse",
        toolCall={"name": "write_file", "args": {"Path": str(cwd / "src" / "app.txt")}},
        stepIdx=10,
        error="",
    )
    require(
        [row["script"] for row in rows] == [name for name, _s in life.EDIT_HOOKS]
        and reply == {},
        f"an edit runs the edit hooks and answers {{}}: {[row['script'] for row in rows]} {reply}",
    )
    require(
        rows[0]["payload"]["tool_name"] == "Write"
        and rows[0]["payload"]["tool_input"]
        == {"file_path": str(cwd / "src" / "app.txt")},
        f"as a Write: {rows[0]['payload']}",
    )
    clean(rows, "PostToolUse")
    reply, rows = fire("PostToolUse", toolCall=command, stepIdx=11, error="")
    require(
        [row["script"] for row in rows] == [name for name, _s in life.SHELL_POST_HOOKS]
        and reply == {},
        f"a finished command runs the shell post hooks and answers {{}}: {[row['script'] for row in rows]} {reply}",
    )
    require(
        rows[0]["payload"]["tool_name"] == "Bash"
        and rows[0]["payload"]["tool_input"] == {"command": "npx playwright test"},
        f"as a Bash call: {rows[0]['payload']}",
    )
    clean(rows, "PostToolUse command")

    # Stop: a turn the model ended may be asked to go on; no other kind is.
    normal = {
        "terminationReason": "NO_TOOL_CALL",
        "error": "",
        "fullyIdle": True,
        "executionNum": 0,
        "continuationActive": False,
    }
    reply, rows = fire("Stop", **normal)
    require(
        [row["script"] for row in rows] == [name for name, _s in life.STOP_HOOKS]
        and reply == {"decision": "allow"},
        f"a quiet stop runs the stop hooks and lets the agent stop: {[row['script'] for row in rows]} {reply}",
    )
    require(
        all(
            row["payload"]["hook_event_name"] == "Stop"
            and row["payload"]["stop_hook_active"] is False
            for row in rows
        ),
        f"as a Stop: {rows[0]['payload']}",
    )
    clean(rows, "Stop")
    answers.write_text(
        json.dumps(
            {"agent-do-prose-stop-gate.py@Stop": {"systemMessage": "clean waiver"}}
        ),
        encoding="utf-8",
    )
    reply, rows = fire("Stop", **normal)
    require(
        [row["script"] for row in rows] == [name for name, _s in life.STOP_HOOKS]
        and reply == {"decision": "allow"},
        f"a stop hook receipt without decision=='block' still allows stop: {[row['script'] for row in rows]} {reply}",
    )
    answers.write_text(
        json.dumps(
            {
                "agent-do-coord-doorbell.py@Stop": {
                    "decision": "block",
                    "reason": "A-DROP-IS-WAITING",
                }
            }
        ),
        encoding="utf-8",
    )
    reply, rows = fire("Stop", **normal)
    require(
        reply == {"decision": "continue", "reason": "A-DROP-IS-WAITING"},
        f"a waiting drop continues the turn: {reply}",
    )
    require(
        [row["script"] for row in rows] == ["agent-do-coord-doorbell.py"],
        f"and the second stop hook is not asked: {[row['script'] for row in rows]}",
    )
    answers.write_text("{}", encoding="utf-8")
    reply, rows = fire("Stop", **dict(normal, continuationActive=True))
    require(
        [row["script"] for row in rows] == ["agent-do-hygiene-stop-gate.py"]
        and reply == {"decision": "allow"},
        "continued turns run only the hygiene progress gate",
    )
    for label, stop in (
        ("failed", dict(normal, terminationReason="error", error="quota exceeded")),
        ("out of steps", dict(normal, terminationReason="max_steps_exceeded")),
    ):
        reply, rows = fire("Stop", **stop)
        require(
            rows == [] and reply == {"decision": "allow"},
            f"a turn that is {label} is never pushed further: {[row['script'] for row in rows]} {reply}",
        )

    # A subagent is ignored while the root keeps its lifecycle scripts.
    answers.write_text("{}", encoding="utf-8")
    before = len(recorded(log))
    stranger = str(uuid.uuid4())
    reply = runtime.hook(
        "SessionStart", payload(stranger, cwd, "SessionStart"), cwd=cwd, env=hook_env
    )
    require(
        reply == {} and len(recorded(log)) == before,
        f"a conversation the process is not bound to gets no script and no context: {reply}",
    )
    reply = runtime.hook(
        "PreInvocation",
        payload(
            conversation,
            cwd,
            "PreInvocation",
            lastUserInput="after the conflict",
            invocationNum=0,
        ),
        cwd=cwd,
        env=hook_env,
    )
    require(
        len(recorded(log)) > before,
        f"root scripts still run after subagent hook: {reply}",
    )
    before = len(recorded(log))
    runtime.end()

    # Outside agy (the Antigravity app and IDE share the hooks file): nothing at all.
    outside = subprocess.run(
        [sys.executable, str(ident.HOOK), "SessionStart"],
        input=json.dumps(payload(str(uuid.uuid4()), cwd, "SessionStart")),
        text=True,
        capture_output=True,
        check=False,
        cwd=str(cwd),
        env=dict(base, **hook_env),
    )
    if not ident.under_real_agy():
        require(
            outside.returncode == 0
            and json.loads(outside.stdout) == {}
            and len(recorded(log)) == before,
            f"with no agy above it the hook runs nothing: {outside.stdout}{outside.stderr}",
        )
    print(
        "  ok: each event runs agent-do's scripts in order with a Claude-shaped payload and an environment that names no session and no pane; "
        "context is injected, advice rides on allow, a refusal is deny, a script's decision is never passed on; a stop continues only a turn the model ended; "
        "subagents get nothing while the root keeps its hooks"
    )


def test_identity_only_when_switched_off(
    root: Path, base: dict[str, str], estate: fx.Estate
) -> None:
    """AGENT_DO_ANTIGRAVITY_LIFECYCLE=off: the session keeps its identity and gets nothing else."""
    shadow = root / "shadow"
    log = root / "recorder-off.jsonl"
    conversation = str(uuid.uuid4())
    runtime = Runtime(root, base, ["agy"], "switched-off", runs=[conversation])
    cwd = estate.primary
    trace = root / "switched-off-hook.log"
    env = dict(
        LEAKED,
        AGENT_DO_REPO=str(shadow),
        RECORDER_LOG=str(log),
        AGENT_DO_ANTIGRAVITY_LIFECYCLE="off",
        AGENT_DO_ANTIGRAVITY_HOOK_LOG=str(trace),
    )
    replies = {
        "SessionStart": runtime.hook(
            "SessionStart", payload(conversation, cwd, "SessionStart"), cwd=cwd, env=env
        ),
        "PreInvocation": runtime.hook(
            "PreInvocation",
            payload(
                conversation,
                cwd,
                "PreInvocation",
                lastUserInput="a prompt",
                invocationNum=0,
            ),
            cwd=cwd,
            env=env,
        ),
        "PreToolUse": runtime.hook(
            "PreToolUse",
            payload(
                conversation,
                cwd,
                "PreToolUse",
                toolCall={"name": "run_command", "args": {"CommandLine": "ls"}},
                stepIdx=1,
            ),
            cwd=cwd,
            env=env,
        ),
        "Stop": runtime.hook(
            "Stop",
            payload(
                conversation,
                cwd,
                "Stop",
                terminationReason="NO_TOOL_CALL",
                error="",
                fullyIdle=True,
                executionNum=0,
                continuationActive=False,
            ),
            cwd=cwd,
            env=env,
        ),
    }
    require(
        replies
        == {
            "SessionStart": {},
            "PreInvocation": {},
            "PreToolUse": {"decision": "allow"},
            "Stop": {"decision": "allow"},
        },
        f"every reply is the neutral one: {replies}",
    )
    require(
        recorded(log) == [],
        f"and no script ran: {[row['script'] for row in recorded(log)]}",
    )
    lines = [
        json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()
    ]
    require(
        all(line.get("bound") and line.get("lifecycle") == "off" for line in lines),
        f"the trace says the session was bound and the rest switched off: {lines}",
    )
    who = runtime.json(
        [ident.MANNA, "identity", "--json"],
        cwd=cwd,
        what="the conversation's own command, lifecycle off",
    )
    require(
        who["session"] == ident.label_for(conversation),
        f"the session still has its identity: {who['session']}",
    )
    runtime.end()
    ident.drain_background_writers(root)
    print(
        "  ok: with AGENT_DO_ANTIGRAVITY_LIFECYCLE=off the session is bound and identified, every reply is neutral, and no script runs"
    )


def test_the_real_hooks_make_one_identity(
    root: Path, base: dict[str, str], estate: fx.Estate
) -> None:
    conversation = str(uuid.uuid4())
    runtime = Runtime(root, base, ["agy"], "real", runs=[conversation])
    cwd = estate.primary
    hook_env = dict(LEAKED, TMUX="/nonexistent/socket,1,0", TMUX_PANE="%7")
    trace = root / "real-hook.log"
    hook_env["AGENT_DO_ANTIGRAVITY_HOOK_LOG"] = str(trace)

    reply = runtime.hook(
        "SessionStart",
        payload(conversation, cwd, "SessionStart"),
        cwd=cwd,
        env=hook_env,
    )
    steps = reply.get("injectSteps") or []
    context = steps[0]["systemMessage"]["systemMessage"] if steps else ""
    require(
        "TOOLING REMINDER - agent-do" in context,
        f"the real session-start hook's context reaches the conversation: {reply}",
    )
    require(
        "Session identity" not in context,
        f"and the Claude identity notice is not for a host-bound session: {context}",
    )
    runtime.hook(
        "PreInvocation",
        payload(
            conversation,
            cwd,
            "PreInvocation",
            lastUserInput="look at src/app.txt",
            invocationNum=0,
            initialNumSteps=0,
        ),
        cwd=cwd,
        env=hook_env,
    )
    runtime.hook(
        "PreToolUse",
        payload(
            conversation,
            cwd,
            "PreToolUse",
            toolCall={"name": "run_command", "args": {"CommandLine": "ls"}},
            stepIdx=1,
        ),
        cwd=cwd,
        env=hook_env,
    )
    runtime.hook(
        "PostToolUse",
        payload(
            conversation,
            cwd,
            "PostToolUse",
            toolCall={"name": "run_command", "args": {"CommandLine": "ls"}},
            stepIdx=1,
            error="",
        ),
        cwd=cwd,
        env=hook_env,
    )
    stop = runtime.hook(
        "Stop",
        payload(
            conversation,
            cwd,
            "Stop",
            terminationReason="NO_TOOL_CALL",
            error="",
            fullyIdle=True,
            executionNum=0,
            continuationActive=False,
        ),
        cwd=cwd,
        env=hook_env,
    )
    require(
        stop.get("decision") in ("allow", "continue"),
        f"a stop is answered in the contract's words: {stop}",
    )
    ident.drain_background_writers(root)

    who = runtime.json(
        [ident.MANNA, "identity", "--json"],
        cwd=cwd,
        what="the conversation's own command",
    )
    require(
        who["session"] == ident.label_for(conversation),
        f"a command beneath agy is the conversation: {who['session']}",
    )
    agents = json.loads(
        (ident.coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
    )
    agents = agents.get("agents", agents)
    mine = agents.get(ident.agent_for(conversation)) or {}
    require(
        mine.get("runtime") == "antigravity"
        and (mine.get("manna") or {}).get("session") == ident.label_for(conversation)
        and (mine.get("manna") or {}).get("proof") == who["proof"],
        f"its coord record carries the Antigravity label and proof: {mine.get('runtime')} {mine.get('manna')}",
    )
    require(
        not mine.get("pane"),
        f"and no pane, since the inherited one was not shown to be its own: {mine.get('pane')}",
    )
    labels = {
        name: (record.get("manna") or {}).get("session")
        for name, record in agents.items()
        if isinstance(record, dict)
    }
    claude_labels = {
        name: label
        for name, label in labels.items()
        if isinstance(label, str) and label.startswith("claude-")
    }
    require(
        not claude_labels,
        f"no record anywhere carries a Claude label for this run: {claude_labels}",
    )
    for leaked_id in (LEAKED["CLAUDE_SESSION_ID"], LEAKED["CODEX_THREAD_ID"]):
        require(
            ident.agent_for(leaked_id) not in agents
            and f"codex-{ident.compact(leaked_id, 16)}" not in agents,
            f"nothing was written for the launcher {leaked_id}: {sorted(agents)}",
        )
    pulses = (
        json.loads((ident.coord_dir(estate) / "pulse.json").read_text(encoding="utf-8"))
        if (ident.coord_dir(estate) / "pulse.json").exists()
        else {}
    )
    pulse_rows = pulses.get("sessions", pulses)
    require(
        all(not str(name).startswith("claude-") for name in pulse_rows),
        f"no pulse row is keyed to a Claude label: {sorted(pulse_rows)}",
    )

    lines = [
        json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()
    ]
    require(
        all(
            line.get("pane") is None
            and "does not" in (line.get("pane_check") or "")
            or "exist" in (line.get("pane_check") or "")
            for line in lines
            if line.get("bound")
        ),
        f"the trace says why the inherited pane was not taken: {[line.get('pane_check') for line in lines]}",
    )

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
    code, out = ident.run_detached(
        root,
        [ident.MANNA, "identity", "--json"],
        cwd=cwd,
        env=given,
        label="lifecycle-manna",
    )
    require(
        code == ident.NEEDS_AUTHORIZATION,
        f"a detached child with the scripts' environment has no Manna identity: {code} {out}",
    )
    code, out = ident.run_detached(
        root,
        [ident.COORD, "whoami", "--json"],
        cwd=cwd,
        env=given,
        label="lifecycle-coord",
    )
    answered = json.loads(out) if out.strip().startswith("{") else {}
    require(
        answered.get("agent_id") != ident.agent_for(conversation)
        and not (answered.get("manna") or {}).get("session"),
        f"and is neither the conversation nor anyone with a proof to coord: {code} {out}",
    )
    runtime.end()
    print(
        "  ok: through agent-do's real hooks, with a launcher's identity and pane in the environment: one coord record, the conversation's, "
        "with its Antigravity proof and no pane; no Claude label; nothing for the launcher; a detached child is nobody"
    )


BRIDGE_LIKE = r'''#!/usr/bin/env python3
"""A stand-in for a bridge that speaks for the session a second time."""
import os, subprocess, sys
from pathlib import Path
HOME = Path.home()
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
    legacy = {
        "SessionStart": [
            {
                "type": "command",
                "command": f"/usr/bin/python3 {bridge} SessionStart",
                "timeout": 15,
            }
        ],
        "PreToolUse": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": f"/usr/bin/python3 {bridge} PreToolUse",
                    }
                ],
            }
        ],
    }
    unrelated = {
        "my-linter-hook": {
            "PostToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "./scripts/lint.sh",
                            "timeout": 10,
                        }
                    ],
                }
            ]
        }
    }
    target.write_text(
        json.dumps({"legacy-session-bridge": legacy, **unrelated}, indent=2) + "\n",
        encoding="utf-8",
    )
    env = {**os.environ, "HOME": str(root / "readiness-home"), "PATH": "/usr/bin:/bin"}

    def register(mode: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(REGISTER), mode, *args],
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )

    def kinds(proc: subprocess.CompletedProcess) -> list[str]:
        return [
            line.split("|", 1)[0] for line in proc.stdout.splitlines() if line.strip()
        ]

    def status(*extra: str) -> dict:
        proc = register(
            "status",
            "--command",
            str(installed),
            "--hooks-json",
            str(target),
            "--json",
            *extra,
        )
        require(proc.returncode == 0, f"status answers: {proc.stderr}")
        return json.loads(proc.stdout)

    register("apply", "--command", str(installed), "--hooks-json", str(target))
    report = status()
    require(
        report["contract"] == "antigravity-hooks-status/1"
        and report["registered"] is True
        and report["ready"] is False,
        f"registered, and not ready beside a second voice: {report}",
    )
    others = report["others"]
    require(
        [item["entry"] for item in others] == ["legacy-session-bridge"],
        f"the bridge is named and the unrelated hook is not: {[item['entry'] for item in others]}",
    )
    found = others[0]
    require(
        found["kind"] == "conflict"
        and found["legacy_bridge"] is True
        and found["enabled"] is True,
        f"as an enabled legacy conflict: {found}",
    )
    require(
        any("CLAUDE_SESSION_ID" in reason for reason in found["reasons"])
        and any("agent-do's own hooks" in reason for reason in found["reasons"]),
        f"with what it does: {found['reasons']}",
    )
    require(
        "auto-snapshot.sh" in found["also_ran"] and "post-edit.sh" in found["also_ran"],
        f"and the personal hooks it also ran: {found['also_ran']}",
    )
    lines = register("status", "--command", str(installed), "--hooks-json", str(target))
    require(
        kinds(lines)[-3:] == ["REGISTERED", "CONFLICT", "NOTREADY"]
        or {"REGISTERED", "CONFLICT", "NOTREADY"} <= set(kinds(lines)),
        f"the line form says the same: {lines.stdout}",
    )

    # A project that registers this same hook again.
    project = root / "project-with-hooks"
    (project / ".agents").mkdir(parents=True)
    (project / ".agents" / "hooks.json").write_text(
        json.dumps(
            {
                "agent-do": {
                    "SessionStart": [
                        {"type": "command", "command": f"{installed} SessionStart"}
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    report = status("--project", str(project))
    require(
        any(
            item["kind"] == "duplicate" and item["file"].endswith(".agents/hooks.json")
            for item in report["others"]
        ),
        f"a second registration of this hook in the project is a duplicate: {report['others']}",
    )

    # The migration: switch the bridge off, and nothing else.
    before = json.loads(target.read_text(encoding="utf-8"))
    proc = register("retire-legacy", "--hooks-json", str(target))
    require(
        proc.returncode == 0
        and "RETIRED" in kinds(proc)
        and "WROTE" in kinds(proc)
        and "BACKUP" in kinds(proc),
        f"retire-legacy switches it off and backs the file up first: {proc.stdout}{proc.stderr}",
    )
    require(
        any(
            line.startswith("NOTCARRIED|legacy-session-bridge|auto-snapshot.sh")
            for line in proc.stdout.splitlines()
        ),
        f"and says which personal hooks it does not take over: {proc.stdout}",
    )
    after = json.loads(target.read_text(encoding="utf-8"))
    require(
        after["legacy-session-bridge"] == {"enabled": False, **legacy},
        f"the bridge's entry is kept whole and switched off: {after['legacy-session-bridge']}",
    )
    require(
        after["my-linter-hook"] == before["my-linter-hook"]
        and after["agent-do"] == before["agent-do"],
        "every other entry is exactly as it was",
    )
    require(
        bridge.read_text(encoding="utf-8") == BRIDGE_LIKE, "and its script is untouched"
    )
    plain = root / "project-without-hooks"
    plain.mkdir()
    report = status("--project", str(plain))
    require(
        report["ready"] is False
        and report["registration"]["ok"] is True
        and [item["entry"] for item in report["unverified"]] == ["my-linter-hook"],
        f"the bridge retired, the registration is in order; the unrelated hook's script is not there to read, so no session is called ready yet: {report}",
    )
    (config / "scripts").mkdir()
    (config / "scripts" / "lint.sh").write_text(
        "#!/bin/sh\necho linted\n", encoding="utf-8"
    )
    report = status("--project", str(plain))
    require(
        report["ready"] is True
        and [(item["entry"], item["enabled"]) for item in report["others"]]
        == [("legacy-session-bridge", False)],
        f"ready, with the bridge reported as retired: {report}",
    )
    report = status()
    require(
        report["ready"] is False and report["registration"]["ok"] is True,
        f"with no project named the registration is in order and no session is called ready: {report}",
    )
    again = register("retire-legacy", "--hooks-json", str(target))
    require(
        "NOCHANGE" in kinds(again) and "WROTE" not in kinds(again),
        f"a second run changes nothing: {again.stdout}",
    )

    # Nothing to retire: nothing written.
    clean = config / "clean.json"
    clean.write_text(json.dumps(unrelated), encoding="utf-8")
    proc = register("retire-legacy", "--hooks-json", str(clean))
    require(
        kinds(proc) == ["NOCHANGE"]
        and json.loads(clean.read_text(encoding="utf-8")) == unrelated,
        f"a file with no bridge is left alone: {proc.stdout}",
    )
    print(
        "  ok: status names a bridge that speaks for the session a second time, with what it does and the personal hooks it also ran, and calls the session not ready; "
        "a second registration in the project is a duplicate; retire-legacy switches the bridge off, keeps everything else byte for byte, and is idempotent"
    )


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
        return subprocess.run(
            [sys.executable, str(REGISTER), mode, *args],
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )

    def status(hooks_json: Path = target) -> dict:
        proc = register(
            "status",
            "--command",
            str(installed),
            "--hooks-json",
            str(hooks_json),
            "--project",
            str(project),
            "--json",
        )
        require(proc.returncode == 0, f"status answers: {proc.stderr}")
        return json.loads(proc.stdout)

    def lines() -> list[tuple[str, str]]:
        proc = register(
            "status",
            "--command",
            str(installed),
            "--hooks-json",
            str(target),
            "--project",
            str(project),
        )
        require(proc.returncode == 0, f"status answers in lines: {proc.stderr}")
        return [
            tuple(line.split("|", 1))
            for line in proc.stdout.splitlines()
            if line.strip()
        ]

    def facts(report: dict, kind: str) -> list[str]:
        return [fact["detail"] for fact in report["facts"] if fact["kind"] == kind]

    def entry(command: str, **more) -> dict:
        return {"SessionStart": [{"type": "command", "command": command}], **more}

    register("apply", "--command", str(installed), "--hooks-json", str(target))

    # The control: an empty project file was read, and the session is ready.
    local.write_text("{}", encoding="utf-8")
    report = status()
    require(
        report["ready"] is True and report["registered"] is True,
        f"a clean chain is ready: {report}",
    )
    require(
        report["inspected"] == [str(target), str(local)]
        and report["uninspected"] == []
        and report["unverified"] == []
        and report["others"] == [],
        f"and status says which files it read: {report}",
    )
    require(
        len(facts(report, "READY")) == 1
        and str(target) in facts(report, "READY")[0]
        and str(local) in facts(report, "READY")[0],
        f"in the line a person reads too: {facts(report, 'READY')}",
    )

    # A hooks file that cannot be inspected establishes nothing.
    def not_inspected(label: str, expect: str) -> None:
        report = status()
        require(
            report["ready"] is False and report["registered"] is True,
            f"{label}: registered, and not ready: {report}",
        )
        require(
            len(report["uninspected"]) == 1
            and report["uninspected"][0]["file"] == str(local)
            and expect in report["uninspected"][0]["reason"],
            f"{label}: the file is named with the reason, expected {expect!r}: {report['uninspected']}",
        )
        require(
            report["inspected"] == [str(target)],
            f"{label}: and is not counted among the files read: {report['inspected']}",
        )
        require(
            any(
                detail.startswith(f"{local}: ") and expect in detail
                for detail in facts(report, "INVALID")
            ),
            f"{label}: an INVALID fact names it: {report['facts']}",
        )
        require(
            any(
                str(local) in detail and expect in detail
                for detail in facts(report, "NOTREADY")
            )
            and not facts(report, "READY"),
            f"{label}: and NOTREADY says so: {report['facts']}",
        )
        require(
            {"INVALID", "NOTREADY"} <= {kind for kind, _detail in lines()},
            f"{label}: the line form says the same: {lines()}",
        )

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
    require(
        report["ready"] is False
        and report["registered"] is False
        and [item["file"] for item in report["uninspected"]] == [str(broken)]
        and len(facts(report, "INVALID")) == 1,
        f"the global file that is not JSON is not ready either, and is reported once: {report}",
    )

    # A second voice, wherever it can be read: the command's own text, and every script the command names.
    def conflict(
        label: str, body: dict, name: str, expect: str, *, legacy: bool
    ) -> None:
        local.write_text(json.dumps(body), encoding="utf-8")
        report = status()
        found = [item for item in report["others"] if item["entry"] == name]
        require(
            report["ready"] is False and len(found) == 1,
            f"{label}: not ready, and the entry is named: {report}",
        )
        require(
            found[0]["kind"] == "conflict"
            and found[0]["file"] == str(local)
            and found[0]["enabled"] is True
            and found[0]["legacy_bridge"] is legacy,
            f"{label}: as an enabled conflict in the project's file: {found[0]}",
        )
        require(
            any(expect in reason for reason in found[0]["reasons"]),
            f"{label}: with the reason, expected {expect!r}: {found[0]['reasons']}",
        )
        require(
            any(
                kind == "CONFLICT"
                and detail.startswith(f"{name}|{local}|")
                and expect in detail
                for kind, detail in lines()
            ),
            f"{label}: the line form names entry, file and reason: {lines()}",
        )
        require(
            any(name in detail for detail in facts(report, "NOTREADY")),
            f"{label}: NOTREADY names it: {report['facts']}",
        )

    missing = work / "missing" / "gemini-hook-bridge.py"
    scripts = work / "bin"
    scripts.mkdir()
    quiet = scripts / "format.sh"
    quiet.write_text("#!/bin/sh\necho formatted\n", encoding="utf-8")
    writer = scripts / "state-writer"
    writer.write_text(
        "#!/bin/sh\nexport AGENT_DO_COORD_SESSION=fixture\n", encoding="utf-8"
    )
    (project / "scripts").mkdir()
    (project / "scripts" / "voice.sh").write_text(
        'export CLAUDE_SESSION_ID="$1"\n', encoding="utf-8"
    )
    conflict(
        "the legacy entry naming the session in its command",
        {
            "legacy-session-bridge": entry(
                "CLAUDE_SESSION_ID=fixture agent-do coord touch"
            )
        },
        "legacy-session-bridge",
        "CLAUDE_SESSION_ID",
        legacy=True,
    )
    conflict(
        "any entry naming the session to coord in its command",
        {"mine": entry("env AGENT_DO_COORD_SESSION=fixture agent-do coord touch")},
        "mine",
        "AGENT_DO_COORD_SESSION",
        legacy=True,
    )
    for label, command in (
        ("legacy-session-bridge", str(missing)),
        ("renamed", f"/usr/bin/python3 {missing} SessionStart"),
        ("a-program", "/bin/echo hello"),
    ):
        local.write_text(json.dumps({label: entry(command)}))
        report = status()
        require(
            not report["ready"]
            and report["others"] == []
            and [r["entry"] for r in report["unverified"]] == [label],
            "unknown bridge behavior stays unverified regardless of its name",
        )
    conflict(
        "a script run by its path, with no extension",
        {"mine": entry(str(writer))},
        "mine",
        "AGENT_DO_COORD_SESSION",
        legacy=True,
    )
    conflict(
        "a script named relative to the project",
        {"mine": entry("./scripts/voice.sh")},
        "mine",
        "CLAUDE_SESSION_ID",
        legacy=True,
    )
    conflict(
        "the second script a command names",
        {"mine": entry(f"{quiet} {project / 'scripts' / 'voice.sh'}")},
        "mine",
        "CLAUDE_SESSION_ID",
        legacy=True,
    )

    # Not established is said, and is neither a second voice nor a clean bill.
    local.write_text(
        json.dumps(
            {
                "reads-clean": entry(str(quiet)),
                "script-gone": entry(str(work / "gone" / "lint.sh")),
                "a-program": entry("/bin/echo done"),
                "bare-word": entry("some-formatter --fix"),
                "not-an-object": "a string",
                "no-command": {"SessionStart": [{"type": "prompt", "prompt": "hello"}]},
                "switched-off": {
                    "enabled": False,
                    **entry(str(work / "gone" / "other.sh")),
                },
            }
        ),
        encoding="utf-8",
    )
    report = status()
    require(
        report["others"] == []
        and report["registration"]["ok"] is True
        and len(facts(report, "REGISTRATION_OK")) == 1,
        f"unrelated entries are not a second voice, and the registration is in order: {report}",
    )
    require(
        report["ready"] is False and report["effective_chain"]["covered"] is False,
        f"and a session beside an entry nobody could read is not called ready: {report}",
    )
    unverified = {item["entry"]: item for item in report["unverified"]}
    require(
        sorted(unverified)
        == ["a-program", "bare-word", "no-command", "not-an-object", "script-gone"],
        f"each entry whose behaviour was not established is named; one that was read and one switched off are not: {sorted(unverified)}",
    )
    require(
        all(
            item["kind"] == "unverified"
            and item["file"] == str(local)
            and item["reasons"]
            for item in unverified.values()
        ),
        f"each with its file and what was not established: {unverified}",
    )
    require(
        str(work / "gone" / "lint.sh") in unverified["script-gone"]["reasons"][0]
        and "/bin/echo" in unverified["a-program"]["reasons"][0]
        and "some-formatter" in unverified["bare-word"]["reasons"][0],
        f"in words that name the script or program: {unverified}",
    )
    held = facts(report, "NOTREADY")
    require(
        not facts(report, "READY")
        and len(held) == 1
        and "was not established" in held[0]
        and all(name in held[0] for name in unverified),
        f"NOTREADY names each of them: {held}",
    )
    require(
        sorted(
            gap["source"].split(" in ", 1)[0]
            for gap in report["effective_chain"]["gaps"]
        )
        == sorted(unverified),
        f"and each is a gap in the chain: {report['effective_chain']['gaps']}",
    )
    require(
        sorted(
            detail.split("|", 1)[0] for kind, detail in lines() if kind == "UNVERIFIED"
        )
        == sorted(unverified),
        f"and the line form has an UNVERIFIED line for each: {lines()}",
    )

    # The bridge switched off is retired, whether or not its script is still there.
    local.write_text(
        json.dumps(
            {"legacy-session-bridge": {"enabled": False, **entry(str(missing))}}
        ),
        encoding="utf-8",
    )
    report = status()
    require(
        report["ready"] is True
        and report["others"] == []
        and report["unverified"] == [],
        f"a switched-off bridge is reported as retired and does not hold the session back: {report}",
    )

    # The migration finds the bridge without its script, touches that entry alone, and is idempotent.
    gone = config / "legacy-gone.json"
    bridge = entry(f"CLAUDE_SESSION_ID=fixture /usr/bin/python3 {missing} SessionStart")
    linter = {
        "my-linter-hook": {
            "PostToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "./scripts/lint.sh",
                            "timeout": 10,
                        }
                    ],
                }
            ]
        }
    }
    gone.write_text(
        json.dumps({"legacy-session-bridge": bridge, **linter}, indent=2) + "\n",
        encoding="utf-8",
    )
    proc = register("retire-legacy", "--hooks-json", str(gone))
    said = [line.split("|", 1)[0] for line in proc.stdout.splitlines() if line.strip()]
    require(
        proc.returncode == 0 and {"RETIRED", "WAS", "BACKUP", "WROTE"} <= set(said),
        f"retire-legacy switches off a bridge whose script is gone: {proc.stdout}{proc.stderr}",
    )
    after = json.loads(gone.read_text(encoding="utf-8"))
    require(
        after == {"legacy-session-bridge": {"enabled": False, **bridge}, **linter}
        and list(after) == ["legacy-session-bridge", "my-linter-hook"],
        f"the bridge is kept whole and switched off, and the unrelated entry is exactly as it was: {after}",
    )
    again = register("retire-legacy", "--hooks-json", str(gone))
    require(
        "NOCHANGE" in again.stdout
        and "WROTE" not in again.stdout
        and json.loads(gone.read_text(encoding="utf-8")) == after,
        f"a second run changes nothing: {again.stdout}",
    )
    unreadable = broken.read_bytes()
    refused = register("retire-legacy", "--hooks-json", str(broken))
    refusal_code = 3
    require(
        refused.returncode == refusal_code and broken.read_bytes() == unreadable,
        f"and a file that is not JSON is refused untouched: {refused.returncode} {refused.stdout}{refused.stderr}",
    )
    print(
        "  ok: status is ready only on files it read: a project hooks file that is not JSON, not an object, unreadable, a directory or a dangling link is named and the session is not ready; "
        "a second voice is found in a command's own text, in every script it names and in a script run by path, and unreadable bridge behavior stays unverified regardless of its name; "
        "an entry whose behaviour was not established is named UNVERIFIED, is not called a conflict, and holds the session not ready while the registration is in order; "
        "retire-legacy still touches one entry and is idempotent"
    )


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
    (builtin / "swarm" / "plugin.json").write_text(
        '{"name": "swarm"}', encoding="utf-8"
    )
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
        return subprocess.run(
            [sys.executable, str(REGISTER), mode, *args],
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )

    def status(*extra: str, where: Path | None = project) -> dict:
        named = ["--project", str(where)] if where is not None else []
        proc = register(
            "status",
            "--command",
            str(installed),
            "--hooks-json",
            str(target),
            *named,
            "--json",
            *extra,
        )
        require(proc.returncode == 0, f"status answers: {proc.stderr}")
        return json.loads(proc.stdout)

    def lines(where: Path | None = project) -> list[tuple[str, str]]:
        named = ["--project", str(where)] if where is not None else []
        proc = register(
            "status", "--command", str(installed), "--hooks-json", str(target), *named
        )
        require(proc.returncode == 0, f"status answers in lines: {proc.stderr}")
        return [
            tuple(line.split("|", 1))
            for line in proc.stdout.splitlines()
            if line.strip()
        ]

    def facts(report: dict, kind: str) -> list[str]:
        return [fact["detail"] for fact in report["facts"] if fact["kind"] == kind]

    def tree() -> dict[str, bytes | str]:
        seen: dict[str, bytes | str] = {}
        for directory, names, files in os.walk(work):
            for name in names:
                seen[os.path.join(directory, name)] = "directory"
            for name in files:
                path = Path(directory) / name
                seen[str(path)] = (
                    os.readlink(path) if path.is_symlink() else path.read_bytes()
                )
        return seen

    def entry(command: str, **more) -> dict:
        return {"SessionStart": [{"type": "command", "command": command}], **more}

    missing = work / "missing" / "gemini-hook-bridge.py"
    legacy = {
        "legacy-session-bridge": entry(
            f"CLAUDE_SESSION_ID=fixture /usr/bin/python3 {missing} SessionStart"
        )
    }
    register("apply", "--command", str(installed), "--hooks-json", str(target))

    # The control: every documented source read or absent, and the result says which.
    report = status()
    chain = report["effective_chain"]
    require(
        report["ready"] is True
        and report["registration"]["ok"] is True
        and chain["covered"] is True
        and chain["gaps"] == [],
        f"a clean, fully covered chain is ready: {report}",
    )
    require(
        chain["sources"]
        == [{"path": str(target), "kind": "global", "state": "inspected"}]
        and chain["project"] == str(project),
        f"with what was found, for the project named: {chain}",
    )
    require(
        chain["basis"]
        and len(chain["outside_this_reading"]) == 2
        and any("/hooks" in item for item in chain["outside_this_reading"]),
        f"and with what the reading rests on and what no reading of the disk covers: {chain}",
    )
    said = [kind for kind, _detail in lines()]
    require(
        said[-2:] == ["REGISTRATION_OK", "READY"] and "NOTREADY" not in said,
        f"the line form gives both answers: {said}",
    )

    # Readiness is a session's. With no project the registration is in order and nothing is called ready.
    report = status(where=None)
    require(
        report["ready"] is False
        and report["registration"]["ok"] is True
        and report["effective_chain"]["covered"] is False
        and report["effective_chain"]["project"] is None,
        f"no project: not ready, the registration in order: {report}",
    )
    require(
        [gap["source"] for gap in report["effective_chain"]["gaps"]]
        == ["the workspace"],
        f"and the one gap is the workspace that was not read: {report['effective_chain']['gaps']}",
    )
    said = [kind for kind, _detail in lines(where=None)]
    require(
        said[-2:] == ["REGISTRATION_OK", "NOPROJECT"]
        and not {"READY", "NOTREADY", "UNCOVERED"} & set(said),
        f"the line form says the question was not asked, and warns of nothing: {said}",
    )

    # Each directory name, in the project and in every directory above it.
    before = tree()
    places = {
        "the project": project,
        "a directory above it": repo / "pkg",
        "the repository root": repo,
        "above the repository root": work,
    }
    for where, directory in places.items():
        for name in (".agents", ".agent", "_agents", "_agent"):
            label = f"{name} in {where}"
            custom = directory / name
            custom.mkdir()
            local = custom / "hooks.json"
            local.write_text(json.dumps(legacy), encoding="utf-8")
            report = status()
            found = [item for item in report["others"] if item["file"] == str(local)]
            require(
                report["ready"] is False
                and report["registration"]["ok"] is False
                and len(found) == 1
                and found[0]["kind"] == "conflict"
                and found[0]["enabled"] is True,
                f"{label}: an enabled legacy entry there is a conflict, and the session is not ready: {report}",
            )
            source = [
                item
                for item in report["effective_chain"]["sources"]
                if item["path"] == str(local)
            ]
            require(
                len(source) == 1
                and source[0]["kind"] == "workspace"
                and source[0]["state"] == "inspected"
                and source[0]["beyond_repository_root"] is (directory == work),
                f"{label}: the file is among the sources, with which side of the repository root it is on: {source}",
            )
            require(
                any(
                    kind == "CONFLICT" and str(local) in detail
                    for kind, detail in lines()
                ),
                f"{label}: the line form names the file: {lines()}",
            )
            local.write_text(
                json.dumps({"mine": {"enabled": False, **entry("/bin/echo off")}}),
                encoding="utf-8",
            )
            report = status()
            require(
                report["ready"] is True and str(local) in report["inspected"],
                f"{label}: a clean file there is read, and the session is ready: {report}",
            )
            local.write_text("{ invalid", encoding="utf-8")
            report = status()
            require(
                report["ready"] is False
                and [item["file"] for item in report["uninspected"]] == [str(local)],
                f"{label}: one that is not JSON is not ready: {report}",
            )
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
    require(
        report["ready"] is False
        and [item["file"] for item in report["others"]] == [str(shared)],
        f"a conflict above a linked project, on the chain it resolves to, is found: {report['others']}",
    )
    shared.unlink()
    (project / ".agents").mkdir()
    own = project / ".agents" / "hooks.json"
    own.write_text(json.dumps(legacy), encoding="utf-8")
    report = status(where=link)
    require(
        report["ready"] is False
        and [item["file"] for item in report["others"]]
        == [str(link / ".agents" / "hooks.json")]
        and len(report["effective_chain"]["sources"]) == 2,
        f"and a directory reached both as written and as resolved is read once: {report['others']} {report['effective_chain']['sources']}",
    )
    own.unlink()
    (project / ".agents").rmdir()
    link.unlink()

    # An enabled entry whose behaviour was not established: the registration stands, the gate does not.
    shared.write_text(
        json.dumps({"external-hook": entry("/usr/bin/true")}), encoding="utf-8"
    )
    report = status()
    require(
        report["ready"] is False
        and report["registration"]["ok"] is True
        and [item["entry"] for item in report["unverified"]] == ["external-hook"],
        f"an unresolved enabled entry does not pass the gate, and is not called a second voice: {report}",
    )
    require(
        any(
            "external-hook" in gap["source"] and "was not established" in gap["reason"]
            for gap in report["effective_chain"]["gaps"]
        ),
        f"it is a gap, named: {report['effective_chain']['gaps']}",
    )
    said = lines()
    require(
        [kind for kind, _detail in said][-2:] == ["REGISTRATION_OK", "NOTREADY"]
        and "external-hook" in said[-1][1],
        f"the line form keeps the two answers apart: {said}",
    )
    shared.write_text(
        json.dumps({"external-hook": {"enabled": False, **entry("/usr/bin/true")}}),
        encoding="utf-8",
    )
    require(status()["ready"] is True, "switched off, it holds nothing back")
    if os.geteuid() != 0:
        (repo / ".agents").chmod(0)
        report = status()
        (repo / ".agents").chmod(0o755)
        require(
            report["ready"] is False
            and any(
                str(shared) in gap["source"]
                and "could not be examined" in gap["reason"]
                for gap in report["effective_chain"]["gaps"]
            ),
            f"a customization directory that cannot be entered is a gap, not an empty one: {report['effective_chain']['gaps']}",
        )
    shared.unlink()

    # A plugin carries hooks at its root: global, built in, and in the workspace.
    def plugin_case(label: str, folder: Path, *extra: str) -> None:
        plugin = folder / "kit"
        (plugin / "hooks").mkdir(parents=True)
        (plugin / "plugin.json").write_text('{"name": "kit"}', encoding="utf-8")
        (plugin / "hooks" / "voice.sh").write_text(
            'export CLAUDE_SESSION_ID="$1"\n', encoding="utf-8"
        )
        (plugin / "hooks" / "quiet.sh").write_text("echo checked\n", encoding="utf-8")
        hooks = plugin / "hooks.json"
        hooks.write_text(
            json.dumps({"kit-check": entry("./hooks/quiet.sh")}), encoding="utf-8"
        )
        report = status(*extra)
        source = [
            item
            for item in report["effective_chain"]["sources"]
            if item["path"] == str(hooks)
        ]
        require(
            report["ready"] is True
            and source
            == [{"path": str(hooks), "kind": "plugin", "state": "inspected"}],
            f"{label}: a plugin's hooks file is read, and a clean one leaves the session ready: {report}",
        )
        hooks.write_text(
            json.dumps({"kit-voice": entry("./hooks/voice.sh")}), encoding="utf-8"
        )
        report = status(*extra)
        require(
            report["ready"] is False
            and [
                (item["entry"], item["kind"], item["file"]) for item in report["others"]
            ]
            == [("kit-voice", "conflict", str(hooks))],
            f"{label}: a plugin hook that names the session, by a script relative to the plugin, is a conflict: {report}",
        )
        hooks.unlink()
        # Deeper in the plugin is not where the documentation says hooks load from. That is not a clean bill.
        deeper = plugin / "hooks" / "hooks.json"
        deeper.write_text(json.dumps(legacy), encoding="utf-8")
        report = status(*extra)
        require(
            report["ready"] is False
            and report["registration"]["ok"] is True
            and any(
                gap["source"] == str(deeper) and "not established" in gap["reason"]
                for gap in report["effective_chain"]["gaps"]
            ),
            f"{label}: a hooks file deeper in a plugin is a gap: {report}",
        )
        require(
            any(
                kind == "UNCOVERED" and detail.startswith(f"{deeper}|")
                for kind, detail in lines()
            ),
            f"{label}: with an UNCOVERED line: {lines()}",
        )
        deeper.unlink()
        for path in sorted(plugin.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        plugin.rmdir()
        require(
            status(*extra)["ready"] is True,
            f"{label}: and without the plugin the session is ready again",
        )

    plugin_case("a plugin of the global configuration", config / "plugins")
    plugin_case("a built-in plugin", builtin)
    (repo / ".agents" / "plugins").mkdir()
    plugin_case("a plugin of the workspace", repo / ".agents" / "plugins")
    elsewhere = work / "other-state"
    (elsewhere / "builtin" / "plugins" / "kit").mkdir(parents=True)
    (elsewhere / "builtin" / "plugins" / "kit" / "hooks.json").write_text(
        json.dumps(legacy), encoding="utf-8"
    )
    report = status("--app-data-dir", str(elsewhere))
    require(
        report["ready"] is False
        and [item["file"] for item in report["others"]]
        == [str(elsewhere / "builtin" / "plugins" / "kit" / "hooks.json")],
        f"the CLI's state directory can be named, and its built-in plugins are read from there: {report['others']}",
    )

    # Plugins kept elsewhere are declared, and the declaration is not followed.
    for label, declared in (
        ("the global configuration", config / "plugins.json"),
        ("a workspace directory", repo / ".agents" / "plugins.json"),
    ):
        declared.write_text(
            json.dumps({"entries": [{"path": "/somewhere/else"}]}), encoding="utf-8"
        )
        report = status()
        require(
            report["ready"] is False
            and report["registration"]["ok"] is True
            and [gap["source"] for gap in report["effective_chain"]["gaps"]]
            == [str(declared)],
            f"plugins.json in {label} is a gap: {report}",
        )
        require(
            any(
                kind == "UNCOVERED" and detail.startswith(f"{declared}|")
                for kind, detail in lines()
            ),
            f"plugins.json in {label}: with an UNCOVERED line: {lines()}",
        )
        declared.unlink()

    # The user's own switches name plugins by directory. One that is nowhere read is somewhere this does not look.
    switches = config / "config.json"
    switches.write_text(
        json.dumps(
            {
                "plugins": {"swarm": {"enabled": True}},
                "userSettings": {"kept": "b62013-confidential-config-value-7c8e3a"},
            }
        ),
        encoding="utf-8",
    )
    report = status()
    require(
        report["ready"] is True,
        f"a plugin the switches name that is in a folder read here is covered: {report}",
    )
    require(
        "b62013-confidential-config-value-7c8e3a" not in json.dumps(report),
        "and nothing else in that file is repeated",
    )
    switches.write_text(
        json.dumps(
            {"plugins": {"swarm": {"enabled": True}, "team-kit": {"enabled": True}}}
        ),
        encoding="utf-8",
    )
    report = status()
    require(
        report["ready"] is False
        and [gap["source"] for gap in report["effective_chain"]["gaps"]]
        == ["plugin team-kit"],
        f"one that is in no folder read here is a gap: {report}",
    )
    for label, content in (
        ("not JSON", "{ invalid"),
        (
            "without the plugin map the documentation describes",
            json.dumps({"plugins": ["swarm"]}),
        ),
    ):
        switches.write_text(content, encoding="utf-8")
        report = status()
        require(
            report["ready"] is False
            and [gap["source"] for gap in report["effective_chain"]["gaps"]]
            == [str(switches)],
            f"a config.json that is {label} is a gap: {report}",
        )
    switches.unlink()
    require(
        status()["ready"] is True,
        "and with all of it cleared away the same chain is ready",
    )
    print(
        "  ok: ready is the effective-chain gate: a clean, fully covered chain passes and lists its sources; hooks in .agents, .agent, _agents and _agent are read in the project and in every "
        "directory above it, the repository root and beyond; plugin hooks are read, global, built in and workspace; a deeper plugin hooks file, plugins.json, a plugin the switches name "
        "that is nowhere read, a directory that cannot be entered, an unresolved enabled entry and no project at all are each a named gap that holds the gate while the registration stays in order; "
        "status wrote nothing"
    )


def test_host_neutral_wake_context(root: Path) -> None:
    from unittest.mock import patch

    project = root / "wake-project"
    project.mkdir()
    (project / ".manna").mkdir()
    env = {
        "HOME": str(root / "wake-home"),
        "AGENT_DO_HOME": str(root / "wake-home/.agent-do"),
    }
    for mode in ("standalone", "host-pushed"):
        payload = {"lastUserInput": "continue", "invocationNum": 1}
        guidance = "Wake mode: " + mode
        with (
            patch.object(life, "run_script", return_value={}),
            patch.object(life, "wake_context", return_value=guidance) as wake,
            patch.object(
                life.hook_runner.subprocess,
                "run",
                side_effect=AssertionError(
                    "lifecycle must not invoke host presentation"
                ),
            ),
        ):
            reply = life.run(
                ROOT, "PreInvocation", payload, mode, project, env, None, {}
            )
            require(
                guidance in json.dumps(reply), f"first prompt renders {mode}: {reply}"
            )
            require(
                life.run(ROOT, "PreInvocation", payload, mode, project, env, None, {})
                is None,
                "same invocation is deduplicated",
            )
            require(wake.call_count == 1, "only one wake read per prompt")
            life.run(
                ROOT,
                "Stop",
                {"terminationReason": "user_canceled"},
                mode,
                project,
                env,
                None,
                {},
            )
            life.run(ROOT, "PreInvocation", payload, mode, project, env, None, {})
            require(wake.call_count == 2, "a resumed turn refreshes wake physics")
            for event in ("SessionStart", "PostToolUse", "Stop"):
                life.run(
                    ROOT,
                    event,
                    {"toolCall": {"name": "schedule", "args": {"DurationSeconds": 30}}},
                    mode,
                    project,
                    env,
                    None,
                    {},
                )
    print(
        "  ok: first-turn wake guidance is host-neutral, deduplicated, refreshed on resume; lifecycle never writes host presentation"
    )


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
            base = {
                k: v
                for k, v in os.environ.items()
                if k not in fx.THREAD_ENV_KEYS
                and k not in ident.CONTRACT_CLEAR
                and k
                not in ("TMUX", "TMUX_PANE", "AGENT_DO_REPO", "AGENT_DO_HOOK_RUNTIME")
            }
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
            seed_anchor = subprocess.Popen(
                [sys.executable, "-c", "import signal; signal.pause()"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            other = fx.Session(base, "other-session", anchor=seed_anchor)
            seed = {
                name: value
                for name, value in other.env.items()
                if name != "AGENT_DO_COORD_SESSION"
            }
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
                test_host_neutral_wake_context(root)
                print("readiness and migration:")
                test_readiness_names_a_second_voice(root)
                test_readiness_says_only_what_it_read(root)
                test_readiness_covers_every_documented_source(root)
            finally:
                other.kill()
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

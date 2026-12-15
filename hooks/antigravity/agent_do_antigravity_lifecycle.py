#!/usr/bin/env python3
"""Run agent-do session, prompt, tool and stop hooks for a bound conversation.

Identity comes from the adapter's verified runtime binding. Host presentation
and transport belong to the host; this module never writes terminal options.
Permission replies preserve the native policy and never auto-approve commands.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RUNTIME = "antigravity"
# The scripts this hook runs, by Antigravity event, with the timeout each one
# is registered with for Claude Code (install.sh, CLAUDE_SETTINGS_SPECS). They
# are the same files; giving one less time here than it has there would change
# what it does. tests/test_antigravity_lifecycle.py holds this table to
# install.sh's.
SESSION_START_HOOK = ("agent-do-session-start.sh", 10)
PROMPT_HOOKS = (
    ("agent-do-coord-doorbell.py", 5),
    ("agent-do-prompt-router.py", 10),
    ("agent-do-zpc-trigger.py", 10),
)
COMMAND_HOOKS = (("agent-do-pretooluse-check.py", 5), ("agent-do-zpc-trigger.py", 5))
EDIT_HOOKS = (
    ("agent-do-touch-ledger.py", 5),
    ("agent-do-design-check.py", 5),
)
FILE_HOOKS = (("agent-do-zpc-trigger.py", 5),)
STOP_HOOKS = (
    ("agent-do-coord-doorbell.py", 5),
    ("agent-do-design-stop-gate.py", 5),
)

# Antigravity tools and the Claude tool names agent-do's hooks know them by.
COMMAND_TOOL = "run_command"
EDIT_TOOLS = {"write_file": "Write", "edit_file": "Edit"}
SCHEDULE_TOOL = "schedule"

# One read of the process table or of tmux. Local, and never waited on longer.
FACT_BUDGET_SECONDS = 2

AGENT_RUNTIMES = {"claude", "codex", "agy"}

# How a turn ended, lowercased. `no_tool_call` is what agy 1.5.12 sent for
# every turn the model ended itself (five of five, 2026-11-18); `model_stop`
# is the hooks reference's name for the same. `user_canceled` is the value the
# bridge this replaces acted on; it has not been observed here.
OWN_STOP_REASONS = {"no_tool_call", "model_stop"}
CANCELED_REASON = "user_canceled"
PANE_ID = re.compile(r"%[0-9]+\Z")
# A pane's terminal as tmux names it. It is written into a tmux comparison, so
# nothing that could end or split one is taken for a terminal.
PANE_TTY = re.compile(r"/dev/[A-Za-z0-9/]+\Z")


def hook_budget_seconds(event: str) -> int:
    """The longest this module's scripts may take for one event, in the order it runs them."""
    table = {
        "SessionStart": (SESSION_START_HOOK,),
        "PreInvocation": (*PROMPT_HOOKS, ("coord wake context", 4)),
        "PreToolUse": COMMAND_HOOKS,
        "PostToolUse": EDIT_HOOKS,
        "Stop": STOP_HOOKS,
    }
    return sum(seconds for _name, seconds in table.get(event, ()))


def pane_budget_seconds(event: str | None = None) -> int:
    """One bounded read to verify inherited terminal identity; no host writes."""
    return FACT_BUDGET_SECONDS


# --- the session's children -------------------------------------------------


def session_env(
    root: Path, cleared: dict[str, str], pane: "Pane | None"
) -> dict[str, str]:
    """The environment of a script this hook runs for the session.

    `cleared` is the adapter's own child environment: this process's, without
    any variable a launcher must clear. A pane is passed on only when it was
    verified; otherwise `TMUX` and `TMUX_PANE` are removed too, so no child
    records or writes a pane this session does not own.
    """
    env = dict(cleared)
    env["AGENT_DO_HOOK_RUNTIME"] = RUNTIME
    # A model call from inside another vendor's session, and a dialog on the
    # desktop, are choices: off unless the user's environment turned them on.
    env.setdefault("AGENT_DO_HOOK_AI", "off")
    env.setdefault("AGENT_DO_BOOTSTRAP_PROMPT_MODE", "context")
    env["PATH"] = os.pathsep.join([str(root), env.get("PATH") or "/usr/bin:/bin"])
    for name in ("TMUX", "TMUX_PANE"):
        env.pop(name, None)
    if pane is not None:
        env["TMUX"] = pane.tmux
        env["TMUX_PANE"] = pane.pane_id
    return env


def run_script(
    root: Path, name: str, seconds: int, payload: dict, cwd: Path, env: dict[str, str]
) -> dict:
    """Run one of agent-do's hook scripts with a Claude-shaped payload; its JSON answer, or {}."""
    script = root / "hooks" / "claude" / name
    if not script.is_file():
        return {}
    command = (
        [sys.executable, str(script)]
        if script.suffix == ".py"
        else ["bash", str(script)]
    )
    try:
        done = subprocess.run(
            command,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            cwd=str(cwd),
            env=env,
            timeout=seconds,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return {}
    text = (done.stdout or "").strip()
    if not text:
        return {}
    try:
        answer = json.loads(text)
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def context_of(answer: dict) -> str:
    """What a Claude-contract hook wants the agent to read."""
    specific = answer.get("hookSpecificOutput")
    if isinstance(specific, dict):
        context = specific.get("additionalContext")
        if isinstance(context, str) and context.strip():
            return context.strip()
    for field in ("systemMessage", "reason"):
        value = answer.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def inject(contexts: list[str]) -> dict:
    """Antigravity's shape for context a hook adds to the conversation."""
    kept = [context for context in contexts if context]
    if not kept:
        return {}
    return {
        "injectSteps": [{"systemMessage": {"systemMessage": "\n\n---\n\n".join(kept)}}]
    }


# --- a new prompt, once -----------------------------------------------------


def turn_stamp(home: Path, conversation: str) -> Path:
    name = hashlib.sha256(conversation.encode("utf-8")).hexdigest()
    return home / "antigravity" / "turns" / f"{name}.sha"


def is_new_prompt(
    home: Path, conversation: str, prompt: str, invocation: object
) -> bool:
    """PreInvocation fires before every model call of a turn; the prompt hooks run once per prompt.

    A turn's first invocation is number 0. The same prompt text seen again
    with any other number is the same turn continuing.
    """
    stamp = turn_stamp(home, conversation)
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    try:
        previous = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
        if previous == digest and invocation != 0:
            return False
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(digest, encoding="utf-8")
        return True
    except OSError:
        return invocation in (0, None)


def forget_prompt(home: Path, conversation: str) -> None:
    """At the end of a turn: the same words sent again are a new prompt."""
    try:
        turn_stamp(home, conversation).unlink()
    except OSError:
        pass


# --- whose pane -------------------------------------------------------------


class Pane:
    """A verified terminal identity passed to agent-do child hooks."""

    def __init__(
        self,
        tmux: str,
        socket: str,
        pane_id: str,
        server_pid: str = "",
        pane_pid: str = "",
        pane_tty: str = "",
        agy_pid: int = 0,
        agy_started: str = "",
        lost: str = "",
    ) -> None:
        self.tmux = tmux
        self.socket = socket
        self.pane_id = pane_id
        self.server_pid = server_pid
        self.pane_pid = pane_pid
        self.pane_tty = pane_tty
        self.agy_pid = agy_pid
        self.agy_started = agy_started
        self.lost = lost


def process_row(pid: int) -> dict | None:
    """One process as the kernel has it now: parent, terminal, start time, name."""
    try:
        done = subprocess.run(
            ["/bin/ps", "-o", "ppid=,tty=,lstart=,comm=", "-p", str(pid)],
            text=True,
            capture_output=True,
            timeout=FACT_BUDGET_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    parts = done.stdout.split()
    # ppid, tty, five words of start time, then the command, which may hold spaces.
    lstart_words = 5
    if done.returncode != 0 or len(parts) < 2 + lstart_words + 1:
        return None
    try:
        parent = int(parts[0])
    except ValueError:
        return None
    return {
        "pid": pid,
        "ppid": parent,
        "tty": parts[1],
        "lstart": " ".join(parts[2 : 2 + lstart_words]),
        "name": os.path.basename(" ".join(parts[2 + lstart_words :])).lstrip("-"),
    }


def ancestry(pid: int) -> list[dict]:
    """This process's ancestors, nearest first, as far as the table shows them."""
    chain: list[dict] = []
    seen: set[int] = set()
    current = pid
    while current > 1 and current not in seen:
        seen.add(current)
        row = process_row(current)
        if row is None:
            break
        chain.append(row)
        current = row["ppid"]
    return chain


def tmux_facts(socket: str, pane_id: str) -> dict | None:
    """What the server on this socket says about this pane. Always the named socket, never the default one.

    One tmux command per field, each answering on a line of its own. A single
    format with a separator is not safe: outside a UTF-8 locale tmux replaces
    a tab in its output with an underscore, and a hook's locale is whatever it
    inherited.
    """
    fields = ["pane_id", "pane_tty", "pane_pid", "pid"]
    argv = ["tmux", "-S", socket]
    for index, field in enumerate(fields):
        if index:
            argv.append(";")
        argv += ["display-message", "-p", "-t", pane_id, "#{" + field + "}"]
    try:
        done = subprocess.run(
            argv,
            text=True,
            capture_output=True,
            timeout=FACT_BUDGET_SECONDS,
            check=False,
            env={"PATH": os.environ.get("PATH") or "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    values = done.stdout.splitlines()
    if done.returncode != 0 or len(values) != len(fields):
        return None
    return dict(zip(fields, values))


def verify_pane(env: dict[str, str], hook_pid: int) -> tuple[Pane | None, str]:
    """The pane this session runs in, or why none is taken to be its own.

    The second value is a sentence for the trace: what was checked and what
    it showed. Nothing is written by this function.
    """
    tmux = env.get("TMUX") or ""
    pane_id = env.get("TMUX_PANE") or ""
    if not tmux and not pane_id:
        return None, "not in tmux: neither TMUX nor TMUX_PANE is set"
    if not tmux or not pane_id:
        return (
            None,
            f"TMUX and TMUX_PANE do not come as a pair (TMUX {'set' if tmux else 'unset'}, TMUX_PANE {'set' if pane_id else 'unset'})",
        )
    if not PANE_ID.match(pane_id):
        return None, f"TMUX_PANE {pane_id!r} is not a pane id"
    pieces = tmux.split(",")
    socket = pieces[0]
    server_pid = pieces[1] if len(pieces) > 1 else ""
    if not socket or not server_pid.isdigit():
        return None, "TMUX does not name a socket and a server pid"
    try:
        status = os.stat(socket)
    except OSError:
        return None, f"the tmux socket TMUX names does not exist: {socket}"
    if status.st_uid != os.getuid():
        return None, f"the tmux socket TMUX names belongs to another user: {socket}"

    chain = ancestry(hook_pid)
    position = next(
        (index for index, row in enumerate(chain) if row["name"] == "agy"), None
    )
    if position is None:
        return None, "no agy process is above this hook"
    agy = chain[position]
    between_hook_and_agy = [
        row["name"] for row in chain[1:position] if row["name"] in AGENT_RUNTIMES
    ]
    if between_hook_and_agy:
        return (
            None,
            f"another agent runtime ({between_hook_and_agy[0]}) is between this hook and agy",
        )

    facts = tmux_facts(socket, pane_id)
    # tmux answers an unknown pane with empty fields, not with an error.
    if facts is None or not facts["pane_id"]:
        return None, f"the tmux server on {socket} does not know pane {pane_id}"
    if facts["pane_id"] != pane_id:
        return None, f"tmux answered for pane {facts['pane_id']}, not {pane_id}"
    if facts["pid"] != server_pid:
        return (
            None,
            f"the server on {socket} is pid {facts['pid']}; TMUX names pid {server_pid}, an earlier server",
        )
    if (
        not agy["tty"]
        or agy["tty"] in ("??", "-")
        or f"/dev/{agy['tty']}" != facts["pane_tty"]
    ):
        return (
            None,
            f"agy (pid {agy['pid']}) runs on terminal {agy['tty'] or 'none'}, and pane {pane_id} is {facts['pane_tty']}",
        )
    if not PANE_TTY.match(facts["pane_tty"]) or not facts["pane_pid"].isdigit():
        return (
            None,
            f"tmux did not name a terminal and a process for pane {pane_id} ({facts['pane_tty']!r}, {facts['pane_pid']!r})",
        )
    # The binding: this server, this pane's process and terminal, this agy.
    bound = Pane(
        tmux,
        socket,
        pane_id,
        server_pid=server_pid,
        pane_pid=facts["pane_pid"],
        pane_tty=facts["pane_tty"],
        agy_pid=agy["pid"],
        agy_started=agy["lstart"],
    )
    above_agy = chain[position + 1 :]
    pane_position = next(
        (
            index
            for index, row in enumerate(above_agy)
            if str(row["pid"]) == facts["pane_pid"]
        ),
        None,
    )
    if str(agy["pid"]) == facts["pane_pid"]:
        return (
            bound,
            f"pane {pane_id} on {socket}: agy (pid {agy['pid']}) is the pane's own process",
        )
    if pane_position is None:
        return (
            None,
            f"the process of pane {pane_id} (pid {facts['pane_pid']}) is not above agy (pid {agy['pid']})",
        )
    # Everything from agy's parent up to and including the pane's own process:
    # a pane whose command is another agent's runtime is that agent's pane.
    outer = [
        row["name"]
        for row in above_agy[: pane_position + 1]
        if row["name"] in AGENT_RUNTIMES
    ]
    if outer:
        return (
            None,
            f"agy (pid {agy['pid']}) was started beneath {outer[0]} in pane {pane_id}; the pane is that session's",
        )
    return (
        bound,
        f"pane {pane_id} on {socket}: agy (pid {agy['pid']}) runs on its terminal beneath its process",
    )


# --- is it still this session's ---------------------------------------------


def uses_project_coord(cwd: Path) -> bool:
    return any(
        (directory / name).exists()
        for directory in (cwd, *cwd.parents)
        for name in (".manna", ".coord")
    )


def wake_context(root: Path, cwd: Path, env: dict[str, str]) -> str:
    try:
        result = subprocess.run(
            [str(root / "tools/agent-coord"), "touch", "--json"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if result.returncode == 0:
            guidance = json.loads(result.stdout).get("watch_guidance")
            return guidance if isinstance(guidance, str) else ""
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return ""


# --- the events -------------------------------------------------------------


def run(
    root: Path,
    event: str,
    payload: dict,
    conversation: str,
    cwd: Path,
    cleared: dict[str, str],
    pane: Pane | None,
    record: dict,
) -> dict | None:
    """Return native hook context for a verified conversation."""
    env = session_env(root, cleared, pane)
    home = Path(
        env.get("AGENT_DO_HOME")
        or (Path(env.get("HOME") or "~").expanduser() / ".agent-do")
    )
    base = {"session_id": conversation, "cwd": str(cwd)}
    tool = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = tool.get("name") if isinstance(tool.get("name"), str) else ""
    arguments = tool.get("args") if isinstance(tool.get("args"), dict) else {}

    if event == "SessionStart":
        name, seconds = SESSION_START_HOOK
        answer = run_script(
            root, name, seconds, dict(base, hook_event_name="SessionStart"), cwd, env
        )
        return inject([context_of(answer)]) or None

    if event == "PreInvocation":
        prompt = (
            payload.get("lastUserInput")
            if isinstance(payload.get("lastUserInput"), str)
            else ""
        )
        if not is_new_prompt(home, conversation, prompt, payload.get("invocationNum")):
            return None
        claude = dict(base, hook_event_name="UserPromptSubmit", prompt=prompt)
        contexts = [
            context_of(run_script(root, name, seconds, claude, cwd, env))
            for name, seconds in PROMPT_HOOKS
        ]
        if uses_project_coord(cwd):
            contexts.append(wake_context(root, cwd, env))
        return inject(contexts) or None

    if event == "PreToolUse":
        if tool_name in ("read_file", "edit_file", "write_file"):
            path = (
                arguments.get("Path")
                or arguments.get("path")
                or arguments.get("file_path")
                or ""
            )
            claude = dict(
                base,
                hook_event_name="PreToolUse",
                tool_name={
                    "read_file": "Read",
                    "edit_file": "Edit",
                    "write_file": "Write",
                }[tool_name],
                tool_input={"file_path": path},
            )
            contexts = [
                context_of(run_script(root, name, seconds, claude, cwd, env))
                for name, seconds in FILE_HOOKS
            ]
            reason = "\n\n".join(c for c in contexts if c)
            return {"decision": "allow", "reason": reason} if reason else None
        if tool_name != COMMAND_TOOL:
            return None
        command = (
            arguments.get("CommandLine")
            if isinstance(arguments.get("CommandLine"), str)
            else ""
        )
        claude = dict(
            base,
            hook_event_name="PreToolUse",
            tool_name="Bash",
            tool_input={"command": command},
        )
        reasons: list[str] = []
        for name, seconds in COMMAND_HOOKS:
            answer = run_script(root, name, seconds, claude, cwd, env)
            specific = (
                answer.get("hookSpecificOutput")
                if isinstance(answer.get("hookSpecificOutput"), dict)
                else {}
            )
            if specific.get("permissionDecision") == "deny":
                refusal = specific.get("permissionDecisionReason")
                return {
                    "decision": "deny",
                    "reason": refusal
                    if isinstance(refusal, str) and refusal.strip()
                    else (context_of(answer) or "Blocked by an agent-do hook"),
                }
            reasons.append(context_of(answer))
        reasons = [reason for reason in reasons if reason]
        # The adapter's own reply, with the scripts' advice on it. A script's decision is
        # never passed on: only its refusal, above.
        return (
            {"decision": "allow", "reason": "\n\n".join(reasons)} if reasons else None
        )

    if event == "PostToolUse":
        if tool_name in EDIT_TOOLS:
            path = (
                arguments.get("Path") if isinstance(arguments.get("Path"), str) else ""
            )
            if path.strip():
                claude = dict(
                    base,
                    hook_event_name="PostToolUse",
                    tool_name=EDIT_TOOLS[tool_name],
                    tool_input={"file_path": path.strip()},
                )
                contexts = [
                    context_of(run_script(root, name, seconds, claude, cwd, env))
                    for name, seconds in EDIT_HOOKS
                ]
                return inject(contexts) or None
        return None

    if event == "Stop":
        forget_prompt(home, conversation)
        reason = (
            (
                payload.get("terminationReason")
                if isinstance(payload.get("terminationReason"), str)
                else ""
            )
            .strip()
            .lower()
        )
        failed = reason == "error" or (
            isinstance(payload.get("error"), str) and bool(payload["error"].strip())
        )
        canceled = reason == CANCELED_REASON
        # A turn the model ended on its own may be asked to go on by a waiting
        # coord drop. One that ran out of steps, failed or was canceled is never
        # pushed further, and a turn already continuing is not continued again.
        if (
            reason in OWN_STOP_REASONS
            and not failed
            and not payload.get("continuationActive")
        ):
            claude = dict(base, hook_event_name="Stop", stop_hook_active=False)
            for (name, seconds), why_continue in zip(
                STOP_HOOKS, ("coord-continuation", "design-audit-gate")
            ):
                answer = run_script(root, name, seconds, claude, cwd, env)
                message = context_of(answer)
                if answer.get("decision") == "block" or message:
                    return {
                        "decision": "continue",
                        "reason": message
                        or "agent-do has something for this session before it stops",
                    }
        return None

    return None

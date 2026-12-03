#!/usr/bin/env python3
"""What the agent-do Antigravity hook does for a session once it is bound (mn-b62013).

The adapter beside this file (`agent-do-antigravity-hook.py`) is the one thing
that gives an Antigravity CLI conversation its agent-do identity: it hands the
payload to Manna, which binds the conversation to the `agy` process above the
hook. This module is everything else a session gets from agent-do, and it runs
only for an event whose conversation that bind took:

  - agent-do's own session, prompt, tool and stop hooks, the same scripts
    Claude Code runs, fed the same payload shape;
  - Holy's pane state, model label and watcher, written through Holy's own
    helper and only to a pane verified to be this session's.

It replaces a separately installed bridge (`holy-and-agent-do`, a script under
`~/.gemini/config/hooks/`) that did both by giving the Claude hooks the
conversation as `CLAUDE_SESSION_ID` and writing to whatever pane `TMUX_PANE`
named. Measured on 2026-11-18 (mn-9c9959, return 4): its detached pulse
writers recorded `claude-<16>` rows for Antigravity conversations, and a
headless `agy` started from an agent's pane wrote that agent's pane options.

Three rules hold everything here together.

1. Nothing in the environment names the session. Every child runs with the
   launch contract's `clear` list removed (lib/launch-identity.json), so a
   child beneath `agy` is the bound conversation by ancestry and a child that
   has lost that ancestry is nobody. The scripts key their own local state by
   the `session_id` in their payload, which is the conversation id.
2. A pane is written only when it is shown to be this session's: the tmux
   server named by `TMUX` is the one answering, the pane named by `TMUX_PANE`
   exists there, the `agy` process runs on that pane's terminal, the pane's
   own process is above it, and no other agent runtime stands between them.
   An inherited `TMUX_PANE` proves none of that. What was verified is kept
   with the pane (the server's pid, the pane's process and terminal, the
   `agy` process and its start time) and looked at again at every write: a
   pane number outlives the session that ran in it, so a pane whose process
   was replaced, or whose `agy` is gone, is left as it is and the trace says
   why (review R2, 2026-11-21).
3. This module adds no permission decision of its own. Before a command it
   replies `allow`, the adapter's reply since it only bound identity, or
   `deny` when agent-do's own check refuses the command. It never replies
   `auto_approve`, and a script it runs cannot make it reply anything else.
   In the 2026-11-23 headless comparison on CLI 1.5.15, the installed
   bridge's `allow` left `request-review` in force: the command was refused,
   while adding a fixture hook's `auto_approve` ran it. That measured
   `run_command` case does not establish interactive handling (mn-bd79e4)
   or other tools, policies or builds (hooks/antigravity/README.md,
   Permissions).

Not here, on purpose: a user's personal hooks (snapshots, formatters) and any
approval policy. They are the user's own entry in `hooks.json`.

Every failure ends in the neutral reply: a session never pays for this hook.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

RUNTIME = "antigravity"
# The harness name Holy's state helper and pane options carry for this runtime.
# Holy's readers already know it from the bridge this module replaces.
HOLY_HARNESS = "gemini"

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
EDIT_HOOKS = (("agent-do-touch-ledger.py", 5),)
FILE_HOOKS = (("agent-do-zpc-trigger.py", 5),)
STOP_HOOKS = (("agent-do-coord-doorbell.py", 5),)

# Antigravity tools and the Claude tool names agent-do's hooks know them by.
COMMAND_TOOL = "run_command"
EDIT_TOOLS = {"write_file": "Write", "edit_file": "Edit"}
SCHEDULE_TOOL = "schedule"

# One read of the process table or of tmux. Local, and never waited on longer.
FACT_BUDGET_SECONDS = 2
# Holy's helper sets a handful of pane options and returns.
HOLY_BUDGET_SECONDS = 4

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
        "PreInvocation": PROMPT_HOOKS,
        "PreToolUse": COMMAND_HOOKS,
        "PostToolUse": EDIT_HOOKS,
        "Stop": STOP_HOOKS,
    }
    return sum(seconds for _name, seconds in table.get(event, ()))


# What each event may publish to the pane, as `run` does it: Holy's state
# through its helper, and a field (the model label or the watcher) this module
# sets itself.
PANE_WRITES = {
    "SessionStart": ("state", "field"),
    "PreInvocation": ("field", "state"),
    "PreToolUse": (),
    "PostToolUse": ("state", "field"),
    "Stop": ("state",),
}


def pane_budget_seconds(event: str | None = None) -> int:
    """The longest the pane check and Holy's writes may take for one event; for the busiest event when none is named.

    One tmux read to verify the pane. Then each write behind a fresh look at
    who owns the pane: for the state, the process table and tmux, then Holy's
    helper; for a field, the process table and the tmux command that compares
    and writes, and one more tmux read to say why when nothing was written.
    """
    verify = FACT_BUDGET_SECONDS
    costs = {
        "state": FACT_BUDGET_SECONDS + FACT_BUDGET_SECONDS + HOLY_BUDGET_SECONDS,
        "field": FACT_BUDGET_SECONDS + FACT_BUDGET_SECONDS + FACT_BUDGET_SECONDS,
    }
    if event not in PANE_WRITES:
        return max(pane_budget_seconds(known) for known in PANE_WRITES)
    return verify + sum(costs[write] for write in PANE_WRITES[event])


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
    """A tmux pane shown to be this session's: the server and pane, and the processes that made it so.

    The pane id alone is not the binding. tmux gives the same id to whatever
    runs in the pane next, so what was verified is kept with it: the server's
    pid, the pane's own process, its terminal, and the `agy` process by pid
    and start time. Every write looks at those again (`still_owned`, and the
    condition `set_pane_options` hands tmux). `lost` is why the binding
    stopped holding, once a write found that it had; nothing is written
    through it after that. A Pane that names no processes is never written.
    """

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


def owner_gone(pane: Pane) -> str:
    """Why the `agy` process this pane was verified with is not the one there now; empty when it is.

    A pid is reused, so the start time is part of who the process is.
    """
    if not (
        pane.server_pid
        and pane.pane_pid
        and pane.pane_tty
        and pane.agy_pid
        and pane.agy_started
    ):
        return "the binding does not say which processes were verified"
    row = process_row(pane.agy_pid)
    if row is None:
        return f"agy (pid {pane.agy_pid}) is no longer running"
    if row["name"] != "agy" or row["lstart"] != pane.agy_started:
        return f"pid {pane.agy_pid} is no longer the agy process that was verified"
    if f"/dev/{row['tty']}" != pane.pane_tty:
        return f"agy (pid {pane.agy_pid}) is no longer on the terminal of pane {pane.pane_id}"
    return ""


def pane_changed(pane: Pane) -> str:
    """Why the pane is not the one that was verified, by what its server says now; empty when it is."""
    facts = tmux_facts(pane.socket, pane.pane_id)
    if facts is None or not facts["pane_id"]:
        return f"the tmux server on {pane.socket} no longer knows pane {pane.pane_id}"
    if facts["pid"] != pane.server_pid:
        return f"the server on {pane.socket} is pid {facts['pid']}, not the server (pid {pane.server_pid}) the pane was verified on"
    if facts["pane_pid"] != pane.pane_pid:
        return f"pane {pane.pane_id} now runs pid {facts['pane_pid']}; it was verified running pid {pane.pane_pid}"
    if facts["pane_tty"] != pane.pane_tty:
        return f"pane {pane.pane_id} is now {facts['pane_tty']}; it was verified as {pane.pane_tty}"
    return ""


def still_owned(pane: Pane) -> bool:
    """Whether the binding holds now: the same agy process, in the same pane process, on the same server.

    Read at the moment of asking and never remembered as true. Once it has
    failed, the reason stays on the pane and it is not written again: a
    replacement in the pane is somebody else, whatever the pane is called.
    """
    if not pane.lost:
        pane.lost = owner_gone(pane) or pane_changed(pane)
    return not pane.lost


# --- Holy -------------------------------------------------------------------


def holy_helper(env: dict[str, str]) -> Path | None:
    """Holy's own state helper, when Holy installed one for this user."""
    home = env.get("HOME") or ""
    helper = (
        Path(home)
        / "Library"
        / "Application Support"
        / "Holy Ghostty"
        / "agent-state-hook.sh"
    )
    return helper if home and helper.is_file() and os.access(helper, os.X_OK) else None


def holy_env(env: dict[str, str], pane: Pane) -> dict[str, str]:
    """Only what the helper needs to reach the verified pane."""
    kept = {
        name: env[name]
        for name in ("HOME", "PATH", "USER", "LOGNAME", "LANG", "TMPDIR")
        if env.get(name)
    }
    kept["TMUX"] = pane.tmux
    kept["TMUX_PANE"] = pane.pane_id
    return kept


def holy_state(
    env: dict[str, str], pane: Pane, lifecycle: str, reason: str, conversation: str
) -> bool:
    """Run Holy's helper for the pane, when the pane is still this session's at this moment.

    The helper writes by pane id and is Holy's to change, so the look at the
    binding is the last thing done before it starts. That leaves the time the
    helper takes to start, and no more; the fields this module writes itself
    are compared inside tmux (`set_pane_options`).
    """
    helper = holy_helper(env)
    if helper is None or not still_owned(pane):
        return False
    try:
        subprocess.run(
            [str(helper), HOLY_HARNESS, lifecycle, reason, conversation],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=holy_env(env, pane),
            timeout=HOLY_BUDGET_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return True


# What tmux prints, in the same command as the write, when the options were set.
WRITTEN = "AGENT_DO_PANE_WRITTEN"


def set_pane_options(
    pane: Pane, options: list[tuple[str, str]], *, unless_off: str | None = None
) -> bool:
    """Set user options on the verified pane, on its own server, and nowhere else. True when they were set.

    The write is tied to what was verified, not to the pane's number. The
    `agy` process is looked at first; then tmux itself compares its server
    pid and the pane's process and terminal with the ones verified, and sets
    the options only if all three still hold. The server runs that comparison
    and the write as one command, so a pane respawned for somebody else is
    left exactly as it is. When nothing was written because the pane changed,
    the reason goes on the pane and it is not written again.

    With `unless_off`, nothing is set when the pane carries that option with
    the value `off`: the switch Holy gives the user for a field.
    """
    if any("'" in value or "\n" in value for _name, value in options):
        return False
    if pane.lost:
        return False
    pane.lost = owner_gone(pane)
    if (
        pane.lost
        or not PANE_TTY.match(pane.pane_tty)
        or not pane.server_pid.isdigit()
        or not pane.pane_pid.isdigit()
    ):
        return False
    same = (
        "#{&&:#{==:#{pid},"
        + pane.server_pid
        + "},#{&&:#{==:#{pane_pid},"
        + pane.pane_pid
        + "},#{==:#{pane_tty},"
        + pane.pane_tty
        + "}}}"
    )
    condition = (
        "#{&&:" + same + ",#{!=:#{" + unless_off + "},off}}" if unless_off else same
    )
    script = " ; ".join(
        f"set-option -p -t {pane.pane_id} {name} '{value}'" for name, value in options
    )
    try:
        done = subprocess.run(
            [
                "tmux",
                "-S",
                pane.socket,
                "if-shell",
                "-F",
                "-t",
                pane.pane_id,
                condition,
                script + f" ; display-message -p {WRITTEN}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env={"PATH": os.environ.get("PATH") or "/usr/bin:/bin"},
            timeout=FACT_BUDGET_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    if done.returncode == 0 and done.stdout.strip() == WRITTEN:
        return True
    # Nothing was set: the user's switch, or the pane is no longer the one verified. Say which.
    pane.lost = pane_changed(pane)
    return False


# Holy's pane fields, as its readers take them (the widths are Holy's).
HOLY_MODEL_LABEL_CHARS = 48
SECONDS_IN_A_DAY = 24 * 60 * 60


def holy_model(pane: Pane, model: object) -> bool:
    if not isinstance(model, str):
        return False
    label = re.sub(r"[^A-Za-z0-9 ._+/@:-]", "", model)[:HOLY_MODEL_LABEL_CHARS].strip()
    if not label:
        return False
    return set_pane_options(
        pane,
        [("@holy_model_label", label), ("@holy_model_source", HOLY_HARNESS)],
        unless_off="@holy_claude_model_enabled",
    )


def holy_watcher(pane: Pane, arguments: object) -> bool:
    """A scheduled wake-up the agent set for itself: when Holy should expect the pane to stir."""
    delay = arguments.get("DurationSeconds") if isinstance(arguments, dict) else None
    if (
        isinstance(delay, bool)
        or not isinstance(delay, (int, float))
        or delay <= 0
        or delay > SECONDS_IN_A_DAY
    ):
        return False
    milliseconds_per_second = 1000
    fire_at = int(time.time() * milliseconds_per_second) + int(
        delay * milliseconds_per_second
    )
    return set_pane_options(
        pane,
        [("@holy_watcher_v1", f"v1|{HOLY_HARNESS}|watching|{fire_at}|loop-wakeup")],
    )


# Defaults matching tools/agent-manna/src/host.rs when host-runtimes.json is absent.
ANTIGRAVITY_CODE_REQUIREMENT = (
    'identifier "cli" and anchor apple generic and '
    "certificate 1[field.1.2.840.113635.100.6.2.6] exists and "
    "certificate leaf[field.1.2.840.113635.100.6.1.13] exists and "
    'certificate leaf[subject.OU] = "EQHXZ8M8AV"'
)
ANTIGRAVITY_APP_DATA = (".gemini", "antigravity-cli")
READABLE_BINDING_VERSIONS = {1, 2, 3}
CONVERSATION_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
UPGRADED_AGY_VNODE = re.compile(r"agy(?:\.[0-9]+\.old)?\Z")


def agent_do_home(env: dict[str, str]) -> Path | None:
    """Where Manna keeps host-sessions and host-runtimes.json, matching host.rs."""
    explicit = env.get("AGENT_DO_HOME")
    if isinstance(explicit, str) and explicit:
        return Path(explicit)
    home = env.get("HOME")
    if isinstance(home, str) and home:
        return Path(home) / ".agent-do"
    return None


def resolve_under_home(home: Path, parts: tuple[str, ...]) -> tuple[Path | None, str]:
    """Resolve `home` and walk `parts`, refusing symlink components inside the store."""
    try:
        cursor = home.resolve()
    except OSError as exc:
        return None, f"cannot resolve {home}: {exc}"
    for part in parts:
        cursor = cursor / part
        try:
            if cursor.is_symlink():
                return None, f"refusing symlink in host store: {cursor}"
        except OSError as exc:
            return None, f"cannot inspect {cursor}: {exc}"
    return cursor, ""


def utc_process_start(pid: int) -> str | None:
    """`ps lstart` in UTC with five single-spaced tokens, matching host.rs ProcessTable::parse."""
    try:
        done = subprocess.run(
            ["/bin/ps", "-o", "lstart=", "-p", str(pid)],
            text=True,
            capture_output=True,
            timeout=FACT_BUDGET_SECONDS,
            check=False,
            env={"LC_ALL": "C", "LANG": "C", "TZ": "UTC"},
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    tokens = done.stdout.split()
    return " ".join(tokens) if done.returncode == 0 and len(tokens) == 5 else None


def read_host_binding(home: Path, pid: int) -> tuple[dict | None, str]:
    """Read Manna's host-sessions/antigravity/<pid>.json for this live process incarnation."""
    path, why = resolve_under_home(
        home, ("manna", "host-sessions", RUNTIME, f"{pid}.json")
    )
    if path is None:
        return None, why
    try:
        meta = path.lstat()
    except OSError as exc:
        return None, f"cannot inspect {path}: {exc}"
    if not stat.S_ISREG(meta.st_mode):
        return None, f"host session binding is not a regular file: {path}"
    if meta.st_mode & 0o077 != 0:
        return None, f"host session binding must be owner-only: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"invalid host session binding {path}: {exc}"
    if (
        not isinstance(data, dict)
        or data.get("version") not in READABLE_BINDING_VERSIONS
    ):
        return None, f"unsupported host session binding in {path}"
    if (
        data.get("runtime") != RUNTIME
        or type(data.get("pid")) is not int
        or data["pid"] != pid
    ):
        return None, f"host session binding {path} does not name {RUNTIME} pid {pid}"
    bound_at = data.get("bound_at")
    root_conv = data.get("conversation")
    if not (
        isinstance(bound_at, str)
        and bound_at.strip()
        and isinstance(root_conv, str)
        and CONVERSATION_UUID.fullmatch(root_conv)
    ):
        return (
            None,
            f"host session binding {path} is missing bound_at or a valid conversation UUID",
        )
    conflict = data.get("conflict")
    if conflict is not None and not (
        isinstance(conflict, dict)
        and isinstance(conflict.get("conversation"), str)
        and CONVERSATION_UUID.fullmatch(conflict["conversation"])
    ):
        return None, f"host session binding {path} carries a malformed conflict block"
    utc_start = utc_process_start(pid)
    if not utc_start or data.get("pid_start") != utc_start:
        return (
            None,
            f"host session binding {path} belongs to an earlier pid {pid} incarnation",
        )
    return data, ""


def load_runtime_trust(env: dict[str, str], home: Path) -> tuple[Path | None, str, str]:
    """Load app_data_dir and code_requirement from host-runtimes.json, matching SystemWitness::for_runtime."""
    trust_path, why = resolve_under_home(home, ("manna", "host-runtimes.json"))
    if trust_path is None:
        return None, "", why
    entry: dict = {}
    try:
        meta = trust_path.lstat()
    except FileNotFoundError:
        meta = None
    except OSError as exc:
        return None, "", f"cannot inspect {trust_path}: {exc}"
    if meta is not None:
        if not stat.S_ISREG(meta.st_mode):
            return (
                None,
                "",
                f"host runtime trust record is not a regular file: {trust_path}",
            )
        if meta.st_mode & 0o022 != 0:
            return (
                None,
                "",
                f"host runtime trust record is writable by group or others: {trust_path}",
            )
        try:
            parsed = json.loads(trust_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return None, "", f"invalid host runtime trust record {trust_path}: {exc}"
        if not isinstance(parsed, dict):
            return None, "", f"invalid host runtime trust record {trust_path}"
        raw_entry = parsed.get(RUNTIME)
        if raw_entry is not None:
            if not isinstance(raw_entry, dict):
                return None, "", f"invalid {RUNTIME} entry in {trust_path}"
            entry = raw_entry
    req = entry.get("code_requirement")
    code_requirement = (
        req.strip()
        if isinstance(req, str) and req.strip()
        else ANTIGRAVITY_CODE_REQUIREMENT
    )
    configured_dir = entry.get("app_data_dir")
    if isinstance(configured_dir, str) and configured_dir.strip():
        raw_app_data = Path(configured_dir)
    elif env.get("AGENT_DO_HOME"):
        return None, "", f"AGENT_DO_HOME is set and {trust_path} names no app_data_dir"
    elif env.get("HOME"):
        raw_app_data = Path(env["HOME"]).joinpath(*ANTIGRAVITY_APP_DATA)
    else:
        return None, "", "cannot locate Antigravity app_data_dir without HOME"
    try:
        return raw_app_data.resolve(strict=True), code_requirement, ""
    except OSError as exc:
        return (
            None,
            "",
            f"cannot resolve Antigravity app_data_dir {raw_app_data}: {exc}",
        )


def verify_upgraded_agy_session(
    env: dict[str, str], home: Path, agy_pid: int, conversation: str
) -> tuple[bool, str]:
    """Verify a pre-upgrade `agy` process holds this conversation's presence lock and ran from an upgraded `agy` path."""
    if not CONVERSATION_UUID.fullmatch(conversation):
        return False, "conversationId is not a UUID"
    app_data, code_requirement, why = load_runtime_trust(env, home)
    if app_data is None:
        return False, why
    listing = ""
    failure = "no lsof executable found"
    for program in ("/usr/sbin/lsof", "/usr/bin/lsof", "lsof"):
        try:
            done = subprocess.run(
                [program, "-a", "-p", str(agy_pid), "-Fn"],
                text=True,
                capture_output=True,
                timeout=FACT_BUDGET_SECONDS,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            continue
        except (subprocess.TimeoutExpired, OSError) as exc:
            failure = f"{program}: {exc}"
            continue
        if done.stdout.strip():
            listing = done.stdout
            break
        failure = (
            done.stderr.strip() or f"{program} exited {done.returncode} with no output"
        )
    if not listing:
        return False, f"cannot inspect open files of agy pid {agy_pid}: {failure}"
    current_fd = ""
    primary_txt: Path | None = None
    open_paths: list[Path] = []
    for line in listing.splitlines():
        if line.startswith("f"):
            current_fd = line[1:]
        elif line.startswith("n"):
            target = Path(line[1:])
            open_paths.append(target)
            if current_fd == "txt" and primary_txt is None:
                primary_txt = target
    presence_dir = app_data / "presence"
    expected_lock = f"{conversation.lower()}.lock"
    if not any(
        path.parent == presence_dir and path.name.lower() == expected_lock
        for path in open_paths
    ):
        return False, f"agy pid {agy_pid} does not hold presence/{conversation}.lock"
    if primary_txt is None or not UPGRADED_AGY_VNODE.fullmatch(primary_txt.name):
        return (
            False,
            f"agy pid {agy_pid} primary txt {str(primary_txt) if primary_txt else 'none'} is not an agy executable",
        )
    if primary_txt.name != "agy":
        if os.path.lexists(primary_txt):
            return False, f"agy pid {agy_pid} txt {primary_txt} still exists on disk"
    live_agy = primary_txt.parent / "agy"
    if not live_agy.is_file():
        return False, f"no live agy binary beside upgraded vnode at {live_agy}"
    if primary_txt.name != "agy":
        if os.path.lexists(primary_txt):
            return False, f"agy pid {agy_pid} txt {primary_txt} still exists on disk"
    else:
        # Atomic replacement over `agy`: either the unlinked vnode no longer
        # resolves under `codesign -d +pid`, or it still resolves to an earlier
        # CDHash with the same code-signing Identifier as `live_agy`.
        try:
            running_cs = subprocess.run(
                ["/usr/bin/codesign", "-d", "--verbose=4", f"+{agy_pid}"],
                text=True,
                capture_output=True,
                timeout=FACT_BUDGET_SECONDS,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"codesign check on +{agy_pid} failed: {exc}"
        if running_cs.returncode == 0:
            try:
                live_cs = subprocess.run(
                    ["/usr/bin/codesign", "-d", "--verbose=4", str(live_agy)],
                    text=True,
                    capture_output=True,
                    timeout=FACT_BUDGET_SECONDS,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                return False, f"codesign display on {live_agy} failed: {exc}"
            run_meta = dict(
                line.split("=", 1)
                for line in running_cs.stderr.splitlines()
                if "=" in line
            )
            live_meta = dict(
                line.split("=", 1)
                for line in live_cs.stderr.splitlines()
                if "=" in line
            )
            if not run_meta.get("Identifier") or run_meta.get(
                "Identifier"
            ) != live_meta.get("Identifier"):
                return (
                    False,
                    f"agy pid {agy_pid} code identifier does not match {live_agy}",
                )
            if not run_meta.get("CDHash") or run_meta.get("CDHash") == live_meta.get(
                "CDHash"
            ):
                return (
                    False,
                    f"agy pid {agy_pid} runs the current on-disk binary and still failed Manna's requirement",
                )
    try:
        verified = subprocess.run(
            ["/usr/bin/codesign", "--verify", f"-R={code_requirement}", str(live_agy)],
            text=True,
            capture_output=True,
            timeout=FACT_BUDGET_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, f"codesign could not verify {live_agy}: {exc}"
    if verified.returncode != 0:
        return False, f"{live_agy} does not satisfy the Antigravity code requirement"
    return (
        True,
        f"pre-upgrade agy pid {agy_pid} holds presence lock beside verified {live_agy}",
    )


def authorize_holy_fallback(
    env: dict[str, str], home: Path, pane: Pane, bind_state: str, conversation: str
) -> tuple[bool, str]:
    """Decide whether an unbound hook event may still update Holy's verified pane (mn-b718c3)."""
    if not CONVERSATION_UUID.fullmatch(conversation):
        return False, "conversationId is not a UUID"
    # Only legacy records use conflict fallback. New subagent refusals never
    # enter it and must not publish parent pane state.
    if bind_state == "conflict":
        binding, why = read_host_binding(home, pane.agy_pid)
        if binding is None:
            return False, why
        if binding["conversation"].lower() != conversation.lower():
            return (
                False,
                f"conversation {conversation} is not the root conversation of conflicted agy pid {pane.agy_pid}",
            )
        pending = binding.get("pending")
        if pending is None:
            return True, f"root conversation of bound conflicted agy pid {pane.agy_pid}"
        if isinstance(pending, dict) and pending.get("state") == "not-genuine":
            return verify_upgraded_agy_session(env, home, pane.agy_pid, conversation)
        pending_state = pending.get("state") if isinstance(pending, dict) else pending
        return (
            False,
            f"conflicted agy pid {pane.agy_pid} was never bound (pending={pending_state!r})",
        )
    if bind_state == "not-genuine":
        return verify_upgraded_agy_session(env, home, pane.agy_pid, conversation)
    return False, f"bind state {bind_state!r} does not admit Holy fallback"


def run_holy_fallback(
    event: str,
    payload: dict,
    conversation: str,
    raw_env: dict[str, str],
    pane: Pane,
    bind_state: str,
    record: dict,
) -> None:
    """Publish Holy's pane state, model and watcher only, without agent-do identity or scripts (mn-b718c3)."""
    if not PANE_WRITES.get(event):
        return
    home = agent_do_home(raw_env)
    if home is None:
        record["holy_fallback"] = "refused: neither AGENT_DO_HOME nor HOME is set"
        return
    allowed, why = authorize_holy_fallback(
        raw_env, home, pane, bind_state, conversation
    )
    record["holy_fallback"] = why if allowed else f"refused: {why}"
    if not allowed:
        return
    tool = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = tool.get("name") if isinstance(tool.get("name"), str) else ""
    arguments = tool.get("args") if isinstance(tool.get("args"), dict) else {}

    def withheld(what: str) -> None:
        if pane.lost:
            line = f"{what} withheld: {pane.lost}"
            if line not in record.setdefault("holy", []):
                record["holy"].append(line)

    def state(lifecycle: str, reason: str) -> None:
        if holy_state(raw_env, pane, lifecycle, reason, conversation):
            record.setdefault("holy", []).append(f"{lifecycle}/{reason}")
        elif pane.lost:
            withheld(f"{lifecycle}/{reason}")
        else:
            record.setdefault("holy", []).append(
                "no helper"
                if holy_helper(raw_env) is None
                else f"{lifecycle}/{reason}: the helper did not run"
            )

    def model() -> None:
        if not holy_model(pane, payload.get("modelName")):
            withheld("model")

    if event == "SessionStart":
        state("idle", "session-start")
        model()
        return
    if event == "PreInvocation":
        model()
        prompt = (
            payload.get("lastUserInput")
            if isinstance(payload.get("lastUserInput"), str)
            else ""
        )
        if not is_new_prompt(home, conversation, prompt, payload.get("invocationNum")):
            return
        state("working", "user-prompt")
        return
    if event == "PostToolUse":
        state("working", "tool-complete")
        if tool_name == SCHEDULE_TOOL and not holy_watcher(pane, arguments):
            withheld("watcher")
        return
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
        if failed:
            state("failed", "turn-failed")
        elif canceled:
            state("idle", "user-canceled")
        else:
            state("finished", "turn-finished")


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
    """Everything after the bind, for one event of a bound conversation.

    `pane` is what `verify_pane` returned for this hook: the session's own
    pane, or None. Returns the reply to print, or None for the adapter's
    neutral one. `record` is the adapter's trace line; what was published to
    Holy goes on it.
    """
    env = session_env(root, cleared, pane)
    home = Path(
        env.get("AGENT_DO_HOME")
        or (Path(env.get("HOME") or "~").expanduser() / ".agent-do")
    )
    base = {"session_id": conversation, "cwd": str(cwd)}
    tool = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = tool.get("name") if isinstance(tool.get("name"), str) else ""
    arguments = tool.get("args") if isinstance(tool.get("args"), dict) else {}

    def withheld(what: str) -> None:
        """The trace line for a write that was not made because the pane is no longer this session's."""
        if pane is not None and pane.lost:
            line = f"{what} withheld: {pane.lost}"
            if line not in record.setdefault("holy", []):
                record["holy"].append(line)

    def state(lifecycle: str, reason: str) -> None:
        if pane is None:
            return
        if holy_state(env, pane, lifecycle, reason, conversation):
            record.setdefault("holy", []).append(f"{lifecycle}/{reason}")
        elif pane.lost:
            withheld(f"{lifecycle}/{reason}")
        else:
            record.setdefault("holy", []).append(
                "no helper"
                if holy_helper(env) is None
                else f"{lifecycle}/{reason}: the helper did not run"
            )

    def model() -> None:
        if pane is not None and not holy_model(pane, payload.get("modelName")):
            withheld("model")

    if event == "SessionStart":
        state("idle", "session-start")
        model()
        name, seconds = SESSION_START_HOOK
        answer = run_script(
            root, name, seconds, dict(base, hook_event_name="SessionStart"), cwd, env
        )
        return inject([context_of(answer)]) or None

    if event == "PreInvocation":
        model()
        prompt = (
            payload.get("lastUserInput")
            if isinstance(payload.get("lastUserInput"), str)
            else ""
        )
        if not is_new_prompt(home, conversation, prompt, payload.get("invocationNum")):
            return None
        state("working", "user-prompt")
        claude = dict(base, hook_event_name="UserPromptSubmit", prompt=prompt)
        contexts = [
            context_of(run_script(root, name, seconds, claude, cwd, env))
            for name, seconds in PROMPT_HOOKS
        ]
        return inject(contexts) or None

    if event == "PreToolUse":
        if tool_name in ("read_file", "edit_file", "write_file"):
            path = arguments.get("Path") or arguments.get("path") or arguments.get("file_path") or ""
            claude = dict(base, hook_event_name="PreToolUse",
                          tool_name={"read_file": "Read", "edit_file": "Edit", "write_file": "Write"}[tool_name],
                          tool_input={"file_path": path})
            contexts = [context_of(run_script(root, name, seconds, claude, cwd, env))
                        for name, seconds in FILE_HOOKS]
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
        state("working", "tool-complete")
        if (
            tool_name == SCHEDULE_TOOL
            and pane is not None
            and not holy_watcher(pane, arguments)
        ):
            withheld("watcher")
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
                for name, seconds in EDIT_HOOKS:
                    run_script(root, name, seconds, claude, cwd, env)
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
                STOP_HOOKS, ("coord-continuation",)
            ):
                answer = run_script(root, name, seconds, claude, cwd, env)
                message = context_of(answer)
                if answer.get("decision") == "block" or message:
                    state("working", why_continue)
                    return {
                        "decision": "continue",
                        "reason": message
                        or "agent-do has something for this session before it stops",
                    }
        if failed:
            state("failed", "turn-failed")
        elif canceled:
            state("idle", "user-canceled")
        else:
            state("finished", "turn-finished")
        return None

    return None

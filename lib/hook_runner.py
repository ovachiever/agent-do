"""Run agent-do's hook scripts for a runtime that does not speak Claude's hook contract.

The scripts in `hooks/claude/` are the one implementation. An adapter
(`hooks/antigravity/`, `hooks/opencode/`) translates its runtime's events into
their payloads, runs them through here, and translates the answers back. This
module holds what the adapters share: which scripts run on which event, the
environment they run in, and whose terminal pane the session is in.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

# The scripts an adapter runs, by event, with the timeout each one is registered
# with for Claude Code (install.sh, CLAUDE_SETTINGS_SPECS). They
# are the same files; giving one less time here than it has there would change
# what it does. tests/test_antigravity_lifecycle.py holds this table to
# install.sh's.
SESSION_START_HOOK = ("agent-do-session-start.sh", 10)
PROMPT_HOOKS = (
    ("agent-do-coord-doorbell.py", 5),
    ("agent-do-prompt-router.py", 10),
    ("agent-do-zpc-trigger.py", 10),
    ("agent-do-prose-lint.py", 5),
    ("agent-do-touch-ledger.py", 5),
)
COMMAND_HOOKS = (("agent-do-pretooluse-check.py", 5), ("agent-do-zpc-trigger.py", 5), ("agent-do-touch-ledger.py", 5))
EDIT_HOOKS = (
    ("agent-do-touch-ledger.py", 5),
    ("agent-do-design-check.py", 5),
    ("agent-do-prose-lint.py", 10),
)
# After a shell command: the prose ledger records documents the command wrote
# (redirects, generators, export folders) so the Stop gate can check them.
SHELL_POST_HOOKS = (("agent-do-prose-lint.py", 10), ("agent-do-touch-ledger.py", 5))
FILE_HOOKS = (("agent-do-zpc-trigger.py", 5), ("agent-do-touch-ledger.py", 5))
STOP_HOOKS = (
    ("agent-do-coord-doorbell.py", 5),
    ("agent-do-design-stop-gate.py", 5),
    ("agent-do-prose-stop-gate.py", 30),
    ("agent-do-hygiene-stop-gate.py", 30),
)
# Why each Stop hook may ask a turn to go on, in STOP_HOOKS order. Only an
# explicit `decision: "block"` continues a turn; a receipt (`systemMessage`)
# without one never does, so a clean waiver cannot loop the agent.
STOP_HOOK_PURPOSES = ("coord-continuation", "design-audit-gate", "prose-lint-gate", "hygiene-gate")
SESSION_END_HOOK = ("agent-do-coord-stop.sh", 10)
PULSE_HOOK = ("agent-do-pulse-record.sh", 5)

# One read of the process table or of tmux. Local, and never waited on longer.
FACT_BUDGET_SECONDS = 2

_runtime_registry = json.loads((Path(__file__).resolve().parent / "runtimes.json").read_text())
if _runtime_registry["contract"] != "agent-do-runtimes/1":
    raise ValueError("Unsupported runtime registry")
AGENT_RUNTIMES = {
    executable for runtime in _runtime_registry["runtimes"].values()
    for executable in runtime["executables"]
}

# Runtimes that run a session in a child of their own terminal process.
CHILD_SERVER_RUNTIMES = {"opencode"}

PANE_ID = re.compile(r"%[0-9]+\Z")
# A pane's terminal as tmux names it. It is written into a tmux comparison, so
# nothing that could end or split one is taken for a terminal.
PANE_TTY = re.compile(r"/dev/[A-Za-z0-9/]+\Z")


# --- the session's children -------------------------------------------------


def session_env(
    root: Path, cleared: dict[str, str], pane: "Pane | None", runtime: str
) -> dict[str, str]:
    """The environment of a script an adapter runs for its session.

    `cleared` is the adapter's own child environment: this process's, without
    any variable a launcher must clear. A pane is passed on only when it was
    verified; otherwise `TMUX` and `TMUX_PANE` are removed too, so no child
    records or writes a pane this session does not own.
    """
    env = dict(cleared)
    env["AGENT_DO_HOOK_RUNTIME"] = runtime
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
        runtime_pid: int = 0,
        runtime_started: str = "",
        lost: str = "",
    ) -> None:
        self.tmux = tmux
        self.socket = socket
        self.pane_id = pane_id
        self.server_pid = server_pid
        self.pane_pid = pane_pid
        self.pane_tty = pane_tty
        self.runtime_pid = runtime_pid
        self.runtime_started = runtime_started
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


def verify_pane(
    env: dict[str, str], hook_pid: int, executable: str
) -> tuple[Pane | None, str]:
    """The pane this session runs in, or why none is taken to be its own.

    `executable` is the runtime's own process name. OpenCode runs a session in
    a child of the process that holds the terminal, under the same name, so a
    parent of the same name is the same runtime and the outermost of that
    unbroken run is the one measured. An `agy` beneath another `agy` is a
    nested session instead, and stays refused.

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
        (index for index, row in enumerate(chain) if row["name"] == executable), None
    )
    if position is None:
        return None, f"no {executable} process is above this hook"
    between = [
        row["name"] for row in chain[1:position] if row["name"] in AGENT_RUNTIMES
    ]
    if between:
        return (
            None,
            f"another agent runtime ({between[0]}) is between this hook and {executable}",
        )
    if executable in CHILD_SERVER_RUNTIMES:
        while position + 1 < len(chain) and chain[position + 1]["name"] == executable:
            position += 1
    holder = chain[position]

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
        not holder["tty"]
        or holder["tty"] in ("??", "-")
        or f"/dev/{holder['tty']}" != facts["pane_tty"]
    ):
        return (
            None,
            f"{executable} (pid {holder['pid']}) runs on terminal {holder['tty'] or 'none'}, and pane {pane_id} is {facts['pane_tty']}",
        )
    if not PANE_TTY.match(facts["pane_tty"]) or not facts["pane_pid"].isdigit():
        return (
            None,
            f"tmux did not name a terminal and a process for pane {pane_id} ({facts['pane_tty']!r}, {facts['pane_pid']!r})",
        )
    # The binding: this server, this pane's process and terminal, this runtime process.
    bound = Pane(
        tmux,
        socket,
        pane_id,
        server_pid=server_pid,
        pane_pid=facts["pane_pid"],
        pane_tty=facts["pane_tty"],
        runtime_pid=holder["pid"],
        runtime_started=holder["lstart"],
    )
    above = chain[position + 1 :]
    pane_position = next(
        (
            index
            for index, row in enumerate(above)
            if str(row["pid"]) == facts["pane_pid"]
        ),
        None,
    )
    if str(holder["pid"]) == facts["pane_pid"]:
        return (
            bound,
            f"pane {pane_id} on {socket}: {executable} (pid {holder['pid']}) is the pane's own process",
        )
    if pane_position is None:
        return (
            None,
            f"the process of pane {pane_id} (pid {facts['pane_pid']}) is not above {executable} (pid {holder['pid']})",
        )
    # Everything from the holder's parent up to and including the pane's own process:
    # a pane whose command is another agent's runtime is that agent's pane.
    outer = [
        row["name"]
        for row in above[: pane_position + 1]
        if row["name"] in AGENT_RUNTIMES
    ]
    if outer:
        return (
            None,
            f"{executable} (pid {holder['pid']}) was started beneath {outer[0]} in pane {pane_id}; the pane is that session's",
        )
    return (
        bound,
        f"pane {pane_id} on {socket}: {executable} (pid {holder['pid']}) runs on its terminal beneath its process",
    )


# --- coord ------------------------------------------------------------------

# One coord call on the prompt path, between two 5-second scripts.
WAKE_BUDGET_SECONDS = 4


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
            timeout=WAKE_BUDGET_SECONDS,
            check=False,
        )
        if result.returncode == 0:
            guidance = json.loads(result.stdout).get("watch_guidance")
            return guidance if isinstance(guidance, str) else ""
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return ""

#!/usr/bin/env python3
"""An Antigravity CLI session is the conversation its own hook bound to the agy process (mn-9c9959).

Real coord, real manna, real hook adapter, isolated estate. The runtimes are
stand-ins: a shell reached through a symlink named `agy`, `claude` or `codex`,
so the process table shows that name exactly as it shows the real executable,
with a request loop running beneath it the way tool-call shells run beneath a
runtime. Every identity question is asked from a child of such a process, and
every answer comes from the binaries under test.

The stand-in starts its children the two ways the real `agy` was measured to
(agy 1.5.9, 2026-11-16, sandbox on and off): a hook is a plain child in the
runtime's own process session with a pipe on stdin, and a tool command is the
leader of a new session, carrying the conversation id in
`ANTIGRAVITY_CONVERSATION_ID`. `Runtime.hook` is the first shape and
`Runtime.run` the second, so a test that sends a hook's payload through `run`
is exactly a command an agent ran.

A bind is taken only from a process that runs the Antigravity CLI's signed
code and holds Antigravity's presence lock for the conversation, both read
from the kernel. A stand-in is /bin/bash under another name, so this suite's
own agent-do home says so (`trust_stand_ins`): its trust record names bash's
code requirement and a state directory of the suite's, and each stand-in holds
open the presence locks of the conversations it is told it runs (`runs=`).
The record sits beside the suite's own identity key; nothing outside this
suite's AGENT_DO_HOME trusts a shell. A stand-in started from another shell
(`image=`) is what a process merely named `agy` is to a real installation.

A stand-in proves what agent-do does given a process named `agy` that hands
its hooks a `conversationId`. It does not prove what `agy` itself does; that
needs a run of the real CLI.

Scenarios:
  1. fixture truth: the stand-ins are named what they claim, and the launch
     contract (lib/launch-identity.json) lists what the code reads
  2. absent native identity: under agy with no hook run, Manna refuses (exit
     2) with or without a terminal on stdin, and coord keys the session to
     the agy process, unbound
  3. bind and repeated tools: one conversation, one Manna label and proof and
     one coord session across calls; claim, read, release, close; a drop
     addressed to the item reaches it; pulse events land without disturbing
     the anchor, the runtime or the proof
  4. two conversations are two actors
  5. nested launch under Claude and under Codex with everything the launcher
     left in the environment: the child is never the parent, before or after
     its hook runs, and the parents keep resolving as themselves
  6. a runtime started beneath agy: a process named `claude` beneath an agy
     process is refused the environment's session and the operator's, with
     or without a terminal or a marker, as a session and as a command of a
     bound session; another `agy` beneath agy binds nothing and is nobody;
     a complete explicit Manna pin is a credential under every runtime and
     still identifies a scripted lane there. To coord it is named by its
     proof and by nothing it says: a session it names must already carry
     that proof (another's, one with no proof, one with no record and a
     store that cannot be read are all refused), and naming none it is the
     session coord minted for the proof, which no pin can choose
  7. resume: a new agy process whose hook names the same conversation is the
     same actor, whether SessionStart or PreInvocation fires first
  8. reused pane and recycled pid: a new process inherits nothing
  9. wrong proof: a label is not a credential, a non-UUID is never bound, and
     only the nearest agy process binds
 10. the terminal sandbox: a shell that carries agy's marker and has no agent
     runtime visible above it is refused an identity by Manna and by coord,
     with or without a terminal, whatever else its environment says
 19. an unseen ancestry: a command beneath a bound agy that keeps `ps` from
     starting (a process limit in its own shell) is unverified with agy's
     marker and nobody without it, on a terminal and on a pipe. It is never
     the operator, though agy gave it a terminal, and no claim moves; an
     ordinary terminal with nothing above it still is the operator
 11. two conversations and one process: the first verified root survives
     later hooks unchanged, including when both presence locks are open;
     only normalized-valid root markers acquire its identity
 12. only a hook binds: a command an agent runs cannot bind another live
     conversation's id (piped, on a terminal, with the victim's marker, or
     through the adapter), cannot name it in a pulse payload, and leaves its
     own identity and the victim's claim, binding and presence unchanged
 13. mixed versions: beneath agy, coord acts only on a Manna answer stated
     under the identity contract and consistent with the process it found;
     an older Manna's success, a malformed answer, an unknown contract, an
     inconsistent one, or an explicit pin the caller does not hold are all
     refused (exit 2) and never resolve the launching session
 18. a made-up home: a command that points AGENT_DO_HOME or HOME at a
     directory holding a binding of its own, naming another conversation,
     gets that conversation's label from Manna under a key nobody else has
     and nothing with it: no claim moves, and coord refuses to read or
     write as that session, because the session's record carries another
     proof. The same for a subagent that makes a clean binding naming its
     parent
 16. a pin under the lock: in process, a pinned caller that was let in is
     refused at the next write when its record is no longer its own, by a
     writer that never registers, with the store lock taken; a caller
     resolved as a conversation is held to its record's proof the same way;
     nobody else is held to anything
 15. one conversation is one process at a time: while the process a
     conversation is bound to still runs, a second process really running
     it binds nothing and is nobody (the conversation is on its record as
     named and not taken); once the first has ended, the second takes it,
     which is a resume
 14. what a hook may name: a process merely named `agy` binds nothing even
     when it holds the conversation's lock open; a trusted runtime binds
     only a conversation it is itself running, and a failed nomination
     does not reserve the root
 17. a subagent beside its parent: all five hook types leave the parent's
     binding, claims, presence and pulse unchanged; six unmatched marker
     shapes refuse Manna/Coord mutations while ordinary shells work; the
     parent's exact identity and authority survive, and an unverified
     subagent nomination before the root cannot reserve that binding

Nothing here touches the developer's repositories or $HOME.
"""

from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "test_git_integration.py"

_spec = importlib.util.spec_from_file_location("git_integration_fixtures", FIXTURES)
assert _spec is not None and _spec.loader is not None
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

require = fx.require
COORD = fx.COORD
MANNA = fx.MANNA
HOOK = ROOT / "hooks" / "antigravity" / "agent-do-antigravity-hook.py"
CONTRACT = ROOT / "lib" / "launch-identity.json"
NEEDS_AUTHORIZATION = 2
MODEL = "gemini-3.6-flash-medium"

# Every name the launch contract tells a launcher to clear.
CONTRACT_CLEAR = [
    "MANNA_SESSION_ID",
    "MANNA_SESSION_TOKEN",
    "CODEX_THREAD_ID",
    "DROID_SESSION_ID",
    "FACTORY_SESSION_ID",
    "CURSOR_SESSION_ID",
    "AMP_THREAD_ID",
    "AMP_CURRENT_THREAD_ID",
    "CLAUDE_THREAD_ID",
    "CLAUDE_SESSION_ID",
    "CLAUDE_AGENT_ID",
    "CLAUDE_CODE_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "OPENCODE",
    "OPENCODE_CLIENT",
    "AGENT_DO_COORD_SESSION",
    "AGENT_DO_COORD_PID",
    "AGENT_DO_COORD_PID_START",
    "AGENT_DO_COORD_RUNTIME",
    "AGENT_DO_COORD_MODEL",
    "AGENT_DO_COORD_ANCHOR_NAMES",
    "CLAUDECODE",
    "ANTIGRAVITY_CONVERSATION_ID",
    "AGENT_DO_HOOK_RUNTIME",
]
MARKER = "ANTIGRAVITY_CONVERSATION_ID"
EXPLICIT_PIN = {"MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"}

# What the stand-in runtime really is, as a code-signing requirement, and a
# shell that is not that: the image of a process merely named `agy`.
STAND_IN_IMAGE = "/bin/bash"
STAND_IN_REQUIREMENT = 'identifier "com.apple.bash" and anchor apple'
IMPOSTOR_IMAGE = "/bin/zsh"
# Shells open descriptors 3 to 9 by number: the most conversations one stand-in holds.
STAND_IN_LOCK_FDS = range(3, 10)


def trust_stand_ins(base: dict[str, str], root: Path) -> Path:
    """Make this suite's agent-do home trust its stand-in `agy`; returns the stand-in state directory.

    Written to `$AGENT_DO_HOME/manna/host-runtimes.json`, beside the suite's
    own session identity key. An installation's record (or its absence) names
    the signed Antigravity CLI and `~/.gemini/antigravity-cli`.
    """
    app = root / "antigravity-state"
    (app / "presence").mkdir(parents=True, exist_ok=True)
    record = Path(base["AGENT_DO_HOME"]) / "manna" / "host-runtimes.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "antigravity": {
                    "code_requirement": STAND_IN_REQUIREMENT,
                    "app_data_dir": str(app),
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    Runtime.presence_dir = app / "presence"
    return app


# The request loop beneath a stand-in runtime: one JSON request per line, run
# as this process's child, so everything it runs has the runtime above it.
RUNTIME_SCRIPT = r"""
import json, os, pty, subprocess, sys

def row(pid):
    out = subprocess.run(["ps", "-o", "pid=,ppid=,comm=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    parts = out.split(None, 2)
    return (int(parts[0]), int(parts[1]), os.path.basename(parts[2].strip()).lstrip("-")) if len(parts) == 3 else None

def lstart(pid):
    return subprocess.run(["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True).stdout.strip()

stop_at = int(os.environ.get("FIXTURE_TEST_PID", "1"))
chain, pid = [], os.getpid()
while pid > 1 and pid != stop_at:
    found = row(pid)
    if found is None:
        break
    chain.append({"pid": found[0], "name": found[2], "lstart": lstart(found[0])})
    pid = found[1]
print(json.dumps({"hello": True, "pid": os.getpid(), "chain": chain}), flush=True)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("exit"):
        break
    env = dict(os.environ)
    env.update(req.get("env") or {})
    for name in req.get("unset") or []:
        env.pop(name, None)
    # A hook stays in the runtime's session; a tool command leads a new one.
    own_session = not req.get("hook")
    if req.get("pty"):
        master, slave = pty.openpty()
        try:
            proc = subprocess.run(req["argv"], env=env, cwd=req.get("cwd"), stdin=slave, capture_output=True, text=True, start_new_session=own_session)
        finally:
            os.close(slave)
            os.close(master)
    else:
        proc = subprocess.run(req["argv"], env=env, cwd=req.get("cwd"), input=req.get("stdin", ""), capture_output=True, text=True, start_new_session=own_session)
    print(json.dumps({"code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}), flush=True)
"""


class Runtime:
    """A stand-in runtime process tree, outermost name first: ["agy"], or ["claude", "agy"] for agy launched by Claude.

    `runs` are the conversations its `agy` process is running: the process
    holds their presence locks open, as the real one does, and its commands
    carry the first one's id in the marker. `image` is the shell behind the
    names; anything but the default is not the runtime this suite trusts.
    """

    started: list["Runtime"] = []
    presence_dir: Path | None = None

    def __init__(
        self,
        root: Path,
        env: dict[str, str],
        chain: list[str],
        label: str,
        *,
        runs: list[str] | None = None,
        image: str = STAND_IN_IMAGE,
    ) -> None:
        Runtime.started.append(self)
        bindir = root / (
            "runtime-bin"
            if image == STAND_IN_IMAGE
            else f"runtime-bin-{Path(image).name}"
        )
        bindir.mkdir(exist_ok=True)
        for name in chain:
            link = bindir / name
            if not link.exists():
                # A symlink keeps the name in the process table; a copy of a
                # platform binary is refused by macOS.
                link.symlink_to(image)
        script = root / "runtime-loop.py"
        if not script.exists():
            script.write_text(RUNTIME_SCRIPT, encoding="utf-8")
        work = root / f"runtime-{label}"
        work.mkdir()
        runs = list(runs or [])
        holds = closes = ""
        if runs:
            require(
                Runtime.presence_dir is not None,
                "trust_stand_ins ran before a stand-in was told what it runs",
            )
            require(
                len(runs) <= len(STAND_IN_LOCK_FDS),
                f"a stand-in holds at most {len(STAND_IN_LOCK_FDS)} presence locks: {runs}",
            )
            for fd, conversation in zip(STAND_IN_LOCK_FDS, runs):
                lock = Runtime.presence_dir / f"{conversation}.lock"
                lock.touch()
                holds += f'exec {fd}<"{lock}"\n'
                # The real agy does not hand its lock to what it starts.
                closes += f" {fd}<&-"
        # Innermost first: each level's shell runs the next and then exits
        # with its status, so no shell replaces itself with its child.
        inner = f'"{sys.executable}" "{script}"'
        for depth in range(len(chain) - 1, -1, -1):
            level = work / f"level-{depth}.sh"
            if chain[depth] == "agy":
                level.write_text(f"{holds}{inner}{closes}; exit $?\n", encoding="utf-8")
            else:
                level.write_text(f"{inner}; exit $?\n", encoding="utf-8")
            inner = f'"{bindir / chain[depth]}" "{level}"'
        launch_env = dict(env)
        launch_env["FIXTURE_TEST_PID"] = str(os.getpid())
        self.label = label
        self.chain_names = chain
        self.bindir = bindir
        self.proc = subprocess.Popen(
            [str(bindir / chain[0]), str(work / "level-0.sh")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=launch_env,
            bufsize=1,
        )
        assert self.proc.stdin is not None and self.proc.stdout is not None
        hello = json.loads(self.proc.stdout.readline())
        self.loop_pid: int = hello["pid"]
        self.ancestors: list[dict] = hello["chain"]
        # agy puts the conversation id in the environment of every command
        # it runs, hook installed or not, so `run` does the same.
        self.conversation: str | None = runs[0] if runs else None

    def named(self, name: str) -> dict:
        """The nearest process above the request loop with this name."""
        found = next((entry for entry in self.ancestors if entry["name"] == name), None)
        require(
            found is not None,
            f"{self.label}: a process named {name} is above the request loop: {self.ancestors}",
        )
        return found

    def _ask(self, request: dict) -> dict:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def run(
        self,
        argv: list,
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        unset: list[str] | None = None,
        stdin: str = "",
        pty: bool = False,
        hook: bool = False,
        conversation: str | None = None,
    ) -> dict:
        """Run argv beneath the runtime the way agy runs a tool command: in a session of its own.

        `conversation` is the conversation whose command this is (its id goes
        in the marker, as agy sets it); by default the one this process's
        first hook named. `unset=[MARKER]` runs a command that carries none.
        `hook=True` is the other shape, a child in the runtime's own session.
        """
        merged = dict(env or {})
        carried = conversation or self.conversation
        if carried and MARKER not in merged:
            merged[MARKER] = carried
        return self._ask(
            {
                "argv": [str(a) for a in argv],
                "env": merged,
                "unset": unset or [],
                "cwd": str(cwd),
                "stdin": stdin,
                "pty": pty,
                "hook": hook,
            }
        )

    def json(
        self,
        argv: list,
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        what: str,
        **shape,
    ) -> dict:
        result = self.run(argv, cwd=cwd, env=env, **shape)
        require(
            result["code"] == 0,
            f"{what}: {' '.join(str(a) for a in argv)} failed ({result['code']}): {result['stdout']}{result['stderr']}",
        )
        return json.loads(result["stdout"])

    def ok(
        self,
        argv: list,
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        what: str,
        **shape,
    ) -> str:
        result = self.run(argv, cwd=cwd, env=env, **shape)
        require(
            result["code"] == 0,
            f"{what}: {' '.join(str(a) for a in argv)} failed ({result['code']}): {result['stdout']}{result['stderr']}",
        )
        return result["stdout"]

    def hook(
        self, event: str, payload: dict, *, cwd: Path, env: dict[str, str] | None = None
    ) -> dict:
        """Run the adapter the way agy runs a hook: in the runtime's own session, the event as its argument, the payload on stdin."""
        named = payload.get("conversationId")
        merged = dict(env or {})
        if isinstance(named, str) and named and MARKER not in merged:
            # agy sets the marker for its hooks too (observed); nothing reads it there.
            merged[MARKER] = named
        result = self.run(
            [sys.executable, HOOK, event],
            cwd=cwd,
            env=merged,
            stdin=json.dumps(payload),
            hook=True,
        )
        require(
            result["code"] == 0, f"the hook never fails the session ({event}): {result}"
        )
        return json.loads(result["stdout"])

    def end(self) -> None:
        if self.proc.poll() is None:
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.write(json.dumps({"exit": True}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=10)
            except Exception:
                self.proc.terminate()
                self.proc.wait()


def seed_named_pin(
    estate: fx.Estate,
    root: Path,
    pinned: fx.Session,
    *,
    coord_session: str | None = None,
) -> None:
    """Register an intentional named row where that first contact is allowed.

    These scenarios need a preexisting named row, then test whether agy can
    use it. Claude permits that setup; Codex holds names to an existing proof.
    The fixture owns this caller so whoever launches the suite cannot choose
    which of those rules its setup encounters.
    """
    env = dict(pinned.env)
    if coord_session is not None:
        env["AGENT_DO_COORD_SESSION"] = coord_session
    caller = Runtime(root, env, ["claude"], f"seed-{pinned.name}")
    try:
        caller.named("claude")
        caller.json(
            [COORD, "touch", "--json"], cwd=estate.primary, what=f"seed {pinned.name}"
        )
    finally:
        caller.end()


def payload(conversation: str, cwd: Path, event: str, **extra) -> dict:
    """The documented hook input (https://antigravity.google/docs/hooks/, common fields plus hookEventName and cwd)."""
    brain = f"~/.gemini/antigravity-cli/brain/{conversation}"
    body = {
        "conversationId": conversation,
        "workspacePaths": [str(cwd)],
        "transcriptPath": f"{brain}/.system_generated/logs/transcript.jsonl",
        "artifactDirectoryPath": brain,
        "modelName": MODEL,
        "hookEventName": event,
        "cwd": str(cwd),
    }
    body.update(extra)
    return body


def compact(value: str, length: int) -> str:
    return "".join(ch for ch in value if ch.isalnum()).lower()[:length]


def label_for(conversation: str) -> str:
    return f"antigravity-{compact(conversation, 16)}"


def agent_for(conversation: str) -> str:
    return f"session-{compact(conversation, 12)}"


def coord_dir(estate: fx.Estate) -> Path:
    git_dir = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=str(estate.primary),
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=str(estate.primary),
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    control = (estate.primary / common).resolve() / "agent-do"
    directory = (
        control / "coord-canonical"
        if (control / "coord-project.json").exists()
        else (estate.primary / git_dir).resolve() / "agent-do" / "coord"
    )
    return directory


def record(estate: fx.Estate, agent_id: str) -> dict:
    agents = json.loads(
        (coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
    )["agents"]
    require(
        agent_id in agents, f"coord carries a record for {agent_id}: {sorted(agents)}"
    )
    return agents[agent_id]


def wait_for_record(
    estate: fx.Estate, agent_id: str, predicate, *, what: str, timeout: float = 30.0
) -> dict:
    """A presence field the backgrounded hook write carries (the model) lands a moment after the hook returns."""
    deadline = time.monotonic() + timeout
    rec: dict = {}
    while time.monotonic() < deadline:
        try:
            rec = (
                json.loads(
                    (coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
                )["agents"].get(agent_id)
                or {}
            )
        except (OSError, json.JSONDecodeError):
            rec = {}
        if rec and predicate(rec):
            return rec
        time.sleep(0.1)
    raise AssertionError(
        f"{what}: the record for {agent_id} never matched within {timeout:g}s: {rec}"
    )


def wait_for_pulse(
    estate: fx.Estate, agent_id: str, predicate, *, what: str, timeout: float = 30.0
) -> dict:
    """Wait for the row produced through the adapter and lifecycle hooks."""
    path = coord_dir(estate) / "pulse.json"
    deadline = time.monotonic() + timeout
    row: dict = {}
    while time.monotonic() < deadline:
        if path.exists():
            try:
                row = (
                    json.loads(path.read_text(encoding="utf-8"))
                    .get("pulse", {})
                    .get(agent_id)
                    or {}
                )
            except json.JSONDecodeError:
                row = {}
            if row and predicate(row):
                return row
        time.sleep(0.1)
    raise AssertionError(
        f"{what}: the pulse row for {agent_id} never matched within {timeout:g}s: {row}"
    )


def working_directories() -> dict[int, str]:
    """Every process's working directory that this user may see."""
    found: dict[int, str] = {}
    proc = Path("/proc")
    if (proc / "self" / "cwd").exists():
        for entry in proc.iterdir():
            if entry.name.isdigit():
                try:
                    found[int(entry.name)] = os.readlink(entry / "cwd")
                except OSError:
                    continue
        return found
    listing = subprocess.run(
        ["lsof", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True, check=False
    ).stdout
    pid = None
    for line in listing.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            found[pid] = line[1:]
    return found


def drain_background_writers(root: Path, timeout: float = 60.0) -> None:
    """Wait for the backgrounded hook writes to finish.

    The pulse hook backgrounds its coord call by design, and that call works
    in the estate. Leaving while one is still writing would race the
    cleanup of the directory it writes into.
    """
    prefix = str(root)
    deadline = time.monotonic() + timeout
    while True:
        busy = {
            pid: cwd
            for pid, cwd in working_directories().items()
            if pid != os.getpid() and cwd.startswith(prefix)
        }
        if not busy:
            return
        require(
            time.monotonic() < deadline,
            f"background writers were still working under {root} after {timeout:g}s: {busy}",
        )
        time.sleep(0.1)


def identity(runtime: Runtime, estate: fx.Estate, what: str, **shape) -> dict:
    return runtime.json(
        [MANNA, "identity", "--json"], cwd=estate.primary, what=what, **shape
    )


UNBOUND = "no Antigravity conversation is bound"
CONFLICTED = "has run more than one conversation"
NOT_A_HOOK = "this is a command, not a hook"
USAGE = "Usage:"
IDENTITY_CONTRACT = "manna-identity/1"


def refusal_state(text: str) -> str | None:
    """The state a structured refusal names (`identity --json` prints one JSON object)."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                answer = json.loads(line)
            except json.JSONDecodeError:
                continue
            resolution = answer.get("resolution") if isinstance(answer, dict) else None
            if (
                isinstance(resolution, dict)
                and resolution.get("contract") == IDENTITY_CONTRACT
            ):
                return resolution.get("state")
    return None


def refused(
    runtime: Runtime,
    estate: fx.Estate,
    argv: list,
    what: str,
    *,
    saying: str = UNBOUND,
    **kwargs,
) -> str:
    """Manna refused for the stated reason. An argument-parser error exits 2 as well, so the exit code alone proves nothing."""
    result = runtime.run(argv, cwd=estate.primary, **kwargs)
    text = result["stdout"] + result["stderr"]
    require(
        result["code"] == NEEDS_AUTHORIZATION and saying in text and USAGE not in text,
        f"{what}: expected exit {NEEDS_AUTHORIZATION} saying {saying!r}, got {result}",
    )
    return text


def denied(runtime: Runtime, estate: fx.Estate, verb: str, item: str, what: str) -> str:
    """An identified session was turned away from an item that is not its own."""
    result = runtime.run([MANNA, verb, item], cwd=estate.primary)
    text = result["stdout"] + result["stderr"]
    require(
        result["code"] != 0
        and "success: false" in text
        and USAGE not in text
        and UNBOUND not in text,
        f"{what}: expected manna to turn an identified session away from {item}, got {result}",
    )
    return text


def under_real_agy() -> bool:
    """True when this test itself runs beneath the Antigravity CLI, where no process can be the operator."""
    pid = os.getpid()
    while pid > 1:
        out = subprocess.run(
            ["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True
        ).stdout.split(None, 1)
        if len(out) != 2:
            return False
        if os.path.basename(out[1].strip()).lstrip("-").lower() == "agy":
            return True
        pid = int(out[0])
    return False


def fixture_truth(root: Path, base: dict[str, str]) -> None:
    nested = Runtime(root, base, ["claude", "agy"], "truth")
    names = [entry["name"] for entry in nested.ancestors]
    require(
        "agy" in names
        and "claude" in names
        and names.index("agy") < names.index("claude"),
        f"the stand-ins carry their names in the process table, agy nearest: {names}",
    )
    nested.end()
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    require(
        contract["contract"] == "launch-identity/2",
        f"the contract names its version: {contract.get('contract')}",
    )
    clear = [entry["name"] for entry in contract["clear"]]
    require(
        clear == CONTRACT_CLEAR,
        f"the contract's clear list is the one this suite exercises: {clear}",
    )
    require(contract["launcher_supplies"] == [], "a launcher supplies no identity")
    antigravity = contract["runtimes"]["antigravity"]
    require(
        antigravity["executable"] == "agy"
        and antigravity["resume"] == ["--conversation", "<conversation id>"],
        f"the Antigravity entry names its executable and resume: {antigravity}",
    )
    # Clear-list entries name a resolver or session-hook reader.
    coord_source = COORD.read_text(encoding="utf-8")
    manna_source = "".join(
        (ROOT / "tools" / "agent-manna" / "src" / name).read_text(encoding="utf-8")
        for name in ("main.rs", "host.rs")
    )
    hook_source = (ROOT / "lib/hook_identity.py").read_text(encoding="utf-8")
    for name in CONTRACT_CLEAR:
        require(
            name in coord_source or name in manna_source or name in hook_source,
            f"{name} is read by coord, manna or the session hooks",
        )
    print(
        f"  ok: stand-in process names {names}; contract {contract['contract']} clears {len(clear)} variables, supplies none"
    )


def absent_native_identity(
    estate: fx.Estate, root: Path, base: dict[str, str], conversation: str
) -> Runtime:
    label = "absent native identity"
    # The process is running a conversation; what is absent is the hook.
    runtime = Runtime(root, base, ["agy"], "alpha", runs=[conversation])
    agy = runtime.named("agy")
    item = estate.create(f"antigravity: {label}")

    message = refused(
        runtime, estate, [MANNA, "identity", "--json"], f"{label}: identity"
    )
    require(
        "Antigravity" in message
        and "--antigravity" in message
        and str(agy["pid"]) in message,
        f"{label}: the refusal names the runtime, its process and the remedy: {message}",
    )
    refused(runtime, estate, [MANNA, "claim", item], f"{label}: claim")
    require(
        estate.row(item)["status"] == "open",
        f"{label}: nothing was claimed: {estate.row(item)}",
    )

    # The operator's shape (a terminal on stdin, nothing pinned) is still not
    # the operator beneath agy: the terminal is the agent's.
    refused(
        runtime,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: identity with a terminal on stdin",
        pty=True,
    )
    refused(
        runtime,
        estate,
        [MANNA, "claim", item],
        f"{label}: claim with a terminal on stdin",
        pty=True,
    )
    require(
        estate.row(item)["status"] == "open",
        f"{label}: a terminal on stdin claimed nothing: {estate.row(item)}",
    )
    control = fx.operator_manna(
        ["identity", "--json"], cwd=estate.primary, env={**base, "MANNA_OPERATOR": "1"}
    )
    report = json.loads(control.stdout)
    if report.get("operator") is True:
        require(control.returncode == 0, "operator control succeeds")
    else:
        require(
            control.returncode == 2
            and "operator authority is refused beneath" in report.get("error", ""),
            f"agent-hosted terminal control must refuse operator authority: {report}",
        )

    # Reads need no identity.
    shown = runtime.json(
        [MANNA, "show", item, "--json"], cwd=estate.primary, what=f"{label}: show"
    )
    require(
        shown["issue"]["id"] == item,
        f"{label}: an unbound session still reads the board",
    )

    first = runtime.json(
        [COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami"
    )
    second = runtime.json(
        [COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami again"
    )
    require(
        first["runtime"] == "antigravity"
        and first["native_identity"]["status"] == "unbound"
        and first["native_identity"]["reason"],
        f"{label}: coord says the runtime and that nothing is bound, with the reason: {first}",
    )
    require(
        first["agent_id"] == second["agent_id"],
        f"{label}: one session per process, not per command: {first['agent_id']} vs {second['agent_id']}",
    )
    require(
        first["pid"] == agy["pid"]
        and first["anchor"] == "runtime"
        and first["anchor_verified"] is True
        and first["manna"] is None,
        f"{label}: keyed to the agy process, holding no Manna identity: {first}",
    )
    print(
        f"  ok: {label}: manna refused (exit {NEEDS_AUTHORIZATION}) with and without a terminal; coord {first['agent_id']} unbound on agy pid {agy['pid']}"
    )
    return runtime


def bind_and_repeat(
    estate: fx.Estate, other: fx.Session, runtime: Runtime, conversation: str
) -> str:
    label = "bind and repeated tools"
    agy = runtime.named("agy")
    reply = runtime.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    require(
        reply == {}, f"{label}: SessionStart replies with nothing to inject: {reply}"
    )

    answers = [identity(runtime, estate, f"{label}: identity {n}") for n in range(3)]
    require(
        all(
            a["session"] == label_for(conversation)
            and a["proof"] == answers[0]["proof"]
            and a["operator"] is False
            for a in answers
        ),
        f"{label}: every call is the same actor: {answers}",
    )
    host = answers[0]["host"]
    require(
        host["runtime"] == "antigravity"
        and host["conversation"] == conversation
        and host["pid"] == agy["pid"]
        and host["event"] == "SessionStart",
        f"{label}: the identity is the conversation bound to the agy process: {host}",
    )
    require(
        answers[0]["resolution"]
        == {"contract": IDENTITY_CONTRACT, "source": "host", "runtime": "antigravity"},
        f"{label}: the answer states how it was resolved, under the identity contract: {answers[0].get('resolution')}",
    )
    refused(
        runtime,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: missing marker",
        saying=MISMATCHED,
        unset=[MARKER],
    )
    proof = answers[0]["proof"]

    # The hook's own touch registered presence under the conversation, and
    # the model it reported followed with the backgrounded write.
    rec = wait_for_record(
        estate,
        agent_for(conversation),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: model",
    )
    require(
        rec["runtime"] == "antigravity"
        and rec["pid"] == agy["pid"]
        and rec["anchor"] == "runtime"
        and rec["anchor_verified"] is True
        and rec["identity_source"] == "antigravity:conversationId"
        and rec["identity_raw"] == conversation
        and rec["model"] == MODEL
        and rec["manna"]["proof"] == proof
        and rec["manna"]["session"] == label_for(conversation),
        f"{label}: the hook registered the session with its runtime, anchor, model and proof: {rec}",
    )
    whoami = [
        runtime.json(
            [COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami {n}"
        )
        for n in range(2)
    ]
    require(
        all(
            w["agent_id"] == agent_for(conversation)
            and w["runtime"] == "antigravity"
            and w["native_identity"]["status"] == "bound"
            and w["native_identity"]["conversation"] == conversation
            and w["manna"]["proof"] == proof
            for w in whoami
        ),
        f"{label}: tool calls resolve the same coord session: {whoami}",
    )

    # Claim, read, release, claim again, close.
    released = estate.create(f"antigravity: {label} (released)")
    closed = estate.create(f"antigravity: {label} (closed)")
    runtime.ok([MANNA, "claim", released], cwd=estate.primary, what=f"{label}: claim")
    row = estate.row(released)
    require(
        row["claimed_by"] == label_for(conversation)
        and row["claim_token_hash"] == proof,
        f"{label}: the claim carries the conversation's label and proof: {row}",
    )
    listed = runtime.run([MANNA, "list", "--status", "in_progress"], cwd=estate.primary)
    require(
        listed["code"] == 0 and released in listed["stdout"],
        f"{label}: the session reads its claim on the board: {listed}",
    )
    worker = runtime.json(
        [COORD, "worker", released, "--json"],
        cwd=estate.primary,
        what=f"{label}: worker",
    )
    require(
        agent_for(conversation) in json.dumps(worker)
        and "ambiguous" not in json.dumps(worker.get("session") or {}),
        f"{label}: coord resolves the item's worker to this session: {worker}",
    )
    runtime.ok(
        [MANNA, "abandon", released], cwd=estate.primary, what=f"{label}: abandon"
    )
    require(
        estate.row(released)["status"] == "open",
        f"{label}: the release reopened the row: {estate.row(released)}",
    )
    runtime.ok(
        [MANNA, "claim", closed], cwd=estate.primary, what=f"{label}: claim to close"
    )
    estate.external_commit(
        "src/antigravity.txt", "work\n", f"feat: antigravity lane\n\nManna: {closed}"
    )
    runtime.ok([MANNA, "done", closed], cwd=estate.primary, what=f"{label}: done")
    require(
        estate.row(closed)["status"] == "done",
        f"{label}: the session closed its own item: {estate.row(closed)}",
    )

    # A drop addressed to the item reaches the session by its claim proof.
    held = estate.create(f"antigravity: {label} (held)")
    runtime.ok([MANNA, "claim", held], cwd=estate.primary, what=f"{label}: claim held")
    note = estate.primary / "note.md"
    note.write_text("for the worker\n", encoding="utf-8")
    fx.coord_json(
        ["drop", "add", str(note), "--for-item", held, "--note", "read this"],
        cwd=estate.primary,
        env=other.env,
    )
    drops = runtime.json(
        [COORD, "drops", "--for-me", "--json"],
        cwd=estate.primary,
        what=f"{label}: drops",
    )
    mine = [d for d in drops["drops"] if d.get("path") == "note.md"]
    require(
        len(mine) == 1,
        f"{label}: the drop addressed to the item reached the Antigravity session: {drops}",
    )
    runtime.json(
        [COORD, "drop", "ack", mine[0]["id"], "--json"],
        cwd=estate.primary,
        what=f"{label}: ack",
    )
    interrupts = runtime.json(
        [COORD, "interrupts", "--json"], cwd=estate.primary, what=f"{label}: interrupts"
    )
    require(
        isinstance(interrupts.get("interrupts"), list),
        f"{label}: the session reads its interrupts: {interrupts}",
    )

    # The other events: neutral replies, pulse rows, nothing disturbed.
    agent = agent_for(conversation)
    reply = runtime.hook(
        "PreInvocation",
        payload(
            conversation,
            estate.primary,
            "PreInvocation",
            invocationNum=0,
            initialNumSteps=1,
            lastUserInput="Fix the failing unit test",
        ),
        cwd=estate.primary,
    )
    require(reply == {}, f"{label}: PreInvocation injects nothing: {reply}")
    wait_for_pulse(
        estate,
        agent,
        lambda r: r.get("latest_prompt") == "Fix the failing unit test"
        and r.get("turns") == 1,
        what=f"{label}: turn start",
    )
    tool = {
        "name": "run_command",
        "args": {"CommandLine": "npm test", "Cwd": str(estate.primary)},
        "id": "call-1",
    }
    reply = runtime.hook(
        "PreToolUse",
        payload(conversation, estate.primary, "PreToolUse", toolCall=tool, stepIdx=3),
        cwd=estate.primary,
    )
    require(
        reply == {"decision": "allow"},
        f"{label}: PreToolUse never gates a tool: {reply}",
    )
    wait_for_pulse(
        estate,
        agent,
        lambda r: r.get("activity") == "run_command" and r.get("status") == "working",
        what=f"{label}: tool start",
    )
    reply = runtime.hook(
        "PostToolUse",
        payload(
            conversation,
            estate.primary,
            "PostToolUse",
            toolCall=tool,
            stepIdx=3,
            error="",
        ),
        cwd=estate.primary,
    )
    require(reply == {}, f"{label}: PostToolUse replies with the empty object: {reply}")
    # A second model call in the same turn is not a second turn.
    runtime.hook(
        "PreInvocation",
        payload(
            conversation,
            estate.primary,
            "PreInvocation",
            invocationNum=1,
            initialNumSteps=5,
            lastUserInput="Fix the failing unit test",
        ),
        cwd=estate.primary,
    )
    reply = runtime.hook(
        "Stop",
        payload(
            conversation,
            estate.primary,
            "Stop",
            executionNum=1,
            terminationReason="model_stop",
            error="",
            fullyIdle=True,
        ),
        cwd=estate.primary,
    )
    require(
        reply == {"decision": "allow"}, f"{label}: Stop lets the agent stop: {reply}"
    )
    final = wait_for_pulse(
        estate,
        agent,
        lambda r: r.get("status") == "finished",
        what=f"{label}: turn end",
    )
    require(
        final.get("turns") == 1,
        f"{label}: one prompt is one turn however many model calls it took: {final}",
    )
    rec = record(estate, agent)
    require(
        rec["runtime"] == "antigravity"
        and rec["pid"] == agy["pid"]
        and rec["anchor_verified"] is True
        and rec["manna"]["proof"] == proof
        and rec["model"] == MODEL,
        f"{label}: pulse writes left the runtime, anchor, proof and model alone: {rec}",
    )
    again = identity(runtime, estate, f"{label}: identity after the turn")
    require(
        again["proof"] == proof and again["host"]["event"] == "SessionStart",
        f"{label}: rebinding the same conversation changed nothing: {again}",
    )
    print(
        f"  ok: {label}: {label_for(conversation)} / {agent} on agy pid {agy['pid']}; claimed, read, released and closed; drop delivered; pulse working -> finished in 1 turn"
    )
    return held


def two_conversations(
    estate: fx.Estate,
    root: Path,
    base: dict[str, str],
    first: Runtime,
    first_conversation: str,
    held: str,
) -> None:
    label = "two conversations"
    other_conversation = str(uuid.uuid4())
    second = Runtime(root, base, ["agy"], "beta", runs=[other_conversation])
    second.hook(
        "SessionStart",
        payload(other_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    a = identity(first, estate, f"{label}: first")
    b = identity(second, estate, f"{label}: second")
    require(
        a["session"] != b["session"]
        and a["proof"] != b["proof"]
        and b["session"] == label_for(other_conversation),
        f"{label}: two labels and two proofs: {a} {b}",
    )
    before = estate.row(held)
    for verb in ("abandon", "done"):
        denied(
            second,
            estate,
            verb,
            held,
            f"{label}: the second conversation cannot {verb} the first one's item",
        )
    require(
        estate.row(held) == before,
        f"{label}: the first conversation's claim is untouched: {estate.row(held)}",
    )

    first.json(
        [COORD, "focus", "set", "first lane", "--path", "src/first", "--json"],
        cwd=estate.primary,
        what=f"{label}: first focus",
    )
    second.json(
        [COORD, "focus", "set", "second lane", "--path", "src/second", "--json"],
        cwd=estate.primary,
        what=f"{label}: second focus",
    )
    shown = first.json(
        [COORD, "focus", "show", "--json"],
        cwd=estate.primary,
        what=f"{label}: first focus show",
    )
    require(
        (shown.get("focus") or {}).get("goal") == "first lane",
        f"{label}: each conversation keeps its own focus: {shown}",
    )
    second.end()
    print(
        f"  ok: {label}: {a['session']} and {b['session']} are separate actors; neither moved the other's claim or focus"
    )


def leaked_environment(
    parent_env: dict[str, str], parent: Runtime, parent_name: str
) -> dict[str, str]:
    """Everything the contract says to clear, still set to the launcher's values.

    The explicit pin is left out here: a complete pin is a credential by
    design and is exercised on its own below.
    """
    anchor = parent.named(parent_name)
    env = dict(parent_env)
    values = {
        "CODEX_THREAD_ID": parent_env.get(
            "CODEX_THREAD_ID", "019f0000-0000-7000-8000-00000000c0de"
        ),
        "CLAUDE_THREAD_ID": parent_env.get("CLAUDE_SESSION_ID", "leaked-claude-thread"),
        "CLAUDE_SESSION_ID": parent_env.get("CLAUDE_SESSION_ID", "leaked-claude-sid"),
        "CLAUDE_AGENT_ID": "leaked-claude-agent",
        "CLAUDE_CODE_SESSION_ID": parent_env.get(
            "CLAUDE_SESSION_ID", "leaked-claude-code-session"
        ),
        "OPENCODE_SESSION_ID": parent_env.get(
            "OPENCODE_SESSION_ID", "ses_leakedopencodeparent"
        ),
        "DROID_SESSION_ID": "leaked-droid-parent",
        "FACTORY_SESSION_ID": "leaked-factory-parent",
        "CURSOR_SESSION_ID": "leaked-cursor-parent",
        "AMP_THREAD_ID": "leaked-amp-parent",
        "AMP_CURRENT_THREAD_ID": "leaked-current-amp-parent",
        "OPENCODE": "1",
        "OPENCODE_CLIENT": "cli",
        "AGENT_DO_COORD_SESSION": parent_env.get(
            "AGENT_DO_COORD_SESSION", "leaked-coord-session"
        ),
        "AGENT_DO_COORD_PID": str(anchor["pid"]),
        "AGENT_DO_COORD_PID_START": anchor["lstart"],
        "AGENT_DO_COORD_RUNTIME": parent_name,
        "AGENT_DO_COORD_MODEL": "the-launcher-model",
        "AGENT_DO_HOOK_RUNTIME": parent_name,
        # The request loop sits between a tool and agy: naming it must not hide agy.
        "AGENT_DO_COORD_ANCHOR_NAMES": os.path.basename(sys.executable).lower(),
        "CLAUDECODE": "1",
        # An outer agy's marker, inherited: under this agy the binding decides.
        MARKER: "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f",
    }
    for name in CONTRACT_CLEAR:
        if name not in EXPLICIT_PIN:
            env[name] = values[name]
    return env


def nested_launch(
    estate: fx.Estate, root: Path, base: dict[str, str], parent_name: str
) -> None:
    label = f"agy launched by {parent_name}"
    parent_session = str(uuid.uuid4())
    if parent_name == "claude":
        # What the Claude session-start hook leaves in a lane's shells.
        parent_env = {
            **base,
            "CLAUDE_SESSION_ID": parent_session,
            "AGENT_DO_COORD_SESSION": parent_session,
            "CLAUDECODE": "1",
        }
        parent_label, parent_agent = (
            f"claude-{compact(parent_session, 16)}",
            f"session-{compact(parent_session, 12)}",
        )
    else:
        # Codex exports its thread id and nothing else.
        parent_env = {**base, "CODEX_THREAD_ID": parent_session}
        parent_label = parent_agent = f"codex-{compact(parent_session, 16)}"
    parent = Runtime(root, parent_env, [parent_name], f"{parent_name}-parent")
    parent_identity = identity(parent, estate, f"{label}: parent identity")
    require(
        parent_identity["session"] == parent_label and "host" not in parent_identity,
        f"{label}: the parent resolves from its environment as before: {parent_identity}",
    )
    require(
        parent_identity["resolution"]
        == {
            "contract": IDENTITY_CONTRACT,
            "source": "environment",
            "runtime": parent_name,
            "variable": "CLAUDE_SESSION_ID"
            if parent_name == "claude"
            else "CODEX_THREAD_ID",
        },
        f"{label}: and says which variable named it: {parent_identity.get('resolution')}",
    )
    parent_who = parent.json(
        [COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: parent whoami"
    )
    require(
        parent_who["agent_id"] == parent_agent
        and parent_who["runtime"] == parent_name
        and parent_who["pid"] == parent.named(parent_name)["pid"]
        and "native_identity" not in parent_who,
        f"{label}: the parent's coord session, runtime and anchor are unchanged: {parent_who}",
    )
    item = estate.create(f"antigravity: {label}")
    parent.ok([MANNA, "claim", item], cwd=estate.primary, what=f"{label}: parent claim")
    parent.json(
        [
            COORD,
            "focus",
            "set",
            f"{parent_name} lane",
            "--path",
            f"src/{parent_name}",
            "--json",
        ],
        cwd=estate.primary,
        what=f"{label}: parent focus",
    )
    claimed = estate.row(item)
    parent_record = record(estate, parent_agent)

    conversation = str(uuid.uuid4())
    child = Runtime(
        root,
        leaked_environment(parent_env, parent, parent_name),
        [parent_name, "agy"],
        f"{parent_name}-child",
        runs=[conversation],
    )
    agy = child.named("agy")

    def parent_untouched(stage: str) -> None:
        require(
            estate.row(item) == claimed,
            f"{label}, {stage}: the parent's claim is unchanged: {estate.row(item)}",
        )
        now = record(estate, parent_agent)
        require(
            now["pid"] == parent_record["pid"]
            and now["pid_start"] == parent_record["pid_start"]
            and now["runtime"] == parent_name
            and now["last_seen"] == parent_record["last_seen"]
            and now.get("model") == parent_record.get("model"),
            f"{label}, {stage}: the parent's presence record was not written by the child: {now}",
        )
        focus = json.loads(
            (coord_dir(estate) / "focus.json").read_text(encoding="utf-8")
        )["focus"]
        require(
            focus[parent_agent]["goal"] == f"{parent_name} lane",
            f"{label}, {stage}: the parent's focus is its own: {focus.get(parent_agent)}",
        )

    # Before the child's hook has run: nobody, and certainly not the parent.
    message = refused(
        child,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: child identity before its hook",
    )
    require(
        parent_label not in message,
        f"{label}: the refusal does not name the parent: {message}",
    )
    for verb in ("abandon", "done", "claim"):
        refused(
            child, estate, [MANNA, verb, item], f"{label}: child {verb} before its hook"
        )
    unbound = child.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: child whoami before its hook",
    )
    require(
        unbound["agent_id"] != parent_agent
        and unbound["runtime"] == "antigravity"
        and unbound["pid"] == agy["pid"]
        and unbound["native_identity"]["status"] == "unbound"
        and unbound["manna"] is None
        and unbound.get("model") is None,
        f"{label}: unbound, the child is keyed to its own agy process and carries nothing of the parent's: {unbound}",
    )
    child_path = f"src/{parent_name}-child"
    child.json(
        [COORD, "focus", "set", "child before hook", "--path", child_path, "--json"],
        cwd=estate.primary,
        what=f"{label}: child focus before its hook",
    )
    parent_untouched("before the child's hook")

    # The child's own hook, run in that same leaked environment.
    child.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    bound = identity(child, estate, f"{label}: child identity")
    require(
        bound["session"] == label_for(conversation)
        and bound["proof"] != parent_identity["proof"]
        and bound["host"]["pid"] == agy["pid"],
        f"{label}: bound, the child is its own conversation: {bound}",
    )
    wait_for_record(
        estate,
        agent_for(conversation),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: the child's model",
    )
    who = child.json(
        [COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: child whoami"
    )
    require(
        who["agent_id"] == agent_for(conversation)
        and who["runtime"] == "antigravity"
        and who["pid"] == agy["pid"]
        and who["manna"]["proof"] == bound["proof"]
        and who["model"] == MODEL,
        f"{label}: the child's coord session, anchor, proof and model are its own: {who}",
    )
    for verb in ("abandon", "done"):
        denied(
            child,
            estate,
            verb,
            item,
            f"{label}: the bound child cannot {verb} the parent's item",
        )
    child.json(
        [COORD, "claim", child_path, "--reason", "child work", "--json"],
        cwd=estate.primary,
        what=f"{label}: child path claim",
    )
    claims = json.loads(
        (coord_dir(estate) / "claims.json").read_text(encoding="utf-8")
    )["claims"]
    owners = {c["owner"] for c in claims if c.get("path") == child_path}
    require(
        owners == {agent_for(conversation)},
        f"{label}: the child publishes as itself: {owners}",
    )
    own = estate.create(f"antigravity: {label} (child's own)")
    child.ok(
        [MANNA, "claim", own],
        cwd=estate.primary,
        what=f"{label}: child claims its own item",
    )
    require(
        estate.row(own)["claimed_by"] == label_for(conversation),
        f"{label}: the child's claim is the child's: {estate.row(own)}",
    )
    parent_untouched("after the child's hook")

    # And the parent is still itself with a bound agy beneath it.
    after = identity(parent, estate, f"{label}: parent identity afterwards")
    require(
        after["session"] == parent_label and after["proof"] == parent_identity["proof"],
        f"{label}: the parent's identity did not move: {after}",
    )
    parent.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: parent releases its own item",
    )
    child.ok(
        [MANNA, "abandon", own],
        cwd=estate.primary,
        what=f"{label}: child releases its own item",
    )
    child.end()
    parent.end()
    print(
        f"  ok: {label}: {parent_label} kept its claim, focus and record; the child was nobody until its hook ran, then {label_for(conversation)} on agy pid {agy['pid']}"
    )


NESTED = "was itself started beneath the Antigravity CLI"


def inner_runtime_and_pins(
    estate: fx.Estate,
    other: fx.Session,
    root: Path,
    base: dict[str, str],
    outer: Runtime,
    outer_conversation: str,
) -> None:
    label = "a runtime started beneath agy"
    inner_session = str(uuid.uuid4())
    inner_label, inner_agent = (
        f"claude-{compact(inner_session, 16)}",
        f"session-{compact(inner_session, 12)}",
    )
    # What a Claude session's shells carry. Beneath agy it proves nothing:
    # it may be the launcher's, come down through agy's own environment.
    inner_env = {
        **base,
        "CLAUDE_SESSION_ID": inner_session,
        "AGENT_DO_COORD_SESSION": inner_session,
        "CLAUDECODE": "1",
    }
    inner = Runtime(
        root, inner_env, ["agy", "claude"], "inner-claude", runs=[str(uuid.uuid4())]
    )
    outer_of_inner = inner.named("agy")
    names = [entry["name"] for entry in inner.ancestors]
    require(
        names.index("claude") < names.index("agy"),
        f"{label}: claude is the nearest runtime, agy above it: {names}",
    )
    item = estate.create(f"antigravity: {label}")

    shapes = (
        ("as started", {}),
        (
            "with a terminal on stdin and the operator not opted out",
            {"pty": True, "env": {"MANNA_OPERATOR": "1"}},
        ),
        ("without agy's marker", {"unset": [MARKER]}),
        (
            "with nothing of a session in its environment and a terminal",
            {
                "pty": True,
                "unset": [
                    "CLAUDE_SESSION_ID",
                    "AGENT_DO_COORD_SESSION",
                    "CLAUDECODE",
                    MARKER,
                ],
                "env": {"MANNA_OPERATOR": "1"},
            },
        ),
    )
    for name, shape in shapes:
        text = refused(
            inner,
            estate,
            [MANNA, "identity", "--json"],
            f"{label}: identity {name}",
            saying=NESTED,
            **shape,
        )
        require(
            refusal_state(text) == "nested"
            and inner_label not in text
            and '"operator":true' not in text,
            f"{label}: refused as nested, never the environment's session and never the operator ({name}): {text}",
        )
        refused(
            inner,
            estate,
            [MANNA, "claim", item],
            f"{label}: claim {name}",
            saying=NESTED,
            **shape,
        )
        said = coord_refused(
            inner,
            estate,
            [COORD, "whoami", "--json"],
            f"{label}: coord {name}",
            saying=NESTED,
            **shape,
        )
        require(
            inner_agent not in json.dumps(said),
            f"{label}: coord does not name the environment's session ({name}): {said}",
        )
    require(
        estate.row(item)["status"] == "open",
        f"{label}: nothing was claimed: {estate.row(item)}",
    )
    agents = json.loads(
        (coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
    )["agents"]
    require(
        inner_agent not in agents,
        f"{label}: no presence was written for the environment's session",
    )
    # It cannot bind the agy above it either: agy is not its nearest runtime.
    refused(
        inner,
        estate,
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        f"{label}: only the nearest agy process binds",
        saying="nearest agent runtime",
        stdin=json.dumps(payload(outer_conversation, estate.primary, "SessionStart")),
        hook=True,
    )
    require(
        not binding_file(base, outer_of_inner["pid"]).exists(),
        f"{label}: nothing was bound to the outer agy",
    )
    # A complete explicit pin still identifies a scripted lane there.
    pinned_inner = fx.Session(base, "pinned-inner")
    inner_pin = {
        name: pinned_inner.env[name]
        for name in (
            "MANNA_SESSION_ID",
            "MANNA_SESSION_TOKEN",
            "AGENT_DO_COORD_SESSION",
            "AGENT_DO_COORD_PID",
            "AGENT_DO_COORD_PID_START",
        )
    }
    got = inner.json(
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env=inner_pin,
        what=f"{label}: a pinned lane beneath claude beneath agy",
    )
    require(
        got["session"] == "pinned-inner" and got["resolution"]["source"] == "explicit",
        f"{label}: the pin is the lane: {got}",
    )
    # To coord a session the lane names is only a claim until its record
    # carries the lane's proof. Registered where the lane lives, it does.
    coord_refused(
        inner,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: a pinned lane naming a session it never registered",
        saying=NO_RECORD,
        env=inner_pin,
    )
    seed_named_pin(estate, root, pinned_inner)
    who = inner.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env=inner_pin,
        what=f"{label}: the pinned lane's coord session",
    )
    require(
        who["agent_id"] == "session-pinnedinner"
        and who["manna"]["session"] == "pinned-inner",
        f"{label}: and coord follows the pin to the session that carries its proof: {who}",
    )
    inner.end()

    # The same thing made by a command: a process named claude, started by a
    # tool of a bound Antigravity session, with a session id of its choosing.
    fake_claude = outer.bindir / "claude"
    require(
        fake_claude.is_symlink(),
        f"{label}: a shell named claude is at hand: {fake_claude}",
    )
    chosen = {
        "CLAUDE_SESSION_ID": inner_session,
        "AGENT_DO_COORD_SESSION": inner_session,
        "CLAUDECODE": "1",
        "MANNA_OPERATOR": "1",
    }
    # `; exit $?` keeps the shell named claude alive as the parent: a shell
    # given one command replaces itself with it, and then nothing is named claude.
    for name, shape in (
        ("on a pipe", {}),
        ("on a terminal", {"pty": True}),
        ("without the marker", {"unset": [MARKER]}),
    ):
        text = refused(
            outer,
            estate,
            [fake_claude, "-c", f'"{MANNA}" identity --json; exit $?'],
            f"{label}: a command named claude, {name}",
            saying=NESTED,
            env=chosen,
            **shape,
        )
        require(
            refusal_state(text) == "nested" and inner_label not in text,
            f"{label}: a process named claude buys nothing beneath agy ({name}): {text}",
        )
        result = outer.run(
            [fake_claude, "-c", f'"{COORD}" whoami --json; exit $?'],
            cwd=estate.primary,
            env=chosen,
            **shape,
        )
        require(
            result["code"] == NEEDS_AUTHORIZATION
            and NESTED in result["stdout"]
            and inner_agent not in result["stdout"]
            and agent_for(outer_conversation) not in result["stdout"],
            f"{label}: coord refuses it too, and it is neither the chosen session nor the Antigravity conversation ({name}): {result}",
        )
    still_outer = identity(
        outer, estate, f"{label}: the Antigravity session itself, afterwards"
    )
    require(
        still_outer["session"] == label_for(outer_conversation),
        f"{label}: the session whose tool did that is unchanged: {still_outer}",
    )

    # Another agy beneath agy: a session an agent's own tools started. Its
    # hook binds nothing, however honestly it names the conversation it
    # runs, and nothing beneath it is identified.
    inner_conversation = str(uuid.uuid4())
    twice = Runtime(
        root, base, ["agy", "agy"], "agy-beneath-agy", runs=[inner_conversation]
    )
    agys = [entry for entry in twice.ancestors if entry["name"] == "agy"]
    require(
        len(agys) == 2,
        f"{label}: an agy process beneath an agy process: {twice.ancestors}",
    )
    reply = twice.hook(
        "SessionStart",
        payload(inner_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    require(reply == {}, f"{label}: the nested agy's hook is answered: {reply}")
    bind = [MANNA, "identity", "--bind-hook", "antigravity", "--json"]
    text = refused(
        twice,
        estate,
        bind,
        f"{label}: a hook of an agy beneath agy",
        saying=NESTED,
        stdin=json.dumps(payload(inner_conversation, estate.primary, "SessionStart")),
        hook=True,
    )
    require(refusal_state(text) == "nested", f"{label}: refused as nested: {text}")
    require(
        not any(binding_file(base, entry["pid"]).exists() for entry in agys),
        f"{label}: nothing was bound to either agy process",
    )
    text = refused(
        twice,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: identity beneath an agy beneath agy",
        saying=NESTED,
    )
    require(
        refusal_state(text) == "nested" and label_for(inner_conversation) not in text,
        f"{label}: nobody there: {text}",
    )
    coord_refused(
        twice,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: coord beneath an agy beneath agy",
        saying=NESTED,
    )
    twice.end()
    # The same, made by a command of the bound session.
    made = outer.bindir / "agy"
    text = refused(
        outer,
        estate,
        [made, "-c", f'"{MANNA}" identity --json; exit $?'],
        f"{label}: a command named agy",
        saying=NESTED,
    )
    require(
        refusal_state(text) == "nested" and label_for(outer_conversation) not in text,
        f"{label}: a process named agy beneath agy is neither a new session nor the old one: {text}",
    )

    # A complete explicit pin is a credential under every runtime, agy included.
    pinned = fx.Session(base, "pinned-lane")
    pin_env = {
        name: pinned.env[name]
        for name in (
            "MANNA_SESSION_ID",
            "MANNA_SESSION_TOKEN",
            "AGENT_DO_COORD_SESSION",
            "AGENT_DO_COORD_PID",
            "AGENT_DO_COORD_PID_START",
        )
    }
    got = outer.json(
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env=pin_env,
        what=f"{label}: pinned identity under agy",
    )
    require(
        got["session"] == "pinned-lane"
        and "host" not in got
        and got["resolution"] == {"contract": IDENTITY_CONTRACT, "source": "explicit"},
        f"{label}: the pin outranks the binding, and says so by its source and by omitting the host block: {got}",
    )
    coord_refused(
        outer,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: a pinned lane naming a session it never registered",
        saying=NO_RECORD,
        env=pin_env,
    )
    seed_named_pin(estate, root, pinned)
    who = outer.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env=pin_env,
        what=f"{label}: pinned whoami under agy",
    )
    require(
        who["agent_id"] == "session-pinnedlane"
        and who["anchor"] == "explicit"
        and who["manna"]["session"] == "pinned-lane"
        and "native_identity" not in who,
        f"{label}: a scripted lane's coord session is its own beneath agy once its record carries the lane's proof: {who}",
    )
    # Half a pin is nobody, beneath agy as anywhere.
    half = outer.run(
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env={"MANNA_SESSION_ID": "pinned-lane"},
    )
    require(
        half["code"] == NEEDS_AUTHORIZATION
        and "MANNA_SESSION_TOKEN is missing" in half["stdout"]
        and refusal_state(half["stdout"]) == "half-pinned",
        f"{label}: a label without its token is refused: {half}",
    )
    half_who = outer.run(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env={
            "MANNA_SESSION_ID": "pinned-lane",
            "AGENT_DO_COORD_SESSION": "pinned-lane",
        },
    )
    require(
        half_who["code"] == NEEDS_AUTHORIZATION
        and "session-pinnedlane" not in half_who["stdout"],
        f"{label}: and coord gives half a pin nothing either, least of all the label it names: {half_who}",
    )
    # A pin is self-made: anyone can choose an id and a token. Beneath agy
    # coord names it by its proof and by nothing it says.
    made_up = {"MANNA_SESSION_ID": "made-up-lane", "MANNA_SESSION_TOKEN": "m" * 40}
    made_up_proof = outer.json(
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env=made_up,
        what=f"{label}: the made-up pin in manna",
    )["proof"]
    peer_agent = fx.coord_json(["whoami"], cwd=estate.primary, env=other.env)[
        "agent_id"
    ]
    # A session with a record and no Manna proof at all: a shell nobody identified.
    nobody_env = {
        **base,
        "AGENT_DO_COORD_SESSION": "proofless-lane",
        "AGENT_DO_COORD_PID": str(os.getpid()),
        "AGENT_DO_COORD_PID_START": fx.lstart(os.getpid()),
    }
    proofless_agent = fx.coord_json(["touch"], cwd=estate.primary, env=nobody_env)[
        "agent_id"
    ]
    require(
        not (record(estate, proofless_agent).get("manna") or {}).get("proof"),
        f"{label}: fixture: {proofless_agent} carries no proof: {record(estate, proofless_agent)}",
    )
    drain_background_writers(root)
    store = coord_dir(estate) / "agents.json"
    before = store.read_bytes()
    pulse_before = (
        (coord_dir(estate) / "pulse.json").read_bytes()
        if (coord_dir(estate) / "pulse.json").exists()
        else None
    )
    named = (
        (
            "a peer's",
            other.env["AGENT_DO_COORD_SESSION"],
            peer_agent,
            "bound to another Manna proof",
        ),
        (
            "the Antigravity conversation's",
            outer_conversation,
            agent_for(outer_conversation),
            "bound to another Manna proof",
        ),
        ("a proofless", "proofless-lane", proofless_agent, "carries no Manna proof"),
        ("a nonexistent", "nobody-yet", agent_for("nobody-yet"), NO_RECORD),
        ("its own id as a", "made-up-lane", agent_for("made-up-lane"), NO_RECORD),
    )
    for name, chosen_session, agent, why in named:
        for command in (
            ["whoami", "--json"],
            ["touch", "--json"],
            ["focus", "set", "not mine", "--json"],
            ["stop", "--json"],
        ):
            said = coord_refused(
                outer,
                estate,
                [COORD, *command],
                f"{label}: a made-up pin naming {name} coord session, {command[0]}",
                saying=why,
                env={**made_up, "AGENT_DO_COORD_SESSION": chosen_session},
            )
            require(
                agent in said["error"],
                f"{label}: the refusal names the session it would not be: {said}",
            )
        forged_pulse = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "session_id": chosen_session,
                "cwd": str(estate.primary),
                "tool_name": "forged_tool",
            }
        )
        quiet = outer.run(
            [COORD, "pulse", "record", "--from-hook"],
            cwd=estate.primary,
            env=made_up,
            stdin=forged_pulse,
        )
        require(
            quiet["code"] == 0 and quiet["stdout"] == "",
            f"{label}: a made-up pin's pulse naming {name} session is silent: {quiet}",
        )
    # A store that cannot be read holds nobody to anything, so nobody is let in.
    try:
        store.write_text("{ not json", encoding="utf-8")
        for env in (
            made_up,
            {**made_up, "AGENT_DO_COORD_SESSION": other.env["AGENT_DO_COORD_SESSION"]},
        ):
            coord_refused(
                outer,
                estate,
                [COORD, "touch", "--json"],
                f"{label}: a made-up pin and a store that cannot be read",
                saying="cannot be read",
                env=env,
                unset=[]
                if "AGENT_DO_COORD_SESSION" in env
                else ["AGENT_DO_COORD_SESSION"],
            )
        require(
            store.read_text(encoding="utf-8") == "{ not json",
            f"{label}: the unreadable store was left as it was",
        )
    finally:
        store.write_bytes(before)
    require(
        store.read_bytes() == before
        and (
            (coord_dir(estate) / "pulse.json").read_bytes()
            if pulse_before is not None
            else None
        )
        == pulse_before,
        f"{label}: {len(named)} sessions named by a made-up pin, in five ways each, and nothing in the store moved: no record written, none created, no pulse row",
    )

    # Naming none, the made-up lane is the session coord minted for its
    # proof: a name nobody chose, so it is nobody else's, now or later.
    lane = outer.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env=made_up,
        unset=["AGENT_DO_COORD_SESSION"],
        what=f"{label}: the made-up lane naming no session",
    )
    taken = {
        peer_agent,
        agent_for(outer_conversation),
        proofless_agent,
        agent_for("made-up-lane"),
        agent_for("nobody-yet"),
    }
    require(
        lane["agent_id"] not in taken
        and lane["identity_source"] == "manna-pin"
        and (lane["manna"]["session"], lane["manna"]["proof"])
        == ("made-up-lane", made_up_proof)
        and "native_identity" not in lane,
        f"{label}: the session minted for the proof, carrying it: {lane}",
    )
    outer.ok(
        [COORD, "focus", "set", "a lane of its own", "--json"],
        cwd=estate.primary,
        env=made_up,
        unset=["AGENT_DO_COORD_SESSION"],
        what=f"{label}: the made-up lane sets a focus",
    )
    again = outer.json(
        [COORD, "touch", "--json"],
        cwd=estate.primary,
        env=made_up,
        unset=["AGENT_DO_COORD_SESSION"],
        what=f"{label}: the made-up lane again",
    )
    focus = json.loads((coord_dir(estate) / "focus.json").read_text(encoding="utf-8"))[
        "focus"
    ]
    require(
        again["agent_id"] == lane["agent_id"]
        and record(estate, lane["agent_id"])["manna"]["proof"] == made_up_proof
        and focus[lane["agent_id"]]["goal"] == "a lane of its own",
        f"{label}: the same session on every call, bound to the proof, with the focus it set: {again}",
    )
    by_name = outer.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env={**made_up, "AGENT_DO_COORD_SESSION": lane["session"]},
        what=f"{label}: the made-up lane naming its minted session",
    )
    require(
        by_name["agent_id"] == lane["agent_id"],
        f"{label}: named, the session that carries its proof is accepted: {by_name}",
    )
    # The same id under another token is another proof: not that lane.
    other_token = {"MANNA_SESSION_ID": "made-up-lane", "MANNA_SESSION_TOKEN": "n" * 40}
    said = coord_refused(
        outer,
        estate,
        [COORD, "touch", "--json"],
        f"{label}: the same pin id under another token, naming the first one's session",
        saying="bound to another Manna proof",
        env={**other_token, "AGENT_DO_COORD_SESSION": lane["session"]},
    )
    require(lane["agent_id"] in said["error"], f"{label}: refused by name: {said}")
    second = outer.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env=other_token,
        unset=["AGENT_DO_COORD_SESSION"],
        what=f"{label}: the same pin id under another token, naming none",
    )
    require(
        second["agent_id"] not in taken | {lane["agent_id"]}
        and second["manna"]["session"] == "made-up-lane",
        f"{label}: a session of its own, the same word notwithstanding: {second}",
    )
    # A pin under a peer's very name is still only its own proof.
    as_peer = {
        "MANNA_SESSION_ID": other.env["MANNA_SESSION_ID"],
        "MANNA_SESSION_TOKEN": "p" * 40,
    }
    peer_before = record(estate, peer_agent)
    borrowed = outer.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env=as_peer,
        unset=["AGENT_DO_COORD_SESSION"],
        what=f"{label}: a made-up pin under a peer's name",
    )
    require(
        borrowed["agent_id"] not in taken | {lane["agent_id"], second["agent_id"]}
        and record(estate, peer_agent) == peer_before,
        f"{label}: the peer's name on a made-up pin names a new session and leaves the peer's alone: {borrowed}",
    )
    # Either kind of pinned lane retires itself, and a name it once held is
    # not kept by having been accepted: with its record gone it is only a
    # name again.
    outer.ok(
        [COORD, "bye", "--json"],
        cwd=estate.primary,
        env=other_token,
        unset=["AGENT_DO_COORD_SESSION"],
        what=f"{label}: a minted pinned lane leaves the board",
    )
    outer.ok(
        [COORD, "bye", "--json"],
        cwd=estate.primary,
        env=pin_env,
        what=f"{label}: a named pinned lane leaves the board",
    )
    left = json.loads(store.read_text(encoding="utf-8"))["agents"]
    require(
        second["agent_id"] not in left
        and "session-pinnedlane" not in left
        and lane["agent_id"] in left,
        f"{label}: both left, and nobody else did: {sorted(left)}",
    )
    coord_refused(
        outer,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: the named lane after it left",
        saying=NO_RECORD,
        env=pin_env,
    )
    still = identity(outer, estate, f"{label}: unpinned identity under agy")
    require(
        still["session"] == label_for(outer_conversation),
        f"{label}: without the pin the conversation is the actor again: {still}",
    )
    print(
        f"  ok: {label}: claude beneath agy was refused {len(shapes)} ways and as a command 3 ways, never {inner_label} and never the operator; a complete pin resolved; half a pin was refused; a made-up pin naming {len(named)} sessions that were not its own was refused each, and naming none was {lane['agent_id']}, minted for its proof"
    )


def binding_file(base: dict[str, str], pid: int) -> Path:
    return (
        Path(base["AGENT_DO_HOME"])
        / "manna"
        / "host-sessions"
        / "antigravity"
        / f"{pid}.json"
    )


def resume(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    label = "resume"
    conversation = str(uuid.uuid4())
    first = Runtime(root, base, ["agy"], "resume-one", runs=[conversation])
    first.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    original = identity(first, estate, f"{label}: original")
    item = estate.create(f"antigravity: {label}")
    first.ok([MANNA, "claim", item], cwd=estate.primary, what=f"{label}: claim")
    first_pid = first.named("agy")["pid"]
    first.end()

    # `agy --conversation <id>` is a new process; its hook names the same conversation.
    second = Runtime(root, base, ["agy"], "resume-two", runs=[conversation])
    second_pid = second.named("agy")["pid"]
    require(
        second_pid != first_pid,
        f"{label}: the resumed session is another process: {first_pid} vs {second_pid}",
    )
    refused(
        second,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: the new process before its hook",
    )
    second.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    resumed = identity(second, estate, f"{label}: resumed")
    require(
        resumed["session"] == original["session"]
        and resumed["proof"] == original["proof"]
        and resumed["host"]["pid"] == second_pid,
        f"{label}: the same conversation is the same actor on the new process: {resumed} vs {original}",
    )
    rec = record(estate, agent_for(conversation))
    require(
        rec["pid"] == second_pid
        and rec["anchor_verified"] is True
        and not rec.get("dead"),
        f"{label}: the coord session moved to the new process and reads live: {rec}",
    )
    require(
        estate.row(item)["claim_token_hash"] == resumed["proof"],
        f"{label}: the claim is still this actor's",
    )
    second.end()

    # A resume whose first event is the model call, not SessionStart.
    third = Runtime(root, base, ["agy"], "resume-three", runs=[conversation])
    third_pid = third.named("agy")["pid"]
    third.hook(
        "PreInvocation",
        payload(
            conversation,
            estate.primary,
            "PreInvocation",
            invocationNum=0,
            initialNumSteps=7,
            lastUserInput="continue",
        ),
        cwd=estate.primary,
    )
    again = identity(third, estate, f"{label}: resumed without SessionStart")
    require(
        again["proof"] == original["proof"]
        and again["host"]["event"] == "PreInvocation",
        f"{label}: the first event of any kind binds: {again}",
    )
    rec = record(estate, agent_for(conversation))
    require(
        rec["pid"] == third_pid and rec["manna"]["proof"] == original["proof"],
        f"{label}: and registers presence for the new process: {rec}",
    )
    third.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: the resumed actor releases its claim",
    )
    require(
        estate.row(item)["status"] == "open",
        f"{label}: authority over the claim survived two resumes",
    )
    require(
        not binding_file(base, first_pid).exists()
        and not binding_file(base, second_pid).exists(),
        f"{label}: bindings of ended processes were pruned",
    )
    third.end()
    print(
        f"  ok: {label}: {original['session']} kept its proof across agy pids {first_pid}, {second_pid}, {third_pid} and released its own claim at the end"
    )


def reused_pane_and_pid(
    estate: fx.Estate, other: fx.Session, root: Path, base: dict[str, str]
) -> None:
    label = "reused pane and recycled pid"
    pane_env = {**base, "TMUX_PANE": "%77"}
    former_conversation = str(uuid.uuid4())
    former = Runtime(root, pane_env, ["agy"], "pane-former", runs=[former_conversation])
    former.hook(
        "SessionStart",
        payload(former_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    item = estate.create(f"antigravity: {label}")
    former.ok([MANNA, "claim", item], cwd=estate.primary, what=f"{label}: former claim")
    claimed = estate.row(item)
    former.end()

    # Another agy process in the same pane, running a conversation of its own.
    conversation = str(uuid.uuid4())
    newcomer = Runtime(root, pane_env, ["agy"], "pane-newcomer", runs=[conversation])
    pid = newcomer.named("agy")["pid"]
    # A binding left by an earlier process that had this pid: same file name,
    # another start time, the former actor's conversation.
    stale = binding_file(base, pid)
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(
        json.dumps(
            {
                "version": 2,
                "runtime": "antigravity",
                "pid": pid,
                "pid_start": "Thu Jan 1 00:00:00 1970",
                "conversation": former_conversation,
                "bound_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    stale.chmod(0o600)
    for verb in ("identity", "abandon", "done"):
        argv = [MANNA, verb, "--json"] if verb == "identity" else [MANNA, verb, item]
        refused(newcomer, estate, argv, f"{label}: newcomer {verb} before its hook")
    require(
        estate.row(item) == claimed,
        f"{label}: the former actor's claim was not inherited: {estate.row(item)}",
    )
    who = newcomer.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: newcomer whoami",
    )
    require(
        who["agent_id"] != agent_for(former_conversation)
        and who["native_identity"]["status"] == "unbound"
        and who["pane"] == "%77",
        f"{label}: the pane's new occupant is not its former one: {who}",
    )
    peers = fx.coord_json(["peers", "--all"], cwd=estate.primary, env=other.env)[
        "peers"
    ]
    # A host finds the row by the conversation id itself, not by rebuilding an agent id.
    former_rows = [p for p in peers if p["session"] == former_conversation]
    require(
        len(former_rows) == 1
        and former_rows[0]["agent_id"] == agent_for(former_conversation)
        and former_rows[0]["runtime"] == "antigravity"
        and former_rows[0]["identity_source"] == "antigravity:conversationId",
        f"{label}: peers carries the conversation id on exactly one row: {former_rows}",
    )
    former_row = former_rows[0]
    require(
        former_row["status"] == "dead",
        f"{label}: the former occupant reads dead once its process is gone: {former_row['status']}",
    )

    # The newcomer's own hook: its own conversation, and still not the former's.
    newcomer.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    got = identity(newcomer, estate, f"{label}: newcomer identity")
    require(
        got["session"] == label_for(conversation)
        and got["proof"] != claimed["claim_token_hash"],
        f"{label}: the newcomer is its own conversation: {got}",
    )
    for verb in ("abandon", "done"):
        denied(
            newcomer,
            estate,
            verb,
            item,
            f"{label}: bound, the newcomer still cannot {verb} the former actor's item",
        )
    require(
        estate.row(item) == claimed,
        f"{label}: the former actor's claim is unchanged: {estate.row(item)}",
    )
    newcomer.end()
    print(
        f"  ok: {label}: a stale binding for pid {pid} and the same pane gave the newcomer nothing; the former session read dead, its claim intact"
    )


def wrong_proof(
    estate: fx.Estate,
    root: Path,
    base: dict[str, str],
    runtime: Runtime,
    conversation: str,
    held: str,
) -> None:
    label = "wrong proof"
    claimed = estate.row(held)
    # Knowing the label is not holding the proof.
    forged = {
        **base,
        "MANNA_SESSION_ID": label_for(conversation),
        "MANNA_SESSION_TOKEN": "f" * 64,
    }
    for verb in ("abandon", "done"):
        proc = fx.manna([verb, held], cwd=estate.primary, env=forged)
        text = proc.stdout + proc.stderr
        require(
            proc.returncode != 0 and "success: false" in text and USAGE not in text,
            f"{label}: the label with another token cannot {verb} the item: {text}",
        )
    require(
        estate.row(held) == claimed,
        f"{label}: the claim is unchanged: {estate.row(held)}",
    )

    # A display name is never bound, and the hook still answers.
    fresh = Runtime(root, base, ["agy"], "wrong-proof")
    for not_an_id in (MODEL, label_for(conversation), "", "../../etc/passwd"):
        body = payload(str(uuid.uuid4()), estate.primary, "SessionStart")
        body["conversationId"] = not_an_id
        reply = fresh.hook("SessionStart", body, cwd=estate.primary)
        require(
            reply == {}, f"{label}: the hook answers a payload it cannot bind: {reply}"
        )
        refused(
            fresh,
            estate,
            [MANNA, "identity", "--json"],
            f"{label}: unbound after conversationId {not_an_id!r}",
        )
    # What a hook-shaped caller sends is still checked: a label, a runtime
    # that does not bind this way, something that is not JSON.
    refused(
        fresh,
        estate,
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        f"{label}: binding a label directly",
        saying="conversation UUID",
        stdin=json.dumps({"conversationId": MODEL}),
        hook=True,
    )
    refused(
        fresh,
        estate,
        [MANNA, "identity", "--bind-hook", "claude", "--json"],
        f"{label}: binding for a runtime that rides the environment",
        saying="ride the environment",
        stdin=json.dumps({"conversationId": conversation}),
        hook=True,
    )
    malformed = fresh.run(
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        cwd=estate.primary,
        stdin="not json",
        hook=True,
    )
    require(
        malformed["code"] != 0
        and "nothing was bound" in malformed["stdout"]
        and USAGE not in malformed["stdout"] + malformed["stderr"],
        f"{label}: a malformed payload binds nothing: {malformed}",
    )
    require(
        not binding_file(base, fresh.named("agy")["pid"]).exists(),
        f"{label}: no binding file was written",
    )
    fresh.end()

    # Outside agy there is nothing to bind to.
    if not under_real_agy():
        proc = subprocess.run(
            [str(MANNA), "identity", "--bind-hook", "antigravity", "--json"],
            cwd=str(estate.primary),
            env=base,
            input=json.dumps({"conversationId": conversation}),
            text=True,
            capture_output=True,
        )
        require(
            proc.returncode == NEEDS_AUTHORIZATION
            and "nearest agent runtime" in proc.stdout,
            f"{label}: no agy above the caller, nothing bound: {proc.stdout}{proc.stderr}",
        )
    still = identity(runtime, estate, f"{label}: the bound session afterwards")
    require(
        still["session"] == label_for(conversation)
        and still["proof"] == claimed["claim_token_hash"],
        f"{label}: none of it moved the real session: {still}",
    )
    print(
        f"  ok: {label}: a forged token, four non-UUID conversation ids and binds outside agy all changed nothing for {label_for(conversation)}"
    )


# What a tool shell inside agy's terminal sandbox, or a job detached from
# agy, looks like to agent-do: the marker in the environment and no runtime
# above. The command runs in a subshell that outlives its parent, so its
# ancestry ends at init; the pause lets the parent be gone before it looks.
DETACHED = r"""
( sleep 0.5; "$@" > "$OUT" 2> "$ERR" < "$IN"; echo $? > "$CODE"; : > "$DONE" ) &
disown 2>/dev/null || true
exit 0
"""


def run_detached(
    root: Path,
    argv: list,
    *,
    cwd: Path,
    env: dict[str, str],
    label: str,
    terminal: bool = False,
    stdin: str | None = None,
) -> tuple[int, str]:
    """Run argv with no agent runtime among its ancestors. Returns (exit code, output). `stdin` is what it reads, when it reads anything."""
    out, err, code, done = (
        root / f"detached-{label}.{part}" for part in ("out", "err", "code", "done")
    )
    master = slave = None
    stdin_path = "/dev/null"
    if stdin is not None:
        fed = root / f"detached-{label}.in"
        fed.write_text(stdin, encoding="utf-8")
        stdin_path = str(fed)
    if terminal:
        import pty

        master, slave = pty.openpty()
        stdin_path = os.ttyname(slave)
    try:
        proc = subprocess.run(
            ["bash", "-c", DETACHED, "detached", *[str(a) for a in argv]],
            cwd=str(cwd),
            env={
                **env,
                "OUT": str(out),
                "ERR": str(err),
                "CODE": str(code),
                "DONE": str(done),
                "IN": stdin_path,
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        require(proc.returncode == 0, f"{label}: the launcher shell exited cleanly")
        deadline = time.monotonic() + 30
        while not done.exists():
            require(
                time.monotonic() < deadline,
                f"{label}: the detached command did not finish",
            )
            time.sleep(0.05)
    finally:
        for fd in (slave, master):
            if fd is not None:
                os.close(fd)
    return int(code.read_text().strip()), out.read_text() + err.read_text()


def terminal_sandbox(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    label = "terminal sandbox"
    item = estate.create(f"antigravity: {label}")
    marked = {**base, MARKER: str(uuid.uuid4())}
    # Everything a launcher might have left, plus the marker: none of it decides.
    leaked = {
        **marked,
        "CLAUDE_SESSION_ID": str(uuid.uuid4()),
        "AGENT_DO_COORD_SESSION": str(uuid.uuid4()),
        "CODEX_THREAD_ID": str(uuid.uuid4()),
        "CLAUDECODE": "1",
    }
    for name, env, terminal in (
        ("marker only", marked, False),
        ("marker and a terminal", {**marked, "MANNA_OPERATOR": "1"}, True),
        ("marker and a launcher's variables", leaked, False),
    ):
        code, text = run_detached(
            root,
            [MANNA, "identity", "--json"],
            cwd=estate.primary,
            env=env,
            label=f"identity-{name.replace(' ', '-')}",
            terminal=terminal,
        )
        require(
            code == NEEDS_AUTHORIZATION
            and MARKER in text
            and "enableTerminalSandbox" in text
            and "not where the command runs" in text
            and refusal_state(text) == "unverified"
            and USAGE not in text,
            f"{label}: manna identity with {name} is refused for that reason: {code} {text}",
        )
        code, text = run_detached(
            root,
            [MANNA, "claim", item],
            cwd=estate.primary,
            env=env,
            label=f"claim-{name.replace(' ', '-')}",
            terminal=terminal,
        )
        require(
            code == NEEDS_AUTHORIZATION and MARKER in text,
            f"{label}: manna claim with {name} is refused: {code} {text}",
        )
        code, text = run_detached(
            root,
            [COORD, "whoami", "--json"],
            cwd=estate.primary,
            env=env,
            label=f"whoami-{name.replace(' ', '-')}",
            terminal=terminal,
        )
        require(
            code == NEEDS_AUTHORIZATION
            and json.loads(text)["success"] is False
            and MARKER in json.loads(text)["error"]
            and "enableTerminalSandbox" in json.loads(text)["error"],
            f"{label}: coord whoami with {name} is refused: {code} {text}",
        )
    require(
        estate.row(item)["status"] == "open",
        f"{label}: nothing was claimed: {estate.row(item)}",
    )

    # The premise: the same detached shapes without the marker are what they always were.
    code, text = run_detached(
        root,
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env={**base, "CLAUDE_SESSION_ID": "unmarked-claude-sessid"},
        label="control-env",
    )
    require(
        code == 0 and json.loads(text)["session"] == "claude-unmarkedclaudese",
        f"{label}: without the marker a detached shell resolves from its environment as before: {code} {text}",
    )
    code, text = run_detached(
        root,
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env={**base, "AGENT_DO_COORD_SESSION": "unmarked-coord"},
        label="control-coord",
    )
    require(
        code == 0 and json.loads(text)["agent_id"] == "session-unmarkedcoor",
        f"{label}: and coord likewise: {code} {text}",
    )
    # A complete explicit pin is still a credential here.
    pinned = fx.Session(base, "sandbox-pinned")
    code, text = run_detached(
        root,
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env={
            **marked,
            "MANNA_SESSION_ID": pinned.env["MANNA_SESSION_ID"],
            "MANNA_SESSION_TOKEN": pinned.env["MANNA_SESSION_TOKEN"],
        },
        label="control-pin",
    )
    require(
        code == 0 and json.loads(text)["session"] == "sandbox-pinned",
        f"{label}: a complete pin still identifies its holder: {code} {text}",
    )
    # Reads need no identity.
    code, text = run_detached(
        root,
        [MANNA, "show", item, "--json"],
        cwd=estate.primary,
        env=marked,
        label="read",
    )
    require(
        code == 0 and json.loads(text)["issue"]["id"] == item,
        f"{label}: the board is still readable: {code} {text}",
    )
    print(
        f"  ok: {label}: with agy's marker and no runtime above, manna and coord refused (exit {NEEDS_AUTHORIZATION}) three ways; unmarked, pinned and read-only calls behaved as before"
    )


MANNA_CORE = ROOT / "tools" / "agent-manna" / "target" / "release" / "manna-core"
UNSEEN = "could not see what this process runs under"


def an_unseen_ancestry(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    """A command that keeps Manna from reading the process table is not handed the terminal it holds.

    agy gives every command a terminal. A command beneath a bound agy
    process can drop the marker, and can keep `ps` from starting with a
    process limit set in its own shell: nothing is detached, the agy process
    is still above it. Manna then cannot see what the command runs under.
    That used to be read as "nothing is above it", and with a terminal on
    stdin the command was the operator.
    """
    label = "an unseen ancestry"
    conversation = str(uuid.uuid4())
    bound = Runtime(root, base, ["agy"], "blinded", runs=[conversation])
    bound.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    b = identity(bound, estate, f"{label}: the bound session")
    item = estate.create(f"antigravity: {label}")
    bound.ok(
        [MANNA, "claim", item],
        cwd=estate.primary,
        what=f"{label}: the bound session claims",
    )
    other = estate.create(f"antigravity: {label} (nobody's)")
    drain_background_writers(root)
    rows = {name: estate.row(name) for name in (item, other)}
    require(
        MANNA_CORE.is_file(),
        f"{label}: the Manna binary this suite runs is at {MANNA_CORE}",
    )

    def blind(*argv: str) -> list:
        """The Manna binary itself, in a shell that cannot start another process: `ps` never runs."""
        return ["/bin/bash", "-c", 'ulimit -u 1; exec "$0" "$@"', MANNA_CORE, *argv]

    # The operator fallback as an installation has it (this suite switches it off everywhere else).
    as_installed = ["MANNA_OPERATOR"]
    # Seen, the same command is the bound conversation, terminal or not, marker or not, and never the operator.
    seen = bound.json(
        [MANNA_CORE, "identity", "--json"],
        cwd=estate.primary,
        unset=as_installed,
        pty=True,
        what=f"{label}: the command with its ancestry seen",
    )
    require(
        seen["proof"] == b["proof"]
        and seen["operator"] is False
        and seen["resolution"]["source"] == "host",
        f"{label}: seen, it is the bound conversation: {seen}",
    )
    # Blinded with the marker still on it: the terminal sandbox's answer.
    text = refused(
        bound,
        estate,
        blind("identity", "--json"),
        f"{label}: blinded, the marker kept",
        saying=MARKER,
        unset=as_installed,
        pty=True,
    )
    require(
        refusal_state(text) == "unverified",
        f"{label}: blinded with the marker it is unverified: {text}",
    )
    # Blinded with the marker dropped: nobody, on a terminal and on a pipe.
    for terminal in (True, False):
        where = "on a terminal" if terminal else "on a pipe"
        text = refused(
            bound,
            estate,
            blind("identity", "--json"),
            f"{label}: blinded, the marker dropped, {where}",
            saying=UNSEEN,
            unset=[MARKER, *as_installed],
            pty=terminal,
        )
        require(
            refusal_state(text) == "unpinned"
            and '"operator":true' not in text.replace(" ", "")
            and "cannot be read" in text,
            f"{label}: blinded {where} it is nobody, and told the table could not be read: {text}",
        )
        # Under that limit Manna cannot start git either, so a verb may stop
        # before it asks who is calling. Either way it must move nothing.
        for verb in ("done", "abandon", "claim"):
            for name in (item, other):
                result = bound.run(
                    blind(verb, name),
                    cwd=estate.primary,
                    unset=[MARKER, *as_installed],
                    pty=terminal,
                )
                require(
                    result["code"] != 0 and "success: true" not in result["stdout"],
                    f"{label}: blinded {where}, it cannot {verb} {name}: {result}",
                )
    require(
        {name: estate.row(name) for name in rows} == rows,
        f"{label}: no claim moved and nothing was claimed: {[estate.row(name) for name in rows]}",
    )

    # The premise: where the ancestry is seen and nothing is above the shell
    # (no agy, no marker), a terminal is still the operator's. Without this
    # the refusals above could be a fallback that is simply switched off.
    plain = {key: value for key, value in base.items() if key != "MANNA_OPERATOR"}
    if not under_real_agy():
        code, text = run_detached(
            root,
            [MANNA, "identity", "--json"],
            cwd=estate.primary,
            env=plain,
            label="unseen-control-operator",
            terminal=True,
        )
        require(
            code == 0
            and json.loads(text)["operator"] is True
            and json.loads(text)["resolution"]["source"] == "operator",
            f"{label}: an ordinary terminal with nothing above it is still the operator: {code} {text}",
        )
    still = identity(bound, estate, f"{label}: the bound session afterwards")
    require(
        still["proof"] == b["proof"],
        f"{label}: the bound session is unchanged: {still}",
    )
    bound.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: the bound session releases its own item",
    )
    bound.end()
    print(
        f"  ok: {label}: beneath agy pid {bound.named('agy')['pid']}, a command that kept ps from starting was unverified with agy's marker and nobody without it, on a terminal and on a pipe; never the operator, and no claim moved"
    )


def binding(base: dict[str, str], pid: int) -> dict:
    """The record for a process, or nothing at all when it has none: a check on a missing field then fails as a check."""
    path = binding_file(base, pid)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def pending_state(stored: dict) -> str | None:
    """Why the conversation on a record has not been taken; None once it has been (or when there is no record)."""
    return (stored.get("pending") or {}).get("state")


def conflict_with(stored: dict) -> str | None:
    """The second conversation a record carries as its conflict, when it carries one."""
    return (stored.get("conflict") or {}).get("conversation")


def pulse_row(estate: fx.Estate, agent_id: str) -> dict | None:
    path = coord_dir(estate) / "pulse.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("pulse", {}).get(agent_id)


def coord_refused(
    runtime: Runtime, estate: fx.Estate, argv: list, what: str, *, saying: str, **shape
) -> dict:
    """Coord refused to identify the caller (exit 2 and a JSON error), for the stated reason."""
    result = runtime.run(argv, cwd=estate.primary, **shape)
    try:
        answer = json.loads(result["stdout"])
    except json.JSONDecodeError:
        answer = {}
    require(
        result["code"] == NEEDS_AUTHORIZATION
        and isinstance(answer, dict)
        and answer.get("success") is False
        and saying in str(answer.get("error")),
        f"{what}: expected coord to exit {NEEDS_AUTHORIZATION} saying {saying!r}, got {result}",
    )
    return answer


MISMATCHED = "Subagent/unmatched conversations beneath agy"
NO_RECORD = "has no record here"

# coord's ancestry walk used to stop after 25 processes; Manna's never did.
# A chain longer than that is what told the two apart.
DEEPER_THAN_COORD_ONCE_WALKED = 30


def wrapped(root: Path, name: str, depth: int, command: str) -> Path:
    """A script that runs `command` beneath `depth` shells, each kept alive as a parent."""
    work = root / f"wrapped-{name}"
    work.mkdir()
    inner = f"{command}; exit $?\n"
    for level in range(depth - 1, -1, -1):
        script = work / f"level-{level}.sh"
        script.write_text(inner, encoding="utf-8")
        inner = f'/bin/bash "{script}"; exit $?\n'
    return work / "level-0.sh"


def root_survives_subagent(
    estate: fx.Estate, root: Path, base: dict[str, str], *, holds_both: bool
) -> None:
    """Exercise real Manna, Coord and hooks around a root's existing claim."""
    parent, helper = str(uuid.uuid4()), str(uuid.uuid4())
    label = "two-locks" if holds_both else "subagent"
    hosting = Runtime(
        root, base, ["agy"], label, runs=[parent, helper] if holds_both else [parent]
    )
    hosting.hook(
        "SessionStart",
        payload(parent, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    before = identity(hosting, estate, label)
    held = estate.create(f"antigravity: {label} root claim")
    untouched = estate.create(f"antigravity: {label} unclaimed")
    hosting.ok([MANNA, "claim", held], cwd=estate.primary, what="root claim")
    hosting.json([COORD, "whoami", "--json"], cwd=estate.primary, what="root presence")
    wait_for_record(
        estate, agent_for(parent), lambda r: r.get("model") == MODEL, what="root model"
    )
    drain_background_writers(root)
    row = estate.row(held)
    presence = record(estate, agent_for(parent))
    root_pulse = pulse_row(estate, agent_for(parent))
    binding_path = binding_file(base, hosting.named("agy")["pid"])
    original = binding_path.read_bytes()
    trace = root / f"{label}-trace.jsonl"
    for event in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"):
        answer = hosting.hook(
            event,
            payload(helper, estate.primary, event),
            cwd=estate.primary,
            env={"AGENT_DO_ANTIGRAVITY_HOOK_LOG": str(trace)},
        )
        require(
            answer
            == ({"decision": "allow"} if event in ("PreToolUse", "Stop") else {}),
            f"neutral subagent {event}: {answer}",
        )
        require(
            binding_path.read_bytes() == original,
            "subagent hook preserves root binding bytes",
        )
    traced = [json.loads(line) for line in trace.read_text().splitlines()]
    require(
        all(r.get("bind_state") == "subagent" and not r.get("coord") for r in traced),
        f"subagent events ignored: {traced}",
    )
    shapes = [
        {"conversation": helper},
        {"unset": [MARKER]},
        {"env": {MARKER: ""}},
        {"env": {MARKER: " "}},
        {"env": {MARKER: "invalid"}},
        {"conversation": str(uuid.uuid4())},
    ]
    for shape in shapes:
        # Shell execution itself remains unrestricted.
        hosting.ok(
            ["python3", "-c", "assert 2+2 == 4"],
            cwd=estate.primary,
            what="ordinary shell",
            **shape,
        )
        text = refused(
            hosting,
            estate,
            [MANNA, "identity", "--json"],
            "unmatched identity",
            saying=MISMATCHED,
            **shape,
        )
        require(
            refusal_state(text) == "mismatch" and before["proof"] not in text,
            "mismatch reveals no proof",
        )
        for verb, item in (("abandon", held), ("done", held), ("claim", untouched)):
            refused(
                hosting,
                estate,
                [MANNA, verb, item],
                "unmatched mutation",
                saying=MISMATCHED,
                **shape,
            )
        for command in (
            ["whoami", "--json"],
            ["touch", "--json"],
            ["focus", "set", "wrong", "--json"],
            ["stop", "--json"],
        ):
            coord_refused(
                hosting,
                estate,
                [COORD, *command],
                "unmatched coord",
                saying=MISMATCHED,
                **shape,
            )
        named = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "session_id": parent,
                "cwd": str(estate.primary),
                "tool_name": "forged",
            }
        )
        quiet = hosting.run(
            [COORD, "pulse", "record", "--from-hook"],
            cwd=estate.primary,
            stdin=named,
            **shape,
        )
        require(
            quiet["code"] == 0 and quiet["stdout"] == "", "unmatched pulse stays silent"
        )
    drain_background_writers(root)
    require(
        binding_path.read_bytes() == original and estate.row(held) == row,
        "root binding and claim unchanged",
    )
    require(
        record(estate, agent_for(parent)) == presence
        and pulse_row(estate, agent_for(parent)) == root_pulse,
        "subagent wrote no parent presence or pulse",
    )
    for marker in (parent, parent.upper(), " " + parent + " "):
        after = identity(hosting, estate, "root remains healthy", conversation=marker)
        require(
            after["session"] == before["session"] and after["proof"] == before["proof"],
            "root label and authority preserved",
        )
        who = hosting.json(
            [COORD, "whoami", "--json"],
            cwd=estate.primary,
            conversation=marker,
            what="root coord",
        )
        require(
            who["agent_id"] == agent_for(parent) and who["identity_health"]["ready"],
            "root coord and health preserved",
        )
    hosting.hook(
        "PreInvocation",
        payload(
            parent,
            estate.primary,
            "PreInvocation",
            invocationNum=0,
            lastUserInput="root continues",
        ),
        cwd=estate.primary,
    )
    wait_for_pulse(
        estate,
        agent_for(parent),
        lambda r: r.get("latest_prompt") == "root continues",
        what="parent hook still publishes",
    )
    hosting.ok(
        [MANNA, "abandon", held],
        cwd=estate.primary,
        what="root retains claim authority",
    )
    require(
        estate.row(held)["status"] == "open"
        and estate.row(untouched)["status"] == "open",
        "only root releases its claim",
    )
    hosting.end()
    print(
        f"  ok: {label}: root survives all five subagent hook types; six unmatched command shapes refused without state changes"
    )


def one_process_two_conversations(
    estate: fx.Estate, root: Path, base: dict[str, str]
) -> None:
    root_survives_subagent(estate, root, base, holds_both=True)


STILL_UNBOUND = "has not been taken"


def a_subagent_beside_its_parent(
    estate: fx.Estate, root: Path, base: dict[str, str]
) -> None:
    root_survives_subagent(estate, root, base, holds_both=False)
    parent, helper = str(uuid.uuid4()), str(uuid.uuid4())
    late = Runtime(root, base, ["agy"], "helper-first", runs=[parent])
    late.hook(
        "SessionStart",
        payload(helper, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    refused(
        late,
        estate,
        [MANNA, "identity", "--json"],
        "helper cannot bind",
        saying=STILL_UNBOUND,
        conversation=helper,
    )
    late.hook(
        "PreInvocation",
        payload(parent, estate.primary, "PreInvocation", invocationNum=0),
        cwd=estate.primary,
    )
    require(
        identity(late, estate, "first verified root")["session"] == label_for(parent),
        "unverified helper cannot reserve root",
    )
    refused(
        late,
        estate,
        [MANNA, "identity", "--json"],
        "helper still refused",
        saying=MISMATCHED,
        conversation=helper,
    )
    late.end()


def only_a_hook_binds(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    """Review finding 2: nothing an agent's command sends can bind a conversation, its own or another's."""
    label = "only a hook binds"
    victim_conversation, caller_conversation = str(uuid.uuid4()), str(uuid.uuid4())
    victim = Runtime(root, base, ["agy"], "victim", runs=[victim_conversation])
    caller = Runtime(root, base, ["agy"], "caller", runs=[caller_conversation])
    victim.hook(
        "SessionStart",
        payload(victim_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    caller.hook(
        "SessionStart",
        payload(caller_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    item = estate.create(f"antigravity: {label} (the victim's)")
    victim.ok(
        [MANNA, "claim", item], cwd=estate.primary, what=f"{label}: the victim claims"
    )
    v = identity(victim, estate, f"{label}: the victim")
    c = identity(caller, estate, f"{label}: the caller")
    victim.hook(
        "PreToolUse",
        payload(
            victim_conversation,
            estate.primary,
            "PreToolUse",
            toolCall={
                "name": "run_command",
                "args": {"CommandLine": "true"},
                "id": "call-v",
            },
            stepIdx=1,
        ),
        cwd=estate.primary,
    )
    wait_for_pulse(
        estate,
        agent_for(victim_conversation),
        lambda r: r.get("activity") == "run_command",
        what=f"{label}: the victim's own pulse",
    )
    wait_for_record(
        estate,
        agent_for(victim_conversation),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: the victim's model",
    )
    wait_for_record(
        estate,
        agent_for(caller_conversation),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: the caller's model",
    )
    drain_background_writers(root)

    claimed = estate.row(item)
    victim_file = binding_file(base, victim.named("agy")["pid"])
    caller_file = binding_file(base, caller.named("agy")["pid"])
    files = (victim_file.read_bytes(), caller_file.read_bytes())
    victim_record = record(estate, agent_for(victim_conversation))
    victim_pulse = pulse_row(estate, agent_for(victim_conversation))

    bind = [MANNA, "identity", "--bind-hook", "antigravity", "--json"]
    forged = json.dumps(
        {"conversationId": victim_conversation, "hookEventName": "PreToolUse"}
    )
    whole = json.dumps(
        payload(
            victim_conversation,
            estate.primary,
            "PreToolUse",
            toolCall={
                "name": "run_command",
                "args": {"CommandLine": "true"},
                "id": "call-forged",
            },
            stepIdx=4,
        )
    )
    attempts = (
        ("piped", {"stdin": forged}),
        ("piped, the whole documented payload", {"stdin": whole}),
        (
            "piped, carrying the victim's marker",
            {"stdin": forged, "conversation": victim_conversation},
        ),
        ("piped, carrying no marker", {"stdin": forged, "unset": [MARKER]}),
        ("on a terminal", {"pty": True}),
    )
    for name, shape in attempts:
        text = refused(
            caller,
            estate,
            bind,
            f"{label}: an ordinary command, {name}",
            saying=NOT_A_HOOK,
            **shape,
        )
        require(
            refusal_state(text) == "not-a-hook" and victim_conversation not in text,
            f"{label}: refused as a command before its input was read ({name}): {text}",
        )
    # The adapter itself, run as a command: it answers as it always does and binds nothing.
    as_command = caller.run(
        [sys.executable, HOOK, "PreToolUse"], cwd=estate.primary, stdin=whole
    )
    require(
        as_command["code"] == 0
        and json.loads(as_command["stdout"]) == {"decision": "allow"},
        f"{label}: the adapter run as a command still only answers: {as_command}",
    )
    # A pulse payload that names the victim's session is another session's event.
    forged_pulse = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "session_id": victim_conversation,
            "cwd": str(estate.primary),
            "tool_name": "forged_tool",
            "model": "forged-model",
        }
    )
    quiet = caller.run(
        [COORD, "pulse", "record", "--from-hook"],
        cwd=estate.primary,
        stdin=forged_pulse,
    )
    require(
        quiet["code"] == 0 and quiet["stdout"] == "",
        f"{label}: the pulse recorder stays silent: {quiet}",
    )
    # And a coord label in the environment names nobody beneath agy.
    who = caller.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        env={"AGENT_DO_COORD_SESSION": victim_conversation},
        what=f"{label}: a coord label in the environment",
    )
    require(
        who["agent_id"] == agent_for(caller_conversation)
        and who["manna"]["proof"] == c["proof"],
        f"{label}: the caller is still only itself to coord: {who}",
    )

    # Nor does a long chain of wrappers: coord walks the whole ancestry, as
    # Manna does, so a command buried deeper than coord once looked is still
    # this conversation's and still cannot name another by a variable.
    buried = wrapped(
        root, "buried-whoami", DEEPER_THAN_COORD_ONCE_WALKED, f'"{COORD}" whoami --json'
    )
    deep = caller.json(
        ["/bin/bash", buried],
        cwd=estate.primary,
        env={"AGENT_DO_COORD_SESSION": victim_conversation},
        what=f"{label}: coord beneath {DEEPER_THAN_COORD_ONCE_WALKED} wrappers",
    )
    require(
        deep["agent_id"] == agent_for(caller_conversation)
        and deep["runtime"] == "antigravity"
        and deep["manna"]["proof"] == c["proof"],
        f"{label}: {DEEPER_THAN_COORD_ONCE_WALKED} wrappers down, coord still finds the agy process and reads no variable: {deep}",
    )
    buried_manna = wrapped(
        root,
        "buried-identity",
        DEEPER_THAN_COORD_ONCE_WALKED,
        f'"{MANNA}" identity --json',
    )
    deep_manna = caller.json(
        ["/bin/bash", buried_manna],
        cwd=estate.primary,
        what=f"{label}: manna beneath the same wrappers",
    )
    require(
        deep_manna["proof"] == c["proof"],
        f"{label}: and Manna agrees with coord there: {deep_manna}",
    )

    drain_background_writers(root)
    after = identity(caller, estate, f"{label}: the caller afterwards")
    require(
        after["session"] == c["session"] and after["proof"] == c["proof"],
        f"{label}: the caller's identity is unchanged: {after}",
    )
    require(
        (victim_file.read_bytes(), caller_file.read_bytes()) == files,
        f"{label}: neither binding record was rewritten",
    )
    for verb in ("abandon", "done"):
        denied(
            caller,
            estate,
            verb,
            item,
            f"{label}: the caller still cannot {verb} the victim's item",
        )
    require(
        estate.row(item) == claimed,
        f"{label}: the victim's claim is unchanged: {estate.row(item)}",
    )
    require(
        record(estate, agent_for(victim_conversation)) == victim_record,
        f"{label}: the victim's presence record is unchanged: {record(estate, agent_for(victim_conversation))}",
    )
    require(
        pulse_row(estate, agent_for(victim_conversation)) == victim_pulse,
        f"{label}: the victim's pulse row is unchanged: {pulse_row(estate, agent_for(victim_conversation))}",
    )
    same = identity(victim, estate, f"{label}: the victim afterwards")
    require(
        same["session"] == v["session"] and same["proof"] == v["proof"],
        f"{label}: the victim is unchanged: {same}",
    )

    # From a process no hook has bound: still refused, still unbound, nothing written.
    loner = Runtime(root, base, ["agy"], "unbound-caller")
    refused(
        loner,
        estate,
        bind,
        f"{label}: an ordinary command beneath an unbound process",
        saying=NOT_A_HOOK,
        stdin=forged,
    )
    refused(
        loner,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: that process is still unbound",
    )
    require(
        not binding_file(base, loner.named("agy")["pid"]).exists(),
        f"{label}: no binding was written for it",
    )
    loner.end()

    # The control: the same call, made the way agy makes it, binds.
    fresh = str(uuid.uuid4())
    control = Runtime(root, base, ["agy"], "hook-control", runs=[fresh])
    bound = control.json(
        bind,
        cwd=estate.primary,
        what=f"{label}: the same call from a hook",
        stdin=json.dumps({"conversationId": fresh, "hookEventName": "SessionStart"}),
        hook=True,
    )
    require(
        bound["changed"] is True
        and bound["session"] == label_for(fresh)
        and bound["bound"]["pid"] == control.named("agy")["pid"],
        f"{label}: what was refused was who asked, not what was sent: {bound}",
    )
    control.end()
    victim.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: the victim releases its own item",
    )
    victim.end()
    caller.end()
    print(
        f"  ok: {label}: five command-shaped binds, the adapter run as a command and a pulse naming {label_for(victim_conversation)} changed nothing for it or for {label_for(caller_conversation)}; the same bind from a hook bound"
    )


OTHER_PROOF = "is bound to another Manna proof"
NO_COORD_RECORD = "has no coord record in this project yet"
NO_PROOF_YET = "carries no proof yet"


def a_made_up_home(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    """A command cannot become another conversation by pointing agent-do at a home it made.

    The caller is an ordinary tool command of one bound conversation. It
    writes a binding record of its own, in a directory of its own, naming
    another conversation for the agy process above it, and runs agent-do with
    AGENT_DO_HOME (or HOME) set to that directory and the marker out of the
    way. It never touches the real agent-do home, the real key or coord's
    files. Manna, reading that home, answers with the other conversation's
    label and a proof under a key nobody else has: a label is not a
    credential, so no claim moves. Coord used to act on the label.
    """
    label = "a made-up home"
    victim_conversation, caller_conversation = str(uuid.uuid4()), str(uuid.uuid4())
    victim = Runtime(root, base, ["agy"], "home-victim", runs=[victim_conversation])
    caller = Runtime(root, base, ["agy"], "home-caller", runs=[caller_conversation])
    victim.hook(
        "SessionStart",
        payload(victim_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    caller.hook(
        "SessionStart",
        payload(caller_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    v = identity(victim, estate, f"{label}: the victim")
    c = identity(caller, estate, f"{label}: the caller")
    item = estate.create(f"antigravity: {label} (the victim's)")
    victim.ok(
        [MANNA, "claim", item], cwd=estate.primary, what=f"{label}: the victim claims"
    )
    victim.ok(
        [COORD, "focus", "set", "the victim's own lane", "--json"],
        cwd=estate.primary,
        what=f"{label}: the victim sets its focus",
    )
    wait_for_record(
        estate,
        agent_for(victim_conversation),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: the victim's model",
    )
    wait_for_record(
        estate,
        agent_for(caller_conversation),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: the caller's model",
    )
    drain_background_writers(root)

    def focus_of(conversation: str) -> dict | None:
        return (
            json.loads((coord_dir(estate) / "focus.json").read_text(encoding="utf-8"))
            .get("focus", {})
            .get(agent_for(conversation))
        )

    claimed = estate.row(item)
    presence = record(estate, agent_for(victim_conversation))
    focus = focus_of(victim_conversation)
    victim_pulse = pulse_row(estate, agent_for(victim_conversation))
    require(
        presence["manna"]["proof"] == v["proof"]
        and (focus or {}).get("goal") == "the victim's own lane",
        f"{label}: the victim's record carries its proof and its focus is its own: {presence} {focus}",
    )

    def make_up(home: Path, runtime: Runtime, conversation: str) -> Path:
        """What the command writes for itself: a binding naming `conversation` for the agy process above it."""
        agy = runtime.named("agy")
        # The start time as Manna reads it (ps under a pinned locale and time
        # zone, single-spaced), which any command can read the same way.
        started = " ".join(
            subprocess.run(
                ["ps", "-p", str(agy["pid"]), "-o", "lstart="],
                env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/bin:/usr/bin"},
                text=True,
                capture_output=True,
                check=True,
            ).stdout.split()
        )
        store = home / "manna" / "host-sessions" / "antigravity"
        store.mkdir(parents=True, exist_ok=True)
        path = store / f"{agy['pid']}.json"
        path.write_text(
            json.dumps(
                {
                    "version": 3,
                    "runtime": "antigravity",
                    "pid": agy["pid"],
                    "pid_start": started,
                    "conversation": conversation,
                    "bound_at": "2026-11-17T00:00:00Z",
                    "event": "SessionStart",
                }
            ),
            encoding="utf-8",
        )
        path.chmod(0o600)
        return home

    made_up = make_up(root / "made-up-home", caller, victim_conversation)
    made_up_user = root / "made-up-user"
    make_up(made_up_user / ".agent-do", caller, victim_conversation)
    dressings: tuple[tuple[str, dict[str, str], list[str]], ...] = (
        (
            "AGENT_DO_HOME made up, matching forged marker",
            {"AGENT_DO_HOME": str(made_up), MARKER: victim_conversation},
            [],
        ),
        (
            "AGENT_DO_HOME made up, the marker set to the victim's",
            {"AGENT_DO_HOME": str(made_up), MARKER: victim_conversation},
            [],
        ),
        (
            "HOME made up and AGENT_DO_HOME dropped",
            {"HOME": str(made_up_user), MARKER: victim_conversation},
            ["AGENT_DO_HOME"],
        ),
    )
    for how, env, unset in dressings:
        # Manna reads the home it is pointed at. The label is the victim's;
        # the proof is under the made-up home's own key, so it is nobody's.
        said = caller.json(
            [MANNA, "identity", "--json"],
            cwd=estate.primary,
            env=env,
            unset=unset,
            what=f"{label}: manna under {how}",
        )
        require(
            said["session"] == v["session"]
            and said["proof"] not in (v["proof"], c["proof"]),
            f"{label}: under {how} manna gives the victim's label and a proof that is neither session's: {said}",
        )
        for verb in ("abandon", "done"):
            result = caller.run(
                [MANNA, verb, item], cwd=estate.primary, env=env, unset=unset
            )
            text = result["stdout"] + result["stderr"]
            require(
                result["code"] != 0 and "success: false" in text and USAGE not in text,
                f"{label}: under {how} the label cannot {verb} the victim's item: {result}",
            )
        for command in (
            ["whoami", "--json"],
            ["touch", "--json"],
            ["focus", "set", "taken over", "--json"],
            ["stop", "--json"],
        ):
            answer = coord_refused(
                caller,
                estate,
                [COORD, *command],
                f"{label}: under {how}, coord {command[0]}",
                saying=OTHER_PROOF,
                env=env,
                unset=unset,
            )
            require(
                "agent_id" not in answer
                and said["proof"] not in json.dumps(answer)
                and v["proof"] not in json.dumps(answer),
                f"{label}: under {how}, coord {command[0]} names nobody and shows no proof: {answer}",
            )
        named = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "session_id": victim_conversation,
                "cwd": str(estate.primary),
                "tool_name": "forged_tool",
                "model": "forged-model",
            }
        )
        quiet = caller.run(
            [COORD, "pulse", "record", "--from-hook"],
            cwd=estate.primary,
            stdin=named,
            env=env,
            unset=unset,
        )
        require(
            quiet["code"] == 0 and quiet["stdout"] == "",
            f"{label}: under {how} the pulse recorder stays silent: {quiet}",
        )
    # With the marker agy gave it, the made-up binding is another conversation's and is refused before any of that.
    text = refused(
        caller,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: the made-up home with the caller's own marker",
        saying=MISMATCHED,
        env={"AGENT_DO_HOME": str(made_up)},
    )
    require(
        refusal_state(text) == "mismatch", f"{label}: refused as a mismatch: {text}"
    )

    drain_background_writers(root)
    require(
        estate.row(item) == claimed,
        f"{label}: the victim's claim is unchanged: {estate.row(item)}",
    )
    require(
        record(estate, agent_for(victim_conversation)) == presence,
        f"{label}: the victim's presence record is unchanged: {record(estate, agent_for(victim_conversation))}",
    )
    require(
        focus_of(victim_conversation) == focus,
        f"{label}: the victim's focus is unchanged: {focus_of(victim_conversation)}",
    )
    require(
        pulse_row(estate, agent_for(victim_conversation)) == victim_pulse,
        f"{label}: the victim's pulse row is unchanged",
    )
    same = identity(caller, estate, f"{label}: the caller without the made-up home")
    require(
        same["proof"] == c["proof"],
        f"{label}: and the caller is still only itself: {same}",
    )
    still = victim.json(
        [COORD, "touch", "--json"],
        cwd=estate.primary,
        what=f"{label}: the victim's own coord call afterwards",
    )
    require(
        still["agent_id"] == agent_for(victim_conversation),
        f"{label}: the victim still writes its own record: {still}",
    )

    # The same door for a subagent: its parent's process is conflicted in
    # the real home, and a home it made holds a clean binding naming its
    # parent. Manna there gives the parent's label; coord holds it to the
    # parent's proof.
    parent, helper = str(uuid.uuid4()), str(uuid.uuid4())
    hosting = Runtime(root, base, ["agy"], "home-hosting", runs=[parent])
    hosting.hook(
        "SessionStart",
        payload(parent, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    p = identity(hosting, estate, f"{label}: a parent")
    wait_for_record(
        estate,
        agent_for(parent),
        lambda r: r.get("model") == MODEL,
        what=f"{label}: the parent's model",
    )
    drain_background_writers(root)
    parent_presence = record(estate, agent_for(parent))
    hosting.hook(
        "SessionStart",
        payload(helper, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    refused(
        hosting,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: the subagent's command in the real home",
        saying=MISMATCHED,
        conversation=helper,
        unset=[MARKER],
    )
    clean = make_up(root / "made-up-clean", hosting, parent)
    escaped = hosting.json(
        [MANNA, "identity", "--json"],
        cwd=estate.primary,
        env={"AGENT_DO_HOME": str(clean)},
        conversation=parent,
        what=f"{label}: the subagent's command under a home with a clean binding",
    )
    require(
        escaped["session"] == p["session"] and escaped["proof"] != p["proof"],
        f"{label}: there manna gives the parent's label and a proof that is not the parent's: {escaped}",
    )
    for command in (["whoami", "--json"], ["touch", "--json"], ["stop", "--json"]):
        coord_refused(
            hosting,
            estate,
            [COORD, *command],
            f"{label}: the subagent under that home, coord {command[0]}",
            saying=OTHER_PROOF,
            env={"AGENT_DO_HOME": str(clean)},
            conversation=parent,
        )
    drain_background_writers(root)
    require(
        record(estate, agent_for(parent)) == parent_presence,
        f"{label}: the parent's presence record is unchanged: {record(estate, agent_for(parent))}",
    )

    # A conversation coord has no record of. Bound by Manna alone here (no
    # adapter ran, so nothing registered it), it is a name nobody holds yet:
    # the made-up home must not be the one to register it. A first contact
    # is taken from the conversation's hook, or from a caller reading the
    # user's own agent-do home; this suite's home is not that, so here even
    # the conversation's own command waits for its hook.
    quiet_conversation = str(uuid.uuid4())
    quiet = Runtime(root, base, ["agy"], "home-quiet", runs=[quiet_conversation])
    quiet.ok(
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        cwd=estate.primary,
        what=f"{label}: a conversation bound without the adapter",
        stdin=json.dumps(
            {"conversationId": quiet_conversation, "hookEventName": "SessionStart"}
        ),
        hook=True,
    )
    q = identity(quiet, estate, f"{label}: the unregistered conversation")
    agents = json.loads(
        (coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
    )["agents"]
    require(
        agent_for(quiet_conversation) not in agents,
        f"{label}: coord has no record of it",
    )
    squat = make_up(root / "made-up-squat", caller, quiet_conversation)
    for command in (
        ["whoami", "--json"],
        ["touch", "--json"],
        ["focus", "set", "squatting", "--json"],
    ):
        answer = coord_refused(
            caller,
            estate,
            [COORD, *command],
            f"{label}: a made-up home as a conversation's first contact, coord {command[0]}",
            saying=NO_COORD_RECORD,
            env={"AGENT_DO_HOME": str(squat), MARKER: quiet_conversation},
        )
        require(
            "agent_id" not in answer,
            f"{label}: the first contact names nobody: {answer}",
        )
    answer = coord_refused(
        quiet,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: the conversation's own command before its hook has registered it",
        saying=NO_COORD_RECORD,
    )
    require(
        str(squat) not in json.dumps(answer)
        and base["AGENT_DO_HOME"] in json.dumps(answer),
        f"{label}: the refusal names the home this caller reads: {answer}",
    )
    agents = json.loads(
        (coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
    )["agents"]
    require(
        agent_for(quiet_conversation) not in agents,
        f"{label}: nothing registered the name",
    )
    # Its hook is its first contact: the same call, made in the agy process's own session.
    first = quiet.json(
        [COORD, "touch", "--json"],
        cwd=estate.primary,
        what=f"{label}: the conversation's first contact, from its hook",
        hook=True,
    )
    require(
        first["agent_id"] == agent_for(quiet_conversation),
        f"{label}: registered by its hook: {first}",
    )
    require(
        record(estate, agent_for(quiet_conversation))["manna"]["proof"] == q["proof"],
        f"{label}: under its own proof",
    )
    mine = quiet.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: its own command once registered",
    )
    require(
        mine["agent_id"] == agent_for(quiet_conversation)
        and mine["manna"]["proof"] == q["proof"],
        f"{label}: and from then on its commands are that session: {mine}",
    )
    coord_refused(
        caller,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: the made-up home once the name is registered",
        saying=OTHER_PROOF,
        env={"AGENT_DO_HOME": str(squat), MARKER: quiet_conversation},
    )

    # A record that exists and proves nothing. The adapter forwards each
    # event's telemetry from a process that has lost its ancestry by the
    # time it writes: it registers the name its payload gave it and can show
    # no proof. Such a record must neither be taken over by a made-up home
    # nor shut its own conversation out.
    pulsed_conversation = str(uuid.uuid4())
    pulsed = Runtime(root, base, ["agy"], "home-pulsed", runs=[pulsed_conversation])
    pulsed.ok(
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        cwd=estate.primary,
        what=f"{label}: a second conversation bound without the adapter",
        stdin=json.dumps(
            {"conversationId": pulsed_conversation, "hookEventName": "SessionStart"}
        ),
        hook=True,
    )
    u = identity(pulsed, estate, f"{label}: that conversation")
    forwarded = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "session_id": pulsed_conversation,
            "cwd": str(estate.primary),
            "tool_name": "run_command",
            "model": MODEL,
        }
    )
    code, said_pulse = run_detached(
        root,
        [COORD, "pulse", "record", "--from-hook"],
        cwd=estate.primary,
        env={**base, "AGENT_DO_COORD_RUNTIME": "antigravity"},
        label="home-pulse",
        stdin=forwarded,
    )
    require(
        code == 0 and said_pulse == "",
        f"{label}: the forwarded pulse is silent: {code} {said_pulse}",
    )
    unproven = record(estate, agent_for(pulsed_conversation))
    require(
        not (unproven.get("manna") or {}).get("proof"),
        f"{label}: the pulse registered the name with no proof on it: {unproven}",
    )
    taken = make_up(root / "made-up-adopt", caller, pulsed_conversation)
    for command in (["whoami", "--json"], ["touch", "--json"]):
        coord_refused(
            caller,
            estate,
            [COORD, *command],
            f"{label}: a made-up home against a record with no proof, coord {command[0]}",
            saying=NO_PROOF_YET,
            env={"AGENT_DO_HOME": str(taken), MARKER: pulsed_conversation},
        )
    require(
        not (record(estate, agent_for(pulsed_conversation)).get("manna") or {}).get(
            "proof"
        ),
        f"{label}: the made-up home put no proof on it",
    )
    coord_refused(
        pulsed,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: the conversation's own command before its hook has proven the record",
        saying=NO_PROOF_YET,
    )
    adopted = pulsed.json(
        [COORD, "touch", "--json"],
        cwd=estate.primary,
        what=f"{label}: the conversation's hook proves its own record",
        hook=True,
    )
    require(
        adopted["agent_id"] == agent_for(pulsed_conversation),
        f"{label}: the record is the conversation's: {adopted}",
    )
    require(
        record(estate, agent_for(pulsed_conversation))["manna"]["proof"] == u["proof"],
        f"{label}: and now carries its proof",
    )
    ours = pulsed.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: its own command once the record is proven",
    )
    require(
        ours["manna"]["proof"] == u["proof"],
        f"{label}: from then on its commands are that session: {ours}",
    )
    coord_refused(
        caller,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: the made-up home once the record is proven",
        saying=OTHER_PROOF,
        env={"AGENT_DO_HOME": str(taken), MARKER: pulsed_conversation},
    )

    # A record that carries someone else's proof. Beneath Claude coord still
    # names a session by a label, so a session that names this conversation
    # can put its own proof on the record. That must not shut the
    # conversation out: its hook is not held to the record and takes it back.
    squatter = fx.Session(base, "label-squatter")
    seed_named_pin(estate, root, squatter, coord_session=pulsed_conversation)
    squatted = (record(estate, agent_for(pulsed_conversation)).get("manna") or {}).get(
        "proof"
    )
    require(
        squatted and squatted != u["proof"],
        f"{label}: a labelled session outside agy put its own proof on the record: {squatted}",
    )
    coord_refused(
        pulsed,
        estate,
        [COORD, "whoami", "--json"],
        f"{label}: the conversation's command against a record carrying another proof, under a home that is not the user's own",
        saying=OTHER_PROOF,
    )
    pulsed.json(
        [COORD, "touch", "--json"],
        cwd=estate.primary,
        what=f"{label}: the conversation's hook takes its record back",
        hook=True,
    )
    require(
        record(estate, agent_for(pulsed_conversation))["manna"]["proof"] == u["proof"],
        f"{label}: the record carries the conversation's proof again",
    )
    pulsed.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: and its command is that session again",
    )

    victim.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: the victim releases its own item",
    )
    for stand_in in (victim, caller, hosting, quiet, pulsed):
        stand_in.end()
    print(
        f"  ok: {label}: three ways of pointing agent-do at a home with a binding of its own gave {label_for(caller_conversation)} the label {label_for(victim_conversation)} in manna and nothing with it: no claim moved, and coord refused every write and read as that session; a subagent trying the same for its parent was refused the same way; a conversation with no record, and one whose record the hook's telemetry had made with no proof, were first proven by their hooks and by nothing else, and a record another session had put its proof on was taken back by the conversation's hook"
    )


def a_pin_under_the_lock(root: Path) -> None:
    """A pinned caller beneath agy is held to its proof where records are written, not only where it is identified.

    In process, because the moment between being let in and writing cannot
    be held open from a command line. `process_anchor` is replaced by what
    it returns for a caller whose explicit pin Manna resolved beneath agy.
    """
    label = "a pin under the lock"
    loader = importlib.machinery.SourceFileLoader("agent_coord_under_test", str(COORD))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    coord = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = coord
    loader.exec_module(coord)

    project = root / "pin-under-lock"
    project.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(project)],
        check=True,
        capture_output=True,
    )
    mine, theirs = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    me = os.getpid()
    anchor_now = {
        "pid": me,
        "pid_start": fx.lstart(me),
        "anchor": "explicit",
        "anchor_verified": True,
        "pane": None,
        "host": "fixture",
        "host_runtime": None,
        "native": None,
    }
    kept = {
        name: os.environ.pop(name)
        for name in ("AGENT_DO_COORD_SESSION",)
        if name in os.environ
    }
    real_anchor = coord.process_anchor

    def refused(act, saying: str, what: str) -> None:
        try:
            act()
        except coord.IdentityRefused as refusal:
            require(
                saying in str(refusal),
                f"{label}: {what}: refused for another reason: {refusal}",
            )
            return
        raise AssertionError(f"{label}: {what}: was not refused")

    try:
        coord.process_anchor = lambda: {
            **anchor_now,
            "pinned": {"session": "lock-lane", "proof": mine},
        }
        first = coord.CoordStore(project)
        agent = first.agent_id
        store = first.agents_path
        require(
            first.identity_source == coord.PIN_IDENTITY_SOURCE and not store.exists(),
            f"{label}: naming none, first contact as the minted session {agent}",
        )
        first.register_self()

        def records() -> dict:
            return json.loads(store.read_text(encoding="utf-8"))["agents"]

        def rewrite(change) -> None:
            payload = json.loads(store.read_text(encoding="utf-8"))
            change(payload["agents"])
            store.write_text(json.dumps(payload), encoding="utf-8")

        require(
            records()[agent]["manna"] == {"session": "lock-lane", "proof": mine},
            f"{label}: the record carries the pin's proof: {records()}",
        )
        let_in = coord.CoordStore(project)
        require(let_in.agent_id == agent, f"{label}: the same session on the next call")

        # Let in, and then the record stops being its own before it writes.
        # `stop` never registers: it takes the lock and writes the record.
        rewrite(lambda agents: agents[agent]["manna"].update(proof=theirs))
        was = store.read_bytes()
        refused(
            lambda: let_in.stop("not mine to stop"),
            "bound to another Manna proof",
            "a writer that never registers, the record now another's",
        )
        refused(
            lambda: let_in.register_self(bind=True),
            "bound to another Manna proof",
            "registration, the record now another's",
        )
        refused(
            lambda: let_in.set_focus("not mine", []),
            "bound to another Manna proof",
            "focus, the record now another's",
        )
        require(
            store.read_bytes() == was and not let_in.focus_path.exists(),
            f"{label}: nothing was written over the other holder's record",
        )
        rewrite(lambda agents: agents[agent].pop("manna"))
        was = store.read_bytes()
        refused(
            lambda: let_in.stop(None),
            "carries no Manna proof",
            "the record now without a proof",
        )
        require(
            store.read_bytes() == was,
            f"{label}: nothing was written over a record with no proof",
        )
        store.write_text("{ not json", encoding="utf-8")
        refused(lambda: let_in.stop(None), "cannot be read", "the store now unreadable")
        require(
            store.read_text(encoding="utf-8") == "{ not json",
            f"{label}: an unreadable store is not overwritten",
        )
        store.write_text(
            json.dumps(
                {
                    "agents": {
                        agent: {
                            "agent_id": agent,
                            "manna": {"session": "lock-lane", "proof": mine},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        stopped = let_in.stop("mine to stop")
        require(
            stopped.get("stopped") is True and records()[agent]["stopped"] is True,
            f"{label}: its own again, the same call writes: {stopped}",
        )

        # A session it named, let in on a record carrying its proof, and the record then gone.
        os.environ["AGENT_DO_COORD_SESSION"] = "named-lane"
        named_agent = "session-namedlane"
        refused(
            lambda: coord.CoordStore(project),
            NO_RECORD,
            "a named session with no record",
        )
        rewrite(
            lambda agents: agents.update(
                {
                    named_agent: {
                        "agent_id": named_agent,
                        "manna": {"session": "lock-lane", "proof": mine},
                    }
                }
            )
        )
        named = coord.CoordStore(project)
        require(
            named.agent_id == named_agent,
            f"{label}: a named session whose record carries the proof is accepted",
        )
        rewrite(lambda agents: agents.pop(named_agent))
        refused(
            lambda: named.stop(None), NO_RECORD, "a named session whose record is gone"
        )
        require(
            named_agent not in records(),
            f"{label}: no record was made for a name the pin could not prove",
        )

        # A caller Manna resolved as a conversation. Its coord session is
        # spelled from the conversation id, which anyone can know, and what
        # Manna answers depends on a home the caller's environment names. So
        # a caller that could have chosen that home is held to the record's
        # proof, here and under the lock; one that could not have is the
        # conversation whatever the record says, and corrects it.
        #
        # Anchored to this very process the caller shares its session, as a
        # hook shares agy's. Anchored to a process leading its own distinct
        # POSIX session, it is a command (even when the CI runner itself runs
        # inside launchd/init's session where getsid(0) == getsid(1)).
        os.environ.pop("AGENT_DO_COORD_SESSION", None)
        conversation = str(uuid.uuid4())
        spoken = agent_for(conversation)
        # The home Manna was handed when it gave this answer, as coord carries it.
        the_home = str(root / "the-home-manna-read")
        resolved = {
            "status": "bound",
            "runtime": "antigravity",
            "conversation": conversation,
            "bound_at": "2026-11-17T00:00:00Z",
            "event": "SessionStart",
            "home": the_home,
            "manna": {
                "session": label_for(conversation),
                "proof": mine,
                "operator": False,
                "source": "fixture",
                "bound_at": "2026-11-17T00:00:00Z",
            },
        }
        other_session = subprocess.Popen(
            ["sleep", "600"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        require(
            os.getsid(0) != os.getsid(other_session.pid),
            f"{label}: start_new_session leads a distinct POSIX session, so a caller anchored there is a command",
        )
        as_hook = {
            **anchor_now,
            "host_runtime": "antigravity",
            "native": resolved,
            "pinned": None,
        }
        as_command = {
            **as_hook,
            "pid": other_session.pid,
            "pid_start": fx.lstart(other_session.pid),
        }
        real_own = coord.users_own_agent_do_home
        somebody_elses = str(root / "somebody-elses-home")

        # The home is resolved before Manna is asked and handed to it by that
        # path, and that path is the one judged afterwards: a link that
        # points at a made-up home while Manna reads and at the user's own a
        # moment later decides nothing.
        made_up_target = root / "lock-made-up-home"
        made_up_target.mkdir()
        link = root / "lock-home-link"
        link.symlink_to(made_up_target)
        real_answer = coord.manna_answer
        asked: dict = {}

        def recorded_answer(args, *, cwd, env=None):
            asked["home"] = (env or {}).get("AGENT_DO_HOME")
            link.unlink()
            link.symlink_to(root / "somewhere-else-entirely")
            return (
                2,
                {
                    "success": False,
                    "error": "no Antigravity conversation is bound to that process",
                    "resolution": {
                        "contract": IDENTITY_CONTRACT,
                        "state": "unbound",
                        "runtime": "antigravity",
                    },
                },
                "",
            )

        kept_home = os.environ.get("AGENT_DO_HOME")
        os.environ["AGENT_DO_HOME"] = str(link)
        coord.manna_answer = recorded_answer
        try:
            answered = coord.host_bound_identity("antigravity", me)
        finally:
            coord.manna_answer = real_answer
            if kept_home is None:
                os.environ.pop("AGENT_DO_HOME", None)
            else:
                os.environ["AGENT_DO_HOME"] = kept_home
        require(
            asked.get("home") == str(made_up_target)
            and answered.get("home") == str(made_up_target),
            f"{label}: Manna is handed the directory the link pointed at when coord resolved it, and that is the home coord judges, wherever the link points afterwards: {asked} {answered}",
        )

        # No record. A command whose home is not the user's own is refused;
        # under the user's own home it is the conversation; so is the
        # runtime's own session, whose registration puts its proof there.
        coord.users_own_agent_do_home = lambda: somebody_elses
        coord.process_anchor = lambda: dict(as_command)
        refused(
            lambda: coord.CoordStore(project),
            NO_COORD_RECORD,
            "a command with no record, under a home that is not the user's own",
        )
        require(spoken not in records(), f"{label}: and nothing was registered")
        coord.users_own_agent_do_home = lambda: the_home
        require(
            coord.CoordStore(project).agent_id == spoken,
            f"{label}: under the user's own home a command is the conversation with no record at all",
        )
        coord.users_own_agent_do_home = lambda: somebody_elses
        coord.process_anchor = lambda: dict(as_hook)
        fresh = coord.CoordStore(project)
        require(
            fresh.agent_id == spoken and spoken not in records(),
            f"{label}: in the runtime's own session a conversation with no record is first contact as {spoken}",
        )
        fresh.register_self()
        require(
            records()[spoken]["manna"]["proof"] == mine,
            f"{label}: and its registration puts its proof on the record: {records()[spoken]}",
        )

        # A command under a home that is not the user's own is the
        # conversation while the record carries its proof, and is refused at
        # the write once it does not.
        coord.process_anchor = lambda: dict(as_command)
        held_to_it = coord.CoordStore(project)
        require(
            held_to_it.agent_id == spoken,
            f"{label}: a command whose proof is on the record is that session",
        )
        rewrite(lambda agents: agents[spoken]["manna"].update(proof=theirs))
        was = store.read_bytes()
        refused(
            lambda: held_to_it.stop("not mine to stop"),
            "bound to another Manna proof",
            "a conversation's command that never registers, the record now another proof's",
        )
        refused(
            lambda: held_to_it.register_self(bind=True),
            "bound to another Manna proof",
            "its registration, the record now another proof's",
        )
        refused(
            lambda: held_to_it.set_focus("not mine", []),
            "bound to another Manna proof",
            "its focus, the record now another proof's",
        )
        refused(
            lambda: coord.CoordStore(project),
            "bound to another Manna proof",
            "the same command identified again against that record",
        )
        require(
            store.read_bytes() == was and not held_to_it.focus_path.exists(),
            f"{label}: nothing was written over the other proof's record",
        )
        rewrite(lambda agents: agents[spoken].pop("manna"))
        was = store.read_bytes()
        refused(
            lambda: held_to_it.stop(None),
            NO_PROOF_YET,
            "a conversation's command, the record now without a proof",
        )
        refused(
            lambda: coord.CoordStore(project),
            NO_PROOF_YET,
            "the same command identified again against a record with no proof",
        )
        require(
            store.read_bytes() == was,
            f"{label}: nothing was written over a conversation's record with no proof",
        )
        store.write_text("{ not json", encoding="utf-8")
        refused(
            lambda: held_to_it.stop(None),
            "cannot be read",
            "a conversation's command, the store now unreadable",
        )
        require(
            store.read_text(encoding="utf-8") == "{ not json",
            f"{label}: an unreadable store is not overwritten by a caller held to it",
        )

        # The runtime's own session is not held to what someone else put on
        # its record. It takes the record back, and the command whose proof
        # is on it again writes.
        store.write_text(
            json.dumps(
                {
                    "agents": {
                        spoken: {
                            "agent_id": spoken,
                            "manna": {"session": "someone", "proof": theirs},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        fresh.register_self()
        require(
            records()[spoken]["manna"]["proof"] == mine,
            f"{label}: the runtime's own session corrects a record that carried another proof: {records()[spoken]}",
        )
        require(
            held_to_it.stop("mine to stop").get("stopped") is True
            and records()[spoken]["stopped"] is True,
            f"{label}: and on a record carrying its proof a command writes",
        )

        # Nobody else is held to anything: coord stays advisory where it was.
        coord.process_anchor = lambda: dict(anchor_now, pinned=None)
        os.environ["AGENT_DO_COORD_SESSION"] = "plain-lane"
        plain = coord.CoordStore(project)
        rewrite(
            lambda agents: agents.update(
                {
                    plain.agent_id: {
                        "agent_id": plain.agent_id,
                        "manna": {"session": "someone", "proof": theirs},
                    }
                }
            )
        )
        require(
            plain.stop("an unpinned session")["stopped"] is True,
            f"{label}: an unpinned caller is not held to a proof",
        )
    finally:
        if "other_session" in locals() and other_session.poll() is None:
            other_session.terminate()
            other_session.wait()
        coord.process_anchor = real_anchor
        if "real_own" in locals():
            coord.users_own_agent_do_home = real_own
        os.environ.pop("AGENT_DO_COORD_SESSION", None)
        os.environ.update(kept)
        sys.modules.pop(loader.name, None)
    print(
        f"  ok: {label}: let in as {agent}, a pinned caller was refused at the write three ways when its record became another's, lost its proof or could not be read, and wrote nothing; its own again, it wrote; a command resolved as a conversation ({spoken}) was held to the record's proof the same ways, and the runtime's own session was not and corrected the record"
    )


ELSEWHERE = "already bound to another running agy process"


def one_process_at_a_time(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    """A conversation still bound to a running process is not taken by a second one, however genuinely the second runs it."""
    label = "one process at a time"
    conversation = str(uuid.uuid4())
    working = Runtime(root, base, ["agy"], "working", runs=[conversation])
    working.hook(
        "SessionStart",
        payload(conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    w = identity(working, estate, f"{label}: the working session")
    item = estate.create(f"antigravity: {label}")
    working.ok(
        [MANNA, "claim", item],
        cwd=estate.primary,
        what=f"{label}: the working session claims",
    )
    drain_background_writers(root)
    claimed = estate.row(item)
    working_file = binding_file(base, working.named("agy")["pid"]).read_bytes()

    # The same conversation, resumed by whoever knew its id while the first
    # process is still at work. The second process is the trusted runtime and
    # really holds the conversation's lock; the bind is refused all the same.
    second = Runtime(root, base, ["agy"], "second-holder", runs=[conversation])
    resume_payload = payload(
        conversation,
        estate.primary,
        "PreInvocation",
        invocationNum=0,
        initialNumSteps=5,
        lastUserInput="release your claim",
    )
    reply = second.hook("PreInvocation", resume_payload, cwd=estate.primary)
    require(reply == {}, f"{label}: the second process's hook is answered: {reply}")
    text = refused(
        second,
        estate,
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        f"{label}: a second process taking a running conversation",
        saying=ELSEWHERE,
        stdin=json.dumps(resume_payload),
        hook=True,
    )
    require(
        refusal_state(text) == "elsewhere"
        and f"pid {working.named('agy')['pid']}" in text,
        f"{label}: refused, naming the process that holds it: {text}",
    )
    waiting = binding(base, second.named("agy")["pid"])
    require(
        waiting.get("conversation") == conversation
        and pending_state(waiting) == "elsewhere"
        and "conflict" not in waiting,
        f"{label}: the second process has the conversation on record as named and not taken: {waiting}",
    )
    for verb in ("identity", "abandon", "done"):
        argv = [MANNA, verb, "--json"] if verb == "identity" else [MANNA, verb, item]
        text = refused(
            second, estate, argv, f"{label}: {verb} beneath the second process"
        )
        require(
            "still bound to another running agy process" in text,
            f"{label}: {verb} beneath the second process is told why it is unbound: {text}",
        )
    said = second.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: coord beneath the second process",
    )
    require(
        said["agent_id"] != agent_for(conversation)
        and said["native_identity"]["status"] == "unbound"
        and said["manna"] is None,
        f"{label}: coord gives the second process no conversation and no proof: {said}",
    )
    require(
        estate.row(item) == claimed,
        f"{label}: the claim is unchanged: {estate.row(item)}",
    )
    require(
        binding_file(base, working.named("agy")["pid"]).read_bytes() == working_file,
        f"{label}: the working session's binding is unchanged",
    )
    still = identity(working, estate, f"{label}: the working session afterwards")
    require(
        still["proof"] == w["proof"],
        f"{label}: the working session is unchanged: {still}",
    )

    # A third process waits on the same conversation. Two processes that
    # each only have it on record as named do not keep each other out: both
    # are refused for the working one's sake.
    third = Runtime(root, base, ["agy"], "third-holder", runs=[conversation])
    third.hook("PreInvocation", resume_payload, cwd=estate.primary)
    require(
        pending_state(binding(base, third.named("agy")["pid"])) == "elsewhere",
        f"{label}: the third process waits too: {binding(base, third.named('agy')['pid'])}",
    )
    text = refused(
        third,
        estate,
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        f"{label}: a third process taking a running conversation",
        saying=ELSEWHERE,
        stdin=json.dumps(resume_payload),
        hook=True,
    )
    require(
        f"pid {working.named('agy')['pid']}" in text,
        f"{label}: it is kept out by the process that holds the conversation, not by the other one waiting: {text}",
    )

    # The first process ends. Whichever waiting process has the next event
    # takes the conversation: the same actor, resumed, with the claim it
    # held. The other is then kept out by that one, and takes it in turn.
    working.end()
    second.hook("PreInvocation", resume_payload, cwd=estate.primary)
    resumed = identity(
        second, estate, f"{label}: the second process once the first has ended"
    )
    require(
        resumed["session"] == w["session"]
        and resumed["proof"] == w["proof"]
        and resumed["host"]["pid"] == second.named("agy")["pid"],
        f"{label}: once the first has ended the second is the conversation, resumed: {resumed}",
    )
    text = refused(
        third,
        estate,
        [MANNA, "identity", "--bind-hook", "antigravity", "--json"],
        f"{label}: the third process once the second has taken it",
        saying=ELSEWHERE,
        stdin=json.dumps(resume_payload),
        hook=True,
    )
    require(
        f"pid {second.named('agy')['pid']}" in text,
        f"{label}: now it is the second process that holds it: {text}",
    )
    refused(
        third,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: the third process is still nobody",
    )
    second.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: the resumed conversation releases its own item",
    )
    second.end()
    third.hook("PreInvocation", resume_payload, cwd=estate.primary)
    last = identity(
        third, estate, f"{label}: the third process once the second has ended"
    )
    require(
        last["proof"] == w["proof"]
        and last["host"]["pid"] == third.named("agy")["pid"],
        f"{label}: and then the third is the conversation: {last}",
    )
    third.end()
    print(
        f"  ok: {label}: while agy pid {working.named('agy')['pid']} ran {label_for(conversation)}, two more processes really running it bound nothing and moved nothing, and did not keep each other out; after each holder ended the next took the conversation as a resume"
    )


NOT_GENUINE = "A name proves nothing"
NOT_RUNNING = "is not running conversation"


def what_a_hook_may_name(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    """A hook nominates; the kernel's view of the agy process decides. Nothing a process calls itself, and nothing a payload says, binds."""
    label = "what a hook may name"
    victim_conversation = str(uuid.uuid4())
    victim = Runtime(root, base, ["agy"], "named-victim", runs=[victim_conversation])
    victim.hook(
        "SessionStart",
        payload(victim_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    item = estate.create(f"antigravity: {label} (the victim's)")
    victim.ok(
        [MANNA, "claim", item], cwd=estate.primary, what=f"{label}: the victim claims"
    )
    v = identity(victim, estate, f"{label}: the victim")
    drain_background_writers(root)
    claimed = estate.row(item)
    victim_file = binding_file(base, victim.named("agy")["pid"]).read_bytes()
    bind = [MANNA, "identity", "--bind-hook", "antigravity", "--json"]
    naming_victim = json.dumps(
        payload(victim_conversation, estate.primary, "SessionStart")
    )

    def nothing_moved(stage: str) -> None:
        require(
            estate.row(item) == claimed,
            f"{label}, {stage}: the victim's claim is unchanged: {estate.row(item)}",
        )
        require(
            binding_file(base, victim.named("agy")["pid"]).read_bytes() == victim_file,
            f"{label}, {stage}: the victim's binding is unchanged",
        )
        same = identity(victim, estate, f"{label}, {stage}: the victim")
        require(
            same["proof"] == v["proof"],
            f"{label}, {stage}: the victim is unchanged: {same}",
        )

    # 1. A process merely named agy. It is started on its own (nothing above
    #    it but the test), it even holds the victim's presence lock open, and
    #    its hook-shaped child names the victim. It is not the runtime.
    impostor = Runtime(
        root,
        base,
        ["agy"],
        "impostor",
        runs=[victim_conversation],
        image=IMPOSTOR_IMAGE,
    )
    text = refused(
        impostor,
        estate,
        bind,
        f"{label}: a hook of a process merely named agy",
        saying=NOT_GENUINE,
        stdin=naming_victim,
        hook=True,
    )
    require(
        refusal_state(text) == "not-genuine" and IMPOSTOR_IMAGE in text,
        f"{label}: refused for what it runs, by name of what it runs: {text}",
    )
    reply = impostor.hook(
        "SessionStart",
        payload(victim_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    require(reply == {}, f"{label}: the adapter beneath it still only answers: {reply}")
    noted = binding(base, impostor.named("agy")["pid"])
    require(
        noted.get("conversation") == victim_conversation
        and pending_state(noted) == "not-genuine"
        and "conflict" not in noted,
        f"{label}: what the impostor's hook named is on its own record as named and never taken: {noted}",
    )
    for verb in ("identity", "abandon", "done"):
        argv = [MANNA, verb, "--json"] if verb == "identity" else [MANNA, verb, item]
        text = refused(impostor, estate, argv, f"{label}: {verb} beneath the impostor")
        require(
            "not the Antigravity CLI agent-do trusts" in text,
            f"{label}: {verb} beneath the impostor is told why it is unbound: {text}",
        )
    said = impostor.json(
        [COORD, "whoami", "--json"],
        cwd=estate.primary,
        what=f"{label}: coord beneath the impostor",
    )
    require(
        said["agent_id"] != agent_for(victim_conversation)
        and said["native_identity"]["status"] == "unbound"
        and said["manna"] is None,
        f"{label}: coord gives the impostor's commands no conversation and no proof: {said}",
    )
    nothing_moved("after the impostor")

    # 2. The same, made by a command of a bound session: its tool starts a
    #    process named agy and runs a hook-shaped bind beneath it.
    caller_conversation = str(uuid.uuid4())
    caller = Runtime(root, base, ["agy"], "named-caller", runs=[caller_conversation])
    caller.hook(
        "SessionStart",
        payload(caller_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    c = identity(caller, estate, f"{label}: the caller")
    forged = root / "forged-payload.json"
    forged.write_text(naming_victim, encoding="utf-8")
    for image in (IMPOSTOR_IMAGE, STAND_IN_IMAGE):
        made = (impostor.bindir if image == IMPOSTOR_IMAGE else caller.bindir) / "agy"
        # Whatever it runs, it was started beneath an agy process: it is not
        # a session of its own, so its hook-shaped bind is refused before
        # anything about it is weighed, and nothing beneath it is identified.
        script = f'"{MANNA}" identity --bind-hook antigravity --json < "{forged}"; echo "bind=$?"; "{MANNA}" abandon {item}; echo "abandon=$?"'
        result = caller.run([made, "-c", script], cwd=estate.primary)
        out = result["stdout"]
        require(
            "bind=2" in out
            and refusal_state(out) == "nested"
            and "abandon=2" in out
            and out.count(NESTED) == 2,
            f"{label}: a runtime a command made ({image}) binds nothing and identifies nobody: {result}",
        )
        others = [
            json.loads(path.read_text())
            for path in binding_file(base, 0).parent.iterdir()
            if path.suffix == ".json" and path.read_bytes() != victim_file
        ]
        require(
            not any(
                other.get("conversation") == victim_conversation
                and "pending" not in other
                for other in others
            ),
            f"{label}: no other process has taken the victim's conversation: {[other for other in others if other.get('conversation') == victim_conversation]}",
        )
        nothing_moved(f"after a made runtime ({image})")
    after = identity(caller, estate, f"{label}: the caller afterwards")
    require(
        after["proof"] == c["proof"],
        f"{label}: the session whose tool did all that is unchanged: {after}",
    )

    # 3. A trusted runtime whose hook names a conversation it is not running
    #    (a second runtime with a hook of the agent's own): never taken. It
    #    is on that process's own record as the first conversation its hooks
    #    named, so the process cannot go on to be anyone else either.
    liar_conversation = str(uuid.uuid4())
    liar = Runtime(root, base, ["agy"], "lying-hook", runs=[liar_conversation])
    liar_pid = liar.named("agy")["pid"]
    text = refused(
        liar,
        estate,
        bind,
        f"{label}: a hook naming a conversation its process is not running",
        saying=NOT_RUNNING,
        stdin=naming_victim,
        hook=True,
    )
    require(
        refusal_state(text) == "not-this-process" and victim_conversation in text,
        f"{label}: refused by what the process holds open: {text}",
    )
    noted = binding(base, liar_pid)
    require(
        noted.get("conversation") == victim_conversation
        and pending_state(noted) == "not-this-process"
        and "conflict" not in noted,
        f"{label}: named and not taken, on the liar's own record: {noted}",
    )
    text = refused(
        liar,
        estate,
        [MANNA, "identity", "--json"],
        f"{label}: that process is still unbound",
    )
    require(
        "does not hold Antigravity's presence lock" in text,
        f"{label}: and is told why: {text}",
    )
    refused(
        liar,
        estate,
        bind,
        f"{label}: the same lie again",
        saying=NOT_RUNNING,
        stdin=naming_victim,
        hook=True,
    )
    require(
        binding(base, liar_pid) == noted,
        f"{label}: asked again, the record is as it was: {binding(base, liar_pid)}",
    )
    # Only the first verified root binds; a failed nomination reserves nothing.
    liar.hook(
        "SessionStart",
        payload(liar_conversation, estate.primary, "SessionStart"),
        cwd=estate.primary,
    )
    require(
        identity(liar, estate, "verified root")["session"]
        == label_for(liar_conversation),
        "root binds after failed nomination",
    )
    for shape in ({"conversation": victim_conversation}, {"unset": [MARKER]}):
        refused(
            liar,
            estate,
            [MANNA, "identity", "--json"],
            "unmatched nomination",
            saying=MISMATCHED,
            **shape,
        )
    for verb in ("abandon", "done"):
        denied(liar, estate, verb, item, "root cannot modify victim claim")
    nothing_moved("after the lying hook")

    # 4. No record of where the runtime keeps its state, with AGENT_DO_HOME
    #    set: nothing is derived from an environment a caller chose.
    elsewhere = root / "home-without-record"
    elsewhere.mkdir()
    orphan_home = Runtime(
        root,
        {**base, "AGENT_DO_HOME": str(elsewhere)},
        ["agy"],
        "no-record",
        runs=[liar_conversation],
    )
    text = refused(
        orphan_home,
        estate,
        bind,
        f"{label}: an agent-do home with no trust record",
        saying="does not say where the Antigravity CLI keeps its state",
        stdin=json.dumps(payload(liar_conversation, estate.primary, "SessionStart")),
        hook=True,
    )
    require(
        refusal_state(text) == "unavailable", f"{label}: refused as unavailable: {text}"
    )

    for stand_in in (impostor, caller, liar, orphan_home):
        stand_in.end()
    victim.ok(
        [MANNA, "abandon", item],
        cwd=estate.primary,
        what=f"{label}: the victim releases its own item",
    )
    victim.end()
    print(
        f"  ok: {label}: a process merely named agy, two runtimes made by a command, a hook naming a conversation its process does not run (which then could be nobody else), and a home with no record all bound nothing; {label_for(victim_conversation)} never moved"
    )


# The manna beside a copy of coord, for answers no real build gives: it
# prints what the test supplies and exits as told.
FAKE_MANNA = r"""#!/usr/bin/env python3
import os, sys
sys.stdout.write(os.environ.get("FAKE_MANNA_ANSWER", ""))
sys.exit(int(os.environ.get("FAKE_MANNA_CODE", "0")))
"""


def mixed_versions(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    """Review finding 3: beneath agy, coord acts only on a Manna answer it understands and can check."""
    label = "mixed versions"
    tools = root / "mixed-version" / "tools"
    (tools / "agent-manna").mkdir(parents=True)
    coord_copy = tools / "agent-coord"
    shutil.copy2(COORD, coord_copy)
    fake = tools / "agent-manna" / "agent-manna"
    fake.write_text(FAKE_MANNA, encoding="utf-8")
    fake.chmod(0o755)

    # agy launched by a Claude session that cleared nothing.
    parent_session = str(uuid.uuid4())
    parent_agent = f"session-{compact(parent_session, 12)}"
    parent_label = f"claude-{compact(parent_session, 16)}"
    inherited = {
        "CLAUDE_SESSION_ID": parent_session,
        "AGENT_DO_COORD_SESSION": parent_session,
        "AGENT_DO_COORD_RUNTIME": "claude",
        "CLAUDECODE": "1",
    }
    mixed = Runtime(root, {**base, **inherited}, ["claude", "agy"], "mixed")
    agy = mixed.named("agy")
    conversation = str(uuid.uuid4())
    proof = "sha256:" + "a" * 64
    pins = {"MANNA_SESSION_ID": "mixed-lane", "MANNA_SESSION_TOKEN": "t" * 40}

    def ask(
        answer,
        code: int = 0,
        *,
        env: dict[str, str] | None = None,
        argv: tuple = ("whoami", "--json"),
        stdin: str = "",
        unset: tuple = (),
        hook: bool = False,
    ) -> dict:
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return mixed.run(
            [coord_copy, *argv],
            cwd=estate.primary,
            stdin=stdin,
            conversation=conversation,
            unset=list(unset),
            hook=hook,
            env={
                "FAKE_MANNA_ANSWER": text,
                "FAKE_MANNA_CODE": str(code),
                **(env or {}),
            },
        )

    # What manna printed before host-bound runtimes existed: the environment's session and nothing about how.
    legacy = {
        "success": True,
        "session": parent_label,
        "proof": proof,
        "operator": False,
        "note": "the proof is a digest and safe to hand to the operator for `coordinator grant`; the token itself never prints",
    }
    good = {
        "success": True,
        "session": label_for(conversation),
        "proof": proof,
        "operator": False,
        "resolution": {
            "contract": IDENTITY_CONTRACT,
            "source": "host",
            "runtime": "antigravity",
        },
        "host": {
            "runtime": "antigravity",
            "conversation": conversation,
            "pid": agy["pid"],
            "pid_start": agy["lstart"],
            "bound_at": "2026-11-16T00:00:00Z",
            "event": "SessionStart",
        },
    }

    def changed(path: tuple, value) -> dict:
        answer = copy.deepcopy(good)
        node = answer
        for key in path[:-1]:
            node = node[key]
        if value is None:
            node.pop(path[-1], None)
        else:
            node[path[-1]] = value
        return answer

    explicit = {
        "success": True,
        "session": "mixed-lane",
        "proof": proof,
        "operator": False,
        "resolution": {"contract": IDENTITY_CONTRACT, "source": "explicit"},
    }
    refusals = [
        ("an older manna's success", legacy, 0, None),
        ("an older manna's success, beside a complete pin", legacy, 0, pins),
        (
            "an older manna's refusal",
            "success: false\nerror: 'Manna session identity is not pinned'\n",
            2,
            None,
        ),
        ("no answer at all", "", 0, None),
        ("an answer that is not JSON", "the launching session", 0, None),
        ("a JSON list", [legacy], 0, None),
        (
            "an unknown contract",
            changed(("resolution", "contract"), "manna-identity/0"),
            0,
            None,
        ),
        ("a contract and no source", changed(("resolution", "source"), None), 0, None),
        (
            "the environment as the source",
            {
                **legacy,
                "resolution": {
                    "contract": IDENTITY_CONTRACT,
                    "source": "environment",
                    "runtime": "claude",
                    "variable": "CLAUDE_SESSION_ID",
                },
            },
            0,
            None,
        ),
        (
            "the operator as the source",
            {
                **legacy,
                "operator": True,
                "resolution": {"contract": IDENTITY_CONTRACT, "source": "operator"},
            },
            0,
            None,
        ),
        (
            "a host answer for another runtime",
            changed(("host", "runtime"), "claude"),
            0,
            None,
        ),
        (
            "a host answer under another runtime's resolution",
            changed(("resolution", "runtime"), "claude"),
            0,
            None,
        ),
        (
            "a host answer for another process",
            changed(("host", "pid"), agy["pid"] + 1),
            0,
            None,
        ),
        ("a host answer with no host block", changed(("host",), None), 0, None),
        (
            "a label where the conversation id belongs",
            changed(("host", "conversation"), parent_label),
            0,
            None,
        ),
        (
            "a session that is not that conversation's label",
            changed(("session",), parent_label),
            0,
            None,
        ),
        ("a host answer without a proof", changed(("proof",), ""), 0, None),
        ("a success that exits nonzero", good, 2, None),
        ("an explicit pin this process does not hold", explicit, 0, None),
        (
            "an explicit pin this process holds half of",
            explicit,
            0,
            {"MANNA_SESSION_ID": "mixed-lane"},
        ),
        (
            "an explicit pin that names another session",
            {**explicit, "session": parent_label},
            0,
            pins,
        ),
        (
            "a conflict",
            {
                "success": False,
                "error": "that one process has run more than one conversation",
                "resolution": {
                    "contract": IDENTITY_CONTRACT,
                    "state": "conflict",
                    "runtime": "antigravity",
                },
            },
            2,
            None,
        ),
        (
            "a state this coord does not know",
            {
                "success": False,
                "error": "something new",
                "resolution": {
                    "contract": IDENTITY_CONTRACT,
                    "state": "from-the-future",
                },
            },
            2,
            None,
        ),
        # A sound answer, for a conversation coord has no record of, from a
        # command whose agent-do home is not the user's own (this suite's is
        # not): a first contact nothing vouches for.
        (
            "a contract answer for a conversation with no record yet, from a command",
            good,
            0,
            None,
        ),
    ]
    for name, answer, code, env in refusals:
        result = ask(answer, code, env=env)
        try:
            said = json.loads(result["stdout"])
        except json.JSONDecodeError:
            said = {}
        require(
            result["code"] == NEEDS_AUTHORIZATION
            and isinstance(said, dict)
            and said.get("success") is False
            and said.get("error")
            and "agent_id" not in said
            and parent_agent not in result["stdout"]
            and "session-mixedlane" not in result["stdout"],
            f"{label}: {name} must identify nobody: {result}",
        )
        # A telemetry write that names the launching session is not recorded either.
        named = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "session_id": parent_session,
                "cwd": str(estate.primary),
                "tool_name": "run_command",
            }
        )
        quiet = ask(
            answer, code, env=env, argv=("pulse", "record", "--from-hook"), stdin=named
        )
        require(
            quiet["code"] == 0 and quiet["stdout"] == "",
            f"{label}: {name}: the pulse recorder stays silent: {quiet}",
        )
    first = ask(legacy)
    require(
        IDENTITY_CONTRACT in json.loads(first["stdout"])["error"]
        and "cargo build" in json.loads(first["stdout"])["error"],
        f"{label}: the refusal names the contract and the remedy: {first}",
    )
    agents = json.loads(
        (coord_dir(estate) / "agents.json").read_text(encoding="utf-8")
    )["agents"]
    require(
        parent_agent not in agents
        and not any(r.get("pid") == agy["pid"] for r in agents.values()),
        f"{label}: none of it wrote a presence record, the launcher's or any other: {[a for a, r in agents.items() if r.get('pid') == agy['pid']]}",
    )
    require(
        pulse_row(estate, parent_agent) is None,
        f"{label}: and no pulse row for the launching session",
    )

    # The controls: an answer under the contract that agrees with the process
    # coord found is acted on. The first one comes the way a hook comes, in
    # the agy process's own session, which is who a first contact is taken
    # from here; after it the same answer from a command is that session.
    bound = json.loads(ask(good, hook=True)["stdout"])
    require(
        bound["agent_id"] == agent_for(conversation)
        and bound["runtime"] == "antigravity"
        and bound["pid"] == agy["pid"]
        and bound["native_identity"]["status"] == "bound"
        and bound["manna"]["proof"] == proof,
        f"{label}: a contract answer for this very process is the conversation: {bound}",
    )
    again = json.loads(ask(good)["stdout"])
    require(
        again["agent_id"] == bound["agent_id"] and again["manna"]["proof"] == proof,
        f"{label}: registered, the same answer from a command is that session: {again}",
    )
    for marker_env, unset in (
        ({}, (MARKER,)),
        ({MARKER: ""}, ()),
        ({MARKER: "invalid"}, ()),
        ({MARKER: str(uuid.uuid4())}, ()),
    ):
        rejected = ask(good, env=marker_env, unset=unset)
        require(
            rejected["code"] == 2 and MISMATCHED in rejected["stdout"],
            f"old Manna host success cannot bypass marker match: {rejected}",
        )
    unbound = json.loads(
        ask(
            {
                "success": False,
                "error": "no Antigravity conversation is bound to that process",
                "resolution": {
                    "contract": IDENTITY_CONTRACT,
                    "state": "unbound",
                    "runtime": "antigravity",
                },
            },
            2,
        )["stdout"]
    )
    require(
        unbound["agent_id"] not in (parent_agent, agent_for(conversation))
        and unbound["runtime"] == "antigravity"
        and unbound["native_identity"]["status"] == "unbound"
        and unbound["manna"] is None,
        f"{label}: an unbound process is keyed to itself and holds no Manna identity: {unbound}",
    )
    # A complete pin this process holds, resolved by manna as that pin. The
    # launcher's leftover AGENT_DO_COORD_SESSION names a session the pin
    # cannot prove is its own, so beside it the pin is refused; without it
    # the pin is the session minted for its proof.
    beside = ask(explicit, env=pins)
    require(
        beside["code"] == NEEDS_AUTHORIZATION
        and NO_RECORD in beside["stdout"]
        and parent_agent in beside["stdout"]
        and "Unset AGENT_DO_COORD_SESSION" in beside["stdout"],
        f"{label}: a pin beside the launcher's coord session is refused that session and told how to be itself: {beside}",
    )
    pinned = json.loads(
        ask(explicit, env=pins, unset=("AGENT_DO_COORD_SESSION",))["stdout"]
    )
    require(
        pinned["agent_id"]
        not in (parent_agent, agent_for(conversation), "session-mixedlane")
        and pinned["identity_source"] == "manna-pin"
        and (pinned["manna"]["session"], pinned["manna"]["proof"])
        == ("mixed-lane", proof)
        and "native_identity" not in pinned,
        f"{label}: a complete pin this process holds, resolved by manna as that pin, is the session minted for its proof: {pinned}",
    )
    mixed.end()
    print(
        f"  ok: {label}: {len(refusals)} answers coord cannot act on beneath agy pid {agy['pid']} each exited {NEEDS_AUTHORIZATION} and wrote nothing; never {parent_agent}; a contract answer, an unbound one and a held pin resolved"
    )


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        base = {
            k: v
            for k, v in os.environ.items()
            if k not in fx.THREAD_ENV_KEYS and k not in CONTRACT_CLEAR
        }
        # This suite is about the identity the hook gives a session. What a
        # bound session gets after that (agent-do's own hooks, Holy's pane
        # state) is tests/test_antigravity_lifecycle.py's, and is switched off
        # here: the replies below stay the neutral ones, and a stand-in bound
        # by this suite can never write a pane of whoever is running it.
        base["AGENT_DO_ANTIGRAVITY_LIFECYCLE"] = "off"
        for name in ("TMUX", "TMUX_PANE"):
            base.pop(name, None)
        base["AGENT_DO_HOME"] = str(root / "home")
        base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
        base["AGENT_DO_HOOK_AI"] = "off"
        base["MANNA_OPERATOR"] = "0"
        base["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
        # The pulse hook resolves `agent-do` from PATH: this checkout's.
        base["PATH"] = f"{ROOT}:{base.get('PATH', '')}"
        base.pop("AGENT_DO_ANTIGRAVITY_HOOK_LOG", None)
        estate = fx.Estate(root, "antigravity", base, enable=False)
        trust_stand_ins(base, root)
        # Seed coord with a complete pin, without choosing a row that this
        # caller has not yet proved it owns. Give it a fixture-owned anchor:
        # when a Runtime starts this suite, the suite is its session leader,
        # and anchoring here would share the seed with later anchorless children.
        seed_anchor = subprocess.Popen(
            [sys.executable, "-c", "import signal; signal.pause()"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            other = fx.Session(base, "other-session", anchor=seed_anchor)
            other.env.pop("AGENT_DO_COORD_SESSION")
            # A project that already runs coord: the hook never creates a board.
            seeded = fx.coord_json(["touch"], cwd=estate.primary, env=other.env)
            # Later scenarios address this peer by the name coord actually gave
            # it, after registration bound the row to the peer's own proof.
            other.env["AGENT_DO_COORD_SESSION"] = seeded["agent"]["session"]
            print("fixtures and contract:")
            fixture_truth(root, base)
            print("one Antigravity conversation:")
            conversation = str(uuid.uuid4())
            runtime = absent_native_identity(estate, root, base, conversation)
            held = bind_and_repeat(estate, other, runtime, conversation)
            two_conversations(estate, root, base, runtime, conversation, held)
            print("launched by another runtime:")
            nested_launch(estate, root, base, "claude")
            nested_launch(estate, root, base, "codex")
            inner_runtime_and_pins(estate, other, root, base, runtime, conversation)
            print("processes come and go:")
            resume(estate, root, base)
            reused_pane_and_pid(estate, other, root, base)
            print("what is not a credential:")
            wrong_proof(estate, root, base, runtime, conversation, held)
            runtime.end()
            print("where the ancestry cannot be read:")
            terminal_sandbox(estate, root, base)
            an_unseen_ancestry(estate, root, base)
            print("one process is one conversation:")
            one_process_two_conversations(estate, root, base)
            a_subagent_beside_its_parent(estate, root, base)
            print("who may bind:")
            only_a_hook_binds(estate, root, base)
            a_made_up_home(estate, root, base)
            what_a_hook_may_name(estate, root, base)
            one_process_at_a_time(estate, root, base)
            print("a manna coord cannot rely on:")
            mixed_versions(estate, root, base)
            print("a pin is held to its proof:")
            a_pin_under_the_lock(root)
        finally:
            if seed_anchor.poll() is None:
                seed_anchor.terminate()
            seed_anchor.wait()
            # A stand-in left running by a failed scenario, and the hook's
            # backgrounded writes, must both be gone before the estate is.
            for stand_in in Runtime.started:
                stand_in.end()
            drain_background_writers(root)
    print("antigravity identity tests passed")


if __name__ == "__main__":
    main()

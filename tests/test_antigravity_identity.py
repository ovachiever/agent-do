#!/usr/bin/env python3
"""An Antigravity CLI session is the conversation its own hook bound to the agy process (mn-9c9959).

Real coord, real manna, real hook adapter, isolated estate. The runtimes are
stand-ins: a shell reached through a symlink named `agy`, `claude` or `codex`,
so the process table shows that name exactly as it shows the real executable,
with a request loop running beneath it the way tool-call shells run beneath a
runtime. Every identity question is asked from a child of such a process, and
every answer comes from the binaries under test.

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
  6. the inner runtime decides (a Claude session started inside agy), and a
     complete explicit Manna pin is a credential under every runtime
  7. resume: a new agy process whose hook names the same conversation is the
     same actor, whether SessionStart or PreInvocation fires first
  8. reused pane and recycled pid: a new process inherits nothing
  9. wrong proof: a label is not a credential, a non-UUID is never bound, and
     only the nearest agy process binds
 10. the terminal sandbox: a shell that carries agy's marker and has no agent
     runtime visible above it is refused an identity by Manna and by coord,
     with or without a terminal, whatever else its environment says

Nothing here touches the developer's repositories or $HOME.
"""

from __future__ import annotations

import importlib.util
import json
import os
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
    "CLAUDE_THREAD_ID",
    "CLAUDE_SESSION_ID",
    "CLAUDE_AGENT_ID",
    "AGENT_DO_COORD_SESSION",
    "AGENT_DO_COORD_PID",
    "AGENT_DO_COORD_PID_START",
    "AGENT_DO_COORD_RUNTIME",
    "AGENT_DO_COORD_MODEL",
    "AGENT_DO_COORD_ANCHOR_NAMES",
    "CLAUDECODE",
    "ANTIGRAVITY_CONVERSATION_ID",
]
MARKER = "ANTIGRAVITY_CONVERSATION_ID"
EXPLICIT_PIN = {"MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"}

# The request loop beneath a stand-in runtime: one JSON request per line, run
# as this process's child, so everything it runs has the runtime above it.
RUNTIME_SCRIPT = r'''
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
    if req.get("pty"):
        master, slave = pty.openpty()
        try:
            proc = subprocess.run(req["argv"], env=env, cwd=req.get("cwd"), stdin=slave, capture_output=True, text=True)
        finally:
            os.close(slave)
            os.close(master)
    else:
        proc = subprocess.run(req["argv"], env=env, cwd=req.get("cwd"), input=req.get("stdin", ""), capture_output=True, text=True)
    print(json.dumps({"code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}), flush=True)
'''


class Runtime:
    """A stand-in runtime process tree, outermost name first: ["agy"], or ["claude", "agy"] for agy launched by Claude."""

    started: list["Runtime"] = []

    def __init__(self, root: Path, env: dict[str, str], chain: list[str], label: str) -> None:
        Runtime.started.append(self)
        bindir = root / "runtime-bin"
        bindir.mkdir(exist_ok=True)
        for name in chain:
            link = bindir / name
            if not link.exists():
                # A symlink keeps the name in the process table; a copy of a
                # platform binary is refused by macOS.
                link.symlink_to("/bin/bash")
        script = root / "runtime-loop.py"
        if not script.exists():
            script.write_text(RUNTIME_SCRIPT, encoding="utf-8")
        work = root / f"runtime-{label}"
        work.mkdir()
        # Innermost first: each level's shell runs the next and then exits
        # with its status, so no shell replaces itself with its child.
        inner = f'"{sys.executable}" "{script}"; exit $?\n'
        for depth in range(len(chain) - 1, -1, -1):
            level = work / f"level-{depth}.sh"
            level.write_text(inner, encoding="utf-8")
            inner = f'"{bindir / chain[depth]}" "{level}"; exit $?\n'
        launch_env = dict(env)
        launch_env["FIXTURE_TEST_PID"] = str(os.getpid())
        self.label = label
        self.chain_names = chain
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

    def named(self, name: str) -> dict:
        """The nearest process above the request loop with this name."""
        found = next((entry for entry in self.ancestors if entry["name"] == name), None)
        require(found is not None, f"{self.label}: a process named {name} is above the request loop: {self.ancestors}")
        return found

    def _ask(self, request: dict) -> dict:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def run(self, argv: list, *, cwd: Path, env: dict[str, str] | None = None, unset: list[str] | None = None,
            stdin: str = "", pty: bool = False) -> dict:
        return self._ask({"argv": [str(a) for a in argv], "env": env or {}, "unset": unset or [], "cwd": str(cwd), "stdin": stdin, "pty": pty})

    def json(self, argv: list, *, cwd: Path, env: dict[str, str] | None = None, what: str) -> dict:
        result = self.run(argv, cwd=cwd, env=env)
        require(result["code"] == 0, f"{what}: {' '.join(str(a) for a in argv)} failed ({result['code']}): {result['stdout']}{result['stderr']}")
        return json.loads(result["stdout"])

    def ok(self, argv: list, *, cwd: Path, env: dict[str, str] | None = None, what: str) -> str:
        result = self.run(argv, cwd=cwd, env=env)
        require(result["code"] == 0, f"{what}: {' '.join(str(a) for a in argv)} failed ({result['code']}): {result['stdout']}{result['stderr']}")
        return result["stdout"]

    def hook(self, event: str, payload: dict, *, cwd: Path, env: dict[str, str] | None = None) -> dict:
        """Run the adapter the way agy runs a hook: the event as its argument, the payload on stdin."""
        result = self.run([sys.executable, HOOK, event], cwd=cwd, env=env, stdin=json.dumps(payload))
        require(result["code"] == 0, f"the hook never fails the session ({event}): {result}")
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
    git_dir = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=str(estate.primary), text=True, capture_output=True, check=True).stdout.strip()
    return (estate.primary / git_dir).resolve() / "agent-do" / "coord"


def record(estate: fx.Estate, agent_id: str) -> dict:
    agents = json.loads((coord_dir(estate) / "agents.json").read_text(encoding="utf-8"))["agents"]
    require(agent_id in agents, f"coord carries a record for {agent_id}: {sorted(agents)}")
    return agents[agent_id]


def wait_for_record(estate: fx.Estate, agent_id: str, predicate, *, what: str, timeout: float = 30.0) -> dict:
    """A presence field the backgrounded hook write carries (the model) lands a moment after the hook returns."""
    deadline = time.monotonic() + timeout
    rec: dict = {}
    while time.monotonic() < deadline:
        try:
            rec = json.loads((coord_dir(estate) / "agents.json").read_text(encoding="utf-8"))["agents"].get(agent_id) or {}
        except (OSError, json.JSONDecodeError):
            rec = {}
        if rec and predicate(rec):
            return rec
        time.sleep(0.1)
    raise AssertionError(f"{what}: the record for {agent_id} never matched within {timeout:g}s: {rec}")


def wait_for_pulse(estate: fx.Estate, agent_id: str, predicate, *, what: str, timeout: float = 30.0) -> dict:
    """The pulse write is backgrounded by design; wait for the row it leaves."""
    path = coord_dir(estate) / "pulse.json"
    deadline = time.monotonic() + timeout
    row: dict = {}
    while time.monotonic() < deadline:
        if path.exists():
            try:
                row = json.loads(path.read_text(encoding="utf-8")).get("pulse", {}).get(agent_id) or {}
            except json.JSONDecodeError:
                row = {}
            if row and predicate(row):
                return row
        time.sleep(0.1)
    raise AssertionError(f"{what}: the pulse row for {agent_id} never matched within {timeout:g}s: {row}")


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
    listing = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True, check=False).stdout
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
        busy = {pid: cwd for pid, cwd in working_directories().items() if pid != os.getpid() and cwd.startswith(prefix)}
        if not busy:
            return
        require(time.monotonic() < deadline, f"background writers were still working under {root} after {timeout:g}s: {busy}")
        time.sleep(0.1)


def identity(runtime: Runtime, estate: fx.Estate, what: str) -> dict:
    return runtime.json([MANNA, "identity", "--json"], cwd=estate.primary, what=what)


UNBOUND = "no Antigravity conversation is bound"
USAGE = "Usage:"


def refused(runtime: Runtime, estate: fx.Estate, argv: list, what: str, *, saying: str = UNBOUND, **kwargs) -> str:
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
        result["code"] != 0 and "success: false" in text and USAGE not in text and UNBOUND not in text,
        f"{what}: expected manna to turn an identified session away from {item}, got {result}",
    )
    return text


def under_real_agy() -> bool:
    """True when this test itself runs beneath the Antigravity CLI, where no process can be the operator."""
    pid = os.getpid()
    while pid > 1:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True).stdout.split(None, 1)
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
        "agy" in names and "claude" in names and names.index("agy") < names.index("claude"),
        f"the stand-ins carry their names in the process table, agy nearest: {names}",
    )
    nested.end()
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    require(contract["contract"] == "launch-identity/1", f"the contract names its version: {contract.get('contract')}")
    clear = [entry["name"] for entry in contract["clear"]]
    require(clear == CONTRACT_CLEAR, f"the contract's clear list is the one this suite exercises: {clear}")
    require(contract["launcher_supplies"] == [], "a launcher supplies no identity")
    antigravity = contract["runtimes"]["antigravity"]
    require(antigravity["executable"] == "agy" and antigravity["resume"] == ["--conversation", "<conversation id>"], f"the Antigravity entry names its executable and resume: {antigravity}")
    # Every variable the two resolvers read is on the clear list.
    coord_source = COORD.read_text(encoding="utf-8")
    manna_source = (ROOT / "tools" / "agent-manna" / "src" / "main.rs").read_text(encoding="utf-8")
    for name in CONTRACT_CLEAR:
        require(name in coord_source or name in manna_source, f"{name} is read by coord or manna")
    print(f"  ok: stand-in process names {names}; contract {contract['contract']} clears {len(clear)} variables, supplies none")


def absent_native_identity(estate: fx.Estate, root: Path, base: dict[str, str]) -> Runtime:
    label = "absent native identity"
    runtime = Runtime(root, base, ["agy"], "alpha")
    agy = runtime.named("agy")
    item = estate.create(f"antigravity: {label}")

    message = refused(runtime, estate, [MANNA, "identity", "--json"], f"{label}: identity")
    require("Antigravity" in message and "--antigravity" in message and str(agy["pid"]) in message, f"{label}: the refusal names the runtime, its process and the remedy: {message}")
    refused(runtime, estate, [MANNA, "claim", item], f"{label}: claim")
    require(estate.row(item)["status"] == "open", f"{label}: nothing was claimed: {estate.row(item)}")

    # The operator's shape (a terminal on stdin, nothing pinned) is still not
    # the operator beneath agy: the terminal is the agent's.
    refused(runtime, estate, [MANNA, "identity", "--json"], f"{label}: identity with a terminal on stdin", pty=True)
    refused(runtime, estate, [MANNA, "claim", item], f"{label}: claim with a terminal on stdin", pty=True)
    require(estate.row(item)["status"] == "open", f"{label}: a terminal on stdin claimed nothing: {estate.row(item)}")
    if under_real_agy():
        print("  note: this suite runs beneath agy, where the operator shape cannot be shown as a control")
    else:
        control = fx.operator_manna(["identity", "--json"], cwd=estate.primary, env={**base, "MANNA_OPERATOR": "1"})
        require(control.returncode == 0 and json.loads(control.stdout)["operator"] is True, f"{label}: the same shape outside agy is the operator: {control.stdout}{control.stderr}")

    # Reads need no identity.
    shown = runtime.json([MANNA, "show", item, "--json"], cwd=estate.primary, what=f"{label}: show")
    require(shown["issue"]["id"] == item, f"{label}: an unbound session still reads the board")

    first = runtime.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami")
    second = runtime.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami again")
    require(
        first["runtime"] == "antigravity" and first["native_identity"]["status"] == "unbound" and first["native_identity"]["reason"],
        f"{label}: coord says the runtime and that nothing is bound, with the reason: {first}",
    )
    require(first["agent_id"] == second["agent_id"], f"{label}: one session per process, not per command: {first['agent_id']} vs {second['agent_id']}")
    require(
        first["pid"] == agy["pid"] and first["anchor"] == "runtime" and first["anchor_verified"] is True and first["manna"] is None,
        f"{label}: keyed to the agy process, holding no Manna identity: {first}",
    )
    print(f"  ok: {label}: manna refused (exit {NEEDS_AUTHORIZATION}) with and without a terminal; coord {first['agent_id']} unbound on agy pid {agy['pid']}")
    return runtime


def bind_and_repeat(estate: fx.Estate, other: fx.Session, runtime: Runtime, conversation: str) -> str:
    label = "bind and repeated tools"
    agy = runtime.named("agy")
    reply = runtime.hook("SessionStart", payload(conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    require(reply == {}, f"{label}: SessionStart replies with nothing to inject: {reply}")

    answers = [identity(runtime, estate, f"{label}: identity {n}") for n in range(3)]
    require(
        all(a["session"] == label_for(conversation) and a["proof"] == answers[0]["proof"] and a["operator"] is False for a in answers),
        f"{label}: every call is the same actor: {answers}",
    )
    host = answers[0]["host"]
    require(
        host["runtime"] == "antigravity" and host["conversation"] == conversation and host["pid"] == agy["pid"] and host["event"] == "SessionStart",
        f"{label}: the identity is the conversation bound to the agy process: {host}",
    )
    proof = answers[0]["proof"]

    # The hook's own touch registered presence under the conversation, and
    # the model it reported followed with the backgrounded write.
    rec = wait_for_record(estate, agent_for(conversation), lambda r: r.get("model") == MODEL, what=f"{label}: model")
    require(
        rec["runtime"] == "antigravity" and rec["pid"] == agy["pid"] and rec["anchor"] == "runtime" and rec["anchor_verified"] is True
        and rec["identity_source"] == "antigravity:conversationId" and rec["identity_raw"] == conversation and rec["model"] == MODEL
        and rec["manna"]["proof"] == proof and rec["manna"]["session"] == label_for(conversation),
        f"{label}: the hook registered the session with its runtime, anchor, model and proof: {rec}",
    )
    whoami = [runtime.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami {n}") for n in range(2)]
    require(
        all(w["agent_id"] == agent_for(conversation) and w["runtime"] == "antigravity" and w["native_identity"]["status"] == "bound"
            and w["native_identity"]["conversation"] == conversation and w["manna"]["proof"] == proof for w in whoami),
        f"{label}: tool calls resolve the same coord session: {whoami}",
    )

    # Claim, read, release, claim again, close.
    released = estate.create(f"antigravity: {label} (released)")
    closed = estate.create(f"antigravity: {label} (closed)")
    runtime.ok([MANNA, "claim", released], cwd=estate.primary, what=f"{label}: claim")
    row = estate.row(released)
    require(row["claimed_by"] == label_for(conversation) and row["claim_token_hash"] == proof, f"{label}: the claim carries the conversation's label and proof: {row}")
    listed = runtime.run([MANNA, "list", "--status", "in_progress"], cwd=estate.primary)
    require(listed["code"] == 0 and released in listed["stdout"], f"{label}: the session reads its claim on the board: {listed}")
    worker = runtime.json([COORD, "worker", released, "--json"], cwd=estate.primary, what=f"{label}: worker")
    require(agent_for(conversation) in json.dumps(worker) and "ambiguous" not in json.dumps(worker.get("session") or {}), f"{label}: coord resolves the item's worker to this session: {worker}")
    runtime.ok([MANNA, "abandon", released], cwd=estate.primary, what=f"{label}: abandon")
    require(estate.row(released)["status"] == "open", f"{label}: the release reopened the row: {estate.row(released)}")
    runtime.ok([MANNA, "claim", closed], cwd=estate.primary, what=f"{label}: claim to close")
    estate.external_commit("src/antigravity.txt", "work\n", f"feat: antigravity lane\n\nManna: {closed}")
    runtime.ok([MANNA, "done", closed], cwd=estate.primary, what=f"{label}: done")
    require(estate.row(closed)["status"] == "done", f"{label}: the session closed its own item: {estate.row(closed)}")

    # A drop addressed to the item reaches the session by its claim proof.
    held = estate.create(f"antigravity: {label} (held)")
    runtime.ok([MANNA, "claim", held], cwd=estate.primary, what=f"{label}: claim held")
    note = estate.primary / "note.md"
    note.write_text("for the worker\n", encoding="utf-8")
    fx.coord_json(["drop", "add", str(note), "--for-item", held, "--note", "read this"], cwd=estate.primary, env=other.env)
    drops = runtime.json([COORD, "drops", "--for-me", "--json"], cwd=estate.primary, what=f"{label}: drops")
    mine = [d for d in drops["drops"] if d.get("path") == "note.md"]
    require(len(mine) == 1, f"{label}: the drop addressed to the item reached the Antigravity session: {drops}")
    runtime.json([COORD, "drop", "ack", mine[0]["id"], "--json"], cwd=estate.primary, what=f"{label}: ack")
    interrupts = runtime.json([COORD, "interrupts", "--json"], cwd=estate.primary, what=f"{label}: interrupts")
    require(isinstance(interrupts.get("interrupts"), list), f"{label}: the session reads its interrupts: {interrupts}")

    # The other events: neutral replies, pulse rows, nothing disturbed.
    agent = agent_for(conversation)
    reply = runtime.hook("PreInvocation", payload(conversation, estate.primary, "PreInvocation", invocationNum=0, initialNumSteps=1, lastUserInput="Fix the failing unit test"), cwd=estate.primary)
    require(reply == {}, f"{label}: PreInvocation injects nothing: {reply}")
    wait_for_pulse(estate, agent, lambda r: r.get("latest_prompt") == "Fix the failing unit test" and r.get("turns") == 1, what=f"{label}: turn start")
    tool = {"name": "run_command", "args": {"CommandLine": "npm test", "Cwd": str(estate.primary)}, "id": "call-1"}
    reply = runtime.hook("PreToolUse", payload(conversation, estate.primary, "PreToolUse", toolCall=tool, stepIdx=3), cwd=estate.primary)
    require(reply == {"decision": "allow"}, f"{label}: PreToolUse never gates a tool: {reply}")
    wait_for_pulse(estate, agent, lambda r: r.get("activity") == "run_command" and r.get("status") == "working", what=f"{label}: tool start")
    reply = runtime.hook("PostToolUse", payload(conversation, estate.primary, "PostToolUse", toolCall=tool, stepIdx=3, error=""), cwd=estate.primary)
    require(reply == {}, f"{label}: PostToolUse replies with the empty object: {reply}")
    # A second model call in the same turn is not a second turn.
    runtime.hook("PreInvocation", payload(conversation, estate.primary, "PreInvocation", invocationNum=1, initialNumSteps=5, lastUserInput="Fix the failing unit test"), cwd=estate.primary)
    reply = runtime.hook("Stop", payload(conversation, estate.primary, "Stop", executionNum=1, terminationReason="model_stop", error="", fullyIdle=True), cwd=estate.primary)
    require(reply == {"decision": "allow"}, f"{label}: Stop lets the agent stop: {reply}")
    final = wait_for_pulse(estate, agent, lambda r: r.get("status") == "finished", what=f"{label}: turn end")
    require(final.get("turns") == 1, f"{label}: one prompt is one turn however many model calls it took: {final}")
    rec = record(estate, agent)
    require(
        rec["runtime"] == "antigravity" and rec["pid"] == agy["pid"] and rec["anchor_verified"] is True and rec["manna"]["proof"] == proof and rec["model"] == MODEL,
        f"{label}: backgrounded pulse writes left the runtime, anchor, proof and model alone: {rec}",
    )
    again = identity(runtime, estate, f"{label}: identity after the turn")
    require(again["proof"] == proof and again["host"]["event"] == "SessionStart", f"{label}: rebinding the same conversation changed nothing: {again}")
    print(f"  ok: {label}: {label_for(conversation)} / {agent} on agy pid {agy['pid']}; claimed, read, released and closed; drop delivered; pulse working -> finished in 1 turn")
    return held


def two_conversations(estate: fx.Estate, root: Path, base: dict[str, str], first: Runtime, first_conversation: str, held: str) -> None:
    label = "two conversations"
    other_conversation = str(uuid.uuid4())
    second = Runtime(root, base, ["agy"], "beta")
    second.hook("SessionStart", payload(other_conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    a = identity(first, estate, f"{label}: first")
    b = identity(second, estate, f"{label}: second")
    require(a["session"] != b["session"] and a["proof"] != b["proof"] and b["session"] == label_for(other_conversation), f"{label}: two labels and two proofs: {a} {b}")
    before = estate.row(held)
    for verb in ("abandon", "done"):
        denied(second, estate, verb, held, f"{label}: the second conversation cannot {verb} the first one's item")
    require(estate.row(held) == before, f"{label}: the first conversation's claim is untouched: {estate.row(held)}")

    first.json([COORD, "focus", "set", "first lane", "--path", "src/first", "--json"], cwd=estate.primary, what=f"{label}: first focus")
    second.json([COORD, "focus", "set", "second lane", "--path", "src/second", "--json"], cwd=estate.primary, what=f"{label}: second focus")
    shown = first.json([COORD, "focus", "show", "--json"], cwd=estate.primary, what=f"{label}: first focus show")
    require((shown.get("focus") or {}).get("goal") == "first lane", f"{label}: each conversation keeps its own focus: {shown}")
    second.end()
    print(f"  ok: {label}: {a['session']} and {b['session']} are separate actors; neither moved the other's claim or focus")


def leaked_environment(parent_env: dict[str, str], parent: Runtime, parent_name: str) -> dict[str, str]:
    """Everything the contract says to clear, still set to the launcher's values.

    The explicit pin is left out here: a complete pin is a credential by
    design and is exercised on its own below.
    """
    anchor = parent.named(parent_name)
    env = dict(parent_env)
    values = {
        "CODEX_THREAD_ID": parent_env.get("CODEX_THREAD_ID", "019f0000-0000-7000-8000-00000000c0de"),
        "CLAUDE_THREAD_ID": parent_env.get("CLAUDE_SESSION_ID", "leaked-claude-thread"),
        "CLAUDE_SESSION_ID": parent_env.get("CLAUDE_SESSION_ID", "leaked-claude-session"),
        "CLAUDE_AGENT_ID": "leaked-claude-agent",
        "AGENT_DO_COORD_SESSION": parent_env.get("AGENT_DO_COORD_SESSION", "leaked-coord-session"),
        "AGENT_DO_COORD_PID": str(anchor["pid"]),
        "AGENT_DO_COORD_PID_START": anchor["lstart"],
        "AGENT_DO_COORD_RUNTIME": parent_name,
        "AGENT_DO_COORD_MODEL": "the-launcher-model",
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


def nested_launch(estate: fx.Estate, root: Path, base: dict[str, str], parent_name: str) -> None:
    label = f"agy launched by {parent_name}"
    parent_session = str(uuid.uuid4())
    if parent_name == "claude":
        # What the Claude session-start hook leaves in a lane's shells.
        parent_env = {**base, "CLAUDE_SESSION_ID": parent_session, "AGENT_DO_COORD_SESSION": parent_session, "CLAUDECODE": "1"}
        parent_label, parent_agent = f"claude-{compact(parent_session, 16)}", f"session-{compact(parent_session, 12)}"
    else:
        # Codex exports its thread id and nothing else.
        parent_env = {**base, "CODEX_THREAD_ID": parent_session}
        parent_label = parent_agent = f"codex-{compact(parent_session, 16)}"
    parent = Runtime(root, parent_env, [parent_name], f"{parent_name}-parent")
    parent_identity = identity(parent, estate, f"{label}: parent identity")
    require(parent_identity["session"] == parent_label and "host" not in parent_identity, f"{label}: the parent resolves from its environment as before: {parent_identity}")
    parent_who = parent.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: parent whoami")
    require(
        parent_who["agent_id"] == parent_agent and parent_who["runtime"] == parent_name and parent_who["pid"] == parent.named(parent_name)["pid"] and "native_identity" not in parent_who,
        f"{label}: the parent's coord session, runtime and anchor are unchanged: {parent_who}",
    )
    item = estate.create(f"antigravity: {label}")
    parent.ok([MANNA, "claim", item], cwd=estate.primary, what=f"{label}: parent claim")
    parent.json([COORD, "focus", "set", f"{parent_name} lane", "--path", f"src/{parent_name}", "--json"], cwd=estate.primary, what=f"{label}: parent focus")
    claimed = estate.row(item)
    parent_record = record(estate, parent_agent)

    child = Runtime(root, leaked_environment(parent_env, parent, parent_name), [parent_name, "agy"], f"{parent_name}-child")
    agy = child.named("agy")

    def parent_untouched(stage: str) -> None:
        require(estate.row(item) == claimed, f"{label}, {stage}: the parent's claim is unchanged: {estate.row(item)}")
        now = record(estate, parent_agent)
        require(
            now["pid"] == parent_record["pid"] and now["pid_start"] == parent_record["pid_start"] and now["runtime"] == parent_name
            and now["last_seen"] == parent_record["last_seen"] and now.get("model") == parent_record.get("model"),
            f"{label}, {stage}: the parent's presence record was not written by the child: {now}",
        )
        focus = json.loads((coord_dir(estate) / "focus.json").read_text(encoding="utf-8"))["focus"]
        require(focus[parent_agent]["goal"] == f"{parent_name} lane", f"{label}, {stage}: the parent's focus is its own: {focus.get(parent_agent)}")

    # Before the child's hook has run: nobody, and certainly not the parent.
    message = refused(child, estate, [MANNA, "identity", "--json"], f"{label}: child identity before its hook")
    require(parent_label not in message, f"{label}: the refusal does not name the parent: {message}")
    for verb in ("abandon", "done", "claim"):
        refused(child, estate, [MANNA, verb, item], f"{label}: child {verb} before its hook")
    unbound = child.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: child whoami before its hook")
    require(
        unbound["agent_id"] != parent_agent and unbound["runtime"] == "antigravity" and unbound["pid"] == agy["pid"]
        and unbound["native_identity"]["status"] == "unbound" and unbound["manna"] is None and unbound.get("model") is None,
        f"{label}: unbound, the child is keyed to its own agy process and carries nothing of the parent's: {unbound}",
    )
    child_path = f"src/{parent_name}-child"
    child.json([COORD, "focus", "set", "child before hook", "--path", child_path, "--json"], cwd=estate.primary, what=f"{label}: child focus before its hook")
    parent_untouched("before the child's hook")

    # The child's own hook, run in that same leaked environment.
    conversation = str(uuid.uuid4())
    child.hook("SessionStart", payload(conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    bound = identity(child, estate, f"{label}: child identity")
    require(
        bound["session"] == label_for(conversation) and bound["proof"] != parent_identity["proof"] and bound["host"]["pid"] == agy["pid"],
        f"{label}: bound, the child is its own conversation: {bound}",
    )
    wait_for_record(estate, agent_for(conversation), lambda r: r.get("model") == MODEL, what=f"{label}: the child's model")
    who = child.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: child whoami")
    require(
        who["agent_id"] == agent_for(conversation) and who["runtime"] == "antigravity" and who["pid"] == agy["pid"]
        and who["manna"]["proof"] == bound["proof"] and who["model"] == MODEL,
        f"{label}: the child's coord session, anchor, proof and model are its own: {who}",
    )
    for verb in ("abandon", "done"):
        denied(child, estate, verb, item, f"{label}: the bound child cannot {verb} the parent's item")
    child.json([COORD, "claim", child_path, "--reason", "child work", "--json"], cwd=estate.primary, what=f"{label}: child path claim")
    claims = json.loads((coord_dir(estate) / "claims.json").read_text(encoding="utf-8"))["claims"]
    owners = {c["owner"] for c in claims if c.get("path") == child_path}
    require(owners == {agent_for(conversation)}, f"{label}: the child publishes as itself: {owners}")
    own = estate.create(f"antigravity: {label} (child's own)")
    child.ok([MANNA, "claim", own], cwd=estate.primary, what=f"{label}: child claims its own item")
    require(estate.row(own)["claimed_by"] == label_for(conversation), f"{label}: the child's claim is the child's: {estate.row(own)}")
    parent_untouched("after the child's hook")

    # And the parent is still itself with a bound agy beneath it.
    after = identity(parent, estate, f"{label}: parent identity afterwards")
    require(after["session"] == parent_label and after["proof"] == parent_identity["proof"], f"{label}: the parent's identity did not move: {after}")
    parent.ok([MANNA, "abandon", item], cwd=estate.primary, what=f"{label}: parent releases its own item")
    child.ok([MANNA, "abandon", own], cwd=estate.primary, what=f"{label}: child releases its own item")
    child.end()
    parent.end()
    print(f"  ok: {label}: {parent_label} kept its claim, focus and record; the child was nobody until its hook ran, then {label_for(conversation)} on agy pid {agy['pid']}")


def inner_runtime_and_pins(estate: fx.Estate, root: Path, base: dict[str, str], outer: Runtime, outer_conversation: str) -> None:
    label = "the inner runtime decides"
    inner_session = str(uuid.uuid4())
    # A Claude session started from inside agy, after its own hook pinned it.
    inner_env = {**base, "CLAUDE_SESSION_ID": inner_session, "AGENT_DO_COORD_SESSION": inner_session, "CLAUDECODE": "1"}
    inner = Runtime(root, inner_env, ["agy", "claude"], "inner-claude")
    # Bind the outer agy of this tree too, so a wrong walk would find something.
    outer_of_inner = inner.named("agy")
    names = [entry["name"] for entry in inner.ancestors]
    require(names.index("claude") < names.index("agy"), f"{label}: claude is the nearest runtime: {names}")
    got = identity(inner, estate, f"{label}: identity")
    require(got["session"] == f"claude-{compact(inner_session, 16)}" and "host" not in got, f"{label}: a Claude session inside agy is that Claude session: {got}")
    who = inner.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: whoami")
    require(who["runtime"] == "claude" and who["agent_id"] == f"session-{compact(inner_session, 12)}" and who["pid"] == inner.named("claude")["pid"], f"{label}: coord agrees: {who}")
    # It cannot bind the agy above it either: agy is not its nearest runtime.
    refused(inner, estate, [MANNA, "identity", "--bind-hook", "antigravity", "--json"], f"{label}: only the nearest agy process binds",
            saying="nearest agent runtime", stdin=json.dumps(payload(outer_conversation, estate.primary, "SessionStart")))
    require(not binding_file(base, outer_of_inner["pid"]).exists(), f"{label}: nothing was bound to the outer agy")
    inner.end()

    # A complete explicit pin is a credential under every runtime, agy included.
    pinned = fx.Session(base, "pinned-lane")
    pin_env = {name: pinned.env[name] for name in ("MANNA_SESSION_ID", "MANNA_SESSION_TOKEN", "AGENT_DO_COORD_SESSION", "AGENT_DO_COORD_PID", "AGENT_DO_COORD_PID_START")}
    got = outer.json([MANNA, "identity", "--json"], cwd=estate.primary, env=pin_env, what=f"{label}: pinned identity under agy")
    require(got["session"] == "pinned-lane" and "host" not in got, f"{label}: the pin outranks the binding, and says so by omitting the host block: {got}")
    who = outer.json([COORD, "whoami", "--json"], cwd=estate.primary, env=pin_env, what=f"{label}: pinned whoami under agy")
    require(
        who["agent_id"] == "session-pinnedlane" and who["anchor"] == "explicit" and who["manna"]["session"] == "pinned-lane" and "native_identity" not in who,
        f"{label}: a scripted lane's coord pins are its own beneath agy as anywhere: {who}",
    )
    # Half a pin is nobody, beneath agy as anywhere.
    half = outer.run([MANNA, "identity", "--json"], cwd=estate.primary, env={"MANNA_SESSION_ID": "pinned-lane"})
    require(half["code"] == NEEDS_AUTHORIZATION and "MANNA_SESSION_TOKEN is missing" in half["stdout"], f"{label}: a label without its token is refused: {half}")
    still = identity(outer, estate, f"{label}: unpinned identity under agy")
    require(still["session"] == label_for(outer_conversation), f"{label}: without the pin the conversation is the actor again: {still}")
    print(f"  ok: {label}: claude inside agy resolved claude-{compact(inner_session, 16)}; a complete pin resolved pinned-lane; half a pin was refused")


def binding_file(base: dict[str, str], pid: int) -> Path:
    return Path(base["AGENT_DO_HOME"]) / "manna" / "host-sessions" / "antigravity" / f"{pid}.json"


def resume(estate: fx.Estate, root: Path, base: dict[str, str]) -> None:
    label = "resume"
    conversation = str(uuid.uuid4())
    first = Runtime(root, base, ["agy"], "resume-one")
    first.hook("SessionStart", payload(conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    original = identity(first, estate, f"{label}: original")
    item = estate.create(f"antigravity: {label}")
    first.ok([MANNA, "claim", item], cwd=estate.primary, what=f"{label}: claim")
    first_pid = first.named("agy")["pid"]
    first.end()

    # `agy --conversation <id>` is a new process; its hook names the same conversation.
    second = Runtime(root, base, ["agy"], "resume-two")
    second_pid = second.named("agy")["pid"]
    require(second_pid != first_pid, f"{label}: the resumed session is another process: {first_pid} vs {second_pid}")
    refused(second, estate, [MANNA, "identity", "--json"], f"{label}: the new process before its hook")
    second.hook("SessionStart", payload(conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    resumed = identity(second, estate, f"{label}: resumed")
    require(
        resumed["session"] == original["session"] and resumed["proof"] == original["proof"] and resumed["host"]["pid"] == second_pid,
        f"{label}: the same conversation is the same actor on the new process: {resumed} vs {original}",
    )
    rec = record(estate, agent_for(conversation))
    require(rec["pid"] == second_pid and rec["anchor_verified"] is True and not rec.get("dead"), f"{label}: the coord session moved to the new process and reads live: {rec}")
    require(estate.row(item)["claim_token_hash"] == resumed["proof"], f"{label}: the claim is still this actor's")
    second.end()

    # A resume whose first event is the model call, not SessionStart.
    third = Runtime(root, base, ["agy"], "resume-three")
    third_pid = third.named("agy")["pid"]
    third.hook("PreInvocation", payload(conversation, estate.primary, "PreInvocation", invocationNum=0, initialNumSteps=7, lastUserInput="continue"), cwd=estate.primary)
    again = identity(third, estate, f"{label}: resumed without SessionStart")
    require(again["proof"] == original["proof"] and again["host"]["event"] == "PreInvocation", f"{label}: the first event of any kind binds: {again}")
    rec = record(estate, agent_for(conversation))
    require(rec["pid"] == third_pid and rec["manna"]["proof"] == original["proof"], f"{label}: and registers presence for the new process: {rec}")
    third.ok([MANNA, "abandon", item], cwd=estate.primary, what=f"{label}: the resumed actor releases its claim")
    require(estate.row(item)["status"] == "open", f"{label}: authority over the claim survived two resumes")
    require(not binding_file(base, first_pid).exists() and not binding_file(base, second_pid).exists(), f"{label}: bindings of ended processes were pruned")
    third.end()
    print(f"  ok: {label}: {original['session']} kept its proof across agy pids {first_pid}, {second_pid}, {third_pid} and released its own claim at the end")


def reused_pane_and_pid(estate: fx.Estate, other: fx.Session, root: Path, base: dict[str, str]) -> None:
    label = "reused pane and recycled pid"
    pane_env = {**base, "TMUX_PANE": "%77"}
    former_conversation = str(uuid.uuid4())
    former = Runtime(root, pane_env, ["agy"], "pane-former")
    former.hook("SessionStart", payload(former_conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    item = estate.create(f"antigravity: {label}")
    former.ok([MANNA, "claim", item], cwd=estate.primary, what=f"{label}: former claim")
    claimed = estate.row(item)
    former.end()

    # Another agy process in the same pane.
    newcomer = Runtime(root, pane_env, ["agy"], "pane-newcomer")
    pid = newcomer.named("agy")["pid"]
    # A binding left by an earlier process that had this pid: same file name,
    # another start time, the former actor's conversation.
    stale = binding_file(base, pid)
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(json.dumps({
        "version": 1, "runtime": "antigravity", "pid": pid, "pid_start": "Thu Jan 1 00:00:00 1970",
        "conversation": former_conversation, "bound_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")
    stale.chmod(0o600)
    for verb in ("identity", "abandon", "done"):
        argv = [MANNA, verb, "--json"] if verb == "identity" else [MANNA, verb, item]
        refused(newcomer, estate, argv, f"{label}: newcomer {verb} before its hook")
    require(estate.row(item) == claimed, f"{label}: the former actor's claim was not inherited: {estate.row(item)}")
    who = newcomer.json([COORD, "whoami", "--json"], cwd=estate.primary, what=f"{label}: newcomer whoami")
    require(
        who["agent_id"] != agent_for(former_conversation) and who["native_identity"]["status"] == "unbound" and who["pane"] == "%77",
        f"{label}: the pane's new occupant is not its former one: {who}",
    )
    peers = fx.coord_json(["peers", "--all"], cwd=estate.primary, env=other.env)["peers"]
    # A host finds the row by the conversation id itself, not by rebuilding an agent id.
    former_rows = [p for p in peers if p["session"] == former_conversation]
    require(
        len(former_rows) == 1 and former_rows[0]["agent_id"] == agent_for(former_conversation) and former_rows[0]["runtime"] == "antigravity"
        and former_rows[0]["identity_source"] == "antigravity:conversationId",
        f"{label}: peers carries the conversation id on exactly one row: {former_rows}",
    )
    former_row = former_rows[0]
    require(former_row["status"] == "dead", f"{label}: the former occupant reads dead once its process is gone: {former_row['status']}")

    # The newcomer's own hook: its own conversation, and still not the former's.
    conversation = str(uuid.uuid4())
    newcomer.hook("SessionStart", payload(conversation, estate.primary, "SessionStart"), cwd=estate.primary)
    got = identity(newcomer, estate, f"{label}: newcomer identity")
    require(got["session"] == label_for(conversation) and got["proof"] != claimed["claim_token_hash"], f"{label}: the newcomer is its own conversation: {got}")
    for verb in ("abandon", "done"):
        denied(newcomer, estate, verb, item, f"{label}: bound, the newcomer still cannot {verb} the former actor's item")
    require(estate.row(item) == claimed, f"{label}: the former actor's claim is unchanged: {estate.row(item)}")
    newcomer.end()
    print(f"  ok: {label}: a stale binding for pid {pid} and the same pane gave the newcomer nothing; the former session read dead, its claim intact")


def wrong_proof(estate: fx.Estate, root: Path, base: dict[str, str], runtime: Runtime, conversation: str, held: str) -> None:
    label = "wrong proof"
    claimed = estate.row(held)
    # Knowing the label is not holding the proof.
    forged = {**base, "MANNA_SESSION_ID": label_for(conversation), "MANNA_SESSION_TOKEN": "f" * 64}
    for verb in ("abandon", "done"):
        proc = fx.manna([verb, held], cwd=estate.primary, env=forged)
        text = proc.stdout + proc.stderr
        require(
            proc.returncode != 0 and "success: false" in text and USAGE not in text,
            f"{label}: the label with another token cannot {verb} the item: {text}",
        )
    require(estate.row(held) == claimed, f"{label}: the claim is unchanged: {estate.row(held)}")

    # A display name is never bound, and the hook still answers.
    fresh = Runtime(root, base, ["agy"], "wrong-proof")
    for not_an_id in (MODEL, label_for(conversation), "", "../../etc/passwd"):
        body = payload(str(uuid.uuid4()), estate.primary, "SessionStart")
        body["conversationId"] = not_an_id
        reply = fresh.hook("SessionStart", body, cwd=estate.primary)
        require(reply == {}, f"{label}: the hook answers a payload it cannot bind: {reply}")
        refused(fresh, estate, [MANNA, "identity", "--json"], f"{label}: unbound after conversationId {not_an_id!r}")
    refused(fresh, estate, [MANNA, "identity", "--bind-hook", "antigravity", "--json"], f"{label}: binding a label directly",
            saying="conversation UUID", stdin=json.dumps({"conversationId": MODEL}))
    refused(fresh, estate, [MANNA, "identity", "--bind-hook", "claude", "--json"], f"{label}: binding for a runtime that rides the environment",
            saying="ride the environment", stdin=json.dumps({"conversationId": conversation}))
    malformed = fresh.run([MANNA, "identity", "--bind-hook", "antigravity", "--json"], cwd=estate.primary, stdin="not json")
    require(malformed["code"] != 0 and "nothing was bound" in malformed["stdout"] and USAGE not in malformed["stdout"] + malformed["stderr"], f"{label}: a malformed payload binds nothing: {malformed}")
    require(not binding_file(base, fresh.named("agy")["pid"]).exists(), f"{label}: no binding file was written")
    fresh.end()

    # Outside agy there is nothing to bind to.
    if not under_real_agy():
        proc = subprocess.run([str(MANNA), "identity", "--bind-hook", "antigravity", "--json"], cwd=str(estate.primary), env=base, input=json.dumps({"conversationId": conversation}), text=True, capture_output=True)
        require(proc.returncode == NEEDS_AUTHORIZATION and "nearest agent runtime" in proc.stdout, f"{label}: no agy above the caller, nothing bound: {proc.stdout}{proc.stderr}")
    still = identity(runtime, estate, f"{label}: the bound session afterwards")
    require(still["session"] == label_for(conversation) and still["proof"] == claimed["claim_token_hash"], f"{label}: none of it moved the real session: {still}")
    print(f"  ok: {label}: a forged token, four non-UUID conversation ids and binds outside agy all changed nothing for {label_for(conversation)}")


# What a tool shell inside agy's terminal sandbox, or a job detached from
# agy, looks like to agent-do: the marker in the environment and no runtime
# above. The command runs in a subshell that outlives its parent, so its
# ancestry ends at init; the pause lets the parent be gone before it looks.
DETACHED = r'''
( sleep 0.5; "$@" > "$OUT" 2> "$ERR" < "$IN"; echo $? > "$CODE"; : > "$DONE" ) &
disown 2>/dev/null || true
exit 0
'''


def run_detached(root: Path, argv: list, *, cwd: Path, env: dict[str, str], label: str, terminal: bool = False) -> tuple[int, str]:
    """Run argv with no agent runtime among its ancestors. Returns (exit code, output)."""
    out, err, code, done = (root / f"detached-{label}.{part}" for part in ("out", "err", "code", "done"))
    master = slave = None
    stdin_path = "/dev/null"
    if terminal:
        import pty
        master, slave = pty.openpty()
        stdin_path = os.ttyname(slave)
    try:
        proc = subprocess.run(
            ["bash", "-c", DETACHED, "detached", *[str(a) for a in argv]],
            cwd=str(cwd), env={**env, "OUT": str(out), "ERR": str(err), "CODE": str(code), "DONE": str(done), "IN": stdin_path},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        require(proc.returncode == 0, f"{label}: the launcher shell exited cleanly")
        deadline = time.monotonic() + 30
        while not done.exists():
            require(time.monotonic() < deadline, f"{label}: the detached command did not finish")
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
    leaked = {**marked, "CLAUDE_SESSION_ID": str(uuid.uuid4()), "AGENT_DO_COORD_SESSION": str(uuid.uuid4()), "CODEX_THREAD_ID": str(uuid.uuid4()), "CLAUDECODE": "1"}
    for name, env, terminal in (("marker only", marked, False), ("marker and a terminal", {**marked, "MANNA_OPERATOR": "1"}, True), ("marker and a launcher's variables", leaked, False)):
        code, text = run_detached(root, [MANNA, "identity", "--json"], cwd=estate.primary, env=env, label=f"identity-{name.replace(' ', '-')}", terminal=terminal)
        require(code == NEEDS_AUTHORIZATION and MARKER in text and "outside the sandbox" in text and USAGE not in text, f"{label}: manna identity with {name} is refused for that reason: {code} {text}")
        code, text = run_detached(root, [MANNA, "claim", item], cwd=estate.primary, env=env, label=f"claim-{name.replace(' ', '-')}", terminal=terminal)
        require(code == NEEDS_AUTHORIZATION and MARKER in text, f"{label}: manna claim with {name} is refused: {code} {text}")
        code, text = run_detached(root, [COORD, "whoami", "--json"], cwd=estate.primary, env=env, label=f"whoami-{name.replace(' ', '-')}", terminal=terminal)
        require(code == NEEDS_AUTHORIZATION and json.loads(text)["success"] is False and MARKER in json.loads(text)["error"], f"{label}: coord whoami with {name} is refused: {code} {text}")
    require(estate.row(item)["status"] == "open", f"{label}: nothing was claimed: {estate.row(item)}")

    # The premise: the same detached shapes without the marker are what they always were.
    code, text = run_detached(root, [MANNA, "identity", "--json"], cwd=estate.primary, env={**base, "CLAUDE_SESSION_ID": "unmarked-claude-session"}, label="control-env")
    require(code == 0 and json.loads(text)["session"] == "claude-unmarkedclaudese", f"{label}: without the marker a detached shell resolves from its environment as before: {code} {text}")
    code, text = run_detached(root, [COORD, "whoami", "--json"], cwd=estate.primary, env={**base, "AGENT_DO_COORD_SESSION": "unmarked-coord"}, label="control-coord")
    require(code == 0 and json.loads(text)["agent_id"] == "session-unmarkedcoor", f"{label}: and coord likewise: {code} {text}")
    # A complete explicit pin is still a credential here.
    pinned = fx.Session(base, "sandbox-pinned")
    code, text = run_detached(root, [MANNA, "identity", "--json"], cwd=estate.primary, env={**marked, "MANNA_SESSION_ID": pinned.env["MANNA_SESSION_ID"], "MANNA_SESSION_TOKEN": pinned.env["MANNA_SESSION_TOKEN"]}, label="control-pin")
    require(code == 0 and json.loads(text)["session"] == "sandbox-pinned", f"{label}: a complete pin still identifies its holder: {code} {text}")
    # Reads need no identity.
    code, text = run_detached(root, [MANNA, "show", item, "--json"], cwd=estate.primary, env=marked, label="read")
    require(code == 0 and json.loads(text)["issue"]["id"] == item, f"{label}: the board is still readable: {code} {text}")
    print(f"  ok: {label}: with agy's marker and no runtime above, manna and coord refused (exit {NEEDS_AUTHORIZATION}) three ways; unmarked, pinned and read-only calls behaved as before")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        base = {k: v for k, v in os.environ.items() if k not in fx.THREAD_ENV_KEYS and k not in CONTRACT_CLEAR}
        base["AGENT_DO_HOME"] = str(root / "home")
        base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
        base["AGENT_DO_HOOK_AI"] = "off"
        base["MANNA_OPERATOR"] = "0"
        base["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
        # The pulse hook resolves `agent-do` from PATH: this checkout's.
        base["PATH"] = f"{ROOT}:{base.get('PATH', '')}"
        base.pop("AGENT_DO_ANTIGRAVITY_HOOK_LOG", None)
        estate = fx.Estate(root, "antigravity", base, enable=False)
        other = fx.Session(base, "other-session")
        # A project that already runs coord: the hook never creates a board.
        fx.coord_json(["touch"], cwd=estate.primary, env=other.env)

        try:
            print("fixtures and contract:")
            fixture_truth(root, base)
            print("one Antigravity conversation:")
            runtime = absent_native_identity(estate, root, base)
            conversation = str(uuid.uuid4())
            held = bind_and_repeat(estate, other, runtime, conversation)
            two_conversations(estate, root, base, runtime, conversation, held)
            print("launched by another runtime:")
            nested_launch(estate, root, base, "claude")
            nested_launch(estate, root, base, "codex")
            inner_runtime_and_pins(estate, root, base, runtime, conversation)
            print("processes come and go:")
            resume(estate, root, base)
            reused_pane_and_pid(estate, other, root, base)
            print("what is not a credential:")
            wrong_proof(estate, root, base, runtime, conversation, held)
            runtime.end()
            print("where the ancestry cannot be read:")
            terminal_sandbox(estate, root, base)
        finally:
            # A stand-in left running by a failed scenario, and the hook's
            # backgrounded writes, must both be gone before the estate is.
            for stand_in in Runtime.started:
                stand_in.end()
            drain_background_writers(root)
    print("antigravity identity tests passed")


if __name__ == "__main__":
    main()

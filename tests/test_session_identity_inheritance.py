#!/usr/bin/env python3
"""A session started inside another session's environment is itself, not its launcher (mn-5eb799).

A Claude session's shells are named by what the SessionStart hook writes into
CLAUDE_ENV_FILE, and its hooks by the environment the runtime was launched in.
Both used to keep an inherited CLAUDE_SESSION_ID and AGENT_DO_COORD_SESSION, so
a session started from another session's shell, or in a tmux server whose
global environment carried one session's id, acted as that session: one Manna
owner and one coord agent for all of them. Observed on 2026-11-16 as thirty
Claude processes under a single label.

Every probe here runs the real hooks against the real manna and coord, in a
throwaway estate, the way the runtime runs them:

  - a session's hook gets the environment the runtime was launched in, plus
    CLAUDE_ENV_FILE and the payload on stdin;
  - a session's shell gets that same launch environment with the env file
    sourced on top, which is what Claude Code does before every Bash call.

What a session should be is never predicted: Manna is asked, in an environment
that carries that session's id and nothing else.

The suite executes inherited-session and thread contamination, invalid and
complete pins, repeated SessionStart, Claude/Cursor command-to-hook parity,
Codex shell-to-router parity (including refusals and pins), pulse first contact,
canonical-board notices, blocked claims, missing payloads, shell quoting,
launcher death and the retained shared-proof reconcile release policy.

AGENT_DO_HOOKS_UNDER_TEST points the suite at another tree's hooks (the tools
stay this tree's). Run against a tree without the fix it fails, which is the
evidence that these probes can tell the two apart.

Nothing here touches the developer's repositories, $HOME, tmux or any session.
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
HOOKS_TREE = Path(os.environ.get("AGENT_DO_HOOKS_UNDER_TEST") or ROOT).resolve()
SESSION_START = HOOKS_TREE / "hooks" / "claude" / "agent-do-session-start.sh"
PROMPT_ROUTER = HOOKS_TREE / "hooks" / "claude" / "agent-do-prompt-router.py"
CODEX_PROMPT_ROUTER = HOOKS_TREE / "hooks" / "codex" / "agent-do-prompt-router.py"
CURSOR_SESSION_START = HOOKS_TREE / "hooks" / "cursor" / "agent-do-session-start.py"
CURSOR_PROMPT_ROUTER = HOOKS_TREE / "hooks/cursor/agent-do-prompt-router.py"
PULSE = HOOKS_TREE / "hooks/claude/agent-do-pulse-record.sh"

_spec = importlib.util.spec_from_file_location("git_integration_fixtures", ROOT / "tests" / "test_git_integration.py")
assert _spec is not None and _spec.loader is not None
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

_runtime_spec = importlib.util.spec_from_file_location("identity_runtime_fixture", ROOT / "tests/test_antigravity_identity.py")
assert _runtime_spec is not None and _runtime_spec.loader is not None
runtime_fx = importlib.util.module_from_spec(_runtime_spec)
_runtime_spec.loader.exec_module(runtime_fx)

# Everything that can name a session or a runtime, removed from the suite's own
# environment before any probe adds back what its case is about. The suite is
# itself run from inside agent sessions.
SCRUBBED = [*fx.THREAD_ENV_KEYS,
            *(row[0] for row in json.loads((ROOT / "lib/runtimes.json").read_text())["identity_variables"]),
            "CODEX_SESSION_ID", "CODEX_SANDBOX", "AGY_SESSION_ID",
            "CLAUDE_ENV_FILE", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "AGENT_DO_HOOK_RUNTIME",
            "AGENT_DO_REPO", "ANTIGRAVITY_CONVERSATION_ID", "TMUX", "AGENT_DO_COORD_ANCHOR_NAMES"]

PROMPT = "fix the failing test in src/app.txt"

# manna-core refuses an explicit token shorter than this (tools/agent-manna/src/issue.rs, SessionIdentity::from_token).
MANNA_TOKEN_MIN_CHARS = 32
# coord keys a named session by the first twelve letters and digits of its id
# (tools/agent-coord, resolve_identity); checked against coord itself in main().
COORD_SESSION_ID_CHARS = 12
FAILURES: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {label}")
    if not condition:
        FAILURES.append(f"{label}: {detail}" if detail else label)


def new_id() -> str:
    return str(uuid.uuid4())


class Runtime:
    """One runtime process: the environment it was launched in, and the env file its SessionStart hook fills for its shells."""

    def __init__(self, base: dict[str, str], root: Path, session_id: str, inherited: dict[str, str] | None = None, runtime: str = "claude") -> None:
        self.session_id = session_id
        # Commands must actually descend from the named runtime. A sleep PID
        # supplied only as a liveness hint left the test runner's own Codex
        # ancestor visible to production identity resolution.
        self.runtime = runtime_fx.Runtime(root, base, [runtime], uuid.uuid4().hex)
        self.runtime.named(runtime)
        self.anchor = self.runtime.proc
        self.launch_env = dict(base)
        self.launch_env.update(inherited or {})
        self.launch_env.setdefault("AGENT_DO_COORD_PID", str(self.anchor.pid))
        self.launch_env.setdefault("AGENT_DO_COORD_PID_START", fx.lstart(self.anchor.pid))
        self.env_file = root / f"env-{uuid.uuid4().hex}.sh"
        self.env_file.write_text("", encoding="utf-8")

    def hook_env(self) -> dict[str, str]:
        return dict(self.launch_env, CLAUDE_ENV_FILE=str(self.env_file))

    def run(self, argv: list, cwd: Path, env: dict[str, str], stdin: str = "", hook: bool = False) -> subprocess.CompletedProcess[str]:
        result = self.runtime.run(argv, cwd=cwd, env=env, stdin=stdin, hook=hook)
        return subprocess.CompletedProcess(argv, result["code"], result["stdout"], result["stderr"])

    def session_start(self, cwd: Path, source: str | None = "startup") -> subprocess.CompletedProcess[str]:
        payload = {"cwd": str(cwd), "session_id": self.session_id, "hook_event_name": "SessionStart"}
        if source is not None:
            payload["source"] = source
        return self.run(
            ["bash", str(SESSION_START)],
            stdin=json.dumps(payload), env=self.hook_env(), cwd=cwd, hook=True,
        )

    def prompt(self, cwd: Path, hook: Path = PROMPT_ROUTER, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return self.run(
            [sys.executable, str(hook)],
            stdin=json.dumps({"cwd": str(cwd), "session_id": self.session_id, "prompt": PROMPT, "hook_event_name": "UserPromptSubmit"}),
            env=dict(self.launch_env, **(extra_env or {})), cwd=cwd, hook=True,
        )

    def shell(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        """A Bash call of this session: the launch environment with the env file sourced on top."""
        return self.run(
            ["bash", "-c", '. "$1"; shift; exec "$@"', "session-shell", str(self.env_file), *[str(a) for a in argv]],
            env=self.launch_env, cwd=cwd,
        )

    def shell_json(self, argv: list[str], cwd: Path) -> dict:
        proc = self.shell([*argv, "--json"], cwd)
        try:
            return json.loads(proc.stdout)
        except ValueError:
            return {"_exit": proc.returncode, "_stdout": proc.stdout, "_stderr": proc.stderr}

    def manna(self, cwd: Path) -> dict:
        return self.shell_json([fx.MANNA, "identity"], cwd)

    def coord(self, cwd: Path) -> dict:
        return self.shell_json([fx.COORD, "whoami"], cwd)

    def stop(self) -> None:
        self.runtime.end()


def itself(base: dict[str, str], session_id: str, cwd: Path) -> dict:
    """What Manna says a Claude session with this id is, asked with that id and nothing else."""
    return fx.manna_json(["identity"], cwd=cwd, env=dict(base, CLAUDE_SESSION_ID=session_id))


def coord_agent(session_id: str) -> str:
    """coord's name for a session it was told by AGENT_DO_COORD_SESSION: read from coord, in a store of its own."""
    return "session-" + "".join(c for c in session_id if c.isalnum())[:COORD_SESSION_ID_CHARS]


def coord_dir(estate: fx.Estate) -> Path:
    common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], cwd=estate.primary, text=True).strip()
    control = (estate.primary / common).resolve() / "agent-do"
    return control / ("coord-canonical" if (control / "coord-project.json").exists() else "coord")


def records(estate: fx.Estate) -> dict[str, dict]:
    store = coord_dir(estate) / "agents.json"
    if not store.is_file():
        return {}
    payload = json.loads(store.read_text(encoding="utf-8"))
    agents = payload.get("agents", payload)
    return {key: value for key, value in agents.items() if isinstance(value, dict)}


def settled(record: dict | None) -> dict | None:
    """A coord record without the fields any reader's presence renews."""
    if record is None:
        return None
    return {k: v for k, v in record.items() if k not in ("last_seen", "lease_expires_at", "updated_at")}


def context_of(proc: subprocess.CompletedProcess[str]) -> str:
    try:
        return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError, TypeError):
        return ""


def launcher_with_focus(estate: fx.Estate, base: dict[str, str], root: Path) -> Runtime:
    """A session in a clean environment that has done some work: its own record, its own focus."""
    launcher = Runtime(base, root, new_id())
    started = launcher.session_start(estate.primary)
    check("launcher: SessionStart exits 0", started.returncode == 0, started.stderr)
    focus = launcher.shell([fx.COORD, "focus", "set", "the launcher's own goal", "--path", "src"], estate.primary)
    check("launcher: sets its focus", focus.returncode == 0, focus.stderr or focus.stdout)
    return launcher


def leaked(launcher: Runtime) -> dict[str, str]:
    """What a shell of the launcher hands to anything started from it."""
    return {"CLAUDE_SESSION_ID": launcher.session_id, "AGENT_DO_COORD_SESSION": launcher.session_id}


def test_inherited_session_is_itself(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "inherit", base, enable=False)
    launcher = launcher_with_focus(estate, base, root)
    launcher_record_before = settled(records(estate).get(coord_agent(launcher.session_id)))
    check("launcher: has a coord record of its own", launcher_record_before is not None, repr(sorted(records(estate))))

    child = Runtime(base, root, new_id(), inherited=leaked(launcher))
    started = child.session_start(estate.primary)
    check("child: SessionStart exits 0", started.returncode == 0, started.stderr)

    want = itself(base, child.session_id, estate.primary)
    launcher_is = itself(base, launcher.session_id, estate.primary)
    got = child.manna(estate.primary)
    check("child shell: Manna names the payload's session", got.get("session") == want["session"], repr(got))
    check("child shell: Manna's proof is the payload session's", got.get("proof") == want["proof"], repr(got))
    check("child shell: it is not the launcher", got.get("session") != launcher_is["session"] and got.get("proof") != launcher_is["proof"], repr(got))
    who = child.coord(estate.primary)
    check("child shell: coord names the payload's session", who.get("agent_id") == coord_agent(child.session_id), repr(who.get("agent_id")))
    check("child shell: coord binds the payload session's proof", (who.get("manna") or {}).get("proof") == want["proof"], repr(who.get("manna")))

    after = records(estate)
    check("launcher's coord record is exactly as it was", settled(after.get(coord_agent(launcher.session_id))) == launcher_record_before,
          repr(settled(after.get(coord_agent(launcher.session_id)))))
    check("launcher still reads its own focus", "the launcher's own goal" in launcher.shell([fx.COORD, "focus", "show"], estate.primary).stdout)

    # The hook's own coord call, before any shell of the child ran: a second
    # child whose only coord activity is its SessionStart hook.
    quiet = Runtime(base, root, new_id(), inherited=leaked(launcher))
    quiet.session_start(estate.primary)
    quiet_record = records(estate).get(coord_agent(quiet.session_id))
    quiet_is = itself(base, quiet.session_id, estate.primary)
    check("the hook's own coord call writes this session's record", quiet_record is not None, repr(sorted(records(estate))))
    check("and binds this session's proof on it", ((quiet_record or {}).get("manna") or {}).get("proof") == quiet_is["proof"],
          repr((quiet_record or {}).get("manna")))
    check("launcher's coord record is still as it was", settled(records(estate).get(coord_agent(launcher.session_id))) == launcher_record_before)

    # A second SessionStart of the same session: resume and compact fire it.
    for source in ("resume", "compact"):
        again = child.session_start(estate.primary, source=source)
        check(f"child: SessionStart ({source}) exits 0", again.returncode == 0, again.stderr)
        check(f"child shell after {source}: still the payload's session", child.manna(estate.primary).get("proof") == want["proof"])

    for runtime in (launcher, child, quiet):
        runtime.stop()


def test_thread_variables_and_half_pins(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "threads", base, enable=False)
    cases = [
        ("an inherited CODEX_THREAD_ID", {"CODEX_THREAD_ID": new_id()}),
        ("an inherited CLAUDE_THREAD_ID", {"CLAUDE_THREAD_ID": new_id()}),
        ("every inherited thread and session variable at once",
         {"CODEX_THREAD_ID": new_id(), "CLAUDE_THREAD_ID": new_id(), "CLAUDE_SESSION_ID": new_id(), "CLAUDE_AGENT_ID": new_id(),
          "AGENT_DO_COORD_SESSION": new_id()}),
        ("the id half of an explicit pin", {"MANNA_SESSION_ID": "stale-lane", "CLAUDE_SESSION_ID": new_id()}),
        ("the token half of an explicit pin", {"MANNA_SESSION_TOKEN": "t" * MANNA_TOKEN_MIN_CHARS, "CLAUDE_SESSION_ID": new_id()}),
        ("a token below Manna's minimum", {"MANNA_SESSION_ID": "old-lane", "MANNA_SESSION_TOKEN": "x" * (MANNA_TOKEN_MIN_CHARS - 1)}),
        ("a whitespace-only pin id", {"MANNA_SESSION_ID": "  ", "MANNA_SESSION_TOKEN": "x" * MANNA_TOKEN_MIN_CHARS}),
    ]
    for label, inherited in cases:
        child = Runtime(base, root, new_id(), inherited=inherited)
        started = child.session_start(estate.primary)
        want = itself(base, child.session_id, estate.primary)
        got = child.manna(estate.primary)
        who = child.coord(estate.primary)
        check(f"{label}: SessionStart exits 0", started.returncode == 0, started.stderr)
        check(f"{label}: Manna names the payload's session", got.get("session") == want["session"] and got.get("proof") == want["proof"], repr(got))
        check(f"{label}: coord names the payload's session with its proof",
              who.get("agent_id") == coord_agent(child.session_id) and (who.get("manna") or {}).get("proof") == want["proof"],
              repr({"agent_id": who.get("agent_id"), "manna": who.get("manna"), "raw": who if "_exit" in who else None}))
        child.stop()


def test_complete_pin_keeps_winning(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "pinned", base, enable=False)
    pin = {"MANNA_SESSION_ID": "scripted-lane", "MANNA_SESSION_TOKEN": "p" * MANNA_TOKEN_MIN_CHARS}
    lane_is = fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, **pin))
    child = Runtime(base, root, new_id(), inherited=dict(pin, CLAUDE_SESSION_ID=new_id(), AGENT_DO_COORD_SESSION=new_id()))
    started = child.session_start(estate.primary)
    got = child.manna(estate.primary)
    who = child.coord(estate.primary)
    check("complete pin: SessionStart exits 0", started.returncode == 0, started.stderr)
    check("complete pin: Manna is the pinned lane", got.get("session") == "scripted-lane" and got.get("proof") == lane_is["proof"], repr(got))
    check("complete pin: the env file leaves both halves alone",
          "MANNA_SESSION_ID" not in child.env_file.read_text() and "MANNA_SESSION_TOKEN" not in child.env_file.read_text()
          and "CLAUDE_SESSION_ID" not in child.env_file.read_text(), child.env_file.read_text())
    check("complete pin: coord is the payload's session", who.get("agent_id") == coord_agent(child.session_id), repr(who.get("agent_id")))
    check("complete pin: coord binds the lane's proof", (who.get("manna") or {}).get("proof") == lane_is["proof"], repr(who.get("manna")))
    child.stop()


def test_the_named_session_is_unchanged(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "same", base, enable=False)
    session_id = new_id()
    want = itself(base, session_id, estate.primary)
    # Resumed from one of its own shells: what it inherits is its own id.
    same = Runtime(base, root, session_id, inherited={"CLAUDE_SESSION_ID": session_id, "AGENT_DO_COORD_SESSION": session_id})
    item = estate.create("its own work")
    clean = Runtime(base, root, session_id)
    clean.session_start(estate.primary)
    claimed = clean.shell([fx.MANNA, "claim", item], estate.primary)
    check("the named session: claims in a clean launch", claimed.returncode == 0, claimed.stderr or claimed.stdout)
    started = same.session_start(estate.primary, source="resume")
    got = same.manna(estate.primary)
    check("the named session: SessionStart exits 0", started.returncode == 0, started.stderr)
    check("the named session: same label and proof", got.get("session") == want["session"] and got.get("proof") == want["proof"], repr(got))
    check("the named session: no identity notice", "Session identity" not in context_of(started), context_of(started))
    released = same.shell([fx.MANNA, "abandon", item], estate.primary)
    check("the named session: still moves its own claim", released.returncode == 0, released.stderr or released.stdout)
    for runtime in (same, clean):
        runtime.stop()


def test_prompt_router_answers_as_the_session(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "router", base, enable=False)
    launcher = launcher_with_focus(estate, base, root)
    launcher_record_before = settled(records(estate).get(coord_agent(launcher.session_id)))

    child = Runtime(base, root, new_id(), inherited=leaked(launcher))
    routed = child.prompt(estate.primary)
    want = itself(base, child.session_id, estate.primary)
    record = records(estate).get(coord_agent(child.session_id))
    check("prompt-router: exits 0", routed.returncode == 0, routed.stderr)
    check("prompt-router: its coord call writes this session's record", record is not None, repr(sorted(records(estate))))
    check("prompt-router: and binds this session's proof on it", ((record or {}).get("manna") or {}).get("proof") == want["proof"],
          repr((record or {}).get("manna")))
    check("prompt-router: the launcher's record is exactly as it was",
          settled(records(estate).get(coord_agent(launcher.session_id))) == launcher_record_before,
          repr(settled(records(estate).get(coord_agent(launcher.session_id)))))
    check("prompt-router: the launcher's goal is not handed to this session as its own",
          "the launcher's own goal" not in json.dumps(record or {}), json.dumps(record or {}))

    # A record that already carries the launcher's proof: what a session's
    # shell wrote while it still answered as its launcher. Its hooks renew the
    # record at every prompt, and must put the session's own proof on it.
    stale = Runtime(base, root, new_id())
    wrote = fx.coord_json(["touch"], cwd=estate.primary,
                          env=dict(stale.launch_env, AGENT_DO_COORD_SESSION=stale.session_id, CLAUDE_SESSION_ID=launcher.session_id))
    launcher_is = itself(base, launcher.session_id, estate.primary)
    stale_is = itself(base, stale.session_id, estate.primary)
    before = records(estate).get(coord_agent(stale.session_id)) or {}
    check("a record left with the launcher's proof: it starts that way",
          wrote.get("agent_id") == coord_agent(stale.session_id) and (before.get("manna") or {}).get("proof") == launcher_is["proof"],
          repr(before.get("manna")))
    routed = stale.prompt(estate.primary)
    after = records(estate).get(coord_agent(stale.session_id)) or {}
    check("a record left with the launcher's proof: the router's coord call puts this session's proof on it",
          routed.returncode == 0 and (after.get("manna") or {}).get("proof") == stale_is["proof"]
          and (after.get("manna") or {}).get("session") == stale_is["session"], repr(after.get("manna")))
    check("a record left with the launcher's proof: the launcher's own record is still as it was",
          settled(records(estate).get(coord_agent(launcher.session_id))) == launcher_record_before)

    # Under Codex the same file runs through the Codex adapter, and the thread
    # id Codex exports is that session's Manna identity. The router names its
    # coord child after the payload and leaves the thread alone.
    thread = new_id()
    # A fork payload may name its root, but the router must be its shell.
    codex = Runtime(base, root, new_id(), inherited=dict(leaked(launcher), CODEX_THREAD_ID=thread), runtime="codex")
    codex_is = fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, CODEX_THREAD_ID=thread))
    routed = codex.prompt(estate.primary, hook=CODEX_PROMPT_ROUTER, extra_env={"AGENT_DO_REPO": str(HOOKS_TREE)})
    shell = codex.coord(estate.primary)
    check("Codex conflicting override: shell refuses", shell.get("success") is False, repr(shell))
    check("Codex conflicting override: router invents no payload actor", coord_agent(codex.session_id) not in records(estate))
    check("Codex conflicting override: launcher record unchanged",
          settled(records(estate).get(coord_agent(launcher.session_id))) == launcher_record_before)
    codex.stop()
    for override in (None, thread):
        env = {"CODEX_THREAD_ID": thread}
        if override:
            env["AGENT_DO_COORD_SESSION"] = override
        codex = Runtime(base, root, new_id(), inherited=env, runtime="codex")
        who = codex.coord(estate.primary)
        focused = codex.shell([fx.COORD, "focus", "set", "the Codex shell goal", "--path", "src"], estate.primary)
        check(f"Codex shell {override is not None}: focus succeeds", focused.returncode == 0, focused.stdout)
        routed = codex.prompt(estate.primary, hook=CODEX_PROMPT_ROUTER, extra_env={"AGENT_DO_REPO": str(HOOKS_TREE)})
        record = records(estate).get(who.get("agent_id"), {})
        check(f"Codex router {override is not None}: same actor and proof as shell",
              (record.get("manna") or {}).get("proof") == codex_is["proof"]
              and coord_agent(codex.session_id) not in records(estate), repr(record.get("manna")))
        check(f"Codex router {override is not None}: own focus is recognized", "no declared focus" not in context_of(routed), context_of(routed))
        codex.stop()
    codex = Runtime(base, root, new_id(), inherited={"CODEX_THREAD_ID": thread,
                    "MANNA_SESSION_ID": "codex-pinned-lane", "MANNA_SESSION_TOKEN": "p" * MANNA_TOKEN_MIN_CHARS}, runtime="codex")
    who = codex.coord(estate.primary)
    focused = codex.shell([fx.COORD, "focus", "set", "the pinned Codex goal", "--path", "src"], estate.primary)
    routed = codex.prompt(estate.primary, hook=CODEX_PROMPT_ROUTER, extra_env={"AGENT_DO_REPO": str(HOOKS_TREE)})
    record = records(estate).get(who.get("agent_id"), {})
    check("Codex pinned router: same proof-keyed lane as shell", focused.returncode == 0
          and (record.get("manna") or {}).get("session") == "codex-pinned-lane"
          and coord_agent(codex.session_id) not in records(estate), repr(record.get("manna")))
    check("Codex pinned router: own focus is recognized", "no declared focus" not in context_of(routed), context_of(routed))
    codex.stop()
    for runtime in (launcher, child, stale):
        runtime.stop()


def test_cursor_conversation_outranks_inherited_coord_session(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "cursor", base, enable=False)
    launcher = launcher_with_focus(estate, base, root)
    before = settled(records(estate).get(coord_agent(launcher.session_id)))
    cases = [
        ("session", {}),
        ("codex thread", {"CODEX_THREAD_ID": new_id()}),
        ("claude thread", {"CLAUDE_THREAD_ID": new_id()}),
        ("space id", {"MANNA_SESSION_ID": "   ", "MANNA_SESSION_TOKEN": "p" * MANNA_TOKEN_MIN_CHARS}),
        ("space token", {"MANNA_SESSION_ID": "old-lane", "MANNA_SESSION_TOKEN": "   "}),
        ("short token", {"MANNA_SESSION_ID": "old-lane", "MANNA_SESSION_TOKEN": "short"}),
        ("pin", {"MANNA_SESSION_ID": "scripted-lane", "MANNA_SESSION_TOKEN": "p" * MANNA_TOKEN_MIN_CHARS,
                 "AGENT_DO_COORD_SESSION": "scripted-lane-coord"}),
    ]
    for label, extra in cases:
        conversation = new_id()
        child = Runtime(base, root, conversation, inherited=dict(leaked(launcher), **extra))
        env = dict(child.launch_env, AGENT_DO_REPO=str(HOOKS_TREE))
        proc = child.run([sys.executable, str(CURSOR_SESSION_START)],
                         stdin=json.dumps({"cwd": str(estate.primary), "conversation_id": conversation, "session_id": new_id()}),
                         env=env, cwd=estate.primary, hook=True)
        check(f"Cursor {label}: sessionStart exits 0", proc.returncode == 0, proc.stderr)
        returned = json.loads(proc.stdout).get("env", {})
        merged = dict(env, **returned)
        got = child.run([fx.MANNA, "identity", "--json"], cwd=estate.primary, env=merged)
        identity = json.loads(got.stdout)
        if label == "pin":
            want = fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, **extra))
            target = "scripted-lane-coord"
        else:
            want = fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, CURSOR_SESSION_ID=conversation))
            target = conversation
        check(f"Cursor {label}: command with returned env is the correct Manna owner",
              identity.get("proof") == want["proof"], repr(identity))
        key = coord_agent(target) if label == "pin" else "cursor-" + conversation.replace("-", "")[:16]
        record = records(estate).get(key, {})
        check(f"Cursor {label}: shared hook and returned env agree",
              returned.get("AGENT_DO_COORD_SESSION") == target
              and (record.get("manna") or {}).get("proof") == want["proof"], repr(record.get("manna")))
        check(f"Cursor {label}: launcher record unchanged", settled(records(estate).get(coord_agent(launcher.session_id))) == before)
        child.stop()
    # beforeSubmitPrompt is independent of whether Cursor passes sessionStart
    # env back to subsequent hooks: it forwards the actual conversation id.
    child = Runtime(base, root, new_id(), inherited=leaked(launcher))
    proc = child.run([sys.executable, str(CURSOR_PROMPT_ROUTER)], cwd=estate.primary,
                     env=dict(child.launch_env, AGENT_DO_REPO=str(HOOKS_TREE)),
                     stdin=json.dumps({"cwd": str(estate.primary), "conversation_id": child.session_id, "prompt": PROMPT}), hook=True)
    record = records(estate).get("cursor-" + child.session_id.replace("-", "")[:16], {})
    check("Cursor prompt: conversation forwarded with correct proof",
          proc.returncode == 0 and (record.get("manna") or {}).get("proof") == fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, CURSOR_SESSION_ID=child.session_id))["proof"])
    child.stop()
    launcher.stop()


def seed_inherited_record(session: Runtime, cwd: Path) -> None:
    proc = session.run([fx.COORD, "touch", "--json"], cwd=cwd,
                       env=dict(session.launch_env, AGENT_DO_COORD_SESSION=session.session_id))
    fx.require(proc.returncode == 0, proc.stdout + proc.stderr)


def test_claim_transition(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "transition", base, enable=False)
    launcher_id = new_id()
    launcher_is = itself(base, launcher_id, estate.primary)
    in_progress = estate.create("work still under way")
    finished = estate.create("work already landed")
    untouched = estate.create("somebody else's work")

    # Before the fix: a session whose shells answered as the launcher. Its
    # claims are made exactly as they were made then, under the inherited id.
    before_fix_env = dict(base, CLAUDE_SESSION_ID=launcher_id, AGENT_DO_COORD_SESSION=launcher_id)
    for item in (in_progress, finished):
        claimed = fx.manna(["claim", item], cwd=estate.primary, env=before_fix_env)
        check(f"before: {item} is claimed under the inherited label", claimed.returncode == 0, claimed.stderr or claimed.stdout)
    other = fx.Session(base, "another-lane")
    estate.claim(untouched, other)
    fx.commit(estate.primary, finished, "src/app.txt", "app v2\n", "feat: the finished work")
    row_before = estate.row(in_progress)
    check("before: the claim carries the inherited label and its proof",
          row_before.get("claimed_by") == launcher_is["session"] and row_before.get("claim_token_hash") == launcher_is["proof"], repr(row_before))

    # The same session's next SessionStart, with the fix: compaction fires it.
    session = Runtime(base, root, new_id(), inherited={"CLAUDE_SESSION_ID": launcher_id, "AGENT_DO_COORD_SESSION": launcher_id})
    seed_inherited_record(session, estate.primary)
    started = session.session_start(estate.primary, source="compact")
    own = itself(base, session.session_id, estate.primary)
    check("transition: SessionStart exits 0", started.returncode == 0, started.stderr)
    check("transition: the shell answers as the session itself", session.manna(estate.primary).get("proof") == own["proof"])

    notice = context_of(started)
    check("transition: the hook says the identity changed", "## Session identity: this session answers as itself" in notice, notice)
    check("transition: it names both labels", launcher_is["session"] in notice and own["session"] in notice, notice)
    check("transition: it lists the claims under the inherited label", in_progress in notice and finished in notice, notice)
    section = notice.split("## Session identity: this session answers as itself", 1)[-1]
    check("transition: it lists no claim held under another label", untouched not in section, section)
    check("transition: it names the operator's release and the evidence close",
          "agent-do manna abandon" in section and "agent-do manna done" in section, section)

    for verb in ("abandon", "done"):
        refused = session.shell([fx.MANNA, verb, in_progress], estate.primary)
        check(f"transition: `{verb}` on the in-progress claim is refused to the session's own identity", refused.returncode != 0,
              refused.stdout)
    check("transition: the refused claim is exactly as it was", estate.row(in_progress) == row_before, repr(estate.row(in_progress)))
    stolen = session.shell([fx.MANNA, "claim", in_progress], estate.primary)
    check("transition: claiming over the inherited label is refused too", stolen.returncode != 0 and estate.row(in_progress) == row_before,
          stolen.stdout)

    # A finished item needs nobody's proof: its landed commits close it.
    closed = session.shell([fx.MANNA, "done", finished], estate.primary)
    check("transition: the finished item closes on its landed commits", closed.returncode == 0 and estate.row(finished).get("status") == "done",
          closed.stderr or closed.stdout)
    check("transition: and says the authority was evidence", "evidence" in closed.stdout, closed.stdout)

    # This fixture's human terminal needs genuinely independent ancestry.
    # A pty below the test runner is still below the real hosting agent.
    operator_env = {key: value for key, value in base.items() if key != "MANNA_OPERATOR"}
    code, text = runtime_fx.run_detached(
        root, [fx.MANNA, "abandon", in_progress], cwd=estate.primary,
        env=operator_env, label="inheritance-operator-release", terminal=True,
    )
    row = estate.row(in_progress)
    check("operator: releases the claim from a terminal", code == 0, text)
    check("operator: the item is open and unclaimed", row.get("status") == "open" and not row.get("claimed_by"), repr(row))

    reclaimed = session.shell([fx.MANNA, "claim", in_progress], estate.primary)
    row = estate.row(in_progress)
    check("session: claims it again as itself", reclaimed.returncode == 0, reclaimed.stderr or reclaimed.stdout)
    check("session: the claim carries its own label and proof",
          row.get("claimed_by") == own["session"] and row.get("claim_token_hash") == own["proof"], repr(row))
    again = session.session_start(estate.primary, source="compact")
    check("session: still holds it after another SessionStart", session.shell([fx.MANNA, "abandon", in_progress], estate.primary).returncode == 0)
    check("session: the notice is gone once nothing is claimed under the inherited label",
          "Session identity" not in context_of(again), context_of(again))
    check("the other lane's claim was never touched", estate.row(untouched).get("claimed_by") == "another-lane", repr(estate.row(untouched)))
    session.stop()


def test_notice_is_silent_where_nothing_changed(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "silent", base, enable=False)
    launcher_id = new_id()
    item = estate.create("the launcher's own work")
    claimed = fx.manna(["claim", item], cwd=estate.primary, env=dict(base, CLAUDE_SESSION_ID=launcher_id))
    check("silent: the launcher holds a claim", claimed.returncode == 0, claimed.stderr or claimed.stdout)
    inherited = {"CLAUDE_SESSION_ID": launcher_id, "AGENT_DO_COORD_SESSION": launcher_id}

    fresh = Runtime(base, root, new_id(), inherited=inherited)
    check("a fresh session is told nothing: it has claimed nothing under any name",
          "Session identity" not in context_of(fresh.session_start(estate.primary, source="startup")))
    for source in ("resume", "compact", "clear", "fork"):
        check(f"a born-after session stays silent on {source}, despite the launcher claim",
              "Session identity" not in context_of(fresh.session_start(estate.primary, source=source)))
    check("a payload that does not say whether the session continues is not taken for a continuation",
          "Session identity" not in context_of(fresh.session_start(estate.primary, source=None)))

    clean = Runtime(base, root, new_id())
    check("a session with nothing inherited is told nothing",
          "Session identity" not in context_of(clean.session_start(estate.primary, source="resume")))

    empty = fx.Estate(root, "silent-empty", base, enable=False)
    check("nothing claimed under the inherited label: nothing is said",
          "Session identity" not in context_of(fresh.session_start(empty.primary, source="resume")))

    pinned = Runtime(base, root, new_id(), inherited=dict(inherited, MANNA_SESSION_ID="scripted-lane", MANNA_SESSION_TOKEN="p" * MANNA_TOKEN_MIN_CHARS))
    check("a pinned lane is told nothing: its identity did not change",
          "Session identity" not in context_of(pinned.session_start(estate.primary, source="resume")))
    for runtime in (fresh, clean, pinned):
        runtime.stop()


def test_notice_reads_canonical_board_and_complete_rows(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "notice", base, enable=False)
    old_thread = new_id()
    old_env = dict(base, CODEX_THREAD_ID=old_thread)
    item = estate.create("a title\n## not a heading")
    blocker = estate.create("prerequisite")
    claimed = fx.manna(["claim", item], cwd=estate.primary, env=old_env)
    blocked = fx.manna(["block", item, blocker], cwd=estate.primary, env=old_env)
    check("notice: inherited thread holds a blocked claim", claimed.returncode == blocked.returncode == 0, blocked.stdout)
    worktree = root / "notice-linked"
    fx.git(estate.primary, "worktree", "add", "--detach", str(worktree))
    for cwd in (estate.primary / "src", worktree):
        child = Runtime(base, root, new_id(), inherited={"CODEX_THREAD_ID": old_thread})
        seed_inherited_record(child, estate.primary)
        result = child.session_start(cwd, source="compact")
        notice = context_of(result).split("## Session identity: this session answers as itself", 1)[-1]
        check(f"notice {cwd.name}: finds canonical blocked thread claim", item in notice and "codex-" in notice, notice)
        check(f"notice {cwd.name}: title cannot inject a heading", "\n## not a heading" not in notice and "a title" in notice, notice)
        child.stop()
    # Do not print a plausible-looking partial list when any line is corrupt.
    child = Runtime(base, root, new_id(), inherited={"CODEX_THREAD_ID": old_thread})
    seed_inherited_record(child, estate.primary)
    board = estate.primary / ".manna/issues.jsonl"
    board.write_text(board.read_text() + "{broken\n")
    notice = context_of(child.session_start(estate.primary, source="compact"))
    check("notice: malformed board reports unavailable, not partial claims",
          "could not be read completely" in notice and "No claim list is available" in notice, notice)
    child.stop()


def test_missing_payload_and_quoted_env_file(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "edge", base, enable=False)
    launcher = launcher_with_focus(estate, base, root)
    before = settled(records(estate).get(coord_agent(launcher.session_id)))
    for value in (None, "   ", 42):
        for hook in (SESSION_START, CURSOR_SESSION_START, PROMPT_ROUTER):
            child = Runtime(base, root, new_id(), inherited=dict(leaked(launcher), CODEX_THREAD_ID=new_id(),
                            CLAUDE_AGENT_ID=new_id(), CLAUDE_CODE_SESSION_ID=new_id()))
            payload = {"cwd": str(estate.primary), "session_id": value, "prompt": PROMPT}
            command = ["bash" if hook == SESSION_START else sys.executable, str(hook)]
            env = dict(child.hook_env(), AGENT_DO_REPO=str(HOOKS_TREE))
            result = child.run(command, cwd=estate.primary, env=env, stdin=json.dumps(payload), hook=True)
            check(f"missing id {value!r} {hook.parent.name}/{hook.name}: exits 0", result.returncode == 0, result.stderr)
            if hook == SESSION_START:
                got = child.manna(estate.primary)
                check(f"missing id {value!r}: Claude shell has no inherited owner", got.get("success") is False, repr(got))
            elif hook == CURSOR_SESSION_START:
                returned = json.loads(result.stdout).get("env", {})
                got = child.run([fx.MANNA, "identity", "--json"], cwd=estate.primary, env=dict(env, **returned))
                check(f"missing id {value!r}: Cursor command has no inherited owner", got.returncode == 2, got.stdout)
            check(f"missing id {value!r} {hook.name}: launcher unchanged",
                  settled(records(estate).get(coord_agent(launcher.session_id))) == before)
            child.stop()
    marker = root / "must-not-exist"
    hostile = f'''id'"$(touch {marker})`touch {marker}`'''
    child = Runtime(base, root, hostile)
    result = child.session_start(estate.primary)
    got = child.shell([sys.executable, "-c", "import os,json; print(json.dumps(os.environ.get('CLAUDE_SESSION_ID')))"], estate.primary)
    check("env file: hostile opaque id round trips literally", got.returncode == 0 and json.loads(got.stdout) == hostile, got.stderr)
    check("env file: no command substitution executed", not marker.exists())
    malformed = child.run(["bash", str(SESSION_START)], cwd=estate.primary, env=child.hook_env(), stdin="{", hook=True)
    check("malformed input: no jq parse diagnostics", malformed.returncode == 0 and "parse error" not in malformed.stderr, malformed.stderr)
    child.stop()
    # A stale Codex marker in a Claude hook's launch environment is not an
    # invocation through the Codex wrapper.
    child = Runtime(base, root, new_id(), inherited=dict(leaked(launcher), AGENT_DO_HOOK_RUNTIME="codex"))
    result = child.prompt(estate.primary)
    record = records(estate).get(coord_agent(child.session_id), {})
    check("inherited Codex hook marker: Claude router uses its own proof",
          (record.get("manna") or {}).get("proof") == itself(base, child.session_id, estate.primary)["proof"], repr(record.get("manna")))
    child.stop()
    launcher.stop()


def test_inherited_liveness_and_shared_claim_release(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "liveness", base, enable=False)
    launcher = launcher_with_focus(estate, base, root)
    old = estate.create("work made with a shared proof")
    claimed = launcher.shell([fx.MANNA, "claim", old], estate.primary)
    check("shared claim: initially claimed", claimed.returncode == 0, claimed.stdout)
    child = Runtime(base, root, new_id(), inherited=dict(leaked(launcher),
                    AGENT_DO_COORD_PID=str(launcher.anchor.pid), AGENT_DO_COORD_PID_START=fx.lstart(launcher.anchor.pid)))
    seed_inherited_record(child, estate.primary)
    result = child.session_start(estate.primary, source="compact")
    notice = context_of(result)
    check("shared claim: evidenced migration warns of automatic release", old in notice and "Reconcile may release" in notice, notice)
    own_item = estate.create("work made with the child proof")
    claimed = child.shell([fx.MANNA, "claim", own_item], estate.primary)
    check("child claim: claimed under own proof", claimed.returncode == 0, claimed.stdout)
    record = records(estate).get(coord_agent(child.session_id), {})
    check("inherited PID: replaced by child runtime anchor", record.get("pid") == child.anchor.pid and record.get("anchor_verified"), repr(record))
    launcher.stop()
    reconciler = Runtime(base, root, new_id())
    reconciler.session_start(estate.primary)
    result = reconciler.shell([fx.MANNA, "reconcile", "--fix", "--only", "dead_claim", "--json"], estate.primary)
    receipt = json.loads(result.stdout)
    # Disposable boards have unsynchronized presentation, which reconcile
    # reports with exit 1 even when the requested dead-claim repair succeeds.
    check("reconcile: executed repair and surfaced presentation drift",
          result.returncode == 1 and old in receipt.get("fixed", []) and not receipt.get("fix_failures")
          and any(row.get("kind") == "handoff_presentation" for row in receipt.get("findings", [])), result.stdout)
    check("shared claim: retained policy releases after last old proof anchor dies",
          child.anchor.poll() is None and estate.row(old).get("status") == "open" and not estate.row(old).get("claimed_by"), repr(estate.row(old)))
    check("child own claim: survives launcher death", estate.row(own_item).get("status") == "in_progress"
          and estate.row(own_item).get("claimed_by") == itself(base, child.session_id, estate.primary)["session"], repr(estate.row(own_item)))
    child.stop()
    reconciler.stop()


def test_pulse_does_not_bind_an_inherited_proof(root: Path, base: dict[str, str]) -> None:
    estate = fx.Estate(root, "pulse", base, enable=False)
    launcher = launcher_with_focus(estate, base, root)
    before = settled(records(estate).get(coord_agent(launcher.session_id)))
    child = Runtime(base, root, new_id(), inherited=dict(leaked(launcher),
                    AGENT_DO_COORD_PID=str(launcher.anchor.pid), AGENT_DO_COORD_PID_START=fx.lstart(launcher.anchor.pid)))

    def pulse(event: str) -> dict:
        pulse_file = coord_dir(estate) / "pulse.json"
        old_count = 0
        if pulse_file.is_file():
            existing = json.loads(pulse_file.read_text())
            old_count = existing.get("pulse", {}).get(coord_agent(child.session_id), {}).get("event_count", 0)
        proc = child.run(["bash", str(PULSE)], cwd=estate.primary, env=child.launch_env,
                         stdin=json.dumps({"cwd": str(estate.primary), "session_id": child.session_id,
                                           "hook_event_name": event}), hook=True)
        check(f"pulse {event}: hook is silent success", proc.returncode == 0 and not proc.stdout and not proc.stderr, proc.stderr)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pulse_file.is_file():
                state = json.loads(pulse_file.read_text())
                count = state.get("pulse", {}).get(coord_agent(child.session_id), {}).get("event_count", 0)
                if count > old_count:
                    break
            time.sleep(0.05)
        else:
            check(f"pulse {event}: event persisted before deadline", False)
        return records(estate).get(coord_agent(child.session_id), {})

    record = pulse("UserPromptSubmit")
    expected = itself(base, child.session_id, estate.primary)["proof"]
    check("first pulse: binds payload session proof, never launcher's proof",
          bool(record) and (record.get("manna") or {}).get("proof") == expected, repr(record.get("manna")))
    child.session_start(estate.primary)
    record = pulse("PostToolUse")
    check("later pulse: preserves the shell's own proof", (record.get("manna") or {}).get("proof") == expected, repr(record.get("manna")))
    check("later pulse: preserves the child's verified runtime anchor", record.get("pid") == child.anchor.pid and record.get("anchor_verified"), repr(record))
    check("pulse: launcher record unchanged", settled(records(estate).get(coord_agent(launcher.session_id))) == before)
    child.stop()
    # The same production script also runs beneath Codex. It must observe
    # the actual runtime before detaching, not mistake its thread for a leak.
    child = Runtime(base, root, new_id(), inherited={"CODEX_THREAD_ID": new_id()}, runtime="codex")
    record = pulse("UserPromptSubmit")
    want = fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, CODEX_THREAD_ID=child.launch_env["CODEX_THREAD_ID"]))
    check("Codex pulse: keeps the actual thread proof", (record.get("manna") or {}).get("proof") == want["proof"], repr(record.get("manna")))
    child.stop()
    child = Runtime(base, root, new_id(), inherited=dict(leaked(launcher), CODEX_THREAD_ID=new_id()))
    record = pulse("UserPromptSubmit")
    check("Claude pulse with inherited Codex thread: uses payload proof",
          (record.get("manna") or {}).get("proof") == itself(base, child.session_id, estate.primary)["proof"], repr(record.get("manna")))
    child.stop()
    pin = {"MANNA_SESSION_ID": "pulse-lane", "MANNA_SESSION_TOKEN": "p" * MANNA_TOKEN_MIN_CHARS}
    child = Runtime(base, root, new_id(), inherited=dict(leaked(launcher), **pin))
    record = pulse("UserPromptSubmit")
    want = fx.manna_json(["identity"], cwd=estate.primary, env=dict(base, **pin))
    check("pinned pulse: preserves valid explicit proof", (record.get("manna") or {}).get("proof") == want["proof"], repr(record.get("manna")))
    pulse_file = coord_dir(estate) / "pulse.json"
    prior = pulse_file.read_bytes()
    for value in (None, " ", 42):
        proc = child.run(["bash", str(PULSE)], cwd=estate.primary, env=child.launch_env,
                         stdin=json.dumps({"cwd": str(estate.primary), "session_id": value, "hook_event_name": "UserPromptSubmit"}), hook=True)
        check(f"unnamed pulse {value!r}: silent and no event recorded",
              proc.returncode == 0 and not proc.stdout and not proc.stderr and pulse_file.read_bytes() == prior)
    child.stop()
    launcher.stop()


def test_antigravity_marker_is_preserved(root: Path, base: dict[str, str]) -> None:
    import runpy
    helper = runpy.run_path(str(ROOT / "lib/hook_identity.py"))
    for marker in (None, "", "invalid", new_id()):
        env = dict(base)
        env.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        if marker is not None:
            env["ANTIGRAVITY_CONVERSATION_ID"] = marker
        result = helper["session_environment"](new_id(), env, "antigravity")
        check(f"Antigravity helper preserves marker {marker!r} for Manna to validate", result == env)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        base = {k: v for k, v in os.environ.items() if k not in SCRUBBED}
        home = root / "home"
        home.mkdir()
        base.update({
            "HOME": str(home),
            "AGENT_DO_HOME": str(root / "agent-do-home"),
            # The hooks resolve the dispatcher from PATH first: the tree whose
            # hooks are under test, never an installed checkout.
            "PATH": f"{HOOKS_TREE}{os.pathsep}{os.environ.get('PATH', '')}",
            "AGENT_DO_TELEMETRY_SUPPRESS": "1",
            "AGENT_DO_HOOK_AI": "off",
            "AGENT_DO_SUGGEST_AI": "off",
            "AGENT_DO_ZPC_INJECT": "0",
            "AGENT_DO_ZPC_AUTOINIT": "0",
            "AGENT_DO_BOOTSTRAP_PROMPT_MODE": "disabled",
            "AGENT_DO_COORD_ISOLATION_NUDGE": "0",
            "MANNA_OPERATOR": "0",
            "TMUX_TMPDIR": str(root / "tmux"),
        })
        (root / "tmux").mkdir()

        # coord's own name for a named session, read from coord once, so the
        # width above is a measurement and not a memory.
        probe = fx.Estate(root, "probe", base, enable=False)
        probe_id = new_id()
        named = fx.coord_json(["whoami"], cwd=probe.primary, env=dict(base, AGENT_DO_COORD_SESSION=probe_id))
        fx.require(named["agent_id"] == coord_agent(probe_id), f"coord names a session {named['agent_id']}, this suite expected {coord_agent(probe_id)}")

        print(f"hooks under test: {HOOKS_TREE}")
        scenarios = [
            test_antigravity_marker_is_preserved,
            test_inherited_session_is_itself,
            test_thread_variables_and_half_pins,
            test_complete_pin_keeps_winning,
            test_the_named_session_is_unchanged,
            test_prompt_router_answers_as_the_session,
            test_cursor_conversation_outranks_inherited_coord_session,
            test_claim_transition,
            test_notice_is_silent_where_nothing_changed,
            test_notice_reads_canonical_board_and_complete_rows,
            test_missing_payload_and_quoted_env_file,
            test_inherited_liveness_and_shared_claim_release,
            test_pulse_does_not_bind_an_inherited_proof,
        ]
        chosen = sys.argv[1:]
        for scenario in scenarios:
            if chosen and scenario.__name__ not in chosen:
                continue
            print(f"{scenario.__name__}:")
            scenario(root, base)

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed:")
        for failure in FAILURES:
            print(f"  - {failure}")
        sys.exit(1)
    print("session identity inheritance tests passed")


if __name__ == "__main__":
    main()

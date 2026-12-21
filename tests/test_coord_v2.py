#!/usr/bin/env python3
"""Coverage for coord v2: identity, liveness, roles, territory, guard, focus, drops, history."""

from __future__ import annotations

import json
import fcntl
import hashlib
import io
import os
import pty
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
AGENT_DO = ROOT / "agent-do"

THREAD_ENV_KEYS = [
    "MANNA_SESSION_ID",
    "MANNA_SESSION_TOKEN",
    "CODEX_THREAD_ID",
    "CODEX_SESSION_ID",
    "CODEX_SANDBOX",
    "CLAUDE_THREAD_ID",
    "CLAUDE_SESSION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "CLAUDECODE",
    "CLAUDE_ENV_FILE",
    "ANTIGRAVITY_CONVERSATION_ID",
    "AGY_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "OPENCODE",
    "OPENCODE_CLIENT",
    "AGENT_DO_HOOK_RUNTIME",
    "CLAUDE_AGENT_ID",
    "CLAUDE_CODE_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "AGENT_DO_COORD_SESSION",
    "AGENT_DO_COORD_PID",
    "AGENT_DO_COORD_PID_START",
    "AGENT_DO_COORD_RUNTIME",
    "AGENT_DO_COORD_WAKE_RUNTIMES",
    "AGENT_DO_COORD_MODEL",
    "AGENT_DO_COORD_ISOLATION_NUDGE",
    "TMUX_PANE",
]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def iso_ago(seconds: int) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(seconds=seconds)
    ).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )


def coord(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    fixture = env.get("COORD_TEST_LEGACY_WRITER")
    if fixture and args[0] != "project":
        return run([sys.executable, fixture, *args], cwd=cwd, env=env)
    return run([str(AGENT_DO), "coord", *args], cwd=cwd, env=env)


def coord_json(args: list[str], *, cwd: Path, env: dict[str, str]) -> dict:
    result = coord([*args, "--json"], cwd=cwd, env=env)
    require(result.returncode == 0, f"coord {' '.join(args)} failed: {result.stderr or result.stdout}")
    return json.loads(result.stdout)


def clean_env(base: dict[str, str]) -> dict[str, str]:
    env = dict(base)
    for key in THREAD_ENV_KEYS:
        env.pop(key, None)
    return env


def lstart(pid: int) -> str:
    return subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="],
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def make_project(tmp_path: Path, name: str) -> Path:
    project = tmp_path / name
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    return project


def live_env(base: dict[str, str], pane: str = "%9") -> dict[str, str]:
    """Env for an agent anchored to the (live) test-runner process."""
    env = clean_env(base)
    env["TMUX_PANE"] = pane
    env["AGENT_DO_COORD_PID"] = str(os.getpid())
    env["AGENT_DO_COORD_PID_START"] = lstart(os.getpid())
    return env


def test_identity(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "identity")

    # A pane-fallback identity is a minted session UUID, stable across invocations.
    proc = subprocess.Popen(["sleep", "60"])
    try:
        pid_a = proc.pid
        start_a = lstart(pid_a)
        env_a = clean_env(env_base)
        env_a["TMUX_PANE"] = "%9"
        env_a["AGENT_DO_COORD_PID"] = str(pid_a)
        env_a["AGENT_DO_COORD_PID_START"] = start_a

        who_a = coord_json(["whoami"], cwd=project, env=env_a)
        require(who_a["agent_id"].startswith("session-"), f"expected minted session identity: {who_a}")
        require(who_a["pane"] == "%9", f"expected pane hint: {who_a}")
        require(who_a["pid"] == pid_a, f"expected anchored pid: {who_a}")

        who_a2 = coord_json(["whoami"], cwd=project, env=env_a)
        require(who_a2["agent_id"] == who_a["agent_id"], f"identity not stable: {who_a} vs {who_a2}")
    finally:
        proc.kill()
        proc.wait()

    # Pane reused by a NEW process mints a NEW identity; the old record tombstones as DEAD.
    env_b = live_env(env_base, pane="%9")
    who_b = coord_json(["whoami"], cwd=project, env=env_b)
    require(who_b["agent_id"].startswith("session-"), f"expected minted session identity: {who_b}")
    require(who_b["agent_id"] != who_a["agent_id"], f"pane reuse must mint a new identity: {who_b}")

    peers = coord_json(["peers", "--all"], cwd=project, env=env_b)["peers"]
    old = next(item for item in peers if item["agent_id"] == who_a["agent_id"])
    require(old["status"] == "dead", f"expected superseded pane identity to be dead: {old}")

    # Explicit session env wins.
    env_c = clean_env(env_base)
    env_c["AGENT_DO_COORD_SESSION"] = "feedbeef-cafe-4000-8000-123456789abc"
    who_c = coord_json(["whoami"], cwd=project, env=env_c)
    require(who_c["agent_id"] == "session-feedbeefcafe", f"expected explicit session identity: {who_c}")

    # Runtime and model are recorded.
    env_d = live_env(env_base, pane="%10")
    env_d["AGENT_DO_COORD_RUNTIME"] = "claude"
    env_d["AGENT_DO_COORD_MODEL"] = "claude-fable-5"
    who_d = coord_json(["whoami"], cwd=project, env=env_d)
    require(who_d["runtime"] == "claude", f"expected runtime field: {who_d}")
    require(who_d["model"] == "claude-fable-5", f"expected model field: {who_d}")

    # Thread-env identities keep their v1 shape (and pick up runtime detection).
    env_e = clean_env(env_base)
    env_e["CODEX_THREAD_ID"] = "gamma-789"
    who_e = coord_json(["whoami"], cwd=project, env=env_e)
    require(who_e["agent_id"] == "codex-gamma789", f"expected v1-form thread identity: {who_e}")
    require(who_e["runtime"] == "codex", f"expected detected runtime: {who_e}")


def test_explicit_pin_without_runtime(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "pin-without-runtime")
    module = runpy.run_path(str(ROOT / "tools/agent-coord"))
    globals_ = module["process_anchor"].__globals__
    env = clean_env(env_base)
    env.update(MANNA_SESSION_ID="detached-lead", MANNA_SESSION_TOKEN="fixture-detached-lead-secret-32-chars",
               ANTIGRAVITY_CONVERSATION_ID="fixture-leak", CODEX_THREAD_ID="foreign-thread")
    # Only the ancestry result is simulated. Manna authenticates the real
    # fixture pin, and Coord must register a nonempty, proof-bound Lead.
    with patch.dict(globals_, find_runtime_anchor=lambda: (os.getpid(), "session-leader", None, None)):
        with patch.dict(os.environ, env, clear=True):
            store = module["CoordStore"](project)
            record = store.register_self(bind=True)
            require(bool(store.agent_id), "a dispatching Lead must never register as an empty key")
            require(record["manna"]["session"] == "detached-lead", "explicit pin owns the registration")
            require(record["manna"]["proof"] == "sha256:" + hashlib.sha256(env["MANNA_SESSION_TOKEN"].encode()).hexdigest(), "Manna authenticates the pin")
            require(record["identity_source"] == module["PIN_IDENTITY_SOURCE"], "ambient markers cannot name the Lead")
        pristine = store.agents_path.read_bytes()
        clean_pin = dict(env)
        clean_pin.pop("ANTIGRAVITY_CONVERSATION_ID")
        clean_pin.pop("CODEX_THREAD_ID")
        with patch.dict(os.environ, clean_pin, clear=True):
            require(module["CoordStore"](project).agent_id == store.agent_id, "the proof names the same Lead without leaked markers")
        for absent in (("MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"), ("MANNA_SESSION_ID",), ("MANNA_SESSION_TOKEN",)):
            unpinned = {key: value for key, value in env.items() if key not in absent}
            with patch.dict(os.environ, unpinned, clear=True):
                try:
                    module["CoordStore"](project)
                    raise AssertionError("an unpinned or incomplete pin cannot excuse a leaked agy marker")
                except module["IdentityRefused"]:
                    pass
            require(store.agents_path.read_bytes() == pristine, "refused caller must not alter Lead registration")
        # Authenticated pins still cannot take over an arbitrary named session.
        with patch.dict(os.environ, dict(env, AGENT_DO_COORD_SESSION="foreign-lead"), clear=True):
            try:
                module["CoordStore"](project)
                raise AssertionError("an explicit pin is not authority over another Coord session")
            except module["IdentityRefused"]:
                pass
        require(store.agents_path.read_bytes() == pristine, "takeover refusal preserves the store")
    print("  ok: detached explicit pin outranks leaked markers; unpinned, partial and takeover cases refuse", flush=True)


def test_presence(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "presence")

    # Idle retention default dropped far below 14 days.
    env_live = live_env(env_base, pane="%20")
    who = coord_json(["whoami"], cwd=project, env=env_live)
    require(who["idle_window_seconds"] == 2 * 24 * 60 * 60, f"expected 2-day idle default: {who}")

    # DEAD via exited process.
    proc = subprocess.Popen(["sleep", "60"])
    env_gone = clean_env(env_base)
    env_gone["TMUX_PANE"] = "%21"
    env_gone["AGENT_DO_COORD_PID"] = str(proc.pid)
    env_gone["AGENT_DO_COORD_PID_START"] = lstart(proc.pid)
    who_gone = coord_json(["whoami"], cwd=project, env=env_gone)
    proc.kill()
    proc.wait()

    # DEAD via pid reuse: live pid, mismatched start time.
    env_reused = clean_env(env_base)
    env_reused["TMUX_PANE"] = "%22"
    env_reused["AGENT_DO_COORD_PID"] = str(os.getpid())
    env_reused["AGENT_DO_COORD_PID_START"] = "Thu Jan  1 00:00:00 1970"
    who_reused = coord_json(["whoami"], cwd=project, env=env_reused)

    peers = coord_json(["peers", "--all"], cwd=project, env=env_live)["peers"]
    by_id = {item["agent_id"]: item for item in peers}
    require(by_id[who_gone["agent_id"]]["status"] == "dead", f"expected dead on exited pid: {by_id}")
    require(by_id[who_reused["agent_id"]]["status"] == "dead", f"expected dead on start-time mismatch: {by_id}")
    require(by_id[who["agent_id"]]["status"] == "active", f"expected live agent active: {by_id}")

    # peers always carries last_seen age, in JSON and in text.
    for item in peers:
        require(isinstance(item.get("age"), str) and item["age"].endswith("ago"), f"expected age string: {item}")
    peers_text = coord(["peers", "--all"], cwd=project, env=env_live)
    require(peers_text.returncode == 0, f"peers text failed: {peers_text.stderr}")
    require("ago)" in peers_text.stdout, f"expected age in text output: {peers_text.stdout}")
    require("dead" in peers_text.stdout, f"expected dead state in text output: {peers_text.stdout}")

    # --active-only filter for hook consumption.
    active_only = coord_json(["peers", "--active-only"], cwd=project, env=env_live)["peers"]
    require(
        all(item["status"] == "active" for item in active_only),
        f"expected only active peers: {active_only}",
    )
    require(
        any(item["agent_id"] == who["agent_id"] for item in active_only),
        f"expected live agent in active-only: {active_only}",
    )

    # Clean retirement: stop marks stopped (idempotent), excluded from active peers.
    stop_one = coord_json(["stop", "--note", "lane 14 shipped"], cwd=project, env=env_live)
    require(stop_one["agent"]["stopped"] is True, f"expected stopped record: {stop_one}")
    stop_two = coord(["stop", "--json"], cwd=project, env=env_live)
    require(stop_two.returncode == 0, f"stop must be idempotent: {stop_two.stderr}")

    env_other = clean_env(env_base)
    env_other["CODEX_THREAD_ID"] = "watcher-1"
    peers_after_stop = coord_json(["peers", "--all"], cwd=project, env=env_other)["peers"]
    stopped = next(item for item in peers_after_stop if item["agent_id"] == who["agent_id"])
    require(stopped["status"] == "stopped", f"expected stopped status: {stopped}")
    require(stopped.get("stop_note") == "lane 14 shipped", f"expected stop note: {stopped}")
    touch_other = coord_json(["touch"], cwd=project, env=env_other)
    require(
        all(peer["agent_id"] != who["agent_id"] for peer in touch_other["active_peers"]),
        f"stopped agent must not be an active peer: {touch_other['active_peers']}",
    )
    counts = touch_other["peer_counts"]
    require(counts["dead"] >= 2, f"expected dead peers counted for hook collapse: {counts}")
    require(counts["stopped"] >= 1, f"expected stopped peers counted: {counts}")

    # bye deletes the record entirely.
    env_bye = clean_env(env_base)
    env_bye["CODEX_THREAD_ID"] = "byebye-1"
    coord_json(["focus", "set", "temp work", "--path", "docs/tmp.md"], cwd=project, env=env_bye)
    coord_json(["claim", "docs/tmp.md", "--reason", "temp"], cwd=project, env=env_bye)
    bye = coord_json(["bye"], cwd=project, env=env_bye)
    require(bye["success"] is True, f"bye failed: {bye}")
    peers_after_bye = coord_json(["peers", "--all"], cwd=project, env=env_other)["peers"]
    require(
        all(item["agent_id"] != "codex-byebye1" for item in peers_after_bye),
        f"expected bye to delete record: {peers_after_bye}",
    )
    claims_after_bye = coord_json(["claims"], cwd=project, env=env_other)["claims"]
    require(
        all(item.get("owner") != "codex-byebye1" for item in claims_after_bye),
        f"expected bye to release claims: {claims_after_bye}",
    )

    # Tombstones age out on the next write.
    agents_path = project / ".git" / "agent-do" / "coord" / "agents.json"
    agents_payload = json.loads(agents_path.read_text())
    dead_id = who_gone["agent_id"]
    agents_payload["agents"][dead_id]["tombstoned_at"] = iso_ago(2 * 24 * 3600)
    agents_payload["agents"][dead_id]["dead"] = True
    agents_path.write_text(json.dumps(agents_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    coord_json(["touch"], cwd=project, env=env_other)
    agents_payload = json.loads(agents_path.read_text())
    require(
        dead_id not in agents_payload["agents"],
        f"expected aged tombstone to be pruned: {sorted(agents_payload['agents'])}",
    )


def test_roles_territory(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "territory")

    env_a = clean_env(env_base)
    env_a["CODEX_THREAD_ID"] = "builder-a"
    env_b = clean_env(env_base)
    env_b["CODEX_THREAD_ID"] = "builder-b"
    env_c = clean_env(env_base)
    env_c["CODEX_THREAD_ID"] = "auditor-c"

    # Roles carry default modes: builder writes, auditor reads.
    role_a = coord_json(
        ["role", "set", "builder", "--territory", "dm-ephemeris", "--territory", "shared/schema.json"],
        cwd=project,
        env=env_a,
    )
    require(role_a["role"]["role"] == "builder", f"unexpected role payload: {role_a}")
    require(role_a["role"]["mode"] == "writer", f"builder defaults to writer: {role_a}")
    require(role_a["overlaps"] == [], f"no overlap expected yet: {role_a}")

    # A second writer declaring overlapping territory is told immediately...
    role_b = coord_json(
        ["role", "set", "builder", "--territory", "shared"],
        cwd=project,
        env=env_b,
    )
    require(bool(role_b["overlaps"]), f"expected immediate overlap warning: {role_b}")
    require(
        role_b["overlaps"][0]["peer"] == "codex-buildera",
        f"expected overlap against builder-a: {role_b}",
    )

    # ...and the contention interrupt fires on BOTH agents.
    for env, other in ((env_a, "codex-builderb"), (env_b, "codex-buildera")):
        payload = coord_json(["interrupts"], cwd=project, env=env)
        contentions = [
            item
            for item in payload["interrupts"]
            if item["kind"] == "contention" and item["peer"] == other
        ]
        require(bool(contentions), f"expected territory contention against {other}: {payload}")
        require(
            any("shared" in path for item in contentions for path in item["paths"]),
            f"expected shared path in contention: {contentions}",
        )

    # Auditor on a writer's territory: courtesy notice to the writer, no contention.
    role_c = coord_json(
        ["role", "set", "auditor", "--territory", "dm-ephemeris"],
        cwd=project,
        env=env_c,
    )
    require(role_c["role"]["mode"] == "read-only", f"auditor defaults to read-only: {role_c}")
    payload_a = coord_json(["interrupts"], cwd=project, env=env_a)
    notices = [item for item in payload_a["interrupts"] if item["kind"] == "notice"]
    require(bool(notices), f"expected auditor notice for writer: {payload_a}")
    require(notices[0]["peer"] == "codex-auditorc", f"expected notice from auditor: {notices}")
    contentions_from_auditor = [
        item
        for item in payload_a["interrupts"]
        if item["kind"] == "contention" and item["peer"] == "codex-auditorc"
    ]
    require(not contentions_from_auditor, f"auditor must not contend: {payload_a}")

    # territory show renders the full ownership map with overlap annotations.
    territory = coord_json(["territory", "show"], cwd=project, env=env_a)
    owners = {item["agent_id"]: item for item in territory["territories"]}
    require("codex-buildera" in owners and "codex-builderb" in owners, f"missing owners: {territory}")
    require(owners["codex-auditorc"]["mode"] == "read-only", f"auditor mode in map: {territory}")
    require(territory["overlaps"], f"expected overlap annotation in map: {territory}")
    territory_text = coord(["territory", "show"], cwd=project, env=env_a)
    require("dm-ephemeris" in territory_text.stdout, f"expected paths in text map: {territory_text.stdout}")
    require("OVERLAP" in territory_text.stdout, f"expected overlap callout: {territory_text.stdout}")

    # peers --writers keeps auditors and the dead out of hook payloads.
    writers = coord_json(["peers", "--writers"], cwd=project, env=env_a)["peers"]
    writer_ids = {item["agent_id"] for item in writers}
    require("codex-buildera" in writer_ids and "codex-builderb" in writer_ids, f"writers missing: {writers}")
    require("codex-auditorc" not in writer_ids, f"auditor leaked into writers: {writers}")


def test_guard(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "guard")

    env_writer = clean_env(env_base)
    env_writer["CODEX_THREAD_ID"] = "writer-1"
    env_me = clean_env(env_base)
    env_me["CODEX_THREAD_ID"] = "committer-1"

    coord_json(["claim", "src/core.py", "--reason", "refactoring"], cwd=project, env=env_writer)
    coord_json(["role", "set", "builder", "--territory", "dm-ck"], cwd=project, env=env_writer)

    # Intersecting a LIVE agent's claim or territory warns — and never blocks.
    check = coord(["guard", "check", "src/core.py", "dm-ck/render.yaml", "docs/free.md"], cwd=project, env=env_me)
    require(check.returncode == 0, f"guard check must never block: {check.stderr}")
    require("src/core.py" in check.stdout and "WARN" in check.stdout, f"expected claim warning: {check.stdout}")
    require("dm-ck" in check.stdout, f"expected territory warning: {check.stdout}")
    check_json = coord_json(["guard", "check", "src/core.py", "docs/free.md"], cwd=project, env=env_me)
    require(check_json["clean"] is False, f"expected warnings: {check_json}")
    kinds = {item["kind"] for item in check_json["warnings"]}
    require("claim" in kinds, f"expected claim kind: {check_json}")

    # Clean paths stay quiet.
    clean_check = coord_json(["guard", "check", "docs/free.md"], cwd=project, env=env_me)
    require(clean_check["clean"] is True, f"expected clean check: {clean_check}")

    # A DEAD owner's claims no longer warn.
    proc = subprocess.Popen(["sleep", "60"])
    env_dead = clean_env(env_base)
    env_dead["TMUX_PANE"] = "%30"
    env_dead["AGENT_DO_COORD_PID"] = str(proc.pid)
    env_dead["AGENT_DO_COORD_PID_START"] = lstart(proc.pid)
    coord_json(["claim", "src/ghost.py", "--reason", "was working"], cwd=project, env=env_dead)
    proc.kill()
    proc.wait()
    ghost_check = coord_json(["guard", "check", "src/ghost.py"], cwd=project, env=env_me)
    require(ghost_check["clean"] is True, f"dead owner must not warn: {ghost_check}")

    # --staged reads the index.
    staged_file = project / "src" / "core.py"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("print('hello')\n")
    subprocess.run(["git", "add", "src/core.py"], cwd=project, check=True)
    staged_check = coord_json(["guard", "check", "--staged"], cwd=project, env=env_me)
    require(staged_check["clean"] is False, f"expected staged warning: {staged_check}")
    require(
        any(item["path"] == "src/core.py" for item in staged_check["warnings"]),
        f"expected staged path warning: {staged_check}",
    )

    # guard install drops a warn-only pre-commit hook without clobbering an existing one.
    hook_path = project / ".git" / "hooks" / "pre-commit"
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_text("#!/bin/sh\necho existing-hook\n")
    hook_path.chmod(0o755)
    install = coord_json(["guard", "install"], cwd=project, env=env_me)
    require(install["installed"] is True, f"guard install failed: {install}")
    content = hook_path.read_text()
    require("echo existing-hook" in content, f"existing hook clobbered: {content}")
    require("coord guard check --staged" in content, f"guard line missing: {content}")
    coord_json(["guard", "install"], cwd=project, env=env_me)
    content_again = hook_path.read_text()
    require(
        content_again.count("coord guard check --staged") == 1,
        f"guard install must be idempotent: {content_again}",
    )
    require(os.access(hook_path, os.X_OK), "pre-commit hook must stay executable")


def test_structured_focus(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "focus")

    env_a = clean_env(env_base)
    env_a["CODEX_THREAD_ID"] = "lane-14"

    # v1 form keeps working and lands in a sane default phase.
    v1_form = coord_json(
        ["focus", "set", "lane 14 packaging", "--path", "dm-ck"],
        cwd=project,
        env=env_a,
    )
    require(v1_form["focus"]["goal"] == "lane 14 packaging", f"v1 focus form broken: {v1_form}")
    require(v1_form["focus"]["phase"] == "building", f"expected default phase: {v1_form}")

    # Structured fields, goal stable while phase moves.
    full = coord_json(
        [
            "focus", "set", "lane 14 packaging",
            "--phase", "quiet",
            "--note", "QUIET while audit runs",
            "--blocking-on", "codex-auditorc",
            "--blocking-on", "dm-sdk@1.2.2",
            "--last-ship", "commit abc123",
        ],
        cwd=project,
        env=env_a,
    )
    focus = full["focus"]
    require(focus["phase"] == "quiet", f"expected quiet phase: {focus}")
    require(focus["paths"] == ["dm-ck"], f"omitted --path must preserve paths: {focus}")
    require(focus["note"] == "QUIET while audit runs", f"expected note: {focus}")
    require(focus["blocking_on"] == ["codex-auditorc", "dm-sdk@1.2.2"], f"expected blocking refs: {focus}")
    require(focus["last_ship"] == "commit abc123", f"expected last_ship: {focus}")

    # Empty string clears a field; omission preserves it.
    cleared = coord_json(
        ["focus", "set", "lane 14 packaging", "--note", ""],
        cwd=project,
        env=env_a,
    )
    require(cleared["focus"]["note"] is None, f"empty note must clear: {cleared}")
    require(cleared["focus"]["phase"] == "quiet", f"omitted phase must preserve: {cleared}")

    # peers renders phase distinctly so watchers stop looking like workers.
    env_b = clean_env(env_base)
    env_b["CODEX_THREAD_ID"] = "watcher-2"
    peers_text = coord(["peers"], cwd=project, env=env_b)
    require("phase:quiet" in peers_text.stdout, f"expected phase in peers text: {peers_text.stdout}")

    # stop retires the focus phase too.
    coord_json(["stop", "--note", "done"], cwd=project, env=env_a)
    focus_after_stop = coord_json(["focus", "show", "codex-lane14"], cwd=project, env=env_b)
    require(focus_after_stop["focus"]["phase"] == "stopped", f"stop must set phase stopped: {focus_after_stop}")

    # The phase enum is enforced.
    bad = coord(["focus", "set", "goal", "--phase", "vibing"], cwd=project, env=env_a)
    require(bad.returncode != 0, f"invalid phase must be rejected: {bad.stdout}")


def test_isolation_nudge(tmp_path: Path, env_base: dict[str, str]) -> None:
    """Concurrent builders and branch/path contention name the worktree remedy."""
    project = make_project(tmp_path, "isolation")
    head = subprocess.run(
        ["git", "symbolic-ref", "--short", "HEAD"],
        cwd=project,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()

    env_a = clean_env(env_base)
    env_a["CODEX_THREAD_ID"] = "iso-writer-a"
    env_b = clean_env(env_base)
    env_b["CODEX_THREAD_ID"] = "iso-writer-b"

    coord_json(["role", "set", "builder", "--territory", "shared"], cwd=project, env=env_a)
    coord_json(["role", "set", "builder", "--territory", "shared/api"], cwd=project, env=env_b)

    # A lone building writer stays quiet. The second active building writer is
    # nudged even though its source paths are disjoint: compile state and build
    # artifacts belong to the checkout, not to either path claim.
    lone = coord_json(
        ["focus", "set", "writer a", "--path", "source-a", "--phase", "building"],
        cwd=project,
        env=env_a,
    )
    require(lone["isolation_nudge"] is None, f"lone builder must stay silent: {lone}")
    joined = coord_json(
        ["focus", "set", "writer b", "--path", "source-b", "--phase", "building"],
        cwd=project,
        env=env_b,
    )
    nudge = joined["isolation_nudge"]
    require(nudge and nudge["count"] == 1, f"second builder must be nudged: {joined}")
    require(
        nudge["peers"] == ["codex-isowritera"],
        f"nudge must identify the active building writer: {nudge}",
    )
    require("compile state" in nudge["summary"], f"nudge must name checkout-wide risk: {nudge}")
    require("source paths are disjoint" in nudge["summary"], f"nudge must cover disjoint lanes: {nudge}")
    require("agent-do git worktree add" in nudge["summary"], f"nudge must name the remedy: {nudge}")
    require("does not share this board" in nudge["summary"], f"nudge must keep the board caveat: {nudge}")

    # The warning remains visible to both building writers through the normal
    # interrupt surface, but it is one aggregate advisory rather than one row
    # per peer.
    for env, other in ((env_a, "codex-isowriterb"), (env_b, "codex-isowritera")):
        payload = coord_json(["interrupts"], cwd=project, env=env)
        builder_nudges = [
            item
            for item in payload["interrupts"]
            if item.get("reason") == "concurrent_builders"
        ]
        require(len(builder_nudges) == 1, f"expected one concurrent-builder nudge: {payload}")
        require(builder_nudges[0]["peers"] == [other], f"nudge must identify peer: {builder_nudges}")
        require(builder_nudges[0]["severity"] == "warning", f"nudge must be advisory: {builder_nudges}")

    # Both sides of the contention are told what to do, ownership-splitting first.
    for env, other in ((env_a, "codex-isowriterb"), (env_b, "codex-isowritera")):
        payload = coord_json(["interrupts"], cwd=project, env=env)
        contention = next(
            item
            for item in payload["interrupts"]
            if item["kind"] == "contention" and item["peer"] == other
        )
        summary = contention["summary"]
        require("split ownership" in summary, f"remedy must name ownership-splitting: {summary}")
        require("agent-do git worktree add" in summary, f"remedy must name the worktree command: {summary}")
        require(
            summary.index("split ownership") < summary.index("agent-do git worktree add"),
            f"ownership-splitting is the cheaper fix and must be named first: {summary}",
        )
        require(
            "does not share this board" in summary,
            # The board is per-checkout by design (agent-manna store.rs:17); mn-68d471
            # bound only memory. Drop this with the caveat if the board ever binds.
            f"worktree remedy must carry the per-checkout board caveat: {summary}",
        )
        require(
            contention["remedy"] and "split ownership" in contention["remedy"][0],
            f"structured remedy must lead with ownership-splitting: {contention}",
        )

    # The opt-out suppresses this warning at declaration and on the interrupt
    # surface. It remains a nudge: focus set still succeeds.
    env_a_build_off = dict(env_a)
    env_a_build_off["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
    off_declaration = coord_json(
        ["focus", "set", "writer a", "--phase", "building"],
        cwd=project,
        env=env_a_build_off,
    )
    require(
        off_declaration["isolation_nudge"] is None,
        f"kill switch must silence declaration nudge: {off_declaration}",
    )
    off_building = coord_json(["interrupts"], cwd=project, env=env_a_build_off)
    require(
        not [item for item in off_building["interrupts"] if item.get("reason") == "concurrent_builders"],
        f"kill switch must silence concurrent-builder interrupt: {off_building}",
    )

    # A building read-only role never triggers the writer nudge and is not
    # counted as another building writer.
    env_reader = clean_env(env_base)
    env_reader["CODEX_THREAD_ID"] = "iso-reader"
    coord_json(["role", "set", "auditor", "--territory", "research"], cwd=project, env=env_reader)
    reader = coord_json(
        ["focus", "set", "reader", "--path", "research", "--phase", "building"],
        cwd=project,
        env=env_reader,
    )
    require(reader["isolation_nudge"] is None, f"read-only role must not receive builder nudge: {reader}")

    # Leave only the read-only lane building before the matching-branch case.
    quiet_a = coord_json(["focus", "set", "writer a", "--phase", "quiet"], cwd=project, env=env_a)
    require(quiet_a["isolation_nudge"] is None, f"non-building phase must stay silent: {quiet_a}")
    quiet_b = coord_json(["focus", "set", "writer b", "--phase", "quiet"], cwd=project, env=env_b)
    require(quiet_b["isolation_nudge"] is None, f"non-building phase must stay silent: {quiet_b}")

    # A lane on this checkout's branch is silent.
    env_c = clean_env(env_base)
    env_c["CODEX_THREAD_ID"] = "iso-lane-c"
    same = coord_json(
        ["focus", "set", "lane c", "--path", "docs", "--branch", head],
        cwd=project,
        env=env_c,
    )
    require(same["focus"]["branch"] == head, f"branch must be recorded on focus: {same}")
    require(same["branch_mismatch"] is None, f"same branch must not flag isolation: {same}")
    require(same["isolation_nudge"] is None, f"read-only building peer must not count: {same}")
    quiet = coord_json(["interrupts"], cwd=project, env=env_c)
    require(
        not [item for item in quiet["interrupts"] if item["kind"] == "contention"],
        f"matching branch must stay silent: {quiet}",
    )

    # A lane needing another branch cannot share this working tree.
    diverged = coord_json(
        ["focus", "set", "lane c", "--branch", "feat/elsewhere"],
        cwd=project,
        env=env_c,
    )
    mismatch = diverged["branch_mismatch"]
    require(mismatch and mismatch["declared"] == "feat/elsewhere", f"expected mismatch at declaration: {diverged}")
    require(mismatch["head"] == head, f"mismatch must name the checkout branch: {diverged}")
    payload_c = coord_json(["interrupts"], cwd=project, env=env_c)
    branch_items = [
        item
        for item in payload_c["interrupts"]
        if item["kind"] == "contention" and item["peer"] is None
    ]
    require(bool(branch_items), f"expected branch-mismatch interrupt: {payload_c}")
    branch_summary = branch_items[0]["summary"]
    require(
        "one working tree holds one branch" in branch_summary,
        f"branch interrupt must say why isolation is mandatory: {branch_summary}",
    )
    require(
        "agent-do git worktree add feat/elsewhere" in branch_summary,
        f"branch interrupt must name the remedy command: {branch_summary}",
    )

    # Nudge only: never a non-zero exit.
    plain = coord(["interrupts"], cwd=project, env=env_c)
    require(plain.returncode == 0, f"isolation nudge must never block: {plain.stderr}")

    # Kill switch: contention survives, the nudge does not.
    env_a_off = dict(env_a)
    env_a_off["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
    off_payload = coord_json(["interrupts"], cwd=project, env=env_a_off)
    off_contention = next(
        item
        for item in off_payload["interrupts"]
        if item["kind"] == "contention" and item["peer"] == "codex-isowriterb"
    )
    require("worktree" not in off_contention["summary"], f"kill switch must silence remedy: {off_contention}")
    require(off_contention["remedy"] == [], f"kill switch must empty the structured remedy: {off_contention}")

    env_c_off = dict(env_c)
    env_c_off["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
    off_c = coord_json(["interrupts"], cwd=project, env=env_c_off)
    require(
        not [item for item in off_c["interrupts"] if item["peer"] is None],
        f"kill switch must silence the branch trigger: {off_c}",
    )

    # v1 focus records (no branch key) and malformed values read fine and stay silent.
    focus_path = project / ".git" / "agent-do" / "coord" / "focus.json"
    stored = json.loads(focus_path.read_text())
    stored["focus"]["codex-v1lane"] = {
        "agent_id": "codex-v1lane",
        "goal": "v1 lane",
        "paths": ["legacy"],
        "updated_at": iso_ago(60),
    }
    stored["focus"]["codex-junklane"] = {
        "agent_id": "codex-junklane",
        "goal": "junk lane",
        "paths": [],
        "branch": {"not": "a branch"},
        "updated_at": iso_ago(60),
    }
    focus_path.write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    for thread in ("v1lane", "junklane"):
        env_legacy = clean_env(env_base)
        env_legacy["CODEX_THREAD_ID"] = thread
        legacy = coord(["interrupts"], cwd=project, env=env_legacy)
        require(legacy.returncode == 0, f"{thread} record must not crash interrupts: {legacy.stderr}")
        legacy_payload = coord_json(["interrupts"], cwd=project, env=env_legacy)
        require(
            not [item for item in legacy_payload["interrupts"] if item["peer"] is None],
            f"{thread} record must not raise a branch interrupt: {legacy_payload}",
        )
    v1_focus = coord_json(["focus", "show", "codex-v1lane"], cwd=project, env=env_c)
    require(v1_focus["focus"]["goal"] == "v1 lane", f"v1 focus record must still read: {v1_focus}")


def test_drops_and_history(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "drops")

    env_researcher = clean_env(env_base)
    env_researcher["CODEX_THREAD_ID"] = "researcher-1"
    env_builder = clean_env(env_base)
    env_builder["CODEX_THREAD_ID"] = "builder-9"
    env_bystander = clean_env(env_base)
    env_bystander["CODEX_THREAD_ID"] = "bystander-1"

    # A direct destination must exist on the board: the builder registers first.
    coord_json(["touch"], cwd=project, env=env_builder)

    # Drops are file pointers on the board, addressed to an agent, a role, or anyone.
    drop = coord_json(
        [
            "drop", "add", ".dev/research-drops/ephemeris.md",
            "--for", "codex-builder9",
            "--note", "ephemeris findings",
        ],
        cwd=project,
        env=env_researcher,
    )
    require(drop["drop"]["path"] == ".dev/research-drops/ephemeris.md", f"unexpected drop payload: {drop}")
    require(drop["drop"]["for"] == "codex-builder9", f"unexpected drop target: {drop}")

    coord_json(
        ["drop", "add", ".dev/research-drops/shared.md", "--for", "any", "--key", "dm-report"],
        cwd=project,
        env=env_researcher,
    )

    # drops --for-me sees direct addressing and broadcasts, not other people's mail.
    mine = coord_json(["drops", "--for-me"], cwd=project, env=env_builder)["drops"]
    require(len(mine) == 2, f"builder should see direct + broadcast: {mine}")
    bystander_view = coord_json(["drops", "--for-me"], cwd=project, env=env_bystander)["drops"]
    require(len(bystander_view) == 1, f"bystander should see only broadcast: {bystander_view}")
    all_drops = coord_json(["drops"], cwd=project, env=env_bystander)["drops"]
    require(len(all_drops) == 2, f"expected full drop list: {all_drops}")

    # A drop addressed to me raises a notice (a delivery, never a blocker);
    # a drop that answers one of my needs is a dependency satisfied.
    builder_interrupts = coord_json(["interrupts"], cwd=project, env=env_builder)
    drop_deps = [
        item
        for item in builder_interrupts["interrupts"]
        if item["kind"] == "notice" and ".dev/research-drops/ephemeris.md" in item.get("paths", [])
    ]
    require(bool(drop_deps), f"expected drop notice interrupt: {builder_interrupts}")

    coord_json(["need", "add", "dm-report", "--why", "waiting on research"], cwd=project, env=env_bystander)
    bystander_interrupts = coord_json(["interrupts"], cwd=project, env=env_bystander)
    key_deps = [
        item
        for item in bystander_interrupts["interrupts"]
        if item["kind"] == "dependency" and "dm-report" in item.get("keys", [])
    ]
    require(bool(key_deps), f"expected need-key drop match: {bystander_interrupts}")

    # Publishes gain the same file-pointer field.
    publish = coord_json(
        [
            "publish", "add", "dm-report",
            "--status", "ready",
            "--summary", "research consolidated",
            "--file", ".dev/research-drops/shared.md",
        ],
        cwd=project,
        env=env_researcher,
    )
    require(
        publish["publish"]["file"] == ".dev/research-drops/shared.md",
        f"expected publish file pointer: {publish}",
    )

    # History reads the events journal without grepping it.
    coord_json(["focus", "set", "drop consumption", "--path", "dm-ck"], cwd=project, env=env_builder)
    history = coord_json(["history", "--limit", "50"], cwd=project, env=env_bystander)
    require(bool(history["events"]), f"expected history events: {history}")
    kinds = {item["kind"] for item in history["events"]}
    require("drop_add" in kinds and "focus_set" in kinds, f"expected drop/focus history: {kinds}")
    first_two = [item["seq"] for item in history["events"][:2]]
    require(first_two == sorted(first_two, reverse=True), f"history must be newest-first: {first_two}")

    builder_history = coord_json(["history", "codex-builder9"], cwd=project, env=env_bystander)
    require(
        all(item["agent_id"] == "codex-builder9" for item in builder_history["events"]),
        f"peer filter leaked: {builder_history}",
    )
    history_text = coord(["history", "--limit", "5"], cwd=project, env=env_bystander)
    require("focus_set" in history_text.stdout, f"expected readable history: {history_text.stdout}")


def test_drop_lifecycle(tmp_path: Path, env_base: dict[str, str]) -> None:
    """Stable ids, per-reader acknowledgment, authorized resolution, revisions, legacy records."""
    project = make_project(tmp_path, "drop-lifecycle")
    author = clean_env(env_base)
    author["CODEX_THREAD_ID"] = "lead-1"
    worker = clean_env(env_base)
    worker["CODEX_THREAD_ID"] = "worker-1"
    other = clean_env(env_base)
    other["CODEX_THREAD_ID"] = "worker-2"
    fresh = clean_env(env_base)
    fresh["CODEX_THREAD_ID"] = "worker-1-restarted"
    worker_id = coord_json(["whoami"], cwd=project, env=worker)["agent_id"]
    coord_root = project / ".git/agent-do/coord"

    # A legacy drop (no id, no status) written by an older coord stays open and readable.
    coord_root.mkdir(parents=True, exist_ok=True)
    (coord_root / "drops.json").write_text(json.dumps({"drops": [{
        "path": "CHANGELOG.md", "owner": "codex-old", "owner_label": "codex-old",
        "for": "any", "for_agent_id": None, "note": "main advanced; fetch before committing",
        "key": None, "created_at": "2026-09-01T00:00:00Z",
    }]}))
    legacy = coord_json(["drops"], cwd=project, env=worker)["drops"]
    require(len(legacy) == 1 and legacy[0]["id"].startswith("drp-") and legacy[0]["status"] == "open", f"legacy drop not normalized: {legacy}")
    require(legacy[0]["legacy"] is True and legacy[0]["created_at"] == "2026-09-01T00:00:00Z", f"legacy timestamps must survive: {legacy}")
    require(legacy[0]["owner_presence"] == "unknown", f"a pruned owner is unknown, not resolved: {legacy}")
    legacy_id = legacy[0]["id"]
    again = coord_json(["drops"], cwd=project, env=other)["drops"]
    require(again[0]["id"] == legacy_id, "legacy drop id must be stable across reads")
    worker_interrupts = coord_json(["interrupts"], cwd=project, env=worker)["interrupts"]
    legacy_items = [item for item in worker_interrupts if item.get("drop_id") == legacy_id]
    require(bool(legacy_items), f"legacy drop must still interrupt: {worker_interrupts}")
    require("not re-verified" in legacy_items[0]["summary"], f"a dated report is labelled as such: {legacy_items[0]}")
    require(f"drop ack {legacy_id}" in legacy_items[0]["summary"], "the interrupt names the ack command")

    # A new drop gets a stable id and revision 1.
    drop = coord_json(["drop", "add", ".dev/report.md", "--for", worker_id, "--note", "first findings"], cwd=project, env=author)["drop"]
    drop_id = drop["id"]
    require(drop_id.startswith("drp-") and drop["revision"] == 1 and drop["status"] == "open" and drop["change"] == "added", f"unexpected drop: {drop}")

    # Re-adding unchanged content is idempotent; the id and revision hold.
    same = coord_json(["drop", "add", ".dev/report.md", "--for", worker_id, "--note", "first findings"], cwd=project, env=author)["drop"]
    require(same["id"] == drop_id and same["revision"] == 1 and same["change"] == "unchanged", f"unchanged re-add moved the record: {same}")

    # The addressed worker sees it in interrupts; a bystander does not.
    mine = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == drop_id]
    require(len(mine) == 1 and mine[0]["revision"] == 1, f"worker should see the drop once: {mine}")
    theirs = [item for item in coord_json(["interrupts"], cwd=project, env=other)["interrupts"] if item.get("drop_id") == drop_id]
    require(not theirs, f"bystander must not see an addressed drop: {theirs}")

    # Only a recipient acknowledges; the owner cannot ack its own drop.
    bad = coord(["drop", "ack", drop_id], cwd=project, env=author)
    require(bad.returncode == 2, "owner ack must be refused")
    bad = coord(["drop", "ack", drop_id], cwd=project, env=other)
    require(bad.returncode == 2, "an unaddressed agent cannot ack")
    acked = coord_json(["drop", "ack", drop_id], cwd=project, env=worker)["drop"]
    require(acked["acknowledged_by_me"] is True and acked["status"] == "open", f"ack is not completion: {acked}")

    # Acknowledged: gone from the worker's routine interrupts on every later read, still listed.
    for _ in range(3):
        after = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == drop_id]
        require(not after, f"acknowledged drop must stop interrupting: {after}")
    listed = [item for item in coord_json(["drops", "--for-me"], cwd=project, env=worker)["drops"] if item["id"] == drop_id]
    require(listed and listed[0]["acknowledged_by_me"] is True, "acknowledged drop must stay listed for its reader")

    # A meaningful update bumps the revision and resurfaces it for the worker.
    updated = coord_json(["drop", "add", ".dev/report.md", "--for", worker_id, "--note", "second findings"], cwd=project, env=author)["drop"]
    require(updated["id"] == drop_id and updated["revision"] == 2 and updated["change"] == "updated", f"update must bump revision: {updated}")
    resurfaced = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == drop_id]
    require(len(resurfaced) == 1 and resurfaced[0]["revision"] == 2, f"revision 2 must resurface: {resurfaced}")

    # Resolution: a stranger cannot; the addressed worker can, with a reason and evidence.
    bad = coord(["drop", "resolve", drop_id, "--reason", "not mine"], cwd=project, env=other)
    require(bad.returncode == 2, "a stranger cannot resolve an addressed drop")
    bad = coord(["drop", "resolve", drop_id, "--reason", ""], cwd=project, env=worker)
    require(bad.returncode == 2, "resolve needs a reason")
    resolved = coord_json(["drop", "resolve", drop_id, "--reason", "findings folded in", "--evidence", "commit abc123"], cwd=project, env=worker)["drop"]
    require(resolved["status"] == "resolved" and resolved["resolved"]["reason"] == "findings folded in" and resolved["resolved"]["evidence"] == "commit abc123", f"resolution not recorded: {resolved}")
    require(resolved["created_at"] == drop["created_at"], "resolution must keep the original timestamp")

    # Resolved: silent for everyone, including a fresh session, and kept in history.
    for env in (worker, fresh, other):
        gone = [item for item in coord_json(["interrupts"], cwd=project, env=env)["interrupts"] if item.get("drop_id") == drop_id]
        require(not gone, f"resolved drop must not interrupt: {gone}")
    require(not [d for d in coord_json(["drops"], cwd=project, env=fresh)["drops"] if d["id"] == drop_id], "resolved drops leave the default listing")
    kept = [d for d in coord_json(["drops", "--all"], cwd=project, env=fresh)["drops"] if d["id"] == drop_id]
    require(kept and kept[0]["status"] == "resolved", "resolved drops remain readable with --all")
    history = coord_json(["drop", "history", drop_id], cwd=project, env=fresh)
    events = [event["kind"] for event in history["events"]]
    require(events == ["drop_add", "drop_ack", "drop_add", "drop_resolve"], f"audit trail must be complete: {events}")
    require(history["events"][-1]["reason"] == "findings folded in", "resolution reason must be in the journal")
    require([h["event"] for h in history["drop"]["history"]] == ["added", "acknowledged", "updated", "resolved"], f"record history: {history['drop']['history']}")

    # A broadcast acked by one reader stays visible to every other reader; resolving it
    # for everyone needs the owner or an explicit --for-everyone.
    shared = coord_json(["drop", "add", ".dev/shared.md", "--for", "any", "--note", "read me"], cwd=project, env=author)["drop"]
    coord_json(["drop", "ack", shared["id"]], cwd=project, env=worker)
    still = [item for item in coord_json(["interrupts"], cwd=project, env=other)["interrupts"] if item.get("drop_id") == shared["id"]]
    require(len(still) == 1, f"one reader's ack must not hide a broadcast: {still}")
    bad = coord(["drop", "resolve", shared["id"], "--reason", "done reading"], cwd=project, env=other)
    require(bad.returncode == 2 and "for-everyone" in bad.stdout + bad.stderr, f"broadcast resolve needs an explicit flag: {bad.stdout} {bad.stderr}")
    done = coord_json(["drop", "resolve", shared["id"], "--reason", "superseded by the release notes", "--for-everyone"], cwd=project, env=other)["drop"]
    require(done["status"] == "resolved" and done["resolved"]["for_everyone"] is True, f"explicit broadcast resolution: {done}")

    # Reopening: the owner re-adds a resolved drop with new content; it resurfaces at a new revision.
    reopened = coord_json(["drop", "add", ".dev/report.md", "--for", worker_id, "--note", "third findings"], cwd=project, env=author)["drop"]
    require(reopened["id"] == drop_id and reopened["status"] == "open" and reopened["revision"] == 3 and reopened["change"] == "reopened", f"reopen: {reopened}")
    back = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == drop_id]
    require(len(back) == 1 and back[0]["revision"] == 3, f"reopened drop must resurface: {back}")

    # An action drop is an obligation: acknowledging it means "read", not
    # "finished". It stays listed as a dependency (no longer new) until it is
    # resolved; an info drop is a notice and leaves on acknowledgment.
    action = coord_json(["drop", "add", ".dev/fix-me.md", "--for", worker_id, "--note", "please fix", "--action"], cwd=project, env=author)["drop"]
    require(action["kind"] == "action", f"kind must be recorded: {action}")
    pending = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == action["id"]]
    require(pending and pending[0]["kind"] == "dependency" and pending[0]["new"] is True and pending[0]["acknowledged"] is False, f"unread action drop: {pending}")
    info_items = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == drop_id]
    require(info_items and info_items[0]["kind"] == "notice", f"info drop must be a notice: {info_items}")
    coord_json(["drop", "ack", action["id"]], cwd=project, env=worker)
    for _ in range(2):
        still = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == action["id"]]
        require(still and still[0]["kind"] == "dependency" and still[0]["acknowledged"] is True and still[0]["new"] is False, f"acked action drop must stay visible: {still}")
        require("resolve" in still[0]["summary"], f"the reminder names the way out: {still[0]['summary']}")
    coord_json(["drop", "resolve", action["id"], "--reason", "fixed in 1234abc"], cwd=project, env=worker)
    gone = [item for item in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if item.get("drop_id") == action["id"]]
    require(not gone, f"resolved action drop must stop: {gone}")
    # Changing kind is a meaningful update: the owner can escalate a notice into an obligation.
    escalated = coord_json(["drop", "add", ".dev/shared.md", "--for", "any", "--note", "read me", "--action"], cwd=project, env=author)["drop"]
    require(escalated["id"] == shared["id"] and escalated["revision"] == 2 and escalated["kind"] == "action", f"escalation must bump the revision: {escalated}")

    # Contention stays visible regardless of drop state.
    coord_json(["focus", "set", "shared lane", "--path", "src"], cwd=project, env=worker)
    coord_json(["focus", "set", "shared lane too", "--path", "src"], cwd=project, env=other)
    kinds = {item["kind"] for item in coord_json(["interrupts"], cwd=project, env=other)["interrupts"]}
    require("contention" in kinds, f"contention must remain visible: {kinds}")

    # Nothing here deleted a record: the legacy drop and both lifecycle drops are all still on disk.
    on_disk = json.loads((coord_root / "drops.json").read_text())["drops"]
    require({d["id"] for d in on_disk} >= {legacy_id, drop_id, shared["id"]}, f"drops must never be deleted: {on_disk}")


def test_v1_migration(tmp_path: Path, env_base: dict[str, str]) -> None:
    """v1 records must be readable by v2 and upgraded lazily on write."""
    project = make_project(tmp_path, "migration")
    coord_root = project / ".git" / "agent-do" / "coord"
    coord_root.mkdir(parents=True)

    v1_agent = {
        "agent_id": "codex-old1",
        "alias": "veteran",
        "identity_raw": "old-1",
        "identity_source": "CODEX_THREAD_ID",
        "last_seen": iso_ago(60),
        "lease_expires_at": (
            datetime.now(timezone.utc) + timedelta(seconds=600)
        ).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "project_root": str(project),
    }
    (coord_root / "agents.json").write_text(json.dumps({"agents": {"codex-old1": v1_agent}}, indent=2) + "\n")
    v1_focus = {
        "agent_id": "codex-old1",
        "alias": "veteran",
        "goal": "legacy lane",
        "paths": ["dm-ck/render.yaml"],
        "updated_at": iso_ago(60),
    }
    (coord_root / "focus.json").write_text(json.dumps({"focus": {"codex-old1": v1_focus}}, indent=2) + "\n")
    v1_claim = {
        "path": "dm-ck/render.yaml",
        "owner": "codex-old1",
        "owner_alias": "veteran",
        "reason": "legacy work",
        "strength": "soft",
        "created_at": iso_ago(60),
        "updated_at": iso_ago(60),
    }
    (coord_root / "claims.json").write_text(json.dumps({"claims": [v1_claim]}, indent=2) + "\n")

    # A v2 agent reads the v1 board.
    env_new = clean_env(env_base)
    env_new["CODEX_THREAD_ID"] = "fresh-1"
    peers = coord_json(["peers", "--all"], cwd=project, env=env_new)["peers"]
    veteran = next(item for item in peers if item["agent_id"] == "codex-old1")
    require(veteran["status"] == "active", f"v1 record must classify by lease: {veteran}")
    require(veteran["age"].endswith("ago"), f"v1 record still gets an age: {veteran}")
    focus_show = coord_json(["focus", "show", "veteran"], cwd=project, env=env_new)
    require(focus_show["focus"]["goal"] == "legacy lane", f"v1 focus unreadable: {focus_show}")
    claims = coord_json(["claims"], cwd=project, env=env_new)["claims"]
    require(claims and claims[0]["owner"] == "codex-old1", f"v1 claims unreadable: {claims}")

    # v1 records still participate in contention.
    coord_json(["focus", "set", "new lane", "--path", "dm-ck/render.yaml"], cwd=project, env=env_new)
    interrupts = coord_json(["interrupts"], cwd=project, env=env_new)
    contentions = [item for item in interrupts["interrupts"] if item["kind"] == "contention"]
    require(bool(contentions), f"v1 peer must still contend: {interrupts}")

    # Lazy upgrade on write: the v1 agent's next contact fills v2 fields in place.
    env_old = clean_env(env_base)
    env_old["CODEX_THREAD_ID"] = "old-1"
    who_old = coord_json(["whoami"], cwd=project, env=env_old)
    require(who_old["agent_id"] == "codex-old1", f"identity continuity broken: {who_old}")
    agents_after = json.loads((coord_root / "agents.json").read_text())["agents"]
    upgraded = agents_after["codex-old1"]
    require(upgraded.get("pid") is not None, f"expected lazy pid upgrade: {upgraded}")
    require(upgraded.get("runtime") == "codex", f"expected lazy runtime upgrade: {upgraded}")
    require(upgraded.get("alias") == "veteran", f"upgrade must not lose v1 fields: {upgraded}")

    focus_upgraded = coord_json(
        ["focus", "set", "legacy lane", "--phase", "watching"],
        cwd=project,
        env=env_old,
    )["focus"]
    require(focus_upgraded["phase"] == "watching", f"expected phase on upgraded focus: {focus_upgraded}")
    require(
        focus_upgraded["paths"] == ["dm-ck/render.yaml"],
        f"v1 focus paths must survive upgrade: {focus_upgraded}",
    )


def test_agent_process_anchor(tmp_path: Path, env_base: dict[str, str]) -> None:
    """Coord anchors to the long-lived agent process, not the per-call shell.

    Claude Code spawns a fresh shell (its own session leader) for every Bash
    call, so anchoring to os.getsid(0) would mint a new identity per call and
    record a pid that dies seconds later. The anchor walk must find the
    nearest ancestor named like an agent runtime (claude/codex) instead.
    """
    project = make_project(tmp_path, "anchor")

    # A fake binary named "claude" cannot be spawned here (macOS AMFI kills
    # relocated platform binaries; sandboxes stall symlink execs in dyld), so
    # exercise the same ancestry walk through its extension point: a long-lived
    # python3 intermediary added to AGENT_DO_COORD_ANCHOR_NAMES. Under the
    # broken sid-anchor both whoamis still agree (they share the test runner's
    # session) — the discriminating assertion is the anchored pid.
    out_dir = tmp_path / "anchor-out"
    out_dir.mkdir()
    intermediary = tmp_path / "intermediary.py"
    intermediary.write_text(
        "import os, subprocess, sys\n"
        "out_dir, agent_do, project = sys.argv[1:4]\n"
        "open(os.path.join(out_dir, 'anchor.pid'), 'w').write(str(os.getpid()))\n"
        # The interpreter's process name varies by build (pyenv: python3;
        # framework/runner builds: Python), so read this process's real comm
        # and hand THAT to the anchor walk instead of hardcoding a name.
        "comm = subprocess.run(['ps', '-o', 'comm=', '-p', str(os.getpid())],\n"
        "                      capture_output=True, text=True).stdout.strip()\n"
        "env = dict(os.environ)\n"
        "env['AGENT_DO_COORD_ANCHOR_NAMES'] = os.path.basename(comm)\n"
        "for n in (1, 2):\n"
        "    result = subprocess.run(\n"
        "        [agent_do, 'coord', 'whoami', '--json'],\n"
        "        capture_output=True, text=True, cwd=project, check=True, env=env,\n"
        "    )\n"
        "    open(os.path.join(out_dir, f'who{n}.json'), 'w').write(result.stdout)\n"
    )

    env = clean_env(env_base)
    env["TMUX_PANE"] = "%40"
    result = subprocess.run(
        ["python3", str(intermediary), str(out_dir), str(AGENT_DO), str(project)],
        env=env,
        capture_output=True,
        text=True,
    )
    require(result.returncode == 0, f"intermediary run failed: {result.stderr}")

    anchor_pid = int((out_dir / "anchor.pid").read_text().strip())
    who1 = json.loads((out_dir / "who1.json").read_text())
    who2 = json.loads((out_dir / "who2.json").read_text())
    require(who1["agent_id"] == who2["agent_id"], f"identity churned across calls: {who1} vs {who2}")
    require(who1["agent_id"].startswith("session-"), f"expected minted identity: {who1}")
    require(
        who1["pid"] == anchor_pid,
        f"anchor must be the named agent ancestor {anchor_pid}, got {who1['pid']}",
    )


def pulse_event(payload: dict, *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(AGENT_DO), "coord", "pulse", "record", "--from-hook"],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
        env=env,
        input=json.dumps(payload),
    )


def test_pulse_notifications() -> None:
    reduce_pulse = runpy.run_path(str(ROOT / "tools/agent-coord"))["reduce_pulse"]
    working = reduce_pulse(None, {"hook_event_name": "UserPromptSubmit", "prompt": "fix the parser"})
    working = reduce_pulse(working, {"hook_event_name": "PreToolUse", "tool_name": "Bash"})
    finished = reduce_pulse(working, {"hook_event_name": "Stop"})

    permission = reduce_pulse(finished, {
        "hook_event_name": "Notification",
        "notification_type": "permission_prompt",
        "message": "needs permission for Bash",
    })
    require(permission["status"] == "needs-user", f"permission must demand attention after Stop: {permission}")
    require(permission["attention"] == {"message": "needs permission for Bash"}, f"permission message missing: {permission}")

    for previous in (working, permission, finished):
        idle = reduce_pulse(previous, {
            "hook_event_name": "Notification",
            "notification_type": "idle_prompt",
            "message": "waiting for input",
        })
        require(idle["status"] == "finished", f"idle notification must finish, not demand attention: {idle}")
        require("attention" not in idle and "activity" not in idle, f"idle notification left stale activity or demand: {idle}")
        require(idle["latest_prompt"] == previous["latest_prompt"] and idle["turns"] == previous["turns"], f"idle lost turn context: {idle}")
        require(idle["event_count"] == previous["event_count"] + 1, f"idle notification was not counted: {idle}")

    # An informational or unrecognized notification carries no lifecycle
    # verdict, including when there is no pulse yet or a real demand is open.
    for previous in (None, working, permission, finished):
        before = json.dumps(previous, sort_keys=True)
        for fields in ({}, *({"notification_type": value} for value in (
            "auth_success", "future_notification", "", None, 7, [], {},
        ))):
            ignored = reduce_pulse(previous, {
                "hook_event_name": "Notification",
                "message": "needs permission for Bash",
                **fields,
            })
            require(ignored is None, f"non-demand notification changed pulse: {fields} -> {ignored}")
            require(json.dumps(previous, sort_keys=True) == before, f"ignored notification mutated prior pulse: {fields}")


def test_pulse(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = tmp_path / "pulse_project"
    project.mkdir()

    def session_env(name: str) -> dict[str, str]:
        env = {k: v for k, v in env_base.items() if k not in THREAD_ENV_KEYS}
        env["AGENT_DO_COORD_SESSION"] = name
        return env

    env_a = session_env("pulse-aaa")
    env_b = session_env("pulse-bbb")
    env_c = session_env("pulse-ccc")
    env_d = session_env("pulse-ddd")

    # Reducer basics: prompt, activity, todo, attention.
    result = pulse_event(
        {"hook_event_name": "UserPromptSubmit", "session_id": "pulse-aaa", "cwd": str(project), "prompt": "fix the parser"},
        cwd=project,
        env=env_a,
    )
    require(result.returncode == 0 and result.stdout == "", f"from-hook must be silent success: {result.stdout!r} {result.stderr!r}")
    pulse_event(
        {
            "hook_event_name": "PostToolUse",
            "session_id": "pulse-aaa",
            "cwd": str(project),
            "tool_name": "TodoWrite",
            "tool_input": {
                "todos": [
                    {"content": "write failing test", "status": "completed"},
                    {"content": "fix unicode", "status": "in_progress"},
                    {"content": "run suite", "status": "pending"},
                ]
            },
        },
        cwd=project,
        env=env_a,
    )
    pulse_event(
        {"hook_event_name": "Notification", "notification_type": "permission_prompt", "session_id": "pulse-aaa", "cwd": str(project), "message": "needs permission for Bash"},
        cwd=project,
        env=env_a,
    )
    shown = coord(["pulse", "show", "--json"], cwd=project, env=env_a)
    require(shown.returncode == 0, f"pulse show failed: {shown.stderr}")
    state = json.loads(shown.stdout)["pulse"]
    require(state["status"] == "needs-user", f"expected needs-user, got {state['status']}")
    require(state["latest_prompt"] == "fix the parser", f"latest_prompt wrong: {state}")
    require(state["turns"] == 1 and state["event_count"] == 3, f"counters wrong: {state}")
    require(state["todo"] == {"done": 1, "total": 3, "current": "fix unicode"}, f"todo wrong: {state['todo']}")
    require(state["attention"] == {"message": "needs permission for Bash"}, f"attention wrong: {state}")

    # B working, C present with no pulse, D finished.
    pulse_event(
        {"hook_event_name": "UserPromptSubmit", "session_id": "pulse-bbb", "cwd": str(project), "prompt": "audit release notes"},
        cwd=project,
        env=env_b,
    )
    coord(["touch"], cwd=project, env=env_c)
    pulse_event(
        {"hook_event_name": "UserPromptSubmit", "session_id": "pulse-ddd", "cwd": str(project), "prompt": "ship the docs"},
        cwd=project,
        env=env_d,
    )
    pulse_event({"hook_event_name": "Stop", "session_id": "pulse-ddd", "cwd": str(project)}, cwd=project, env=env_d)

    for notification_type in ("idle_prompt", "auth_success", "future_notification"):
        result = pulse_event(
            {"hook_event_name": "Notification", "notification_type": notification_type, "session_id": "pulse-ddd", "cwd": str(project), "message": "notification after Stop"},
            cwd=project,
            env=env_d,
        )
        require(result.returncode == 0 and result.stdout == "", f"notification hook must be silent success: {result}")
        settled = coord_json(["pulse", "show"], cwd=project, env=env_d)["pulse"]
        require(settled["status"] == "finished" and "attention" not in settled, f"{notification_type} created a false demand: {settled}")

    # Unknown events are ignored, malformed stdin is silent success.
    pulse_event({"hook_event_name": "SomeFutureEvent", "session_id": "pulse-ddd", "cwd": str(project)}, cwd=project, env=env_d)
    garbage = subprocess.run(
        [str(AGENT_DO), "coord", "pulse", "record", "--from-hook"],
        cwd=project,
        text=True,
        capture_output=True,
        check=False,
        env=env_d,
        input="not json",
    )
    require(garbage.returncode == 0 and garbage.stdout == "", "malformed stdin must be silent success")
    shown_d = json.loads(coord(["pulse", "show", "--json"], cwd=project, env=env_d).stdout)["pulse"]
    require(shown_d["status"] == "finished" and shown_d["event_count"] == 3, f"only idle notification must count: {shown_d}")

    # Attention-first ordering among live peers: needs-user, working, no-pulse, finished.
    peers = json.loads(coord(["peers", "--json"], cwd=project, env=env_c).stdout)["peers"]
    order = [peer["agent_id"] for peer in peers]
    expected = ["session-pulseaaa", "session-pulsebbb", "session-pulseccc", "session-pulseddd"]
    require(order == expected, f"attention-first order wrong: {order}")
    by_id = {peer["agent_id"]: peer for peer in peers}
    require(by_id["session-pulseccc"]["pulse"] is None, "no-pulse peer must carry pulse: null (trust latch)")

    # The payload's session_id outranks an inherited env pin.
    pulse_event(
        {"hook_event_name": "UserPromptSubmit", "session_id": "pulse-bbb", "cwd": str(project), "prompt": "crossed env delivery"},
        cwd=project,
        env=env_a,
    )
    crossed = json.loads(coord(["pulse", "show", "--json"], cwd=project, env=env_b).stdout)["pulse"]
    require(crossed["latest_prompt"] == "crossed env delivery", f"payload session_id must win: {crossed}")
    intact = json.loads(coord(["pulse", "show", "--json"], cwd=project, env=env_a).stdout)["pulse"]
    require(intact["latest_prompt"] == "fix the parser", f"env session's row must stay untouched: {intact}")

    # Long prompts are clipped with an honest marker.
    pulse_event(
        {"hook_event_name": "UserPromptSubmit", "session_id": "pulse-ddd", "cwd": str(project), "prompt": "x" * 500},
        cwd=project,
        env=env_d,
    )
    clipped = json.loads(coord(["pulse", "show", "--json"], cwd=project, env=env_d).stdout)["pulse"]
    require(len(clipped["latest_prompt"]) <= 160, f"prompt not clipped: {len(clipped['latest_prompt'])}")
    require(clipped["latest_prompt"].endswith("…"), "clipped prompt must carry the truncation marker")

    # bye clears the pulse row.
    coord(["bye"], cwd=project, env=env_a)
    gone = coord(["pulse", "show", "--json"], cwd=project, env=env_a)
    require(gone.returncode == 2, f"pulse for a departed agent must be gone: {gone.stdout}")


def test_explicit_pulse(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "explicit_pulse")
    harness_session = "019d8abc-dead-7eef-9000-aabbccddeeff"
    target_env = clean_env(env_base)
    target_env["AGENT_DO_COORD_SESSION"] = harness_session
    supervisor_env = clean_env(env_base)

    pulse_event(
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": harness_session,
            "cwd": str(project),
            "prompt": "keep the prompt and todo fields",
        },
        cwd=project,
        env=target_env,
    )
    target_id = "session-019d8abcdead"
    coord_root = project / ".git" / "agent-do" / "coord"
    agents_before = (coord_root / "agents.json").read_bytes()

    verdict_args = [
        "pulse",
        "record",
        "--session",
        harness_session,
        "--status",
        "needs-user",
        "--activity",
        "pane is waiting for input",
        "--updated-at",
        "2026-08-31T22:00:00-05:00",
    ]
    first = coord_json(verdict_args, cwd=project, env=supervisor_env)
    require(first["changed"] is True, f"first explicit verdict must change the row: {first}")
    require(first["pulse"]["agent_id"] == target_id, f"full harness id mapped to wrong row: {first}")
    require(first["pulse"]["status"] == "needs-user", f"explicit status missing: {first}")
    require(first["pulse"]["activity"] == "pane is waiting for input", f"activity missing: {first}")
    require(first["pulse"]["updated_at"] == "2026-09-01T03:00:00Z", f"timestamp not normalized: {first}")
    require(first["pulse"]["latest_prompt"] == "keep the prompt and todo fields", f"hook field lost: {first}")
    require(first["pulse"]["event_count"] == 1, f"external verdict must not count as a hook event: {first}")
    require(
        (coord_root / "agents.json").read_bytes() == agents_before,
        "external verdict must not renew or impersonate target presence",
    )
    require(
        not (coord_root / "sessions.json").exists(),
        "external verdict must not mint caller session bookkeeping",
    )
    shown_by_harness_id = coord_json(["pulse", "show", harness_session], cwd=project, env=supervisor_env)["pulse"]
    require(shown_by_harness_id == first["pulse"], f"full harness id must read the shared row: {shown_by_harness_id}")

    second = coord_json(verdict_args, cwd=project, env=supervisor_env)
    require(
        second["changed"] is False and second["pulse"] == first["pulse"],
        f"duplicate verdict must be idempotent: {second}",
    )

    preserve_activity = coord_json(
        [
            "pulse",
            "record",
            "--session",
            target_id,
            "--status",
            "idle",
            "--updated-at",
            "2026-09-01T03:00:01Z",
        ],
        cwd=project,
        env=supervisor_env,
    )["pulse"]
    require(
        preserve_activity["activity"] == "pane is waiting for input",
        f"omitted activity must preserve its field: {preserve_activity}",
    )
    cleared = coord_json(
        [
            "pulse",
            "record",
            "--session",
            harness_session,
            "--status",
            "finished",
            "--clear-activity",
            "--updated-at",
            "2026-09-01T03:00:02Z",
        ],
        cwd=project,
        env=supervisor_env,
    )["pulse"]
    require("activity" not in cleared, f"explicit clear must remove activity: {cleared}")

    before_invalid = (coord_root / "pulse.json").read_bytes()
    invalid = coord(
        [
            "pulse",
            "record",
            "--session",
            harness_session,
            "--status",
            "failed",
            "--updated-at",
            "not-a-time",
        ],
        cwd=project,
        env=supervisor_env,
    )
    require(invalid.returncode == 2, f"invalid explicit timestamp must fail closed: {invalid.stdout} {invalid.stderr}")
    require((coord_root / "pulse.json").read_bytes() == before_invalid, "invalid explicit verdict mutated pulse state")

    missing = coord(["pulse", "record", "--status", "working"], cwd=project, env=supervisor_env)
    require(missing.returncode == 2, f"partial explicit verdict must fail: {missing.stdout} {missing.stderr}")

    # The six-state vocabulary is shared with Holy. An explicit idle pulse
    # ranks below a live peer with no pulse but above finished.
    no_pulse_env = clean_env(env_base)
    no_pulse_env["AGENT_DO_COORD_SESSION"] = "no-pulse"
    finished_env = clean_env(env_base)
    finished_env["AGENT_DO_COORD_SESSION"] = "finished-peer"
    coord_json(["touch"], cwd=project, env=no_pulse_env)
    coord_json(["touch"], cwd=project, env=finished_env)
    coord_json(
        [
            "pulse",
            "record",
            "--session",
            "finished-peer",
            "--status",
            "finished",
            "--updated-at",
            "2026-09-01T03:00:03Z",
        ],
        cwd=project,
        env=supervisor_env,
    )
    coord_json(
        [
            "pulse",
            "record",
            "--session",
            harness_session,
            "--status",
            "idle",
            "--updated-at",
            "2026-09-01T03:00:04Z",
        ],
        cwd=project,
        env=supervisor_env,
    )
    peers = coord_json(["peers"], cwd=project, env=supervisor_env)["peers"]
    order = [peer["agent_id"] for peer in peers]
    require(
        order.index("session-nopulse") < order.index(target_id) < order.index("session-finishedpeer"),
        f"idle rank is wrong: {order}",
    )

    # Hook and supervisor writers share one lock. Concurrent hook events must
    # all increment event_count while explicit field merges leave the JSON valid.
    processes: list[subprocess.Popen[str]] = []
    for index in range(4):
        hook = subprocess.Popen(
            [str(AGENT_DO), "coord", "pulse", "record", "--from-hook"],
            cwd=project,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=target_env,
        )
        require(hook.stdin is not None, "hook writer did not expose stdin")
        hook.stdin.write(
            json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": harness_session,
                    "cwd": str(project),
                    "tool_name": f"HookTool{index}",
                }
            )
        )
        hook.stdin.close()
        hook.stdin = None
        processes.append(hook)
        processes.append(
            subprocess.Popen(
                [
                    str(AGENT_DO),
                    "coord",
                    "pulse",
                    "record",
                    "--session",
                    harness_session,
                    "--status",
                    "failed",
                    "--activity",
                    f"Supervisor verdict {index}",
                    "--updated-at",
                    f"2026-09-01T03:00:1{index}Z",
                ],
                cwd=project,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=supervisor_env,
            )
        )
    for process in processes:
        stdout, stderr = process.communicate()
        require(process.returncode == 0, f"concurrent pulse writer failed: {stdout} {stderr}")
    concurrent = coord_json(["pulse", "show", target_id], cwd=project, env=supervisor_env)["pulse"]
    require(concurrent["event_count"] == 5, f"concurrent hook increments were lost: {concurrent}")
    require(
        concurrent["latest_prompt"] == "keep the prompt and todo fields",
        f"concurrent merge lost hook-owned fields: {concurrent}",
    )
    require(
        concurrent["status"] in {"working", "failed"},
        f"concurrent status is not from a complete writer: {concurrent}",
    )


def test_liveness_dead_records_prune(tmp_path: Path, env_base: dict[str, str]) -> None:
    """Records whose process is verifiably gone age out like tombstones."""
    project = make_project(tmp_path, "deadprune")

    proc = subprocess.Popen(["sleep", "60"])
    env_dead = clean_env(env_base)
    env_dead["TMUX_PANE"] = "%50"
    env_dead["AGENT_DO_COORD_PID"] = str(proc.pid)
    env_dead["AGENT_DO_COORD_PID_START"] = lstart(proc.pid)
    who_dead = coord_json(["whoami"], cwd=project, env=env_dead)
    proc.kill()
    proc.wait()

    agents_path = project / ".git" / "agent-do" / "coord" / "agents.json"
    payload = json.loads(agents_path.read_text())
    payload["agents"][who_dead["agent_id"]]["last_seen"] = iso_ago(25 * 3600)
    agents_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    env_other = clean_env(env_base)
    env_other["CODEX_THREAD_ID"] = "pruner-1"
    coord_json(["touch"], cwd=project, env=env_other)
    payload = json.loads(agents_path.read_text())
    require(
        who_dead["agent_id"] not in payload["agents"],
        f"verifiably-dead record must prune after tombstone TTL: {sorted(payload['agents'])}",
    )


def doorbell_hook(project: Path, env: dict[str, str], session: str, event: str = "UserPromptSubmit", **extra) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "hooks/claude/agent-do-coord-doorbell.py")],
        cwd=ROOT, env=env,
        input=json.dumps({"cwd": str(project), "session_id": session, "hook_event_name": event, **extra}),
        text=True, capture_output=True, timeout=5,
    )


def test_doorbell_ledger(tmp_path: Path, env_base: dict[str, str]) -> None:
    """Offline worker/coordinator/observer fixtures, NOT live harness acceptance."""
    project = make_project(tmp_path, "doorbell-ledger")
    worker, coordinator, observer = (live_env(env_base, f"%bell-{i}") for i in range(3))
    worker["CODEX_THREAD_ID"] = "bell-worker"
    coordinator["CLAUDE_SESSION_ID"] = "bell-coordinator"
    observer["CODEX_THREAD_ID"] = "bell-observer"
    who = coord_json(["alias", "coordinator"], cwd=project, env=coordinator)["agent"]
    target = who["agent_id"]
    coord_root = project / ".git/agent-do/coord"
    bells = coord_root / "bells.json"
    substance = "fixture blocker: missing exact-return-type; request approval, no self-amendment"

    # A ring is never permission to amend the work order or close the claim.
    (project / ".manna").mkdir()
    (project / ".handoff").mkdir()
    claim = project / ".manna/issues.jsonl"
    handoff = project / ".handoff/sealed-fixture.md"
    claim.write_text('{"id":"mn-fixture","status":"in_progress"}\n')
    handoff.write_text("Acceptance remains unchanged.\n")
    protected = {p: p.read_bytes() for p in (claim, handoff)}

    coord_json(["need", "add", "exact-return-type", "--why", substance, "--from", "coordinator"], cwd=project, env=worker)
    require(json.loads(bells.read_text()) == {target: True}, "bell must contain only a recipient bit")
    interrupts = coord_json(["interrupts"], cwd=project, env=coordinator)["interrupts"]
    require(any(substance in item["summary"] for item in interrupts), "recipient cannot read the addressed need")
    public = coord_json(["need", "list", "--all"], cwd=project, env=observer)["needs"]
    require(public[0]["why"] == substance, "third session must see the same substance on the ledger")

    # Repeated updates coalesce; the emitted text cannot carry note/key/path/prompt.
    coord_json(["need", "add", "exact-return-type", "--why", substance, "--for", target], cwd=project, env=worker)
    crossed = dict(coordinator, AGENT_DO_COORD_SESSION="bell-observer")
    output = doorbell_hook(project, crossed, "bell-coordinator", prompt="private hook prompt")
    expected = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "The ledger has entries concerning you; read coord."}}
    require(output.returncode == 0 and not output.stderr and json.loads(output.stdout) == expected, f"bad prompt nudge: {output}")
    require(not doorbell_hook(project, crossed, "bell-coordinator").stdout, "a coalesced ring must emit once")

    # The coordinator replies on the shared board; only its pointer rings the worker.
    worker_id = coord_json(["whoami"], cwd=project, env=worker)["agent_id"]
    coord_json(["drop", "add", ".handoff/sealed-fixture.md", "--for", worker_id, "--note", "fixture response is public"], cwd=project, env=coordinator)
    require(json.loads(bells.read_text()) == {worker_id: True}, "drop content leaked into the bell")
    stop = doorbell_hook(project, worker, "bell-worker", "Stop", stop_hook_active=False)
    require(json.loads(stop.stdout) == {"decision": "block", "reason": "The ledger has entries concerning you; read coord."}, "Stop must request one fixed continuation")
    require(not doorbell_hook(project, worker, "bell-worker", "Stop", stop_hook_active=False).stdout, "Stop redelivered a consumed ring")
    public_drops = coord_json(["drops"], cwd=project, env=observer)["drops"]
    require(public_drops[0]["note"] == "fixture response is public", "reply missing from public ledger")
    require(all(p.read_bytes() == before for p, before in protected.items()), "bell changed claim or acceptance")

    # Routing only: refuse arbitrary content without printing it or changing state.
    before = bells.read_bytes()
    for suffix in (["--content", "PRIVATE-CONTENT"], ["--message", "PRIVATE-CONTENT"], ["PRIVATE-CONTENT"]):
        bad = coord(["bell", "ring", "--for", target, *suffix], cwd=project, env=worker)
        require(bad.returncode == 2 and "PRIVATE-CONTENT" not in bad.stdout + bad.stderr, "content-bearing bell was accepted or echoed")
        require(bells.read_bytes() == before, "rejected bell mutated state")
    agents_before = (coord_root / "agents.json").read_bytes()
    for dead_target in ("no-such-session", "any", "overseer"):
        result = coord_json(["bell", "ring", "--for", dead_target], cwd=project, env=worker)
        require(result["queued"] is False, "unknown/broadcast target must degrade to polling")
    require((coord_root / "agents.json").read_bytes() == agents_before, "bell renewed presence or minted an identity")

    # No continuation loops: pending remains for a later prompt boundary.
    coord_json(["bell", "ring", "--for", target], cwd=project, env=worker)
    require(not doorbell_hook(project, coordinator, "bell-coordinator", "Stop", stop_hook_active=True).stdout, "Stop loop guard failed")
    require(not doorbell_hook(project, coordinator, "bell-coordinator", "Stop").stdout, "missing loop guard must stay silent")
    require(not doorbell_hook(project, coordinator, "bell-coordinator", "PreToolUse").stdout, "bell fired mid-turn")
    require(not doorbell_hook(project, coordinator, "bell-coordinator", "session.idle").stdout, "unsupported harness event must stay silent")
    require(json.loads(bells.read_text()) == {target: True}, "unsupported boundary consumed the bell")
    require(bool(doorbell_hook(project, coordinator, "bell-coordinator").stdout), "next supported boundary lost the ring")


def test_wake_runtime_coverage(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "wake-runtime-coverage")
    module = runpy.run_path(str(ROOT / "tools/agent-coord"))
    env = live_env(env_base)
    env["CODEX_THREAD_ID"] = "wake-runtime-host"
    with patch.dict(os.environ, env, clear=True):
        store = module["CoordStore"](project)
        require(store.wake_wiring("other")["mode"] == "standalone", "absent lease")
        for declared, expected in ((None, ["claude"]),
                                   ("claude,antigravity,codex", ["antigravity", "claude", "codex"]),
                                   ("claude,antigravity,codex,opencode", ["antigravity", "claude", "codex", "opencode"]),
                                   (" CODEX, codex,unsupported, CLAUDE ", ["claude", "codex"]),
                                   (" ,unsupported, ", ["claude"])):
            if declared is None:
                os.environ.pop("AGENT_DO_COORD_WAKE_RUNTIMES", None)
            else:
                os.environ["AGENT_DO_COORD_WAKE_RUNTIMES"] = declared
            record = store._register_wake_consumer()
            require(record["wake_consumer"]["runtimes"] == expected, f"registration: {declared}")
            for runtime in (*module["WAKE_RUNTIMES"], "other"):
                store.runtime = runtime
                wiring = store.wake_wiring()
                mode = "host-pushed" if runtime in expected or runtime == "other" else "standalone"
                require(wiring["mode"] == mode, f"{declared}: {runtime}: {wiring}")
                require(wiring["consumer_lease"] == "active", "lease independent of coverage")
                require(wiring["deliverable_runtimes"] == expected, "deliverable union")
                require(wiring["consumers"][0]["runtimes"] == expected, "consumer coverage")
                require(store.watch_guidance(record).startswith(f"Wake mode: {mode}"), "truthful watch guidance")
                require(store.wake_wiring("claude")["mode"] == "host-pushed", "explicit target override")
        # Read old on-disk leases, including empty/unknown coverage, as Claude-only.
        for coverage in (None, [], ["unsupported"]):
            agents = store._load_agents()
            lease = agents[store.agent_id]["wake_consumer"]
            if coverage is None:
                lease.pop("runtimes")
            else:
                lease["runtimes"] = coverage
            store._save_agents(agents)
            require(store.wake_wiring("claude")["mode"] == "host-pushed", "legacy Claude coverage")
            for runtime in ("codex", "antigravity", "opencode"):
                require(store.wake_wiring(runtime)["mode"] == "standalone", "legacy cannot promise other runtimes")
        # The union covers separate consumers, and expired leases contribute nothing.
        agents = store._load_agents()
        second = json.loads(json.dumps(agents[store.agent_id]))
        second["wake_consumer"]["runtimes"] = ["codex", "antigravity"]
        agents["second-consumer"] = second
        store._save_agents(agents)
        require(store.wake_wiring()["deliverable_runtimes"] == ["antigravity", "claude", "codex"], "multiple consumer union")
        for record in agents.values():
            record["wake_consumer"]["lease_expires_at"] = iso_ago(60)
        store._save_agents(agents)
        require(store.wake_wiring()["consumer_lease"] == "absent", "expired consumers excluded")
        require(store.wake_wiring()["deliverable_runtimes"] == [], "expired coverage excluded")
    print("  ok: wake coverage defaults, declared runtimes, legacy leases, union, expiry and guidance", flush=True)


def test_doorbell_runtime_boundaries(tmp_path: Path, env_base: dict[str, str]) -> None:
    """Real bell storage and hook subprocesses; no live harness is launched."""
    project = make_project(tmp_path, "doorbell-runtime-boundaries")
    module = runpy.run_path(str(ROOT / "tools/agent-coord"))
    store = module["CoordStore"](project, identify=False)
    message = "The ledger has entries concerning you; read coord."
    for runtime, key in (("claude", "CLAUDE_SESSION_ID"), ("codex", "CODEX_THREAD_ID"), ("opencode", "OPENCODE_SESSION_ID")):
        env = live_env(env_base)
        session = f"{runtime}-boundary-fixture"
        env[key] = session
        target = coord_json(["touch"], cwd=project, env=env)["agent"]["agent_id"]
        require(store.ring(target), f"ring {runtime}")
        prompt = doorbell_hook(project, env, session)
        require(prompt.returncode == 0 and json.loads(prompt.stdout) == {
            "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": message}}, f"{runtime} context")
        require(store.ring(target), "ring stop")
        stop = doorbell_hook(project, env, session, "Stop", stop_hook_active=False)
        require(json.loads(stop.stdout) == {"decision": "block", "reason": message}, f"{runtime} continuation")
        require(not doorbell_hook(project, env, session, "Stop", stop_hook_active=False).stdout, "consumed once")
        require(store.ring(target), "ring continuation")
        require(not doorbell_hook(project, env, session, "Stop", stop_hook_active=True).stdout, "no continuation loop")
        require(bool(doorbell_hook(project, env, session).stdout), "guard retains next prompt bell")

    # Exercise Antigravity's actual lifecycle mapping and actual shared bell hook.
    life = runpy.run_path(str(ROOT / "hooks/antigravity/agent_do_antigravity_lifecycle.py"))
    env = live_env(env_base)
    session = "antigravity-boundary-fixture"
    # Pin a fixture record via the existing Codex fixture identity, then use the
    # lifecycle's verified-conversation boundary, which consumes by session ID.
    env["CODEX_THREAD_ID"] = session
    target = coord_json(["touch"], cwd=project, env=env)["agent"]["agent_id"]
    env.pop("CODEX_THREAD_ID")
    env.update(HOME=str(tmp_path / "boundary-home"), AGENT_DO_HOOK_AI="off",
               AGENT_DO_ZPC_INJECT="0", AGENT_DO_ZPC_AUTOINIT="0", AGENT_DO_TELEMETRY_SUPPRESS="1")
    require(store.ring(target), "ring Antigravity prompt")
    prompt = life["run"](ROOT, "PreInvocation", {"lastUserInput": "fixture", "invocationNum": 0},
                         session, project, env, None, {})
    require(prompt and message in json.dumps(prompt), f"Antigravity context: {prompt}")
    require(store.ring(target), "ring Antigravity stop")
    stop = life["run"](ROOT, "Stop", {"terminationReason": "model_stop"}, session, project, env, None, {})
    require(stop == {"decision": "continue", "reason": message}, f"Antigravity continuation: {stop}")
    require(store.ring(target), "ring Antigravity continuation")
    guarded = life["run"](ROOT, "Stop", {"terminationReason": "model_stop", "continuationActive": True},
                          session, project, env, None, {})
    require(guarded is None and store.take_bell(session), "Antigravity loop guard retains bell")
    print("  ok: Claude/Codex/OpenCode prompt and Stop bell protocol; Antigravity PreInvocation and guarded continuation", flush=True)


def test_doorbell_degradation(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "doorbell-degradation")
    env = live_env(env_base, "%bell-degradation")
    env["AGENT_DO_COORD_SESSION"] = "pinned-bell-session"
    target = coord_json(["touch"], cwd=project, env=env)["agent_id"]
    root = project / ".git/agent-do/coord"
    bells = root / "bells.json"
    agents_path = root / "agents.json"
    pristine_agents = agents_path.read_bytes()

    # Payload session wins over a foreign inherited pin, including legacy+pinned duplicates.
    coord_json(["bell", "ring", "--for", target], cwd=project, env=env)
    require(not doorbell_hook(project, env, "foreign-session").stdout, "hook consumed another session's bell")
    require(bool(doorbell_hook(project, dict(env, AGENT_DO_COORD_SESSION="foreign-session"), "pinned-bell-session").stdout), "pinned session lookup failed")
    require(agents_path.read_bytes() == pristine_agents, "hook changed target liveness")

    for status in ("dead", "stopped", "stale", "pid-reused"):
        agents = json.loads(pristine_agents)
        row = agents["agents"][target]
        if status in {"dead", "stopped"}:
            row[status] = True
        elif status == "stale":
            row["lease_expires_at"] = iso_ago(7 * 24 * 3600)
            row["last_seen"] = iso_ago(7 * 24 * 3600)
        else:
            row["pid_start"] = "different-process-start"
        agents_path.write_text(json.dumps(agents))
        require(coord_json(["bell", "ring", "--for", target], cwd=project, env=env)["queued"] is False, f"rang {status} peer")
        bells.write_text(json.dumps({target: True}))
        require(not doorbell_hook(project, env, "pinned-bell-session").stdout, f"delivered to {status} peer")
        require(json.loads(agents_path.read_text()) == agents, f"hook revived {status} peer")
    agents_path.write_bytes(pristine_agents)

    # Corrupt/content-bearing transport files cannot become hook text.
    for content in ('{"message":"SECRET"}', '["SECRET"]', '{broken'):
        bells.write_text(content)
        output = doorbell_hook(project, env, "pinned-bell-session")
        require(output.returncode == 0 and not output.stdout and not output.stderr, "corrupt bell must degrade silently")

    # Busy store cannot hold up a hook; leave the ring for the next boundary.
    bells.write_text(json.dumps({target: True}))
    with (root / ".lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        output = doorbell_hook(project, env, "pinned-bell-session")
        require(output.returncode == 0 and not output.stdout and not output.stderr, "busy hook did not degrade silently")
    require(json.loads(bells.read_text()) == {target: True}, "busy store lost pending ring")

    # Storage failure affects the advisory bit, never the authoritative writes.
    bells.rename(root / "bells-before-failure.json")
    bells.mkdir()
    coord_json(["need", "add", "survives", "--why", "ledger still commits", "--from", target], cwd=project, env=env)
    coord_json(["drop", "add", "receipt.md", "--for", target], cwd=project, env=env)
    require(any(n["key"] == "survives" for n in coord_json(["need", "list"], cwd=project, env=env)["needs"]), "bell I/O failure lost need")
    require(bool(coord_json(["drops"], cwd=project, env=env)["drops"]), "bell I/O failure lost drop")
    require(not doorbell_hook(project, env, "pinned-bell-session").stdout, "bad store hook was not silent")

    # An absent coord board stays absent; malformed input never escapes as an error.
    empty = make_project(tmp_path, "no-doorbell-board")
    require(not doorbell_hook(empty, env, "pinned-bell-session").stdout, "empty project emitted context")
    require(not (empty / ".git/agent-do").exists(), "hook initialized an unsolicited board")
    for value in ("not json", "[]", "null", '{"session_id":"x","hook_event_name":"UserPromptSubmit"}'):
        bad = subprocess.run([sys.executable, str(ROOT / "hooks/claude/agent-do-coord-doorbell.py")], input=value, text=True, capture_output=True, env=env, timeout=5)
        require(bad.returncode == 0 and not bad.stdout and not bad.stderr, "invalid hook input did not stay silent")

    # A hung local lookup must expire inside the hook, not as a harness error.
    fake_bin = tmp_path / "doorbell-slow-git"
    fake_bin.mkdir()
    fake_git = fake_bin / "git"
    fake_git.write_text("#!/bin/sh\nexec /bin/sleep 10\n")
    fake_git.chmod(0o755)
    slow = doorbell_hook(project, dict(env, PATH=str(fake_bin) + os.pathsep + env["PATH"]), "pinned-bell-session")
    require(slow.returncode == 0 and not slow.stdout and not slow.stderr, "slow lookup escaped the hook budget")


def test_doorbell_concurrency_and_wiring(tmp_path: Path, env_base: dict[str, str]) -> None:
    project = make_project(tmp_path, "doorbell-concurrent")
    env = live_env(env_base, "%bell-parallel")
    env["CODEX_THREAD_ID"] = "bell-parallel"
    target = coord_json(["touch"], cwd=project, env=env)["agent_id"]
    writers = [subprocess.Popen(
        [str(AGENT_DO), "coord", "need", "add", f"parallel-{i}", "--why", "public", "--from", target, "--json"],
        cwd=project, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) for i in range(6)]
    for writer in writers:
        out, err = writer.communicate(timeout=10)
        require(writer.returncode == 0, f"concurrent ledger writer failed: {out} {err}")
    require(len(coord_json(["need", "list"], cwd=project, env=env)["needs"]) == 6, "concurrent ledger entries lost")
    payload = json.dumps({"cwd": str(project), "session_id": "bell-parallel", "hook_event_name": "UserPromptSubmit"})
    consumers = [subprocess.Popen(
        [sys.executable, str(ROOT / "hooks/claude/agent-do-coord-doorbell.py")], cwd=ROOT, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) for _ in range(3)]
    for consumer in consumers:
        consumer.stdin.write(payload)
        consumer.stdin.close()
        consumer.stdin = None
    outputs = [consumer.communicate(timeout=5) for consumer in consumers]
    require(all(c.returncode == 0 for c in consumers), "concurrent hook failed")
    require(sum(bool(out) for out, _ in outputs) == 1 and not any(err for _, err in outputs), "ring delivered more than once")

    # Deterministic ring-after-consume must survive; no ack may erase a new bit.
    coord_tool = runpy.run_path(str(ROOT / "tools/agent-coord"))
    store = coord_tool["CoordStore"](project, identify=False)
    require(store.ring(target) and store.take_bell("bell-parallel"), "initial consume failed")
    require(store.ring(target) and store.take_bell("bell-parallel"), "later ring was lost")
    require(not store.take_bell("bell-parallel"), "later ring repeated")

    # Test production registration sources without installing or launching a harness.
    install = (ROOT / "install.sh").read_text()
    for event in ("UserPromptSubmit", "Stop"):
        require(f'"{event}||agent-do-coord-doorbell.py|5"' in install, f"Claude {event} not registered")
    template = json.loads((ROOT / "hooks/codex/hooks.json.example").read_text())
    for event in ("UserPromptSubmit", "Stop"):
        commands = [h["command"] for group in template["hooks"][event] for h in group["hooks"]]
        require("python3 ~/.codex/hooks/agent-do-coord-doorbell.py" in commands, f"Codex {event} not registered")
    require('"agent-do-coord-doorbell.py|hooks/claude/agent-do-coord-doorbell.py|py|required"' in install, "Claude wrapper source absent")
    require('"agent-do-coord-doorbell.py|hooks/claude/agent-do-coord-doorbell.py|py"' in install, "Codex wrapper source absent")


def manna(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run manna on a pipe: a pinned harness id is the identity, never the operator's terminal."""
    return subprocess.run(
        [str(AGENT_DO), "manna", *args],
        cwd=cwd, env=env, text=True, capture_output=True, check=False, stdin=subprocess.DEVNULL,
    )


def manna_json(args: list[str], *, cwd: Path, env: dict[str, str]) -> dict:
    result = manna([*args, "--json"], cwd=cwd, env=env)
    require(result.returncode == 0, f"manna {' '.join(args)} failed: {result.stderr or result.stdout}")
    return json.loads(result.stdout)


def router_hook(project: Path, env: dict[str, str], session: str, prompt: str = "fix the build in this repo now") -> str:
    """The worker's real prompt-router hook: what Claude Code would inject at this prompt boundary."""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "hooks/claude/agent-do-prompt-router.py")],
        cwd=ROOT, env=env,
        input=json.dumps({"prompt": prompt, "cwd": str(project), "session_id": session}),
        text=True, capture_output=True, timeout=30,
    )
    require(proc.returncode == 0, f"prompt-router failed: {proc.stderr}")
    if not proc.stdout.strip():
        return ""
    return json.loads(proc.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")


def test_assignment_targeting(tmp_path: Path, env_base: dict[str, str]) -> None:
    """The mn-261c29 incident through the real CLI and hook paths, in a throwaway board.

    A coordinator records a scoped approval for "the worker on <item>" without
    copying, shortening, or translating any session id; the exact worker's own
    hook shows it; the worker acknowledges; the coordinator observes that
    acknowledgment. Wrong ids, ambiguous bindings, unavailable workers,
    reassignment, a revised work order, and explicit role/broadcast targets are
    each exercised. Offline fixtures: no live harness session is launched.
    """
    project = make_project(tmp_path, "assignment")
    subprocess.run(["git", "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-q", "--allow-empty", "-m", "init"], cwd=project, check=True)
    base = clean_env(env_base)
    base["AGENT_DO_HOOK_AI"] = "off"
    base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"

    def session_env(session: str) -> dict[str, str]:
        # What the SessionStart hook leaves in a Claude shell: the coord anchor
        # and the harness session id, both the same value.
        return dict(base, AGENT_DO_COORD_SESSION=session, CLAUDE_SESSION_ID=session)

    lead = session_env("lead-session-0001")
    worker = session_env("worker-session-0001")
    replacement = session_env("replacement-session-0001")
    stranger = dict(base, CODEX_THREAD_ID="stranger-thread-0001")

    init = manna(["init"], cwd=project, env=lead)
    require(init.returncode == 0, f"manna init failed: {init.stderr or init.stdout}")

    def create_item(title: str) -> str:
        created = manna(["create", title, "fixture"], cwd=project, env=lead)
        require(created.returncode == 0, f"manna create failed: {created.stderr or created.stdout}")
        match = re.search(r"^  id: (mn-[0-9a-f]{6})$", created.stdout, re.MULTILINE)
        require(match is not None, f"no item id in: {created.stdout}")
        return match.group(1)

    def row(item: str) -> dict:
        return manna_json(["show", item], cwd=project, env=lead)["issue"]

    item = create_item("Overview loader: one SQL aggregation per card")
    claim = manna(["claim", item], cwd=project, env=worker)
    require(claim.returncode == 0, f"worker claim failed: {claim.stderr or claim.stdout}")
    claimant = row(item)
    require(claimant["claimed_by"] and claimant["claim_token_hash"].startswith("sha256:"), f"claim row: {claimant}")

    # The binding: the worker's coord record carries the proof manna derived in
    # the worker's own process, and it equals the board's claim proof exactly.
    touched = coord_json(["touch"], cwd=project, env=worker)
    coord_root = Path(touched["coord_root"])
    bells = coord_root / "bells.json"
    worker_id = touched["agent_id"]
    require(touched["manna"]["proof"] == claimant["claim_token_hash"], f"touch must bind the claim proof: {touched['manna']} vs {claimant}")
    require(touched["manna"]["session"] == claimant["claimed_by"], f"bound label must be the claimant label: {touched['manna']}")
    require(touched["manna"]["source"].startswith("manna identity"), "binding provenance names the manna binary")
    lead_id = coord_json(["touch"], cwd=project, env=lead)["agent_id"]
    stranger_id = coord_json(["touch"], cwd=project, env=stranger)["agent_id"]
    # peers --json carries the same binding, so a board reader (manna
    # reconcile's liveness guard) matches the claim to this record by exact
    # facts instead of respelling the label (mn-4e7229); unbound rows say null.
    seen = next(peer for peer in coord_json(["peers"], cwd=project, env=lead)["peers"] if peer["agent_id"] == worker_id)
    require(seen["manna"]["proof"] == claimant["claim_token_hash"] and seen["manna"]["session"] == claimant["claimed_by"], f"peers must carry the stored binding: {seen.get('manna')}")
    require(all("manna" in peer for peer in coord_json(["peers", "--all"], cwd=project, env=lead)["peers"]), "every peers row carries a manna field")
    peers_text = coord(["peers"], cwd=project, env=lead)
    require(f"manna:{claimant['claimed_by']}" in peers_text.stdout, f"peers text names the bound label: {peers_text.stdout}")
    require(worker_id != claimant["claimed_by"], "the coord label and the Manna label differ; neither is derived from the other here")

    # 1. The incident's guessed destinations are refused, and nothing is written.
    drops_before = (coord_root / "drops.json").read_bytes() if (coord_root / "drops.json").exists() else b""
    for guessed in ("session-01a18d6ac8fd", "codex-01a18d6ac8fd7653", claimant["claimed_by"][:12]):
        bad = coord(["drop", "add", ".dev/approval.md", "--for", guessed, "--note", "approval", "--json"], cwd=project, env=lead)
        require(bad.returncode == 2, f"a guessed destination must be refused: {guessed}: {bad.stdout}")
        payload = json.loads(bad.stdout)
        require("unknown destination" in payload["error"] and "--for-item" in payload["error"], f"refusal must name the remedy: {payload}")
        require(worker_id in payload["live_sessions"], f"refusal lists the live sessions: {payload}")
    after = (coord_root / "drops.json").read_bytes() if (coord_root / "drops.json").exists() else b""
    require(after == drops_before, "a refused drop must not touch the ledger")

    # Explicit role and broadcast targeting survive unchanged.
    coord_json(["role", "set", "builder", "--territory", "src"], cwd=project, env=stranger)
    role_drop = coord_json(["drop", "add", ".dev/for-builders.md", "--for", "builder", "--note", "builders read this"], cwd=project, env=lead)["drop"]
    any_drop = coord_json(["drop", "add", ".dev/for-all.md", "--for", "any", "--note", "everyone reads this"], cwd=project, env=lead)["drop"]
    require(role_drop["delivery"]["recipient"]["state"] == "broadcast" and any_drop["delivery"]["recipient"]["state"] == "broadcast", "roles and any are broadcasts")
    stranger_drops = {d["id"] for d in coord_json(["drops", "--for-me"], cwd=project, env=stranger)["drops"]}
    require(role_drop["id"] in stranger_drops and any_drop["id"] in stranger_drops, f"role and broadcast drops reach the builder: {stranger_drops}")
    worker_drops = {d["id"] for d in coord_json(["drops", "--for-me"], cwd=project, env=worker)["drops"]}
    require(role_drop["id"] not in worker_drops and any_drop["id"] in worker_drops, f"a role drop is only for that role: {worker_drops}")

    # 2. The coordinator records the approval against the item. No id is copied:
    # every argument below is the item id, the file, and the human scope.
    (project / ".dev").mkdir()
    approval_file = project / ".dev/approval-2026-10-30.md"
    approval_file.write_text("Erik approved writing the migration file for local build and test only.\n")
    lead_args = [
        "drop", "add", ".dev/approval-2026-10-30.md", "--for-item", item,
        "--allows", "write the migration file", "--allows", "local build and test",
        "--excludes", "applying it to staging or production",
        "--authorized-by", "Erik, 2026-10-30 16:20 CDT, via Claude",
        "--note", "migration approval",
    ]
    require(worker_id not in " ".join(lead_args) and claimant["claimed_by"] not in " ".join(lead_args), "the coordinator never types a session id")
    approval = coord_json(lead_args, cwd=project, env=lead)["drop"]
    require(approval["for"] == f"item:{item}" and approval["kind"] == "action", f"an approval is an action addressed to the item: {approval}")
    require(approval["for_agent_id"] == worker_id, f"resolved to the exact worker session: {approval}")
    destination = approval["destination"]
    require(destination["state"] == "resolved" and destination["session"] == worker_id, f"destination: {destination}")
    require(destination["claimant"] == claimant["claimed_by"] and destination["claim_proof"] == claimant["claim_token_hash"], f"destination pins the claimant and proof: {destination}")
    require(destination["work_order"]["digest"] == claimant["handoff_digest"] and destination["work_order"]["prompt"] == claimant["prompt"], f"destination pins the work order: {destination}")
    require(destination["board"] == str((project / ".manna").resolve()) and destination["via_worktree"] is False, f"destination names the canonical board: {destination}")
    require(any("manna show --json" in line for line in destination["provenance"]) and any("claim_token_hash" in line for line in destination["provenance"]), f"provenance: {destination['provenance']}")
    require(approval["approval"]["allows"] == ["write the migration file", "local build and test"], f"allowed actions recorded: {approval['approval']}")
    require(approval["approval"]["excludes"] == ["applying it to staging or production"], f"exclusions recorded: {approval['approval']}")
    require(approval["approval"]["authorized_by"].startswith("Erik") and approval["approval"]["item"] == item and approval["approval"]["work_order"]["digest"] == claimant["handoff_digest"], f"approval names the human source, the item and the work order: {approval['approval']}")
    require("confers no authority" in approval["approval"]["note"], "the record states that routing confers nothing")
    delivery = approval["delivery"]
    require(delivery["stage"] == "bell queued" and delivery["bell"]["state"] == "queued" and delivery["recipient"]["state"] == "resolved", f"stages after add: {delivery}")
    require(delivery["acknowledged"] is None and delivery["completed"] is None and delivery["stale"] is None, f"a write and a bell are not acknowledgment: {delivery}")
    require(json.loads(bells.read_text()) == {worker_id: True}, "the bell is a bit on the exact worker")

    # An approval without its scope, a double destination, and an unknown item are refused.
    bad = coord(["drop", "add", ".dev/other.md", "--for-item", item, "--allows", "something", "--json"], cwd=project, env=lead)
    require(bad.returncode == 2 and "--excludes" in bad.stdout and "--authorized-by" in bad.stdout, f"approval scope is required: {bad.stdout}")
    bad = coord(["drop", "add", ".dev/other.md", "--for-item", item, "--for", worker_id, "--json"], cwd=project, env=lead)
    require(bad.returncode == 2 and "one destination" in bad.stdout, f"two destinations refused: {bad.stdout}")
    bad = coord(["drop", "add", ".dev/other.md", "--for-item", "mn-000000", "--json"], cwd=project, env=lead)
    require(bad.returncode == 2 and "not found" in bad.stdout, f"an unknown item is refused with manna's answer: {bad.stdout}")
    bad = coord(["drop", "add", ".dev/other.md", "--for-item", item, "--json"], cwd=project, env=worker)
    require(bad.returncode == 2 and "this session" in bad.stdout, f"the worker cannot address itself: {bad.stdout}")

    # 3. The worker's own hook path shows the approval as a work-boundary reminder
    # with its scope and the ack command; a stranger's hook shows nothing of it.
    worker_hook = router_hook(project, base, "worker-session-0001")
    require(approval["id"] in worker_hook and "drop ack" in worker_hook, f"the worker's prompt-router must carry the approval: {worker_hook}")
    require("allows write the migration file" in worker_hook and "excludes applying it to staging or production" in worker_hook, f"scope travels with the reminder: {worker_hook}")
    require(f"worker on {item}" in worker_hook, f"the reminder says whom it is for: {worker_hook}")
    stranger_hook = router_hook(project, base, "stranger-thread-0001")
    require(approval["id"] not in stranger_hook, f"a stranger's hook must not carry it: {stranger_hook}")
    bell = doorbell_hook(project, worker, "worker-session-0001")
    require(json.loads(bell.stdout)["hookSpecificOutput"]["additionalContext"] == "The ledger has entries concerning you; read coord.", f"doorbell: {bell}")
    require(not doorbell_hook(project, worker, "worker-session-0001").stdout, "the bell rings once")

    # The coordinator sees the undelivered obligation until the worker acknowledges.
    awaiting = [i for i in coord_json(["interrupts"], cwd=project, env=lead)["interrupts"] if i.get("awaiting") and i.get("drop_id") == approval["id"]]
    require(len(awaiting) == 1 and awaiting[0]["kind"] == "notice" and "not acknowledged" in awaiting[0]["summary"], f"owner must see the unacknowledged approval: {awaiting}")
    lookup = coord_json(["worker", item], cwd=project, env=lead)
    require(lookup["session"]["agent_id"] == worker_id and lookup["recipient_state"] == "resolved", f"worker lookup: {lookup}")
    require(lookup["session"]["binding"]["proof"] == claimant["claim_token_hash"] and "exact" in lookup["session"]["binding"]["how"], f"lookup shows the binding: {lookup['session']}")
    require(lookup["liveness"]["presence"] == "active" and lookup["liveness"]["process"]["verified"] in {"alive", "unverifiable"}, f"liveness evidence: {lookup['liveness']}")
    require(lookup["assignment"]["board_assignment"]["item"] == item and lookup["assignment"]["declared_focus"] is None, f"assignment: {lookup['assignment']}")
    require([o["id"] for o in lookup["obligations"]] == [approval["id"]] and lookup["obligations"][0]["stage"] == "bell queued", f"obligations: {lookup['obligations']}")

    # An old session title is distinguished from the current assignment.
    coord_json(["focus", "set", "old lane title from last week", "--path", "src"], cwd=project, env=worker)
    lookup = coord_json(["worker", item], cwd=project, env=lead)
    require(lookup["assignment"]["declared_focus"]["goal"] == "old lane title from last week" and lookup["assignment"]["focus_predates_claim"] is False, f"focus after claim: {lookup['assignment']}")

    # 4. A stranger cannot acknowledge; the exact worker can; the coordinator observes it.
    bad = coord(["drop", "ack", approval["id"]], cwd=project, env=stranger)
    require(bad.returncode == 2, "a stranger cannot acknowledge an item-addressed drop")
    acked = coord_json(["drop", "ack", approval["id"]], cwd=project, env=worker)["drop"]
    require(acked["delivery"]["stage"] == "acknowledged" and acked["delivery"]["acknowledged"]["by"] == worker_id, f"ack stage: {acked['delivery']}")
    require(acked["status"] == "open", "acknowledgment is not completion")
    observed = coord_json(["worker", item], cwd=project, env=lead)["obligations"][0]
    require(observed["stage"] == "acknowledged" and observed["delivery"]["acknowledged"]["by"] == worker_id, f"coordinator observes the ack: {observed}")
    awaiting = [i for i in coord_json(["interrupts"], cwd=project, env=lead)["interrupts"] if i.get("awaiting")]
    require(not awaiting, f"acknowledged: the owner's awaiting notice leaves: {awaiting}")
    after_ack = router_hook(project, base, "worker-session-0001")
    require(approval["id"] in after_ack and "unresolved" in after_ack, f"an acknowledged action keeps reminding until resolved: {after_ack}")
    done = coord_json(["drop", "resolve", approval["id"], "--reason", "migration file written and tested locally", "--evidence", "commit abc123"], cwd=project, env=worker)["drop"]
    require(done["delivery"]["stage"] == "completed" and done["delivery"]["completed"]["by"] == worker_id, f"completion stage: {done['delivery']}")
    require(not coord_json(["worker", item], cwd=project, env=lead)["obligations"], "a resolved obligation leaves the worker's list")

    # An informational drop to the item is a notice that leaves on acknowledgment (kind semantics preserved).
    info = coord_json(["drop", "add", ".dev/fyi.md", "--for-item", item, "--note", "fyi"], cwd=project, env=lead)["drop"]
    require(info["kind"] == "info" and info["for_agent_id"] == worker_id, f"info drop to the item: {info}")
    notice = [i for i in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if i.get("drop_id") == info["id"]]
    require(notice and notice[0]["kind"] == "notice" and notice[0]["item"] == item, f"info drop is a notice: {notice}")
    coord_json(["drop", "ack", info["id"]], cwd=project, env=worker)
    require(not [i for i in coord_json(["interrupts"], cwd=project, env=worker)["interrupts"] if i.get("drop_id") == info["id"]], "acknowledged info drop leaves")

    # 5. Unavailable worker: the claimant has never registered in coord. The drop
    # stays visibly pending; the worker's next touch discovers it, exactly.
    item2 = create_item("Second lane")
    quiet_worker = session_env("quiet-session-0002")
    require(manna(["claim", item2], cwd=project, env=quiet_worker).returncode == 0, "quiet worker claims")
    pending = coord_json(["drop", "add", ".dev/second.md", "--for-item", item2, "--action", "--note", "please"], cwd=project, env=lead)["drop"]
    require(pending["for_agent_id"] is None and pending["destination"]["state"] == "pending", f"no bound session: pending, never guessed: {pending['destination']}")
    require("coord touch" in pending["destination"]["reason"] and pending["delivery"]["stage"] == "recorded" and pending["delivery"]["bell"]["state"] == "not queued", f"pending delivery: {pending['delivery']}")
    awaiting = [i for i in coord_json(["interrupts"], cwd=project, env=lead)["interrupts"] if i.get("awaiting") and i.get("drop_id") == pending["id"]]
    require(awaiting and "pending" in awaiting[0]["summary"], f"owner sees the pending delivery: {awaiting}")
    require(coord_json(["worker", item2], cwd=project, env=lead)["recipient_state"] == "pending", "lookup reports pending")
    require(pending["id"] not in {d["id"] for d in coord_json(["drops", "--for-me"], cwd=project, env=stranger)["drops"]}, "a pending item drop reaches nobody else")
    arrived = coord_json(["touch"], cwd=project, env=quiet_worker)
    quiet_id = arrived["agent_id"]
    require([d["id"] for d in arrived["delivered"]] == [pending["id"]], f"the worker's touch resolves the pending drop: {arrived['delivered']}")
    delivered = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == pending["id"])
    require(delivered["for_agent_id"] == quiet_id and delivered["delivery"]["stage"] == "bell queued", f"resolved on touch: {delivered['delivery']}")
    require(any(h["event"] == "recipient_resolved" for h in delivered["history"]), "resolution is journaled on the record")
    require(pending["id"] in {i.get("drop_id") for i in coord_json(["interrupts"], cwd=project, env=quiet_worker)["interrupts"]}, "the discovered worker sees it")

    # 6. Ambiguous mapping: two live coord sessions carry one proof from different
    # harness anchors. Nothing picks one; the drop waits with both named.
    item3 = create_item("Third lane")
    twin_a = dict(base, AGENT_DO_COORD_SESSION="twin-pin-a", CLAUDE_SESSION_ID="twin-session-0003")
    twin_b = dict(base, AGENT_DO_COORD_SESSION="twin-pin-b", CLAUDE_SESSION_ID="twin-session-0003")
    require(manna(["claim", item3], cwd=project, env=twin_a).returncode == 0, "twin claims")
    twin_ids = {coord_json(["touch"], cwd=project, env=twin_a)["agent_id"], coord_json(["touch"], cwd=project, env=twin_b)["agent_id"]}
    ambiguous = coord_json(["drop", "add", ".dev/third.md", "--for-item", item3, "--action"], cwd=project, env=lead)["drop"]
    require(ambiguous["for_agent_id"] is None and ambiguous["destination"]["state"] == "ambiguous", f"ambiguity refuses to pick: {ambiguous['destination']}")
    require(set(ambiguous["destination"]["candidates"]) == twin_ids, f"both candidates named: {ambiguous['destination']}")
    require(coord_json(["worker", item3], cwd=project, env=lead)["recipient_state"] == "ambiguous", "lookup reports the ambiguity")

    # 7. Reassignment: the drop is never forwarded to the replacement.
    require(manna(["abandon", item], cwd=project, env=worker).returncode == 0, "worker abandons")
    require(manna(["claim", item], cwd=project, env=replacement).returncode == 0, "replacement claims")
    replacement_id = coord_json(["touch"], cwd=project, env=replacement)["agent_id"]
    require(coord_json(["touch"], cwd=project, env=replacement)["delivered"] == [], "nothing pending is delivered to a replacement")
    stale = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == info["id"])
    require(stale["delivery"]["stale"]["reason"] == "reassigned" and "not forwarded" in stale["delivery"]["stale"]["detail"], f"reassignment is visible: {stale['delivery']}")
    require(info["id"] not in {i.get("drop_id") for i in coord_json(["interrupts"], cwd=project, env=replacement)["interrupts"]}, "the replacement never sees the old worker's drop")
    require(info["id"] not in {d["id"] for d in coord_json(["drops", "--for-me"], cwd=project, env=replacement)["drops"]}, "nor in its list")
    lookup = coord_json(["worker", item], cwd=project, env=lead)
    require(lookup["session"]["agent_id"] == replacement_id and lookup["item"]["claimant"] != claimant["claimed_by"], f"lookup follows the board: {lookup['item']}")
    fresh = coord_json(["drop", "add", ".dev/fresh.md", "--for-item", item, "--action", "--note", "for the replacement"], cwd=project, env=lead)["drop"]
    require(fresh["for_agent_id"] == replacement_id, "a new drop addresses the current claimant")

    # 8. A revised work order: the approval was recorded against the earlier digest.
    item4 = create_item("Fourth lane")
    worker4 = session_env("fourth-session-0004")
    require(manna(["claim", item4], cwd=project, env=worker4).returncode == 0, "fourth claims")
    worker4_id = coord_json(["touch"], cwd=project, env=worker4)["agent_id"]
    scoped = coord_json(["drop", "add", ".dev/fourth.md", "--for-item", item4, "--allows", "local build", "--excludes", "deploying", "--authorized-by", "Erik, in session"], cwd=project, env=lead)["drop"]
    before_digest = row(item4)["handoff_digest"]
    handoff = project / row(item4)["prompt"]
    handoff.write_text(handoff.read_text() + "\n## Revision\n\nAcceptance widened after the approval.\n")
    sealed = manna(["handoff", "seal", item4], cwd=project, env=worker4)
    require(sealed.returncode == 0, f"reseal failed: {sealed.stderr or sealed.stdout}")
    require(row(item4)["handoff_digest"] != before_digest, "the digest moved")
    revised = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == scoped["id"])
    require(revised["delivery"]["stale"]["reason"] == "work-order revised" and "does not extend" in revised["delivery"]["stale"]["detail"], f"revision is visible: {revised['delivery']}")
    reminder = [i for i in coord_json(["interrupts"], cwd=project, env=worker4)["interrupts"] if i.get("drop_id") == scoped["id"]]
    require(reminder and "STALE: work-order revised" in reminder[0]["summary"], f"the worker is told the approval predates the revision: {reminder}")
    require(reminder[0]["stale"]["reason"] == "work-order revised", "structured staleness on the interrupt")
    readdressed = coord_json(["drop", "add", ".dev/fourth.md", "--for-item", item4, "--allows", "local build", "--excludes", "deploying", "--authorized-by", "Erik, in session"], cwd=project, env=lead)["drop"]
    require(readdressed["revision"] == scoped["revision"] + 1 and any(h["event"] == "readdressed" for h in readdressed["history"]), f"an explicit re-add re-pins and journals it: {readdressed['history']}")
    require(readdressed["delivery"]["stale"] is None and readdressed["for_agent_id"] == worker4_id, "re-pinned against the current work order")

    # 9. A closed or unclaimed item has no worker to address.
    require(manna(["done", item4], cwd=project, env=worker4).returncode == 0, "owner closes")
    bad = coord(["drop", "add", ".dev/late.md", "--for-item", item4, "--json"], cwd=project, env=lead)
    require(bad.returncode == 2 and "is done" in bad.stdout, f"a done item refuses: {bad.stdout}")
    item5 = create_item("Unclaimed lane")
    bad = coord(["drop", "add", ".dev/nobody.md", "--for-item", item5, "--json"], cwd=project, env=lead)
    require(bad.returncode == 2 and "no claimant" in bad.stdout, f"an unclaimed item refuses: {bad.stdout}")
    require(coord_json(["worker", item5], cwd=project, env=lead)["recipient_state"] == "unassigned", "lookup says unassigned")

    # Readable text paths.
    text = coord(["worker", item], cwd=project, env=lead)
    require(text.returncode == 0 and replacement_id in text.stdout and "obligations:" in text.stdout, f"worker text: {text.stdout}")
    listing = coord(["drops"], cwd=project, env=lead)
    require(f"item:{item} -> {replacement_id}" in listing.stdout and "stage" in listing.stdout, f"drops text names the resolved session: {listing.stdout}")


def assignment_fixture(tmp_path: Path, env_base: dict[str, str], name: str):
    project = make_project(tmp_path, name)
    subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "init"], cwd=project, check=True)
    base = clean_env(env_base)
    base.update(AGENT_DO_HOOK_AI="off", AGENT_DO_TELEMETRY_SUPPRESS="1")
    lead = dict(base, CLAUDE_SESSION_ID="correction-lead", AGENT_DO_COORD_SESSION="correction-lead")
    worker = dict(base, CLAUDE_SESSION_ID="correction-worker", AGENT_DO_COORD_SESSION="correction-worker")
    require(manna(["init"], cwd=project, env=lead).returncode == 0, "init fixture")
    result = manna(["create", name, "fixture"], cwd=project, env=lead)
    item = re.search(r"^  id: (mn-[0-9a-f]{6})$", result.stdout, re.MULTILINE).group(1)
    require(manna(["claim", item], cwd=project, env=worker).returncode == 0, "claim fixture")
    return project, lead, worker, item


def test_assignment_ambiguity(tmp_path: Path, env_base: dict[str, str]) -> None:
    project, lead, worker, item = assignment_fixture(tmp_path, env_base, "ambiguity-regression")
    coord_json(["touch"], cwd=project, env=worker)
    args = ["drop", "add", "approval.md", "--for-item", item, "--allows", "local test", "--excludes", "deployment", "--authorized-by", "fixture", "--key", "approval-key"]
    unique = coord_json(args, cwd=project, env=lead)["drop"]
    coord_json(["drop", "ack", unique["id"]], cwd=project, env=worker)
    twin = dict(worker, AGENT_DO_COORD_SESSION="different-anchor")
    coord_json(["touch"], cwd=project, env=twin)
    # Mapping becomes ambiguous after recording and acknowledgment.
    viewed = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == unique["id"])
    require(viewed["delivery"]["recipient"]["state"] == "ambiguous", "current ambiguity must supersede a stored destination")
    require(viewed["delivery"]["acknowledged"] is None, "old ack cannot satisfy an ambiguous mapping")
    fresh = coord_json([*args[:2], "second.md", *args[3:]], cwd=project, env=lead)["drop"]
    for candidate in (worker, twin):
        coord_json(["need", "add", "approval-key", "--why", "matching key must not bypass assignment"], cwd=project, env=candidate)
        notices = coord_json(["interrupts"], cwd=project, env=candidate)["interrupts"]
        require(not any(n.get("drop_id") in {unique["id"], fresh["id"]} for n in notices), "need key cannot bypass ambiguous destination")
        ids = {d["id"] for d in coord_json(["drops", "--for-me"], cwd=project, env=candidate)["drops"]}
        require(not {unique["id"], fresh["id"]} & ids, "ambiguous candidates must not receive approvals")
        for drop in (unique, fresh):
            require(coord(["drop", "ack", drop["id"]], cwd=project, env=candidate).returncode == 2, "ambiguous ack refused")
            require(coord(["drop", "resolve", drop["id"], "--reason", "done"], cwd=project, env=candidate).returncode == 2, "ambiguous completion refused")
        hook = router_hook(project, candidate, candidate["AGENT_DO_COORD_SESSION"])
        require(fresh["id"] not in hook and unique["id"] not in hook, "hook cannot deliver ambiguous approval")
    # Removing ambiguity restores exact routing, without discarding history.
    coord_json(["stop"], cwd=project, env=twin)
    touched = coord_json(["touch"], cwd=project, env=worker)
    require(fresh["id"] in {d["id"] for d in touched["delivered"]}, "unique worker receives pending drop")
    coord_json(["drop", "ack", fresh["id"]], cwd=project, env=worker)


def test_assignment_turnover(tmp_path: Path, env_base: dict[str, str]) -> None:
    project, lead, worker, item = assignment_fixture(tmp_path, env_base, "turnover-regression")
    # Record before the worker registers: stale pending drops must not ring later.
    args = ["drop", "add", "approval.md", "--for-item", item, "--allows", "local test", "--excludes", "deployment", "--authorized-by", "fixture"]
    old = coord_json(args, cwd=project, env=lead)["drop"]
    require(manna(["abandon", item], cwd=project, env=worker).returncode == 0, "abandon")
    require(manna(["claim", item], cwd=project, env=worker).returncode == 0, "same worker reclaims")
    touched = coord_json(["touch"], cwd=project, env=worker)
    require(not touched["delivered"], "new claim must not deliver an old pending approval")
    observed = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == old["id"])
    require(observed["delivery"]["stale"]["reason"] == "claim changed", "same proof is not the same claim")
    require(coord(["drop", "ack", old["id"]], cwd=project, env=worker).returncode == 2, "old claim ack refused")
    require(coord(["drop", "resolve", old["id"], "--reason", "done"], cwd=project, env=worker).returncode == 2, "old claim completion refused")

    # The guidance matches the enforcement (mn-e6e1a8). For the recipient a
    # stale approval is a notice, never an obligation the router nags about,
    # and its text names no command coord would refuse.
    def stale_notice(env: dict[str, str]) -> dict:
        found = [i for i in coord_json(["interrupts"], cwd=project, env=env)["interrupts"] if i.get("drop_id") == old["id"] and not i.get("awaiting")]
        require(len(found) == 1, f"the recipient sees the stale approval once: {found}")
        return found[0]

    notice = stale_notice(worker)
    require(notice["kind"] == "notice" and notice["severity"] == "info" and notice["stale"]["reason"] == "claim changed", f"a stale approval is an info notice: {notice}")
    require("STALE: claim changed" in notice["summary"] and "void for you" in notice["summary"] and f"agent-do coord worker {item}" in notice["summary"], f"the notice says what it is and how to re-check: {notice['summary']}")
    require("drop ack" not in notice["summary"] and "drop resolve" not in notice["summary"], f"stale guidance must name no refused command: {notice['summary']}")
    hook = router_hook(project, worker, worker["CLAUDE_SESSION_ID"])
    require(old["id"] not in hook, f"a stale approval must not reach the hook as an obligation: {hook}")

    # The owner's side names the two ways out, and both commands run as the owner.
    owner_view = next(i for i in coord_json(["interrupts"], cwd=project, env=lead)["interrupts"] if i.get("awaiting") and i.get("drop_id") == old["id"])
    require(owner_view["summary"].startswith("Stale approval") and owner_view["stale"]["reason"] == "claim changed", f"the owner is told it is stale: {owner_view['summary']}")
    require(f"retire: agent-do coord drop resolve {old['id']} --reason <text>" in owner_view["summary"], f"the owner's remedy names retirement: {owner_view['summary']}")
    readdress = re.search(r"readdress: (agent-do coord drop add .+?); re-check:", owner_view["summary"]).group(1)
    parsed = shlex.split(readdress)
    require(parsed[:3] == ["agent-do", "coord", "drop"], f"readdress is a coord command: {readdress}")
    elsewhere = project / "sub"
    elsewhere.mkdir()
    renewed = coord_json(parsed[2:], cwd=elsewhere, env=lead)["drop"]
    require(renewed["id"] == old["id"] and renewed["revision"] == old["revision"] + 1 and renewed["delivery"]["stale"] is None, f"the named readdress re-pins the same drop from another cwd: {renewed}")
    require(renewed["approval"]["allows"] == ["local test"] and renewed["approval"]["excludes"] == ["deployment"] and renewed["approval"]["authorized_by"] == "fixture", f"readdress keeps the recorded scope: {renewed['approval']}")
    # Fresh again: an obligation whose named remedy is accepted.
    hook = router_hook(project, worker, worker["CLAUDE_SESSION_ID"])
    require(f"drop ack {old['id']}" in hook, f"a fresh approval is an obligation again: {hook}")
    require(coord(["drop", "ack", old["id"]], cwd=project, env=worker).returncode == 0, "the named ack is accepted")
    # Probe P1 of the mn-5cdd6e review: acknowledged, then the same worker abandons and reclaims.
    require(manna(["abandon", item], cwd=project, env=worker).returncode == 0, "abandon again")
    require(manna(["claim", item], cwd=project, env=worker).returncode == 0, "reclaim again")
    notice = stale_notice(worker)
    require(notice["kind"] == "notice" and notice["new"] is False and notice["stale"]["reason"] == "claim changed", f"an acknowledged approval gone stale is a quiet notice: {notice}")
    require("drop resolve" not in notice["summary"] and "drop ack" not in notice["summary"], f"no refused command after an ack either: {notice['summary']}")
    require(coord(["drop", "resolve", old["id"], "--reason", "done"], cwd=project, env=worker).returncode == 2, "the recipient is still refused")
    # Recorded managed metadata is an isolated fixture, not a live board edit.
    # Turnover and malformed/unknown observations must fail closed even while
    # the board claim and work-order digest stay identical.
    managed = project / ".manna/managed.json"
    metadata = {"version": 1, "items": {item: {"id": item, "attempt": 1}}}
    managed.write_text(json.dumps(metadata))
    managed_drop = coord_json(args, cwd=project, env=lead)["drop"]
    require(managed_drop["for_item"]["attempt"] == 1, "managed generation pinned")
    metadata["items"][item]["attempt"] = 2
    managed.write_text(json.dumps(metadata))
    observed = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == old["id"])
    require(observed["delivery"]["stale"]["reason"] == "attempt changed", "managed attempt must be revalidated")
    require(coord(["drop", "ack", old["id"]], cwd=project, env=worker).returncode == 2, "old managed attempt refused")
    managed.write_text("{broken")
    require(coord([*args, "--json"], cwd=project, env=lead).returncode == 2, "unknown attempt must refuse new approval")
    require(coord(["drop", "ack", old["id"]], cwd=project, env=worker).returncode == 2, "unknown attempt must refuse acknowledgment")
    # Unverified is stale too: the recipient's notice still names no refused
    # command, and the owner's named retirement is accepted and clears both sides.
    notice = stale_notice(worker)
    require(notice["kind"] == "notice" and notice["stale"]["reason"] == "unverified", f"unverified metadata is a notice for the recipient: {notice}")
    require("drop ack" not in notice["summary"] and "drop resolve" not in notice["summary"], f"unverified guidance must name no refused command: {notice['summary']}")
    owner_view = next(i for i in coord_json(["interrupts"], cwd=project, env=lead)["interrupts"] if i.get("awaiting") and i.get("drop_id") == old["id"])
    retire = re.search(r"retire: (agent-do coord drop resolve \S+ --reason) <text>", owner_view["summary"]).group(1)
    require(coord([*shlex.split(retire)[2:], "obsolete after the reclaim"], cwd=project, env=lead).returncode == 0, "the owner's named retirement is accepted")
    for env in (worker, lead):
        require(not [i for i in coord_json(["interrupts"], cwd=project, env=env)["interrupts"] if i.get("drop_id") == old["id"]], "retired: the stale drop leaves both sides")


def wake_fixture(tmp_path: Path, env_base: dict[str, str], name: str):
    """A throwaway board with a claimed item and a bound worker; hosts anchor to the live test runner."""
    project = make_project(tmp_path, name)
    subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "init"], cwd=project, check=True)
    base = clean_env(env_base)
    base.update(AGENT_DO_HOOK_AI="off", AGENT_DO_TELEMETRY_SUPPRESS="1")

    def session(sid: str) -> dict[str, str]:
        return dict(base, CLAUDE_SESSION_ID=sid, AGENT_DO_COORD_SESSION=sid)

    def host(hid: str, pid: int | None = None) -> dict[str, str]:
        anchor = pid if pid is not None else os.getpid()
        return dict(base, AGENT_DO_COORD_SESSION=hid, AGENT_DO_COORD_PID=str(anchor), AGENT_DO_COORD_PID_START=lstart(anchor))

    lead = session("wake-lead-0001")
    worker = session("wake-worker-0001")
    require(manna(["init"], cwd=project, env=lead).returncode == 0, "init fixture")

    def create_item(title: str) -> str:
        created = manna(["create", title, "fixture"], cwd=project, env=lead)
        require(created.returncode == 0, f"manna create failed: {created.stderr or created.stdout}")
        return re.search(r"^  id: (mn-[0-9a-f]{6})$", created.stdout, re.MULTILINE).group(1)

    item = create_item("Wake lane")
    require(manna(["claim", item], cwd=project, env=worker).returncode == 0, "claim fixture")
    worker_id = coord_json(["touch"], cwd=project, env=worker)["agent_id"]
    (project / ".dev").mkdir(exist_ok=True)
    return project, base, lead, worker, worker_id, item, session, host, create_item


def wake_of(payload: dict, drop_id: str) -> dict | None:
    for bucket in ("demands", "held"):
        for entry in payload[bucket]:
            if entry["drop"]["id"] == drop_id:
                return dict(entry, bucket=bucket)
    return None


def test_wake_contract(tmp_path: Path, env_base: dict[str, str]) -> None:
    """The host-driven wake contract (coord-wake/1) through the real CLI and hooks, in a throwaway board.

    Standalone use with no host, two competing consumers, duplicate and replayed
    receipts, crash and restart in each of the three windows (before dispatch,
    after dispatch-started but before sending, after sending but before the
    receipt), an unknown transport outcome, reassignment after enqueue, a
    changed revision, unavailable and ambiguous recipients, acknowledged-action
    suppression, a fresh demand on a new revision, revalidation at the dispatch
    boundary, and the invariant that a recorded, dispatched or submitted
    notification is never an acknowledgment. No live harness session is launched.
    """
    project, base, lead, worker, worker_id, item, session, host, create_item = wake_fixture(tmp_path, env_base, "wake-contract")
    row = manna_json(["show", item], cwd=project, env=lead)["issue"]
    approval_args = [
        "drop", "add", ".dev/approval.md", "--for-item", item,
        "--allows", "write the migration file", "--excludes", "deploying it", "--authorized-by", "Erik, in session",
        "--note", "migration approval",
    ]

    # --- A. Standalone, no host anywhere: the ledger, the bell and the hooks are unchanged. ---
    approval = coord_json(approval_args, cwd=project, env=lead)["drop"]
    info = coord_json(["drop", "add", ".dev/fyi.md", "--for-item", item, "--note", "fyi"], cwd=project, env=lead)["drop"]
    broadcast = coord_json(["drop", "add", ".dev/all.md", "--for", "any", "--action", "--note", "everyone"], cwd=project, env=lead)["drop"]
    require(approval["delivery"]["stage"] == "bell queued" and approval["delivery"]["notification"]["state"] == "wanted", f"a fresh action drop: {approval['delivery']}")
    listing = coord_json(["drops", "--wake"], cwd=project, env=lead)
    require(listing["contract"] == "coord-wake/1" and "agent-do coord interrupts" in listing["instruction"], f"contract header: {listing}")
    require([d["drop"]["id"] for d in listing["demands"]] == [approval["id"]], f"only the action drop with an exact live recipient is a demand: {listing['demands']}")
    demand = listing["demands"][0]
    require(demand["actionable"] and demand["wake_wanted"] and demand["notification"]["state"] == "wanted", f"wanted: {demand}")
    require(demand["addressing"] == "item" and demand["demand_id"].startswith(f"{approval['id']}:r1:"), f"demand identity: {demand['demand_id']}")
    require(demand["assignment"]["claim_proof"] == row["claim_token_hash"] and demand["assignment"]["claimed_at"] == row["claimed_at"], f"assignment pinned: {demand['assignment']}")
    require(demand["assignment"]["work_order"]["digest"] == row["handoff_digest"] and demand["assignment"]["board"] == str((project / ".manna").resolve()), f"work order and board: {demand['assignment']}")
    require(demand["recipient"]["agent_id"] == worker_id and demand["recipient"]["session"]["harness"]["session"] == "wake-worker-0001", f"recipient harness facts: {demand['recipient']}")
    require(demand["recipient"]["session"]["bound"]["proof"] == row["claim_token_hash"], "the recipient's binding is shown")
    require(demand["stage"] == "bell queued" and demand["acknowledged"] is None and demand["stale"] is None, f"stage rides along: {demand}")
    held = wake_of(listing, broadcast["id"])
    require(held and held["bucket"] == "held" and held["reason"].startswith("broadcast"), f"a broadcast action is held, never a wake: {held}")
    require(wake_of(listing, info["id"]) is None, "an informational drop is never listed as a demand")
    require(listing["counts"] == {"demands": 1, "wanted": 1, "held": 1}, f"counts: {listing['counts']}")
    # Ordinary hooks still work for the worker; nothing waits on a host.
    hook = router_hook(project, base, "wake-worker-0001")
    require(approval["id"] in hook and "drop ack" in hook, f"the worker's hook carries the approval without any host: {hook}")
    bell = doorbell_hook(project, worker, "wake-worker-0001")
    require(json.loads(bell.stdout)["hookSpecificOutput"]["additionalContext"] == "The ledger has entries concerning you; read coord.", f"doorbell: {bell}")
    mine = [d for d in coord_json(["drops", "--for-me"], cwd=project, env=worker)["drops"] if d["id"] == approval["id"]]
    require(mine and mine[0]["delivery"]["notification"]["state"] == "wanted", "the recipient's own view carries the notification state")
    text = coord(["drops", "--wake"], cwd=project, env=lead)
    require(text.returncode == 0 and "wake demands: 1 (wanted 1)" in text.stdout and approval["id"] in text.stdout and "held:" in text.stdout, f"text listing: {text.stdout}")

    # --- B. The recipient cannot wake itself. ---
    bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=worker)
    require(bad.returncode == 2 and "recipient" in json.loads(bad.stdout)["error"] and "drop ack" in json.loads(bad.stdout)["error"], f"recipient refused: {bad.stdout}")

    # --- C. Two competing consumers: one live holder per demand; a repeat is the same request. ---
    host_a = host("holy-host-a")
    host_b = host("holy-host-b")
    coord_json(["role", "set", "overseer", "--territory", "."], cwd=project, env=host_a)
    coord_json(["role", "set", "overseer", "--territory", "."], cwd=project, env=host_b)
    a_id = coord_json(["whoami"], cwd=project, env=host_a)["agent_id"]
    b_id = coord_json(["whoami"], cwd=project, env=host_b)["agent_id"]
    requested = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_a)
    request = requested["request"]
    require(requested["contract"] == "coord-wake/1" and requested["change"] == "requested" and requested["duplicate"] is False, f"request receipt: {requested}")
    require(request["id"].startswith("wrq-") and request["consumer"] == a_id and request["recipient"] == worker_id and request["revision"] == 1, f"request: {request}")
    require(request["demand_id"] == demand["demand_id"] and request["outcome"] is None and request["waiting"] is None, f"request binds the demand: {request}")
    require(requested["demand"]["notification"]["state"] == "requested" and requested["demand"]["notification"]["request"]["id"] == request["id"], f"state after request: {requested['demand']['notification']}")
    require(requested["instruction"] == listing["instruction"], "the fixed instruction travels with the request")
    require(requested["demand"]["recipient"]["session"]["harness"]["pid"] is not None, "the recipient's harness facts come with the request")
    contended = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=host_b)
    require(contended.returncode == 2, "a second live consumer is refused")
    payload = json.loads(contended.stdout)
    require("held by" in payload["error"] and a_id in payload["error"] and payload["held_by"]["id"] == request["id"], f"refusal names the holder: {payload}")
    again = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_a)
    require(again["duplicate"] is True and again["change"] == "unchanged" and again["request"]["id"] == request["id"], f"same consumer, same request: {again}")
    seen_by_b = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_b), approval["id"])
    require(seen_by_b["bucket"] == "demands" and seen_by_b["wake_wanted"] is False and seen_by_b["notification"]["request"]["consumer"] == a_id, f"B sees who holds it: {seen_by_b['notification']}")
    awaiting = [i for i in coord_json(["interrupts"], cwd=project, env=lead)["interrupts"] if i.get("awaiting") and i.get("drop_id") == approval["id"]]
    require(awaiting and "wake requested" in awaiting[0]["summary"] and "not an ack" in awaiting[0]["summary"], f"the owner sees the transport state beside the stage: {awaiting}")
    require(json.loads((Path(coord_json(["whoami"], cwd=project, env=lead)["coord_root"]) / "drops.json").read_text())["drops"][0]["acks"] == {}, "a request writes no acknowledgment")

    # --- D. Pending readiness: the holder says why it waits; a replay changes nothing. ---
    waiting = coord_json(["drop", "wake", approval["id"], "--request", request["id"], "--waiting", "session busy: tool call in flight"], cwd=project, env=host_a)
    require(waiting["change"] == "recorded" and waiting["demand"]["notification"]["state"] == "pending readiness", f"waiting: {waiting['demand']['notification']}")
    require(waiting["request"]["waiting"]["reason"].startswith("session busy") and waiting["request"]["history"][-1]["event"] == "waiting", f"waiting recorded: {waiting['request']}")
    replay = coord_json(["drop", "wake", approval["id"], "--request", request["id"], "--waiting", "session busy: tool call in flight"], cwd=project, env=host_a)
    require(replay["duplicate"] is True and replay["change"] == "unchanged" and len(replay["request"]["history"]) == len(waiting["request"]["history"]), f"replayed waiting is unchanged: {replay}")
    bad = coord(["drop", "wake", approval["id"], "--request", request["id"], "--waiting", "x", "--outcome", "submitted", "--evidence", "y", "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "exactly one" in json.loads(bad.stdout)["error"], "waiting and outcome are exclusive")
    bad = coord(["drop", "wake", approval["id"], "--request", request["id"], "--outcome", "submitted", "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "--evidence" in json.loads(bad.stdout)["error"], "an outcome needs its evidence")
    bad = coord(["drop", "wake", approval["id"], "--outcome", "submitted", "--evidence", "y", "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "--request" in json.loads(bad.stdout)["error"], "an outcome names its request")
    bad = coord(["drop", "wake", approval["id"], "--request", request["id"], "--outcome", "submitted", "--evidence", "y", "--json"], cwd=project, env=host_b)
    require(bad.returncode == 2 and "held by" in json.loads(bad.stdout)["error"], "another live consumer cannot record the holder's outcome")

    # --- E. Submitted is a transport fact and never an acknowledgment. ---
    submitted = coord_json(["drop", "wake", approval["id"], "--request", request["id"], "--outcome", "submitted", "--evidence", "tmux pane %1, server epoch 3, composer empty"], cwd=project, env=host_a)
    require(submitted["change"] == "recorded" and submitted["request"]["outcome"]["state"] == "submitted", f"submitted: {submitted['request']}")
    require(submitted["delivery_stage"] == "bell queued" and submitted["demand"]["acknowledged"] is None, f"submission never moves the delivery stage: {submitted['delivery_stage']} {submitted['demand']['acknowledged']}")
    require(submitted["demand"]["notification"]["state"] == "submitted" and submitted["demand"]["actionable"] is True, f"state: {submitted['demand']['notification']}")
    owner_view = next(d for d in coord_json(["drops"], cwd=project, env=lead)["drops"] if d["id"] == approval["id"])
    require(owner_view["delivery"]["stage"] == "bell queued" and owner_view["delivery"]["acknowledged"] is None and owner_view["delivery"]["notification"]["state"] == "submitted", f"owner's view: {owner_view['delivery']}")
    require(owner_view["acks"] == {}, "no ack was written by the host")
    hook = router_hook(project, base, "wake-worker-0001")
    require(approval["id"] in hook and "drop ack" in hook, f"the worker still owes the acknowledgment: {hook}")
    lookup = coord_json(["worker", item], cwd=project, env=lead)["obligations"]
    require(lookup[0]["stage"] == "bell queued" and lookup[0]["delivery"]["notification"]["state"] == "submitted", f"worker lookup shows both facts: {lookup}")
    replay = coord_json(["drop", "wake", approval["id"], "--request", request["id"], "--outcome", "submitted", "--evidence", "replayed after reconnect"], cwd=project, env=host_a)
    require(replay["duplicate"] is True and replay["change"] == "unchanged" and replay["request"]["outcome"]["evidence"].startswith("tmux pane"), f"a replayed receipt changes nothing: {replay['request']['outcome']}")
    require(len(replay["request"]["history"]) == len(submitted["request"]["history"]), "no history grows on a replay")
    blocked = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=host_b)
    require(blocked.returncode == 2 and "--after" in json.loads(blocked.stdout)["error"] and json.loads(blocked.stdout)["submitted"]["id"] == request["id"], f"after a submission a new request needs --after with evidence: {blocked.stdout}")
    bad = coord(["drop", "wake", approval["id"], "--after", request["id"], "--json"], cwd=project, env=host_b)
    require(bad.returncode == 2, "--after without evidence is refused")
    second = coord_json(["drop", "wake", approval["id"], "--after", request["id"], "--evidence", "no ack after the session went idle again"], cwd=project, env=host_b)
    require(second["change"] == "requested" and second["request"]["after"] == request["id"] and second["request"]["consumer"] == b_id, f"an explicit further wake: {second['request']}")
    frozen = coord(["drop", "wake", approval["id"], "--request", request["id"], "--outcome", "failed", "--evidence", "late", "--json"], cwd=project, env=host_a)
    require(frozen.returncode == 2 and "superseded" in json.loads(frozen.stdout)["error"], "an earlier request is frozen once a later one exists")

    # --- F. Acknowledged action suppression: the recipient's ack ends the demand, not any receipt. ---
    acked = coord_json(["drop", "ack", approval["id"]], cwd=project, env=worker)["drop"]
    require(acked["delivery"]["stage"] == "acknowledged" and acked["delivery"]["acknowledged"]["by"] == worker_id, "only the recipient's ack reaches the acknowledged stage")
    listing = coord_json(["drops", "--wake"], cwd=project, env=host_b)
    entry = wake_of(listing, approval["id"])
    require(entry["bucket"] == "held" and entry["reason"].startswith("acknowledged by") and entry["actionable"] is False, f"acknowledged work is held: {entry['reason']}")
    late = coord_json(["drop", "wake", approval["id"], "--request", second["request"]["id"], "--outcome", "submitted", "--evidence", "pane %1 epoch 3"], cwd=project, env=host_b)
    require(late["change"] == "recorded" and late["demand_actionable"] is False and "acknowledged" in late["demand"]["reason"], f"a late receipt is kept as a fact and says the demand is over: {late['demand_actionable']} {late['demand']['reason']}")
    bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "acknowledged" in json.loads(bad.stdout)["error"], "no wake for an acknowledged obligation")
    require(acked["status"] == "open", "acknowledged is not resolved; the obligation stands")

    # --- G. A new revision is a new demand: fresh attention, history kept. ---
    revised = coord_json([*approval_args[:-1], "migration approval, scope clarified"], cwd=project, env=lead)["drop"]
    require(revised["revision"] == 2 and revised["delivery"]["notification"]["state"] == "wanted", f"revision 2 wants attention again: {revised['delivery']['notification']}")
    listing = coord_json(["drops", "--wake"], cwd=project, env=host_a)
    entry = wake_of(listing, approval["id"])
    require(entry["bucket"] == "demands" and entry["wake_wanted"] and ":r2:" in entry["demand_id"], f"r2 is a fresh demand: {entry['demand_id']}")
    record = next(d for d in coord_json(["drops", "--all"], cwd=project, env=lead)["drops"] if d["id"] == approval["id"])
    require(len(record["wake"]) == 1 and len(next(iter(record["wake"].values()))["requests"]) == 2, f"r1 receipts are retained: {list(record['wake'])}")
    history = coord_json(["drop", "history", approval["id"]], cwd=project, env=lead)
    kinds = [e["kind"] for e in history["events"]]
    require("wake_request" in kinds and "wake_outcome" in kinds and "wake_waiting" in kinds, f"the journal carries the receipts: {kinds}")

    # --- H. Unknown outcome: no blind resubmission by anyone until it is established. ---
    r2 = coord_json(["drop", "wake", approval["id"], "--revision", "2"], cwd=project, env=host_a)["request"]
    unknown = coord_json(["drop", "wake", approval["id"], "--request", r2["id"], "--outcome", "unknown", "--evidence", "reconnect lost the reply"], cwd=project, env=host_a)
    require(unknown["demand"]["notification"]["state"] == "unknown" and unknown["request"]["outcome"]["state"] == "unknown", f"unknown is explicit: {unknown['request']['outcome']}")
    for env in (host_b, host_a):
        bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=env)
        payload = json.loads(bad.stdout)
        require(bad.returncode == 2 and "unknown" in payload["error"] and payload["outstanding"]["id"] == r2["id"], f"unknown blocks every new request: {payload}")
    bad = coord(["drop", "wake", approval["id"], "--revision", "1", "--json"], cwd=project, env=host_b)
    require(bad.returncode == 2, "a stale --revision is refused")
    established = coord_json(["drop", "wake", approval["id"], "--request", r2["id"], "--outcome", "failed", "--evidence", "pane scrollback shows nothing was submitted"], cwd=project, env=host_a)
    require(established["change"] == "corrected" and established["request"]["outcome"]["corrects"]["state"] == "unknown", f"a correction keeps the earlier outcome: {established['request']['outcome']}")
    require(established["demand"]["notification"]["state"] == "wanted" and established["demand"]["notification"]["attempts"] == 1, f"failed reopens the demand: {established['demand']['notification']}")
    b_holds = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_b)["request"]
    require(b_holds["consumer"] == b_id, "once established, another consumer may proceed")
    released = coord_json(["drop", "wake", approval["id"], "--request", b_holds["id"], "--outcome", "released", "--evidence", "this host does not own that pane"], cwd=project, env=host_b)
    require(released["demand"]["notification"]["state"] == "wanted" and released["demand"]["notification"]["attempts"] == 1, "released steps back without counting an attempt")

    # --- I. Crash before dispatch: presence is the lease. A dead holder that never entered dispatch holds only a
    # reservation, which lapses and is superseded; a dead holder's recorded unknown still blocks until a live consumer
    # establishes it; a restart is the same consumer. (Crashes after dispatch-started are N and O below.) ---
    proc = subprocess.Popen(["sleep", "300"])
    try:
        host_c = host("holy-host-c", pid=proc.pid)
        c_id = coord_json(["whoami"], cwd=project, env=host_c)["agent_id"]
        c_request = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_c)["request"]
        bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=host_a)
        require(bad.returncode == 2 and c_id in json.loads(bad.stdout)["error"], "a live holder is honored")
    finally:
        proc.kill()
        proc.wait()
    lapsed_view = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_a), approval["id"])
    require(lapsed_view["notification"]["state"] == "wanted" and lapsed_view["notification"]["lapsed"]["request"] == c_request["id"], f"a dead holder lapses: {lapsed_view['notification']}")
    require(lapsed_view["notification"]["lapsed"]["consumer_presence"] == "dead", f"the lapse names the verified presence: {lapsed_view['notification']['lapsed']}")
    require(lapsed_view["notification"]["lapsed"]["reclaimable"] is True and c_request["dispatch"] is None, f"a reservation that never entered dispatch is reclaimable: {lapsed_view['notification']['lapsed']}")
    require(lapsed_view["wake_wanted"] is True and lapsed_view["notification"]["unknown"] is None, "a lapsed reservation wants a wake again; nothing is unknown about it")
    superseding = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_a)
    require(superseding["change"] == "superseded" and superseding["supersedes"]["request"] == c_request["id"] and superseding["supersedes"]["consumer"] == c_id, f"supersession is explicit: {superseding['supersedes']}")
    restarted_c = host("holy-host-c")
    bad = coord(["drop", "wake", approval["id"], "--request", c_request["id"], "--outcome", "submitted", "--evidence", "late", "--json"], cwd=project, env=restarted_c)
    require(bad.returncode == 2 and "superseded" in json.loads(bad.stdout)["error"], "the lapsed request is frozen for the restarted consumer")
    bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=restarted_c)
    require(bad.returncode == 2 and a_id in json.loads(bad.stdout)["error"], "the restarted consumer sees the current holder")
    record = next(d for d in coord_json(["drops", "--all"], cwd=project, env=lead)["drops"] if d["id"] == approval["id"])
    r2_requests = next(bucket for key, bucket in record["wake"].items() if ":r2:" in key)["requests"]
    lapsed_record = next(r for r in r2_requests if r["id"] == c_request["id"])
    require(lapsed_record["lapsed"]["superseded_by"] == superseding["request"]["id"] and lapsed_record["history"][-1]["event"] == "lapsed", f"the lapse is journaled on the record: {lapsed_record}")
    coord_json(["drop", "wake", approval["id"], "--request", superseding["request"]["id"], "--outcome", "released", "--evidence", "handing the pane to another host"], cwd=project, env=host_a)
    proc = subprocess.Popen(["sleep", "300"])
    try:
        host_d = host("holy-host-d", pid=proc.pid)
        d_request = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_d)["request"]
        coord_json(["drop", "wake", approval["id"], "--request", d_request["id"], "--outcome", "unknown", "--evidence", "host link dropped mid-submit"], cwd=project, env=host_d)
    finally:
        proc.kill()
        proc.wait()
    view = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_a), approval["id"])
    require(view["notification"]["state"] == "unknown" and view["notification"]["request"]["consumer_presence"] == "dead", f"a holder's death does not release its unknown outcome: {view['notification']}")
    bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and json.loads(bad.stdout)["outstanding"]["id"] == d_request["id"], "an unknown outcome blocks even when its holder is gone")
    settled = coord_json(["drop", "wake", approval["id"], "--request", d_request["id"], "--outcome", "failed", "--evidence", "pane shows no submission; the host died before sending"], cwd=project, env=host_a)
    require(settled["change"] == "corrected" and settled["holder_presence"] == "dead" and settled["request"]["outcome"]["by"] == a_id, f"a live consumer establishes a dead holder's unknown: {settled['request']['outcome']}")
    require(settled["demand"]["notification"]["state"] == "wanted", "established as failed, the demand is open again")
    taken = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_a)
    require(taken["change"] == "requested" and taken["request"]["consumer"] == a_id, f"the live consumer proceeds: {taken['change']}")

    # --- J. A changed revision while a request is held: the receipt stays against the old demand; the new one wants fresh attention. ---
    third = coord_json([*approval_args[:-1], "migration approval, third wording"], cwd=project, env=lead)["drop"]
    require(third["revision"] == 3 and third["delivery"]["notification"]["state"] == "wanted", f"r3 is a fresh demand: {third['delivery']['notification']}")
    moved = coord_json(["drop", "wake", approval["id"], "--request", taken["request"]["id"], "--outcome", "submitted", "--evidence", "pane %1 epoch 4"], cwd=project, env=host_a)
    require(moved["change"] == "recorded" and moved["demand_moved"] is not None, f"a receipt on a superseded revision is kept and reported moved: {moved['demand_moved']}")
    require(moved["demand_moved"]["from"] == taken["request"]["demand_id"] and ":r3:" in moved["demand_moved"]["to"], f"moved from r2 to r3: {moved['demand_moved']}")
    require(moved["demand"]["notification"]["state"] == "wanted" and moved["demand"]["actionable"] is True, f"r3 is untouched by the r2 receipt: {moved['demand']['notification']}")
    r3_request = coord_json(["drop", "wake", approval["id"]], cwd=project, env=host_a)["request"]
    require(":r3:" in r3_request["demand_id"] and r3_request["revision"] == 3, f"the new request binds r3: {r3_request}")

    # --- N. Crash after dispatch-started, before sending: a missing receipt proves nothing. The dispatch mark is the
    # durable fence, so the dead holder's request reads unknown, is never reclaimed, and no consumer sends until a live
    # one establishes the outcome on that same request with transport evidence. ---
    lane = coord_json(["drop", "add", ".dev/dispatch.md", "--for-item", item, "--action", "--note", "dispatch lane"], cwd=project, env=lead)["drop"]
    proc = subprocess.Popen(["sleep", "300"])
    try:
        host_e = host("holy-host-e", pid=proc.pid)
        e_id = coord_json(["whoami"], cwd=project, env=host_e)["agent_id"]
        e_request = coord_json(["drop", "wake", lane["id"]], cwd=project, env=host_e)["request"]
        require(e_request["dispatch"] is None, f"a fresh request is a reservation: {e_request}")
        bad = coord(["drop", "wake", lane["id"], "--request", e_request["id"], "--dispatching", "  ", "--json"], cwd=project, env=host_e)
        require(bad.returncode == 2 and "evidence" in json.loads(bad.stdout)["error"], "dispatch needs the evidence it re-checked")
        bad = coord(["drop", "wake", lane["id"], "--request", e_request["id"], "--dispatching", "pane %2", "--json"], cwd=project, env=host_a)
        require(bad.returncode == 2 and "holder's own act" in json.loads(bad.stdout)["error"], "only the holder enters dispatch")
        bad = coord(["drop", "wake", lane["id"], "--dispatching", "pane %2", "--json"], cwd=project, env=host_e)
        require(bad.returncode == 2 and "--request" in json.loads(bad.stdout)["error"], "dispatch names its request")
        entered = coord_json(["drop", "wake", lane["id"], "--request", e_request["id"], "--dispatching", "tmux pane %2, server epoch 7, worker pid alive, composer empty"], cwd=project, env=host_e)
        require(entered["change"] == "recorded" and entered["phase"] == "dispatch-started" and entered["request"]["dispatch"]["evidence"].startswith("tmux pane %2"), f"dispatch-started is recorded: {entered['request']}")
        require(entered["demand"]["notification"]["state"] == "dispatching" and entered["demand"]["notification"]["request"]["phase"] == "dispatch-started", f"state: {entered['demand']['notification']}")
        require(entered["request"]["dispatch"]["recipient"]["agent_id"] == worker_id and entered["request"]["dispatch"]["recipient"]["pid"] is not None, f"the recipient incarnation is pinned at dispatch: {entered['request']['dispatch']['recipient']}")
        require(entered["request"]["dispatch"]["instruction"] == listing["instruction"] and entered["request"]["history"][-1]["event"] == "dispatching", "the fixed instruction and the event ride on the record")
        require(entered["delivery_stage"] == "bell queued" and entered["demand"]["acknowledged"] is None, "dispatch never moves the delivery stage")
        replay = coord_json(["drop", "wake", lane["id"], "--request", e_request["id"], "--dispatching", "tmux pane %2, server epoch 7, worker pid alive, composer empty"], cwd=project, env=host_e)
        require(replay["duplicate"] is True and replay["change"] == "unchanged" and replay["request"]["dispatch"]["at"] == entered["request"]["dispatch"]["at"], "a replayed dispatch mark changes nothing; the first fence stands")
        bad = coord(["drop", "wake", lane["id"], "--request", e_request["id"], "--waiting", "composer busy", "--json"], cwd=project, env=host_e)
        require(bad.returncode == 2 and "entered dispatch" in json.loads(bad.stdout)["error"], "waiting applies before dispatch")
        bad = coord(["drop", "wake", lane["id"], "--request", e_request["id"], "--outcome", "released", "--evidence", "changed my mind", "--json"], cwd=project, env=host_e)
        require(bad.returncode == 2 and "released" in json.loads(bad.stdout)["error"], "released is a reservation's exit, never a dispatch's")
        bad = coord(["drop", "wake", lane["id"], "--json"], cwd=project, env=host_b)
        require(bad.returncode == 2 and e_id in json.loads(bad.stdout)["error"], "a dispatching holder is honored")
        held_text = coord(["drops", "--wake"], cwd=project, env=host_b)
        require(held_text.returncode == 0 and "[dispatching]" in held_text.stdout, f"the text listing names the phase: {held_text.stdout}")
    finally:
        proc.kill()
        proc.wait()
    view = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_a), lane["id"])
    require(view["bucket"] == "demands" and view["notification"]["state"] == "unknown" and view["wake_wanted"] is False, f"a dead holder after dispatch reads unknown, never wanted: {view['notification']}")
    require(view["notification"]["lapsed"]["reclaimable"] is False and view["notification"]["lapsed"]["request"] == e_request["id"] and view["notification"]["lapsed"]["consumer_presence"] == "dead", f"the lapse is not reclaimable: {view['notification']['lapsed']}")
    require(view["notification"]["unknown"]["how"] == "lapsed after dispatch-started" and view["notification"]["attempts"] == 1, f"unknown names its cause: {view['notification']['unknown']}")
    for env in (host_a, host_b):
        bad = coord(["drop", "wake", lane["id"], "--json"], cwd=project, env=env)
        payload = json.loads(bad.stdout)
        require(bad.returncode == 2 and "may have occurred" in payload["error"] and "unknown" in payload["error"] and payload["outstanding"]["id"] == e_request["id"], f"no consumer may request while a dead holder's dispatch is unestablished: {payload}")
    record = next(d for d in coord_json(["drops", "--all"], cwd=project, env=lead)["drops"] if d["id"] == lane["id"])
    e_record = next(r for b in record["wake"].values() for r in b["requests"] if r["id"] == e_request["id"])
    require(e_record.get("lapsed") is None and e_record["outcome"] is None and e_record["dispatch"], f"reads wrote nothing and nothing superseded the fence: {e_record}")
    bad = coord(["drop", "wake", lane["id"], "--request", e_request["id"], "--outcome", "released", "--evidence", "the holder is dead", "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "released" in json.loads(bad.stdout)["error"], "a dead holder's dispatch cannot be released away")
    bad = coord(["drop", "wake", lane["id"], "--request", e_request["id"], "--dispatching", "pane %2 again", "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "holder's own act" in json.loads(bad.stdout)["error"], "nobody dispatches on the dead holder's behalf")
    settled = coord_json(["drop", "wake", lane["id"], "--request", e_request["id"], "--outcome", "failed", "--evidence", "pane %2 scrollback: no instruction appeared after epoch 7; composer still empty"], cwd=project, env=host_a)
    require(settled["change"] == "recorded" and settled["holder_presence"] == "dead" and settled["request"]["outcome"]["by"] == a_id and settled["phase"] == "dispatch-started", f"a live consumer establishes the dead holder's dispatch: {settled['request']['outcome']}")
    require(settled["demand"]["notification"]["state"] == "wanted" and settled["demand"]["notification"]["attempts"] == 1, f"established as failed, the demand is open again: {settled['demand']['notification']}")
    n_request = coord_json(["drop", "wake", lane["id"]], cwd=project, env=host_a)
    require(n_request["change"] == "requested" and n_request["supersedes"] is None and n_request["request"]["dispatch"] is None, f"the next request is a fresh reservation, not a supersession: {n_request['change']} {n_request['supersedes']}")
    coord_json(["drop", "wake", lane["id"], "--request", n_request["request"]["id"], "--outcome", "released", "--evidence", "handing the pane to the next host"], cwd=project, env=host_a)
    kinds = [e["kind"] for e in coord_json(["drop", "history", lane["id"]], cwd=project, env=lead)["events"]]
    require("wake_dispatch" in kinds, f"the journal carries the dispatch mark: {kinds}")

    # --- O. Crash after sending, before the receipt: the same fence. The surviving consumer finds the instruction in the
    # terminal and establishes submitted on the dead holder's request; nothing is sent twice, and the submission is still
    # not an acknowledgment. ---
    proc = subprocess.Popen(["sleep", "300"])
    try:
        host_f = host("holy-host-f", pid=proc.pid)
        f_request = coord_json(["drop", "wake", lane["id"]], cwd=project, env=host_f)["request"]
        coord_json(["drop", "wake", lane["id"], "--request", f_request["id"], "--dispatching", "tmux pane %2, server epoch 8, composer empty"], cwd=project, env=host_f)
        # The transport delivered the instruction here; the host died before it could write the receipt.
    finally:
        proc.kill()
        proc.wait()
    view = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_b), lane["id"])
    require(view["notification"]["state"] == "unknown" and view["notification"]["lapsed"]["reclaimable"] is False, f"after sending, a lost receipt reads unknown: {view['notification']}")
    bad = coord(["drop", "wake", lane["id"], "--json"], cwd=project, env=host_b)
    require(bad.returncode == 2 and json.loads(bad.stdout)["outstanding"]["id"] == f_request["id"], "the survivor cannot request, so it cannot send again")
    established = coord_json(["drop", "wake", lane["id"], "--request", f_request["id"], "--outcome", "submitted", "--evidence", "pane %2 scrollback shows the wake instruction after epoch 8; composer empty"], cwd=project, env=host_b)
    require(established["change"] == "recorded" and established["request"]["outcome"]["state"] == "submitted" and established["request"]["outcome"]["by"] == b_id, f"the survivor establishes submitted from transport evidence: {established['request']['outcome']}")
    require(established["demand"]["notification"]["state"] == "submitted" and established["delivery_stage"] == "bell queued" and established["demand"]["acknowledged"] is None, f"submitted, never acknowledged: {established['demand']['notification']['state']} {established['delivery_stage']}")
    bad = coord(["drop", "wake", lane["id"], "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "--after" in json.loads(bad.stdout)["error"], "after the established submission a new request still needs --after with evidence")
    acked_lane = coord_json(["drop", "ack", lane["id"]], cwd=project, env=worker)["drop"]
    require(acked_lane["delivery"]["stage"] == "acknowledged" and acked_lane["delivery"]["acknowledged"]["by"] == worker_id, "the recipient's own ack ends the demand")
    require(wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_a), lane["id"])["bucket"] == "held", "the acknowledged lane is held")

    # --- P. The dispatch boundary revalidates the demand: a moved revision or an acknowledged drop refuses the mark with
    # "do not send" and writes nothing; the text form names the phase. ---
    gate = coord_json(["drop", "add", ".dev/gate.md", "--for-item", item, "--action", "--note", "gate v1"], cwd=project, env=lead)["drop"]
    g1 = coord_json(["drop", "wake", gate["id"]], cwd=project, env=host_a)["request"]
    gate2 = coord_json(["drop", "add", ".dev/gate.md", "--for-item", item, "--action", "--note", "gate v2"], cwd=project, env=lead)["drop"]
    require(gate2["revision"] == 2, f"gate r2: {gate2['revision']}")
    bad = coord(["drop", "wake", gate["id"], "--request", g1["id"], "--dispatching", "pane %3 epoch 9", "--json"], cwd=project, env=host_a)
    payload = json.loads(bad.stdout)
    require(bad.returncode == 2 and "do not send" in payload["error"] and payload["demand_moved"]["from"] == g1["demand_id"] and ":r2:" in payload["demand_moved"]["to"], f"a moved revision refuses dispatch: {payload}")
    record = next(d for d in coord_json(["drops", "--all"], cwd=project, env=lead)["drops"] if d["id"] == gate["id"])
    require(next(r for b in record["wake"].values() for r in b["requests"] if r["id"] == g1["id"])["dispatch"] is None, "the refused dispatch wrote nothing")
    g2 = coord_json(["drop", "wake", gate["id"], "--revision", "2"], cwd=project, env=host_a)["request"]
    coord_json(["drop", "ack", gate["id"]], cwd=project, env=worker)
    bad = coord(["drop", "wake", gate["id"], "--request", g2["id"], "--dispatching", "pane %3 epoch 10", "--json"], cwd=project, env=host_a)
    payload = json.loads(bad.stdout)
    require(bad.returncode == 2 and "acknowledged" in payload["error"] and "do not send" in payload["error"], f"an acknowledged drop refuses dispatch: {payload['error']}")
    gate3 = coord_json(["drop", "add", ".dev/gate.md", "--for-item", item, "--action", "--note", "gate v3"], cwd=project, env=lead)["drop"]
    require(gate3["revision"] == 3, f"gate r3: {gate3['revision']}")
    g3 = coord_json(["drop", "wake", gate["id"], "--revision", "3"], cwd=project, env=host_a)["request"]
    text = coord(["drop", "wake", gate["id"], "--request", g3["id"], "--dispatching", "pane %3 epoch 11, composer empty"], cwd=project, env=host_a)
    require(text.returncode == 0 and "dispatch started:" in text.stdout and "[dispatching]" in text.stdout, f"dispatch text: {text.stdout}")
    coord_json(["drop", "wake", gate["id"], "--request", g3["id"], "--outcome", "failed", "--evidence", "aborted before send: the pane was mid-tool-call"], cwd=project, env=host_a)
    g4 = coord_json(["drop", "wake", gate["id"]], cwd=project, env=host_a)["request"]
    require(g4["demand_id"] == g3["demand_id"] and g4["dispatch"] is None, "a fresh reservation on the same r3 demand, carried into the reassignment below")

    # --- K. Reassignment after enqueue: the pin is unchanged, so the demand is the same one, now stale; nothing is forwarded. ---
    require(manna(["abandon", item], cwd=project, env=worker).returncode == 0, "worker abandons")
    replacement = session("wake-replacement-0001")
    require(manna(["claim", item], cwd=project, env=replacement).returncode == 0, "replacement claims")
    replacement_id = coord_json(["touch"], cwd=project, env=replacement)["agent_id"]
    listing = coord_json(["drops", "--wake"], cwd=project, env=host_a)
    entry = wake_of(listing, approval["id"])
    require(entry["bucket"] == "held" and entry["reason"].startswith("stale: reassigned"), f"reassignment holds the demand: {entry['reason']}")
    require(entry["notification"]["state"] == "requested" and entry["notification"]["request"]["id"] == r3_request["id"], f"the held request is still visible on the stale demand: {entry['notification']}")
    outcome = coord_json(["drop", "wake", approval["id"], "--request", r3_request["id"], "--outcome", "submitted", "--evidence", "pane %1 epoch 5"], cwd=project, env=host_a)
    require(outcome["change"] == "recorded" and outcome["demand_actionable"] is False and outcome["demand_moved"] is None, f"the receipt is kept against the same, now stale, demand: {outcome['demand_moved']} {outcome['demand_actionable']}")
    require(outcome["demand"]["reason"].startswith("stale: reassigned") and "not forwarded" in outcome["demand"]["reason"], f"the receipt says why the demand is over: {outcome['demand']['reason']}")
    require(approval["id"] not in {d["id"] for d in coord_json(["drops", "--for-me"], cwd=project, env=replacement)["drops"]}, "the replacement never sees the old worker's approval")
    bad = coord(["drop", "wake", approval["id"], "--json"], cwd=project, env=host_b)
    require(bad.returncode == 2 and "stale" in json.loads(bad.stdout)["error"], "a stale demand refuses a request")
    bad = coord(["drop", "wake", gate["id"], "--request", g4["id"], "--dispatching", "pane %3 epoch 12", "--json"], cwd=project, env=host_a)
    payload = json.loads(bad.stdout)
    require(bad.returncode == 2 and "stale" in payload["error"] and "do not send" in payload["error"], f"a stale assignment refuses the dispatch mark: {payload['error']}")
    record = next(d for d in coord_json(["drops", "--all"], cwd=project, env=lead)["drops"] if d["id"] == gate["id"])
    require(next(r for b in record["wake"].values() for r in b["requests"] if r["id"] == g4["id"])["dispatch"] is None, "the refused dispatch on a stale assignment wrote nothing")
    fresh = coord_json(["drop", "add", ".dev/fresh.md", "--for-item", item, "--action", "--note", "for the replacement"], cwd=project, env=lead)["drop"]
    listing = coord_json(["drops", "--wake"], cwd=project, env=host_a)
    entry = wake_of(listing, fresh["id"])
    require(entry["bucket"] == "demands" and entry["recipient"]["agent_id"] == replacement_id and entry["wake_wanted"], f"a fresh drop addresses the current claimant: {entry['recipient']['agent_id']}")

    # --- L. Unavailable and ambiguous recipients are held, never requested. ---
    item2 = create_item("Quiet lane")
    require(manna(["claim", item2], cwd=project, env=session("wake-quiet-0002")).returncode == 0, "quiet worker claims without touching coord")
    pending = coord_json(["drop", "add", ".dev/quiet.md", "--for-item", item2, "--action"], cwd=project, env=lead)["drop"]
    entry = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_a), pending["id"])
    require(entry["bucket"] == "held" and entry["reason"].startswith("recipient pending"), f"an unregistered worker is pending: {entry['reason']}")
    bad = coord(["drop", "wake", pending["id"], "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "pending" in json.loads(bad.stdout)["error"], "pending refuses a request")
    item3 = create_item("Twin lane")
    twin_a = dict(base, AGENT_DO_COORD_SESSION="twin-pin-a", CLAUDE_SESSION_ID="twin-session-0003")
    twin_b = dict(base, AGENT_DO_COORD_SESSION="twin-pin-b", CLAUDE_SESSION_ID="twin-session-0003")
    require(manna(["claim", item3], cwd=project, env=twin_a).returncode == 0, "twin claims")
    coord_json(["touch"], cwd=project, env=twin_a)
    coord_json(["touch"], cwd=project, env=twin_b)
    ambiguous = coord_json(["drop", "add", ".dev/twin.md", "--for-item", item3, "--action"], cwd=project, env=lead)["drop"]
    entry = wake_of(coord_json(["drops", "--wake"], cwd=project, env=host_a), ambiguous["id"])
    require(entry["bucket"] == "held" and entry["reason"].startswith("recipient ambiguous"), f"ambiguity is held: {entry['reason']}")
    bad = coord(["drop", "wake", ambiguous["id"], "--json"], cwd=project, env=host_a)
    require(bad.returncode == 2 and "ambiguous" in json.loads(bad.stdout)["error"], "ambiguity refuses a request")

    # --- M. Direct action drops are demands too; informational ones never are. ---
    direct = coord_json(["drop", "add", ".dev/direct.md", "--for", replacement_id, "--action", "--note", "please"], cwd=project, env=lead)["drop"]
    direct_info = coord_json(["drop", "add", ".dev/direct-info.md", "--for", replacement_id, "--note", "fyi"], cwd=project, env=lead)["drop"]
    listing = coord_json(["drops", "--wake"], cwd=project, env=host_a)
    entry = wake_of(listing, direct["id"])
    require(entry and entry["bucket"] == "demands" and entry["addressing"] == "direct" and entry["demand_id"].endswith(f":{replacement_id}") and entry["assignment"] is None, f"direct demand: {entry}")
    require(wake_of(listing, direct_info["id"]) is None, "a direct informational drop is not a demand")
    text = coord(["drop", "wake", direct["id"]], cwd=project, env=host_a)
    require(text.returncode == 0 and "wrq-" in text.stdout and "[requested]" in text.stdout and "instruction:" in text.stdout, f"request text: {text.stdout}")

    # Nothing here deleted a record or acknowledged anything on the recipients' behalf.
    on_disk = json.loads((Path(coord_json(["whoami"], cwd=project, env=lead)["coord_root"]) / "drops.json").read_text())["drops"]
    require({d["id"] for d in on_disk} >= {approval["id"], info["id"], broadcast["id"], pending["id"], ambiguous["id"], direct["id"], lane["id"], gate["id"]}, "drops are never deleted")
    acked_ids = {approval["id"], lane["id"], gate["id"]}
    require(all(not d["acks"] for d in on_disk if d["id"] not in acked_ids), "no acknowledgment exists beyond the worker's own")
    require(all(set(d["acks"]) == {worker_id} for d in on_disk if d["id"] in acked_ids), "every acknowledgment on disk is the worker's own; no host wrote one")


def test_wake_fixtures() -> None:
    """The committed wire fixtures a host implementation replays carry the contract's shape."""
    fixtures = ROOT / "tests" / "fixtures" / "coord-wake"
    files = sorted(fixtures.glob("*.json"))
    require(len(files) > 0, f"no fixtures under {fixtures}")
    required_demand_keys = {"demand_id", "actionable", "reason", "wake_wanted", "drop", "addressing", "assignment", "recipient", "stage", "acknowledged", "stale", "bell", "notification", "next"}
    seen: set[str] = set()
    for path in files:
        payload = json.loads(path.read_text())
        name = path.stem
        if name.startswith("demands"):
            require(payload["success"] is True and payload["contract"] == "coord-wake/1", f"{name}: contract header")
            require(set(payload) >= {"instruction", "observed_at", "consumer", "demands", "held", "counts", "note"}, f"{name}: listing keys")
            for entry in [*payload["demands"], *payload["held"]]:
                require(set(entry) >= required_demand_keys, f"{name}: demand keys missing {required_demand_keys - set(entry)}")
                require(set(entry["notification"]) >= {"state", "demand_id", "request", "lapsed", "unknown", "attempts", "requests"}, f"{name}: notification keys")
            require(all(e["actionable"] for e in payload["demands"]) and all(not e["actionable"] for e in payload["held"]), f"{name}: buckets agree with actionable")
            seen.add("demands")
        elif name.startswith("request") or name.startswith("outcome") or name.startswith("waiting") or name.startswith("dispatch"):
            require(payload["success"] is True and payload["contract"] == "coord-wake/1", f"{name}: contract header")
            require(payload["request"]["id"].startswith("wrq-") and payload["request"]["demand_id"], f"{name}: request identity")
            require(set(payload["demand"]) >= required_demand_keys, f"{name}: demand keys")
            if name.startswith("dispatch"):
                dispatch = payload["request"]["dispatch"]
                require(payload["phase"] == "dispatch-started" and dispatch["evidence"] and dispatch["recipient"]["agent_id"] and dispatch["instruction"], f"{name}: dispatch mark with evidence and the pinned recipient")
                require(payload["delivery_stage"] != "acknowledged" and payload["demand"]["notification"]["state"] in {"dispatching", "unknown"}, f"{name}: a dispatch mark is a transport fact")
            if name.startswith("outcome"):
                require(payload["request"]["outcome"]["state"] in {"submitted", "unknown", "failed", "released"} and payload["request"]["outcome"]["evidence"], f"{name}: outcome with evidence")
                require("delivery_stage" in payload and payload["delivery_stage"] != "acknowledged", f"{name}: a receipt never reads acknowledged")
            seen.add(name.split("-")[0])
        elif name.startswith("refusal"):
            require(payload["success"] is False and payload["code"] == 2 and payload["error"], f"{name}: refusal shape")
            seen.add("refusal")
        else:
            raise AssertionError(f"unexpected fixture {path.name}")
    require(seen >= {"demands", "request", "outcome", "refusal", "dispatch"}, f"fixture set incomplete: {seen}")


def canonical_fixture(tmp: Path, base: dict[str, str], name: str) -> tuple[Path, Path, Path, dict, dict, str, str]:
    """Real Git worktrees, real Manna claims, private process-bound principals."""
    project = make_project(tmp, name)
    env = live_env(clean_env(base))
    env["HOME"] = str(tmp / (name + "-home"))
    env["AGENT_DO_HOME"] = str(Path(env["HOME"]) / ".agent-do")
    env["MANNA_OPERATOR"] = "0"
    env["GIT_CEILING_DIRECTORIES"] = str(tmp)
    Path(env["HOME"]).mkdir()
    a = {**env, "CODEX_THREAD_ID": hashlib.sha256((name + "-a").encode()).hexdigest()[:32]}
    b = {**env, "CODEX_THREAD_ID": hashlib.sha256((name + "-b").encode()).hexdigest()[:32]}
    def git(*args: str) -> None:
        result = run(["git", *args], cwd=project, env=a)
        require(result.returncode == 0, f"fixture git: {result.stderr}")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "fixture")
    (project / "src").mkdir()
    (project / "src/app.py").write_text("fixture\n")
    (project / "alias").symlink_to("src", target_is_directory=True)
    git("add", "src", "alias")
    git("commit", "-qm", "fixture")
    require(manna(["init"], cwd=project, env=a).returncode == 0, "fixture board init")
    ids = []
    for index, owner in enumerate((a, b)):
        created = manna(["create", f"fixture {index}", "bounded fixture"], cwd=project, env=owner)
        require(created.returncode == 0, f"fixture create: {created.stdout} {created.stderr}")
        item = re.search(r"^  id: (mn-[0-9a-f]+)$", created.stdout, re.MULTILINE).group(1)
        require(manna(["claim", item], cwd=project, env=owner).returncode == 0, "fixture claim")
        ids.append(item)
    git("add", ".manna", ".handoff")
    git("commit", "-qm", "fixture board")
    left, right = tmp / (name + "-left"), tmp / (name + "-right")
    git("worktree", "add", "-q", "-b", "left", str(left))
    git("worktree", "add", "-q", "-b", "right", str(right))
    if name in {"canonical", "canonical-migration", "review-reconcile", "multi-wt-cutover"}:
        # Produce genuine pre-auto-promotion stores for the explicit migration
        # regression probes. Only this disposable legacy writer disables the
        # new automatic path; project migrate still runs the real CLI.
        fixture = tmp / (name + "-legacy-writer.py")
        fixture.write_text("import runpy,sys\nm=runpy.run_path(" + repr(str(ROOT / "tools/agent-coord")) + ")\n"
            "original=m['migrate_project']\n"
            "def legacy(*args, **kwargs):\n"
            "    if kwargs.get('automatic'): raise m['CoordinationRefused']('migration_required', 'fixture legacy writer')\n"
            "    return original(*args, **kwargs)\n"
            "m['run'].__globals__['migrate_project']=legacy\n"
            "raise SystemExit(m['run'](sys.argv))\n")
        a["COORD_TEST_LEGACY_WRITER"] = b["COORD_TEST_LEGACY_WRITER"] = str(fixture)
    return project, left, right, a, b, ids[0], ids[1]


def reservation_request(project: Path, item: str, env: dict, operation: str, paths: list[str], generation: int = 0) -> dict:
    view = coord_json(["guard", "assignment", item], cwd=project, env=env)
    return {"contract": "coord-reservation/1", "operation_id": operation,
            "authority_id": view["project"]["authority_id"], "assignment": view["assignment"],
            "expected_generation": generation, "paths": paths}


def reservation_call(project: Path, env: dict, action: str, request: dict, reason: str | None = None) -> dict:
    result = subprocess.run([str(AGENT_DO), "coord", "guard", action, "--request", "-", "--json"],
                            cwd=project, env=env, input=json.dumps(request), text=True, capture_output=True)
    require(result.returncode == (2 if reason else 0), f"{action} returned {result.returncode}: {result.stdout} {result.stderr}")
    payload = json.loads(result.stdout)
    if reason:
        require(payload.get("reason") == reason, f"expected {reason}: {payload}")
    return payload


def test_automatic_shared_storage(tmp: Path, base: dict[str, str]) -> None:
    project = make_project(tmp, "automatic-shared")
    env = {**live_env(base), "CODEX_THREAD_ID": "automatic-shared-fixture", "MANNA_OPERATOR": "0"}
    touched = coord_json(["touch"], cwd=project, env=env)
    coord_json(["claim", "src/old.py"], cwd=project, env=env)
    drop = coord_json(["drop", "add", "old-report.md", "--for", touched["agent_id"]], cwd=project, env=env)["drop"]
    legacy = Path(touched["coord_root"])
    require(manna(["init"], cwd=project, env=env).returncode == 0, "automatic board init")
    created = manna(["create", "Automatic routing", "fixture"], cwd=project, env=env)
    require(created.returncode == 0, created.stdout + created.stderr)
    item = re.search(r"^  id: (mn-[0-9a-f]+)$", created.stdout, re.MULTILINE).group(1)
    asked = coord_json(["work", "ask", item, "--operation", "auto-question", "--note", "Which format?"], cwd=project, env=env)
    require(asked["success"], "work ask promotes legacy storage without manual migration")
    current = coord_json(["whoami"], cwd=project, env=env)
    require(current["storage"] == "git-canonical" and current["agent_id"] == touched["agent_id"], "canonical promotion keeps identity")
    require(legacy.is_file(), "legacy writers are fenced")
    require(any(c["path"] == "src/old.py" for c in coord_json(["claims"], cwd=project, env=env)["claims"]), "advisory claims survive")
    require(any(d["id"] == drop["id"] for d in coord_json(["drops", "--all"], cwd=project, env=env)["drops"]), "old drops survive")
    run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@test.invalid", "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "base"], cwd=project, env=env)
    linked = tmp / "automatic-linked"
    added = run(["git", "worktree", "add", "-qb", "linked", str(linked)], cwd=project, env=env)
    require(added.returncode == 0, added.stderr)
    linked_view = coord_json(["whoami"], cwd=linked, env=env)
    require(linked_view["coord_root"] == current["coord_root"], "linked checkout joins the shared authority automatically")
    repeated = coord_json(["work", "ask", item, "--operation", "auto-question", "--note", "Which format?"], cwd=linked, env=env)
    require(repeated["drop"]["id"] == asked["drop"]["id"] and repeated["duplicate"], "linked question replay stays idempotent")
    contended = tmp / "auto-contention-fixture"
    contended.mkdir()
    primary, left, right, a, b, _, _ = canonical_fixture(contended, base, "canonical-migration")
    left_store = Path(coord_json(["touch"], cwd=left, env=a)["coord_root"])
    right_store = Path(coord_json(["touch"], cwd=right, env=b)["coord_root"])
    before = [(directory / "agents.json").read_bytes() for directory in (left_store, right_store)]
    refused = run([str(ROOT / "tools/agent-coord"), "work", "sync", "--json"], cwd=primary, env=a)
    require(refused.returncode == 2 and json.loads(refused.stdout)["reason"] == "migration_required", "contended legacy checkouts require explicit migration")
    require(before == [(directory / "agents.json").read_bytes() for directory in (left_store, right_store)], "automatic refusal preserves both legacy writers")
    require(not (primary / ".git/agent-do/coord-project.json").exists(), "contended automatic promotion writes no migration intent")
    print("  ok: automatic legacy promotion preserves agents, claims and drops; linked worktrees share idempotent work routing", flush=True)


def test_canonical_project_and_reservations(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, item_a, item_b = canonical_fixture(tmp, base, "canonical")
    a_id = coord_json(["touch"], cwd=left, env=a)["agent_id"]
    b_id = coord_json(["touch"], cwd=right, env=b)["agent_id"]
    coord_json(["claim", "docs", "--reason", "advisory"], cwd=left, env=a)
    # Both independent journals start evt_000001. Migration retains both IDs
    # and their origins while ordering the combined event cursor.
    coord_json(["focus", "set", "left", "--path", "src"], cwd=left, env=a)
    coord_json(["focus", "set", "right", "--path", "test"], cwd=right, env=b)
    legacy_drop = coord_json(["drop", "add", ".handoff/legacy.md", "--for", a_id, "--action"], cwd=left, env=a)["drop"]
    host = {**a, "CODEX_THREAD_ID": hashlib.sha256(b"canonical-wake-host").hexdigest()[:32]}
    host_id = coord_json(["touch"], cwd=left, env=host)["agent_id"]
    coord_json(["drop", "wake", legacy_drop["id"]], cwd=left, env=host)
    legacy_root = Path(coord_json(["whoami"], cwd=left, env=a)["coord_root"])
    preserved_drop = json.loads((legacy_root / "drops.json").read_text())["drops"][0]
    preserved_bells = json.loads((legacy_root / "bells.json").read_text())
    # Migrate from a linked checkout, including the primary's empty store.
    initial = coord_json(["project", "inspect"], cwd=left, env=a)
    require(initial["preflight"]["ready"], f"migration preflight {initial}")
    migrated = coord_json(["project", "migrate", "--operation", "fixture-cutover"], cwd=right, env=b)
    require(migrated["migration"]["phase"] == "active", "canonical cutover")
    canonical = project / ".git/agent-do/coord-canonical"
    require(json.loads((canonical / "drops.json").read_text())["drops"] == [preserved_drop], "migration preserves complete existing drop/wake history")
    require(json.loads((canonical / "bells.json").read_text()) == preserved_bells, "migration preserves pending legacy bells")
    for source in migrated["migration"]["sources"]:
        require(Path(source["path"]).is_file(), "legacy path is a non-directory fence")
        if source["files"]:
            for name, digest in source["files"].items():
                require(hashlib.sha256((Path(source["backup"]) / name).read_bytes()).hexdigest() == digest, "byte-identical originals")
    peers = coord_json(["peers", "--all"], cwd=left, env=a)["peers"]
    require({peer["agent_id"] for peer in peers} == {a_id, b_id, host_id}, "linked worktrees share peers")
    for checkout, owner in ((left, a), (right, b)):
        who = coord_json(["whoami"], cwd=checkout, env=owner)
        require(who["coord_root"] == str(canonical) and who["project_root"] == str(checkout.resolve()), "common storage, own checkout identity")
    require(coord_json(["claims"], cwd=right, env=b)["claims"][0]["path"] == "docs", "shared advisory claims")
    dropped = coord_json(["drop", "add", ".handoff/result.md", "--for", b_id, "--action"], cwd=left, env=a)["drop"]
    require(coord_json(["drops", "--for-me"], cwd=right, env=b)["drops"][0]["id"] == dropped["id"], "shared drop IDs")
    require(json.loads((canonical / "bells.json").read_text()).get(b_id) is True, "shared bells")
    wake = coord_json(["drops", "--wake"], cwd=project, env=a)
    require(any(row["drop"]["id"] == dropped["id"] for row in wake["demands"]), "wake reads shared drops")
    other = make_project(tmp, "unrelated")
    require(coord_json(["peers", "--all"], cwd=other, env=a)["peers"][0]["agent_id"] == a_id, "unrelated repository has only its caller")
    require(len(coord_json(["peers", "--all"], cwd=other, env=a)["peers"]) == 1, "projects never merge by label")
    # A clone inherits Manna's logical board ID, but has no mutation authority
    # until explicitly opted in, then receives a distinct local route.
    clone = tmp / "replica"
    result = run(["git", "clone", "-q", str(project), str(clone)], cwd=tmp, env=a)
    require(result.returncode == 0, result.stderr)
    replica = coord_json(["project", "migrate", "--operation", "replica"], cwd=clone, env=a)
    require(replica["project"]["board_id"] == migrated["project"]["board_id"] and replica["project"]["authority_id"] != migrated["project"]["authority_id"], "same logical board is a separate explicit authority route")
    # Unknown/manual ownership blocks a managed reservation even if its
    # owner has vanished from the presence map.
    req_b = reservation_request(right, item_b, b, "manual-conflict", ["docs/page.md"])
    reservation_call(right, b, "reserve", req_b, "manual_ownership")
    # Concurrent parent/child requests really execute in separate processes.
    req_a = reservation_request(left, item_a, a, "race-a", ["src"])
    req_b = reservation_request(right, item_b, b, "race-b", ["src/app.py"])
    processes = []
    for checkout, owner, request in ((left, a, req_a), (right, b, req_b)):
        child = subprocess.Popen([str(AGENT_DO), "coord", "guard", "reserve", "--request", "-", "--json"], cwd=checkout, env=owner,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        child.stdin.write(json.dumps(request)); child.stdin.close(); child.stdin = None
        processes.append(child)
    results = [(child.returncode, out, err) for child in processes for out, err in [child.communicate(timeout=30)]]
    require(sorted(code for code, _, _ in results) == [0, 2], f"one concurrent winner: {results}")
    winner = next(i for i, result in enumerate(results) if result[0] == 0)
    loser = json.loads(results[1 - winner][1])
    require(loser["reason"] == "ownership_conflict", f"concurrent exclusion: {loser}")
    owner, checkout, request = ((a, left, req_a), (b, right, req_b))[winner]
    held = json.loads(results[winner][1])["reservation"]
    loser_env, loser_checkout, loser_request = ((a, left, req_a), (b, right, req_b))[1 - winner]
    reservation_call(loser_checkout, loser_env, "reserve", {**loser_request, "operation_id": "exact-overlap", "paths": [held["paths"][0]]}, "ownership_conflict")
    reservation_call(checkout, owner, "reserve", {**request, "operation_id": "wrong-authority", "authority_id": replica["project"]["authority_id"]}, "authority_unavailable")
    reservation_call(checkout, owner, "reserve", {**request, "principal": "forged"}, "unsupported_schema")
    duplicate = reservation_call(checkout, owner, "reserve", request)
    require(duplicate["duplicate"] and duplicate["reservation"] == held, "idempotent operation receipt")
    reservation_call(checkout, owner, "expand", {**request, "paths": ["new"]}, "operation_conflict")
    expansion = {**request, "operation_id": "expand", "expected_generation": 1, "paths": ["lib"]}
    coord_json(["claim", "blocked"], cwd=loser_checkout, env=loser_env)
    reservation_call(checkout, owner, "expand", {**expansion, "operation_id": "blocked-expand", "paths": ["blocked/child"]}, "manual_ownership")
    coord_json(["release", "blocked"], cwd=loser_checkout, env=loser_env)
    # A matching public Coord label without a bound proof is unknown
    # ownership, including when that label is the current caller's label.
    unproven = coord_json(["claim", "unproven"], cwd=checkout, env=owner)["claim"]
    agents_file = canonical / "agents.json"
    proven_agents = agents_file.read_bytes()
    unbound = json.loads(proven_agents)
    unbound["agents"][unproven["owner"]]["manna"] = None
    agents_file.write_text(json.dumps(unbound))
    reservation_call(checkout, owner, "expand", {**expansion, "operation_id": "unproven-owner", "paths": ["unproven"]}, "manual_ownership")
    agents_file.write_bytes(proven_agents)
    coord_json(["release", "unproven"], cwd=checkout, env=owner)
    expanded = reservation_call(checkout, owner, "expand", expansion)["reservation"]
    require(expanded["generation"] == 2 and "lib" in expanded["paths"], "explicit expansion")
    reservation_call(checkout, owner, "expand", {**expansion, "operation_id": "stale"}, "stale_generation")
    verify = {**expansion, "operation_id": "phase", "expected_generation": 2, "paths": ["lib/new.py"]}
    require(reservation_call(checkout, owner, "verify", verify)["verified"], "managed phase verification")
    reservation_call(checkout, owner, "verify", {**verify, "paths": ["elsewhere.py"]}, "outside_reservation")
    reservation_call(checkout, owner, "expand", {**verify, "operation_id": "escape", "paths": [str(tmp / "outside")]}, "ambiguous_path")
    reservation_call(checkout, owner, "expand", {**verify, "operation_id": "parent", "paths": ["src/../lib"]}, "ambiguous_path")
    # Cross-checkout absolute paths and identical symlinks normalize together.
    link_request = {**verify, "operation_id": "aliases", "paths": [str(right / "alias/app.py")]}
    require("src/app.py" in reservation_call(checkout, owner, "expand", link_request)["reservation"]["paths"], "linked root/symlink normalization")
    (right / "divergent").symlink_to("src")
    reservation_call(checkout, owner, "expand", {**verify, "operation_id": "divergent", "expected_generation": 3, "paths": [str(right / "divergent")]}, "ambiguous_path")
    # Neither advisory writes nor bye/pruning may remove managed protection.
    coord_json(["claim", "notes", "--reason", "manual"], cwd=checkout, env=owner)
    coord_json(["release", "notes"], cwd=checkout, env=owner)
    before = (canonical / "agents.json").read_bytes()
    coord_json(["guard", "reservations"], cwd=right, env=b)
    require((canonical / "agents.json").read_bytes() == before, "reservation observer never renews a lead")
    require(len(json.loads((canonical / "claims.json").read_text())["reservations"]) == 1, "manual saver retains managed fields")
    wrong = b if winner == 0 else a
    reservation_call(checkout, wrong, "release", {**request, "operation_id": "theft", "expected_generation": 3, "paths": [], "reason": "no"}, "missing_authority")
    # A changed Manna attempt cannot expand/verify old permission. Direct
    # fixture state writes model an authoritative transaction's final row.
    managed = project / ".manna/managed.json"
    managed.write_text(json.dumps({"version": 1, "items": {request["assignment"]["item_id"]: {"id": request["assignment"]["item_id"], "attempt": 2}}}))
    reservation_call(checkout, owner, "verify", {**verify, "expected_generation": 3}, "stale_assignment")
    release = {**request, "operation_id": "release", "expected_generation": 3, "paths": [], "reason": "explicit fixture abandonment"}
    require(reservation_call(checkout, owner, "release", release)["reservation"]["state"] == "released", "stale owner can abandon, never expand")
    require(reservation_call(checkout, owner, "release", release)["duplicate"], "release replay")
    # Rolling back freezes the new state; it never exposes old writable dirs.
    coord_json(["project", "rollback", "--operation", "freeze"], cwd=project, env=a)
    blocked = coord(["touch", "--json"], cwd=left, env=a)
    require(blocked.returncode == 2 and json.loads(blocked.stdout)["reason"] == "migration_pending", "rollback freezes mutation")
    require(all(Path(source["path"]).is_file() for source in migrated["migration"]["sources"]), "rollback keeps legacy fences")
    coord_json(["project", "recover", "--operation", "resume"], cwd=project, env=a)
    require(json.loads((canonical / "claims.json").read_text())["reservations"][held["id"]]["state"] == "released", "rollback recovery retains newer records")
    # Unknown versions refuse without rewriting a single record.
    claims_file = canonical / "claims.json"
    known_claims = claims_file.read_bytes()
    unknown_claims = json.loads(known_claims); unknown_claims["version"] = 99
    claims_file.write_text(json.dumps(unknown_claims))
    before_agents = (canonical / "agents.json").read_bytes()
    refused = coord(["touch", "--json"], cwd=left, env=a)
    require(refused.returncode == 2 and json.loads(refused.stdout)["reason"] == "unsupported_schema", "unknown ownership schema blocks all writers")
    require((canonical / "agents.json").read_bytes() == before_agents, "unsupported ownership never renews presence")
    claims_file.write_bytes(known_claims)
    manifest = project / ".git/agent-do/coord-project.json"
    record = json.loads(manifest.read_text()); record["version"] = 99
    manifest.write_text(json.dumps(record))
    before = (canonical / "claims.json").read_bytes()
    refused = coord(["claim", "unsafe", "--json"], cwd=left, env=a)
    require(refused.returncode == 2 and json.loads(refused.stdout)["reason"] == "unsupported_schema", "unknown writer schema refuses")
    require((canonical / "claims.json").read_bytes() == before, "unknown schema preserves state")
    print("  ok: canonical linked-worktree peers/drops/bells/claims; atomic reservations, binding, paths, rollback and schema fences", flush=True)


def test_canonical_migration_recovery(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, _, _ = canonical_fixture(tmp, base, "canonical-migration")
    missing = coord(["project", "recover", "--operation", "not-opt-in", "--json"], cwd=left, env=a)
    require(missing.returncode == 2 and json.loads(missing.stdout)["reason"] == "migration_missing", "recovery cannot implicitly opt a project in")
    require(not (project / ".git/agent-do/coord-project.json").exists(), "refused recovery creates no cutover intent")
    left_touch = coord_json(["touch"], cwd=left, env=a)
    coord_json(["touch"], cwd=right, env=b)
    left_store = Path(left_touch["coord_root"])
    agents = left_store / "agents.json"
    rows = json.loads(agents.read_text())
    rows["agents"][left_touch["agent_id"]].pop("writer_contract")
    agents.write_text(json.dumps(rows))
    old = agents.read_bytes()
    bad = coord(["project", "migrate", "--operation", "old-writer", "--json"], cwd=project, env=a)
    require(bad.returncode == 2 and json.loads(bad.stdout)["reason"] == "incompatible_writer", f"known old writer blocks cutover: {bad.stdout} {bad.stderr}")
    require(agents.read_bytes() == old and not (project / ".git/agent-do/coord-project.json").exists(), "preflight failure leaves originals")
    coord_json(["touch"], cwd=left, env=a)
    coord_json(["claim", "shared"], cwd=left, env=a)
    coord_json(["claim", "shared/file"], cwd=right, env=b)
    bad = coord(["project", "migrate", "--operation", "conflict", "--json"], cwd=left, env=a)
    require(bad.returncode == 2 and json.loads(bad.stdout)["reason"] == "ownership_conflict", "parent/child ownership blocks migration")
    coord_json(["release", "shared/file"], cwd=right, env=b)
    # Exact duplicate records are reconciled; differing ownership is never
    # chosen by wall clock. Copy one identical session map into primary.
    primary_legacy = project / ".git/agent-do/coord"
    primary_legacy.mkdir(parents=True)
    (primary_legacy / "sessions.json").write_text('{"anchors":{"fixture":{"session":"stable-id","created_at":"2026-01-01T00:00:00Z"}}}')
    (left_store / "sessions.json").write_bytes((primary_legacy / "sessions.json").read_bytes())
    script = '''import os, runpy, sys
from pathlib import Path
ns = runpy.run_path(sys.argv[1])
function = ns["migrate_project"]
original = function.__globals__["fence_legacy"]
def interrupted(path, record):
    original(path, record)
    os._exit(71)
function.__globals__["fence_legacy"] = interrupted
function(Path.cwd(), "migrate", "interrupted")
'''
    broken = run([sys.executable, "-c", script, str(ROOT / "tools/agent-coord")], cwd=left, env=a)
    require(broken.returncode == 71, f"actual interrupted migration: {broken.stderr}")
    pending = coord_json(["project", "inspect"], cwd=right, env=b)
    require(pending["migration"]["phase"] == "migrating", "durable interrupted cutover")
    blocked = coord(["touch", "--json"], cwd=right, env=b)
    require(blocked.returncode == 2 and json.loads(blocked.stdout)["reason"] == "migration_pending", "interrupted cutover holds all new writers")
    recovered = coord_json(["project", "recover", "--operation", "finish"], cwd=right, env=b)
    require(recovered["migration"]["migration_id"] == pending["migration"]["migration_id"], "recovery resumes same intent")
    sessions = json.loads((project / ".git/agent-do/coord-canonical/sessions.json").read_text())
    require(sessions["anchors"]["fixture"]["session"] == "stable-id" and len(sessions["anchors"]) == 1, "identical stable identities reconcile")
    # Freeze the v2 storage write path, independent of mutable Git HEAD.
    # A review can also supply an archived, complete pre-change executable.
    legacy = tmp / "legacy-coord"
    old_source = '''#!/usr/bin/env python3
import fcntl, json, subprocess
from pathlib import Path
cwd = Path.cwd()
git_dir = Path(subprocess.check_output(["git", "rev-parse", "--git-dir"], text=True).strip())
if not git_dir.is_absolute():
    git_dir = (cwd / git_dir).resolve()
coord_root = git_dir / "agent-do" / "coord"
coord_root.mkdir(parents=True, exist_ok=True)
with (coord_root / ".lock").open("a+") as stream:
    fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
    (coord_root / "legacy-write.json").write_text(json.dumps({"legacy_writer": True}))
'''
    if os.environ.get("COORD_LEGACY_FIXTURE"):
        old_source = Path(os.environ["COORD_LEGACY_FIXTURE"]).read_text()
    legacy.write_text(old_source); legacy.chmod(0o755)
    for checkout in (project, left, right):
        refused = run([str(legacy), "touch", "--json"], cwd=checkout, env=a)
        require(refused.returncode != 0, "old executable cannot continue against old path")
    # A worktree created after cutover joins the canonical store and receives
    # its own old-writer fence on the first supported mutation.
    later = tmp / "later"
    result = run(["git", "worktree", "add", "-q", "-b", "later", str(later)], cwd=project, env=a)
    require(result.returncode == 0, result.stderr)
    require(coord_json(["touch"], cwd=later, env=a)["storage"] == "git-canonical", "new checkout uses authority")
    require(run([str(legacy), "touch", "--json"], cwd=later, env=a).returncode != 0, "new checkout fences old writer")
    print("  ok: migration conflicts/incompatible writers refuse; interrupted cutover recovers with original IDs and legacy CLI fencing", flush=True)


def fixture_row(project: Path, item: str, **changes) -> dict:
    """Model a completed Manna transaction in this disposable board only."""
    path = project / '.manna/issues.jsonl'
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    row = next(row for row in rows if row['id'] == item)
    row.update(changes)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return row


def test_canonical_bell_consumption(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, _, _ = canonical_fixture(tmp, base, 'review-bells')
    recipient = coord_json(['touch'], cwd=left, env=a)['agent_id']
    coord_json(['project', 'migrate', '--operation', 'bells'], cwd=right, env=b)
    bells = project / '.git/agent-do/coord-canonical/bells.json'
    bells.write_text(json.dumps({'stale-fixture-key': True}))
    coord_json(['bell', 'ring', '--for', recipient], cwd=right, env=b)
    require(json.loads(bells.read_text()) == {recipient: True}, 'canonical ring prunes stale top-level bell keys')
    for event in ('UserPromptSubmit', 'Stop'):
        coord_json(['bell', 'ring', '--for', recipient], cwd=right, env=b)
        args = [str(AGENT_DO), 'coord', 'bell', 'check', '--from-hook']
        payload = json.dumps({'cwd': str(left), 'session_id': a['CODEX_THREAD_ID'], 'hook_event_name': event, 'stop_hook_active': False})
        first = subprocess.run(args, cwd=left, env=a, input=payload, text=True, capture_output=True)
        require(first.returncode == 0 and bool(first.stdout.strip()), f'canonical bell delivered: {first.stdout} {first.stderr}')
        require(json.loads(bells.read_text()) == {}, 'canonical consumption removes the bell')
        second = subprocess.run(args, cwd=left, env=a, input=payload, text=True, capture_output=True)
        require(second.returncode == 0 and not second.stdout.strip(), 'second canonical hook is silent')
    print('  ok: migrated bell pruning, delivery and consumption at both hook boundaries', flush=True)


def test_canonical_release_authority(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, item_a, item_b = canonical_fixture(tmp, base, 'review-release')
    coord_json(['project', 'migrate', '--operation', 'release'], cwd=project, env=a)
    req = reservation_request(left, item_a, a, 'owner-reserve', ['src'])
    held = reservation_call(left, a, 'reserve', req)['reservation']
    # No force: the fixture worktree is clean and contains no untracked data.
    removed = run(['git', 'worktree', 'remove', str(left)], cwd=project, env=a)
    require(removed.returncode == 0, f'fixture worktree removal: {removed.stderr}')
    release = {**req, 'operation_id': 'owner-release', 'expected_generation': 1, 'paths': [], 'reason': 'original checkout removed'}
    result = reservation_call(project, a, 'release', release)
    require(result['reservation']['state'] == 'released', 'owner releases from canonical root after worktree removal')
    require(result['reservation']['history'][-1]['actor']['session'] == req['assignment']['claimant'], 'release records original actor')

    # A fresh claim incarnation can reserve the same boundary.
    fixture_row(project, item_a, claimed_at='2020-01-01T00:00:00Z')
    req = reservation_request(project, item_a, a, 'next-reserve', ['src'])
    reservation_call(project, a, 'reserve', req)
    release = {**req, 'operation_id': 'coordinator-release', 'expected_generation': 1, 'paths': [], 'reason': 'finished or replaced assignment'}
    principal = manna_json(['identity'], cwd=project, env=b)
    grants_path = project / '.manna/coordinators.json'
    grant = {'id': 'grant-fixture', 'coordinator_id': principal['session'], 'coordinator_proof': principal['proof'],
             'scope': {'items': [item_a], 'tracks': []}, 'reason': 'fixture', 'granted_at': iso_ago(0), 'granted_by': 'operator-fixture'}
    grants_path.write_text(json.dumps({'version': 1, 'grants': [grant]}))
    reservation_call(project, b, 'release', release, 'active_assignment')
    # A changed seal alone does not permit taking a live worker's reservation.
    fixture_row(project, item_a, handoff_digest='sha256:' + '0' * 64)
    reservation_call(project, b, 'release', release, 'active_assignment')
    fixture_row(project, item_a, handoff_digest=req['assignment']['work_order']['digest'], status='done')
    grants_path.write_text(json.dumps({'version': 1, 'grants': [{**grant, 'revoked': {'at': iso_ago(0), 'by': 'operator-fixture', 'reason': 'fixture'}}]}))
    reservation_call(project, b, 'release', release, 'missing_authority')
    grants_path.write_text(json.dumps({'version': 1, 'grants': [{**grant, 'scope': {'items': [item_b], 'tracks': []}}]}))
    reservation_call(project, b, 'release', release, 'missing_authority')
    grants_path.write_text(json.dumps({'version': 1, 'grants': [grant]}))
    done = reservation_call(project, b, 'release', release)['reservation']
    require(done['history'][-1]['actor']['authority'] == 'coordinator' and done['history'][-1]['actor']['grant'] == 'grant-fixture', 'scoped grant releases completed claim with actor receipt')
    replacement = reservation_request(right, item_b, b, 'replacement', ['src'])
    reservation_call(right, b, 'reserve', replacement)

    # Track-scoped authority can retire a superseded managed attempt, but
    # an unfinished Manna release/intent must finish before Coord acts.
    track = 'mn-abcdef'
    fixture_row(project, item_a, status='in_progress', claimed_at='2021-01-01T00:00:00Z', track=track)
    managed_path = project / '.manna/managed.json'
    managed_path.write_text(json.dumps({'version': 1, 'items': {item_a: {'id': item_a, 'attempt': 1}}}))
    req = reservation_request(project, item_a, a, 'managed-reserve', ['lib'])
    reservation_call(project, a, 'reserve', req)
    release = {**req, 'operation_id': 'managed-release', 'expected_generation': 1, 'paths': [], 'reason': 'Manna advanced attempt'}
    grants_path.write_text(json.dumps({'version': 1, 'grants': [{**grant, 'scope': {'items': [], 'tracks': [track]}}]}))
    reservation_call(right, b, 'release', release, 'active_assignment')
    managed_path.write_text(json.dumps({'version': 1, 'items': {item_a: {'id': item_a, 'attempt': 2}}}))
    intent = project / '.manna/managed-intent.json'
    intent.write_text(json.dumps({'version': 1, 'intents': [{'issue_id': item_a}]}))
    reservation_call(right, b, 'release', release, 'work_pending')
    intent.write_text(json.dumps({'version': 1, 'intents': []}))
    reservation_call(right, b, 'release', release)
    protected = reservation_request(project, item_a, a, 'attempt-two', ['still-active'])
    reservation_call(project, a, 'reserve', protected)
    old_attempt_release = {**protected, 'operation_id': 'attempt-two-release', 'expected_generation': 1, 'paths': [], 'reason': 'verify monotonic attempt'}
    for metadata in ({}, {item_a: {'id': item_a, 'attempt': 1}}):
        managed_path.write_text(json.dumps({'version': 1, 'items': metadata}))
        reservation_call(right, b, 'release', old_attempt_release, 'active_assignment')
    managed_path.write_text(json.dumps({'version': 1, 'items': {item_a: {'id': item_a, 'attempt': 3}}}))
    reservation_call(right, b, 'release', old_attempt_release)
    # Open/unclaimed and re-claimed incarnations are also safe transitions.
    for index, changes in enumerate(({'status': 'open', 'claimed_by': None, 'claim_token_hash': None, 'claimed_at': None},
                                     {'claimed_by': principal['session'], 'claim_token_hash': principal['proof']})):
        fixture_row(project, item_a, status='in_progress', claimed_by=req['assignment']['claimant'], claim_token_hash=req['assignment']['claim_proof'], claimed_at=f'2022-01-0{index+1}T00:00:00Z')
        fresh = reservation_request(project, item_a, a, f'transition-{index}', [f'transition-{index}'])
        reservation_call(project, a, 'reserve', fresh)
        fixture_row(project, item_a, **changes)
        reservation_call(right, b, 'release', {**fresh, 'operation_id': f'transition-release-{index}', 'expected_generation': 1, 'paths': [], 'reason': 'canonical claim ended'})
    print('  ok: owner cross-checkout release; live-claim refusal, scoped/revoked grants, completed and superseded claim/attempt recovery', flush=True)


def test_canonical_operator_release(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, item_a, item_b = canonical_fixture(tmp, base, 'review-operator')
    coord_json(['project', 'migrate', '--operation', 'operator'], cwd=project, env=a)
    req = reservation_request(left, item_a, a, 'operator-reserve', ['src'])
    reservation_call(left, a, 'reserve', req)
    release = {**req, 'operation_id': 'operator-release', 'expected_generation': 1, 'paths': [], 'reason': 'completed fixture claim'}
    request_file = tmp/'operator-request.json'; request_file.write_text(json.dumps(release))
    operator = {**clean_env(a), 'MANNA_OPERATOR': '1'}
    def terminal(args: list[str]) -> subprocess.CompletedProcess[str]:
        master, slave = pty.openpty()
        try:
            return subprocess.run([str(AGENT_DO), *args], cwd=project, env=operator, stdin=slave, text=True, capture_output=True)
        finally:
            os.close(slave); os.close(master)
    identity = terminal(['manna', 'identity', '--json'])
    if identity.returncode != 0:
        # A PTY and cleared environment cannot manufacture a human operator
        # beneath a real agent. Keep the positive operator branch below for
        # genuine operator-run suites; assert the required refusal here.
        refused = json.loads(identity.stdout)
        require(refused.get('error') in {
            f'operator authority is refused beneath {runtime}'
            for runtime in ('codex', 'claude', 'antigravity', 'opencode')
        }, f'unexpected operator failure: {identity.stdout} {identity.stderr}')
        before = coord_json(['guard', 'reservations'], cwd=project, env=a)['reservations']
        rejected = terminal(['coord', 'guard', 'release', '--request', str(request_file), '--json'])
        require(rejected.returncode == 2, 'agent ancestry cannot release as a forged operator')
        after = coord_json(['guard', 'reservations'], cwd=project, env=a)['reservations']
        require(before == after, 'operator refusal preserves the complete reservation')
        print('  ok: agent-hosted operator escalation refused; reservations unchanged (positive operator branch requires a human-run suite)', flush=True)
        return
    require(identity.returncode == 0 and json.loads(identity.stdout)['operator'], f'actual isolated Manna operator: {identity.stdout} {identity.stderr}')
    args = ['coord','guard','release','--request',str(request_file),'--json']
    live = terminal(args)
    require(live.returncode == 2 and json.loads(live.stdout)['reason'] == 'active_assignment', 'operator cannot take a live current reservation')
    coord_json(['stop'],cwd=left,env=a)
    stopped = terminal(args)
    require(stopped.returncode == 2 and json.loads(stopped.stdout)['reason'] == 'active_assignment', 'worker retirement alone cannot replace a Manna transition')
    fixture_row(project, item_a, status='done')
    reservation_call(right,b,'release',release,'missing_authority')
    result = terminal(args)
    require(result.returncode == 0, f'operator release: {result.stdout} {result.stderr}')
    actor=json.loads(result.stdout)['reservation']['history'][-1]['actor']
    require(actor['authority'] == 'operator' and actor['session'] == json.loads(identity.stdout)['session'], 'actual operator recorded in release history')
    replacement=reservation_request(right,item_b,b,'after-operator',['src'])
    reservation_call(right,b,'reserve',replacement)
    print('  ok: real Manna operator refuses current claims and releases a completed reservation for replacement',flush=True)


def test_canonical_migration_reconciliation(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, _, _ = canonical_fixture(tmp, base, 'review-reconcile')
    old = coord_json(['touch'], cwd=left, env=a)
    left_store = Path(old['coord_root']); agent = old['agent_id']
    coord_json(['focus', 'set', 'old focus', '--path', 'src'], cwd=left, env=a)
    coord_json(['touch'], cwd=right, env=a)
    right_store = Path(coord_json(['whoami'], cwd=right, env=a)['coord_root'])
    coord_json(['focus', 'set', 'new focus', '--path', 'src'], cwd=right, env=a)
    for store, stamp, label in ((left_store, '2020-01-02T00:00:00Z', 'old'), (right_store, '2020-01-03T00:00:00Z', 'new')):
        agents = json.loads((store/'agents.json').read_text()); agents['agents'][agent]['last_seen'] = stamp
        agents['agents'][agent]['last_interrupt_seq'] = 1 if store == left_store else 0
        agents['agents']['stale-shell'] = {'agent_id': 'stale-shell', 'anchor': 'session-leader', 'anchor_verified': False, 'last_seen': '2020-01-01T00:00:00Z', 'lease_expires_at': '2020-01-01T00:00:00Z'}
        (store/'agents.json').write_text(json.dumps(agents))
        focus = json.loads((store/'focus.json').read_text()); focus['focus'][agent]['updated_at'] = stamp
        (store/'focus.json').write_text(json.dumps(focus))
        (store/'pulse.json').write_text(json.dumps({'pulse': {agent: {'status': 'working', 'updated_at': stamp, 'detail': label}}}))
        (store/'sessions.json').write_text(json.dumps({'anchors': {'same-anchor': {'session': label+'-uuid', 'created_at': stamp}}}))
        event = {'id': label+'-event', 'seq': 1, 'agent_id': 'peer', 'kind': 'release', 'paths': ['src'], 'created_at': '2020-01-02T00:00:00Z' if store == left_store else '2020-01-01T00:00:00Z', 'summary': label}
        (store/'events.jsonl').write_text(json.dumps(event)+'\n')
    # Identity contradictions still refuse even when one record is newer.
    agent_file = right_store/'agents.json'
    original = agent_file.read_bytes()
    conflicting = json.loads(original)
    conflicting['agents'][agent]['manna']['proof'] = 'sha256:'+'0'*64
    agent_file.write_text(json.dumps(conflicting))
    refused = coord(['project','migrate','--operation','proof-conflict','--json'],cwd=project,env=b)
    require(refused.returncode == 2 and json.loads(refused.stdout)['reason'] == 'ownership_conflict', 'different proofs never reconcile by timestamp')
    agent_file.write_bytes(original)
    # A fresh legacy session-leader lease is not an active writer when its
    # recorded process has actually exited. Do not change general presence.
    proc = subprocess.Popen(['sleep','60']); start = lstart(proc.pid)
    proc.terminate(); proc.wait()
    rows=json.loads(original)
    rows['agents']['gone-shell']={'agent_id':'gone-shell','anchor':'session-leader','anchor_verified':False,
                                 'pid':proc.pid,'pid_start':start,'last_seen':iso_ago(0),'lease_expires_at':iso_ago(-600)}
    agent_file.write_text(json.dumps(rows))
    coord_json(['project', 'migrate', '--operation', 'reconcile'], cwd=project, env=b)
    canonical = project / '.git/agent-do/coord-canonical'
    require(json.loads((canonical/'agents.json').read_text())['agents'][agent]['checkout']['root'] == str(right.resolve()), 'newest presence keeps its checkout')
    require(json.loads((canonical/'focus.json').read_text())['focus'][agent]['goal'] == 'new focus', 'newest focus wins')
    require(json.loads((canonical/'pulse.json').read_text())['pulse'][agent]['detail'] == 'new', 'newest pulse wins')
    sessions = json.loads((canonical/'sessions.json').read_text())
    require(sessions['anchors']['same-anchor']['session'] == 'new-uuid', 'newest anchor mint is deterministic')
    require({row['record']['session'] for row in sessions['legacy_anchors']['same-anchor']} == {'old-uuid','new-uuid'}, 'all historical mints remain namespaced with origins')
    require(json.loads((canonical/'agents.json').read_text())['agents'][agent]['last_interrupt_seq'] == 0, 'earlier unseen peer event remains unread')
    seen = coord_json(['interrupts'], cwd=right, env=a)['interrupts']
    require(any(row.get('event_id') == 'new-event' for row in seen), 'unseen interleaved event is delivered')
    print('  ok: multi-worktree telemetry and session-mint reconciliation; stale shells and interleaved unread cursor', flush=True)


def test_multi_worktree_list_and_retired_claim_migration(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, _, _ = canonical_fixture(tmp, base, "multi-wt-cutover")
    left_touch = coord_json(["touch"], cwd=left, env=a)
    right_touch_a = coord_json(["touch"], cwd=right, env=a)
    right_touch_b = coord_json(["touch"], cwd=right, env=b)
    agent_a = left_touch["agent_id"]
    agent_b = right_touch_b["agent_id"]
    require(agent_a == right_touch_a["agent_id"], "same principal across legacy worktrees")
    left_store = Path(left_touch["coord_root"])
    right_store = Path(right_touch_b["coord_root"])

    old_ts = "2020-01-02T00:00:00Z"
    new_ts = "2020-01-03T00:00:00Z"

    # 1. Same-owner updates across legacy worktrees for claims, needs, publishes, and drops,
    #    plus distinct pre-drp- keyless/id-less drops by the same author.
    (left_store / "claims.json").write_text(json.dumps({
        "claims": [
            {
                "path": "src/same_owner.py",
                "owner": agent_a,
                "reason": "older claim",
                "strength": "soft",
                "created_at": "2020-01-01T00:00:00Z",
                "updated_at": old_ts,
            },
        ],
    }))
    (right_store / "claims.json").write_text(json.dumps({
        "claims": [
            {
                "path": "src/same_owner.py",
                "owner": agent_a,
                "reason": "newer claim",
                "strength": "soft",
                "created_at": "2020-01-01T00:00:00Z",
                "updated_at": new_ts,
            },
        ],
    }))

    (left_store / "needs.json").write_text(json.dumps({
        "needs": [
            {"key": "sdk@1.0", "owner": agent_a, "why": "old why", "created_at": old_ts, "updated_at": old_ts},
        ],
    }))
    (right_store / "needs.json").write_text(json.dumps({
        "needs": [
            {"key": "sdk@1.0", "owner": agent_a, "why": "new why", "created_at": old_ts, "updated_at": new_ts},
        ],
    }))

    (left_store / "publishes.json").write_text(json.dumps({
        "publishes": [
            {"key": "sdk@1.0", "owner": agent_a, "status": "draft", "summary": "old summary", "updated_at": old_ts},
        ],
    }))
    (right_store / "publishes.json").write_text(json.dumps({
        "publishes": [
            {"key": "sdk@1.0", "owner": agent_a, "status": "ready", "summary": "new summary", "updated_at": new_ts},
        ],
    }))

    (left_store / "drops.json").write_text(json.dumps({
        "drops": [
            {
                "id": "drp-same-owner01",
                "revision": 1,
                "status": "open",
                "kind": "info",
                "path": ".dev/report.md",
                "owner": agent_a,
                "for": agent_b,
                "for_agent_id": agent_b,
                "note": "draft v1",
                "key": None,
                "created_at": "2020-01-01T00:00:00Z",
                "updated_at": old_ts,
                "acks": {
                    "reader-left": {"revision": 1, "at": "2020-01-02T01:00:00Z"},
                    agent_b: {"revision": 1, "at": "2020-01-02T01:00:00Z"},
                },
            },
            # Pre-drp- keyless/id-less drops by the same author with distinct path/note:
            {
                "owner": agent_a,
                "for": "any",
                "path": ".dev/legacy-one.md",
                "note": "first keyless note",
                "key": None,
                "created_at": "2020-01-01T10:00:00Z",
                "updated_at": old_ts,
            },
            {
                "owner": agent_a,
                "for": "any",
                "path": ".dev/legacy-one.md",
                "note": "second keyless note on same path",
                "key": None,
                "created_at": "2020-01-01T10:00:00Z",
                "updated_at": old_ts,
            },
        ],
    }))
    (right_store / "drops.json").write_text(json.dumps({
        "drops": [
            {
                "id": "drp-same-owner01",
                "revision": 2,
                "status": "open",
                "kind": "action",
                "path": ".dev/report.md",
                "owner": agent_a,
                "for": agent_b,
                "for_agent_id": agent_b,
                "note": "final v2",
                "key": None,
                "created_at": "2020-01-01T00:00:00Z",
                "updated_at": new_ts,
                "acks": {
                    agent_b: {"revision": 2, "at": "2020-01-03T01:00:00Z"},
                },
            },
            # Same keyless drop updated in right worktree + another distinct keyless path:
            {
                "owner": agent_a,
                "for": "any",
                "path": ".dev/legacy-one.md",
                "note": "first keyless note",
                "key": None,
                "created_at": "2020-01-01T10:00:00Z",
                "updated_at": new_ts,
                "acks": {agent_b: {"revision": 1, "at": "2020-01-03T02:00:00Z"}},
            },
            {
                "owner": agent_a,
                "for": "any",
                "path": ".dev/legacy-two.md",
                "note": "first keyless note",
                "key": None,
                "created_at": "2020-01-01T10:00:00Z",
                "updated_at": old_ts,
            },
        ],
    }))

    def expect_migrate_refused(label: str, expected_reason: str) -> None:
        inspected = coord_json(["project", "inspect"], cwd=project, env=a)
        require(
            inspected["preflight"]["ready"] is False and inspected["preflight"]["reason"] == expected_reason,
            f"{label}: expected preflight refusal {expected_reason}, got {inspected['preflight']}",
        )
        refused = coord(["project", "migrate", "--operation", f"refuse-{label}", "--json"], cwd=project, env=a)
        require(refused.returncode == 2, f"{label}: expected exit 2, got {refused.returncode}: {refused.stdout}")
        payload = json.loads(refused.stdout)
        require(payload.get("reason") == expected_reason, f"{label}: expected {expected_reason}, got {payload}")
        require(not (project / ".git/agent-do/coord-project.json").exists(), f"{label}: refused cutover must leave no manifest")

    # 2. Cross-owner collision on the same drop ID MUST still refuse with ownership_conflict.
    saved_right_drops = (right_store / "drops.json").read_bytes()
    cross_owner_drops = json.loads(saved_right_drops)
    cross_owner_drops["drops"].append({
        "id": "drp-same-owner01",
        "revision": 3,
        "status": "open",
        "kind": "info",
        "path": ".dev/hijack.md",
        "owner": agent_b,
        "for": "any",
        "created_at": "2020-01-04T00:00:00Z",
        "updated_at": "2020-01-04T00:00:00Z",
    })
    (right_store / "drops.json").write_text(json.dumps(cross_owner_drops))
    expect_migrate_refused("cross-owner-drop-id", "ownership_conflict")
    (right_store / "drops.json").write_bytes(saved_right_drops)

    # 3. Retired vs live/non-soft/malformed overlapping legacy claims across worktrees.
    exited = subprocess.Popen(["sleep", "60"])
    exited_start = lstart(exited.pid)
    exited.terminate()
    exited.wait()

    left_agents = json.loads((left_store / "agents.json").read_text())
    left_agents["agents"]["retired-stopped"] = {
        "agent_id": "retired-stopped",
        "writer_contract": "coord-project/1",
        "stopped": True,
        "stopped_at": iso_ago(30),
        "last_seen": iso_ago(30),
        "lease_expires_at": iso_ago(-600),
    }
    left_agents["agents"]["retired-dead"] = {
        "agent_id": "retired-dead",
        "writer_contract": "coord-project/1",
        "pid": exited.pid,
        "pid_start": exited_start,
        "last_seen": iso_ago(10),
        "lease_expires_at": iso_ago(-600),
    }
    left_agents["agents"]["retired-stale"] = {
        "agent_id": "retired-stale",
        "writer_contract": "coord-project/1",
        "last_seen": iso_ago(3 * 24 * 60 * 60),
        "lease_expires_at": iso_ago(3 * 24 * 60 * 60),
    }
    left_agents["agents"]["idle-peer"] = {
        "agent_id": "idle-peer",
        "writer_contract": "coord-project/1",
        "last_seen": iso_ago(1800),
        "lease_expires_at": iso_ago(900),
    }
    (left_store / "agents.json").write_text(json.dumps(left_agents))

    # Active owner agent_b holds shared/area/live.py in right worktree.
    base_right_claims = [
        {
            "path": "src/same_owner.py",
            "owner": agent_a,
            "reason": "newer claim",
            "strength": "soft",
            "created_at": "2020-01-01T00:00:00Z",
            "updated_at": new_ts,
        },
        {
            "path": "shared/area/live.py",
            "owner": agent_b,
            "reason": "active work",
            "strength": "soft",
            "created_at": iso_ago(10),
            "updated_at": iso_ago(5),
        },
    ]
    (right_store / "claims.json").write_text(json.dumps({"claims": base_right_claims}))

    base_left_retired_claims = [
        {
            "path": "src/same_owner.py",
            "owner": agent_a,
            "reason": "older claim",
            "strength": "soft",
            "created_at": "2020-01-01T00:00:00Z",
            "updated_at": old_ts,
        },
        {
            "path": "shared/area",
            "owner": "retired-stopped",
            "reason": "old stopped lane",
            "strength": "soft",
            "created_at": iso_ago(60),
            "updated_at": iso_ago(60),
        },
        {
            "path": "shared/area/live.py",
            "owner": "retired-dead",
            "reason": "crashed pid lane",
            "strength": "soft",
            "created_at": iso_ago(60),
            "updated_at": iso_ago(60),
        },
        {
            "path": "shared",
            "owner": "retired-stale",
            "reason": "3-day stale lane",
            "strength": "soft",
            "created_at": iso_ago(3 * 24 * 60 * 60),
            "updated_at": iso_ago(3 * 24 * 60 * 60),
        },
        {
            "path": "shared/area",
            "owner": "orphaned-gone-agent",
            "reason": "pruned weeks ago",
            "strength": "soft",
            "created_at": iso_ago(10 * 24 * 60 * 60),
            "updated_at": iso_ago(10 * 24 * 60 * 60),
        },
    ]

    # Negative guards: malformed retired path, active+active, active+idle, non-soft retired,
    # reservation/assignment-marked retired, fresh unknown owner, and timestamp-less unknown owner MUST refuse.
    negative_cases = [
        ("malformed-retired-path", {"path": "../escape", "owner": "retired-stopped", "strength": "soft", "updated_at": old_ts}, "ambiguous_path"),
        ("active-vs-active", {"path": "shared/area", "owner": agent_a, "strength": "soft", "updated_at": iso_ago(5)}, "ownership_conflict"),
        ("idle-vs-active", {"path": "shared/area", "owner": "idle-peer", "strength": "soft", "updated_at": iso_ago(1800)}, "ownership_conflict"),
        ("strong-retired", {"path": "shared", "owner": "retired-stopped", "strength": "strong", "updated_at": old_ts}, "ownership_conflict"),
        ("reservation-contract", {"path": "shared", "owner": "retired-stopped", "strength": "soft", "contract": "coord-reservation/1", "updated_at": old_ts}, "ownership_conflict"),
        ("reservation-field", {"path": "shared", "owner": "retired-stopped", "strength": "soft", "reservation": "rsv-1", "updated_at": old_ts}, "ownership_conflict"),
        ("assignment-field", {"path": "shared", "owner": "retired-stopped", "strength": "soft", "assignment": {"id": "mn-111111"}, "updated_at": old_ts}, "ownership_conflict"),
        ("fresh-unknown-owner", {"path": "shared/area", "owner": "unknown-fresh", "strength": "soft", "updated_at": iso_ago(60)}, "ownership_conflict"),
        ("untimestamped-unknown-owner", {"path": "shared/area", "owner": "unknown-nostamp", "strength": "soft"}, "ownership_conflict"),
    ]
    for label, extra_claim, expected_reason in negative_cases:
        (left_store / "claims.json").write_text(json.dumps({"claims": [*base_left_retired_claims, extra_claim]}))
        expect_migrate_refused(label, expected_reason)

    # Now leave only same-owner + retired soft overlapping claims alongside agent_b's active claim.
    (left_store / "claims.json").write_text(json.dumps({"claims": base_left_retired_claims}))
    ready = coord_json(["project", "inspect"], cwd=project, env=a)
    require(ready["preflight"] == {"ready": True}, f"expected preflight ready after pruning retired soft claims: {ready}")

    migrated = coord_json(["project", "migrate", "--operation", "multi-wt-reconcile"], cwd=project, env=b)
    require(migrated["migration"]["phase"] == "active", f"expected active migration: {migrated}")
    canonical = project / ".git/agent-do/coord-canonical"

    canonical_claims = json.loads((canonical / "claims.json").read_text())["claims"]
    require(
        {(row["owner"], row["path"], row["reason"]) for row in canonical_claims}
        == {(agent_a, "src/same_owner.py", "newer claim"), (agent_b, "shared/area/live.py", "active work")},
        f"retired soft claims pruned while active and newest same-owner claims survive: {canonical_claims}",
    )

    canonical_needs = json.loads((canonical / "needs.json").read_text())["needs"]
    require(len(canonical_needs) == 1 and canonical_needs[0]["why"] == "new why", f"newest same-owner need wins: {canonical_needs}")

    canonical_publishes = json.loads((canonical / "publishes.json").read_text())["publishes"]
    require(
        len(canonical_publishes) == 1 and canonical_publishes[0]["status"] == "ready" and canonical_publishes[0]["summary"] == "new summary",
        f"newest same-owner publish wins: {canonical_publishes}",
    )

    canonical_drops = json.loads((canonical / "drops.json").read_text())["drops"]
    require(len(canonical_drops) == 4, f"expected 1 id-ed drop + 3 distinct keyless drops, got {len(canonical_drops)}: {canonical_drops}")
    by_id = next(row for row in canonical_drops if row.get("id") == "drp-same-owner01")
    require(by_id["revision"] == 2 and by_id["note"] == "final v2" and by_id["kind"] == "action", f"newest same-owner drop wins: {by_id}")
    require(
        by_id["acks"] == {
            "reader-left": {"revision": 1, "at": "2020-01-02T01:00:00Z"},
            agent_b: {"revision": 2, "at": "2020-01-03T01:00:00Z"},
        },
        f"same-owner drop reconciliation merges acks union keeping newer revision: {by_id['acks']}",
    )
    keyless = [row for row in canonical_drops if not row.get("id")]
    require(
        {(row["path"], row["note"], row["updated_at"]) for row in keyless}
        == {
            (".dev/legacy-one.md", "first keyless note", new_ts),
            (".dev/legacy-one.md", "second keyless note on same path", old_ts),
            (".dev/legacy-two.md", "first keyless note", old_ts),
        },
        f"distinct keyless pre-drp- drops survive and identical keyless tuple reconciles to newest: {keyless}",
    )
    updated_keyless = next(row for row in keyless if row["path"] == ".dev/legacy-one.md" and row["note"] == "first keyless note")
    require(updated_keyless.get("acks") == {agent_b: {"revision": 1, "at": "2020-01-03T02:00:00Z"}}, "updated keyless drop preserves newer acks")
    print("  ok: multi-worktree same-owner list reconciliation, keyless pre-drp- drops, and retired soft advisory claim pruning", flush=True)


def test_canonical_path_and_advisory_edges(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, item_a, item_b = canonical_fixture(tmp, base, '12345')
    coord_json(['project', 'migrate', '--operation', 'paths'], cwd=project, env=a)
    coord_json(['claim', str(tmp/'unrelated-outside')], cwd=right, env=b)
    (right/'unrelated-link').symlink_to('different-target')
    coord_json(['claim', 'unrelated-link'], cwd=project, env=b)
    req = reservation_request(left, item_a, a, 'path-reserve', ['Docs/Guide.md'])
    for spelling in ('.GIT/config', '.git/config', 'src/.GiT/objects'):
        reservation_call(left, a, 'reserve', {**req,'operation_id':'metadata-'+spelling,'paths':[spelling]}, 'ambiguous_path')
    # Lexical checkout ancestry may include symlinks, including macOS /tmp.
    alias = tmp/'checkout-alias'; alias.symlink_to(left, target_is_directory=True)
    req['paths'] = [str(alias/'Docs/Guide.md')]
    held = reservation_call(left, a, 'reserve', req)['reservation']
    insensitive = (project/'.git/head').exists() and (project/'.git/head').samefile(project/'.git/HEAD')
    if insensitive:
        require(held['paths'] == ['docs/guide.md'], 'numeric repository names still fold future APFS paths')
    proposed = 'docs/GUIDE.md' if insensitive else 'Docs/Guide.md'
    guard = coord_json(['guard','check',proposed], cwd=right, env=b)
    require(any(row['kind']=='managed_reservation' for row in guard['warnings']), 'advisory guard detects managed boundary with filesystem case rules')
    late = coord_json(['claim', proposed], cwd=right, env=b)
    require(any(row['kind']=='managed_reservation' for row in late.get('warnings',[])), 'post-grant manual claim reports managed contention')
    verify = {**req,'operation_id':'verify','expected_generation':1,'paths':['Docs/Guide.md']}
    require(reservation_call(left,a,'verify',verify)['verified'], 'later advisory claim cannot revoke granted editing')
    require(reservation_call(left,a,'reserve',req)['duplicate'], 'idempotent grant survives later advisory claim')
    for owner, checkout in ((a,left),(b,right)):
        notices=coord_json(['interrupts','--limit','100'],cwd=checkout,env=owner)['interrupts']
        require(any(row.get('reason')=='managed_reservation' for row in notices), 'both sides see advisory/reservation contention')
    # Identical-looking symlinks may never escape into a sibling checkout.
    for root in (project,left,right):
        (root/'cross').symlink_to(right if root != right else left, target_is_directory=True)
    reservation_call(left,a,'expand',{**verify,'operation_id':'cross','paths':['cross/src']},'ambiguous_path')
    # A branch-local unresolved alias only blocks admission that could overlap.
    (left/'ambiguous').symlink_to('src')
    coord_json(['claim','ambiguous'],cwd=project,env=b)
    blocked = reservation_request(right,item_b,b,'blocked-alias',['src'])
    # Use the other claimant so the declaration is foreign.
    coord_json(['release','ambiguous'],cwd=project,env=b)
    coord_json(['claim','ambiguous'],cwd=project,env=a)
    reservation_call(right,b,'reserve',blocked,'ambiguous_path')
    print('  ok: metadata/case/root aliases/sibling escapes; unrelated advisory claims and grant precedence', flush=True)


def test_canonical_board_guards(tmp: Path, base: dict[str,str]) -> None:
    project,left,right,a,b,item_a,_=canonical_fixture(tmp,base,'review-board')
    coord_json(['project','migrate','--operation','board'],cwd=project,env=a)
    req=reservation_request(left,item_a,a,'typed',['src'])
    for field,value in (('type','track'),('type','dream'),('kind','track'),('kind','dream')):
        fixture_row(project, item_a, **{'type': 'item', 'kind': 'item', field: value})
        reservation_call(left,a,'reserve',req,'invalid_work')
    fixture_row(project,item_a,type='item',kind='item')
    board=project/'.manna'; external=tmp/'external-board'; board.rename(external); board.symlink_to(external,target_is_directory=True)
    lock=external/'board.lock'
    if lock.exists(): lock.rename(external/'existing-board.lock')
    for args in (['guard','reservations'],['guard','assignment',item_a]):
        rejected=coord([*args,'--json'],cwd=left,env=a)
        require(rejected.returncode==2 and json.loads(rejected.stdout)['reason']=='invalid_work','symlinked board read refuses')
        require(not lock.exists(),'refused read never creates an external board lock')
    reservation_call(left,a,'reserve',req,'invalid_work')
    require(not lock.exists(),'refused mutation never creates an external board lock')
    print('  ok: non-item work refused; symlinked Manna board refused before lock creation',flush=True)


def test_completed_worker_claim_lifecycle(tmp: Path, base: dict[str, str]) -> None:
    """Execute A claim -> Lead B done -> C claim through the actual CLI.

    Disposable boards and explicit fixture identities only. No installed app,
    live coding session, model request, or production ledger is involved.
    """
    import time
    project = make_project(tmp, "completed-worker")
    env = clean_env(base)
    env.update(PATH=str(ROOT) + os.pathsep + env.get("PATH", ""),
               AGENT_DO_AI="0", AGENT_DO_HOOK_AI="off", MANNA_OPERATOR="0",
               AGENT_DO_HOME=str(tmp / "completed-worker-home"))
    env.pop("ANTIGRAVITY_CONVERSATION_ID", None)

    def actor(label: str) -> dict[str, str]:
        thread = hashlib.sha256(("completed-worker-" + label).encode()).hexdigest()[:32]
        return {**env, "CODEX_THREAD_ID": thread, "MANNA_SESSION_ID": f"codex-{thread[:16]}",
                "MANNA_SESSION_TOKEN": "isolated-lifecycle-fixture-token-" + label}

    a, lead, c = (actor(label) for label in ("a", "lead", "c"))

    def core(args: list[str], who: dict = a):
        result = manna(args, cwd=project, env=who)
        require(result.returncode == 0, f"manna {args}: {result.stdout} {result.stderr}")
        return json.loads(result.stdout) if result.stdout.startswith("{") else result.stdout

    def git(*args: str) -> None:
        result = run(["git", *args], cwd=project, env=env)
        require(result.returncode == 0, result.stderr)

    git("config", "user.name", "fixture")
    git("config", "user.email", "fixture@example.invalid")
    core(["init"])
    routes = ["apps/web/app/(cockpit)", "apps/web/app/orders/[id]/page.tsx"]
    catalog = {"schema": "steward-catalog/2", "board": {}, "items": {}}

    def create(title: str, paths: list[str]) -> str:
        item = core(["create", title, "--json"])["issue"]
        material = "\0".join(["steward-item/2", item["id"], item.get("type", "item"),
                              item["title"].strip(), (item.get("description") or "").strip(),
                              (item.get("handoff_digest") or "").strip()])
        catalog["items"][item["id"]] = {
            "content_hash": hashlib.sha256(material.encode()).hexdigest()[:16],
            "work_kind": "build", "display_title": title, "summary": "Fixture",
            "priority": "p1", "circuit": "lifecycle", "readiness": "ready",
            "footprint": {"paths": paths, "shared_surfaces": []}}
        (project / ".manna/steward.json").write_text(json.dumps(catalog))
        return item["id"]

    first = create("First worker", routes)
    next_item = create("Next worker", routes)
    busy = create("Worker holds another item", ["other.rs"])
    old = create("Older close leaves a claim", ["legacy.rs"])
    successor = create("Next wave repairs completed claim", ["legacy.rs"])

    def evidence(item: str) -> None:
        (project / "source.txt").write_text(item + "\n")
        git("add", ".manna", ".handoff", "source.txt")
        git("commit", "-qm", f"fix: fixture source\n\nManna: {item}")

    def claims() -> list[dict]:
        return coord_json(["claims", "--observe"], cwd=project, env=lead)["claims"]

    def refuse(args: list[str], reason: str | None = None) -> None:
        before = claims()
        result = coord([*args, "--json"], cwd=project, env=lead)
        require(result.returncode == (2 if reason else 1), f"expected refusal: {result.stdout} {result.stderr}")
        if reason:
            require(json.loads(result.stdout)["reason"] == reason, result.stdout)
        require(claims() == before, "refusal preserved worker claims")

    require("status: bound" in core(["claim", first]), "A binds literal route paths")
    require({row["path"] for row in claims()} == set(routes), "real Coord accepts route literals")
    owner = claims()[0]["owner"]
    refuse(["release", routes[0]])
    refuse(["release", routes[0], "--done-item", first], "work_not_done")
    foreign_abandon = manna(["abandon", first], cwd=project, env=lead)
    require(foreign_abandon.returncode != 0 and len(claims()) == 2, "Lead cannot abandon a foreign live claim")
    coord_json(["focus", "set", "Lead review", "--path", "review.md"], cwd=project, env=lead)
    evidence(first)
    closed = core(["done", first], lead)
    require("warnings:" not in closed or "warnings: []" in closed, f"clean Lead close: {closed}")
    require(claims() == [], "Lead close releases A's claims")
    require(coord_json(["focus", "show"], cwd=project, env=lead)["focus"]["goal"] == "Lead review", "Lead focus preserved")
    require("status: bound" in core(["claim", next_item], c), "C claims overlap with exit 0")
    require(all(row["owner"] != owner for row in claims()), "claims belong to C")
    refuse(["release", routes[0]])
    refuse(["release", routes[0], "--done-item", first], "owner_mismatch")
    core(["abandon", next_item], c)
    require(claims() == [], "ordinary owner abandon releases route claims")

    # The worker still has live work: even a valid Lead close must retain its
    # remaining claims. A later bind cleans up only after that work ends.
    core(["claim", old])
    core(["claim", busy])
    evidence(old)
    closed = core(["done", old], lead)
    require("still holds in-progress" in closed, "busy cleanup reported, not hidden")
    refuse(["release", "legacy.rs", "--done-item", old], "worker_busy")
    core(["abandon", busy])
    require([row["path"] for row in claims()] == ["legacy.rs"], "only older done claim remains")
    # Refuse unknown/open reason references, even though the named item is done.
    coord_json(["claim", "legacy.rs", "--reason", f"{old} {successor}"], cwd=project, env=a)
    refuse(["release", "legacy.rs", "--done-item", old], "claim_not_done")
    coord_json(["claim", "legacy.rs", "--reason", old], cwd=project, env=a)
    require("status: bound" in core(["claim", successor], c), "next-wave bind reclaims older done footprint")
    core(["abandon", successor], c)

    # Observe the real lock order: while Coord is held, guarded release must
    # already hold Manna. It cannot race a fresh board claim past its checks.
    coord_json(["claim", "legacy.rs", "--reason", old], cwd=project, env=a)
    coord_root = Path(coord_json(["whoami"], cwd=project, env=a)["coord_root"])
    # Initialize the real store before taking the competing lock: identity
    # initialization may independently take Coord's lock before the operation.
    # The gate tests the release operation's nested locks, not startup timing.
    ready, go = tmp / "release-ready", tmp / "release-go"
    code = """import json, runpy, sys, time
from pathlib import Path
module = runpy.run_path(sys.argv[1])
store = module['CoordStore'](Path.cwd())
Path(sys.argv[3]).touch()
deadline = time.monotonic() + 15
while not Path(sys.argv[4]).exists():
    if time.monotonic() >= deadline: raise RuntimeError('lock test gate timed out')
    time.sleep(0.01)
print(json.dumps(store.release_done_claim('legacy.rs', sys.argv[2])))
"""
    child = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "tools/agent-coord"), old, str(ready), str(go)],
                             cwd=project, env=lead, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 10
    while not ready.exists() and time.monotonic() < deadline and child.poll() is None:
        time.sleep(0.02)
    if not ready.exists():
        child.kill()
        out, err = child.communicate()
        raise AssertionError(f"release fixture initialization: {out} {err}")
    with (coord_root / ".lock").open("a+") as ledger, (project / ".manna/board.lock").open("a+") as board_lock:
        fcntl.flock(ledger, fcntl.LOCK_EX)
        go.touch()
        held = False
        deadline = time.monotonic() + 10
        try:
            while time.monotonic() < deadline and child.poll() is None:
                try:
                    fcntl.flock(board_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(board_lock, fcntl.LOCK_UN)
                except BlockingIOError:
                    held = True
                    break
                time.sleep(0.02)
        finally:
            fcntl.flock(ledger, fcntl.LOCK_UN)
            out, err = child.communicate(timeout=15)
        require(held and child.returncode == 0 and json.loads(out)[0], f"Manna-before-Coord lock order: {out} {err}")
    require(claims() == [], "guarded cleanup completed under lock")
    print("  ok: Lead close, next-wave binding, owner abandon, refusal guards, and Manna-to-Coord lock order", flush=True)


def test_watch() -> None:
    """Deterministic clock/wait boundaries over real Git refs and Coord files."""
    module = runpy.run_path(str(ROOT / "tools/agent-coord"))
    Store, Watch = module["CoordStore"], module["CoordWatch"]
    globals_ = Watch.snapshot.__globals__
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {key: "" for key in THREAD_ENV_KEYS}):
        root = Path(tmp).resolve()
        os.environ.update(AGENT_DO_COORD_SESSION="watch-self", AGENT_DO_HOME=str(root / "home"))
        project = root / "project"
        project.mkdir()

        def git(*args: str) -> str:
            return subprocess.check_output(["git", "-c", "user.name=Watch Test", "-c", "user.email=watch@test.invalid",
                                            "-c", "commit.gpgsign=false", *args], cwd=project, text=True).strip()

        git("init", "-q", "--initial-branch=main")
        git("commit", "-q", "--allow-empty", "-m", "baseline")
        (project / ".manna").mkdir()
        item = {"id": "mn-aaaaaa", "status": "in_progress", "claimed_by": "worker-manna",
                "claim_token_hash": "sha256:worker", "claimed_at": "2026-12-01T00:00:00Z"}
        foreign = {"id": "mn-bbbbbb", "status": "in_progress", "claimed_by": "foreign-manna"}

        def save_board() -> None:
            (project / ".manna/issues.jsonl").write_text(json.dumps(item) + "\n" + json.dumps(foreign) + "\n")

        save_board()
        anchor = {"pid": os.getpid(), "pid_start": None, "anchor": "shell", "anchor_verified": False, "host": "watch-test"}
        with patch.dict(globals_, process_anchor=lambda: anchor):
            store = Store(project)
        own_binding = {"session": "self-manna", "proof": "sha256:self"}
        old_stamp = "2020-01-01T00:00:00Z"
        agents = {
            store.agent_id: {"agent_id": store.agent_id, "last_seen": old_stamp, "manna": own_binding},
            "worker": {"agent_id": "worker", "host": "another-host", "last_seen": module["now_iso"](),
                       "lease_expires_at": "2999-01-01T00:00:00Z", "manna": {"session": "worker-manna", "proof": "sha256:worker"}},
            "foreign": {"agent_id": "foreign", "last_seen": old_stamp, "stopped": True,
                        "manna": {"session": "foreign-manna", "proof": "sha256:foreign"}},
            # The ordinary register_self path would prune this old record.
            "ancient": {"agent_id": "ancient", "last_seen": old_stamp, "dead": True},
        }
        drops: list[dict] = []

        def save_agents() -> None:
            module["durable_json"](store.agents_path, {"agents": agents})

        def save_drops() -> None:
            module["durable_json"](store.drops_path, {"drops": drops})

        save_agents()
        save_drops()
        module["durable_json"](store.claims_path, {"claims": [{"owner": "ancient", "path": "foreign.txt"}]})
        claim_bytes = store.claims_path.read_bytes()
        reports = {"availability": "available", "count": 0, "latest": None}
        detail = {"availability": "available", "history": [], "events": [], "selected": None}
        reads: list[tuple[list[str], Path]] = []

        def manna(args: list[str], *, cwd: Path) -> tuple[dict, None]:
            require(cwd == project, "watch reads only canonical board root")
            require(args == ["show", item["id"], "--report", "--json"], "watch selects only requested item")
            reads.append((args, cwd))
            return {"issue": dict(item), "reports": dict(reports), "report_detail": dict(detail)}, None

        def watcher(*flags: str) -> object:
            args = module["parser"]().parse_args(["watch", "--items", item["id"], "--state-dir", str(root / "baseline"), *flags])
            return Watch(store, args)

        def execute(watch: object) -> tuple[int, str]:
            output = io.StringIO()
            with redirect_stdout(output):
                result = watch.run()
            return result, output.getvalue()

        with patch.dict(globals_, manna_json=manna):
            try:
                execute(watcher("--once"))
                raise AssertionError("uninitialized watcher must refuse")
            except module["CoordinationRefused"] as exc:
                require(exc.reason == "watch_uninitialized", str(exc))
            initialized = watcher("--init-baseline")
            require(execute(initialized)[0] == 0, "baseline initialized")
            baseline = json.loads(initialized.path.read_text())
            require(baseline["lines"] == sorted(baseline["lines"]), "baseline sorted")
            require(any(line.startswith("presence ") and "worker" in line for line in baseline["lines"]), "current worker included")
            actual = json.loads(store.agents_path.read_text())["agents"]
            require(actual[store.agent_id]["last_seen"] != old_stamp, "SELF renewed")
            for key in ("worker", "foreign", "ancient"):
                require(actual[key] == agents[key], "foreign records preserved exactly")
            require(store.claims_path.read_bytes() == claim_bytes, "no foreign claim pruning")
            agents[store.agent_id] = actual[store.agent_id]
            own_bytes = store.agents_path.read_bytes()
            baseline_bytes = initialized.path.read_bytes()
            require(execute(watcher("--once")) == (1, ""), "quiet once returns 1 without text")
            require(initialized.path.read_bytes() == baseline_bytes, "quiet sample does not rewrite baseline")
            require(store.agents_path.read_bytes() == own_bytes, "SELF renewal throttled across runs")

            # The default mode must actually wait, with no output, until the
            # injected scheduler delivers the next real observation.
            waited: list[float] = []
            output = io.StringIO()

            def wait(cadence: float) -> None:
                require(output.getvalue() == "", "quiet wait emits no heartbeat")
                waited.append(cadence)
                require(len(waited) == 1, "first real change returns immediately")
                drops.append({"id": "drp-worker", "owner": "worker", "for_agent_id": "other", "revision": 1, "status": "open"})
                save_drops()

            with patch.dict(globals_, time=SimpleNamespace(sleep=wait)), redirect_stdout(output):
                require(watcher().run() == 0, "default mode exits 0 on worker drop")
            require(waited == [8], "default cadence used once")
            require("--- baseline\n+++ current\n" in output.getvalue() and "+drop " in output.getvalue(), "unified worker-drop diff")

            def changed(kind: str) -> None:
                with patch.dict(globals_, time=SimpleNamespace(sleep=Mock(side_effect=AssertionError("must exit immediately")))):
                    code, diff = execute(watcher())
                require(code == 0 and f"+{kind} " in diff, f"immediate {kind} diff: {diff}")
                require(execute(watcher("--once")) == (1, ""), "diff persisted for clean re-arm")

            drops[0]["revision"] = 2
            save_drops()
            changed("drop")
            item["status"] = "done"
            save_board()
            changed("item")
            reports.update(count=1, latest={"id": "submission-1", "decision_status": "awaiting_review"})
            detail["selected"] = {"text": "worker report", "revision": "abc"}
            changed("report")
            # A report text change also wakes even with an unchanged summary.
            detail["selected"]["text"] = "corrected report"
            changed("report")
            git("commit", "-q", "--allow-empty", "-m", "branch moved")
            changed("branch")
            agents["worker"]["lease_expires_at"] = old_stamp
            agents["worker"]["last_seen"] = module["now_iso"]()
            save_agents()
            changed("presence")
            for transition in ("dead", "stopped"):
                agents["worker"].pop("dead", None)
                agents["worker"][transition] = True
                save_agents()
                changed("presence")

            # Unselected workers cannot wake this Lead just by changing a
            # shared board or a peer record.
            foreign["status"] = "done"
            save_board()
            agents["foreign"]["last_seen"] = module["now_iso"]()
            agents["foreign"]["stopped"] = False
            save_agents()
            drops.append({"id": "drp-foreign", "owner": "foreign", "for_agent_id": "other", "revision": 1})
            save_drops()
            require(execute(watcher("--once")) == (1, ""), "foreign activity excluded")
            drops[-1]["for_agent_id"] = store.agent_id
            save_drops()
            changed("drop")

            item.update(claimed_by="replacement-manna", claim_token_hash="sha256:replacement")
            agents["replacement"] = {"agent_id": "replacement", "last_seen": module["now_iso"](),
                                     "lease_expires_at": "2999-01-01T00:00:00Z",
                                     "manna": {"session": "replacement-manna", "proof": "sha256:replacement"}}
            save_board()
            save_agents()
            changed("presence")
            drops[0]["revision"] = 3
            save_drops()
            require(execute(watcher("--once")) == (1, ""), "old claimant no longer watched")
            drops.append({"id": "drp-replacement", "owner": "replacement", "revision": 1})
            save_drops()
            args = watcher("--once").args
            args.json = True
            code, out = execute(Watch(store, args))
            require(code == 0 and json.loads(out)["changed"], "JSON diff mode")

            # The renewal interval is enforced under the store lock, even
            # when another watch scope starts between two cycles.
            tick = module["parse_iso"](json.loads(store.agents_path.read_text())["agents"][store.agent_id]["last_seen"])
            with patch.dict(globals_, now=lambda: tick + timedelta(seconds=179)):
                before = store.agents_path.read_bytes()
                store.register_self(watch=True)
                require(store.agents_path.read_bytes() == before, "no renewal before 180 seconds")
            with patch.dict(globals_, now=lambda: tick + timedelta(seconds=181)):
                store.register_self(watch=True)
                require(store.agents_path.read_bytes() != before, "renewal after 180 seconds")
                after = json.loads(store.agents_path.read_text())["agents"]
                require(all(after[key] == value for key, value in agents.items() if key != store.agent_id), "renewal leaves every foreign row intact")

            baseline_bytes = initialized.path.read_bytes()
            with patch.dict(globals_, manna_json=lambda *a, **k: (None, "board read failed")):
                try:
                    execute(watcher("--once"))
                    raise AssertionError("failed report reads must refuse")
                except module["CoordinationRefused"] as exc:
                    require(exc.reason == "watch_unavailable", str(exc))
            require(initialized.path.read_bytes() == baseline_bytes, "failed read preserves baseline")
            with module["file_lock"](initialized.path.with_suffix(".lock")):
                try:
                    execute(watcher("--once"))
                    raise AssertionError("duplicate watcher must refuse")
                except module["CoordinationRefused"] as exc:
                    require(exc.reason == "watch_busy", str(exc))
            agents[store.agent_id]["stopped"] = True
            save_agents()
            before = store.agents_path.read_bytes()
            try:
                execute(watcher("--once"))
                raise AssertionError("departed SELF must refuse")
            except module["IdentityRefused"]:
                pass
            require(store.agents_path.read_bytes() == before, "watch never revives departed SELF")
        require(len(reads) > 10, "every sample refreshed canonical item reports")
        require("Wake mode: standalone" in store.watch_guidance({"role": "overseer"}), "overseer gets law")
        item["status"] = "in_progress"
        save_board()
        require("Wake mode: standalone" in store.watch_guidance({}), "active claims surface law")
        item["status"] = "done"
        save_board()
        require("Wake mode: standalone" in store.watch_guidance({}), "quiet builder sees standalone physics")

        # The watch-only identity gate refuses before minting a fallback.
        with patch.dict(os.environ, {key: "" for key in THREAD_ENV_KEYS}):
            identity_dir = root / "no-identity"
            try:
                module["derive_identity"](identity_dir, anchor, require_session=True)
                raise AssertionError("watch must not invent SELF")
            except module["IdentityRefused"]:
                pass
            require(not identity_dir.exists(), "refused identity never mints a session")

        # Legacy worker metadata is observed without ever invoking git in
        # the linked checkout. Explicit board paths cannot name that checkout.
        worker_checkout = root / "linked-worker"
        git("worktree", "add", "-q", "--detach", str(worker_checkout))
        metadata = Path((worker_checkout / ".git").read_text().strip().removeprefix("gitdir: "))
        module["durable_json"](metadata / "agent-do/coord/drops.json", {"drops": [
            {"id": "drp-linked", "owner": "unknown", "for_agent_id": store.agent_id, "revision": 1}]})
        original_git = globals_["git_output"]
        original_branch = globals_["watch_branch_sha"]
        called: list[Path] = []

        def checked_git(cwd: Path, *args: str) -> str | None:
            require(cwd != worker_checkout, "no command in worker checkout")
            called.append(cwd)
            return original_git(cwd, *args)

        def checked_branch(cwd: Path, branch: str) -> str | None:
            require(cwd != worker_checkout, "no branch read in worker checkout")
            called.append(cwd)
            return original_branch(cwd, branch)

        with patch.dict(globals_, git_output=checked_git, watch_branch_sha=checked_branch):
            args = module["parser"]().parse_args(["watch", "--boards", str(project)])
            no_items = Watch(store, args)
            require(any("drp-linked" in line for line in no_items.snapshot()), "legacy linked metadata observed")
            try:
                args.boards = str(worker_checkout)
                Watch(store, args)
                raise AssertionError("worker checkout is not a canonical board root")
            except module["CoordinationRefused"] as exc:
                require(exc.reason == "invalid_watch", str(exc))
            nested = worker_checkout / "nested"
            nested.mkdir()
            try:
                args.boards = str(nested)
                Watch(store, args)
                raise AssertionError("worker subdirectory is not a canonical board root")
            except module["CoordinationRefused"] as exc:
                require(exc.reason == "invalid_watch", str(exc))
        require(called and all(path == project for path in called), "all watcher git commands stay at canonical root")

        other = root / "other-board"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        args = module["parser"]().parse_args(["watch", "--boards", f"{project},{other}"])
        multi = Watch(store, args)
        require(len(multi.boards) == 2 and multi.path != no_items.path, "multiple boards have a distinct baseline scope")
        require(any(str(other) in line for line in multi.snapshot()), "both board branch sets observed")
    print("  ok: watcher baseline, quiet wait, four signal classes, reassignment, foreign isolation, SELF lease and fail-closed reads", flush=True)


def test_legacy_watch_cache_migration(tmp: Path, base: dict[str, str]) -> None:
    project = make_project(tmp, "watch-cache-migration")
    env = live_env(clean_env(base))
    env["HOME"] = str(tmp / "watch-cache-home")
    env["AGENT_DO_HOME"] = str(Path(env["HOME"]) / ".agent-do")
    env["MANNA_OPERATOR"] = "0"
    env["GIT_CEILING_DIRECTORIES"] = str(tmp)
    thread = hashlib.sha256(b"watch-cache-migration").hexdigest()[:32]
    env["CODEX_THREAD_ID"] = thread
    env["MANNA_SESSION_ID"] = f"codex-{thread[:16]}"
    env["MANNA_SESSION_TOKEN"] = "isolated-watch-cache-migration-fixture-token-0001"
    Path(env["HOME"]).mkdir()

    run(["git", "config", "user.email", "fixture@example.invalid"], cwd=project, env=env)
    run(["git", "config", "user.name", "fixture"], cwd=project, env=env)
    run(["git", "commit", "--allow-empty", "-qm", "base"], cwd=project, env=env)

    # Populate genuine legacy .git/agent-do/coord/ including watch/<sha256>.json
    # and watch/<sha256>.lock before initializing the Manna board.
    touched = coord_json(["touch"], cwd=project, env=env)
    legacy_root = Path(touched["coord_root"])
    require(legacy_root == (project / ".git/agent-do/coord").resolve(), f"expected legacy coord root: {legacy_root}")
    watch_init = coord_json(["watch", "--init-baseline"], cwd=project, env=env)
    baseline_path = Path(watch_init["baseline"])
    lock_path = baseline_path.with_suffix(".lock")
    require(baseline_path.parent == legacy_root / "watch", f"expected watch cache dir: {baseline_path}")
    require(baseline_path.is_file() and lock_path.is_file(), "expected watch .json and .lock files")
    baseline_bytes = baseline_path.read_bytes()

    # Add a linked worktree with an empty legacy watch/ directory to cover both
    # populated and empty watch caches during preflight and cutover.
    linked = tmp / "watch-cache-linked"
    require(run(["git", "worktree", "add", "-q", "-b", "linked", str(linked)], cwd=project, env=env).returncode == 0, "add linked worktree")
    linked_git = Path((linked / ".git").read_text().strip().removeprefix("gitdir: "))
    if not linked_git.is_absolute():
        linked_git = (linked / linked_git).resolve()
    linked_watch = linked_git / "agent-do/coord/watch"
    linked_watch.mkdir(parents=True)

    require(manna(["init"], cwd=project, env=env).returncode == 0, "init board after legacy watch run")

    def assert_watch_refused(label: str, expected_files: list[str] = ["watch"]) -> None:
        inspected = coord_json(["project", "inspect"], cwd=project, env=env)
        preflight = inspected["preflight"]
        require(
            preflight["ready"] is False
            and preflight.get("reason") == "unsupported_schema"
            and preflight.get("files") == expected_files,
            f"{label}: expected unsupported_schema preflight for {expected_files}, got {preflight}",
        )
        refused = coord(["project", "migrate", "--operation", f"refuse-{label}", "--json"], cwd=project, env=env)
        require(refused.returncode == 2, f"{label}: expected migrate exit 2, got {refused.returncode}: {refused.stdout}")
        payload = json.loads(refused.stdout)
        require(
            payload.get("reason") == "unsupported_schema" and payload.get("files") == expected_files,
            f"{label}: expected unsupported_schema files={expected_files}, got {payload}",
        )
        require(not (project / ".git/agent-do/coord-project.json").exists(), f"{label}: refused cutover must leave no manifest")

    # 1. Unexpected non-.json/.lock file inside watch/ refuses.
    bad_file = legacy_root / "watch/unexpected.bin"
    bad_file.write_bytes(b"\x00\x01")
    assert_watch_refused("unexpected-file")
    bad_file.unlink()

    # 2. Subdirectory inside watch/ refuses.
    bad_subdir = legacy_root / "watch/subdir"
    bad_subdir.mkdir()
    assert_watch_refused("watch-subdir")
    bad_subdir.rmdir()

    # 3. Symlink inside watch/ refuses even if named *.json.
    outside_json = tmp / "outside.json"
    outside_json.write_text("{}")
    bad_symlink = legacy_root / "watch/symlink.json"
    bad_symlink.symlink_to(outside_json)
    assert_watch_refused("watch-child-symlink")
    bad_symlink.unlink()

    # 4. Symlinked top-level watch directory refuses.
    moved_watch = tmp / "watch-moved"
    (legacy_root / "watch").rename(moved_watch)
    (legacy_root / "watch").symlink_to(moved_watch, target_is_directory=True)
    assert_watch_refused("watch-dir-symlink")
    (legacy_root / "watch").unlink()
    moved_watch.rename(legacy_root / "watch")

    # 5. Any other top-level directory still refuses even if it holds only .json files.
    other_dir = legacy_root / "other"
    other_dir.mkdir()
    (other_dir / "state.json").write_text("{}")
    assert_watch_refused("other-top-dir", ["other"])
    (other_dir / "state.json").unlink()
    other_dir.rmdir()

    # 6. Clean watch/ cache passes preflight and migrates cleanly with intact backup.
    ready = coord_json(["project", "inspect"], cwd=project, env=env)
    require(ready["preflight"] == {"ready": True}, f"expected preflight ready with watch cache: {ready}")

    migrated = coord_json(["project", "migrate", "--operation", "test-watch-cutover"], cwd=project, env=env)
    require(migrated["migration"]["phase"] == "active", f"expected active migration phase: {migrated}")
    authority_id = migrated["project"]["authority_id"]
    require(isinstance(authority_id, str) and authority_id.startswith("authority-"), f"expected authority_id: {migrated}")

    sources_by_path = {Path(row["path"]).resolve(): Path(row["backup"]) for row in migrated["migration"]["sources"]}
    primary_backup = sources_by_path[legacy_root]
    require((primary_backup / "watch" / baseline_path.name).read_bytes() == baseline_bytes, "watch baseline json preserved in backup")
    require((primary_backup / "watch" / lock_path.name).is_file(), "watch lock file preserved in backup")
    linked_backup = sources_by_path[linked_watch.parent.resolve()]
    require((linked_backup / "watch").is_dir(), "empty watch directory preserved in linked backup")
    print("  ok: legacy coord/watch baseline cache passes inspect/migrate and archives intact; unexpected watch entries fail closed", flush=True)


def test_authority_device_renumber(tmp: Path, base: dict[str, str]) -> None:
    project, left, right, a, b, item, _ = canonical_fixture(tmp, base, "device-renumber")
    coord_json(["project", "migrate", "--operation", "device-renumber"], cwd=project, env=a)
    path = project / ".git/agent-do/coord-project.json"
    pristine = json.loads(path.read_text())
    shifted = json.loads(json.dumps(pristine))
    shifted["local_authority"]["device"] += 1
    path.write_text(json.dumps(shifted))
    coord_json(["project", "inspect"], cwd=left, env=a)
    require(json.loads(path.read_text()) == pristine, "device-only drift must atomically heal")
    module = runpy.run_path(str(ROOT / "tools/agent-coord"))
    manifest = module["project_manifest"]
    layout = module["project_layout"](project)
    path.write_text(json.dumps(shifted))
    import errno
    with patch.dict(manifest.__globals__, durable_json=Mock(side_effect=OSError(errno.EROFS, "read-only fixture"))):
        require(manifest(layout, authority_locked=True)["local_authority"] == pristine["local_authority"], "read-only store still identifies the same authority")
    require(json.loads(path.read_text()) == shifted, "read-only repair must preserve disk bytes")
    real_lock = manifest.__globals__["file_lock"]
    def concurrent_suspension(lock_path, **kwargs):
        changed = json.loads(path.read_text())
        changed.update(phase="suspended", resume_phase="active")
        path.write_text(json.dumps(changed))
        return real_lock(lock_path, **kwargs)
    with patch.dict(manifest.__globals__, file_lock=concurrent_suspension):
        require(manifest(layout)["phase"] == "suspended", "refresh must re-read concurrent project changes under the lock")
    require(json.loads(path.read_text())["phase"] == "suspended", "device repair must preserve concurrent suspension")
    for field in ("host", "uid", "common_dir", "inode"):
        wrong = json.loads(json.dumps(shifted))
        old = wrong["local_authority"][field]
        wrong["local_authority"][field] = old + 1 if isinstance(old, int) else old + "-moved"
        path.write_text(json.dumps(wrong))
        result = coord(["project", "inspect", "--json"], cwd=left, env=a)
        require(result.returncode == 2 and json.loads(result.stdout)["reason"] == "authority_unavailable", f"{field} mismatch must fail closed: {result.stdout}")
        require(json.loads(path.read_text()) == wrong, "refusal must preserve manifest")
    path.write_text(json.dumps(pristine))
    print("  ok: device-only renumber heals; host, uid, common_dir and inode mismatch refuse", flush=True)


def test_authority_same_inode_rename(tmp: Path, base: dict[str, str]) -> None:
    import errno

    project, left, right, a, b, _, _ = canonical_fixture(tmp, base, "inode-rename")
    coord_json(["project", "migrate", "--operation", "inode-rename"], cwd=project, env=a)
    actor = coord_json(["touch"], cwd=project, env=a)["agent_id"]
    coord_json(["touch"], cwd=project, env=b)
    coord_json(["pulse", "record", "--session", b["CODEX_THREAD_ID"], "--status", "working",
                "--updated-at", iso_ago(0)], cwd=project, env=b)
    old_common = project / ".git"
    original = (old_common / "agent-do/coord-project.json").read_bytes()
    pristine = json.loads(original)
    copied = tmp / "copied-authority"
    shutil.copytree(project, copied)
    copied_manifest = copied / ".git/agent-do/coord-project.json"
    result = coord(["project", "inspect", "--json"], cwd=copied, env=a)
    require(result.returncode == 2 and json.loads(result.stdout)["reason"] == "authority_unavailable", "copied inode must refuse")
    require(copied_manifest.read_bytes() == original, "copy refusal preserves exact manifest bytes")

    renamed = tmp / "renamed-authority"
    project.rename(renamed)
    repaired = run(["git", "worktree", "repair"], cwd=renamed, env=a)
    require(repaired.returncode == 0, repaired.stderr)
    module = runpy.run_path(str(ROOT / "tools/agent-coord"))
    manifest = module["project_manifest"]
    layout = module["project_layout"](renamed)
    path = renamed / ".git/agent-do/coord-project.json"
    new_archive = layout.common_dir / "agent-do/coord-migrations" / pristine["migration_id"]

    def assert_rehomed(record):
        require(record["local_authority"] == module["local_authority"](layout), "current store identity")
        require(record["snapshot"] == str(new_archive / "snapshot.json"), "snapshot rehomed")
        for index, source in enumerate(record["sources"]):
            relative = Path(pristine["sources"][index]["path"]).relative_to(old_common)
            require(source["path"] == str(layout.common_dir / relative), "source rehomed")
            require(source["backup"] == str(new_archive / f"original-{index}"), "backup rehomed")
        require(record["authority_id"] == pristine["authority_id"], "authority identity preserved")

    def assert_refused(reason):
        before = path.read_bytes()
        try:
            manifest(layout)
        except module["CoordinationRefused"] as exc:
            require(exc.reason == reason, f"expected {reason}, got {exc.reason}")
        else:
            raise AssertionError(f"expected {reason}")
        require(path.read_bytes() == before, "refusal must preserve exact manifest bytes")

    # A new directory, dangling symlink or foreign symlink at the old name
    # cannot prove that the original store moved here.
    old_common.mkdir(parents=True)
    assert_refused("authority_unavailable")
    old_common.rmdir()
    for target in (tmp / "missing-store", copied / ".git"):
        old_common.symlink_to(target, target_is_directory=True)
        assert_refused("authority_unavailable")
        old_common.unlink()
    project.rmdir()

    for field in ("snapshot", "source_path", "backup", "common_dir"):
        changed = json.loads(original)
        if field == "source_path":
            changed["sources"][0]["path"] = str(layout.common_dir / "agent-do/coord")
        elif field == "backup":
            changed["sources"][0]["backup"] = str(new_archive / "original-0")
        elif field == "common_dir":
            changed["local_authority"]["common_dir"] = "relative-store"
        else:
            changed[field] = str(new_archive / "snapshot.json")
        path.write_text(json.dumps(changed))
        assert_refused("authority_unavailable")
    path.write_bytes(original)
    snapshot = new_archive / "snapshot.json"
    snapshot_bytes = snapshot.read_bytes()
    snapshot.write_bytes(b"corrupt")
    assert_refused("invalid_state")
    snapshot.unlink()
    assert_refused("invalid_state")
    snapshot.write_bytes(snapshot_bytes)
    changed = json.loads(original)
    changed["board_id"] = "mb-" + "0" * 32
    path.write_text(json.dumps(changed))
    assert_refused("project_changed")
    path.write_bytes(original)

    # Both lock acquisition and persistence can be unavailable on a read.
    for unavailable in (errno.EROFS, errno.EACCES, errno.EPERM, errno.EAGAIN):
        for operation in ("file_lock", "durable_json"):
            with patch.dict(manifest.__globals__, {operation: Mock(side_effect=OSError(unavailable, "fixture"))}):
                assert_rehomed(manifest(layout))
            require(path.read_bytes() == original, "read-only/locked recovery preserves disk bytes")

    # A samefile alias is safe; keep the archive bytes immutable.
    project.symlink_to(renamed, target_is_directory=True)
    assert_rehomed(manifest(layout))
    project.unlink()
    require(snapshot.read_bytes() == snapshot_bytes, "snapshot evidence stays immutable")

    for command, cwd in ((["project", "inspect"], left), (["status"], right),
                         (["role", "set", "builder", "--territory", "src"], renamed),
                         (["touch"], renamed), (["peers"], left)):
        path.write_bytes(original)
        coord_json(command, cwd=cwd, env=a)
        assert_rehomed(json.loads(path.read_text()))
    coord_json(["touch"], cwd=renamed, env=a)
    agents = json.loads((layout.common_dir / "agent-do/coord-canonical/agents.json").read_text())["agents"]
    require(agents[actor]["project_root"] == str(renamed), "touch refreshes project root")
    require(agents[actor]["checkout"] == {"id": str(layout.common_dir), "root": str(renamed)}, "touch refreshes checkout")
    require(any(row.get("project_root") == str(project) for row in agents.values()), "historical peer paths remain readable")

    # Rename plus device renumber must re-read concurrent lifecycle changes.
    shifted = json.loads(original)
    shifted["local_authority"]["device"] += 1
    path.write_text(json.dumps(shifted))
    real_lock = manifest.__globals__["file_lock"]
    def concurrent_suspension(lock_path, **kwargs):
        changed = json.loads(path.read_text())
        changed.update(phase="suspended", resume_phase="active")
        path.write_text(json.dumps(changed))
        return real_lock(lock_path, **kwargs)
    with patch.dict(manifest.__globals__, file_lock=concurrent_suspension):
        assert_rehomed(manifest(layout))
    require(json.loads(path.read_text())["phase"] == "suspended", "rename preserves concurrent suspension")
    print("  ok: same-inode rename heals across linked worktrees; replicas, incoherent paths and damaged snapshots refuse", flush=True)


def main() -> int:
    test_watch()
    test_pulse_notifications()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp).resolve()
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        env_base = dict(os.environ)
        env_base["AGENT_DO_HOME"] = str(fake_home)

        test_authority_device_renumber(tmp_path, env_base)
        test_authority_same_inode_rename(tmp_path, env_base)
        test_legacy_watch_cache_migration(tmp_path, env_base)
        test_automatic_shared_storage(tmp_path, env_base)
        test_completed_worker_claim_lifecycle(tmp_path, env_base)

        test_canonical_bell_consumption(tmp_path, env_base)
        test_canonical_release_authority(tmp_path, env_base)
        test_canonical_operator_release(tmp_path, env_base)
        test_canonical_migration_reconciliation(tmp_path, env_base)
        test_multi_worktree_list_and_retired_claim_migration(tmp_path, env_base)
        test_canonical_path_and_advisory_edges(tmp_path, env_base)
        test_canonical_board_guards(tmp_path, env_base)

        test_canonical_project_and_reservations(tmp_path, env_base)
        test_canonical_migration_recovery(tmp_path, env_base)

        test_identity(tmp_path, env_base)
        test_explicit_pin_without_runtime(tmp_path, env_base)
        test_presence(tmp_path, env_base)
        test_roles_territory(tmp_path, env_base)
        test_guard(tmp_path, env_base)
        test_structured_focus(tmp_path, env_base)
        test_isolation_nudge(tmp_path, env_base)
        test_drops_and_history(tmp_path, env_base)
        test_drop_lifecycle(tmp_path, env_base)
        test_assignment_targeting(tmp_path, env_base)
        test_assignment_ambiguity(tmp_path, env_base)
        test_assignment_turnover(tmp_path, env_base)
        test_wake_runtime_coverage(tmp_path, env_base)
        test_doorbell_runtime_boundaries(tmp_path, env_base)
        test_wake_contract(tmp_path, env_base)
        test_wake_fixtures()
        test_pulse(tmp_path, env_base)
        test_explicit_pulse(tmp_path, env_base)
        test_v1_migration(tmp_path, env_base)
        test_agent_process_anchor(tmp_path, env_base)
        test_liveness_dead_records_prune(tmp_path, env_base)
        test_doorbell_ledger(tmp_path, env_base)
        test_doorbell_degradation(tmp_path, env_base)
        test_doorbell_concurrency_and_wiring(tmp_path, env_base)

    print("coord v2 tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

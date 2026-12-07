#!/usr/bin/env python3
"""The SessionEnd hook leaves the session it retired retired (mn-1d4f4b).

`hooks/claude/agent-do-coord-stop.sh` runs `coord stop` and then
`manna reconcile --fix --only dead_claim,blocker_desync --write-drift`. When
the board holds an in-progress claim, reconcile asks coord about its claimant,
and it asks in the ending session's environment. That read used to be an
ordinary `coord peers`, and an ordinary `coord peers` registers its caller
before it lists anyone: it renews the caller's lease and, called from a
verified process the record does not carry, clears its retirement. The second
review of mn-5eb799 printed `stopped=True` after `coord stop` and
`stopped=None` after the reconcile; a session that had ended read present
until its lease ran out or its process was verified gone.

A guard added on 2026-11-24 (dcd6f2f) keeps a retired record retired when the
caller's anchor is the one already on the record, which covers the ordinary
session and nothing else. Measured on 3caaf6c before this item's change, the
hook's reconcile still:

  - revived a session whose only record was the one `coord stop` wrote;
  - revived a session last registered from another verified process;
  - created a coord store, with a present record for the ending process, in a
    project that had a board and no coord store;
  - renewed the lease of any live session that ran reconcile.

Reconcile's coord read is now an observation (`coord peers --observe`): coord
identifies no caller and writes nothing. Every probe here runs the real hook,
the real manna and the real coord in a throwaway estate, the hook the way the
runtime runs it: beneath a process named `claude`, in that process's session,
with the payload on stdin.

Scenarios:
  1. the ordinary session: retired after the hook, nothing on its record but
     what `coord stop` writes; the reconcile still does its work in the same
     run (a verifiably dead lane's claim is released, a live lane's kept, and
     the ending session's own claim is released because coord says retired)
  2. a session whose only record is the one `coord stop` writes
  3. a session last registered from another verified process: retired after
     the hook, and its own claim released as in the ordinary case
  4. a project with a board and no coord store keeps none
  5. a live session that runs reconcile or assess is not renewed by it
  6. `coord peers --observe` itself: writes nothing, identifies nobody, marks
     no row current, answers what an identified read answers, creates no
     store; the identified `peers` still registers its caller
  7. an agent-coord that does not know `--observe` refuses the read; manna
     reports the check skipped, releases nothing, and never retries without
     the flag

Everything exercised is this tree's: PATH leads with it, so the dispatcher the
hook finds and the coord manna reads are the ones beside this file. Nothing
here touches the developer's repositories, $HOME, tmux or any session.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COORD_STOP = ROOT / "hooks" / "claude" / "agent-do-coord-stop.sh"

# The identity suite's fixtures are loaded as a library. Its hooks-under-test
# override would point SessionStart at another tree; this suite is about one
# tree's hook, manna and coord together.
os.environ.pop("AGENT_DO_HOOKS_UNDER_TEST", None)
_spec = importlib.util.spec_from_file_location("identity_suite_fixtures", ROOT / "tests" / "test_session_identity_inheritance.py")
assert _spec is not None and _spec.loader is not None
suite = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(suite)
fx = suite.fx

HOOK_ONLY = "dead_claim,blocker_desync"
# Every field `coord stop` writes (tools/agent-coord, CoordStore.stop). Anything
# else that differs on a record after the hook was written by something else.
STOP_WRITES = {"last_seen", "stopped", "stopped_at", "stop_note"}
STOP_NOTE = "session ended"

FAILURES: list[str] = []
ANCHORS: list[subprocess.Popen] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {label}")
    if not condition:
        FAILURES.append(f"{label}: {detail}" if detail else label)


def anchor_process() -> subprocess.Popen:
    """A process coord can verify, alive until the suite ends it: it has no lifetime of its own for a slow run to outlast."""
    proc = subprocess.Popen(["tail", "-f", "/dev/null"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ANCHORS.append(proc)
    return proc


def lane(base: dict[str, str], name: str) -> fx.Session:
    """Another worker: a pinned identity on a pipe, anchored to a process the fixture owns."""
    return fx.Session(base, name, anchor=anchor_process())


def claim_bound(estate: fx.Estate, worker: fx.Session, title: str) -> tuple[str, dict, str]:
    """Create and claim an item, then bind the worker's coord record to the claim; returns (item, row, coord agent id)."""
    item = estate.create(title)
    row = estate.claim(item, worker)
    touched = fx.coord_json(["touch"], cwd=estate.primary, env=worker.env)
    fx.require(
        (touched.get("manna") or {}).get("proof") == row["claim_token_hash"],
        f"setup: coord touch binds {worker.name}'s claim proof: {touched.get('manna')}",
    )
    return item, row, touched["agent_id"]


def coord_dir(estate: fx.Estate) -> Path:
    common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], cwd=estate.primary, text=True).strip()
    control = (estate.primary / common).resolve() / "agent-do"
    return control / ("coord-canonical" if (control / "coord-project.json").exists() else "coord")


def store_fingerprint(estate: fx.Estate) -> dict[str, str]:
    """Every file in the coord store by name and content, so "wrote nothing" is a comparison and not a sample."""
    root = coord_dir(estate)
    if not root.is_dir():
        return {}
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def record(estate: fx.Estate, agent_id: str) -> dict | None:
    return suite.records(estate).get(agent_id)


def unstopped(rec: dict | None) -> dict | None:
    """A record without the fields `coord stop` writes."""
    if rec is None:
        return None
    return {key: value for key, value in rec.items() if key not in STOP_WRITES}


def status_read_by(estate: fx.Estate, reader: fx.Session, agent_id: str) -> str:
    """How another session's own identified read classifies a record."""
    peers = fx.coord_json(["peers", "--all"], cwd=estate.primary, env=reader.env)["peers"]
    row = next((peer for peer in peers if peer["agent_id"] == agent_id), None)
    return row["status"] if row else "absent"


def drift_file(estate: fx.Estate) -> Path:
    return estate.primary / ".manna" / "drift.yaml"


def session_end(session, estate: fx.Estate) -> subprocess.CompletedProcess[str]:
    """Run the real SessionEnd hook the way the runtime runs a hook: in the runtime's own session, payload on stdin."""
    drift_file(estate).unlink(missing_ok=True)
    payload = {"cwd": str(estate.primary), "session_id": session.session_id, "hook_event_name": "SessionEnd", "reason": "other"}
    return session.run(["bash", str(COORD_STOP)], stdin=json.dumps(payload), env=session.hook_env(), cwd=estate.primary, hook=True)


def hook_ran_clean(label: str, proc: subprocess.CompletedProcess[str], estate: fx.Estate) -> None:
    check(f"{label}: the hook exits 0 and prints nothing", proc.returncode == 0 and not proc.stdout.strip(), f"{proc.returncode} {proc.stdout!r} {proc.stderr!r}")
    # The reconcile step is the one under test. Its drift file is the receipt
    # that it finished inside the hook's bound: without it every "still
    # stopped" below would pass because nothing ran.
    check(f"{label}: the hook's reconcile ran to completion (it wrote drift.yaml)", drift_file(estate).is_file(), "no .manna/drift.yaml after the hook")


def released(estate: fx.Estate, item: str) -> bool:
    row = estate.row(item)
    return row["status"] == "open" and not row.get("claimed_by") and not row.get("claim_token_hash")


def kept(estate: fx.Estate, item: str, before: dict) -> bool:
    row = estate.row(item)
    return row["status"] == "in_progress" and row.get("claimed_by") == before["claimed_by"] and row.get("claim_token_hash") == before["claim_token_hash"]


def age_record(estate: fx.Estate, agent_id: str, *, seconds: int) -> dict:
    """Move one record's `last_seen` and lease back in the throwaway store, so a renewal cannot hide inside one second."""
    path = coord_dir(estate) / "agents.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    agents = data.get("agents")
    fx.require(isinstance(agents, dict) and agent_id in agents, f"setup: the coord store carries {agent_id}: {sorted((agents or {}).keys())}")
    then = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    agents[agent_id]["last_seen"] = then
    agents[agent_id]["lease_expires_at"] = then
    path.write_text(json.dumps(data), encoding="utf-8")
    return dict(agents[agent_id])


def test_ordinary_session(root: Path, base: dict[str, str]) -> None:
    label = "ordinary session"
    estate = fx.Estate(root, "ordinary", base, enable=False)
    reader = lane(base, "reader-one")
    live = lane(base, "live-lane-one")
    live_item, live_row, _ = claim_bound(estate, live, "held by a live lane")
    dead = lane(base, "dead-lane-one")
    dead_item, _, dead_agent = claim_bound(estate, dead, "held by a lane whose process ends")
    dead.kill()

    session = suite.Runtime(base, root, suite.new_id())
    started = session.session_start(estate.primary)
    fx.require(started.returncode == 0, f"setup: SessionStart exits 0: {started.stderr}")
    agent = suite.coord_agent(session.session_id)
    own_item = estate.create("held by the session that ends")
    claimed = session.shell([fx.MANNA, "claim", own_item], estate.primary)
    fx.require(claimed.returncode == 0, f"setup: the session claims its own item: {claimed.stderr or claimed.stdout}")
    own_row = estate.row(own_item)
    bound = session.shell_json([fx.COORD, "touch"], estate.primary)
    fx.require((bound.get("manna") or {}).get("proof") == own_row["claim_token_hash"], f"setup: the session's record is bound to its claim: {bound.get('manna')}")

    before = record(estate, agent)
    check(f"{label}: SessionStart registered the session and it reads active", before is not None and status_read_by(estate, reader, agent) == "active", repr(before))
    check(f"{label}: coord verifies the dead lane's process gone before the hook", status_read_by(estate, reader, dead_agent) == "dead")

    proc = session_end(session, estate)
    hook_ran_clean(label, proc, estate)
    after = record(estate, agent) or {}
    check(f"{label}: the record is still stopped after the hook", after.get("stopped") is True and after.get("stop_note") == STOP_NOTE, repr(after))
    check(f"{label}: another session reads it stopped", status_read_by(estate, reader, agent) == "stopped")
    check(f"{label}: nothing on the record changed but what `coord stop` writes", unstopped(after) == unstopped(before), f"{unstopped(after)} vs {unstopped(before)}")
    # The same reconcile still does its work, from the same observation.
    check(f"{label}: the hook's reconcile released the verifiably dead lane's claim", released(estate, dead_item), repr(estate.row(dead_item)))
    check(f"{label}: and kept the live lane's claim", kept(estate, live_item, live_row), repr(estate.row(live_item)))
    own_after = estate.row(own_item)
    check(f"{label}: the ending session's own claim is released, because coord says it retired", released(estate, own_item), repr(own_after))
    check(f"{label}: and its item is not marked done", own_after["status"] != "done", repr(own_after))
    session.stop()


def test_only_record_is_the_one_stop_writes(root: Path, base: dict[str, str]) -> None:
    label = "no record until `coord stop`"
    estate = fx.Estate(root, "firstrecord", base, enable=False)
    reader = lane(base, "reader-two")
    dead = lane(base, "dead-lane-two")
    dead_item, _, _ = claim_bound(estate, dead, "held by a lane whose process ends")
    dead.kill()

    # A session that never reached coord in this project: no SessionStart
    # registration, no coord command from its shells.
    session = suite.Runtime(base, root, suite.new_id())
    agent = suite.coord_agent(session.session_id)
    check(f"{label}: the session has no coord record before it ends", record(estate, agent) is None, repr(record(estate, agent)))

    proc = session_end(session, estate)
    hook_ran_clean(label, proc, estate)
    after = record(estate, agent) or {}
    check(f"{label}: the record `coord stop` wrote is still stopped after the hook", after.get("stopped") is True, repr(after))
    check(f"{label}: another session reads it stopped", status_read_by(estate, reader, agent) == "stopped")
    check(
        f"{label}: it carries no lease and no process anchor: nothing registered it",
        not any(key in after for key in ("lease_expires_at", "pid", "pid_start", "anchor", "anchor_verified")),
        repr(after),
    )
    check(f"{label}: the hook's reconcile still released the verifiably dead lane's claim", released(estate, dead_item), repr(estate.row(dead_item)))
    session.stop()


def test_last_registered_from_another_process(root: Path, base: dict[str, str]) -> None:
    label = "last registered from another verified process"
    estate = fx.Estate(root, "otheranchor", base, enable=False)
    reader = lane(base, "reader-three")
    live = lane(base, "live-lane-three")
    live_item, live_row, _ = claim_bound(estate, live, "held by a live lane")

    session = suite.Runtime(base, root, suite.new_id())
    started = session.session_start(estate.primary)
    fx.require(started.returncode == 0, f"setup: SessionStart exits 0: {started.stderr}")
    agent = suite.coord_agent(session.session_id)
    own_item = estate.create("held by the session that ends")
    claimed = session.shell([fx.MANNA, "claim", own_item], estate.primary)
    fx.require(claimed.returncode == 0, f"setup: the session claims its own item: {claimed.stderr or claimed.stdout}")
    own_row = estate.row(own_item)
    bound = session.shell_json([fx.COORD, "touch"], estate.primary)
    fx.require((bound.get("manna") or {}).get("proof") == own_row["claim_token_hash"], f"setup: the session's record is bound to its claim: {bound.get('manna')}")
    # The session's last registration comes from a call pinned to a process of
    # its own, which coord verifies. The hook then runs beneath the runtime:
    # to coord that is a different verified process, the one case in which an
    # ordinary coord call is allowed to resume a retired record.
    pin = anchor_process()
    pinned_env = dict(
        session.launch_env,
        AGENT_DO_COORD_SESSION=session.session_id,
        AGENT_DO_COORD_PID=str(pin.pid),
        AGENT_DO_COORD_PID_START=fx.lstart(pin.pid),
    )
    touched = session.run([fx.COORD, "touch", "--json"], cwd=estate.primary, env=pinned_env)
    fx.require(touched.returncode == 0, f"setup: the pinned call registers: {touched.stderr or touched.stdout}")
    before = record(estate, agent) or {}
    check(f"{label}: the record carries the pinned process, verified", before.get("pid") == pin.pid and before.get("anchor_verified") is True, repr(before))
    check(
        f"{label}: and is still bound to the session's claim",
        ((before.get("manna") or {}).get("proof")) == own_row["claim_token_hash"],
        repr(before.get("manna")),
    )

    proc = session_end(session, estate)
    hook_ran_clean(label, proc, estate)
    after = record(estate, agent) or {}
    check(f"{label}: the record is still stopped after the hook", after.get("stopped") is True and after.get("stop_note") == STOP_NOTE, repr(after))
    check(f"{label}: another session reads it stopped", status_read_by(estate, reader, agent) == "stopped")
    check(f"{label}: the anchor on the record is the one it had", after.get("pid") == pin.pid, repr(after))
    check(f"{label}: nothing on the record changed but what `coord stop` writes", unstopped(after) == unstopped(before), f"{unstopped(after)} vs {unstopped(before)}")
    check(f"{label}: the live lane's claim is kept", kept(estate, live_item, live_row), repr(estate.row(live_item)))
    own_after = estate.row(own_item)
    check(f"{label}: the ending session's own claim is released, never marked done", released(estate, own_item) and own_after["status"] != "done", repr(own_after))
    session.stop()


def test_project_without_a_coord_store(root: Path, base: dict[str, str]) -> None:
    label = "board and no coord store"
    estate = fx.Estate(root, "nostore", base, enable=False)
    # A lane that claims through manna and never runs a coord command: the
    # board holds an in-progress claim, so reconcile has someone to ask about.
    ghost = fx.Session(base, "ghost-lane")
    item = estate.create("held by a lane coord never saw")
    row = estate.claim(item, ghost)
    check(f"{label}: the project has no coord store before the session ends", not coord_dir(estate).exists())

    session = suite.Runtime(base, root, suite.new_id())
    proc = session_end(session, estate)
    hook_ran_clean(label, proc, estate)
    check(f"{label}: the hook created no coord store", not coord_dir(estate).exists(), repr(store_fingerprint(estate)))
    check(f"{label}: a claimant coord never saw keeps its claim", kept(estate, item, row), repr(estate.row(item)))
    session.stop()


def test_live_session_is_not_renewed(root: Path, base: dict[str, str]) -> None:
    label = "a live session's reads"
    estate = fx.Estate(root, "renewal", base, enable=False)
    live = lane(base, "live-lane-five")
    live_item, _, _ = claim_bound(estate, live, "held by a live lane")

    session = suite.Runtime(base, root, suite.new_id())
    started = session.session_start(estate.primary)
    fx.require(started.returncode == 0, f"setup: SessionStart exits 0: {started.stderr}")
    agent = suite.coord_agent(session.session_id)
    # Aged by coord's own active window, as coord reports it: the lease has
    # lapsed, so a read that renewed it would move the record from idle back
    # to active and could not be mistaken for the same second.
    window = fx.coord_json(["whoami"], cwd=estate.primary, env=live.env)["active_window_seconds"]
    aged = age_record(estate, agent, seconds=window)
    check(f"{label}: the session's lease has lapsed before the reads (it reads idle)", status_read_by(estate, live, agent) == "idle", repr(aged))
    before = store_fingerprint(estate)
    reads = [
        ("reconcile", [fx.MANNA, "reconcile", "--json"]),
        ("the hook's reconcile call", [fx.MANNA, "reconcile", "--fix", "--only", HOOK_ONLY, "--write-drift", "--json"]),
        ("assess", [fx.MANNA, "assess", live_item, "--json"]),
    ]
    for name, argv in reads:
        proc = session.shell(argv, estate.primary)
        try:
            answered = bool(json.loads(proc.stdout).get("success"))
        except ValueError:
            answered = False
        check(f"{label}: {name} answered from the session's own shell", answered, f"{proc.returncode} {proc.stdout} {proc.stderr}")
        check(f"{label}: {name} left the session's record as it was", record(estate, agent) == aged, f"{record(estate, agent)} vs {aged}")
        check(f"{label}: {name} wrote nothing to the coord store", store_fingerprint(estate) == before, repr(sorted(store_fingerprint(estate))))
    session.stop()


def test_observing_read(root: Path, base: dict[str, str]) -> None:
    label = "coord peers --observe"
    estate = fx.Estate(root, "observe", base, enable=False)
    reader = lane(base, "reader-six")
    live = lane(base, "live-lane-six")
    claim_bound(estate, live, "held by a live lane")
    retired = lane(base, "retired-lane-six")
    retired_agent = fx.coord_json(["touch"], cwd=estate.primary, env=retired.env)["agent_id"]
    fx.coord_json(["stop", "--note", "done for the day"], cwd=estate.primary, env=retired.env)
    identified = {peer["agent_id"]: peer["status"] for peer in fx.coord_json(["peers", "--all"], cwd=estate.primary, env=reader.env)["peers"]}
    fx.require(identified.get(retired_agent) == "stopped", f"setup: the retired lane reads stopped: {identified}")

    # The retired lane's own environment, from a verified process its record
    # does not carry: an ordinary read from here resumes the record.
    elsewhere = anchor_process()
    resumed_env = dict(retired.env, AGENT_DO_COORD_PID=str(elsewhere.pid), AGENT_DO_COORD_PID_START=fx.lstart(elsewhere.pid))
    before = store_fingerprint(estate)
    observed = fx.coord_json(["peers", "--all", "--observe"], cwd=estate.primary, env=resumed_env)
    check(f"{label}: wrote nothing to the store", store_fingerprint(estate) == before, repr(sorted(store_fingerprint(estate))))
    check(f"{label}: says it observed", observed.get("observed") is True, repr({k: v for k, v in observed.items() if k != "peers"}))
    check(f"{label}: marks no row current", not any(peer.get("current") for peer in observed["peers"]), repr([p["agent_id"] for p in observed["peers"] if p.get("current")]))
    check(
        f"{label}: answers what an identified read answers",
        {peer["agent_id"]: peer["status"] for peer in observed["peers"]} == identified,
        f"{[(p['agent_id'], p['status']) for p in observed['peers']]} vs {identified}",
    )
    bindings = {peer["agent_id"]: (peer.get("manna") or {}).get("proof") for peer in observed["peers"]}
    check(f"{label}: carries each record's stored Manna binding", bool(bindings.get(suite.coord_agent(live.name))), repr(bindings))

    # A caller coord has never seen: an observation does not make it a peer.
    stranger_env = dict(base, AGENT_DO_COORD_SESSION=suite.new_id())
    fx.coord_json(["peers", "--observe"], cwd=estate.primary, env=stranger_env)
    check(f"{label}: registers nobody", store_fingerprint(estate) == before, repr(sorted(suite.records(estate))))

    # The contrast, in the same store: the ordinary read from that process
    # resumes the retired record, which is what reconcile's read used to do.
    fx.coord_json(["peers", "--all"], cwd=estate.primary, env=resumed_env)
    check("the identified `peers` still registers its caller (a verified new process resumes its record)", status_read_by(estate, reader, retired_agent) == "active")

    # Where there is no store there is nothing to observe, and none is made.
    bare = root / "bare-repo"
    bare.mkdir()
    fx.git(bare, "init", "-q", "-b", "main")
    empty = fx.coord_json(["peers", "--all", "--observe"], cwd=bare, env=base)
    check(f"{label}: a repository with no coord store answers an empty list", empty.get("peers") == [] and empty.get("observed") is True, repr(empty))
    check(f"{label}: and still has no coord store", not (bare / ".git" / "agent-do").exists(), repr(sorted(p.name for p in (bare / ".git").iterdir())))
    outside = root / "not-a-repository"
    outside.mkdir()
    home_projects = Path(base["AGENT_DO_HOME"]) / "projects"
    had = sorted(p.name for p in home_projects.iterdir()) if home_projects.is_dir() else []
    nowhere = fx.coord_json(["peers", "--all", "--observe"], cwd=outside, env=base)
    now = sorted(p.name for p in home_projects.iterdir()) if home_projects.is_dir() else []
    check(f"{label}: outside a repository it answers an empty list and creates no fallback store", nowhere.get("peers") == [] and now == had, f"{nowhere} {now} vs {had}")


# A stand-in agent-do whose coord predates `peers --observe`. manna resolves
# `agent-do` on PATH, finds no tools/agent-coord beside this one, and routes
# the read through it. It answers the flag the way argparse does in an
# agent-coord that lacks it (measured against 3caaf6c: exit 2, "unrecognized
# arguments: --observe" on stderr, nothing on stdout). Asked without the flag
# it would hand back a dead claimant, so a reader that retried the registering
# form would release the claim, and the log would show the second call.
OLD_COORD = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with Path(os.environ["SKEW_SHIM_LOG"]).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["coord", "peers"]:
    if "--observe" in sys.argv:
        print("agent-coord: error: unrecognized arguments: --observe", file=sys.stderr)
        sys.exit(2)
    print(json.dumps({"success": True, "peers": json.loads(os.environ["SKEW_SHIM_PEERS"])}))
    sys.exit(0)
print(json.dumps({"success": True}))
"""


def test_older_coord_is_refused_not_worked_around(root: Path, base: dict[str, str]) -> None:
    label = "an agent-coord without --observe"
    estate = fx.Estate(root, "skew", base, enable=False)
    owner = fx.Session(base, "skew-owner")
    item = estate.create("held by a lane the stand-in would call dead")
    row = estate.claim(item, owner)

    shim_dir = root / "old-coord"
    shim_dir.mkdir()
    shim = shim_dir / "agent-do"
    shim.write_text(OLD_COORD, encoding="utf-8")
    shim.chmod(0o755)
    log = shim_dir / "calls.jsonl"
    caller = fx.Session(base, "skew-caller")
    env = dict(caller.env)
    env["PATH"] = f"{shim_dir}{os.pathsep}{caller.env['PATH']}"
    env["SKEW_SHIM_LOG"] = str(log)
    env["SKEW_SHIM_PEERS"] = json.dumps(
        [{"agent_id": "session-skewowner", "status": "dead", "manna": {"session": row["claimed_by"], "proof": row["claim_token_hash"], "source": "fixture"}}]
    )
    proc = fx.manna(["reconcile", "--fix", "--only", HOOK_ONLY, "--json"], cwd=estate.primary, env=env)
    fx.require(proc.stdout.strip(), f"setup: reconcile printed JSON: {proc.stderr}")
    payload = json.loads(proc.stdout)
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    peer_reads = [call for call in calls if call[:2] == ["coord", "peers"]]
    check(f"{label}: manna asked once, and asked for an observation", len(peer_reads) == 1 and "--observe" in peer_reads[0], repr(calls))
    skipped = [f for f in payload.get("findings") or [] if f.get("kind") == "skipped" and "dead_claim skipped" in (f.get("detail") or "")]
    check(
        f"{label}: the check is reported skipped, naming the read that was refused",
        len(skipped) == 1 and "coord peers --all --json --observe exited nonzero" in skipped[0]["detail"],
        repr(payload.get("findings")),
    )
    check(f"{label}: nothing is released on a read that failed", kept(estate, item, row) and not payload.get("fixed"), f"{estate.row(item)} fixed={payload.get('fixed')}")


def main() -> None:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base = {k: v for k, v in os.environ.items() if k not in suite.SCRUBBED}
            home = root / "home"
            home.mkdir()
            base.update({
                "HOME": str(home),
                "AGENT_DO_HOME": str(root / "agent-do-home"),
                # The hook resolves the dispatcher from PATH first, and manna
                # reads coord through the agent-do it finds there: this tree's.
                "PATH": f"{ROOT}{os.pathsep}{os.environ.get('PATH', '')}",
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

            scenarios = [
                test_ordinary_session,
                test_only_record_is_the_one_stop_writes,
                test_last_registered_from_another_process,
                test_project_without_a_coord_store,
                test_live_session_is_not_renewed,
                test_observing_read,
                test_older_coord_is_refused_not_worked_around,
            ]
            chosen = sys.argv[1:]
            print(f"tree under test: {ROOT}")
            for scenario in scenarios:
                if chosen and scenario.__name__ not in chosen:
                    continue
                print(f"{scenario.__name__}:")
                scenario(root, base)
    finally:
        for started in list(suite.runtime_fx.Runtime.started):
            started.end()
        for proc in ANCHORS:
            if proc.poll() is None:
                proc.kill()
            proc.wait()

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed:")
        for failure in FAILURES:
            print(f"  - {failure}")
        sys.exit(1)
    print("sessionend coord retirement tests passed")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Deterministic, isolated fixtures for Managed Integration (`agent-do git integration`, mn-54fe40).

Every scenario builds its own throwaway estate: a primary checkout with a real
Manna board, pinned worker and coordinator identities on pipes (never the
operator's terminal), coord sessions anchored to processes the fixture can
kill, the real agent-git, manna and coord binaries, and the real prompt-free
integrator. Nothing here touches the developer's repositories or $HOME.

Scenarios, in the work order's words: opt-in/off/invalid config, canonical
board across worktrees, two competing submissions, stale base, conflicts,
failed checks, dirty target checkout, worker disappearance and replacement,
authority and config change, interruption before and after the ref update,
replay without duplicate integration, branches that stay recoverable.

Round two, from the independent review of 90f49ca: a policy changed during
the checks (revalidated under the new policy, or refused when it keeps
moving); recovery before the ref update re-verifying the tested policy and the
assignment, and only finishing the record after the ref update; a check that
repairs, stages or commits in the candidate tree (the tested tree must be the
commit that lands); a crash after the landed queue row finished without a
second landing or a second drop; a foreign detached worktree at the candidate
path never reset; the assignment re-read immediately before landing; and the
check environment without the integrator's identity or secrets.

Round three, from the independent re-review of ba76f34: a submission
authorizes under the exact claim it was made from (proof and `claimed_at`)
and the work order it answered (sealed digest). The same worker releasing
and reclaiming the item, or resealing the work order, blocks the old
submission before the checks, immediately before the ref update, and in
recovery before the ref update; a submission or intent without that
binding fails closed; a workspace bound to an earlier claim is rebound (and
names the submissions that voids) before a fresh submission; a ref that had
already advanced still gets its record finished, saying the assignment
changed.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import weakref
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_GIT = ROOT / "tools" / "agent-git"
MANNA = ROOT / "tools" / "agent-manna" / "agent-manna"
COORD = ROOT / "tools" / "agent-coord"

THREAD_ENV_KEYS = [
    "MANNA_SESSION_ID",
    "MANNA_SESSION_TOKEN",
    "MANNA_OPERATOR",
    "CODEX_THREAD_ID",
    "CLAUDE_THREAD_ID",
    "CLAUDE_SESSION_ID",
    "CLAUDE_AGENT_ID",
    "CLAUDE_CODE_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "AGENT_DO_COORD_SESSION",
    "AGENT_DO_COORD_PID",
    "AGENT_DO_COORD_PID_START",
    "AGENT_DO_COORD_RUNTIME",
    "AGENT_DO_COORD_MODEL",
    "AGENT_DO_COORD_ISOLATION_NUDGE",
    "AGENT_GIT_INTEGRATION_FAULT",
    "TMUX_PANE",
]

FAULT_EXIT = 70
CONTENDED = 2


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def run(args: list[str], *, cwd: Path, env: dict[str, str], stdin: int | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(a) for a in args],
        cwd=str(cwd),
        env=env,
        text=True,
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL if stdin is None else stdin,
    )


def git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), text=True, capture_output=True, check=False)
    if check:
        require(proc.returncode == 0, f"git {' '.join(args)} failed in {cwd}: {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def integ(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return run([AGENT_GIT, "integration", *args], cwd=cwd, env=env)


def integ_json(args: list[str], *, cwd: Path, env: dict[str, str], expect: int = 0) -> dict:
    proc = integ([*args, "--json"], cwd=cwd, env=env)
    require(proc.returncode == expect, f"integration {' '.join(args)} exited {proc.returncode}, expected {expect}: {proc.stdout}\n{proc.stderr}")
    require(proc.stdout.strip(), f"integration {' '.join(args)} printed no JSON: {proc.stderr}")
    return json.loads(proc.stdout)


def manna(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return run([MANNA, *args], cwd=cwd, env=env)


def manna_json(args: list[str], *, cwd: Path, env: dict[str, str]) -> dict:
    proc = manna([*args, "--json"], cwd=cwd, env=env)
    require(proc.returncode == 0, f"manna {' '.join(args)} failed: {proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


def coord_json(args: list[str], *, cwd: Path, env: dict[str, str]) -> dict:
    proc = run([COORD, *args, "--json"], cwd=cwd, env=env)
    require(proc.returncode == 0, f"coord {' '.join(args)} failed: {proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


def operator_manna(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run manna as the operator: stdin is a pseudo-terminal and no identity is pinned."""
    clean = {k: v for k, v in env.items() if k not in THREAD_ENV_KEYS}
    clean.setdefault("USER", os.environ.get("USER", "fixture"))
    master, slave = pty.openpty()
    try:
        proc = subprocess.run([str(MANNA), *args], cwd=str(cwd), env=clean, text=True, capture_output=True, check=False, stdin=slave)
    finally:
        os.close(slave)
        os.close(master)
    return proc


def extract_id(text: str) -> str:
    match = re.search(r"^  id: (mn-[0-9a-f]{6})$", text, re.MULTILINE)
    require(match is not None, f"no item id in: {text}")
    return match.group(1)


def lstart(pid: int) -> str:
    return subprocess.run(["ps", "-p", str(pid), "-o", "lstart="], text=True, capture_output=True, check=True).stdout.strip()


class Session:
    """A pinned identity on a pipe, anchored (for coord liveness) to a process the fixture owns."""

    def __init__(self, base: dict[str, str], name: str, *, anchor: subprocess.Popen | None = None, named: bool = True) -> None:
        self.name = name
        if not named and anchor is None:
            # First contact must not name an unregistered protected-pin row.
            # Outside a protected runtime, Coord mints by process anchor instead
            # of proof, so each unnamed fixture needs its own live anchor too.
            anchor = subprocess.Popen(["sleep", "600"], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            weakref.finalize(self, self._end_anchor, anchor)
        self.anchor = anchor
        env = dict(base)
        env["MANNA_SESSION_ID"] = name
        env["MANNA_SESSION_TOKEN"] = f"{name}-token-" + "x" * 40
        if named:
            env["AGENT_DO_COORD_SESSION"] = name
        else:
            env.pop("AGENT_DO_COORD_SESSION", None)
        pid = anchor.pid if anchor else os.getpid()
        env["AGENT_DO_COORD_PID"] = str(pid)
        env["AGENT_DO_COORD_PID_START"] = lstart(pid)
        self.env = env

    @staticmethod
    def _end_anchor(anchor: subprocess.Popen) -> None:
        if anchor.poll() is None:
            anchor.terminate()
        anchor.wait()

    def proof(self, cwd: Path) -> str:
        return manna_json(["identity"], cwd=cwd, env=self.env)["proof"]

    def kill(self) -> None:
        require(self.anchor is not None, "only anchored sessions can die")
        self.anchor.send_signal(signal.SIGKILL)
        self.anchor.wait()


class Estate:
    """A primary checkout with a Manna board, policy enabled unless told otherwise."""

    def __init__(self, root: Path, name: str, base: dict[str, str], *, enable: bool = True) -> None:
        self.root = root
        self.base = base
        self.primary = root / name
        self.primary.mkdir()
        git(self.primary, "init", "-q", "-b", "main")
        git(self.primary, "config", "user.email", "fixture@example.invalid")
        git(self.primary, "config", "user.name", "fixture")
        (self.primary / "README.md").write_text("# fixture\n\nline one\n", encoding="utf-8")
        (self.primary / "src").mkdir()
        (self.primary / "src" / "app.txt").write_text("app v1\n", encoding="utf-8")
        (self.primary / "ci.sh").write_text(
            "#!/bin/sh\n"
            "# the repository's own validation: fails when any tracked file says BROKEN\n"
            "if git grep -q BROKEN -- . ':!ci.sh'; then echo 'BROKEN found'; exit 1; fi\n"
            "echo 'ci ok'\n",
            encoding="utf-8",
        )
        os.chmod(self.primary / "ci.sh", 0o755)
        git(self.primary, "add", ".")
        git(self.primary, "commit", "-qm", "chore: initial")
        self.lead = Session(base, "lead-session", named=False)
        self.integrator = Session(base, "integrator-session", named=False)
        init = manna(["init"], cwd=self.primary, env=self.lead.env)
        require(init.returncode == 0, f"manna init failed: {init.stderr or init.stdout}")
        git(self.primary, "add", ".manna", ".handoff")
        git(self.primary, "commit", "-qm", "board: init")
        self.candidate = self.primary / ".dev/worktrees/integration-candidate"
        if enable:
            self.enable()

    def enable(self, target: str = "main", checks: list[str] | None = None) -> dict:
        args = ["enable", "--target", target, "--authorized-by", "fixture operator, 2026-11-03"]
        for check in checks or ["sh ./ci.sh"]:
            args += ["--check", check]
        return integ_json(args, cwd=self.primary, env=self.integrator.env)

    def create(self, title: str) -> str:
        created = manna(["create", title, "fixture work"], cwd=self.primary, env=self.lead.env)
        require(created.returncode == 0, f"manna create failed: {created.stderr or created.stdout}")
        item = extract_id(created.stdout)
        git(self.primary, "add", ".manna", ".handoff")
        git(self.primary, "commit", "-qm", f"board: file {item}")
        return item

    def claim(self, item: str, session: Session) -> dict:
        claimed = manna(["claim", item], cwd=self.primary, env=session.env)
        require(claimed.returncode == 0, f"claim failed: {claimed.stderr or claimed.stdout}")
        return self.row(item)

    def row(self, item: str) -> dict:
        return manna_json(["show", item], cwd=self.primary, env=self.lead.env)["issue"]

    def tip(self, branch: str = "main") -> str:
        return git(self.primary, "rev-parse", f"refs/heads/{branch}")

    def workspace(self, item: str, session: Session, cwd: Path | None = None) -> dict:
        return integ_json(["workspace", "add", item], cwd=cwd or self.primary, env=session.env)

    def submit(self, item: str, session: Session, cwd: Path, *evidence: str) -> dict:
        args = ["submit", item]
        for line in evidence:
            args += ["--evidence", line]
        return integ_json(args, cwd=cwd, env=session.env)

    def run_integrator(self, *extra: str, env: dict[str, str] | None = None) -> dict:
        return integ_json(["run", *extra], cwd=self.primary, env=env or self.integrator.env)

    def status(self, item: str | None = None) -> dict:
        payload = integ_json(["status", *([item] if item else [])], cwd=self.primary, env=self.lead.env)
        return payload

    def item_state(self, item: str) -> dict:
        rows = [row for row in self.status(item)["items"] if row["item"] == item]
        require(len(rows) == 1, f"status rows for {item}: {rows}")
        return rows[0]

    def external_commit(self, path: str, content: str, message: str = "chore: main moves") -> str:
        target = self.primary / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        git(self.primary, "add", path)
        git(self.primary, "commit", "-qm", message)
        return self.tip()

    def state_dir(self) -> Path:
        return self.primary / ".git" / "agent-do" / "integration"


def commit(ws: Path, item: str, path: str, content: str, message: str) -> str:
    target = ws / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(ws, "add", path)
    git(ws, "commit", "-qm", f"{message}\n\nManna: {item}")
    return git(ws, "rev-parse", "HEAD")


def count_commits(repo: Path, branch: str = "main") -> int:
    """Landings on the first-parent line: a fast-forward of one commit and a merge commit each count once."""
    return int(git(repo, "rev-list", "--count", "--first-parent", f"refs/heads/{branch}"))


def drops_for(estate: Estate, session: Session, item: str) -> list[dict]:
    payload = coord_json(["drops", "--for-me", "--all"], cwd=estate.primary, env=session.env)
    return [d for d in payload["drops"] if isinstance(d.get("for_item"), dict) and d["for_item"].get("id") == item]


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def test_unknown_managed_schema_refuses(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "teams-consumer", base)
    item = estate.create("Teams compatibility fence")
    worker = Session(base, "teams-worker", named=False)
    estate.claim(item, worker)
    (estate.primary / ".manna/managed.json").write_text(json.dumps({"version": 999, "items": {}}))
    refused = integ(["workspace", "add", item], cwd=estate.primary, env=worker.env)
    require(refused.returncode != 0 and "unsupported managed schema" in refused.stderr,
            f"a legacy MI writer admitted Teams work: {refused.stdout} {refused.stderr}")


def test_config_states(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "config", base, enable=False)
    item = estate.create("config gate")
    worker = Session(base, "worker-config", named=False)
    estate.claim(item, worker)
    primary = estate.primary

    off = integ_json(["config"], cwd=primary, env=estate.lead.env)
    require(off["config"]["state"] == "off", f"fresh repo must be off: {off['config']}")
    refused = integ(["workspace", "add", item], cwd=primary, env=worker.env)
    require(refused.returncode == 1 and "not enabled" in refused.stderr, f"off must refuse dispatch and say so: {refused.stderr}")
    require(not (primary / ".git/agent-do/integration/workspaces.json").exists(), "off wrote state")
    missing_check = integ(["enable", "--target", "main", "--authorized-by", "x"], cwd=primary, env=estate.integrator.env)
    require(missing_check.returncode == 1 and "--check" in missing_check.stderr, f"enable needs a check: {missing_check.stderr}")
    bad_target = integ(["enable", "--target", "nope", "--check", "true", "--authorized-by", "x"], cwd=primary, env=estate.integrator.env)
    require(bad_target.returncode == 1 and "not a local branch" in bad_target.stderr, f"enable needs a real branch: {bad_target.stderr}")
    no_authority = integ(["enable", "--target", "main", "--check", "true"], cwd=primary, env=estate.integrator.env)
    require(no_authority.returncode == 1 and "--authorized-by" in no_authority.stderr, f"enable needs explicit authority: {no_authority.stderr}")

    tree_before = git(primary, "status", "--porcelain")
    enabled = estate.enable()
    cfg = enabled["config"]
    require(cfg["state"] == "enabled" and cfg["target"] == "main" and cfg["checks"] == ["sh ./ci.sh"], f"enable payload: {cfg}")
    require(cfg["authorized_by"].startswith("fixture operator") and cfg["board_id"] and cfg["board_id"].startswith("mb-"), f"authority and board pinned: {cfg}")
    stored = git(primary, "config", "--file", ".git/config", "--get-regexp", r"^agent-do\.integration\.")
    require("agent-do.integration.enabled true" in stored and "agent-do.integration.check sh ./ci.sh" in stored, f"policy lives in the private config: {stored}")
    require(git(primary, "status", "--porcelain") == tree_before, "enable must not touch the working tree (policy is not a tracked file)")

    git(primary, "config", "--file", ".git/config", "agent-do.integration.bogus", "1")
    invalid = integ(["config", "--json"], cwd=primary, env=estate.lead.env)
    require(invalid.returncode == 1 and json.loads(invalid.stdout)["config"]["state"] == "invalid", f"unknown key must invalidate: {invalid.stdout}")
    refused = integ(["workspace", "add", item, "--json"], cwd=primary, env=worker.env)
    require(refused.returncode == 1 and json.loads(refused.stdout)["state"] == "invalid", f"invalid must refuse dispatch: {refused.stdout}")
    run_invalid = integ(["run", "--json"], cwd=primary, env=estate.integrator.env)
    require(run_invalid.returncode == 1 and json.loads(run_invalid.stdout)["state"] == "invalid", f"invalid must refuse landing: {run_invalid.stdout}")
    git(primary, "config", "--file", ".git/config", "--unset", "agent-do.integration.bogus")
    git(primary, "config", "--file", ".git/config", "agent-do.integration.enabled", "maybe")
    invalid = integ(["config", "--json"], cwd=primary, env=estate.lead.env)
    require(invalid.returncode == 1 and any("true or false" in p for p in json.loads(invalid.stdout)["config"]["problems"]), f"non-boolean enabled: {invalid.stdout}")
    git(primary, "config", "--file", ".git/config", "agent-do.integration.enabled", "true")

    ws = estate.workspace(item, worker)
    require(ws["created"], f"workspace should be created once enabled: {ws}")
    disabled = integ_json(["disable", "--reason", "pause for review"], cwd=primary, env=estate.integrator.env)
    require(disabled["config"]["state"] == "disabled" and disabled["retained"]["workspaces"] == 1, f"disable payload: {disabled}")
    refused = integ(["workspace", "add", item], cwd=primary, env=worker.env)
    require(refused.returncode == 1 and "disabled" in refused.stderr and "pause for review" in refused.stderr, f"disabled must refuse new dispatch: {refused.stderr}")
    source = commit(Path(ws["workspace"]["path"]), item, "src/feature.txt", "feature\n", "feat: feature")
    refused = integ(["submit", item], cwd=Path(ws["workspace"]["path"]), env=worker.env)
    require(refused.returncode == 1 and "disabled" in refused.stderr, f"disabled must refuse new submissions: {refused.stderr}")
    ran = estate.run_integrator()
    require(ran["state"] == "disabled" and ran["processed"] == [], f"disabled run lands nothing: {ran}")
    state = estate.item_state(item)
    require(state["state"] == "building" and Path(state["workspace"]["path"]).is_dir(), f"status and worktree survive disable: {state}")
    require(git(primary, "rev-parse", f"refs/heads/{ws['workspace']['branch']}") == source, "the worker branch survives disable")
    estate.enable()
    queued = estate.submit(item, worker, Path(ws["workspace"]["path"]))
    require(queued["entry"]["status"] == "queued", f"re-enabled accepts submissions: {queued['entry']['status']}")
    print("  ok: opt-in off / enabled / invalid / disabled")


def test_canonical_board_and_workspace(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "canonical", base)
    item = estate.create("canonical board across worktrees")
    unclaimed_item = estate.create("unclaimed")
    worker = Session(base, "worker-canon", named=False)
    claimed = estate.claim(item, worker)
    primary = estate.primary

    stranger = integ(["workspace", "add", item, "--json"], cwd=primary, env=estate.lead.env)
    require(stranger.returncode == CONTENDED and "proof mismatch" in json.loads(stranger.stdout)["error"], f"a non-claimant must be refused by proof: {stranger.stdout}")
    refused = integ(["workspace", "add", unclaimed_item, "--json"], cwd=primary, env=worker.env)
    require(refused.returncode == 1 and "claim it first" in json.loads(refused.stdout)["error"], f"an unclaimed item has no worker: {refused.stdout}")

    created = estate.workspace(item, worker)
    ws = created["workspace"]
    path = Path(ws["path"])
    require(created["created"] and path.is_dir(), f"workspace not created: {created}")
    require(ws["branch"] == f"integration/{item}-a1" and ws["attempt"] == 1, f"branch and attempt: {ws}")
    require(path.resolve() == primary / f".dev/worktrees/integration-{item}-a1", f"default path inside the canonical repository: {path}")
    require(ws["base_sha"] == estate.tip() and git(path, "rev-parse", "HEAD") == estate.tip(), "workspace starts at the target tip")
    require(ws["worker"]["proof"] == claimed["claim_token_hash"] and ws["worker"]["label"] == claimed["claimed_by"], f"exact worker binding: {ws['worker']}")
    require(ws["board"]["path"] == str(primary / ".manna") and ws["board"]["id"].startswith("mb-"), f"canonical board pinned: {ws['board']}")
    require(ws["work_order"]["digest"] == claimed["handoff_digest"], "work order digest pinned")
    binding = created["coord"][0]
    require(binding["ok"] and binding["manna"]["proof"] == claimed["claim_token_hash"], f"coord binding at the canonical root: {binding}")
    lookup = coord_json(["worker", item], cwd=primary, env=estate.lead.env)
    require(lookup["recipient_state"] == "resolved" and lookup["session"]["agent_id"] == binding["agent_id"], f"the worker resolves in the canonical coord store: {lookup}")
    require(lookup["session"]["binding"]["proof"] == claimed["claim_token_hash"], f"bound by claim proof: {lookup['session']['binding']}")

    # The worktree carries its own copy of the board, at the committed state,
    # which does not know the claim: the divergent copy the work order names.
    copy = path / ".manna" / "issues.jsonl"
    require(copy.is_file(), "the worktree carries a board copy")
    copy_before = copy.read_bytes()
    copy_rows = [json.loads(line) for line in copy_before.decode().splitlines() if line.strip()]
    require([row for row in copy_rows if row.get("id") == item][0].get("claimed_by") is None, "the worktree copy predates the claim")
    again = estate.workspace(item, worker, cwd=path)
    require(again["created"] is False and again["workspace"]["path"] == ws["path"], f"idempotent from inside the worktree: {again}")
    require(again["via_worktree"] is True and again["canonical_root"] == str(primary), f"the canonical checkout is resolved from the worktree: {again}")
    require(copy.read_bytes() == copy_before, "the worktree's board copy is never written")
    canonical_row = estate.row(item)
    require(canonical_row["claimed_by"] == claimed["claimed_by"], "the canonical row is the one read")

    listed = integ_json(["workspace", "list"], cwd=path, env=worker.env)
    require(listed["count"] == 1 and listed["workspaces"][0]["exists"], f"workspace list: {listed}")

    # Board-owned paths never ride a worker branch into canonical state.
    copy.write_text(copy_before.decode() + "\n", encoding="utf-8")
    git(path, "add", ".manna/issues.jsonl")
    git(path, "commit", "-qm", f"board edit in a worktree\n\nManna: {item}")
    (path / ".handoff" / "stray.md").write_text("stray\n", encoding="utf-8")
    git(path, "add", ".handoff/stray.md")
    git(path, "commit", "-qm", f"stray handoff\n\nManna: {item}")
    refused = integ(["submit", item, "--json"], cwd=path, env=worker.env)
    payload = json.loads(refused.stdout)
    require(refused.returncode == 1 and sorted(payload["board_paths"]) == [".handoff/stray.md", ".manna/issues.jsonl"], f"board paths must be refused: {payload}")
    git(path, "reset", "-q", "--hard", ws["base_sha"])
    empty = integ(["submit", item, "--json"], cwd=path, env=worker.env)
    require(empty.returncode == 1 and "nothing to integrate" in json.loads(empty.stdout)["error"], f"no commits, no submission: {empty.stdout}")
    print("  ok: canonical board across worktrees, exact binding, board paths refused")


def test_project_local_allocation(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "local-placement", base)
    worker = Session(base, "worker-placement", named=False)
    primary = estate.primary
    siblings = set(root.iterdir())
    storage = primary / ".dev/worktrees"
    config = integ_json(["config"], cwd=primary, env=worker.env)["config"]
    require(config["workspace_root"] == str(storage) and config["candidate_path"] == str(estate.candidate), f"config reports the new defaults: {config}")
    invocation = primary
    for index in range(3):
        item = estate.create(f"placement from checkout {index}")
        estate.claim(item, worker)
        if index == 1:
            invocation = primary / "src"
        ws = estate.workspace(item, worker, cwd=invocation)["workspace"]
        path = storage / f"integration-{item}-a1"
        require(ws["path"] == str(path), f"canonical worker placement from {invocation}: {ws}")
        invocation = path / "src"
    require(set(root.iterdir()) == siblings, "managed workers added a task directory beside the primary project")
    require(".dev/" not in git(primary, "status", "--porcelain", "--untracked-files=all"), "nested workers leaked into source status")
    item = estate.create("occupied managed workspace")
    estate.claim(item, worker)
    occupied = storage / f"integration-{item}-a1"
    occupied.mkdir()
    sentinel = occupied / "keep.txt"
    sentinel.write_text("existing work\n")
    refused = integ_json(["workspace", "add", item], cwd=primary / "src", env=worker.env, expect=1)
    require("already exists" in refused["error"] and sentinel.read_text() == "existing work\n", f"occupied destination preserved: {refused}")
    require(not git(primary, "show-ref", "--verify", f"refs/heads/integration/{item}-a1", check=False), "collision created a branch")
    print("  ok: primary, subdirectory and linked callers share local defaults; occupied workspaces refuse")


def test_recorded_and_configured_paths(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "legacy-placement", base)
    primary = estate.primary
    worker = Session(base, "worker-legacy-placement", named=False)
    workspace_root = root / "configured-workers"
    legacy_candidate = root / "legacy-placement-integration"
    configured = integ_json([
        "enable", "--target", "main", "--check", "sh ./ci.sh", "--authorized-by", "fixture operator",
        "--workspace-root", str(workspace_root), "--candidate-path", str(legacy_candidate),
    ], cwd=primary, env=estate.integrator.env)["config"]
    require(configured["workspace_root"] == str(workspace_root) and configured["candidate_path"] == str(legacy_candidate), "explicit policy paths changed")
    item = estate.create("retain an old workspace and candidate")
    estate.claim(item, worker)
    record = estate.workspace(item, worker)["workspace"]
    ws = Path(record["path"])
    require(ws == workspace_root / f"legacy-placement-{item}-a1", "configured workspace root lost its established naming")
    commit(ws, item, "src/first.txt", "first\n", "feat: first")
    estate.submit(item, worker, ws)
    first = estate.run_integrator()
    require(first["candidate_path"] == str(legacy_candidate) and first["processed"][0]["outcome"] == "landed", f"configured candidate used: {first}")
    candidate_record = estate.state_dir() / "candidate.json"
    candidate_before = candidate_record.read_bytes()
    record_before = estate.workspace(item, worker)["workspace"]
    # An older implicit candidate has the same saved record, with no path in
    # policy. Changing defaults must not relocate it or allocate a duplicate.
    estate.enable()
    repeated = estate.workspace(item, worker, cwd=ws / "src")
    require(repeated["created"] is False and repeated["workspace"] == record_before, "the default change retargeted an existing attempt")
    config = integ_json(["config"], cwd=ws, env=worker.env)["config"]
    require(config["candidate_path"] == str(legacy_candidate), "config ignored the saved candidate record")
    commit(ws, item, "src/second.txt", "second\n", "feat: second")
    estate.submit(item, worker, ws)
    second = estate.run_integrator()
    require(second["candidate_path"] == str(legacy_candidate) and second["processed"][0]["outcome"] == "landed", f"the same candidate was reused: {second}")
    require(candidate_record.read_bytes() == candidate_before and not estate.candidate.exists(), "a new candidate replaced the existing record")

    explicit_item = estate.create("explicit workspace path")
    estate.claim(explicit_item, worker)
    explicit_path = root / "deliberate-external-workspace"
    explicit = integ_json(["workspace", "add", explicit_item, "--path", str(explicit_path)], cwd=ws, env=worker.env)
    require(explicit["workspace"]["path"] == str(explicit_path), "workspace --path was ignored")

    # A legacy implicit directory without its record cannot be silently
    # replaced. Its marker and working files are kept for explicit admission.
    candidate_record.rename(candidate_record.with_suffix(".archived"))
    marker = Path(json.loads(candidate_before)["marker"])
    marker_before = marker.read_bytes()
    refused = integ_json(["config"], cwd=primary, env=worker.env, expect=1)
    require("Legacy implicit candidate" in refused["error"] and "candidate-path" in refused["error"], f"precise migration prerequisite: {refused}")
    require(marker.read_bytes() == marker_before and not estate.candidate.exists(), "legacy refusal touched the candidate or allocated another")
    candidate_record.write_text("null\n")
    refused = integ_json(["config"], cwd=primary, env=worker.env, expect=1)
    require("Cannot reconcile" in refused["error"] and "candidate.json" in refused["error"], "an invalid saved record was treated as absent")
    require(candidate_record.read_text() == "null\n" and not estate.candidate.exists(), "invalid record refusal changed state")
    print("  ok: configured external paths and old worker/candidate records survive; unrecorded legacy candidates fail closed")


def test_submit_land_replay(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "land", base)
    item = estate.create("land a fast-forward")
    worker = Session(base, "worker-land", named=False)
    estate.claim(item, worker)
    primary = estate.primary
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    before = count_commits(primary)
    source = commit(ws, item, "src/feature.txt", "feature\n", "feat: feature")

    queued = estate.submit(item, worker, ws, "sh ./ci.sh passed in the workspace")
    entry = queued["entry"]
    require(entry["status"] == "queued" and entry["source_sha"] == source and entry["base_sha"] == estate.tip(), f"queue entry: {entry}")
    require(entry["submission"]["source"] == "local" and entry["submission"]["id"].startswith("isub-"), f"unmanaged submission id: {entry['submission']}")
    require(entry["trailer_commits"] == [source] and entry["evidence"] == ["sh ./ci.sh passed in the workspace"], f"evidence pinned: {entry}")
    require(git(primary, "rev-parse", entry["submission_ref"]) == source, "the submitted commit is pinned by ref")
    require(Path(entry["report"]).read_text(encoding="utf-8").startswith("# Submission"), "a report was written")
    require(estate.item_state(item)["state"] == "queued", "status says queued")

    ran = estate.run_integrator()
    outcome = ran["processed"][0]
    require(outcome["outcome"] == "landed" and outcome["fast_forward"] is True and outcome["integrated_sha"] == source, f"landing: {outcome}")
    require("prepared git update-ref" in outcome["via"] and "guarded checkout" in outcome["via"], f"the primary holds main, so landing guards both the exact ref and checkout: {outcome['via']}")
    require(estate.tip() == source and (primary / "src" / "feature.txt").read_text() == "feature\n", "the primary checkout advanced with its working tree")
    require(count_commits(primary) == before + 1, "exactly one commit landed")
    state = estate.item_state(item)
    result = state["entry"]["result"]
    require(state["state"] == "landed" and result["provenance"] == {"submission_sha": source, "integrated_sha": source, "submission_id": entry["submission"]["id"], "attempt": 1}, f"provenance: {result}")
    require(result["checks"][0]["ok"] and Path(result["checks"][0]["log"]).read_text().strip().endswith("ci ok"), f"check receipt: {result['checks']}")
    require(Path(state["evidence"]["receipts"], "summary.md").is_file(), "summary receipt written")
    require(git(primary, "rev-parse", result["candidate_ref"]) == source, "the tested candidate is pinned by ref")
    require("manna accept" in state["next_action"] and source in state["next_action"], f"next action names the acceptance: {state['next_action']}")
    require(not (estate.state_dir() / "intent.json").exists(), "no intent survives a completed landing")
    info = [d for d in drops_for(estate, worker, item) if d["kind"] == "info"]
    require(len(info) == 1 and "landed" in info[0]["note"] and info[0]["delivery"]["recipient"]["state"] == "resolved", f"the worker is told, by item: {info}")
    require(result and state["evidence"]["routing"][-1]["state"] == "recorded", f"routing receipt: {state['evidence']['routing']}")

    replay = estate.run_integrator()
    require(replay["processed"] == [] and replay["recovered"] == [], f"replay must find nothing: {replay}")
    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    require(recovered["recovered"] == [], f"recover with nothing pending: {recovered}")
    require(estate.tip() == source and count_commits(primary) == before + 1, "replay landed nothing twice")
    again = integ(["submit", item, "--json"], cwd=ws, env=worker.env)
    require(again.returncode == 1 and "nothing to integrate" in json.loads(again.stdout)["error"], "a landed branch has nothing new to submit")
    print("  ok: submit, land (fast-forward in the holder), receipts, info drop, replay is a no-op")


def test_stale_base_and_competing_submissions(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "stale", base)
    item_a = estate.create("stale base A")
    item_b = estate.create("stale base B")
    worker_a = Session(base, "worker-stale-a", named=False)
    worker_b = Session(base, "worker-stale-b", named=False)
    estate.claim(item_a, worker_a)
    estate.claim(item_b, worker_b)
    primary = estate.primary
    ws_a = Path(estate.workspace(item_a, worker_a)["workspace"]["path"])
    ws_b = Path(estate.workspace(item_b, worker_b)["workspace"]["path"])
    first_a = commit(ws_a, item_a, "src/a.txt", "a1\n", "feat: a1")
    entry_a1 = estate.submit(item_a, worker_a, ws_a)["entry"]
    source_a = commit(ws_a, item_a, "src/a.txt", "a2\n", "feat: a2")
    competing = estate.submit(item_a, worker_a, ws_a)
    require(competing["superseded"] == [entry_a1["id"]], f"the second submission supersedes the first: {competing['superseded']}")
    source_b = commit(ws_b, item_b, "src/b.txt", "b\n", "feat: b")
    entry_b = estate.submit(item_b, worker_b, ws_b)["entry"]
    moved = estate.external_commit("src/main-only.txt", "main\n")
    require(moved != entry_b["base_sha"], "main moved after both submissions")

    ran = estate.run_integrator()
    outcomes = {o["item"]: o for o in ran["processed"]}
    require(set(outcomes) == {item_a, item_b} and all(o["outcome"] == "landed" for o in outcomes.values()), f"both land: {ran}")
    require(outcomes[item_a]["fast_forward"] is False and outcomes[item_b]["fast_forward"] is False, "a moved base means a merge candidate, not a fast-forward")
    tip = estate.tip()
    require(tip == outcomes[item_b]["integrated_sha"], "the last landing is the tip")
    require(git(primary, "merge-base", "--is-ancestor", outcomes[item_a]["integrated_sha"], tip) == "", "A landed before B")
    require(git(primary, "merge-base", "--is-ancestor", moved, outcomes[item_a]["integrated_sha"]) == "", "A was rebuilt on the moved base")
    for path, content in (("src/a.txt", "a2\n"), ("src/b.txt", "b\n"), ("src/main-only.txt", "main\n")):
        require((primary / path).read_text() == content, f"{path} present after landing")
    state_a = estate.item_state(item_a)
    require(state_a["entry"]["source_sha"] == source_a and state_a["entry"]["result"]["base_sha"] == moved, f"A tested against the base at run time: {state_a['entry']['result']}")
    require(state_a["entry"]["result"]["provenance"]["submission_sha"] == source_a != state_a["entry"]["result"]["integrated_sha"], "original submission and integrated SHA both recorded")
    history = {e["id"]: e for e in json.loads((estate.state_dir() / "queue.json").read_text())["entries"]}
    require(history[entry_a1["id"]]["status"] == "superseded" and history[entry_a1["id"]]["superseded_by"] == state_a["entry"]["id"], "the superseded entry is history, not landed")
    require(git(primary, "rev-parse", history[entry_a1["id"]]["submission_ref"]) == first_a, "the superseded submission stays recoverable by ref")
    state_b = estate.item_state(item_b)
    require(state_b["entry"]["result"]["base_sha"] == outcomes[item_a]["integrated_sha"], "B was built against A's landing, the base at its run time")
    print("  ok: competing submissions supersede, stale base rebuilds, serial landings keep provenance")


def test_conflict_routes_action_drop(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "conflict", base)
    item = estate.create("conflicting change")
    worker = Session(base, "worker-conflict", named=False)
    estate.claim(item, worker)
    primary = estate.primary
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "README.md", "# fixture\n\nline one from the worker\n", "docs: worker line")
    estate.submit(item, worker, ws)
    estate.external_commit("README.md", "# fixture\n\nline one from main\n", "docs: main line")
    tip_before = estate.tip()

    ran = estate.run_integrator()
    outcome = ran["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "conflict" and outcome["retryable"] is False, f"conflict blocks: {outcome}")
    state = estate.item_state(item)
    require(state["state"] == "blocked" and state["entry"]["result"]["conflicts"] == ["README.md"], f"conflict evidence: {state['entry']['result']}")
    require(estate.tip() == tip_before and git(primary, "rev-parse", f"refs/heads/integration/{item}-a1") == source, "nothing moved; the worker branch is intact")
    require(not git(estate.candidate, "status", "--porcelain"), "the candidate tree is clean after the aborted merge")
    require(outcome["routing"]["state"] == "recorded" and outcome["routing"]["delivery"]["recipient"]["state"] == "resolved", f"action drop routed to the worker: {outcome['routing']}")
    actions = [d for d in drops_for(estate, worker, item) if d["kind"] == "action"]
    require(len(actions) == 1 and actions[0]["status"] == "open" and "conflict" in actions[0]["note"], f"the worker sees one obligation: {actions}")
    pointer = Path(actions[0]["path"])
    pointer = pointer if pointer.is_absolute() else primary / pointer
    require(pointer.read_text(encoding="utf-8").startswith(f"# Integration {state['entry']['id']}: blocked (conflict)"), "the drop points at the summary receipt")
    require("merge main into" in state["next_action"], f"next action tells the worker what to do: {state['next_action']}")
    lookup = coord_json(["worker", item], cwd=primary, env=estate.lead.env)
    require([o["id"] for o in lookup["obligations"]] == [actions[0]["id"]], f"coord worker shows the obligation: {lookup['obligations']}")

    again = estate.run_integrator()
    require(again["processed"] == [], f"a worker-owed block is not retried: {again}")
    require(len([d for d in drops_for(estate, worker, item) if d["kind"] == "action"]) == 1, "no duplicate obligation on rerun")

    git(ws, "-c", "user.email=w@x", "-c", "user.name=w", "merge", "main", check=False)
    (ws / "README.md").write_text("# fixture\n\nline one from main and the worker\n", encoding="utf-8")
    git(ws, "add", "README.md")
    git(ws, "-c", "user.email=w@x", "-c", "user.name=w", "commit", "-qm", f"merge main\n\nManna: {item}")
    resolved = commit(ws, item, "src/after.txt", "after\n", "feat: after the merge")
    resubmitted = estate.submit(item, worker, ws)
    require(resubmitted["superseded"] == [state["entry"]["id"]], "the resubmission supersedes the blocked entry")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == resolved and landed["fast_forward"] is True, f"resolved submission lands: {landed}")
    require((primary / "README.md").read_text().endswith("main and the worker\n"), "the resolution is what landed")
    print("  ok: conflict blocks with evidence, routes one action drop, resubmission lands")


def test_failed_checks(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "checks", base)
    item = estate.create("failing checks")
    worker = Session(base, "worker-checks", named=False)
    estate.claim(item, worker)
    primary = estate.primary
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    commit(ws, item, "src/app.txt", "app v2 BROKEN\n", "feat: broken")
    estate.submit(item, worker, ws)
    tip_before = estate.tip()
    ran = estate.run_integrator()
    outcome = ran["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "checks_failed", f"failed checks block: {outcome}")
    state = estate.item_state(item)
    check = state["entry"]["result"]["checks"][0]
    require(check["ok"] is False and check["exit"] == 1 and "BROKEN found" in Path(check["log"]).read_text(), f"check log is the receipt: {check}")
    require(estate.tip() == tip_before, "a failing candidate never lands")
    require(git(primary, "rev-parse", state["entry"]["result"]["candidate_ref"]) == state["entry"]["result"]["candidate_sha"], "the failing candidate stays pinned for inspection")
    actions = [d for d in drops_for(estate, worker, item) if d["kind"] == "action"]
    require(len(actions) == 1 and "checks_failed" in actions[0]["note"], f"the worker is told what failed: {actions}")
    fixed = commit(ws, item, "src/app.txt", "app v2\n", "fix: unbroken")
    estate.submit(item, worker, ws)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == fixed, f"the fix lands: {landed}")
    print("  ok: failed checks block with the log, the fix lands")


def test_dirty_target_checkout(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "dirty", base)
    item = estate.create("dirty primary")
    worker = Session(base, "worker-dirty", named=False)
    estate.claim(item, worker)
    primary = estate.primary
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    (primary / "README.md").write_text("# fixture\n\nuncommitted operator edit\n", encoding="utf-8")
    source = commit(ws, item, "src/x.txt", "x1\n", "feat: x1")
    estate.submit(item, worker, ws)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and estate.tip() == source, f"a non-overlapping dirty checkout still fast-forwards: {landed}")
    require((primary / "README.md").read_text() == "# fixture\n\nuncommitted operator edit\n", "the operator's uncommitted edit survived the landing")
    require((primary / "src" / "x.txt").read_text() == "x1\n", "the landed file is in the primary working tree")

    (primary / "src" / "x.txt").write_text("x1 with an uncommitted overlap\n", encoding="utf-8")
    second = commit(ws, item, "src/x.txt", "x2\n", "feat: x2")
    estate.submit(item, worker, ws)
    blocked = estate.run_integrator()["processed"][0]
    require(blocked["outcome"] == "blocked" and blocked["reason"] == "target_checkout_busy" and blocked["retryable"] is True, f"an overlapping dirty checkout blocks, retryable: {blocked}")
    require(estate.tip() == source and (primary / "src" / "x.txt").read_text() == "x1 with an uncommitted overlap\n", "nothing moved and the dirty file is untouched")
    require(not (estate.state_dir() / "intent.json").exists(), "a refused landing leaves no intent behind")
    state = estate.item_state(item)
    require(git(primary, "rev-parse", state["entry"]["result"]["candidate_ref"]) == second, "the tested candidate is pinned for the retry")
    require([d for d in drops_for(estate, worker, item) if d["kind"] == "action"] == [], "an operator-side block is not an obligation for the worker")
    git(primary, "checkout", "--", "src/x.txt")
    retried = estate.run_integrator()["processed"][0]
    require(retried["outcome"] == "landed" and retried["integrated_sha"] == second and retried["entry"] == state["entry"]["id"], f"the same entry lands once the checkout is clean: {retried}")
    require((primary / "README.md").read_text().endswith("uncommitted operator edit\n"), "unrelated dirt still preserved")
    print("  ok: dirty target checkout: non-overlapping edits preserved, overlapping edits block and retry")


def test_interruptions(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "interrupt", base)
    primary = estate.primary
    workers = {}
    items = {}
    for key in ("before", "after", "moved"):
        items[key] = estate.create(f"interrupted {key}")
        workers[key] = Session(base, f"worker-int-{key}", named=False)
        estate.claim(items[key], workers[key])
    spaces = {key: Path(estate.workspace(items[key], workers[key])["workspace"]["path"]) for key in items}

    # Interrupted after the landing intent, before the ref update.
    source = commit(spaces["before"], items["before"], "src/before.txt", "before\n", "feat: before")
    estate.submit(items["before"], workers["before"], spaces["before"])
    count = count_commits(primary)
    fault_env = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_intent")
    crashed = integ(["run", "--json"], cwd=primary, env=fault_env)
    require(crashed.returncode == FAULT_EXIT, f"the fault seam must stop the process: {crashed.returncode} {crashed.stderr}")
    intent = json.loads((estate.state_dir() / "intent.json").read_text())
    require(intent["candidate"] == source and intent["base"] == estate.tip() and estate.tip() != source, f"intent durable, ref untouched: {intent}")
    state = estate.item_state(items["before"])
    require(state["state"] == "integrating" and estate.status()["intent"]["entry"] == state["entry"]["id"], f"status shows the landing in flight: {state['state']}")
    blocked_submit = integ(["submit", items["before"], "--json"], cwd=spaces["before"], env=workers["before"].env)
    require(blocked_submit.returncode == 1 and "in flight" in json.loads(blocked_submit.stdout)["error"], "a landing in flight refuses a new submission for that item")
    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    outcome = recovered["recovered"][0]
    require(outcome["outcome"] == "landed" and outcome["recovered"] is True and "before the ref update" in outcome["via"], f"recover lands the tested candidate once: {outcome}")
    require(estate.tip() == source and count_commits(primary) == count + 1, "exactly one commit landed")
    require(not (estate.state_dir() / "intent.json").exists(), "intent retired")
    replay = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    require(replay["recovered"] == [] and count_commits(primary) == count + 1, "recover replay lands nothing")

    # Interrupted after the ref update, before the receipt.
    source = commit(spaces["after"], items["after"], "src/after.txt", "after\n", "feat: after")
    estate.submit(items["after"], workers["after"], spaces["after"])
    count = count_commits(primary)
    fault_env = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_ref_update")
    crashed = integ(["run", "--json"], cwd=primary, env=fault_env)
    require(crashed.returncode == FAULT_EXIT, "fault after the ref update")
    intent = json.loads((estate.state_dir() / "intent.json").read_text())
    candidate = intent["candidate"]
    require(estate.tip() == candidate and count_commits(primary) == count + 1, f"the ref advanced to the candidate before the crash: {estate.tip()} vs {candidate}")
    require(git(primary, "merge-base", "--is-ancestor", source, candidate) == "" and candidate != source, "the candidate merged the submission onto the moved base")
    require(estate.item_state(items["after"])["state"] == "integrating", "receipt incomplete, intent durable")
    ran = estate.run_integrator()
    outcome = ran["recovered"][0]
    require(outcome["outcome"] == "landed" and outcome["recovered"] is True and "already contains" in outcome["via"], f"run completes the receipt without landing again: {outcome}")
    require(ran["processed"] == [] and estate.tip() == candidate and count_commits(primary) == count + 1, "no second landing")
    state = estate.item_state(items["after"])
    require(state["state"] == "landed" and state["entry"]["result"]["recovered"] is True, f"the receipt says recovered: {state['entry']['result']}")

    # Interrupted before the ref update, then the target moves: void and rebuild.
    source = commit(spaces["moved"], items["moved"], "src/moved.txt", "moved\n", "feat: moved")
    estate.submit(items["moved"], workers["moved"], spaces["moved"])
    fault_env = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_intent")
    require(integ(["run", "--json"], cwd=primary, env=fault_env).returncode == FAULT_EXIT, "fault before the ref update")
    stale_candidate = json.loads((estate.state_dir() / "intent.json").read_text())["candidate"]
    moved = estate.external_commit("src/main-moved.txt", "main\n")
    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    outcome = recovered["recovered"][0]
    require(outcome["outcome"] == "requeued" and "moved" in outcome["reason"], f"a moved target voids the intent: {outcome}")
    require(estate.tip() == moved and not (estate.state_dir() / "intent.json").exists(), "nothing landed on the moved target; intent voided")
    require(git(primary, "rev-parse", f"refs/integration/candidates/{outcome['entry']}") == stale_candidate, "the voided candidate stays pinned")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["fast_forward"] is False and git(primary, "merge-base", "--is-ancestor", moved, landed["integrated_sha"]) == "", f"rebuilt on the moved base and landed: {landed}")
    require((primary / "src" / "moved.txt").read_text() == "moved\n" and (primary / "src" / "main-moved.txt").read_text() == "main\n", "both changes present")
    print("  ok: interruption before/after the ref update recovers exactly once; a moved target voids and rebuilds")


def test_authority_and_config_change(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "authority", base)
    item = estate.create("authority change")
    worker = Session(base, "worker-auth", named=False)
    estate.claim(item, worker)
    primary = estate.primary
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/auth.txt", "auth\n", "feat: auth")
    entry = estate.submit(item, worker, ws)["entry"]
    tip_before = estate.tip()

    integ_json(["disable", "--reason", "authority withdrawn"], cwd=primary, env=estate.integrator.env)
    ran = estate.run_integrator()
    require(ran["state"] == "disabled" and ran["retained_queued"] == [entry["id"]] and estate.tip() == tip_before, f"disabled retains the queue and lands nothing: {ran}")

    git(primary, "branch", "release", "main")
    estate.enable(target="release")
    ran = estate.run_integrator()
    outcome = ran["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "config_changed" and outcome["retryable"] is True, f"a changed target fails closed: {outcome}")
    require(estate.tip() == tip_before and estate.tip("release") == tip_before, "no branch moved")

    estate.enable(target="main")
    git(primary, "config", "--file", ".git/config", "--unset", "agent-do.integration.authorized-by")
    invalid = integ(["run", "--json"], cwd=primary, env=estate.integrator.env)
    require(invalid.returncode == 1 and json.loads(invalid.stdout)["state"] == "invalid", f"authority removed means invalid, refuse: {invalid.stdout}")
    require(estate.tip() == tip_before, "invalid policy lands nothing")
    estate.enable(target="main")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source and landed["entry"] == entry["id"], f"restored authority lands the retained entry: {landed}")

    # Reassignment: a submission from a superseded claim is never forwarded.
    item2 = estate.create("reassigned")
    worker_a = Session(base, "worker-reassign-a", named=False)
    worker_b = Session(base, "worker-reassign-b", named=False)
    estate.claim(item2, worker_a)
    ws2 = Path(estate.workspace(item2, worker_a)["workspace"]["path"])
    first = commit(ws2, item2, "src/reassign.txt", "a\n", "feat: by a")
    estate.submit(item2, worker_a, ws2)
    require(manna(["abandon", item2], cwd=primary, env=worker_a.env).returncode == 0, "worker A abandons")
    estate.claim(item2, worker_b)
    tip_before = estate.tip()
    blocked = estate.run_integrator()["processed"][0]
    require(blocked["outcome"] == "blocked" and blocked["reason"] == "reassigned", f"a superseded claim's submission is not forwarded: {blocked}")
    require(estate.tip() == tip_before, "nothing landed for the reassigned item")
    rebound = estate.workspace(item2, worker_b)
    require(rebound["created"] is False and rebound["rebound"] is True and rebound["workspace"]["worker"]["label"] == "worker-reassign-b", f"the replacement inherits the workspace: {rebound}")
    require(git(ws2, "rev-parse", "HEAD") == first, "the inherited branch still carries A's commit")
    second = commit(ws2, item2, "src/reassign.txt", "a then b\n", "feat: by b")
    estate.submit(item2, worker_b, ws2)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == second, f"the replacement's submission lands: {landed}")

    # Closure before landing: a done item is not landed automatically.
    item3 = estate.create("closed before landing")
    worker_c = Session(base, "worker-closed", named=False)
    estate.claim(item3, worker_c)
    ws3 = Path(estate.workspace(item3, worker_c)["workspace"]["path"])
    commit(ws3, item3, "src/closed.txt", "c\n", "feat: closed")
    estate.submit(item3, worker_c, ws3)
    require(manna(["done", item3], cwd=primary, env=worker_c.env).returncode == 0, "the claim-holder closes the item")
    tip_before = estate.tip()
    blocked = estate.run_integrator()["processed"][0]
    require(blocked["outcome"] == "blocked" and blocked["reason"] == "item_closed" and estate.tip() == tip_before, f"a closed item fails closed: {blocked}")
    print("  ok: disabled retains, changed target and removed authority fail closed, reassignment and closure are not forwarded")


def test_managed_replacement(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "managed", base)
    item = estate.create("managed feature")
    primary = estate.primary
    lead = estate.lead
    lead_proof = lead.proof(primary)
    granted = operator_manna(["coordinator", "grant", "--session", lead.name, "--proof", lead_proof, "--item", item, "--reason", "lead for the managed feature"], cwd=primary, env=base)
    require(granted.returncode == 0, f"operator grant failed: {granted.stderr or granted.stdout}")
    required = manna(["managed", "require", item, "--check", "integrated"], cwd=primary, env=lead.env)
    require(required.returncode == 0, f"managed require failed: {required.stderr or required.stdout}")

    # The anchor never shares this process's stdio: an inherited pipe would hold
    # the suite's output open for the anchor's whole life if a step failed.
    anchor_a = subprocess.Popen(["sleep", "600"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _managed_replacement(estate, item, base, anchor_a)
    finally:
        if anchor_a.poll() is None:
            anchor_a.kill()
            anchor_a.wait()


def _managed_replacement(estate: Estate, item: str, base: dict[str, str], anchor_a: subprocess.Popen) -> None:
    primary = estate.primary
    lead = estate.lead
    worker_a = Session(base, "worker-managed-a", anchor=anchor_a, named=False)
    estate.claim(item, worker_a)
    registered_a = estate.workspace(item, worker_a)
    ws_a = Path(registered_a["workspace"]["path"])
    agent_a = registered_a["coord"][0]["agent_id"]
    broken = commit(ws_a, item, "src/app.txt", "app v3 BROKEN\n", "feat: broken by a")
    queued = estate.submit(item, worker_a, ws_a, "a ran nothing")
    entry_a = queued["entry"]
    require(queued["managed"] is True and entry_a["submission"]["source"] == "manna" and entry_a["submission"]["id"].startswith("sub-"), f"managed submission recorded through manna: {entry_a['submission']}")
    assessed = manna_json(["assess", item], cwd=primary, env=lead.env)
    require(assessed["submission_key"] == entry_a["submission"]["id"] and assessed["attempt"] == 1, f"manna holds the same submission: {assessed['submission_key']}")
    blocked = estate.run_integrator()["processed"][0]
    require(blocked["outcome"] == "blocked" and blocked["reason"] == "checks_failed", f"A's submission fails its checks: {blocked}")
    require(blocked["routing"] and blocked["routing"]["state"] == "recorded", f"the obligation must route to A: {blocked['routing']}")
    require([d for d in drops_for(estate, worker_a, item) if d["kind"] == "action"], "A owes an obligation")

    worker_a.kill()
    peers = coord_json(["peers", "--all"], cwd=primary, env=lead.env)["peers"]
    gone = [p for p in peers if p.get("agent_id") == agent_a]
    require(gone and gone[0]["status"] == "dead", f"coord must verify the worker dead: {gone}")
    released = manna(["managed", "release", item, "--reason", "worker died with failing checks"], cwd=primary, env=lead.env)
    require(released.returncode == 0, f"managed release failed: {released.stderr or released.stdout}")
    require(estate.row(item).get("claimed_by") is None and manna_json(["assess", item], cwd=primary, env=lead.env)["attempt"] == 2, "attempt 2, claim released")
    stale_late = integ(["submit", item, "--json"], cwd=ws_a, env=worker_a.env)
    require(stale_late.returncode == 1 and "only the live claimant" in json.loads(stale_late.stdout)["error"], "the dead worker's identity can no longer submit")

    worker_b = Session(base, "worker-managed-b", named=False)
    estate.claim(item, worker_b)
    inherited = estate.workspace(item, worker_b)
    ws_b = Path(inherited["workspace"]["path"])
    require(inherited["created"] and inherited["workspace"]["attempt"] == 2 and inherited["workspace"]["branch"] == f"integration/{item}-a2", f"attempt 2 workspace: {inherited['workspace']}")
    require(inherited["workspace"]["inherited_from"]["sha"] == broken and git(ws_b, "rev-parse", "HEAD") == broken, "the replacement inherits A's branch tip")
    require(ws_a.is_dir() and git(primary, "rev-parse", f"refs/heads/integration/{item}-a1") == broken, "A's worktree and branch are retained, never deleted")
    stale_add = integ(["workspace", "add", item, "--json"], cwd=ws_a, env=worker_a.env)
    require(stale_add.returncode == CONTENDED, "the superseded worker cannot re-register")

    fixed = commit(ws_b, item, "src/app.txt", "app v3\n", "fix: by b")
    queued_b = estate.submit(item, worker_b, ws_b, "sh ./ci.sh passed")
    entry_b = queued_b["entry"]
    require(entry_b["attempt"] == 2 and entry_b["submission"]["manna"]["attempt"] == 2 and queued_b["superseded"] == [], f"attempt 2 submission: {entry_b['submission']}")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == fixed and landed["entry"] == entry_b["id"], f"B lands: {landed}")
    state = estate.item_state(item)
    require(state["state"] == "landed" and state["attempt"] == 2, f"status follows the live attempt: {state['state']} a{state['attempt']}")
    history = {e["id"]: e["status"] for e in json.loads((estate.state_dir() / "queue.json").read_text())["entries"]}
    require(history[entry_a["id"]] == "blocked" and history[entry_b["id"]] == "landed", f"A's entry is history, B's landed: {history}")

    # The coordinator accepts the landing manna already knows about and closes.
    assessed = manna_json(["assess", item], cwd=primary, env=lead.env)
    accepted = manna_json(
        ["accept", item, "--check", "integrated", "--target", fixed, "--evidence", str(Path(state["evidence"]["receipts"]) / "summary.md"), "--submission", assessed["submission_key"], "--attempt", str(assessed["attempt"])],
        cwd=primary,
        env=lead.env,
    )
    require(accepted.get("success", True), f"accept: {accepted}")
    verdict = manna_json(["assess", item], cwd=primary, env=lead.env)
    require(verdict["closable"] is True and verdict["assessment"].startswith("assess:v2:"), f"closable after acceptance at the integrated SHA: {verdict['blockers']}")
    closed = manna(["done", item, "--assessment", verdict["assessment"]], cwd=primary, env=lead.env)
    require(closed.returncode == 0 and estate.row(item)["status"] == "done", f"coordinator closes: {closed.stderr or closed.stdout}")
    print("  ok: managed item: worker dies, release verified through coord, replacement inherits, lands, coordinator accepts at the integrated SHA")


def test_integrator_lock(root: Path, base: dict[str, str]) -> None:
    estate = Estate(root, "lock", base)
    lock_path = estate.state_dir() / "integrator.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        contended = integ(["run", "--json"], cwd=estate.primary, env=estate.integrator.env)
        require(contended.returncode == CONTENDED and "another integrator" in json.loads(contended.stdout)["error"], f"one integrator per repository: {contended.stdout}")
        recover = integ(["recover", "--json"], cwd=estate.primary, env=estate.integrator.env)
        require(recover.returncode == CONTENDED, "recovery also waits for the lock")
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    released = estate.run_integrator()
    require(released["ok"] and released["processed"] == [], "the lock releases")
    print("  ok: one integrator per repository")


# ---------------------------------------------------------------------------
# Round two: the independent review's reproduced blockers and source concerns.
# Each scenario fails on the reviewed engine (90f49ca) and passes on the fix.
# ---------------------------------------------------------------------------


def policy_digest(estate: Estate) -> str:
    return integ_json(["config"], cwd=estate.primary, env=estate.lead.env)["config"]["digest"]


def test_policy_changes_during_checks(root: Path, base: dict[str, str]) -> None:
    """Review blocker 1: the policy in force when the ref moves must be the policy the checks ran under."""
    estate = Estate(root, "policy", base)
    primary = estate.primary

    # (a) A check rewrites the check list to `false` (the reviewer's probe). The
    # reviewed engine landed and reported success; the candidate must instead be
    # revalidated under the policy now in force, which fails it.
    item = estate.create("policy rewritten to false during checks")
    worker = Session(base, "worker-policy-a", named=False)
    estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/feature.txt", "feature\n", "feat: probe")
    estate.enable(checks=["git config --local --replace-all agent-do.integration.check false"])
    estate.submit(item, worker, ws)
    tip_before = estate.tip()
    outcome = estate.run_integrator()["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "checks_failed", f"a policy rewritten during checks is applied before landing: {outcome}")
    require(estate.tip() == tip_before and not (primary / "src" / "feature.txt").exists(), "nothing landed under the superseded policy")
    require(git(primary, "config", "--get-all", "agent-do.integration.check") == "false", "the check really did rewrite the policy on disk")
    state = estate.item_state(item)
    revalidations = state["evidence"]["revalidations"]
    require(len(revalidations) == 1 and revalidations[0]["tested_digest"] != revalidations[0]["live_digest"], f"one revalidation, both digests recorded: {revalidations}")
    checks = state["entry"]["result"]["checks"]
    require(checks == [dict(checks[0], command="false", ok=False)] and checks[0]["pass"] == 2, f"the second pass ran the new policy's check and it failed: {checks}")
    require(revalidations[0]["checks"][0]["command"].startswith("git config") and revalidations[0]["checks"][0]["ok"], "the first pass's checks are kept as history")
    receipts = Path(state["evidence"]["receipts"])
    require((receipts / "check-1.log").is_file() and (receipts / "check-1.pass2.log").is_file(), "both passes leave their logs")
    require(git(primary, "rev-parse", state["entry"]["result"]["candidate_ref"]) == source, "the candidate stays pinned")
    require(len([d for d in drops_for(estate, worker, item) if d["kind"] == "action"]) == 1, "the failure under the new policy is the worker's obligation")

    # (b) A policy edited once during validation (an operator correcting the
    # authority text, here done by the check itself, idempotently) is adopted:
    # the candidate is revalidated under it and lands only when the live policy
    # equals the tested one.
    item_b = estate.create("policy edited once during checks")
    worker_b = Session(base, "worker-policy-b", named=False)
    estate.claim(item_b, worker_b)
    ws_b = Path(estate.workspace(item_b, worker_b)["workspace"]["path"])
    source_b = commit(ws_b, item_b, "src/b.txt", "b\n", "feat: b")
    estate.enable(checks=["git config --local --replace-all agent-do.integration.authorized-by 'fixture operator, rewritten once'", "sh ./ci.sh"])
    before = policy_digest(estate)
    estate.submit(item_b, worker_b, ws_b)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source_b, f"an adopted policy lands after revalidation: {landed}")
    state = estate.item_state(item_b)
    result = state["entry"]["result"]
    require(len(state["evidence"]["revalidations"]) == 1 and state["evidence"]["revalidations"][0]["tested_digest"] == before, f"revalidated once from the queued policy: {state['evidence']['revalidations']}")
    require(result["validation_passes"] == 2 and all(check["ok"] and check["pass"] == 2 for check in result["checks"]), f"the landing's checks are the second pass: {result['checks']}")
    require(result["config_digest"] == result["policy_digest_at_landing"] == policy_digest(estate) != before, f"landed under the policy now in force: {result['config_digest']}")
    require(result["policy_changed_since_test"] is False, "tested and landing digests agree")

    # (c) A policy that keeps moving during its own validation is not trusted:
    # the second change blocks (retryable). The operator settles the policy and
    # the retained entry lands.
    item_c = estate.create("policy moving during validation")
    worker_c = Session(base, "worker-policy-c", named=False)
    estate.claim(item_c, worker_c)
    ws_c = Path(estate.workspace(item_c, worker_c)["workspace"]["path"])
    source_c = commit(ws_c, item_c, "src/c.txt", "c\n", "feat: c")
    estate.enable(checks=["git config --local --add agent-do.integration.check 'sh ./ci.sh'"])
    estate.submit(item_c, worker_c, ws_c)
    tip_before = estate.tip()
    blocked = estate.run_integrator()["processed"][0]
    require(blocked["outcome"] == "blocked" and blocked["reason"] == "config_changed" and blocked["retryable"] is True, f"a policy moving twice blocks, retryable: {blocked}")
    require(estate.tip() == tip_before, "nothing landed under a moving policy")
    state = estate.item_state(item_c)
    require(len(state["evidence"]["revalidations"]) == 2 and "twice" in " ".join(state["entry"]["result"]["detail"]), f"both changes recorded: {state['entry']['result']['detail']}")
    require([d for d in drops_for(estate, worker_c, item_c) if d["kind"] == "action"] == [], "a policy problem is not the worker's obligation")
    estate.enable()
    settled = estate.run_integrator()["processed"][0]
    require(settled["outcome"] == "landed" and settled["integrated_sha"] == source_c and settled["entry"] == state["entry"]["id"], f"the retained entry lands once the policy is settled: {settled}")
    print("  ok: a policy changed during checks is revalidated (once) or refused, never landed under the old one")


def test_recovery_revalidates_policy_and_assignment(root: Path, base: dict[str, str]) -> None:
    """Review blocker 2: recovery before the ref update re-verifies the tested policy and the assignment; after it, only the record is finished."""
    estate = Estate(root, "recovery", base)
    primary = estate.primary
    fault_before = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_intent")

    # (a) The policy changed while a landing sat interrupted before the ref
    # update: the reviewed engine re-landed the old candidate. Now the intent is
    # voided, the entry requeued, and the next run validates under the new policy.
    item = estate.create("policy changed during recovery")
    worker = Session(base, "worker-rec-a", named=False)
    estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/feature.txt", "feature\n", "feat: a")
    tested = policy_digest(estate)
    estate.submit(item, worker, ws)
    count = count_commits(primary)
    require(integ(["run", "--json"], cwd=primary, env=fault_before).returncode == FAULT_EXIT, "fault before the ref update")
    intent = json.loads((estate.state_dir() / "intent.json").read_text())
    estate.enable(checks=["false"])
    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    outcome = recovered["recovered"][0]
    require(outcome["outcome"] == "requeued" and "policy changed" in outcome["reason"] and tested in outcome["reason"], f"a changed policy voids the interrupted landing: {outcome}")
    require(intent.get("config_digest") == tested and (intent.get("worker") or {}).get("proof") == worker.proof(primary) and (intent.get("checks") or [{}])[0].get("ok") and (intent.get("candidate_integrity") or {}).get("ok"), f"the intent carries what recovery must re-verify: {intent}")
    require(estate.tip() != source and count_commits(primary) == count and not (estate.state_dir() / "intent.json").exists(), "nothing landed; intent voided")
    require(git(primary, "rev-parse", f"refs/integration/candidates/{outcome['entry']}") == source, "the voided candidate stays pinned")
    require(estate.item_state(item)["state"] == "queued", "requeued for validation under the current policy")
    blocked = estate.run_integrator()["processed"][0]
    require(blocked["outcome"] == "blocked" and blocked["reason"] == "checks_failed" and estate.tip() != source, f"the new policy is what validates it: {blocked}")
    estate.enable()
    estate.submit(item, worker, ws)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source and count_commits(primary) == count + 1, f"resubmitted under the restored policy, it lands once: {landed}")

    # (b) The assignment moved while a landing sat interrupted: voided and blocked, never landed.
    item_b = estate.create("reassigned during recovery")
    worker_a = Session(base, "worker-rec-b1", named=False)
    worker_b = Session(base, "worker-rec-b2", named=False)
    estate.claim(item_b, worker_a)
    ws_b = Path(estate.workspace(item_b, worker_a)["workspace"]["path"])
    source_b = commit(ws_b, item_b, "src/b.txt", "b\n", "feat: b")
    estate.submit(item_b, worker_a, ws_b)
    count = count_commits(primary)
    require(integ(["run", "--json"], cwd=primary, env=fault_before).returncode == FAULT_EXIT, "fault before the ref update")
    require(manna(["abandon", item_b], cwd=primary, env=worker_a.env).returncode == 0, "worker A abandons while the landing is interrupted")
    estate.claim(item_b, worker_b)
    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    outcome = recovered["recovered"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "reassigned", f"a moved assignment voids the interrupted landing: {outcome}")
    require(estate.tip() != source_b and count_commits(primary) == count and not (estate.state_dir() / "intent.json").exists(), "nothing landed; intent voided")
    require(estate.item_state(item_b)["state"] == "blocked" and "recovering" in " ".join(estate.item_state(item_b)["entry"]["result"]["detail"]), "the block says it was found in recovery")

    # (c) The policy changed after the ref had already advanced: the record is
    # finished (never a second landing) and the change is stated in it.
    item_c = estate.create("policy changed after the ref update")
    worker_c = Session(base, "worker-rec-c", named=False)
    estate.claim(item_c, worker_c)
    ws_c = Path(estate.workspace(item_c, worker_c)["workspace"]["path"])
    commit(ws_c, item_c, "src/c.txt", "c\n", "feat: c")
    tested = policy_digest(estate)
    estate.submit(item_c, worker_c, ws_c)
    count = count_commits(primary)
    fault_after = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_ref_update")
    require(integ(["run", "--json"], cwd=primary, env=fault_after).returncode == FAULT_EXIT, "fault after the ref update")
    candidate = json.loads((estate.state_dir() / "intent.json").read_text())["candidate"]
    require(estate.tip() == candidate and count_commits(primary) == count + 1, "the ref advanced before the crash")
    estate.enable(checks=["false"])
    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    outcome = recovered["recovered"][0]
    require(outcome["outcome"] == "landed" and outcome["recovered"] is True and "already contains" in outcome["via"], f"an advanced ref gets its record finished: {outcome}")
    require(estate.tip() == candidate and count_commits(primary) == count + 1, "no second landing")
    result = estate.item_state(item_c)["entry"]["result"]
    require(result["policy_changed_since_test"] is True and result["config_digest"] == tested != result["policy_digest_at_landing"], f"the record says the policy moved after the test: {result}")
    require("policy changed after this candidate was validated" in Path(result["landed_via"] and estate.item_state(item_c)["evidence"]["receipts"], "summary.md").read_text(), "the summary states it")
    estate.enable()

    # (d) An intent from the reviewed version (no tested policy recorded) fails closed.
    item_d = estate.create("legacy intent")
    worker_d = Session(base, "worker-rec-d", named=False)
    estate.claim(item_d, worker_d)
    ws_d = Path(estate.workspace(item_d, worker_d)["workspace"]["path"])
    source_d = commit(ws_d, item_d, "src/d.txt", "d\n", "feat: d")
    estate.submit(item_d, worker_d, ws_d)
    count = count_commits(primary)
    require(integ(["run", "--json"], cwd=primary, env=fault_before).returncode == FAULT_EXIT, "fault before the ref update")
    legacy = json.loads((estate.state_dir() / "intent.json").read_text())
    for key in ("config_digest", "worker", "checks", "candidate_integrity", "version"):
        legacy.pop(key, None)
    (estate.state_dir() / "intent.json").write_text(json.dumps(legacy), encoding="utf-8")
    outcome = integ_json(["recover"], cwd=primary, env=estate.integrator.env)["recovered"][0]
    require(outcome["outcome"] == "requeued" and "no tested policy" in outcome["reason"] and count_commits(primary) == count, f"an intent without a tested policy is never re-landed: {outcome}")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source_d, "validated afresh, it lands")
    print("  ok: recovery re-verifies policy and assignment before the ref update, and only finishes the record after it")


def test_candidate_tree_integrity(root: Path, base: dict[str, str]) -> None:
    """Review blocker 3: the tree the checks validated must be the candidate commit that lands."""
    estate = Estate(root, "tree", base)
    primary = estate.primary
    cases = [
        ("repaired", "printf 'repaired\\n' > src/feature.txt; sh ./ci.sh", "BROKEN\n", "tree_clean"),
        ("committed", "printf 'repaired\\n' > src/feature.txt && git add src/feature.txt && git -c user.name=c -c user.email=c@x commit -qm 'check commits' && sh ./ci.sh", "BROKEN\n", "head"),
        ("staged", "printf 'staged\\n' > src/feature.txt && git add src/feature.txt && printf 'feature\\n' > src/feature.txt && sh ./ci.sh", "feature\n", "index_clean"),
    ]
    for name, check, content, broken_field in cases:
        item = estate.create(f"candidate {name} by a check")
        worker = Session(base, f"worker-tree-{name}", named=False)
        estate.claim(item, worker)
        ws = Path(estate.workspace(item, worker)["workspace"]["path"])
        source = commit(ws, item, "src/feature.txt", content, f"feat: {name}")
        estate.enable(checks=[check])
        estate.submit(item, worker, ws)
        tip_before = estate.tip()
        outcome = estate.run_integrator()["processed"][0]
        require(outcome["outcome"] == "blocked" and outcome["reason"] == "candidate_changed" and outcome["retryable"] is False, f"{name}: a check that changed the tree must not land: {outcome}")
        require(estate.tip() == tip_before and not (primary / "src" / "feature.txt").exists(), f"{name}: nothing landed")
        state = estate.item_state(item)
        result = state["entry"]["result"]
        integrity = result["candidate_integrity"]
        require(integrity["ok"] is False and integrity["candidate"] == source, f"{name}: integrity recorded: {integrity}")
        if broken_field == "head":
            require(integrity["head"] != source, f"{name}: HEAD moved: {integrity}")
        else:
            require(integrity[broken_field] is False, f"{name}: {broken_field} must be false: {integrity}")
        if name == "staged":
            require(integrity["tree_clean"] is True, f"{name}: the working tree matched; only the index moved: {integrity}")
        require(any("src/feature.txt" in line for line in integrity["changed"]), f"{name}: the changed path is named: {integrity['changed']}")
        require(all(check["ok"] for check in result["checks"]), f"{name}: the checks themselves passed on the altered tree: {result['checks']}")
        patch = Path(integrity["patch"])
        require(patch.is_file() and "src/feature.txt" in patch.read_text(encoding="utf-8"), f"{name}: the drift patch is the receipt")
        require(git(primary, "rev-parse", result["candidate_ref"]) == source, f"{name}: the original candidate stays pinned")
        require("candidate-drift.patch" in state["next_action"], f"{name}: the next action points at the drift: {state['next_action']}")
        actions = [d for d in drops_for(estate, worker, item) if d["kind"] == "action"]
        require(len(actions) == 1 and "candidate_changed" in actions[0]["note"], f"{name}: the worker owes the fix: {actions}")

    # Untracked build output is outside the landed tree: reported, allowed.
    item = estate.create("untracked build output")
    worker = Session(base, "worker-tree-untracked", named=False)
    estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/built.txt", "built\n", "feat: built")
    estate.enable(checks=["echo artifact > build.out; sh ./ci.sh"])
    estate.submit(item, worker, ws)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source, f"untracked output does not block: {landed}")
    integrity = estate.item_state(item)["entry"]["result"]["candidate_integrity"]
    require(integrity["ok"] is True and integrity["untracked"] == ["build.out"], f"the artifact is reported, not landed: {integrity}")
    require(not (primary / "build.out").exists(), "the artifact never reached the target checkout")
    print("  ok: a check that repairs, stages or commits in the candidate blocks with the drift; untracked output is reported and allowed")


def test_landing_tail_recovery(root: Path, base: dict[str, str]) -> None:
    """Source concern: the intent is retired after the queue row, receipt, routing and audit, so a crash in the tail is finished, never re-landed."""
    estate = Estate(root, "tail", base)
    primary = estate.primary
    item = estate.create("crash after the landed row")
    worker = Session(base, "worker-tail", named=False)
    estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/tail.txt", "tail\n", "feat: tail")
    estate.submit(item, worker, ws)
    count = count_commits(primary)
    fault_env = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_landed_row")
    require(integ(["run", "--json"], cwd=primary, env=fault_env).returncode == FAULT_EXIT, "fault after the landed row")
    require(estate.tip() == source and count_commits(primary) == count + 1, "the ref moved")
    entries = json.loads((estate.state_dir() / "queue.json").read_text())["entries"]
    entry = next(row for row in entries if row["item"] == item)
    require(entry["status"] == "landed" and entry["result"]["integrated_sha"] == source and not entry.get("routing"), f"the landed row is durable before routing: {entry['status']} {entry.get('routing')}")
    require((estate.state_dir() / "intent.json").exists(), "the intent survives until the record is complete")
    require(drops_for(estate, worker, item) == [], "no drop was sent before the crash")
    require(not (Path(entry["receipts"]) / "summary.md").exists(), "no summary yet")

    recovered = integ_json(["recover"], cwd=primary, env=estate.integrator.env)
    outcome = recovered["recovered"][0]
    require(outcome["outcome"] == "landed" and outcome["recovered"] is True and outcome["tail_recovered"] is True, f"recovery finishes the tail: {outcome}")
    require(estate.tip() == source and count_commits(primary) == count + 1, "no second landing")
    require(not (estate.state_dir() / "intent.json").exists(), "intent retired last")
    info = [d for d in drops_for(estate, worker, item) if d["kind"] == "info"]
    require(len(info) == 1, f"exactly one info drop after recovery: {info}")
    state = estate.item_state(item)
    require(state["state"] == "landed" and len(state["evidence"]["routing"]) == 1 and Path(state["evidence"]["receipts"], "summary.md").is_file(), f"record complete: {state['evidence']['routing']}")
    events = [json.loads(line) for line in (estate.state_dir() / "events.jsonl").read_text().splitlines() if line.strip()]
    kinds = [event["kind"] for event in events if event.get("entry") == entry["id"] and event["kind"] in {"landed", "landed_tail_recovered"}]
    require(kinds == ["landed_tail_recovered"], f"the audit line is written once, as a recovered tail: {kinds}")
    replay = estate.run_integrator()
    require(replay["processed"] == [] and replay["recovered"] == [], f"replay finds nothing: {replay}")
    require(len([d for d in drops_for(estate, worker, item) if d["kind"] == "info"]) == 1, "no duplicate drop on replay")
    print("  ok: a crash after the landed row is finished by recovery: one drop, one audit line, intent retired last")


def test_candidate_ownership(root: Path, base: dict[str, str]) -> None:
    """Source concern: a detached worktree at the candidate path is adopted only with the integrator's own marker."""
    estate = Estate(root, "owner", base)
    primary = estate.primary
    item = estate.create("foreign candidate tree")
    worker = Session(base, "worker-owner", named=False)
    estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/owner.txt", "owner\n", "feat: owner")
    estate.submit(item, worker, ws)

    git(primary, "worktree", "add", "--detach", str(estate.candidate), "main")
    (estate.candidate / "README.md").write_text("# fixture\n\nsomeone's uncommitted edit\n", encoding="utf-8")
    (estate.candidate / "notes.txt").write_text("untracked notes\n", encoding="utf-8")
    tip_before = estate.tip()
    refused = integ(["run", "--json"], cwd=primary, env=estate.integrator.env)
    payload = json.loads(refused.stdout)
    require(refused.returncode == 1 and "did not create" in payload["error"] and payload["candidate_path"] == str(estate.candidate), f"a foreign detached worktree is refused: {payload}")
    require((estate.candidate / "README.md").read_text(encoding="utf-8").endswith("someone's uncommitted edit\n") and (estate.candidate / "notes.txt").is_file(), "the foreign tree is untouched")
    require(estate.tip() == tip_before and estate.item_state(item)["state"] == "queued", "nothing landed; the entry waits")
    require(not (estate.state_dir() / "candidate.json").exists(), "no ownership was claimed over it")

    git(primary, "worktree", "remove", "--force", str(estate.candidate))
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source, f"with the path free, the integrator creates its own tree: {landed}")
    owned = json.loads((estate.state_dir() / "candidate.json").read_text())
    require(owned["path"] == str(estate.candidate) and Path(owned["marker"]).is_file(), f"ownership recorded: {owned}")
    require(Path(owned["marker"]).parent == Path(git(estate.candidate, "rev-parse", "--path-format=absolute", "--git-dir")), "the marker lives in the candidate worktree's own git dir")
    again = estate.run_integrator()
    require(again["ok"] and again["processed"] == [], "the owned tree is adopted on the next run")
    print("  ok: a candidate worktree is reset only when it carries the integrator's own marker")


def test_assignment_rechecked_before_landing(root: Path, base: dict[str, str]) -> None:
    """Source concern: the assignment is re-read immediately before the ref update, not only before the checks."""
    estate = Estate(root, "fresh", base)
    primary = estate.primary
    item = estate.create("reassigned while the checks ran")
    worker_a = Session(base, "worker-fresh-a", named=False)
    worker_b = Session(base, "worker-fresh-b", named=False)
    estate.claim(item, worker_a)
    ws = Path(estate.workspace(item, worker_a)["workspace"]["path"])
    source = commit(ws, item, "src/fresh.txt", "fresh\n", "feat: fresh")
    # The check itself moves the claim on the canonical board, standing in for a
    # release and a new claim that happen while a long check runs.
    reassign = (
        f"(cd {shlex.quote(str(primary))} && "
        f"MANNA_SESSION_ID={worker_a.name} MANNA_SESSION_TOKEN={worker_a.env['MANNA_SESSION_TOKEN']} {shlex.quote(str(MANNA))} abandon {item} >/dev/null && "
        f"MANNA_SESSION_ID={worker_b.name} MANNA_SESSION_TOKEN={worker_b.env['MANNA_SESSION_TOKEN']} {shlex.quote(str(MANNA))} claim {item} >/dev/null) && sh ./ci.sh"
    )
    estate.enable(checks=[reassign])
    estate.submit(item, worker_a, ws)
    tip_before = estate.tip()
    outcome = estate.run_integrator()["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "reassigned", f"a claim that moved during the checks is caught before the ref update: {outcome}")
    require(estate.tip() == tip_before and estate.row(item)["claimed_by"] == worker_b.name, "nothing landed; the board shows the new claimant")
    result = estate.item_state(item)["entry"]["result"]
    require(all(check["ok"] for check in result["checks"]) and "immediately before the ref update" in " ".join(result["detail"]), f"the checks passed; the recheck refused: {result['detail']}")
    print("  ok: assignment freshness is rechecked after the checks, immediately before landing")


def test_check_environment(root: Path, base: dict[str, str]) -> None:
    """The check runs the candidate's own scripts: the integrator's identity and credentials are withheld from it."""
    estate = Estate(root, "env", base)
    item = estate.create("check environment")
    worker = Session(base, "worker-env", named=False)
    estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/env.txt", "env\n", "feat: env")
    probe = (
        'test -z "$MANNA_SESSION_TOKEN" && test -z "$MANNA_SESSION_ID" && test "$MANNA_OPERATOR" = 0 && test -z "$FIXTURE_API_KEY" '
        '&& test -z "$CLAUDE_SESSION_ID" && test -z "$CLAUDE_CODE_SESSION_ID" '
        '&& test -n "$AGENT_GIT_INTEGRATION_CANDIDATE" && test -n "$AGENT_GIT_INTEGRATION_POLICY" && test -n "$AGENT_DO_HOME" && sh ./ci.sh'
    )
    estate.enable(checks=[probe])
    estate.submit(item, worker, ws)
    withheld = {
        "FIXTURE_API_KEY": "leak-me",
        "CLAUDE_SESSION_ID": "integrator-hook-session",
        "CLAUDE_CODE_SESSION_ID": "integrator-native-session",
    }
    landed = estate.run_integrator(env=estate.integrator.env | withheld)["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source, f"the check saw no identity or secret and still had its own variables: {landed}")
    log = Path(estate.item_state(item)["entry"]["result"]["checks"][0]["log"]).read_text(encoding="utf-8")
    require("withheld from the environment:" in log and "MANNA_SESSION_TOKEN" in log
            and all(name in log and value not in log for name, value in withheld.items()),
            f"names withheld are logged, values never: {log}")
    print("  ok: checks run without the integrator's identity or credential-shaped variables")


def test_reclaim_voids_queued_submission(root: Path, base: dict[str, str]) -> None:
    """Re-review blocker (queued path): a submission authorizes under the exact claim it was made from; the same worker releasing and reclaiming the item holds a new claim, so the old submission is refused, never landed."""
    estate = Estate(root, "reclaim", base)
    primary = estate.primary
    item = estate.create("same worker reclaims")
    worker = Session(base, "worker-reclaim", named=False)
    first = estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/feature.txt", "version A\n", "feat: A")
    entry = estate.submit(item, worker, ws)["entry"]
    require(manna(["abandon", item], cwd=primary, env=worker.env).returncode == 0, "the worker releases the item")
    second = estate.claim(item, worker)
    require(second["claim_token_hash"] == first["claim_token_hash"] and second["claimed_at"] != first["claimed_at"], f"same proof, new claim: {first['claimed_at']} -> {second['claimed_at']}")
    count = count_commits(primary)
    outcome = estate.run_integrator()["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "claim_changed", f"a submission from the earlier claim is refused, not landed: {outcome}")
    require(estate.tip() != source and count_commits(primary) == count, "nothing landed")
    require(entry["worker"]["claimed_at"] == first["claimed_at"] and entry["worker"]["proof"] == worker.proof(primary) and entry["work_order"]["digest"] == first["handoff_digest"], f"the submission pinned the claim incarnation and the work order: {entry['worker']} {entry['work_order']}")
    state = estate.item_state(item)
    detail = " ".join(state["entry"]["result"]["detail"])
    require(first["claimed_at"] in detail and second["claimed_at"] in detail and "same worker" in detail, f"the block names both claims: {detail}")
    require("workspace add" in state["next_action"] and "submit" in state["next_action"], f"the next action is a fresh registration and submission: {state['next_action']}")
    actions = [d for d in drops_for(estate, worker, item) if d.get("kind") == "action"]
    require(len(actions) == 1, f"one action drop reaches the worker on the item: {actions}")
    refused = integ(["submit", item, "--json"], cwd=ws, env=worker.env)
    error = json.loads(refused.stdout).get("error", "") if refused.stdout.strip() else refused.stderr
    require(refused.returncode == 1 and "earlier claim" in error and "workspace add" in error, f"a workspace bound to the earlier claim does not submit: {refused.stdout} {refused.stderr}")
    rebound = estate.workspace(item, worker)
    require(rebound["rebound"] is True and rebound["claim_changed"] is True and rebound["stale_submissions"] == [entry["id"]], f"re-registering rebinds to the new claim and names the voided submission: {rebound}")
    record = rebound["workspace"]
    require(record["worker"]["claimed_at"] == second["claimed_at"] and any(h.get("event") == "rebound" and h.get("claim_changed") for h in record["history"]), f"the record carries the new claim and the rebinding in its history: {record['worker']} {record['history']}")
    fresh = estate.submit(item, worker, ws)
    require(fresh["superseded"] == [entry["id"]] and fresh["entry"]["worker"]["claimed_at"] == second["claimed_at"], f"the fresh submission supersedes the old one under the new claim: {fresh['superseded']}")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source and count_commits(primary) == count + 1, f"submitted again under the live claim, it lands once: {landed}")
    require(estate.item_state(item)["entry"]["result"]["assignment_changed_since_test"] is False, "the record says the assignment held through the landing")

    # A submission recorded before claim binding existed (no claimed_at) fails closed.
    item_l = estate.create("legacy submission")
    worker_l = Session(base, "worker-reclaim-legacy", named=False)
    estate.claim(item_l, worker_l)
    ws_l = Path(estate.workspace(item_l, worker_l)["workspace"]["path"])
    source_l = commit(ws_l, item_l, "src/legacy.txt", "legacy\n", "feat: legacy")
    legacy_id = estate.submit(item_l, worker_l, ws_l)["entry"]["id"]
    queue_path = estate.state_dir() / "queue.json"
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    for row in queue["entries"]:
        if row["id"] == legacy_id:
            row["worker"] = {"label": row["worker"]["label"], "proof": row["worker"]["proof"]}
    queue_path.write_text(json.dumps(queue), encoding="utf-8")
    count = count_commits(primary)
    outcome = estate.run_integrator()["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "claim_changed" and count_commits(primary) == count, f"a submission without a claim incarnation is never landed: {outcome}")
    require("recorded no claim incarnation" in " ".join(estate.item_state(item_l)["entry"]["result"]["detail"]), "the block says the evidence is missing")
    again = estate.workspace(item_l, worker_l)
    require(again["rebound"] is False and again["stale_submissions"] == [legacy_id], f"the workspace is still bound to the live claim; the unbound submission is named: {again}")
    estate.submit(item_l, worker_l, ws_l)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source_l and count_commits(primary) == count + 1, "submitted with its binding, it lands")
    print("  ok: a queued submission from an earlier claim is refused, even by the same worker; a fresh submission under the live claim lands")


def test_reclaim_voids_interrupted_landing(root: Path, base: dict[str, str]) -> None:
    """Re-review blocker (recovery path): a landing interrupted before the ref update is voided when the same worker released and reclaimed the item; after the ref update the record is finished and says the assignment changed."""
    estate = Estate(root, "reclaim-recover", base)
    primary = estate.primary
    fault_before = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_intent")
    fault_after = dict(estate.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_ref_update")

    # (a) Interrupted before the ref update, then released and reclaimed by the same worker.
    item = estate.create("reclaimed during recovery")
    worker = Session(base, "worker-rr-a", named=False)
    first = estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/feature.txt", "version A\n", "feat: A")
    entry_id = estate.submit(item, worker, ws)["entry"]["id"]
    count = count_commits(primary)
    require(integ(["run", "--json"], cwd=primary, env=fault_before).returncode == FAULT_EXIT, "fault before the ref update")
    intent = json.loads((estate.state_dir() / "intent.json").read_text(encoding="utf-8"))
    require(manna(["abandon", item], cwd=primary, env=worker.env).returncode == 0, "released while the landing is interrupted")
    second = estate.claim(item, worker)
    require(second["claimed_at"] != first["claimed_at"], "a new claim by the same worker")
    outcome = integ_json(["recover"], cwd=primary, env=estate.integrator.env)["recovered"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "claim_changed", f"recovery refuses the unperformed landing: {outcome}")
    require(estate.tip() != source and count_commits(primary) == count and not (estate.state_dir() / "intent.json").exists(), "nothing landed; intent voided")
    require(intent["worker"]["claimed_at"] == first["claimed_at"] and intent["work_order"]["digest"] == first["handoff_digest"], f"the intent pinned the claim incarnation and the work order: {intent}")
    require(git(primary, "rev-parse", f"refs/integration/candidates/{entry_id}") == source, "the candidate stays pinned")
    detail = " ".join(estate.item_state(item)["entry"]["result"]["detail"])
    require("recovering" in detail and first["claimed_at"] in detail, f"the block says it was found in recovery and names the claim: {detail}")
    rebound = estate.workspace(item, worker)
    require(rebound["rebound"] is True and rebound["claim_changed"] is True, f"rebinding under the new claim: {rebound}")
    estate.submit(item, worker, ws)
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source and count_commits(primary) == count + 1, f"a fresh submission under the live claim lands once: {landed}")

    # (b) Interrupted after the ref update, then released and reclaimed: the
    # record is finished, never a second landing, and it says the assignment changed.
    item_b = estate.create("reclaimed after the ref update")
    worker_b = Session(base, "worker-rr-b", named=False)
    estate.claim(item_b, worker_b)
    ws_b = Path(estate.workspace(item_b, worker_b)["workspace"]["path"])
    commit(ws_b, item_b, "src/b.txt", "b\n", "feat: b")
    estate.submit(item_b, worker_b, ws_b)
    count = count_commits(primary)
    require(integ(["run", "--json"], cwd=primary, env=fault_after).returncode == FAULT_EXIT, "fault after the ref update")
    candidate = json.loads((estate.state_dir() / "intent.json").read_text(encoding="utf-8"))["candidate"]
    require(estate.tip() == candidate and count_commits(primary) == count + 1, "the ref advanced before the crash")
    require(manna(["abandon", item_b], cwd=primary, env=worker_b.env).returncode == 0, "released after the ref moved")
    second_b = estate.claim(item_b, worker_b)
    outcome = integ_json(["recover"], cwd=primary, env=estate.integrator.env)["recovered"][0]
    require(outcome["outcome"] == "landed" and outcome["recovered"] is True and "already contains" in outcome["via"], f"an advanced ref gets its record finished: {outcome}")
    require(estate.tip() == candidate and count_commits(primary) == count + 1 and not (estate.state_dir() / "intent.json").exists(), "no second landing; intent retired")
    result = estate.item_state(item_b)["entry"]["result"]
    require(result["assignment_changed_since_test"] is True and result["assignment_at_landing"]["claimed_at"] == second_b["claimed_at"], f"the record says the claim changed after the test: {result['assignment_at_landing']}")
    require("assignment changed after this candidate was validated" in Path(estate.item_state(item_b)["evidence"]["receipts"], "summary.md").read_text(encoding="utf-8"), "the summary states it")

    # (c) An intent without a claim binding (written before binding existed) is
    # voided, never re-landed; the next run judges the submission afresh.
    item_c = estate.create("legacy intent without claim binding")
    worker_c = Session(base, "worker-rr-c", named=False)
    estate.claim(item_c, worker_c)
    ws_c = Path(estate.workspace(item_c, worker_c)["workspace"]["path"])
    source_c = commit(ws_c, item_c, "src/c.txt", "c\n", "feat: c")
    estate.submit(item_c, worker_c, ws_c)
    count = count_commits(primary)
    require(integ(["run", "--json"], cwd=primary, env=fault_before).returncode == FAULT_EXIT, "fault before the ref update")
    intent_path = estate.state_dir() / "intent.json"
    legacy = json.loads(intent_path.read_text(encoding="utf-8"))
    legacy["worker"] = {"label": legacy["worker"]["label"], "proof": legacy["worker"]["proof"]}
    legacy.pop("work_order", None)
    intent_path.write_text(json.dumps(legacy), encoding="utf-8")
    outcome = integ_json(["recover"], cwd=primary, env=estate.integrator.env)["recovered"][0]
    require(outcome["outcome"] == "requeued" and "no claim binding" in outcome["reason"] and count_commits(primary) == count, f"an intent without a claim binding is never re-landed: {outcome}")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source_c and count_commits(primary) == count + 1, "judged afresh against the live claim, it lands")
    print("  ok: recovery before the ref update refuses a landing whose claim changed; after it, the record is finished and says so")


def test_work_order_binding(root: Path, base: dict[str, str]) -> None:
    """The work-order binding is part of the assignment: a submission answers one sealed revision, and a reseal since blocks it before the checks and immediately before the ref update."""
    estate = Estate(root, "workorder", base)
    primary = estate.primary
    item = estate.create("work order resealed")
    worker = Session(base, "worker-wo", named=False)
    row = estate.claim(item, worker)
    ws = Path(estate.workspace(item, worker)["workspace"]["path"])
    source = commit(ws, item, "src/feature.txt", "feature\n", "feat: wo")
    entry = estate.submit(item, worker, ws)["entry"]
    handoff = primary / row["prompt"]
    handoff.write_text(handoff.read_text(encoding="utf-8") + "\nRevised: also cover the edge case.\n", encoding="utf-8")
    sealed = manna(["handoff", "seal", item], cwd=primary, env=worker.env)
    require(sealed.returncode == 0, f"the claim holder reseals the revised work order: {sealed.stderr or sealed.stdout}")
    revised = estate.row(item)
    require(row["handoff_digest"] and revised["handoff_digest"] != row["handoff_digest"] and revised["claimed_at"] == row["claimed_at"], "a new digest, the same claim")
    count = count_commits(primary)
    outcome = estate.run_integrator()["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "work_order_revised", f"a submission against the earlier work order is refused: {outcome}")
    require(estate.tip() != source and count_commits(primary) == count, "nothing landed")
    require(entry["work_order"]["digest"] == row["handoff_digest"], "the submission pinned the sealed work order")
    state = estate.item_state(item)
    require("resealed" in " ".join(state["entry"]["result"]["detail"]) and "submit" in state["next_action"], f"the block names the reseal and the next action: {state['entry']['result']['detail']}")
    require(len([d for d in drops_for(estate, worker, item) if d.get("kind") == "action"]) == 1, "one action drop to the worker")
    again = estate.workspace(item, worker)
    require(again["rebound"] is False and again["work_order_rebound"] is True and again["workspace"]["work_order"]["digest"] == revised["handoff_digest"], f"the workspace record follows the work order without rebinding the claim: {again}")
    fresh = estate.submit(item, worker, ws)
    require(fresh["entry"]["work_order"]["digest"] == revised["handoff_digest"] and fresh["superseded"] == [entry["id"]], "the fresh submission answers the revised order")
    landed = estate.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] == source and count_commits(primary) == count + 1, f"it lands once: {landed}")

    # Resealed while the checks ran: caught immediately before the ref update.
    item_b = estate.create("work order resealed during the checks")
    worker_b = Session(base, "worker-wo-b", named=False)
    row_b = estate.claim(item_b, worker_b)
    ws_b = Path(estate.workspace(item_b, worker_b)["workspace"]["path"])
    commit(ws_b, item_b, "src/b.txt", "b\n", "feat: b")
    reseal = (
        f"(cd {shlex.quote(str(primary))} && printf '\\nRevised during validation.\\n' >> {shlex.quote(row_b['prompt'])} && "
        f"MANNA_SESSION_ID={worker_b.name} MANNA_SESSION_TOKEN={worker_b.env['MANNA_SESSION_TOKEN']} {shlex.quote(str(MANNA))} handoff seal {item_b} >/dev/null) && sh ./ci.sh"
    )
    estate.enable(checks=[reseal])
    estate.submit(item_b, worker_b, ws_b)
    count = count_commits(primary)
    outcome = estate.run_integrator()["processed"][0]
    require(outcome["outcome"] == "blocked" and outcome["reason"] == "work_order_revised", f"a reseal during the checks is caught before the ref update: {outcome}")
    result = estate.item_state(item_b)["entry"]["result"]
    require(all(check["ok"] for check in result["checks"]) and "immediately before the ref update" in " ".join(result["detail"]) and count_commits(primary) == count, f"the checks passed; the recheck refused: {result['detail']}")
    require(estate.row(item_b)["handoff_digest"] != row_b["handoff_digest"], "the board shows the reseal")
    estate.enable()
    print("  ok: a submission answers one sealed work order; a reseal since blocks it before the checks and before the ref update")


def test_target_move_at_checked_out_ref_effect(root, base):
    f = Estate(root, "final-ref-race", base)
    item = f.create("Target moves between final check and Git effect")
    worker = Session(base, "final-ref-worker", named=False)
    f.claim(item, worker)
    ws = Path(f.workspace(item, worker)["workspace"]["path"])
    mid = commit(ws, item, "src/step.txt", "step one\n", "feat: first step")
    source = commit(ws, item, "src/step.txt", "step two\n", "feat: second step")
    f.submit(item, worker, ws)
    real_git = shutil.which("git")
    shim = root / "git-race-bin"
    shim.mkdir()
    marker = root / "git-race-happened"
    # One real, concurrent-equivalent Git fast-forward at the precise process
    # boundary after the gate's read, before Git resolves the holder's HEAD.
    (shim / "git").write_text("#!" + sys.executable + "\n" +
        "import os,sys,pathlib,subprocess\n" +
        f"real={real_git!r}; marker=pathlib.Path({str(marker)!r})\n" +
        f"if ('merge' in sys.argv[1:] or ('update-ref' in sys.argv[1:] and '--stdin' in sys.argv[1:])) and pathlib.Path.cwd()==pathlib.Path({str(f.primary)!r}) and not marker.exists():\n" +
        " marker.touch()\n" + f" subprocess.run([real,'merge','--ff-only',{mid!r}],check=True,stdout=subprocess.DEVNULL)\n" +
        "os.execv(real,[real,*sys.argv[1:]])\n")
    (shim / "git").chmod(0o755)
    result = f.run_integrator(env=dict(f.integrator.env, PATH=str(shim) + os.pathsep + base["PATH"]))["processed"][0]
    state = f.item_state(item)["entry"]
    require(marker.exists(), "race injection executed")
    require(result["outcome"] == "landed" and f.tip() == source, str(result))
    require(state["rebuilds"] and state["result"]["base_sha"] == mid, "a target move at final effect must rebuild and validate against that exact base")
    print("  ok: checked-out target moves at the final effect, then rebuilds and validates")


class ReviewedEstate(Estate):
    def __init__(self, root, name, base):
        super().__init__(root, name, base, enable=False)
        self.worker = Session(base, name + "-author", named=False)
        grants = []
        for actor in (self.lead, self.integrator, self.worker):
            grants.append({"id": "fixture-" + actor.name, "coordinator_id": actor.name,
                "coordinator_proof": actor.proof(self.primary), "scope": {"project": True, "items": [], "tracks": []},
                "reason": "isolated test grant", "granted_at": "2026-11-01T00:00:00Z", "granted_by": "fixture",
                "authority": {"capabilities": ["configure", "review", "integrate", "accept"], "delegable": []}})
        (self.primary / ".manna/coordinators.json").write_text(json.dumps({"version": 2, "grants": grants}))
        self.enable()
        self.item = self.create("Reviewed feature " + name)
        manna_json(["managed", "require", self.item, "--check", "installed"], cwd=self.primary, env=self.lead.env)
        self.claim(self.item, self.worker)
        self.ws = Path(self.workspace(self.item, self.worker)["workspace"]["path"])

    def enable(self, target="main", checks=None):
        args = ["enable", "--target", target, "--review-policy", "review-and-checks", "--authorized-by", "isolated fixture"]
        for check in checks or ["sh ./ci.sh"]:
            args += ["--check", check]
        return integ_json(args, cwd=self.primary, env=self.integrator.env)

    def change(self, path="src/feature.txt", content="reviewed\n"):
        source = commit(self.ws, self.item, path, content, "feat: reviewed")
        return self.submit(self.item, self.worker, self.ws)["entry"], source

    def approve(self, entry, *, candidate=None, base=None, actor=None):
        args = ["review", self.item, "--submission", entry["submission"]["id"], "--attempt", str(entry["attempt"]), "--evidence", "inspected exact submitted changes"]
        if candidate:
            args += ["--candidate", candidate, "--base", base]
        return integ_json(args, cwd=self.primary, env=(actor or self.lead).env)

    def revoke(self, approval):
        return integ_json(["revoke-review", self.item, "--approval", approval, "--reason", "review withdrawn"], cwd=self.primary, env=self.lead.env)


def test_review_decisions_and_final_acceptance(root, base):
    f = ReviewedEstate(root, "review-decisions", base)
    entry, source = f.change()
    before = f.tip()
    blocked = f.run_integrator()["processed"][0]
    require(blocked["reason"] == "review_required" and f.tip() == before, str(blocked))
    require(not (Path(entry["receipts"]) / "check-1.log").exists(), "missing approval must block before checks")
    self_review = integ(["review", f.item, "--submission", entry["submission"]["id"], "--attempt", "1", "--evidence", "self"], cwd=f.primary, env=f.worker.env)
    require(self_review.returncode != 0 and "independent_review_required" in self_review.stderr, "author with grants cannot self-review")
    approved = f.approve(entry)["managed"]["acceptances"][-1]
    require(approved["reviewer"]["principal"]["session"] == f.lead.name, "reviewer proof and appointment at issuance")
    require(f.item_state(f.item)["review"]["approval"]["integration"]["id"] == approved["integration"]["id"], "status sees a newly issued approval before the next run")
    f.revoke(approved["integration"]["id"])
    require("approval_revoked" in f.item_state(f.item)["review"]["blocker"], "status re-reads revocation instead of showing its cached review")
    require(f.run_integrator()["processed"][0]["reason"] == "approval_revoked", "revocation blocks")
    f.approve(entry)
    f.revoke(approved["integration"]["id"])
    events = manna_json(["managed", "history", f.item], cwd=f.primary, env=f.lead.env)["events"]
    require(events[-1]["detail"]["approval"]["integration"]["id"] == approved["integration"]["id"], "revocation audit names the affected older approval, not the latest decision")
    fresh = f.submit(f.item, f.worker, f.ws)["entry"]
    require(fresh["submission"]["id"] != entry["submission"]["id"], "new submission id even for unchanged bytes")
    require(f.run_integrator()["processed"][0]["reason"] == "review_required", "resubmission invalidates old approval")
    stale = integ(["review", f.item, "--submission", entry["submission"]["id"], "--attempt", "1", "--evidence", "stale"], cwd=f.primary, env=f.lead.env)
    require(stale.returncode != 0 and "stale_submission" in stale.stderr, "stale approval request refuses")
    f.approve(fresh)
    landed = f.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and f.tip() == source, str(landed))
    assess = manna_json(["assess", f.item], cwd=f.primary, env=f.lead.env)
    require(not assess["closable"] and "installed" in assess["outstanding_checks"], "landing and review never satisfy installed acceptance")
    require(f.row(f.item)["status"] == "in_progress", "integration never closes")
    require(f.run_integrator()["processed"] == [], "landed submission is never replayed")
    print("  ok: missing/revoked/stale/self approval, resubmission and separate final acceptance")


def test_review_reuse_requires_exact_blob_changes(root, base):
    f = ReviewedEstate(root, "review-reuse", base)
    entry, source = f.change()
    approval = f.approve(entry)["managed"]["acceptances"][-1]["integration"]["id"]
    moved = f.external_commit("unrelated.txt", "new target content\n")
    landed = f.run_integrator()["processed"][0]
    require(landed["outcome"] == "landed" and landed["integrated_sha"] != source, str(landed))
    result = f.item_state(f.item)["entry"]
    require(result["result"]["base_sha"] == moved and result["gate"]["approval"] == approval, "rebuild checks reused only exact submitted blob transitions")

    g = ReviewedEstate(root, "review-changed-candidate", base)
    # Distant lines merge cleanly but change the same file's old/new blobs.
    text = "".join(f"line {n}\n" for n in range(30))
    initial = g.external_commit("src/shared.txt", text)
    git(g.ws, "merge", "--ff-only", initial)
    entry, _ = g.change("src/shared.txt", text.replace("line 1\n", "worker line\n"))
    g.approve(entry)
    g.external_commit("src/shared.txt", text.replace("line 28\n", "target line\n"))
    blocked = g.run_integrator()["processed"][0]
    require(blocked["reason"] == "review_content_changed", str(blocked))
    result = g.item_state(g.item)["entry"]["result"]
    require(not (Path(entry["receipts"]) / "check-1.log").exists(), "changed integration content waits for review before checks")
    g.approve(entry, candidate=result["candidate_sha"], base=result["base_sha"])
    require(g.run_integrator()["processed"][0]["outcome"] == "landed", "exact changed candidate can receive a new review")
    print("  ok: moved targets rebuild; unchanged blob changes reuse approval; changed merge content needs review")


def test_review_recovery_rechecks_live_prerequisites(root, base):
    f = ReviewedEstate(root, "review-recovery", base)
    entry, source = f.change()
    approval = f.approve(entry)["managed"]["acceptances"][-1]["integration"]["id"]
    crashed = integ(["run"], cwd=f.primary, env=dict(f.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_intent"))
    require(crashed.returncode == FAULT_EXIT and f.tip() != source, "fault before ref")
    f.revoke(approval)
    recovered = integ_json(["recover"], cwd=f.primary, env=f.integrator.env)["recovered"][0]
    require(recovered["reason"] == "approval_revoked" and f.tip() != source, str(recovered))
    f.approve(entry)
    crashed = integ(["run"], cwd=f.primary, env=dict(f.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_ref_update"))
    require(crashed.returncode == FAULT_EXIT and f.tip() == source, "fault after ref")
    f.revoke(f.item_state(f.item)["entry"]["gate"]["approval"])
    count = count_commits(f.primary)
    recovered = integ_json(["recover"], cwd=f.primary, env=f.integrator.env)["recovered"][0]
    require(recovered["outcome"] == "landed" and count_commits(f.primary) == count, "completed effect remains completed after revocation")
    require(integ_json(["recover"], cwd=f.primary, env=f.integrator.env)["recovered"] == [], "no duplicate recovered landing")
    print("  ok: pending recovery rechecks revocation; completed landing is recorded once")


def test_review_checkout_crash_restores_before_revalidation(root, base):
    f = ReviewedEstate(root, "review-checkout-crash", base)
    entry, source = f.change()
    before = f.tip()
    unrelated = f.primary / "keep-untracked.txt"
    unrelated.write_text("keep my local work\n")
    approval = f.approve(entry)["managed"]["acceptances"][-1]["integration"]["id"]
    crashed = integ(["run"], cwd=f.primary, env=dict(f.integrator.env, MANNA_MANAGED_FAULT="after_integration_checkout"))
    require(crashed.returncode != 0 and f.tip() == before, f"prepared ref remains unchanged after checkout crash: {crashed.stdout} {crashed.stderr}")
    require(git(f.primary, "write-tree") == git(f.primary, "rev-parse", f"{source}^{{tree}}"), "checkout transition happened before the crash")
    f.revoke(approval)
    recovered = integ_json(["recover"], cwd=f.primary, env=f.integrator.env)["recovered"][0]
    require(recovered["reason"] == "approval_revoked" and f.tip() == before, str(recovered))
    require(git(f.primary, "write-tree") == git(f.primary, "rev-parse", f"{before}^{{tree}}"), "pending checkout restored before revoked landing is refused")
    require(unrelated.read_text() == "keep my local work\n", "recovery preserves unrelated local work")
    f.approve(entry)
    require(f.run_integrator()["processed"][0]["outcome"] == "landed" and f.tip() == source, "renewed approval permits a fresh guarded landing")
    print("  ok: checkout-before-ref crash restores only its transition, then rechecks live approval")


def test_ref_hook_can_refuse_landing(root, base):
    f = ReviewedEstate(root, "review-ref-hook", base)
    entry, source = f.change()
    before = f.tip()
    f.approve(entry)
    hook = f.primary / ".git/hooks/reference-transaction"
    hook.write_text('#!/bin/sh\n[ "$1" = prepared ] || exit 0\nwhile read old new ref; do\n  [ "$ref" = refs/heads/main ] && exit 1\ndone\nexit 0\n')
    hook.chmod(0o755)
    result = f.run_integrator()["processed"][0]
    require(result["reason"] == "target_checkout_busy" and f.tip() == before, f"reference hook can refuse the prepared target transaction: {result}")
    require(git(f.primary, "write-tree") == git(f.primary, "rev-parse", f"{before}^{{tree}}"), "hook refusal occurs before checkout mutation")
    hook.write_text("#!/bin/sh\nexit 0\n")
    require(f.run_integrator()["processed"][0]["outcome"] == "landed" and f.tip() == source, "target lands only after its hook permits the effect")
    print("  ok: reference-transaction hook refusal is respected before checkout and ref publication")


def test_pending_reviewed_candidate_drift_refuses(root, base):
    f = ReviewedEstate(root, "review-pending-drift", base)
    entry, source = f.change()
    before = f.tip()
    f.approve(entry)
    crashed = integ(["run"], cwd=f.primary, env=dict(f.integrator.env, AGENT_GIT_INTEGRATION_FAULT="after_intent"))
    require(crashed.returncode == FAULT_EXIT, "stop after checks, before native gate")
    intent = json.loads((f.primary / ".git/agent-do/integration/intent.json").read_text())
    candidate = Path(intent["candidate_path"])
    (candidate / "src/feature.txt").write_text("changed after validation\n")
    recovered = integ_json(["recover"], cwd=f.primary, env=f.integrator.env)["recovered"][0]
    require(recovered["reason"] == "candidate_changed" and f.tip() == before, str(recovered))
    require((candidate / "src/feature.txt").read_text() == "changed after validation\n", "failed final gate retains drift evidence")
    print("  ok: native final gate refuses candidate drift after successful checks")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        base = {k: v for k, v in os.environ.items() if k not in THREAD_ENV_KEYS}
        base["HOME"] = str(root / "home")
        (root / "home").mkdir()
        base["AGENT_DO_HOME"] = str(root / "home/.agent-do")
        base["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
        base["AGENT_DO_HOOK_AI"] = "off"
        base["MANNA_OPERATOR"] = "0"
        base["AGENT_DO_COORD_ISOLATION_NUDGE"] = "0"
        scenarios = [
            test_review_decisions_and_final_acceptance,
            test_review_reuse_requires_exact_blob_changes,
            test_review_recovery_rechecks_live_prerequisites,
            test_review_checkout_crash_restores_before_revalidation,
            test_ref_hook_can_refuse_landing,
            test_pending_reviewed_candidate_drift_refuses,
            test_target_move_at_checked_out_ref_effect,
            test_unknown_managed_schema_refuses,
            test_config_states,
            test_canonical_board_and_workspace,
            test_project_local_allocation,
            test_recorded_and_configured_paths,
            test_submit_land_replay,
            test_stale_base_and_competing_submissions,
            test_conflict_routes_action_drop,
            test_failed_checks,
            test_dirty_target_checkout,
            test_interruptions,
            test_authority_and_config_change,
            test_managed_replacement,
            test_integrator_lock,
            test_policy_changes_during_checks,
            test_recovery_revalidates_policy_and_assignment,
            test_candidate_tree_integrity,
            test_landing_tail_recovery,
            test_candidate_ownership,
            test_assignment_rechecked_before_landing,
            test_check_environment,
            test_reclaim_voids_queued_submission,
            test_reclaim_voids_interrupted_landing,
            test_work_order_binding,
        ]
        chosen = sys.argv[1:]
        for scenario in scenarios:
            if chosen and scenario.__name__ not in chosen:
                continue
            print(f"{scenario.__name__}:")
            scenario(root, base)
    print("git managed integration tests passed")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Manna estate CLI: one registry read, the HTTP model, and no daemon."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
SERVE_DIR = REPO / "tools" / "agent-manna" / "serve"
sys.path.insert(0, str(SERVE_DIR))

import estate as estate_lib  # noqa: E402


ISSUES = [
    {
        "id": "mn-track1",
        "title": "TRACK: Program",
        "status": "open",
        "type": "track",
        "blocked_by": [],
        "created_at": "2026-08-01T00:00:00Z",
        "updated_at": "2026-08-01T00:00:00Z",
    },
    {
        "id": "mn-ready1",
        "title": "Ready",
        "status": "open",
        "blocked_by": [],
        "created_at": "2026-08-02T00:00:00Z",
        "updated_at": "2026-08-02T00:00:00Z",
    },
    {
        "id": "mn-active",
        "title": "Active",
        "status": "in_progress",
        "blocked_by": [],
        "claimed_by": "session-worker",
        "created_at": "2026-08-03T00:00:00Z",
        "updated_at": "2026-08-03T00:00:00Z",
    },
    {
        "id": "mn-block1",
        "title": "Blocked",
        "status": "blocked",
        "blocked_by": ["mn-ready1"],
        "created_at": "2026-08-04T00:00:00Z",
        "updated_at": "2026-08-04T00:00:00Z",
    },
    {
        "id": "mn-decide",
        "title": "[DECISION] Choose",
        "status": "open",
        "blocked_by": [],
        "created_at": "2026-08-05T00:00:00Z",
        "updated_at": "2026-08-05T00:00:00Z",
    },
    {
        "id": "mn-dream1",
        "title": "Dream",
        "status": "open",
        "type": "dream",
        "blocked_by": [],
        "created_at": "2026-08-06T00:00:00Z",
        "updated_at": "2026-08-06T00:00:00Z",
    },
    {
        "id": "mn-done01",
        "title": "Done",
        "status": "done",
        "blocked_by": [],
        "created_at": "2026-08-07T00:00:00Z",
        "updated_at": "2026-08-07T00:00:00Z",
    },
]

PEERS = {
    "success": True,
    "observed": True,
    "peers": [
        {"agent_id": "session-needs", "status": "active", "pulse": {"status": "needs-user"}},
        {"agent_id": "session-works", "status": "active", "pulse": {"status": "working"}},
        {"agent_id": "session-idles", "status": "idle"},
        {"agent_id": "session-gone1", "status": "dead"},
    ],
}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def make_board(root: Path) -> None:
    board = root / ".manna"
    board.mkdir(parents=True)
    (board / "issues.jsonl").write_text(
        "".join(json.dumps(issue) + "\n" for issue in ISSUES), encoding="utf-8"
    )
    (board / "drift.yaml").write_text(
        "generated_at: '2026-08-20T00:00:00Z'\n"
        "findings:\n"
        "- kind: landed_open\n"
        "  issue_id: mn-ready1\n",
        encoding="utf-8",
    )
    git(root, "init", "-q", "-b", "main")


def make_agent_do(path: Path) -> Path:
    script = path / "agent-do-stub"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"PEERS = {PEERS!r}\n"
        "if sys.argv[1:] == ['coord', 'peers', '--all', '--json', '--observe']:\n"
        "    print(json.dumps(PEERS))\n"
        "    raise SystemExit(0)\n"
        "for args, key in ((['claims'], 'claims'), (['drops'], 'drops'), (['need', 'list', '--all'], 'needs')):\n"
        "    if sys.argv[1:] == ['coord', *args, '--json', '--observe']:\n"
        "        print(json.dumps({'success': True, 'observed': True, key: []}))\n"
        "        raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


class DirectAdapterTests(unittest.TestCase):
    def test_cli_emits_the_http_derivation_unchanged(self) -> None:
        expected = {"generated_at": "now", "boards": [{"slug": "sentinel"}]}
        original = estate_lib.serve_lib.boards_index
        estate_lib.serve_lib.boards_index = lambda: expected
        try:
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(estate_lib.main(["--json"]), 0)
            self.assertEqual(json.loads(stream.getvalue()), expected)
        finally:
            estate_lib.serve_lib.boards_index = original

    def test_derivation_failure_is_structured_and_nonzero(self) -> None:
        original = estate_lib.serve_lib.boards_index

        def fail() -> dict:
            raise RuntimeError("registry unreadable")

        estate_lib.serve_lib.boards_index = fail
        try:
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(estate_lib.main(["--json"]), 1)
            self.assertEqual(
                json.loads(stream.getvalue()),
                {"success": False, "error": "estate read failed: registry unreadable"},
            )
        finally:
            estate_lib.serve_lib.boards_index = original


class DurableCampaignTests(unittest.TestCase):
    """Execute the real core lifecycle and read its plan through the serve adapter."""

    def setUp(self) -> None:
        import steward

        self.steward = steward
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "campaign"
        make_board(self.root)
        (self.root / ".manna/sessions.jsonl").write_text("")
        (self.root / ".manna/board.yaml").write_text("version: 1\nworkflow: legacy\n")
        self.core = REPO / "tools/agent-manna/target/release/manna-core"
        self.assertTrue(self.core.is_file(), "build the release core before this suite")
        self.overlay = Path(self.tmp.name) / "coord.json"
        self.overlay.write_text(json.dumps({"peers": [], "coord": {"observed": True, "claims": []}}))
        # Isolated transport fixture: no live Coord presence or app/session launch.
        bindir = Path(self.tmp.name) / "bin"
        bindir.mkdir()
        adapter = bindir / "agent-do"
        adapter.write_text("#!/bin/sh\nprintf '{\"success\":true}\\n'\n")
        adapter.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
            "MANNA_SESSION_ID": "wave-test-owner",
            "MANNA_SESSION_TOKEN": "wave-test-proof-0123456789abcdef0123456789abcdef",
            "AGENT_DO_HOME": str(Path(self.tmp.name) / "agent-home"),
            "AGENT_DO_AI": "0",
            "MANNA_STATE_COORD_FILE": str(self.overlay),
            "MANNA_STATE_LIVE_DRIFT": "0",
        }
        self.items: list[dict] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def seed(self, specs: list[tuple[str, list[str], str, str]]) -> None:
        fixture = json.loads((REPO / "tools/agent-manna/tests/fixtures/steward-catalog-v3.json").read_text())
        template = fixture["items"]["mn-aaaaaa"]
        self.items = []
        catalog = {"schema": "steward-catalog/3", "items": {}}
        for name, blockers, path, status in specs:
            row = {
                "id": name, "title": "Build " + name, "status": status,
                "blocked_by": blockers, "type": "item",
                "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
            }
            self.items.append(row)
            entry = json.loads(json.dumps(template))
            entry.update(content_hash=self.steward.item_content_hash(row), display_title=row["title"])
            entry["footprint"] = {"paths": [path], "shared_surfaces": [], "live_surfaces": []}
            catalog["items"][name] = entry
        (self.root / ".manna/issues.jsonl").write_text("".join(json.dumps(r) + "\n" for r in self.items))
        (self.root / ".manna/steward.json").write_text(json.dumps(catalog))
        (self.root / ".manna/handoff-order.yaml").write_text(yaml.safe_dump({"items": [r["id"] for r in self.items]}))

    def command(self, *args: str) -> dict:
        result = subprocess.run([str(self.core), *args], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return yaml.safe_load(result.stdout)

    def plan(self) -> dict:
        result = self.command("state", "--json")
        return result["dispatch_plan"]

    def finish(self, issue: str) -> None:
        self.command("claim", issue)
        self.command("done", issue)

    def test_dependency_chain_survives_real_completion_clearing_blockers(self) -> None:
        self.seed([("mn-aaaaaa", [], "a", "open"),
                   ("mn-bbbbbb", ["mn-aaaaaa"], "b", "blocked"),
                   ("mn-cccccc", ["mn-bbbbbb"], "c", "blocked")])
        self.assertEqual(self.plan()["summary"]["current_wave"], 1)
        self.finish("mn-aaaaaa")
        plan = self.plan()
        self.assertEqual(plan["waves"][0]["completed"][0]["id"], "mn-aaaaaa")
        self.assertEqual(plan["waves"][1]["launchable_builders"][0]["id"], "mn-bbbbbb")
        self.assertEqual(plan["summary"]["current_wave"], 2)
        self.assertEqual(plan["waves"][1]["launchable_builders"][0]["blocked_by"], [])
        self.finish("mn-bbbbbb")
        self.assertEqual(self.plan()["summary"]["current_wave"], 3)

    def test_footprint_cohort_keeps_second_wave_after_first_closes(self) -> None:
        self.seed([("mn-aaaaaa", [], "shared.rs", "open"),
                   ("mn-bbbbbb", [], "shared.rs", "open")])
        self.assertEqual(self.plan()["waves"][1]["launchable_builders"][0]["id"], "mn-bbbbbb")
        self.finish("mn-aaaaaa")
        plan = self.plan()
        self.assertEqual(plan["waves"][0]["completed"][0]["id"], "mn-aaaaaa")
        self.assertEqual(plan["waves"][1]["launchable_builders"][0]["id"], "mn-bbbbbb")
        self.assertEqual(plan["summary"]["current_wave"], 2)
        history = json.loads((self.root / ".manna/waves.json").read_text())
        self.assertEqual(history["assignments"]["mn-bbbbbb"]["wave"], 2)
        from unittest import mock
        with mock.patch.dict(os.environ, self.env):
            served = estate_lib.serve_lib.board_lib.derive(
                self.root, coord=json.loads(self.overlay.read_text()))["dispatch_plan"]
        self.assertEqual(served["waves"], plan["waves"])
        self.assertEqual(served["summary"]["current_wave"], 2)

    def test_ancient_done_history_does_not_inflate_waves(self) -> None:
        self.seed([("mn-aaaaaa", [], "shared", "done"),
                   ("mn-bbbbbb", [], "shared", "open")])
        plan = self.plan()
        self.assertEqual(plan["summary"]["current_wave"], 1)
        self.assertEqual(len(plan["waves"]), 1)
        self.assertEqual(plan["done_earlier"][0]["id"], "mn-aaaaaa")

    def test_entire_campaign_closes_then_new_cohort_starts_at_one(self) -> None:
        self.seed([("mn-aaaaaa", [], "shared", "open"),
                   ("mn-bbbbbb", [], "shared", "open")])
        self.finish("mn-aaaaaa")
        self.finish("mn-bbbbbb")
        self.assertIsNone(self.plan()["summary"]["current_wave"])
        new_id = self.command("create", "Build the next campaign")["issue"]["id"]
        plan = self.plan()
        self.assertEqual(plan["summary"]["current_wave"], 1)
        self.assertEqual(plan["waves"][0]["folded_verify_and_specs"][0]["id"], new_id)
        self.assertEqual(len(plan["done_earlier"]), 2)
        self.command("claim", new_id)
        history = json.loads((self.root / ".manna/waves.json").read_text())
        self.assertEqual(history["campaign_epoch"], 2)
        self.assertEqual(history["assignments"][new_id], {"wave": 1, "campaign_epoch": 2})

    def test_resolved_cross_board_ancestor_sets_claim_floor(self) -> None:
        self.seed([("mn-aaaaaa", [], "a", "open")])
        remote = Path(self.tmp.name) / "remote"
        make_board(remote)
        remote_id = "mb-" + "2" * 32
        local_id = "mb-" + "1" * 32
        remote_row = {**self.items[0], "id": "mn-bbbbbb", "status": "done"}
        (remote / ".manna/issues.jsonl").write_text(json.dumps(remote_row) + "\n")
        (remote / ".manna/sessions.jsonl").write_text("")
        (remote / ".manna/federation.yaml").write_text(yaml.safe_dump({
            "version": 1, "board_id": remote_id, "relations": []}, sort_keys=False))
        (remote / ".manna/waves.json").write_text(json.dumps({
            "campaign_epoch": 1, "closed": True,
            "assignments": {"mn-bbbbbb": {"wave": 4, "campaign_epoch": 1}}}))
        (self.root / ".manna/federation.yaml").write_text(yaml.safe_dump({
            "version": 1, "board_id": local_id, "relations": [{
                "from": "mn-aaaaaa", "kind": "depends_on", "to": f"manna://{remote_id}/mn-bbbbbb"}]}, sort_keys=False))
        registry = Path(self.env["AGENT_DO_HOME"]) / "manna/serve/boards.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"version": 1, "boards": {
            "remote": {"path": str(remote), "board_id": remote_id}}}))
        plan = self.plan()
        self.assertGreater(len(plan["waves"]), 4, json.dumps(self.command("state", "--json")))
        self.assertEqual(plan["waves"][3]["completed"][0]["id"], "mn-bbbbbb")
        self.assertEqual(plan["waves"][4]["launchable_builders"][0]["id"], "mn-aaaaaa")
        self.assertEqual(plan["summary"]["current_wave"], 5)
        self.command("claim", "mn-aaaaaa")
        history = json.loads((self.root / ".manna/waves.json").read_text())
        self.assertEqual(history["assignments"], {"mn-aaaaaa": {"wave": 5, "campaign_epoch": 1}})

    def test_invalid_history_blocks_claim_and_state_without_rewriting(self) -> None:
        self.seed([("mn-aaaaaa", [], "a", "open")])
        path = self.root / ".manna/waves.json"
        path.write_text("{broken")
        before = (self.root / ".manna/issues.jsonl").read_bytes()
        for args in [("claim", "mn-aaaaaa"), ("state", "--json")]:
            result = subprocess.run([str(self.core), *args], cwd=self.root, env=self.env,
                                    capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_text(), "{broken")
        self.assertEqual((self.root / ".manna/issues.jsonl").read_bytes(), before)

    def test_wave_sidecar_invalidates_serve_cache(self) -> None:
        board = estate_lib.serve_lib.board_lib
        before = board.base_signature(self.root, self.root / ".git")
        (self.root / ".manna/waves.json").write_text("{}")
        self.assertNotEqual(before, board.base_signature(self.root, self.root / ".git"))


class WrapperContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home = base / "home"
        self.root = base / "project"
        self.missing = base / "gone"
        make_board(self.root)
        registry = self.home / "manna" / "serve" / "boards.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decision_markers": [],
                    "boards": {
                        "project": {"path": str(self.root), "registered_at": "2026-08-01T00:00:00Z"},
                        "gone": {"path": str(self.missing), "registered_at": "2026-08-01T00:00:00Z"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (self.home / "python-path").write_text(sys.executable + "\n", encoding="utf-8")
        self.stub_agent_do = make_agent_do(base)
        self.env = {
            **os.environ,
            "AGENT_DO_HOME": str(self.home),
            "MANNA_SERVE_AGENT_DO": str(self.stub_agent_do),
        }
        self.env.pop("AGENT_DO_PYTHON", None)
        self.wrapper = REPO / "tools" / "agent-manna" / "agent-manna"

    def tearDown(self) -> None:
        estate_lib.serve_lib.CACHE.bundles.clear()
        estate_lib.serve_lib.CACHE.gitdirs.clear()
        self.tmp.cleanup()

    def run_estate(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.wrapper), "estate", *args],
            cwd=self.tmp.name,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def register_git_worktrees(self) -> tuple[Path, Path, Path]:
        board_id = "mb-" + "2" * 32
        (self.root / ".manna/federation.yaml").write_text(
            f"version: 1\nboard_id: {board_id}\nrelations: []\n", encoding="utf-8"
        )
        git(self.root, "add", ".manna")
        git(self.root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        worker = Path(self.tmp.name) / "worker with spaces"
        other = Path(self.tmp.name) / "second worker"
        clone = Path(self.tmp.name) / "clone"
        for path in (worker, other):
            git(self.root, "worktree", "add", "--detach", str(path), "HEAD")
            (path / ".manna/issues.jsonl").write_text("", encoding="utf-8")
        git(Path(self.tmp.name), "clone", "-q", str(self.root), str(clone))
        registry = self.home / "manna/serve/boards.json"
        data = json.loads(registry.read_text())
        data["boards"]["project"]["board_id"] = board_id
        for slug, path in (("a-worker", worker), ("b-worker", other), ("clone", clone)):
            data["boards"][slug] = {"path": str(path), "board_id": board_id}
        registry.write_text(json.dumps(data), encoding="utf-8")
        return worker, other, clone

    def test_worktrees_collapse_to_primary_but_clone_remains_and_cache_is_unchanged(self) -> None:
        self.register_git_worktrees()
        registry = self.home / "manna/serve/boards.json"
        before = registry.read_bytes()
        result = self.run_estate("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 3)
        rows = {row["slug"]: row for row in payload["boards"]}
        self.assertEqual(set(rows), {"project", "clone", "gone"})
        self.assertEqual(rows["project"]["root"], str(self.root.resolve()))
        self.assertEqual(rows["project"]["total"], len(ISSUES))
        self.assertEqual(registry.read_bytes(), before)

    def test_worktree_only_registration_locates_primary_and_preserves_url(self) -> None:
        worker, _, _ = self.register_git_worktrees()
        registry = self.home / "manna/serve/boards.json"
        data = json.loads(registry.read_text())
        data["boards"] = {"a-worker": data["boards"]["a-worker"]}
        registry.write_text(json.dumps(data), encoding="utf-8")
        result = self.run_estate("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 1)
        row = payload["boards"][0]
        self.assertEqual(row["root"], str(self.root.resolve()))
        self.assertEqual(row["total"], len(ISSUES))
        self.assertEqual(row["url"], "/a-worker")
        from unittest.mock import patch
        with patch.dict(os.environ, {"AGENT_DO_HOME": str(self.home)}):
            self.assertEqual(estate_lib.serve_lib.Handler.resolve_board(None, "a-worker"), self.root.resolve())
        self.assertEqual((worker / ".manna/issues.jsonl").read_text(), "")

    def test_missing_or_mismatched_primary_stays_visible_as_error(self) -> None:
        worker, _, _ = self.register_git_worktrees()
        primary_manifest = self.root / ".manna/federation.yaml"
        primary_manifest.write_text("version: 1\nboard_id: mb-" + "3" * 32 + "\nrelations: []\n")
        for missing in (False, True):
            if missing:
                (self.root / ".manna").rename(self.root / "saved-manna")
            result = self.run_estate("--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = {row["slug"]: row for row in json.loads(result.stdout)["boards"]}
            self.assertIn("a-worker", rows)
            self.assertFalse(rows["a-worker"]["exists"])
            self.assertIn("error", rows["a-worker"])
            self.assertEqual(rows["a-worker"]["root"], str(worker))

    def test_relative_gitfile_and_broken_backlink(self) -> None:
        worker, _, _ = self.register_git_worktrees()
        gitfile = worker / ".git"
        admin = Path(gitfile.read_text().strip()[8:])
        gitfile.write_text("gitdir: " + os.path.relpath(admin, worker.resolve()) + "\n")
        self.assertEqual(estate_lib.serve_lib.board_lib.canonical_board_root(worker), self.root.resolve())
        (admin / "gitdir").write_text(str(self.root / ".git"))
        with self.assertRaisesRegex(ValueError, "backlink"):
            estate_lib.serve_lib.board_lib.canonical_board_root(worker)
        (admin / "commondir").rename(admin / "saved-commondir")
        with self.assertRaisesRegex(ValueError, "missing Git worktree commondir"):
            estate_lib.serve_lib.board_lib.canonical_board_root(worker)

    def test_json_has_every_registered_board_and_required_rollups(self) -> None:
        result = self.run_estate("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(
            payload["registry"],
            str(self.home / "manna" / "serve" / "boards.json"),
        )
        self.assertEqual(
            payload["decision_markers"],
            ["[DECISION]", "[HUMAN]", "[OWNER]"],
        )
        self.assertEqual([row["slug"] for row in payload["boards"]], ["project", "gone"])

        project, gone = payload["boards"]
        self.assertEqual(project["root"], str(self.root.resolve()))
        self.assertTrue(project["exists"])
        self.assertEqual(project["total"], len(ISSUES))
        self.assertEqual(
            project["status_counts"],
            {"ready": 1, "active": 1, "blocked": 1, "decision": 1, "done": 1},
        )
        self.assertEqual(project["dreams"], 1)
        self.assertEqual(project["decisions"], 1)
        self.assertEqual(project["drift_count"], 1)
        self.assertEqual(project["drift_generated_at"], "2026-08-20T00:00:00Z")
        self.assertEqual(project["latest_update"], "2026-08-07T00:00:00Z")
        self.assertEqual(
            {key: project["coord"][key] for key in ("needs_you", "working", "here", "gone")},
            {"needs_you": 1, "working": 1, "here": 3, "gone": 1},
        )
        self.assertFalse(gone["exists"])
        self.assertEqual(gone["total"], 0)
        self.assertEqual(payload["totals"], {"needs_you": 1, "working": 1, "here": 3})
        self.assertEqual(payload["building"], 0)
        self.assertFalse((self.home / "manna" / "serve" / "daemon.json").exists())

    def test_default_is_yaml_and_help_exposes_the_wrapper_verb(self) -> None:
        result = self.run_estate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(yaml.safe_load(result.stdout)["count"], 2)

        command_help = self.run_estate("--help")
        self.assertEqual(command_help.returncode, 0, command_help.stderr)
        self.assertIn("No daemon is started or contacted", command_help.stdout)

        top = subprocess.run(
            [str(self.wrapper), "--help"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(top.returncode, 0, top.stderr)
        self.assertRegex(top.stdout, r"\n  estate\s{2,}")

    def test_sparse_path_uses_the_pinned_runtime_for_estate_and_serve(self) -> None:
        sparse_env = {
            "PATH": "/usr/bin:/bin",
            "AGENT_DO_HOME": str(self.home),
            "MANNA_SERVE_AGENT_DO": str(self.stub_agent_do),
        }
        estate = subprocess.run(
            [str(self.wrapper), "estate", "--json"],
            cwd=self.tmp.name,
            env=sparse_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(estate.returncode, 0, estate.stderr)
        self.assertEqual(json.loads(estate.stdout)["count"], 2)

        try:
            serve = subprocess.run(
                [str(self.wrapper), "serve", "--json", "--port", "0"],
                cwd=self.root,
                env=sparse_env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(serve.returncode, 0, serve.stderr)
            self.assertEqual(json.loads(serve.stdout)["daemon"], "started")
        finally:
            subprocess.run(
                [str(self.wrapper), "serve", "--stop", "--json"],
                cwd=self.root,
                env=sparse_env,
                capture_output=True,
                text=True,
                timeout=60,
            )

    def test_invalid_pinned_runtime_fails_closed(self) -> None:
        invalid = Path(self.tmp.name) / "invalid-python"
        invalid.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        invalid.chmod(0o755)
        (self.home / "python-path").write_text(str(invalid) + "\n", encoding="utf-8")
        result = self.run_estate("--json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pinned Python runtime is not Python 3.10+ with PyYAML", result.stderr)

    def test_unpinned_discovery_prefers_repo_venv_and_preserves_explicit_authority(self) -> None:
        fixture = Path(self.tmp.name) / "runtime repository"
        wrapper = fixture / "tools/agent-manna/agent-manna"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_bytes(self.wrapper.read_bytes())
        wrapper.chmod(0o755)
        core = wrapper.parent / "target/debug/manna-core"
        core.parent.mkdir(parents=True)
        core.write_text("#!/bin/sh\nexit 0\n")
        core.chmod(0o755)
        repo_python = fixture / ".venv/bin/python"
        path_python = fixture / "bin/python3"
        for interpreter, label in ((repo_python, "repo"), (path_python, "path")):
            interpreter.parent.mkdir(parents=True)
            interpreter.write_text(
                '#!/bin/sh\nif [ "$1" = "-c" ]; then\n'
                f'  exec {shlex.quote(sys.executable)} "$@"\nfi\n'
                f"printf '%s\\n' {shlex.quote(label)}\n"
            )
            interpreter.chmod(0o755)
        state = fixture / "state"
        env = {**self.env, "AGENT_DO_HOME": str(state),
               "PATH": str(path_python.parent) + os.pathsep + os.environ["PATH"]}

        def invoke():
            return subprocess.run([str(wrapper), "estate", "--json"], env=env,
                                  capture_output=True, text=True, check=True).stdout.strip()

        self.assertEqual(invoke(), "repo")
        self.assertEqual((state / "python-path").read_text().strip(), str(repo_python))
        env["AGENT_DO_PYTHON"] = str(path_python)
        self.assertEqual(invoke(), "path")
        env.pop("AGENT_DO_PYTHON")
        (state / "python-path").write_text(str(path_python) + "\n")
        self.assertEqual(invoke(), "path")


if __name__ == "__main__":
    unittest.main(verbosity=1)

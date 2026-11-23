#!/usr/bin/env python3
"""Executed Git fixtures. No user checkout, Holy store or live session is moved."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GIT = ROOT / "tools/agent-git"
COMMON = ROOT / "tools/agent-zpc/lib/common.sh"


class RelocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="worktree-relocation-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "project with spaces"
        self.repo.mkdir()
        self.env = {**os.environ, "AGENT_DO_HOME": str(self.root / "private-home"), "GIT_OPTIONAL_LOCKS": "0"}
        self.env.pop("AGENT_GIT_RELOCATE_FAULT", None)
        self.git(self.repo, "init", "-b", "main")
        self.git(self.repo, "config", "user.name", "Relocation fixture")
        self.git(self.repo, "config", "user.email", "fixture@example.invalid")
        (self.repo / "tracked").write_text("committed\n")
        (self.repo / ".gitignore").write_text(".zpc/\nignored/\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-m", "fixture")
        (self.repo / ".zpc").mkdir()
        (self.repo / ".zpc/lessons.jsonl").write_text('{"lesson":"preserve memory"}\n')
        self.source = self.root / "old checkout"
        p = self.command("worktree", "add", "lane/topic", "--path", str(self.source), "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.destination = self.repo / ".dev/worktrees/lane-topic"
        self.receipt = self.root / "receipts/move.json"

    def git(self, cwd, *args):
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def command(self, *args, fault=None):
        env = dict(self.env)
        if fault:
            env["AGENT_GIT_RELOCATE_FAULT"] = fault
        return subprocess.run([str(GIT), *args], cwd=self.repo, env=env, capture_output=True, text=True)

    def move(self, apply=True, fault=None, source=None, destination=None, receipt=None):
        args = ["worktree", "relocate", str(source or self.source), "--receipt", str(receipt or self.receipt)]
        if destination:
            args += ["--path", str(destination)]
        if apply:
            args.append("--apply")
        return self.command(*args, fault=fault)

    def binding(self):
        return (Path(self.env["AGENT_DO_HOME"]) / "zpc/worktree-bindings.tsv").read_text()

    def store(self, cwd):
        p = subprocess.run(["bash", "-c", 'source "$1"; resolve_zpc_dir "$2"', "_", str(COMMON), str(cwd)],
                           cwd=self.repo, env=self.env, capture_output=True, text=True)
        return p.stdout.strip()

    def refuse(self, fragment):
        original = self.binding()
        p = self.move()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(fragment, p.stderr)
        self.assertTrue(self.source.is_dir())
        self.assertEqual(self.binding(), original)
        return p

    def test_preview_writes_nothing(self):
        before = self.binding()
        p = self.move(apply=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["stage"], "preview")
        self.assertTrue(self.source.is_dir())
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.binding(), before)

    def test_dirty_ignored_untracked_links_and_rollback(self):
        (self.source / "tracked").write_text("staged\n")
        self.git(self.source, "add", "tracked")
        (self.source / "tracked").write_text("unstaged\n")
        (self.source / "untracked").write_bytes(b"unfinished\x00work")
        (self.source / "ignored").mkdir()
        (self.source / "ignored/private").write_bytes(b"fixture only secret")
        (self.source / "ignored/private").chmod(0o600)
        (self.source / "empty").mkdir()
        (self.source / "linked").symlink_to("tracked")
        (self.source / "shared").symlink_to(self.repo / ".zpc", target_is_directory=True)
        status = self.git(self.source, "status", "--porcelain=v1", "--untracked-files=all")
        head = self.git(self.source, "rev-parse", "HEAD")
        p = self.move()
        self.assertEqual(p.returncode, 0, p.stderr)
        result = json.loads(p.stdout)
        self.assertEqual(result["stage"], "verified")
        self.assertEqual(result["before_contents"], result["after_contents"])
        self.assertEqual(result["before_git"], result["after_git"])
        self.assertFalse(self.source.exists())
        self.assertEqual(self.git(self.destination, "status", "--porcelain=v1", "--untracked-files=all"), status)
        self.assertEqual(self.git(self.destination, "rev-parse", "HEAD"), head)
        self.assertEqual(self.store(self.destination), str(self.repo / ".zpc"))
        self.assertNotIn(str(self.source) + "\t", self.binding())
        self.assertEqual((self.destination / "ignored/private").read_bytes(), b"fixture only secret")
        self.assertEqual((self.destination / "linked").read_text(), "unstaged\n")
        self.assertEqual((self.destination / "ignored/private").stat().st_mode & 0o777, 0o600)
        p = self.move(source=self.destination, destination=self.source, receipt=self.root / "receipts/rollback.json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.source.is_dir())
        self.assertEqual(self.store(self.source), str(self.repo / ".zpc"))
        self.assertEqual(self.git(self.source, "status", "--porcelain=v1", "--untracked-files=all"), status)

    def test_occupied_destination_preserved(self):
        self.destination.mkdir(parents=True)
        (self.destination / "valuable").write_text("keep")
        self.refuse("Destination already exists")
        self.assertEqual((self.destination / "valuable").read_text(), "keep")

    def test_locked_worktree_preserved(self):
        self.git(self.repo, "worktree", "lock", str(self.source), "--reason", "owner is using it")
        self.refuse("Git-locked")

    def test_relative_external_link_refused(self):
        (self.root / "shared").mkdir()
        (self.source / "dependency").symlink_to("../shared", target_is_directory=True)
        self.refuse("Symlink would change target")

    def test_absolute_self_link_refused(self):
        (self.source / "dependency").symlink_to(self.source / "tracked")
        self.refuse("Symlink would change target")

    def test_integration_reference_refused(self):
        state = self.repo / ".git/agent-do/integration"
        state.mkdir(parents=True)
        (state / "workspaces.json").write_text(json.dumps({"workspaces": [{"path": str(self.source)}]}))
        self.refuse("Managed Integration reference")

    def test_binding_collision_refused(self):
        file = Path(self.env["AGENT_DO_HOME"]) / "zpc/worktree-bindings.tsv"
        file.write_text(file.read_text() + f"{self.destination}\t{self.repo / '.zpc'}\n")
        self.refuse("Destination already has a ZPC binding")

    def test_bound_store_inside_source_refused(self):
        (self.source / ".zpc").mkdir()
        file = Path(self.env["AGENT_DO_HOME"]) / "zpc/worktree-bindings.tsv"
        file.write_text(file.read_text() + f"{self.root / 'dependent'}\t{self.source / '.zpc'}\n")
        self.refuse("store inside this checkout")

    def test_symlinked_registry_refuses_before_moving(self):
        file = Path(self.env["AGENT_DO_HOME"]) / "zpc/worktree-bindings.tsv"
        saved = file.with_name("saved.tsv")
        file.rename(saved)
        file.symlink_to(saved)
        self.refuse("not an owned regular file")

    def test_symlink_alias_source_refused(self):
        alias = self.root / "alias"
        alias.symlink_to(self.source, target_is_directory=True)
        p = self.move(source=alias)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("symlink aliases", p.stderr)
        self.assertTrue(self.source.exists())

    def test_primary_checkout_refused(self):
        p = self.move(source=self.repo, destination=self.root / "not-primary")
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("registered linked worktree", p.stderr)
        self.assertTrue((self.repo / ".git").is_dir())

    def test_submodules_refused(self):
        (self.source / ".gitmodules").write_text('[submodule "engine"]\npath = engine\n')
        self.refuse("Submodule worktrees")

    def test_nested_registered_worktree_refused(self):
        nested = self.source / "nested"
        self.git(self.repo, "worktree", "add", "-b", "nested", str(nested))
        self.refuse("another registered worktree")
        self.assertEqual(self.git(nested, "rev-parse", "--show-toplevel"), str(nested))

    def test_nested_independent_git_checkout_refused(self):
        nested = self.source / "nested"
        nested.mkdir()
        self.git(nested, "init")
        self.refuse("Nested Git checkout")
        self.assertTrue((nested / ".git").is_dir())

    def test_ignore_rule_does_not_hide_existing_source_work(self):
        folder = self.source / ".dev/worktrees"
        folder.mkdir(parents=True)
        (folder / "unfinished").write_text("keep visible")
        # worktree add used an external destination, so no placement exclude
        # has yet been introduced to this disposable canonical repository.
        before = self.git(self.source, "status", "--porcelain=v1", "--untracked-files=all")
        self.refuse("shared ignore rule would change source status")
        self.assertEqual(self.git(self.source, "status", "--porcelain=v1", "--untracked-files=all"), before)

    def test_before_move_interruption_and_resume(self):
        p = self.move(fault="before_move")
        self.assertEqual(p.returncode, 70, p.stderr)
        self.assertTrue(self.source.exists())
        self.assertFalse(self.destination.exists())
        self.assertEqual(json.loads(self.receipt.read_text())["stage"], "prepared")
        p = self.move()
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_after_move_interruption_recovers_exact_tree_and_binding(self):
        before = self.binding()
        p = self.move(fault="after_move")
        self.assertEqual(p.returncode, 70, p.stderr)
        self.assertFalse(self.source.exists())
        self.assertTrue(self.destination.exists())
        self.assertEqual(self.binding(), before)
        p = self.move()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.store(self.destination), str(self.repo / ".zpc"))
        replay = self.move()
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertTrue(json.loads(replay.stdout)["replayed"])

    def test_after_binding_interruption_idempotent(self):
        p = self.move(fault="after_binding")
        self.assertEqual(p.returncode, 70, p.stderr)
        before = self.binding()
        p = self.move()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.binding(), before)

    def test_changed_source_after_preparation_stays_in_place(self):
        self.assertEqual(self.move(fault="before_move").returncode, 70)
        (self.source / "tracked").write_text("new work")
        self.refuse("changed since preparation")
        self.assertEqual((self.source / "tracked").read_text(), "new work")

    def test_replaced_directory_with_same_bytes_is_not_moved(self):
        self.assertEqual(self.move(fault="before_move").returncode, 70)
        saved = self.root / "saved-original"
        self.source.rename(saved)
        shutil.copytree(saved, self.source)
        self.refuse("changed since preparation")
        self.assertTrue(saved.exists())
        self.assertFalse(self.destination.exists())

    def test_changed_destination_after_interruption_never_claims_success(self):
        self.assertEqual(self.move(fault="after_move").returncode, 70)
        (self.destination / "tracked").write_text("new work after interrupt")
        p = self.move()
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("differs from the prepared receipt", p.stderr)
        self.assertEqual((self.destination / "tracked").read_text(), "new work after interrupt")
        self.assertNotEqual(json.loads(self.receipt.read_text())["stage"], "verified")

    def test_cwd_holder_refused_without_touching_process(self):
        p = subprocess.Popen([sys.executable, "-c", "import sys; print('ready',flush=True); sys.stdin.read()"],
                             cwd=self.source, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "ready")
            self.refuse("live local process")
            self.assertIsNone(p.poll())
        finally:
            p.communicate("")

    def test_parallel_add_preserves_all_bindings(self):
        jobs = [subprocess.Popen([str(GIT), "worktree", "add", f"parallel-{i}", "--path", str(self.root / f"parallel-{i}"), "--json"],
                                 cwd=self.repo, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(2)]
        for job in jobs:
            out, err = job.communicate()
            self.assertEqual(job.returncode, 0, out + err)
        for path in [self.source, self.root / "parallel-0", self.root / "parallel-1"]:
            self.assertEqual(self.store(path), str(self.repo / ".zpc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

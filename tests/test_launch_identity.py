#!/usr/bin/env python3
"""mn-ff9415: real identity readers, disposable homes/repos, stand-in runtimes.

No native agent, tmux server, app, hook registration or developer state is used.
The runtime fixture is the existing shell request loop from the Antigravity
identity suite; here it stands for Codex/Claude only and trusts no executable.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MANNA = ROOT / "tools/agent-manna/agent-manna"
COORD = ROOT / "tools/agent-coord"
CONTRACT = json.loads((ROOT / "lib/launch-identity.json").read_text())
CLEAR = {entry["name"]: entry for entry in CONTRACT["clear"]}
CHILD = "36cfe86c-290c-4a17-81ca-222222222222"
PARENT = "751da528-4604-4bad-9911-111111111111"
PIN = {"MANNA_SESSION_ID": "deliberate-fixture-lane", "MANNA_SESSION_TOKEN": "fixture-only-" + "x" * 40}

spec = importlib.util.spec_from_file_location("identity_runtime_fixture", ROOT / "tests/test_antigravity_identity.py")
fx = importlib.util.module_from_spec(spec)
assert spec is not None and spec.loader is not None
spec.loader.exec_module(fx)

coord_loader = importlib.machinery.SourceFileLoader("launch_coord_under_test", str(COORD))
coord_spec = importlib.util.spec_from_loader(coord_loader.name, coord_loader)
coord_module = importlib.util.module_from_spec(coord_spec)
sys.modules[coord_loader.name] = coord_module
coord_loader.exec_module(coord_module)


class LaunchIdentityTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="launch-identity-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "AGENT_DO_HOME": str(self.home / ".agent-do"),
            "AGENT_DO_REPO": str(ROOT),
            "AGENT_DO_HOOK_AI": "off",
            "AGENT_DO_SUGGEST_AI": "off",
            "AGENT_DO_COORD_ISOLATION_NUDGE": "0",
            "MANNA_OPERATOR": "0",
            "TMUX_TMPDIR": str(self.root / "tmux"),
            "TMPDIR": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        (self.root / "tmux").mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], env=self.env, check=True)

    def run_json(self, args, additions=None, expected=0, runtime=None):
        if runtime:
            result = runtime.run(args, cwd=self.project, env=additions or {})
            code, out, err = result["code"], result["stdout"], result["stderr"]
        else:
            result = subprocess.run([str(a) for a in args], cwd=self.project,
                                    env=self.env | (additions or {}), text=True,
                                    capture_output=True, stdin=subprocess.DEVNULL)
            code, out, err = result.returncode, result.stdout, result.stderr
        self.assertEqual(code, expected, (out, err))
        return json.loads(out)

    def runtime(self, name):
        runtime = fx.Runtime(self.root, self.env, [name], name)
        self.addCleanup(runtime.end)
        runtime.named(name)  # Verify the stand-in is actually in the process table.
        return runtime

    def preflight(self, additions=None, expected=0):
        return self.run_json([MANNA, "identity", "--preflight", "--json"], additions, expected)

    def test_clean_preflight_does_not_resolve_an_identity_or_create_state(self):
        report = self.preflight()
        self.assertEqual(report["contract"], "launch-preflight/1")
        self.assertTrue(report["ready"])
        self.assertEqual(report["leaks"], [])
        self.assertEqual(report["checked_count"], len(CLEAR))
        self.assertEqual(report["launch_contract_digest"], "sha256:" + hashlib.sha256((ROOT / "lib/launch-identity.json").read_bytes()).hexdigest())
        self.assertFalse(Path(self.env["AGENT_DO_HOME"]).exists())
        self.assertFalse((self.project / ".git/agent-do").exists())

    def test_preflight_outside_repo_and_bind_mode_conflict(self):
        result = subprocess.run([str(MANNA), "identity", "--preflight", "--json"],
                                cwd=self.home, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ready"])
        result = subprocess.run([str(MANNA), "identity", "--preflight", "--bind-hook", "antigravity", "--json"],
                                cwd=self.home, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(Path(self.env["AGENT_DO_HOME"]).exists())

    def test_every_clear_variable_including_empty_is_reported_without_values(self):
        for name, entry in CLEAR.items():
            for value in ("", "do-not-print-this-fixture-value"):
                with self.subTest(variable=name, empty=not value):
                    report = self.preflight({name: value}, expected=2)
                    self.assertFalse(report["ready"])
                    self.assertEqual(len(report["leaks"]), 1)
                    leak = report["leaks"][0]
                    self.assertEqual(leak["name"], name)
                    self.assertEqual(leak["read_by"], entry["read_by"])
                    self.assertEqual(leak["why"], entry["why"])
                    self.assertNotIn("do-not-print-this-fixture-value", json.dumps(report))

    def test_complete_pin_is_reported_as_pin(self):
        report = self.preflight(PIN)
        self.assertEqual(report["status"], "pinned")
        self.assertEqual(report["pin"]["status"], "complete")
        self.assertEqual(report["leaks"], [])
        self.assertEqual({v["disposition"] for v in report["present"]}, {"pin"})
        self.assertNotIn(PIN["MANNA_SESSION_TOKEN"], json.dumps(report))

    def test_invalid_pin_and_pin_with_other_leaks_fail(self):
        report = self.preflight(PIN | {"MANNA_SESSION_TOKEN": "short"}, expected=2)
        self.assertEqual(report["pin"]["status"], "invalid-pin")
        self.assertEqual(len(report["leaks"]), 2)
        report = self.preflight(PIN | {"CODEX_THREAD_ID": PARENT}, expected=2)
        self.assertEqual(report["pin"]["status"], "complete")
        self.assertEqual([v["name"] for v in report["leaks"]], ["CODEX_THREAD_ID"])

    def test_codex_residual_is_visible_and_coord_refuses_without_changing_parent(self):
        runtime = self.runtime("codex")
        parent_env = PIN | {"AGENT_DO_COORD_SESSION": PARENT}
        self.run_json([COORD, "touch", "--json"], parent_env, runtime=runtime)
        agents = self.project / ".git/agent-do/coord/agents.json"
        before = agents.read_bytes()
        inherited = {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": PARENT,
                     "AGENT_DO_COORD_RUNTIME": "claude"}  # Override cannot hide observed Codex.
        manna = self.run_json([MANNA, "identity", "--json"], inherited, runtime=runtime)
        health = manna["identity_health"]
        self.assertEqual(health["status"], "mismatch")
        self.assertFalse(health["ready"])
        self.assertEqual(manna["session"], "codex-36cfe86c290c4a17")
        for command in (["whoami"], ["touch"], ["focus", "set", "must not write"]):
            report = self.run_json([COORD, *command, "--json"], inherited, expected=2, runtime=runtime)
            self.assertEqual(report["identity_health"], health)
            self.assertEqual(agents.read_bytes(), before)

    def test_missing_or_malformed_health_cannot_pass_codex_guard(self):
        env = self.env | {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": CHILD}
        answers = [
            None,
            {"success": True, "session": "old", "proof": "old"},
            {"success": True, "identity_health": {"contract": "session-identity-health/99", "ready": True}},
            {"success": True, "identity_health": {"contract": "session-identity-health/1", "scope": "identity-consistency", "status": "mismatch", "ready": True}},
            {"success": True, "identity_health": {"contract": "session-identity-health/1", "scope": "identity-consistency", "status": "consistent", "ready": True, "issues": []}},
        ]
        for answer in answers:
            with self.subTest(answer=answer), patch.dict(os.environ, env, clear=True), patch.object(
                coord_module, "manna_answer", return_value=(0, answer, "")
            ):
                with self.assertRaises(coord_module.IdentityRefused) as caught:
                    coord_module.derive_identity(self.project, {"nearest_runtime": "codex"})
                self.assertEqual(caught.exception.health["status"], "unavailable")
                self.assertFalse(caught.exception.health["ready"])

    def test_failed_current_read_does_not_reuse_old_health(self):
        old = {"manna": {"session": "previous", "proof": "sha256:previous",
                         "identity_health": {"contract": "session-identity-health/1", "scope": "identity-consistency", "status": "consistent", "ready": True}}}
        store = object.__new__(coord_module.CoordStore)
        store._manna_identity = None
        with patch.object(coord_module, "manna_identity", return_value=None):
            binding = store._bind_manna_identity(old)
        self.assertEqual(binding["proof"], old["manna"]["proof"])
        self.assertEqual(binding["identity_health"]["status"], "unavailable")
        self.assertTrue(old["manna"]["identity_health"]["ready"])

    def test_clean_codex_and_matching_session_remain_usable(self):
        runtime = self.runtime("codex")
        for env in ({"CODEX_THREAD_ID": CHILD}, {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": CHILD}):
            manna = self.run_json([MANNA, "identity", "--json"], env, runtime=runtime)
            coord = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
            self.assertEqual(manna["identity_health"]["status"], "consistent")
            self.assertEqual(coord["identity_health"], manna["identity_health"])

    def test_full_ids_are_compared_not_display_prefixes(self):
        runtime = self.runtime("codex")
        same_prefix = CHILD[:-1] + "3"
        env = {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": same_prefix}
        report = self.run_json([COORD, "whoami", "--json"], env, expected=2, runtime=runtime)
        self.assertEqual(report["identity_health"]["status"], "mismatch")

    def test_codex_matching_coord_with_unused_claude_id_reports_without_switching(self):
        runtime = self.runtime("codex")
        env = {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": CHILD, "CLAUDE_SESSION_ID": PARENT}
        report = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
        self.assertEqual(report["agent_id"], "session-36cfe86c290c")
        self.assertEqual(report["manna"]["session"], "codex-36cfe86c290c4a17")
        self.assertFalse(report["identity_health"]["ready"])
        self.assertEqual([issue["kind"] for issue in report["identity_health"]["issues"]], ["thread-session-mismatch"])

    def test_pin_under_codex_preserves_deliberate_lane(self):
        runtime = self.runtime("codex")
        env = PIN | {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": PARENT}
        manna = self.run_json([MANNA, "identity", "--json"], env, runtime=runtime)
        coord = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
        self.assertEqual(manna["session"], PIN["MANNA_SESSION_ID"])
        self.assertEqual(coord["agent_id"], "session-751da5284604")
        self.assertEqual(coord["identity_health"]["status"], "pinned")

    def test_cursor_returned_environment_exposes_inherited_threads(self):
        runtime = self.runtime("claude")
        for variable in ("CODEX_THREAD_ID", "CLAUDE_THREAD_ID"):
            inherited = {variable: PARENT}
            result = runtime.run(
                [sys.executable, ROOT / "hooks/cursor/agent-do-session-start.py"],
                cwd=self.project, env=inherited,
                stdin=json.dumps({"conversation_id": CHILD, "workspace_roots": [str(self.project)]}),
            )
            self.assertEqual(result["code"], 0, result)
            returned = json.loads(result["stdout"])["env"]
            env = inherited | returned
            self.assertEqual(env[variable], PARENT)
            manna = self.run_json([MANNA, "identity", "--json"], env, runtime=runtime)
            coord = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
            self.assertEqual(manna["identity_health"]["status"], "mismatch")
            self.assertFalse(coord["identity_health"]["ready"])
            self.assertEqual(coord["identity_health"], manna["identity_health"])
            report = self.preflight(env, expected=2)
            self.assertIn(variable, [v["name"] for v in report["leaks"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)

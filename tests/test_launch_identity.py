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
import shutil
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
    def test_antigravity_root_marker_remains_a_fresh_launch_leak(self):
        self.assertIn("ANTIGRAVITY_CONVERSATION_ID", CLEAR)
        self.assertIn("match", CLEAR["ANTIGRAVITY_CONVERSATION_ID"]["why"])
        for value in ("", "ec33ebf9-0cba-4100-8142-c61503f6c587"):
            env = dict(self.env, ANTIGRAVITY_CONVERSATION_ID=value)
            result = subprocess.run([str(MANNA), "identity", "--preflight", "--json"],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("ANTIGRAVITY_CONVERSATION_ID", result.stdout)

    def test_opencode_session_is_one_identity_in_manna_and_coord(self):
        session = "ses_d8537b495ffeysZDEUueHfw6d1"
        label = "opencode-sesd8537b495ffey"
        env = {"OPENCODE_SESSION_ID": session}
        manna = self.run_json([MANNA, "identity", "--json"], env)
        self.assertEqual(manna["session"], label)
        self.assertEqual((manna["resolution"]["source"], manna["resolution"]["runtime"], manna["resolution"]["variable"]),
                         ("environment", "opencode", "OPENCODE_SESSION_ID"))
        for extra in ({}, {"AGENT_DO_COORD_SESSION": session}):
            who = self.run_json([COORD, "whoami", "--json"], env | extra)
            self.assertEqual((who["agent_id"], who["runtime"]), (label, "opencode"))
        # A hook names the session in its payload: the same row, not a second peer.
        hook = json.dumps({"session_id": session, "cwd": str(self.project), "hook_event_name": "UserPromptSubmit", "prompt": "x"})
        self.run_json([COORD, "touch", "--json"], env)
        self.run_json([COORD, "touch", "--from-hook", "--json"], env, stdin=hook)
        subprocess.run([str(COORD), "pulse", "record", "--from-hook"], cwd=self.project, env=self.env | env, input=hook, text=True, check=True)
        store = json.loads(next((self.project / ".git/agent-do").rglob("agents.json")).read_text())
        self.assertEqual(list(store.get("agents", store)), [label])
        # Another session's payload is another session, even when the ids share their first characters.
        other = json.dumps({"session_id": session[:-1] + "Z"})
        self.assertTrue(self.run_json([COORD, "touch", "--from-hook", "--json"], env, stdin=other)["agent"]["agent_id"].startswith("session-"))

    def test_opencode_is_the_last_environment_candidate(self):
        env = {"OPENCODE_SESSION_ID": "ses_d8537b495ffeysZDEUueHfw6d1"}
        for variable, runtime in (("CODEX_THREAD_ID", "codex"), ("CLAUDE_SESSION_ID", "claude"), ("CLAUDE_CODE_SESSION_ID", "claude")):
            with self.subTest(variable=variable):
                nested = env | {variable: CHILD}
                self.assertTrue(self.run_json([MANNA, "identity", "--json"], nested)["session"].startswith(runtime + "-"))
                self.assertTrue(self.run_json([COORD, "whoami", "--json"], nested)["agent_id"].startswith(runtime + "-"))
        report = self.preflight(env | {"OPENCODE": "1", "OPENCODE_CLIENT": "cli"}, expected=2)
        self.assertEqual(sorted(leak["name"] for leak in report["leaks"]), ["OPENCODE", "OPENCODE_CLIENT", "OPENCODE_SESSION_ID"])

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
            # The real Cursor adapter reaches the bootstrap offer in a fresh
            # project. Keep it noninteractive inside this rebuilt environment.
            "AGENT_DO_BOOTSTRAP_PROMPT_MODE": "disabled",
            "AGENT_DO_COORD_ISOLATION_NUDGE": "0",
            "MANNA_OPERATOR": "0",
            "TMUX_TMPDIR": str(self.root / "tmux"),
            "TMPDIR": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        (self.root / "tmux").mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], env=self.env, check=True)

    def run_json(self, args, additions=None, expected=0, runtime=None, stdin=""):
        if runtime:
            result = runtime.run(args, cwd=self.project, env=additions or {}, stdin=stdin)
            code, out, err = result["code"], result["stdout"], result["stderr"]
        else:
            result = subprocess.run([str(a) for a in args], cwd=self.project,
                                    env=self.env | (additions or {}), text=True,
                                    capture_output=True, input=stdin)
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

    def test_claude_code_session_matches_hook_identity(self):
        hook = self.run_json([MANNA, "identity", "--json"], {"CLAUDE_SESSION_ID": CHILD})
        native = self.run_json([MANNA, "identity", "--json"], {"CLAUDE_CODE_SESSION_ID": CHILD})
        self.assertEqual(native["session"], "claude-36cfe86c290c4a17")
        self.assertEqual((native["session"], native["proof"]), (hook["session"], hook["proof"]))
        self.assertEqual(native["identity_health"]["runtime_identity"],
                         {"variable": "CLAUDE_CODE_SESSION_ID", "id": CHILD})
        self.assertTrue(native["identity_health"]["ready"])
        for variable in ("CODEX_THREAD_ID", "CLAUDE_THREAD_ID", "CLAUDE_SESSION_ID", "CLAUDE_AGENT_ID"):
            with self.subTest(higher_priority=variable):
                earlier = self.run_json([MANNA, "identity", "--json"], {variable: PARENT})
                both = self.run_json([MANNA, "identity", "--json"],
                                     {variable: PARENT, "CLAUDE_CODE_SESSION_ID": CHILD})
                self.assertEqual((both["session"], both["proof"]), (earlier["session"], earlier["proof"]))
        for value in ("", "  "):
            with self.subTest(empty=value):
                refused = self.run_json([MANNA, "identity", "--json"],
                                        {"CLAUDE_CODE_SESSION_ID": value}, expected=2)
                self.assertFalse(refused["success"])

    def test_thread_health_checks_native_session_when_hook_session_is_empty(self):
        for thread_variable in ("CODEX_THREAD_ID", "CLAUDE_THREAD_ID"):
            for hook_session in (None, "", "  ", CHILD, PARENT):
                for native_session in (CHILD.upper(), PARENT):
                    with self.subTest(thread=thread_variable, hook=hook_session, native=native_session):
                        env = {thread_variable: CHILD, "CLAUDE_CODE_SESSION_ID": native_session}
                        if hook_session is not None:
                            env["CLAUDE_SESSION_ID"] = hook_session
                        report = self.run_json([MANNA, "identity", "--json"], env)
                        health = report["identity_health"]
                        hook_present = bool(hook_session and hook_session.strip())
                        session_variable = "CLAUDE_SESSION_ID" if hook_present else "CLAUDE_CODE_SESSION_ID"
                        session_id = hook_session if hook_present else native_session
                        mismatch = session_id.lower() != CHILD.lower()
                        self.assertEqual(health["ready"], not mismatch)
                        self.assertEqual(health["runtime_identity"], {"variable": thread_variable, "id": CHILD})
                        self.assertEqual([issue["kind"] for issue in health["issues"]],
                                         ["thread-session-mismatch"] if mismatch else [])
                        if mismatch:
                            self.assertEqual(health["issues"][0]["variables"], [thread_variable, session_variable])

    def test_claude_code_session_claim_seal_status_and_close_across_aliases(self):
        def manna(args, variable="CLAUDE_CODE_SESSION_ID"):
            result = subprocess.run([str(MANNA), *args], cwd=self.project,
                                    env=self.env | {variable: CHILD}, text=True,
                                    capture_output=True, input="")
            self.assertEqual(result.returncode, 0, (args, result.stdout, result.stderr))
            return result.stdout

        manna(["init"])
        manna(["create", "Claude Code identity regression"])
        row = self.run_json([MANNA, "state", "--json"])["all"][0]
        item = row["id"]
        manna(["claim", item])
        status = manna(["status"])
        self.assertIn("session_id: claude-36cfe86c290c4a17", status)
        self.assertIn(item, status)
        handoff = self.project / row["prompt"]
        handoff.write_text(handoff.read_text() + "\nVerified through the native Claude session alias.\n")
        manna(["handoff", "seal", item])
        # A fresh process carrying the hook alias must hold the same proof.
        manna(["done", item], "CLAUDE_SESSION_ID")
        self.assertEqual(self.run_json([MANNA, "show", item, "--json"])["issue"]["status"], "done")

    def test_claude_code_session_preflight_and_pinned_health(self):
        report = self.preflight({"CLAUDE_CODE_SESSION_ID": CHILD}, expected=2)
        self.assertEqual([v["name"] for v in report["leaks"]], ["CLAUDE_CODE_SESSION_ID"])
        self.assertNotIn(CHILD, json.dumps(report))
        native = {"CLAUDE_CODE_SESSION_ID": CHILD, "AGENT_DO_COORD_SESSION": PARENT}
        report = self.run_json([MANNA, "identity", "--json"], PIN | native)
        self.assertEqual(report["session"], PIN["MANNA_SESSION_ID"])
        health = report["identity_health"]
        self.assertEqual(health["basis"], "pinned")
        self.assertFalse(health["ready"])
        self.assertEqual([v["kind"] for v in health["issues"]], ["coord-runtime-mismatch"])
        self.run_json([MANNA, "identity", "--json"],
                      native | {"MANNA_SESSION_ID": "half-pin"}, expected=2)

    def test_claude_code_session_coord_matches_manna(self):
        env = {"CLAUDE_CODE_SESSION_ID": CHILD}
        manna = self.run_json([MANNA, "identity", "--json"], env)
        coord = self.run_json([COORD, "whoami", "--json"], env)
        self.assertEqual(coord["agent_id"], manna["session"])
        self.assertEqual(coord["identity_source"], "CLAUDE_CODE_SESSION_ID")
        self.assertEqual(coord["manna"]["proof"], manna["proof"])

    def test_codex_residual_is_visible_and_coord_refuses_without_changing_parent(self):
        runtime = self.runtime("codex")
        parent_env = {"CODEX_THREAD_ID": PARENT, "AGENT_DO_COORD_SESSION": PARENT}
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
        env = self.env | {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": PARENT}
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

    def test_pin_under_codex_cannot_take_a_different_proof(self):
        runtime = self.runtime("codex")
        self.run_json([COORD, "touch", "--json"],
                      {"CODEX_THREAD_ID": PARENT, "AGENT_DO_COORD_SESSION": PARENT}, runtime=runtime)
        agents = self.project / ".git/agent-do/coord/agents.json"
        before = agents.read_bytes()
        env = PIN | {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": PARENT}
        manna = self.run_json([MANNA, "identity", "--json"], env, runtime=runtime)
        self.assertEqual(manna["session"], PIN["MANNA_SESSION_ID"])
        self.assertFalse(manna["identity_health"]["ready"])
        for command in (["whoami"], ["touch"], ["focus", "set", "must not write"]):
            coord = self.run_json([COORD, *command, "--json"], env, expected=2, runtime=runtime)
            self.assertFalse(coord["identity_health"]["ready"])
            self.assertIn("coord-proof-mismatch", [x["kind"] for x in coord["identity_health"]["issues"]])
            self.assertEqual(agents.read_bytes(), before)

    def test_pin_can_mint_its_own_lane_and_reuse_only_its_proof(self):
        runtime = self.runtime("codex")
        env = PIN | {"CODEX_THREAD_ID": CHILD}
        own = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
        named = env | {"AGENT_DO_COORD_SESSION": own["session"]}
        again = self.run_json([COORD, "whoami", "--json"], named, runtime=runtime)
        self.assertEqual(again["agent_id"], own["agent_id"])
        self.assertEqual(again["manna"]["proof"], own["manna"]["proof"])
        self.assertFalse(again["identity_health"]["ready"])
        agents = self.project / ".git/agent-do/coord/agents.json"
        before = agents.read_bytes()
        another = named | {"MANNA_SESSION_ID": "another-lane", "MANNA_SESSION_TOKEN": "different-fixture-" + "y" * 40}
        self.run_json([COORD, "touch", "--json"], another, expected=2, runtime=runtime)
        self.assertEqual(agents.read_bytes(), before)
        self.run_json([COORD, "touch", "--json"], env | {"AGENT_DO_COORD_SESSION": PARENT}, expected=2, runtime=runtime)
        self.assertEqual(agents.read_bytes(), before)

    def test_forked_hook_session_can_differ_from_thread(self):
        runtime = self.runtime("codex")
        env = {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": "inherited-launcher"}
        payload = json.dumps({"session_id": PARENT, "cwd": str(self.project), "hook_event_name": "UserPromptSubmit"})
        touched = self.run_json([COORD, "touch", "--from-hook", "--json"], env, runtime=runtime, stdin=payload)
        self.assertEqual(touched["agent_id"], "session-751da5284604")
        self.run_json([COORD, "interrupts", "--from-hook", "--json"], env, runtime=runtime, stdin=payload)
        pulse = runtime.run([COORD, "pulse", "record", "--from-hook"], cwd=self.project, env=env, stdin=payload)
        self.assertEqual((pulse["code"], pulse["stdout"]), (0, ""))
        saved = json.loads((self.project / ".git/agent-do/coord/pulse.json").read_text())["pulse"]
        self.assertIn(touched["agent_id"], saved)
        self.run_json([COORD, "touch", "--json"], env, expected=2, runtime=runtime)

    def test_hook_touch_requires_a_payload_session(self):
        for payload in ("", "null", "{}", '{"session_id": "  "}', '{"session_id": 42}'):
            self.run_json([COORD, "touch", "--from-hook", "--json"], expected=2, stdin=payload)
        self.assertFalse((self.project / ".git/agent-do/coord/agents.json").exists())

    def test_pin_proof_is_rechecked_under_the_write_lock(self):
        runtime = self.runtime("codex")
        script = '''
import importlib.machinery, importlib.util, json, sys
from pathlib import Path
loader = importlib.machinery.SourceFileLoader("coord_lock_probe", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = module
loader.exec_module(module)
store = module.CoordStore(Path.cwd())
store.register_self(bind=True)
rows = json.loads(store.agents_path.read_text())
# Another writer changes ownership after this caller resolved, before it writes.
rows["agents"][store.agent_id]["manna"]["proof"] = "sha256:other-fixture-owner"
store.agents_path.write_text(json.dumps(rows))
before = store.agents_path.read_bytes()
try:
    store.register_self(bind=True)
except module.IdentityRefused as refusal:
    print(json.dumps({"refused": True, "health": refusal.health, "unchanged": before == store.agents_path.read_bytes()}))
else:
    print(json.dumps({"refused": False}))
'''
        result = self.run_json([sys.executable, "-c", script, COORD],
                               PIN | {"CODEX_THREAD_ID": CHILD}, runtime=runtime)
        self.assertTrue(result["refused"])
        self.assertTrue(result["unchanged"])
        self.assertFalse(result["health"]["ready"])

    def test_full_normalized_ids_allow_equivalent_spellings(self):
        runtime = self.runtime("codex")
        for variant in (CHILD.upper(), CHILD.replace("-", ""), CHILD + " \t"):
            env = {"CODEX_THREAD_ID": CHILD, "AGENT_DO_COORD_SESSION": variant}
            manna = self.run_json([MANNA, "identity", "--json"], env, runtime=runtime)
            coord = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
            self.assertTrue(manna["identity_health"]["ready"])
            self.assertEqual(coord["identity_health"], manna["identity_health"])

    def test_matching_ids_and_hook_payloads_work_without_current_manna(self):
        runtime = self.runtime("codex")
        # A real isolated Coord executable with no installed Manna, then an
        # older protocol fixture. Neither can fall back to the user's install.
        for version in ("absent", "older"):
            tree = self.root / version
            (tree / "tools").mkdir(parents=True)
            (tree / "lib").symlink_to(ROOT / "lib")
            coord = tree / "tools/agent-coord"
            shutil.copy2(COORD, coord)
            if version == "older":
                manna = tree / "tools/agent-manna/agent-manna"
                manna.parent.mkdir()
                answer = {"success": True, "session": "old-fixture", "proof": "sha256:old-fixture", "operator": False,
                          "resolution": {"contract": "manna-identity/1", "source": "environment", "runtime": "codex"}}
                manna.write_text("#!/bin/sh\nprintf '%s\\n' '" + json.dumps(answer) + "'\n")
                manna.chmod(0o755)
            env = {"PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin", "CODEX_THREAD_ID": CHILD,
                   "AGENT_DO_COORD_SESSION": CHILD}
            result = self.run_json([coord, "whoami", "--json"], env, runtime=runtime)
            self.assertEqual(result["agent_id"], "session-36cfe86c290c")
            self.assertFalse(result["identity_health"]["ready"])
            payload = json.dumps({"session_id": PARENT})
            self.run_json([coord, "touch", "--from-hook", "--json"], env, runtime=runtime, stdin=payload)
            self.run_json([coord, "touch", "--json"], env | {"AGENT_DO_COORD_SESSION": PARENT}, expected=2, runtime=runtime)

    def test_cursor_returned_environment_neutralizes_inherited_threads(self):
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
            self.assertEqual(env[variable], "")
            manna = self.run_json([MANNA, "identity", "--json"], env, runtime=runtime)
            coord = self.run_json([COORD, "whoami", "--json"], env, runtime=runtime)
            self.assertEqual(manna["session"], "claude-36cfe86c290c4a17")
            self.assertEqual(manna["identity_health"]["status"], "consistent")
            self.assertTrue(coord["identity_health"]["ready"])
            self.assertEqual(coord["identity_health"], manna["identity_health"])
            report = self.preflight(env, expected=2)
            self.assertIn(variable, [v["name"] for v in report["leaks"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)

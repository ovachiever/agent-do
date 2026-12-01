#!/usr/bin/env python3
"""Executed, isolated acceptance for mn-48df72. No model or live session jobs."""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/agent-zpc/lib"))
import curator
import triggers


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


hook = load("zpc_hook", ROOT / "hooks/claude/agent-do-zpc-trigger.py")
life = load("zpc_agy_lifecycle", ROOT / "hooks/antigravity/agent_do_antigravity_lifecycle.py")


class V2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.store = self.root / ".zpc/memory/lessons.jsonl"
        self.store.parent.mkdir(parents=True)
        (self.root / "code.py").write_text("trap = True\n")
        subprocess.run(["git", "-C", str(self.root), "add", "code.py"], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Fixture", "-c",
                        "user.email=fixture@example.test", "commit", "-qm", "fixture"], check=True)
        self.sha = curator.git(self.root, "rev-parse", "HEAD")
        self.env = dict(os.environ, AGENT_DO_HOME=str(Path(self.tmp.name) / "agent-home"),
                        AGENT_DO_REPO=str(ROOT), AGENT_DO_TELEMETRY_SUPPRESS="1")
        self.row = dict(id="les-abc123", rule="Check the trap before editing", why="The trap changes behavior",
                        when=["path:code.py", "command:pytest", "prompt:trap"], category="codebase",
                        lease_days=60, verified_at=date.today().isoformat(),
                        expires_at=(date.today() + timedelta(days=60)).isoformat(),
                        code_anchor=dict(file="code.py", contains="trap = True", verified_commit=self.sha))

    def cli(self, *args):
        return subprocess.run([str(ROOT / "tools/agent-zpc/agent-zpc"), *args], cwd=self.root,
                              env=self.env, text=True, capture_output=True)

    def write(self, row=None):
        self.store.write_text(json.dumps(row or self.row) + "\n")

    def trigger(self, sensor, value):
        result = self.cli("inject", "--trigger", sensor, value, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        return payload.get("result", payload)

    def fire(self, session="test-session", event="PreToolUse", **kwargs):
        data = dict(session_id=session, hook_event_name=event, cwd=str(self.root), **kwargs)
        result = subprocess.run([sys.executable, str(ROOT / "hooks/claude/agent-do-zpc-trigger.py")],
                                input=json.dumps(data), env=self.env, cwd=self.root, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] if result.stdout else ""

    def test_gate_refuses_missing_invalid_and_expired_without_write(self):
        for field in ("rule", "why", "when", "category", "lease_days", "verified_at", "expires_at", "code_anchor"):
            bad = copy.deepcopy(self.row)
            bad.pop(field)
            with self.assertRaises(triggers.TriggerError, msg=field):
                triggers.append_tripwire(self.store, bad, self.root)
            self.assertFalse(self.store.exists())
        bad = dict(self.row, when=["always"])
        with self.assertRaises(triggers.TriggerError):
            triggers.append_tripwire(self.store, bad, self.root)
        result = self.cli("learn", "--rule", "incomplete")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.store.exists())

    def test_cli_writes_valid_tripwire(self):
        args = ["learn"]
        for key, value in self.row.items():
            if key == "id":
                continue
            if key == "when":
                for when in value:
                    args += ["--when", when]
            else:
                args += ["--" + key.replace("_", "-"), json.dumps(value) if isinstance(value, dict) else str(value)]
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(curator.read_rows(self.store)), 1)
        self.assertIn("Check the trap", self.trigger("path", "code.py")["additionalContext"])

    def test_expiry_and_anchor_suppress_and_flag_stale(self):
        self.write()
        result = self.trigger("path", str(self.root / "code.py"))
        self.assertEqual(result["fired"], [self.row["id"]])
        self.assertIn("verified " + date.today().isoformat(), result["additionalContext"])
        self.assertIn("live code in front of you always wins", result["additionalContext"])
        expired = dict(self.row, verified_at=(date.today() - timedelta(days=61)).isoformat(),
                       expires_at=(date.today() - timedelta(days=1)).isoformat())
        self.write(expired)
        self.assertEqual(self.trigger("path", "code.py")["fired"], [])
        self.write()
        (self.root / "code.py").write_text("trap = False\n")
        self.assertEqual(self.trigger("path", "code.py")["fired"], [])
        self.assertIn("no longer matches", (self.root / ".zpc/.state/stale-tripwires.json").read_text())
        (self.root / "code.py").unlink()
        self.assertIn("missing", self.trigger("path", "code.py")["stale"][0]["reason"])

    def test_vendor_lease_and_exact_expiry_boundary(self):
        row = dict(self.row, category="model_vendor", lease_days=30,
                   verified_at=(date.today() - timedelta(days=30)).isoformat(), expires_at=date.today().isoformat())
        row.pop("code_anchor")
        self.assertEqual(triggers.delivery_error(row, self.root), "")
        row["lease_days"] = 60
        self.assertTrue(triggers.delivery_error(row, self.root))

    def test_cap_refuses_row_26_without_modifying_store(self):
        for number in range(25):
            triggers.append_tripwire(self.store, dict(self.row, id=f"les-{number:08x}"), self.root)
        before = self.store.read_bytes()
        with self.assertRaisesRegex(triggers.TriggerError, "25-tripwire"):
            triggers.append_tripwire(self.store, self.row, self.root)
        self.assertEqual(before, self.store.read_bytes())

    def test_dedup_across_sensors_and_partial_overlap(self):
        self.write()
        self.assertIn("Check the trap", self.fire(tool_name="Read", tool_input={"file_path": str(self.root / "code.py")}))
        self.assertEqual(self.fire(event="UserPromptSubmit", prompt="trap"), "")
        self.assertEqual(self.fire(tool_name="Bash", tool_input={"command": "pytest"}), "")
        second = dict(self.row, id="les-ffee00", rule="Second independent warning")
        with self.store.open("a") as stream:
            stream.write(json.dumps(second) + "\n")
        text = self.fire(event="UserPromptSubmit", prompt="trap")
        self.assertIn("Second independent", text)
        self.assertNotIn("Check the trap", text)
        self.assertIn("Check the trap", self.fire(session="another-session", tool_name="Read", tool_input={"file_path": "code.py"}))

    def test_worktree_binding_uses_worktree_live_anchor(self):
        self.write()
        worktree = Path(self.tmp.name).resolve() / "worktree"
        subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-qb", "fixture", str(worktree)], check=True, capture_output=True)
        global_dir = Path(self.env["AGENT_DO_HOME"]) / "zpc"
        global_dir.mkdir(parents=True)
        (global_dir / "worktree-bindings.tsv").write_text(f"{worktree}\t{self.root / '.zpc'}\n")
        result = subprocess.run([str(ROOT / "tools/agent-zpc/agent-zpc"), "inject", "--trigger", "path", "code.py", "--json"],
                                cwd=worktree, env=self.env, text=True, capture_output=True)
        self.assertIn("Check the trap", result.stdout)
        (worktree / "code.py").write_text("trap = False\n")
        result = subprocess.run([str(ROOT / "tools/agent-zpc/agent-zpc"), "inject", "--trigger", "path", "code.py", "--json"],
                                cwd=worktree, env=self.env, text=True, capture_output=True)
        self.assertNotIn("Check the trap", result.stdout)
        self.assertEqual(curator.primary_root(worktree), self.root.resolve())

    def test_archive_lossless_idempotent_preserves_positions_and_search(self):
        legacy = {"id": "les-old", "takeaway": "legacy searchable warning"}
        self.store.write_text(json.dumps(legacy) + "\n" + json.dumps(self.row) + "\n")
        original = self.store.read_bytes()
        positions = self.store.with_name("positions.jsonl")
        positions.write_text('{"position":"untouched"}\n')
        self.store.with_name("decisions.jsonl").write_text('{"chosen":"legacy decision"}\n')
        first = curator.archive_store(self.root / ".zpc")
        self.assertEqual(len(first), 2)
        self.assertEqual(Path(first[0]["archive"]).read_bytes(), original)
        self.assertEqual(curator.read_rows(self.store), [self.row])
        self.assertEqual(positions.read_text(), '{"position":"untouched"}\n')
        self.assertEqual(curator.archive_store(self.root / ".zpc"), [])
        result = self.cli("query", "--archive", "--text", "legacy searchable", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"_scope": "archive"', result.stdout)

    def test_curator_commits_pruning_before_extraction_and_renews_only_verified(self):
        expired = dict(self.row, verified_at=(date.today() - timedelta(days=61)).isoformat(),
                       expires_at=(date.today() - timedelta(days=1)).isoformat())
        self.write(expired)
        stages = []
        def model(stage, evidence):
            stages.append(stage)
            if stage == "pruning":
                return {"renew": [{"id": self.row["id"], "evidence": "trap = True"}]}
            self.assertEqual(curator.read_rows(self.store)[0]["verified_at"], date.today().isoformat())
            return {"tripwires": []}
        receipt = curator.curate_repo(self.root, [{"session": "s", "turns": []}], "24 hours ago", call=model)
        self.assertEqual(stages, ["pruning", "extraction"])
        self.assertEqual(receipt["renewed"], [self.row["id"]])
        self.write(expired)
        receipt = curator.curate_repo(self.root, [], "24 hours ago", call=lambda *_: {})
        self.assertIn(self.row["id"], receipt["retired"])
        self.assertEqual(triggers._load_live(str(self.store)), [])

    def test_curator_dry_run_never_calls_model_or_changes_rows(self):
        self.write()
        before = self.store.read_bytes()
        receipt = curator.curate_repo(self.root, [], "24 hours ago", dry_run=True,
                                      call=lambda *_: self.fail("dry-run called model"))
        self.assertEqual(before, self.store.read_bytes())
        self.assertEqual(receipt["model_calls"], 0)

    def test_extraction_admits_only_after_live_code_and_test_review(self):
        candidate = dict(self.row, sessions=["lead"], evidence="Check the trap before editing")
        sessions = [{"session": "lead", "turns": [{"role": "user", "text": candidate["evidence"]}]}]
        stages = []
        def model(stage, evidence):
            stages.append(stage)
            self.assertEqual(triggers._load_live(str(self.store)), [])
            if stage == "extraction":
                return {"tripwires": [candidate]}
            self.assertEqual(stage, "verification")
            self.assertIn("trap = True", evidence["live_anchor"])
            return {"verified_trap": True, "covered_by_tests": False, "evidence": "trap = True"}
        receipt = curator.curate_repo(self.root, sessions, "24 hours ago", call=model)
        self.assertEqual(stages, ["extraction", "verification"])
        self.assertEqual(receipt["new"], 1)
        self.assertEqual(self.trigger("path", "code.py")["fired"], [self.row["id"]])

    def test_commit_sweep_retires_before_extraction(self):
        self.write()
        stages = []
        def model(stage, evidence):
            stages.append(stage)
            if stage == "pruning":
                self.assertIn("trap = True", evidence["patch"])
                return {"retire": [{"id": self.row["id"], "evidence": "trap = True"}]}
            self.assertEqual(triggers._load_live(str(self.store)), [])
            return {"tripwires": []}
        receipt = curator.curate_repo(self.root, [{"session": "s", "turns": []}], "24 hours ago", call=model)
        self.assertEqual(stages, ["pruning", "extraction"])
        self.assertIn(self.row["id"], receipt["retired"])

    def test_three_transcript_formats_filter_window_and_group(self):
        home = Path(self.tmp.name) / "home"
        paths = [home / ".claude/projects/p/session.jsonl", home / ".codex/sessions/a/session.jsonl",
                 home / ".gemini/antigravity-cli/brain/a/.system_generated/logs/transcript.jsonl"]
        now = datetime.now(timezone.utc)
        for i, path in enumerate(paths):
            path.parent.mkdir(parents=True)
            rows = [{"type": "session_meta", "payload": {"cwd": str(self.root)}},
                    {"timestamp": now.isoformat(), "created_at": now.isoformat(),
                     "type": "USER_INPUT" if i == 2 else "user", "content": "A durable ruling"},
                    {"timestamp": (now - timedelta(days=3)).isoformat(), "type": "user", "content": "old"}]
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        grouped, skipped = curator.discover(home, now - timedelta(hours=24))
        self.assertEqual(skipped, [])
        self.assertEqual(len(grouped[self.root.resolve()]), 3)
        self.assertTrue(all(len(s["turns"]) == 1 for s in grouped[self.root.resolve()]))

    def test_antigravity_pre_file_delivery_runs_shared_hook(self):
        self.write()
        def real_hook(root, name, seconds, payload, cwd, env):
            if name != "agent-do-zpc-trigger.py":
                return {}
            result = subprocess.run([sys.executable, str(ROOT / "hooks/claude" / name)],
                                    input=json.dumps(payload), env=self.env, cwd=cwd, text=True, capture_output=True)
            return json.loads(result.stdout) if result.stdout else {}
        with patch.object(life, "session_env", return_value=self.env), patch.object(life, "run_script", side_effect=real_hook):
            for name in ("read_file", "edit_file", "write_file"):
                answer = life.run(ROOT, "PreToolUse", {"toolCall": {"name": name, "args": {"Path": "code.py"}}},
                                  "agy-" + name, self.root, self.env, None, {})
                self.assertEqual(answer["decision"], "allow")
                self.assertIn("Check the trap", answer["reason"])
            answer = life.run(ROOT, "PreToolUse", {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest"}}},
                              "agy-command", self.root, self.env, None, {})
            self.assertIn("Check the trap", answer["reason"])
            answer = life.run(ROOT, "PreInvocation", {"lastUserInput": "Review the trap", "invocationNum": 1},
                              "agy-prompt", self.root, self.env, None, {})
            self.assertIn("Check the trap", json.dumps(answer))

    def test_codex_registration_and_native_command_delivery(self):
        self.write()
        registration = json.loads((ROOT / "hooks/codex/hooks.json.example").read_text())["hooks"]
        for event in ("PreToolUse", "UserPromptSubmit"):
            self.assertTrue(any("agent-do-zpc-trigger.py" in h["command"] for group in registration[event] for h in group["hooks"]))
        self.assertIn("Check the trap", self.fire(tool_name="exec_command", tool_input={"cmd": "pytest"}))
        self.assertIn("Check the trap", self.fire(session="patch-session", tool_name="functions.apply_patch",
                                                  tool_input={"input": "*** Begin Patch\n*** Update File: code.py\n@@\n-trap = True\n+trap = False\n*** End Patch"}))

    def test_claim_topic_matches_title_and_description_before_claim(self):
        self.write()
        original = hook.run_bounded
        calls = []
        def run(cmd, cwd, timeout):
            calls.append(cmd)
            if cmd[1:3] == ["manna", "show"]:
                return json.dumps({"issue": {"title": "Fix behavior", "description": "The trap needs review"}})
            return original(cmd, cwd, timeout)
        payload = dict(session_id="claim-session", cwd=str(self.root), hook_event_name="PreToolUse",
                       tool_name="Bash", tool_input={"command": "agent-do manna claim mn-abcdef"})
        out = io.StringIO()
        with patch.dict(os.environ, self.env), patch.object(hook, "run_bounded", side_effect=run), \
                patch.object(hook, "HOOK_START", time.monotonic()), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), patch.object(sys, "stdout", out):
            hook.main()
        self.assertTrue(any(c[1:4] == ["manna", "show", "mn-abcdef"] for c in calls))
        self.assertFalse(any(c[1:3] == ["manna", "claim"] for c in calls))
        self.assertIn("Check the trap", out.getvalue())

    def test_claim_topic_reads_real_canonical_manna_issue_without_claiming(self):
        def manna(*args):
            result = subprocess.run([str(ROOT / "agent-do"), "manna", *args], cwd=self.root,
                                    env=self.env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return json.loads(result.stdout) if "--json" in args else {}
        manna("init")
        track = manna("create", "Tripwire test track", "--type", "track", "--json")["issue"]["id"]
        item = manna("create", "Trap handling", "Check the anchored behavior", "--track", track, "--json")["issue"]["id"]
        self.write()
        text = self.fire(session="real-claim-topic", tool_name="Bash", tool_input={"command": f"agent-do manna claim {item}"})
        self.assertIn("Check the trap", text)
        state = manna("show", item, "--json")["issue"]
        self.assertEqual(state["status"], "open")
        self.assertFalse(state.get("claimed_by"))

    def test_archive_refuses_malformed_store_without_changing_it(self):
        self.store.write_text('{not-json}\n')
        with self.assertRaises(ValueError):
            curator.archive_store(self.root / ".zpc")
        self.assertEqual(self.store.read_text(), '{not-json}\n')
        self.assertFalse((self.root / ".zpc/archive").exists())

    def test_estate_archival_never_adopts_parent_store(self):
        base = Path(self.tmp.name).resolve() / "estate"
        parent_store = base / ".zpc/memory"
        parent_store.mkdir(parents=True)
        (parent_store / "lessons.jsonl").write_text('{"takeaway":"parent"}\n')
        (base / "scratch").mkdir()
        self.assertEqual(curator.archive_estate(base), [])
        self.assertEqual((parent_store / "lessons.jsonl").read_text(), '{"takeaway":"parent"}\n')

    def test_provider_workspace_database_read_only_mapping(self):
        import sqlite3
        home = Path(self.tmp.name).resolve() / "metadata-home"
        database = home / ".gemini/antigravity-cli/conversation_summaries.db"
        database.parent.mkdir(parents=True)
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
            connection.execute("INSERT INTO conversation_summaries VALUES (?, ?)", ("session", json.dumps([self.root.as_uri()])))
        before = database.read_bytes()
        self.assertEqual(curator.antigravity_workspace(home, "session"), str(self.root))
        self.assertEqual(database.read_bytes(), before)

    def test_unborn_repository_is_reported_without_model(self):
        repo = Path(self.tmp.name) / "unborn"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".zpc/memory").mkdir(parents=True)
        result = curator.curate_repo(repo, [], "24 hours ago", call=lambda *_: self.fail("model called"))
        self.assertEqual(result["status"], "unborn_repository")

    def test_schedule_is_opt_in_and_does_not_run_at_install(self):
        import plistlib
        config = plistlib.loads((ROOT / "tools/agent-zpc/templates/com.agent-do.zpc-daily-curator.plist").read_bytes())
        self.assertEqual(config["StartCalendarInterval"], {"Hour": 3, "Minute": 0})
        self.assertFalse(config["RunAtLoad"])
        self.assertEqual(config["ProgramArguments"][1:], ["zpc", "harvest", "--daily", "--since", "24h"])

    def test_model_call_refuses_high_before_credentials_or_network(self):
        import models
        with patch.object(models, "resolve", return_value={"provider": "google", "model": "gemini-4-carbon"}), \
                patch.object(models, "generation_params", return_value={"thinkingConfig": {"thinkingLevel": "HIGH"}}):
            with self.assertRaisesRegex(ValueError, "never high"):
                curator.model_call("extraction", {})

    def test_missing_model_role_blocks_daily_before_discovery_or_store_changes(self):
        self.write()
        before = self.store.read_bytes()
        with patch.dict(os.environ, self.env), patch.object(sys, "argv", ["curator", "--daily"]), \
                patch.object(curator, "model_spec", side_effect=ValueError("missing role")), \
                patch.object(curator, "discover", side_effect=AssertionError("must not start")), \
                patch.object(sys, "stdout", io.StringIO()), patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(curator.main(), 2)
        self.assertEqual(before, self.store.read_bytes())
        receipt = curator.read_rows(Path(self.env["AGENT_DO_HOME"]) / "zpc/curator-log.jsonl")[-1]
        self.assertEqual(receipt["status"], "failed")
        self.assertFalse(receipt["model"]["ready"])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Real Git and lint receipts for session ownership and runtime Stop parity."""

from __future__ import annotations

import importlib.util
import contextlib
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
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "tests"))
import hygiene_turn_ledger as ledger  # noqa: E402
import hook_runner  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load("hygiene_gate", "hooks/claude/agent-do-hygiene-stop-gate.py")
agy = load("hygiene_agy", "hooks/antigravity/agent_do_antigravity_lifecycle.py")
opencode = load("hygiene_opencode", "hooks/opencode/agent-do-opencode-hook.py")
amp = load("hygiene_amp", "hooks/amp/agent-do-amp-hook.py")
droid = load("hygiene_droid", "hooks/droid/droid_compat.py")
codex_start = load("hygiene_codex_start", "hooks/codex/agent-do-session-start.py")


class HygieneHooks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hygiene-hooks-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "project"
        self.repo.mkdir()
        self.env = patch.dict(os.environ, {"AGENT_DO_HOME": str(self.base / "state"),
                                         "AGENT_DO_HYGIENE": "1", "AGENT_DO_AI": "0", "AGENT_DO_REPO": str(ROOT)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "core.hooksPath", str(self.base / "empty-hooks"))
        (self.repo / ".gitignore").write_text(".dev/\n")
        (self.repo / "README.md").write_text("# Fixture\n\n[Source](source.py)\n")
        (self.repo / "source.py").write_text("value = 1\n")
        self.git("add", ".gitignore", "README.md", "source.py")
        self.git("commit", "-qm", "fixture")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True)

    def payload(self, session="a", event="Stop", **extra):
        return {"session_id": session, "cwd": str(self.repo), "hook_event_name": event, **extra}

    def start(self, session="a"):
        ledger.record(self.payload(session, "UserPromptSubmit", prompt="build"))

    def tool(self, session, event, command):
        ledger.record(self.payload(session, event, tool_name="Bash", tool_input={"command": command}))

    def write(self, name="debug_tmp.py", session="a"):
        body = self.payload(session, "PreToolUse", tool_name="Write", tool_input={"file_path": name})
        ledger.record(body)
        (self.repo / name).write_text("value = 2\n")
        ledger.record({**body, "hook_event_name": "PostToolUse"})

    def review_edit(self, text="def owner(value):\n    if value:\n        return value\n    return None\n", session="a"):
        body = self.payload(session, "PreToolUse", tool_name="Write", tool_input={"file_path": "source.py"})
        ledger.record(body)
        (self.repo / "source.py").write_text(text)
        ledger.record({**body, "hook_event_name": "PostToolUse"})

    def test_review_pass_inline_and_receipt_reuse(self):
        import ai_router
        from test_first_principles_review import response
        self.start()
        self.review_edit()
        key = ledger.session_key(self.payload())
        _, manifest = ledger.manifest(key)
        with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", return_value=response()) as call:
            self.assertEqual(gate.run(self.payload()), {})
            self.assertIsNone(ledger.load_state(key))
            result = gate.review.review_manifest(self.repo, manifest)
            self.assertTrue(result["executed"])
            self.assertEqual(call.call_count, 1)

    def test_review_blocks_once_rechecks_changed_bytes_and_preserves_continuation(self):
        import ai_router
        from test_first_principles_review import BLOCK, response
        for fixed in (True, False):
            with self.subTest(fixed=fixed):
                self.start()
                self.review_edit()
                with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", return_value=response(BLOCK)) as call:
                    first = gate.run(self.payload(event="stop"))
                    self.assertEqual(first["decision"], "block")
                    self.assertIn("source.py:2 [first-principles-shortcut]", first["reason"])
                    self.assertIn("Fix the shared owner", first["reason"])
                    self.assertEqual(first["reason"], first["followup_message"])
                    ledger.record(self.payload(event="UserPromptSubmit", prompt=first["reason"]))
                    self.assertTrue(ledger.load_state(ledger.session_key(self.payload()))["review_blocked"])
                    self.review_edit(f"def owner(value):\n    if value is None:\n        return None\n    return value + {0 if fixed else 1}\n")
                    if fixed:
                        call.return_value = response()
                    second = gate.run(self.payload())
                    self.assertEqual(call.call_count, 2)
                    if fixed:
                        self.assertEqual(second, {})
                    else:
                        self.assertIn("one-review-block limit reached", second["systemMessage"])
                    self.assertIsNone(ledger.load_state(ledger.session_key(self.payload())))

    def test_unchanged_review_block_releases_without_another_call(self):
        import ai_router
        from test_first_principles_review import BLOCK, response
        self.start()
        self.review_edit()
        with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", return_value=response(BLOCK)) as call:
            self.assertEqual(gate.run(self.payload())["decision"], "block")
            self.assertIn("one-review-block limit reached", gate.run(self.payload())["systemMessage"])
            self.assertEqual(call.call_count, 1)

    def test_timeout_manual_cli_receipt_releases_unchanged_second_stop(self):
        import ai_router
        import hygiene
        from test_first_principles_review import response
        self.start()
        self.review_edit()
        with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", side_effect=TimeoutError) as call:
            first = gate.run(self.payload())
            self.assertIn("22s inline Stop budget", first["reason"])
            self.assertIn("agent-do hygiene lint --review --json", first["reason"])
            self.assertLessEqual(call.call_args.kwargs["timeout_seconds"], 22.0)
        manifest_path = self.base / "turn.json"
        manifest_path.write_text(json.dumps(ledger.manifest(ledger.session_key(self.payload()))[1]))
        with patch.object(hygiene, "root_path", return_value=self.repo), patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", return_value=response()) as call, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(hygiene.main(["lint", "--review", "--turn-manifest", str(manifest_path), "--json"]), 0)
            self.assertEqual(call.call_args.kwargs["timeout_seconds"], 120.0)
            self.assertEqual(gate.run(self.payload()), {})
            self.assertEqual(call.call_count, 1)

    def test_second_timeout_or_error_releases_and_first_provider_error_warns(self):
        import ai_router
        self.start()
        self.review_edit()
        with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", side_effect=TimeoutError):
            self.assertEqual(gate.run(self.payload())["decision"], "block")
            self.review_edit("def owner(value): return value\n")
            self.assertIn("one-review-block limit reached", gate.run(self.payload())["systemMessage"])
        self.start()
        self.review_edit()
        with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", side_effect=RuntimeError("secret")):
            self.assertIn("unavailable", gate.run(self.payload())["systemMessage"])

    def test_static_findings_never_spend_review_call(self):
        self.start()
        self.write()
        with patch.object(gate.review, "review_manifest") as call:
            self.assertEqual(gate.run(self.payload())["decision"], "block")
            call.assert_not_called()

    def test_public_module_addition_and_cli_edit_trigger_documentation_gate(self):
        directory = self.repo / "tools/agent-widget"
        (directory / "surfaces").mkdir(parents=True)
        (directory / "README.md").write_text("# Widget\n2 surfaces.\n")
        for name in ("alpha", "beta"):
            (directory / f"surfaces/{name}.py").write_text("value = 1\n")
        cli = directory / "widget.py"
        cli.write_text(
            'import argparse\nparser = argparse.ArgumentParser(description="2 surfaces")\n'
        )
        self.git("add", "tools")
        self.git("commit", "-qm", "public surface fixture")
        for case in ("created_untracked", "cli_edit"):
            with self.subTest(case=case):
                self.start(case)
                name = (
                    "tools/agent-widget/surfaces/gamma.py"
                    if case == "created_untracked"
                    else "tools/agent-widget/widget.py"
                )
                body = self.payload(
                    case,
                    "PreToolUse",
                    tool_name="Write",
                    tool_input={"file_path": name},
                )
                ledger.record(body)
                (self.repo / name).write_text(
                    "value = 3\n"
                    if case == "created_untracked"
                    else 'import argparse\nparser = argparse.ArgumentParser(description="9 surfaces")\n'
                )
                ledger.record({**body, "hook_event_name": "PostToolUse"})
                _, manifest = ledger.manifest(ledger.session_key(body))
                if case == "created_untracked":
                    self.assertIn(name, manifest["created_untracked"])
                with patch.object(
                    gate.subprocess, "Popen", wraps=subprocess.Popen
                ) as popen:
                    answer = gate.run(self.payload(case))
                self.assertIn("--check-docs", popen.call_args.args[0])
                self.assertEqual(answer["decision"], "block")
                rule = (
                    "stale-doc-inventory"
                    if case == "created_untracked"
                    else "cli-help-doc-drift"
                )
                self.assertIn(rule, answer["reason"])

    def test_turn_created_scratch_blocks_then_move_to_ignored_directory_clears(self):
        self.start()
        command = "generate-fixture"
        self.tool("a", "PreToolUse", command)
        (self.repo / "debug_tmp.py").write_text("value = 2\n")
        self.tool("a", "PostToolUse", command)
        answer = gate.run(self.payload())
        self.assertEqual(answer["decision"], "block")
        self.assertIn("debug_tmp.py:1", answer["reason"])
        (self.repo / ".dev").mkdir()
        (self.repo / "debug_tmp.py").rename(self.repo / ".dev/debug_tmp.py")
        self.assertEqual(gate.run(self.payload()), {})
        self.assertIsNone(ledger.load_state(ledger.session_key(self.payload())))

    def test_other_sessions_scratch_never_blocks_read_only_session(self):
        self.start("a")
        self.start("b")
        self.tool("b", "PreToolUse", "cat README.md")
        self.write(session="a")
        self.tool("b", "PostToolUse", "cat README.md")
        self.assertEqual(gate.run(self.payload("b")), {})
        self.assertEqual(gate.run(self.payload("a"))["decision"], "block")

    def test_preexisting_untracked_file_is_not_claimed_by_shell(self):
        (self.repo / "debug_tmp.py").write_text("old\n")
        self.start()
        self.tool("a", "PreToolUse", "cat README.md")
        self.tool("a", "PostToolUse", "cat README.md")
        self.assertEqual(gate.run(self.payload()), {})

    def test_read_tool_without_post_event_leaves_no_pending_mutation(self):
        self.start("a")
        self.start("b")
        ledger.record(self.payload("b", "PreToolUse", tool_name="Read", tool_input={"file_path": "README.md"}))
        self.tool("a", "PreToolUse", "generator")
        (self.repo / "debug_tmp.py").write_text("value = 2\n")
        self.tool("a", "PostToolUse", "generator")
        self.assertEqual(gate.run(self.payload("a"))["decision"], "block")

    def test_overlapping_unnamed_shell_output_is_not_attributed(self):
        self.start("a")
        self.start("b")
        self.tool("a", "PreToolUse", "generator-a")
        self.tool("b", "PreToolUse", "generator-b")
        (self.repo / "debug_tmp.py").write_text("value = 2\n")
        self.tool("a", "PostToolUse", "generator-a")
        self.tool("b", "PostToolUse", "generator-b")
        for session in ("a", "b"):
            self.assertEqual(gate.run(self.payload(session)), {})

    def test_overlapping_explicit_redirect_still_has_an_owner(self):
        self.start("a")
        self.start("b")
        self.tool("a", "PreToolUse", "echo value > debug_tmp.py")
        self.tool("b", "PreToolUse", "cat README.md")
        (self.repo / "debug_tmp.py").write_text("value\n")
        self.tool("a", "PostToolUse", "echo value > debug_tmp.py")
        self.tool("b", "PostToolUse", "cat README.md")
        self.assertEqual(gate.run(self.payload("b")), {})
        self.assertEqual(gate.run(self.payload("a"))["decision"], "block")

    def test_read_operand_changed_by_peer_is_not_owned(self):
        self.start("a")
        self.start("b")
        self.tool("b", "PreToolUse", "cat source.py")
        self.write("source.py", session="a")
        self.tool("b", "PostToolUse", "cat source.py")
        _, manifest = ledger.manifest(ledger.session_key(self.payload("b")))
        self.assertFalse(any(manifest.values()))

    def test_cursor_shell_event_names_share_one_tool_boundary(self):
        self.start()
        ledger.record(self.payload(event="preToolUse", tool_name="Shell", tool_input={"command": "generator"}))
        (self.repo / "debug_tmp.py").write_text("value = 2\n")
        ledger.record(self.payload(event="afterShellExecution", command="generator"))
        self.assertEqual(gate.run(self.payload())["decision"], "block")

    def test_cursor_file_event_consumes_its_named_pre_tool_snapshot(self):
        self.start()
        ledger.record(self.payload(event="preToolUse", tool_name="Edit", tool_input={"file_path": "source.py", "new_string": "value = 2"}))
        (self.repo / "source.py").write_text("value = 2\n")
        ledger.record(self.payload(event="afterFileEdit", file_path="source.py"))
        state, manifest = ledger.manifest(ledger.session_key(self.payload()))
        self.assertFalse(state["pending"])
        self.assertIn("source.py", manifest["touched"])

    def test_delete_committed_within_tool_still_checks_docs(self):
        self.start()
        self.tool("a", "PreToolUse", "remove-and-commit")
        self.git("rm", "source.py")
        self.git("commit", "-qm", "remove source")
        self.tool("a", "PostToolUse", "remove-and-commit")
        self.assertIn("README.md:3", gate.run(self.payload())["reason"])

    def test_committed_turn_edits_still_block_stop(self):
        for name in ("source.py", "new_source.py"):
            with self.subTest(path=name):
                self.start()
                baseline = self.git("rev-parse", "HEAD").stdout.decode().strip()
                command = f"generate {name} && git add {name} && git commit -m change"
                self.tool("a", "PreToolUse", command)
                (self.repo / name).write_text("requests.get(url, verify=False)\n")
                self.git("add", name)
                self.git("commit", "-qm", "change")
                self.tool("a", "PostToolUse", command)
                state, manifest = ledger.manifest(ledger.session_key(self.payload()))
                self.assertEqual(manifest["baseline_head"], baseline)
                self.assertNotEqual(baseline, self.git("rev-parse", "HEAD").stdout.decode().strip())
                self.assertIn(name, manifest["touched"])
                self.assertEqual(name in manifest["created_untracked"], name == "new_source.py")
                self.assertEqual(name in state["baseline_tracked"], name == "source.py")
                result = gate.lint(str(self.repo), manifest)
                self.assertEqual(result["checked_files"], 1)
                answer = gate.run(self.payload())
                self.assertEqual(answer["decision"], "block")
                self.assertIn("tls-verification-disabled", answer["reason"])

    def test_commit_in_later_tool_keeps_turn_baseline_and_added_lines(self):
        (self.repo / "source.py").write_text("# TODO: implement legacy\nvalue = 1\n")
        self.git("add", "source.py")
        self.git("commit", "-qm", "legacy fixture")
        self.start()
        body = self.payload(event="PreToolUse", tool_name="Edit", tool_input={"file_path": "source.py"})
        ledger.record(body)
        (self.repo / "source.py").write_text(
            "# TODO: implement legacy\nvalue = 2\nrequests.get(url, verify=False)\n"
        )
        ledger.record({**body, "hook_event_name": "PostToolUse"})
        self.tool("a", "PreToolUse", "git add source.py && git commit -m change")
        self.git("add", "source.py")
        self.git("commit", "-qm", "change")
        self.tool("a", "PostToolUse", "git add source.py && git commit -m change")
        answer = gate.run(self.payload())
        self.assertEqual(answer["decision"], "block")
        self.assertIn("tls-verification-disabled", answer["reason"])
        self.assertNotIn("unfinished-placeholder-stub", answer["reason"])

    def test_first_commit_during_turn_uses_empty_baseline(self):
        self.repo = self.base / "unborn"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "core.hooksPath", str(self.base / "empty-hooks"))
        self.start()
        self.tool("a", "PreToolUse", "generate-and-commit")
        (self.repo / "source.py").write_text("# TODO: implement\n")
        self.git("add", "source.py")
        self.git("commit", "-qm", "first commit")
        self.tool("a", "PostToolUse", "generate-and-commit")
        _, manifest = ledger.manifest(ledger.session_key(self.payload()))
        self.assertIn("baseline_head", manifest)
        self.assertIsNone(manifest["baseline_head"])
        self.assertEqual(manifest["created_untracked"], ["source.py"])
        answer = gate.run(self.payload())
        self.assertEqual(answer["decision"], "block")
        self.assertIn("unfinished-placeholder-stub", answer["reason"])

    def test_preexisting_untracked_committed_in_turn_is_not_new(self):
        (self.repo / "existing.py").write_text("value = 1\n")
        self.start()
        self.tool("a", "PreToolUse", "edit-and-commit")
        (self.repo / "existing.py").write_text("value = 2\n")
        self.git("add", "existing.py")
        self.git("commit", "-qm", "existing file")
        self.tool("a", "PostToolUse", "edit-and-commit")
        _, manifest = ledger.manifest(ledger.session_key(self.payload()))
        self.assertEqual(manifest["touched"], ["existing.py"])
        self.assertEqual(manifest["created_untracked"], [])

    def test_read_only_turn_omits_baseline_and_never_invokes_lint(self):
        self.start()
        self.tool("a", "PreToolUse", "cat source.py")
        self.tool("a", "PostToolUse", "cat source.py")
        _, manifest = ledger.manifest(ledger.session_key(self.payload()))
        self.assertFalse(any(manifest.values()))
        self.assertNotIn("baseline_head", manifest)
        with patch.object(gate, "lint") as lint:
            self.assertEqual(gate.run(self.payload()), {})
        lint.assert_not_called()

    def test_delete_and_rename_check_canonical_document_links(self):
        for command in ("rm source.py", "mv source.py renamed.py"):
            with self.subTest(command=command):
                self.git("checkout", "--", "source.py")
                self.start()
                self.tool("a", "PreToolUse", command)
                if command.startswith("rm"):
                    (self.repo / "source.py").unlink()
                else:
                    (self.repo / "source.py").rename(self.repo / "renamed.py")
                self.tool("a", "PostToolUse", command)
                state, manifest = ledger.manifest(ledger.session_key(self.payload()))
                self.assertIn("source.py", manifest["deleted_or_moved"])
                answer = gate.run(self.payload())
                self.assertEqual(answer["decision"], "block")
                self.assertIn("README.md:3", answer["reason"])

    def test_zero_progress_releases_and_next_prompt_starts_fresh(self):
        self.start()
        self.write()
        first = gate.run(self.payload())
        ledger.record(self.payload(event="UserPromptSubmit", prompt=first["reason"]))
        second = gate.run(self.payload())
        self.assertNotIn("decision", second)
        self.assertIn("no reduction", second["systemMessage"])
        self.start()
        self.write()
        self.assertEqual(gate.run(self.payload())["decision"], "block")

    def test_decreasing_findings_block_only_twice(self):
        self.start()
        for name in ("debug_tmp.py", "debug_probe.py", "debug_check.py"):
            self.write(name)
        first = gate.run(self.payload())
        self.assertIn("block 1/2", first["reason"])
        (self.repo / "debug_tmp.py").unlink()
        self.assertIn("block 2/2", gate.run(self.payload())["reason"])
        (self.repo / "debug_probe.py").unlink()
        self.assertIn("two-block limit", gate.run(self.payload())["systemMessage"])

    def test_cli_failure_is_not_reported_clean(self):
        self.start()
        self.write()
        with patch.object(gate, "lint", side_effect=ValueError("failed")):
            self.assertIn("lint-error", gate.run(self.payload())["reason"])
            self.assertIn("residual", gate.run(self.payload())["systemMessage"])

    def test_fast_no_activity_and_opt_out(self):
        start = time.perf_counter()
        for _ in range(100):
            self.assertEqual(gate.run(self.payload()), {})

        self.assertLess((time.perf_counter() - start) / 100, 0.015)
        self.start()
        self.write()
        with patch.dict(os.environ, {"AGENT_DO_HYGIENE": "0"}):
            self.assertEqual(gate.run(self.payload()), {})

    def test_clean_waiver_receipt_does_not_continue_turn(self):
        for count in (1, 2):
            with self.subTest(count=count):
                self.start()
                body = self.payload(event="PreToolUse", tool_name="Write", tool_input={"file_path": "source.py"})
                ledger.record(body)
                (self.repo / "source.py").write_text(
                    "# hygiene-allow: tls-verification-disabled -- Deliberate scanner fixture.\n"
                    "requests.get(url, verify=False)\n" * count)
                ledger.record({**body, "hook_event_name": "PostToolUse"})
                answer = gate.run(self.payload())
                self.assertNotIn("decision", answer)
                self.assertNotIn("followup_message", answer)
                for line in range(1, count * 2, 2):
                    self.assertIn(
                        f"source.py:{line} [tls-verification-disabled] Deliberate scanner fixture.",
                        answer["systemMessage"],
                    )
                self.assertIsNone(ledger.load_state(ledger.session_key(body)))

    def test_many_clean_waivers_emit_only_bounded_summary(self):
        for count in (3, 20):
            with self.subTest(count=count):
                self.start()
                for name, lines in (("source.py", count - 1), ("second.py", 1)):
                    body = self.payload(event="PreToolUse", tool_name="Write", tool_input={"file_path": name})
                    ledger.record(body)
                    (self.repo / name).write_text(
                        "# hygiene-allow: tls-verification-disabled -- Deliberate scanner fixture.\n"
                        "requests.get(url, verify=False)\n" * lines)
                    ledger.record({**body, "hook_event_name": "PostToolUse"})
                _, manifest = ledger.manifest(ledger.session_key(body))
                full = gate.lint(str(self.repo), manifest)
                self.assertEqual(len(full["waivers"]), count)
                answer = gate.run(self.payload())
                self.assertEqual(answer, {"systemMessage": (
                    f"{ledger.GATE_MARKER}: clean ({count} attributed waivers across 2 files)"
                )})
                self.assertLessEqual(len(answer["systemMessage"]), 160)
                self.assertNotIn("\n", answer["systemMessage"])
                self.assertIsNone(ledger.load_state(ledger.session_key(body)))

    def test_metadata_only_tracked_workflow_touches_have_no_receipt(self):
        paths = (".handoff/history.md", ".manna/issues.jsonl")
        token = "ghp_" + "A" * 36
        for name in paths:
            path = self.repo / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps({"fixture": token}) + "\n")
        (self.repo / ".hygiene.yaml").write_text(
            "waivers:\n  - rule: secret-literal\n    path: '*'\n"
            "    reason: Deliberate historical scanner fixture.\n")
        self.git("add", *paths, ".hygiene.yaml")
        self.git("commit", "-qm", "historical fixtures")
        self.start()
        command = "touch -t 202001010000 " + " ".join(paths)
        self.tool("a", "PreToolUse", command)
        subprocess.run(command.split(), cwd=self.repo, check=True)
        self.tool("a", "PostToolUse", command)
        _, manifest = ledger.manifest(ledger.session_key(self.payload()))
        self.assertEqual(set(manifest["touched"]), set(paths))
        result = gate.lint(str(self.repo), manifest)
        self.assertEqual(result["checked_files"], 0)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["waivers"], [])
        self.assertEqual(gate.run(self.payload()), {})
        # Explicit lint and audit still expose the historical waiver details.
        for mode in (("lint", *paths), ("audit",)):
            output = subprocess.run(
                [str(ROOT / "agent-do"), "hygiene", *mode, "--json"],
                cwd=self.repo, capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(json.loads(output.stdout)["waivers"]), 2)

    def test_turn_manifest_keeps_changed_new_and_deleted_paths_in_scope(self):
        token = "ghp_" + "A" * 36
        original = ("# hygiene-allow-file: secret-literal -- Deliberate scanner fixture.\n"
                    + token + "\n")
        (self.repo / "history.txt").write_text(original)
        self.git("add", "history.txt")
        self.git("commit", "-qm", "historical fixture")
        self.start()
        for kind in ("changed", "created_untracked", "deleted_or_moved", "untracked"):
            with self.subTest(kind=kind):
                name = "new.txt" if kind == "untracked" else "history.txt"
                (self.repo / name).write_text(original + ("changed\n" if kind == "changed" else ""))
                manifest = {"touched": [name], "created_untracked": [], "deleted_or_moved": []}
                if kind in ("created_untracked", "deleted_or_moved"):
                    manifest[kind] = [name]
                result = gate.lint(str(self.repo), manifest)
                self.assertEqual(result["findings"], [])
                self.assertEqual(len(result["waivers"]), 1)
                self.assertEqual(result["checked_files"], 1)

    def test_unchanged_canonical_doc_still_checks_links(self):
        (self.repo / "README.md").write_text("# Fixture\n\n[Missing](missing.py)\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "broken historical link")
        self.start()
        result = gate.lint(str(self.repo), {
            "touched": ["README.md"], "created_untracked": [], "deleted_or_moved": [],
        })
        self.assertEqual(result["checked_files"], 0)
        self.assertTrue(any(f["path"] == "README.md" for f in result["findings"]))

    def test_turn_manifest_compares_symlink_kind_and_target_bytes(self):
        link = self.repo / "fixture-link"
        link.symlink_to("source.py")
        self.git("add", "fixture-link")
        self.git("commit", "-qm", "link fixture")
        self.start()
        manifest = {"touched": [link.name], "created_untracked": [], "deleted_or_moved": []}
        self.assertEqual(gate.lint(str(self.repo), manifest)["checked_files"], 0)
        link.unlink()
        link.symlink_to("README.md")
        self.assertEqual(gate.lint(str(self.repo), manifest)["checked_files"], 1)
        link.unlink()
        link.write_text("source.py")
        self.assertEqual(gate.lint(str(self.repo), manifest)["checked_files"], 1)

    def test_turn_manifest_does_not_confuse_lossy_decoding_with_equal_bytes(self):
        file = self.repo / "fixture.txt"
        file.write_bytes(b"\xff")
        self.git("add", file.name)
        self.git("commit", "-qm", "byte fixture")
        self.start()
        file.write_bytes(b"\xfe")
        result = gate.lint(str(self.repo), {
            "touched": [file.name], "created_untracked": [], "deleted_or_moved": [],
        })
        self.assertEqual(result["checked_files"], 1)

    def test_codex_session_start_installs_guard_only_in_git_without_opt_out(self):
        for toplevel, enabled, expected in ((self.repo, "1", 1), (None, "1", 0), (self.repo, "0", 0)):
            with patch.object(codex_start, "read_payload", return_value={"cwd": str(self.repo)}), \
                 patch.object(codex_start, "resolve_agent_do", return_value=str(ROOT / "agent-do")), \
                 patch.object(codex_start, "git_toplevel", return_value=toplevel), \
                 patch.object(codex_start, "zpc_autoinit"), \
                 patch.object(codex_start, "bootstrap", return_value=""), \
                 patch.object(codex_start, "coord", return_value=""), \
                 patch.object(codex_start, "frontend_context", return_value=""), \
                 patch.object(codex_start, "run_capture") as run, \
                 patch.dict(os.environ, {"AGENT_DO_HYGIENE": enabled}), contextlib.redirect_stdout(io.StringIO()):
                codex_start.main()
            self.assertEqual(run.call_count, expected)
            if expected:
                self.assertEqual(run.call_args.args[0][-3:], ["hygiene", "guard", "install"])

    def test_no_identity_does_not_share_a_cwd_ledger(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ledger.session_key({"cwd": str(self.repo)}))

    def test_patch_and_namespaced_tools_record_both_move_paths(self):
        self.start()
        body = self.payload(event="PreToolUse", tool_name="functions.apply_patch",
                            tool_input="*** Begin Patch\n*** Update File: source.py\n*** Move to: renamed.py\n*** End Patch")
        ledger.record(body)
        (self.repo / "source.py").rename(self.repo / "renamed.py")
        ledger.record({**body, "hook_event_name": "PostToolUse"})
        _, manifest = ledger.manifest(ledger.session_key(body))
        self.assertIn("renamed.py", manifest["touched"])
        self.assertIn("source.py", manifest["deleted_or_moved"])

    def test_seven_runtime_stop_payloads_reach_real_gate(self):
        self.check_seven_runtime_stop_payloads()

    def test_seven_runtime_stop_payloads_reach_architectural_review(self):
        import ai_router
        from test_first_principles_review import BLOCK, response
        with patch.object(ai_router, "ai_requested", return_value=True), patch.object(ai_router, "llm_call", return_value=response(BLOCK)) as call:
            self.check_seven_runtime_stop_payloads(review_mode=True)
            self.assertEqual(call.call_count, 7)

    def check_seven_runtime_stop_payloads(self, review_mode=False):
        def only_hygiene(root, name, seconds, payload, cwd, env):
            if name == "agent-do-hygiene-stop-gate.py":
                return gate.run(payload)
            return {}

        for runtime in (
            "claude",
            "codex",
            "cursor",
            "agy",
            "opencode",
            "droid",
            "T-amp",
        ):
            with self.subTest(runtime=runtime):
                self.start(runtime)
                if review_mode:
                    self.review_edit(session=runtime)
                else:
                    self.write(session=runtime)
                if runtime in {"claude", "codex", "cursor"}:
                    payload = self.payload(
                        runtime, "stop" if runtime == "cursor" else "Stop"
                    )
                    if runtime == "cursor":
                        payload["conversation_id"] = payload.pop("session_id")
                        payload["workspace_roots"] = [payload.pop("cwd")]
                    answer = gate.run(payload)
                    self.assertEqual(answer["decision"], "block")
                    if runtime == "cursor":
                        self.assertIn("followup_message", answer)
                elif runtime == "agy":
                    with patch.object(agy, "run_script", side_effect=only_hygiene):
                        answer = agy.run(
                            ROOT,
                            "Stop",
                            {"terminationReason": "NO_TOOL_CALL"},
                            runtime,
                            self.repo,
                            dict(os.environ),
                            None,
                            {},
                        )
                        self.assertEqual(answer["decision"], "continue")
                        release = agy.run(
                            ROOT,
                            "Stop",
                            {
                                "terminationReason": "NO_TOOL_CALL",
                                "continuationActive": True,
                            },
                            runtime,
                            self.repo,
                            dict(os.environ),
                            None,
                            {},
                        )
                        self.assertNotEqual((release or {}).get("decision"), "continue")
                elif runtime == "droid":
                    with (
                        patch.object(
                            hook_runner, "run_script", side_effect=only_hygiene
                        ),
                        patch.object(
                            droid,
                            "identity_updates",
                            return_value={"AGENT_DO_COORD_SESSION": runtime},
                        ),
                    ):
                        answer = droid.run("Stop", self.payload(runtime), ROOT)
                        self.assertEqual(answer["decision"], "block")
                elif runtime == "T-amp":
                    with (
                        patch.object(
                            hook_runner, "run_script", side_effect=only_hygiene
                        ),
                        patch.object(amp, "pulse"),
                        patch.object(amp, "child_env", return_value=dict(os.environ)),
                    ):
                        answer = amp.handle(
                            "Stop",
                            {
                                "sessionID": runtime,
                                "cwd": str(self.repo),
                                "outcome": "succeeded",
                            },
                        )
                        self.assertIn("continue", answer)
                        self.assertTrue(answer["hygieneContinuation"])
                else:
                    with (
                        patch.object(
                            hook_runner, "run_script", side_effect=only_hygiene
                        ),
                        patch.object(opencode, "pulse"),
                        patch.object(
                            opencode, "child_env", return_value=dict(os.environ)
                        ),
                    ):
                        answer = opencode.handle(
                            "Stop",
                            {
                                "sessionID": runtime,
                                "cwd": str(self.repo),
                                "outcome": "succeeded",
                            },
                        )
                        self.assertIn("continue", answer)
                if not review_mode:
                    (self.repo / "debug_tmp.py").unlink()

    def test_codex_recorder_executes_canonical_ledger(self):
        command = [sys.executable, str(ROOT / "hooks/codex/agent-do-touch-ledger.py")]
        payload = self.payload("codex-hook", "UserPromptSubmit", prompt="build")
        subprocess.run(command, input=json.dumps(payload), text=True, check=True)
        (self.repo / "debug_tmp.py").write_text("value = 2\n")
        payload.update(hook_event_name="PostToolUse", tool_name="functions.apply_patch",
                       tool_input="*** Add File: debug_tmp.py\n+value = 2")
        subprocess.run(command, input=json.dumps(payload), text=True, check=True)
        self.assertIn("debug_tmp.py", gate.run(self.payload("codex-hook"))["reason"])

    def test_runtime_adapters_record_shell_boundaries(self):
        real_runner = hook_runner.run_script

        def recorder_only(root, name, seconds, payload, cwd, env):
            if name == "agent-do-touch-ledger.py":
                return real_runner(root, name, seconds, payload, cwd, env)
            return {}

        for runtime in ("agy", "opencode"):
            with self.subTest(runtime=runtime):
                self.start(runtime)
                if runtime == "agy":
                    def call(event):
                        return agy.run(ROOT, event, {"toolCall": {"name": "run_command", "args": {"CommandLine": "generator"}}},
                                       runtime, self.repo, dict(os.environ), None, {})
                    manager = patch.object(agy, "run_script", side_effect=recorder_only)
                else:
                    def call(event):
                        return opencode.handle(event, {"sessionID": runtime, "cwd": str(self.repo), "tool": "shell", "input": {"command": "generator"}})
                    manager = patch.object(hook_runner, "run_script", side_effect=recorder_only)
                with manager, patch.object(opencode, "pulse"), patch.object(opencode, "child_env", return_value=dict(os.environ)):
                    call("PreToolUse")
                    (self.repo / "debug_tmp.py").write_text("value = 2\n")
                    call("PostToolUse")
                self.assertIn("debug_tmp.py", gate.run(self.payload(runtime))["reason"])
                (self.repo / "debug_tmp.py").unlink()

    def test_antigravity_continuation_prompt_does_not_reset_progress(self):
        def shared(root, name, seconds, payload, cwd, env):
            if name == "agent-do-touch-ledger.py":
                ledger.record(payload)
            if name == "agent-do-hygiene-stop-gate.py":
                return gate.run(payload)
            return {}

        def call(event, **payload):
            return agy.run(ROOT, event, payload, "a", self.repo, dict(os.environ), None, {})

        with patch.object(agy, "run_script", side_effect=shared):
            call("PreInvocation", lastUserInput="build", invocationNum=0)
            self.write("debug_tmp.py")
            self.write("debug_check.py")
            self.assertIn("block 1/2", call("Stop", terminationReason="NO_TOOL_CALL")["reason"])
            call("PreInvocation", lastUserInput="build", invocationNum=0)
            (self.repo / "debug_tmp.py").unlink()
            self.assertIn("block 2/2", call("Stop", terminationReason="NO_TOOL_CALL", continuationActive=True)["reason"])
            call("PreInvocation", lastUserInput="build", invocationNum=0)
            answer = call("Stop", terminationReason="NO_TOOL_CALL", continuationActive=True)
            self.assertNotIn("decision", answer)
            self.assertIn("two-block limit", json.dumps(answer))


if __name__ == "__main__":
    unittest.main()

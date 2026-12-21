#!/usr/bin/env python3
"""Execute the prose hook and real deai CLI in isolated filesystem fixtures.

No installer, live hook configuration, app, or host session is started.
Failure injection covers the CLI boundary separately from real lint receipts.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(ROOT / "lib"))
HOOK = ROOT / "hooks/claude/agent-do-prose-lint.py"
STOP_HOOK = ROOT / "hooks/claude/agent-do-prose-stop-gate.py"
spec = importlib.util.spec_from_file_location("prose_lint_hook", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
stop_spec = importlib.util.spec_from_file_location("prose_stop_gate", STOP_HOOK)
stop_hook = importlib.util.module_from_spec(stop_spec)
stop_spec.loader.exec_module(stop_hook)
import prose_turn_ledger as ledger  # noqa: E402


class ProseLintHookTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.env = dict(
            os.environ,
            AGENT_DO_HOME=str(self.root / "agent-home"),
            AGENT_DO_REPO=str(ROOT),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.env.pop("AGENT_DO_PROSE_LINT", None)

    def payload(
        self,
        name="README.md",
        content="It is worth noting that the gate opened.\n",
        tool="Write",
    ):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return {
            "hook_event_name": "PostToolUse",
            "session_id": "prose-hook-fixture",
            "cwd": str(self.project),
            "tool_name": tool,
            "tool_input": {"file_path": str(path), "content": content},
        }

    def invoke(self, payload, *, raw=None, env=None):
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload) if raw is None else raw,
            cwd=self.root,
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def context(self, result):
        self.assertEqual(set(result), {"hookSpecificOutput"})
        output = result["hookSpecificOutput"]
        self.assertEqual(set(output), {"hookEventName", "additionalContext"})
        self.assertEqual(output["hookEventName"], "PostToolUse")
        return output["additionalContext"]

    def in_process(self, payload):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            hook.run(payload)
        return json.loads(stdout.getvalue()) if stdout.getvalue().strip() else {}

    def test_write_calls_real_deai_and_preserves_file(self):
        payload = self.payload(
            content="# Note\n\nIt is worth noting that the gate opened.\n"
        )
        path = Path(payload["tool_input"]["file_path"])
        before = path.read_bytes()
        message = self.context(self.invoke(payload))
        self.assertIn("README.md (register: default)", message)
        self.assertIn("3:1", message)
        self.assertIn("agent-do deai lint", message)
        self.assertIn("before finishing", message)
        self.assertEqual(path.read_bytes(), before)

    def test_edit_uses_saved_document_and_real_file_locations(self):
        payload = self.payload(
            content="The gate opened.\n\nIt is worth noting that rain fell.\n",
            tool="Edit",
        )
        payload["tool_input"] = {
            "file_path": payload["tool_input"]["file_path"],
            "old_string": "rain stopped",
            "new_string": "rain fell",
        }
        message = self.context(self.invoke(payload))
        self.assertIn("3:1", message)
        path = Path(payload["tool_input"]["file_path"])
        path.write_text("The gate opened.\n", encoding="utf-8")
        payload["tool_input"]["new_string"] = (
            "It is worth noting that this is stale input."
        )
        self.assertEqual(self.invoke(payload), {})

    def test_context_windows_deduplicate_and_require_whole_sentence_rewrites(self):
        text = "Before. We delve and delve. After."
        message = self.context(self.invoke(self.payload(content=text)))
        self.assertEqual(message.count(f"context: {text}"), 1)
        self.assertIn("1:12 'delve'", message)
        self.assertIn("1:22 'delve'", message)
        self.assertIn(hook.REWRITE_GUIDANCE, message)
        for instruction in ("3-sentence", "whole sentences or paragraphs", "1-2 sharpest nouns",
                            "subject-verb", "Do not patch", "as well as", "alongside",
                            "along with", "together with", "A and B and C"):
            self.assertIn(instruction, message)

    def test_pool_unsupported_retries_only_the_rejected_option(self):
        paths = [self.project / "a.md", self.project / "b.md"]
        clean = {"schema": "deai-result-v1", "success": True, "command": "lint",
                 "register": "auto", "clean": True,
                 "files": [{"path": str(p), "findings": [], "clean": True} for p in paths]}
        with patch.object(hook.subprocess, "Popen") as popen:
            process = popen.return_value.__enter__.return_value
            process.communicate.side_effect = [
                (json.dumps({"success": False, "error": "unrecognized arguments: --pool"}), None),
                (json.dumps(clean), None),
            ]
            type(process).returncode = unittest.mock.PropertyMock(side_effect=[2, 0])
            results = hook.lint_paths(paths, time.monotonic() + 5, pool=True)
        self.assertTrue(all(result["clean"] for result in results))
        commands = [call.args[0] for call in popen.call_args_list]
        self.assertEqual(len(commands), 2)
        self.assertIn("--pool", commands[0])
        self.assertEqual([arg for arg in commands[0] if arg != "--pool"], commands[1])

    def test_pool_runtime_failure_does_not_silently_switch_to_individual_lint(self):
        paths = [self.project / "a.md", self.project / "b.md"]
        for error in ("cannot read chapter", "unrecognized arguments: --other"):
            with self.subTest(error=error), patch.object(hook, "_run_deai", return_value=(
                    2, json.dumps({"success": False, "error": error}))) as run:
                results = hook.lint_paths(paths, time.monotonic() + 5, pool=True)
                self.assertTrue(all(result.get("error") for result in results))
                run.assert_called_once()

    def test_edit_keeps_code_fence_and_frontmatter_context(self):
        text = '---\nexample: "it is worth noting"\n---\n\n```text\nit is worth noting\n```\nThe gate opened.\n'
        payload = self.payload(content=text, tool="Edit")
        payload["tool_input"]["new_string"] = "it is worth noting"
        self.assertEqual(self.invoke(payload), {})

    def test_every_revision_is_checked_without_a_session_cooldown(self):
        payload = self.payload(tool="MultiEdit")
        self.context(self.invoke(payload))
        path = Path(payload["tool_input"]["file_path"])
        path.write_text("The gate opened.\n", encoding="utf-8")
        self.assertEqual(self.invoke(payload), {})
        path.write_text(payload["tool_input"]["content"], encoding="utf-8")
        self.context(self.invoke(payload))

    def test_drafts_select_real_essay_policy_while_docs_keep_technical_language(self):
        for name, flagged in (("docs/design.md", False), ("drafts/design.md", True)):
            with self.subTest(name=name):
                result = self.invoke(
                    self.payload(name, "The architecture is structural.\n")
                )
                if flagged:
                    self.assertIn("register: all", self.context(result))
                else:
                    self.assertEqual(result, {})

    def test_other_register_directories(self):
        for name, register in (
            ("essays/a.markdown", "all"),
            ("email/a.txt", "email"),
            ("emails/a.rst", "email"),
            ("product-answers/a.md", "product-answer"),
            ("product_answers/a.MD", "product-answer"),
            ("drafts/emails/a.md", "email"),
        ):
            with self.subTest(name=name):
                self.assertIn(
                    f"register: {register}",
                    self.context(self.invoke(self.payload(name))),
                )

    def test_relative_path_with_spaces_and_nested_working_directory(self):
        payload = self.payload(
            "drafts/- quoted ' draft.md", "The architecture is structural.\n"
        )
        payload["cwd"] = str(self.project / "drafts")
        payload["tool_input"]["file_path"] = "- quoted ' draft.md"
        message = self.context(self.invoke(payload))
        self.assertIn("register: all", message)
        self.assertIn("- quoted ' draft.md", message)

    def test_source_and_generated_paths_never_invoke_deai(self):
        for name in (
            "drafts/a.py",
            "drafts/a.ts",
            "drafts/a.json",
            "drafts/a.yaml",
            "drafts/a.mdx",
            "node_modules/a.md",
            ".git/a.md",
            ".venv/a.txt",
            "vendor/a.md",
            "build/a.md",
        ):
            with self.subTest(name=name), patch.object(hook, "lint") as lint:
                self.assertEqual(self.in_process(self.payload(name)), {})
                lint.assert_not_called()

    def test_symlink_to_code_does_not_treat_source_as_prose(self):
        target = self.project / "source.py"
        target.write_text("it is worth noting", encoding="utf-8")
        alias = self.project / "source.md"
        alias.symlink_to(target)
        payload = {
            "tool_name": "Write",
            "cwd": str(self.project),
            "tool_input": {"file_path": str(alias)},
        }
        self.assertEqual(self.invoke(payload), {})

    def test_other_events_and_failed_tools_are_silent(self):
        payload = self.payload()
        for overrides in (
            {"hook_event_name": "PreToolUse"},
            {"tool_name": "Bash"},
            {"tool_response": {"is_error": True}},
            {"tool_response": {"success": False}},
        ):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.invoke({**payload, **overrides}), {})

    def test_disabled_and_malformed_inputs_are_silent(self):
        self.assertEqual(
            self.invoke(self.payload(), env={**self.env, "AGENT_DO_PROSE_LINT": "0"}),
            {},
        )
        for raw in (
            "",
            "{invalid",
            "null",
            "[]",
            '"text"',
            "{}",
            '{"tool_name":"Write","tool_input":7}',
            '{"tool_name":"Edit","tool_input":{"file_path":4}}',
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.invoke(None, raw=raw), {})

    def test_missing_file_is_reported_unchecked(self):
        payload = {
            "tool_name": "Edit",
            "cwd": str(self.project),
            "tool_input": {"file_path": "missing.md"},
        }
        message = self.context(self.invoke(payload))
        self.assertIn("remains unchecked", message)
        self.assertIn("agent-do deai lint", message)

    def test_linter_errors_are_advisory_and_do_not_echo_source(self):
        payload = self.payload()
        for failure in (
            OSError("private content"),
            ValueError("private content"),
            KeyError("private content"),
            TypeError("private content"),
        ):
            with (
                self.subTest(failure=type(failure)),
                patch.object(hook, "lint", side_effect=failure),
            ):
                message = self.context(self.in_process(payload))
                self.assertIn("remains unchecked", message)
                self.assertNotIn("private content", message)

    def test_invalid_cli_results_are_never_clean(self):
        path = self.project / "a.md"
        good = {
            "schema": "deai-result-v1",
            "success": True,
            "command": "lint",
            "register": "default",
            "clean": True,
            "files": [{"path": str(path), "clean": True, "findings": []}],
        }
        cases = [
            (2, json.dumps(good)),
            (0, "bad JSON"),
            (0, "{}"),
            (0, json.dumps({**good, "success": False})),
            (0, json.dumps({**good, "register": "essay"})),
            (0, json.dumps({**good, "clean": False})),
            (1, json.dumps(good)),
            (
                0,
                json.dumps(
                    {
                        **good,
                        "files": [{"path": "other.md", "clean": True, "findings": []}],
                    }
                ),
            ),
        ]
        for code, stdout in cases:
            with (
                self.subTest(code=code, stdout=stdout),
                patch.object(hook.subprocess, "Popen") as popen,
            ):
                process = popen.return_value.__enter__.return_value
                process.returncode = code
                process.communicate.return_value = (stdout, None)
                with self.assertRaises(ValueError):
                    hook.lint(path, "default")

    def test_timeout_kills_and_reaps_only_the_owned_process_group(self):
        with (
            patch.object(hook.subprocess, "Popen") as popen,
            patch.object(hook.os, "killpg") as killpg,
        ):
            process = popen.return_value.__enter__.return_value
            process.pid = 23456
            process.communicate.side_effect = [
                subprocess.TimeoutExpired("deai", 3),
                ("", None),
            ]
            with self.assertRaisesRegex(ValueError, "time budget"):
                hook.lint(self.project / "a.md", "default")
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            killpg.assert_called_once_with(process.pid, hook.signal.SIGKILL)
            self.assertEqual(process.communicate.call_count, 2)

    def test_untruncated_multi_rule_feedback_anchors_and_poisson_cut_deltas(self):
        payload = self.payload(
            content="\n".join(["Delve into this robust, seamless tapestry."] * 3)
        )
        message = self.context(self.invoke(payload))
        self.assertIn("1:1 'Delve'", message)
        self.assertIn("2:1 'Delve'", message)
        self.assertIn("3:1 'Delve'", message)

        findings = [
            {
                "rule": f"tier1-rule-{n}",
                "tier": 1,
                "label": f"tell-{n}",
                "count": 1,
                "occurrences": [
                    {
                        "line": n + 1,
                        "column": 1,
                        "anchor": f"page 2:line {n + 1}",
                        "text": f"phrase-{n}",
                    }
                ],
            }
            for n in range(8)
        ]
        findings.append(
            {
                "rule": "ai-word-bank",
                "tier": 2,
                "label": "statistical AI word bank",
                "count": 44,
                "cuts_needed": 10,
                "rate_per_10k": 220.0,
                "effective_ceiling_per_10k": 145.0,
                "bank": {
                    "members_used": {"framework": 7},
                    "repeat_cuts_needed": {"framework": 4},
                },
                "occurrences": [
                    {
                        "line": 12,
                        "column": 5,
                        "anchor": "page 2:line 12",
                        "text": "framework",
                    },
                    {
                        "line": 19,
                        "column": 3,
                        "anchor": "page 3:line 4",
                        "text": "framework",
                    },
                ],
            }
        )
        waivers = [
            {
                "rule": "architecture",
                "line": 8,
                "reason": "literal compiler architecture section",
            }
        ]
        rendered = hook.render(
            "dossier.pdf",
            "briefing",
            findings,
            "agent-do deai lint dossier.pdf",
            waivers,
        )
        self.assertNotIn("additional rules flagged", rendered)
        for n in range(8):
            self.assertIn(f"[tier1-rule-{n}]", rendered)
            self.assertIn(f"page 2:line {n + 1}", rendered)
        self.assertIn("cut at least 10 of 44", rendered)
        self.assertIn(
            'reduce "framework" (7x): cut 4 at page 2:line 12, page 3:line 4',
            rendered,
        )
        self.assertIn("Waived by inline deai-allow directives:", rendered)
        self.assertIn(
            "[architecture] line 8: literal compiler architecture section", rendered
        )

    def test_install_spec_registers_prose_lint_and_stop_gate(self):
        source = (ROOT / "install.sh").read_text(encoding="utf-8")
        specs = re.search(r"CLAUDE_SETTINGS_SPECS=\(\n.*?\n\)", source, re.S).group(0)
        stream = re.search(
            r"^claude_settings_stream\(\) \{\n.*?^\}", source, re.S | re.M
        ).group(0)
        result = subprocess.run(
            ["bash", "-c", specs + "\n" + stream + "\nclaude_settings_stream"],
            env={**self.env, "CLAUDE_HOOKS_DIR": str(self.root / "hook fixtures")},
            capture_output=True,
            text=True,
            check=True,
        )
        lint_rows = [
            row.split("|") for row in result.stdout.splitlines() if HOOK.name in row
        ]
        self.assertEqual(len(lint_rows), 2)
        by_event = {row[0]: row for row in lint_rows}
        self.assertEqual(set(by_event), {"UserPromptSubmit", "PostToolUse"})
        self.assertEqual(int(by_event["UserPromptSubmit"][-1]), 5)
        self.assertEqual(
            set(by_event["PostToolUse"][1:-2]), {"Write", "Edit", "MultiEdit", "Bash"}
        )
        self.assertEqual(
            by_event["PostToolUse"][-2], str(self.root / "hook fixtures" / HOOK.name)
        )
        self.assertEqual(int(by_event["PostToolUse"][-1]), 10)
        self.assertGreater(int(by_event["PostToolUse"][-1]), hook.DEAI_TIMEOUT_SECONDS)

        stop_rows = [
            row.split("|")
            for row in result.stdout.splitlines()
            if STOP_HOOK.name in row
        ]
        self.assertEqual(len(stop_rows), 1)
        self.assertEqual(stop_rows[0][0], "Stop")
        self.assertEqual(
            stop_rows[0][-2], str(self.root / "hook fixtures" / STOP_HOOK.name)
        )
        self.assertEqual(int(stop_rows[0][-1]), 30)


class ProseTurnLedgerAndStopGateTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name).resolve()
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.agent_home = self.root / "agent-home"
        self.env = dict(
            os.environ,
            AGENT_DO_HOME=str(self.agent_home),
            AGENT_DO_REPO=str(ROOT),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.env.pop("AGENT_DO_PROSE_LINT", None)

    def call_hook(self, script: Path, payload: dict, env: dict | None = None) -> dict:
        proc = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            cwd=self.project,
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def write_turn(self, texts):
        payload = {"session_id": "context-pool-turn", "cwd": str(self.project)}
        self.call_hook(HOOK, {**payload, "hook_event_name": "UserPromptSubmit"})
        paths = []
        for i, text in enumerate(texts):
            path = self.project / "drafts" / f"chapter-{i + 1}.md"
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
            self.call_hook(HOOK, {**payload, "hook_event_name": "PostToolUse", "tool_name": "Write",
                                  "tool_input": {"file_path": str(path), "content": text}})
            paths.append(path)
        return paths, self.call_hook(STOP_HOOK, {**payload, "hook_event_name": "Stop"})

    @staticmethod
    def chapter(prefix):
        remaining = 1200 - len(prefix.split())
        sentence = "The rain fell on the road. "
        return prefix + sentence * (remaining // 6) + "word " * (remaining % 6)

    def test_stop_context_and_whole_sentence_guidance(self):
        text = "Before. We delve and delve. After."
        _, result = self.write_turn([text])
        self.assertEqual(result.get("decision"), "block", result)
        reason = result["reason"]
        self.assertEqual(reason.count(f"context: {text}"), 1)
        self.assertIn("1:12 'delve'", reason)
        self.assertIn("1:22 'delve'", reason)
        self.assertIn(hook.REWRITE_GUIDANCE, reason)
        self.assertNotIn("--pool", reason)

    def test_stop_pools_ten_chapters_with_four_total_triads_cleanly(self):
        chapters = [self.chapter("alpha, beta, and gamma. " * n) for n in [2, 2] + [0] * 8]
        self.assertEqual([len(text.split()) for text in chapters], [1200] * 10)
        _, result = self.write_turn(chapters)
        self.assertEqual(result, {})

    def test_stop_pools_fifteen_chapters_with_distributed_glue(self):
        chapters = [self.chapter("as well as ") for _ in range(15)]
        self.assertEqual(sum(len(text.split()) for text in chapters), 18000)
        paths, result = self.write_turn(chapters)
        self.assertEqual(result.get("decision"), "block", result)
        reason = result["reason"]
        self.assertIn("Pool-wide: 15 hits across 18000 words; cuts_needed=11", reason)
        self.assertIn("cut 11 total across the turn's chapters, not per file", reason)
        command = reason.split("Re-verify with: `", 1)[1].split("`", 1)[0]
        self.assertIn("--pool", shlex.split(command))
        for path in paths:
            self.assertIn(str(path), shlex.split(command))

    def test_stop_reverify_keeps_clean_chapters_in_the_pool(self):
        paths, result = self.write_turn(["Before. We delve. After.", "The rain fell."])
        self.assertEqual(result.get("decision"), "block", result)
        command = result["reason"].split("Re-verify with: `", 1)[1].split("`", 1)[0]
        self.assertEqual(shlex.split(command), ["agent-do", "deai", "lint", *map(str, paths),
                                               "--register", "auto", "--pool"])

    def test_shell_written_markdown_and_external_out_dir_caught_at_stop(self):
        session = "session-shell-turn"
        self.assertEqual(
            self.call_hook(
                HOOK,
                {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": session,
                    "cwd": str(self.project),
                    "prompt": "build brief",
                },
            ),
            {},
        )
        ext_dir = self.root / "external-deliverables"
        ext_dir.mkdir()
        gen = self.project / "gen_brief.py"
        gen.write_text("# generator\n", encoding="utf-8")
        out_md = self.project / "brief.md"
        out_md.write_text(
            "# Brief\n\nIt is worth noting that we delve into a seamless tapestry.\n",
            encoding="utf-8",
        )
        ext_md = ext_dir / "memo.md"
        ext_md.write_text(
            "# Memo\n\nMoreover, this robust landscape is pivotal.\n", encoding="utf-8"
        )

        self.call_hook(
            HOOK,
            {
                "hook_event_name": "PostToolUse",
                "session_id": session,
                "cwd": str(self.project),
                "tool_name": "Bash",
                "tool_input": {
                    "command": f"python3 gen_brief.py > brief.md && python3 gen_brief.py --out {shlex.quote(str(ext_dir))}"
                },
            },
        )
        stop_out = self.call_hook(
            STOP_HOOK,
            {"hook_event_name": "Stop", "session_id": session, "cwd": str(self.project)},
        )
        self.assertEqual(stop_out.get("decision"), "block", stop_out)
        reason = stop_out.get("reason", "")
        self.assertIn("brief.md", reason)
        self.assertIn("memo.md", reason)
        self.assertIn("[worth-noting]", reason)

    def test_preexisting_dirty_docs_and_sibling_agent_sessions_are_ignored(self):
        preexisting = self.project / "already_dirty.md"
        preexisting.write_text(
            "It is worth noting that we delve into a seamless tapestry.\n",
            encoding="utf-8",
        )
        time.sleep(0.02)

        self.call_hook(
            HOOK,
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "agent-A",
                "cwd": str(self.project),
                "prompt": "inspect code",
            },
        )
        self.call_hook(
            HOOK,
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "agent-B",
                "cwd": str(self.project),
                "prompt": "write notes",
            },
        )
        sibling_doc = self.project / "agent_b_notes.md"
        sibling_doc.write_text(
            "It is worth noting that agent B wrote a tapestry.\n", encoding="utf-8"
        )
        self.call_hook(
            HOOK,
            {
                "hook_event_name": "PostToolUse",
                "session_id": "agent-B",
                "cwd": str(self.project),
                "tool_name": "Write",
                "tool_input": {
                    "file_path": str(sibling_doc),
                    "content": sibling_doc.read_text(encoding="utf-8"),
                },
            },
        )

        stop_a = self.call_hook(
            STOP_HOOK,
            {"hook_event_name": "Stop", "session_id": "agent-A", "cwd": str(self.project)},
        )
        self.assertEqual(
            stop_a,
            {},
            f"Session A was hijacked by pre-existing or sibling prose: {stop_a}",
        )

        with patch.dict(os.environ, self.env):
            self.assertEqual(
                ledger.discover_turn_documents("never-started", str(self.project)), []
            )

    def test_runtime_logs_and_uploads_never_enter_prose_turn_ledger(self):
        with patch.dict(os.environ, self.env):
            ledger.mark_turn_start("runtime-paths", str(self.project), "inspect output")
            for folder in (".system_generated", ".user_uploaded"):
                for base in (self.project, self.root / "external"):
                    path = base / folder / "steps/1/output.txt"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("It is worth noting that these are runtime logs.\n")
                    ledger.record_tool_activity(
                        "runtime-paths", str(self.project), "Bash",
                        {"command": f"cat {shlex.quote(str(path))}"},
                    )
                    self.assertTrue(ledger.is_skipped(path))
            self.assertEqual(ledger.discover_turn_documents("runtime-paths", str(self.project)), [])
            prose = self.project / "output.txt"
            prose.write_text("This is an authored document.\n")
            ledger.record_tool_activity(
                "runtime-paths", str(self.project), "Write", {"file_path": str(prose)},
            )
            self.assertFalse(ledger.is_skipped(prose))
            self.assertTrue(ledger.discover_turn_documents("runtime-paths", str(self.project)))

    def test_source_wins_dedup_and_standalone_rendered_generator_hint(self):
        with patch.dict(os.environ, self.env):
            ledger.mark_turn_start("dedup-both", str(self.project), "render dossier")
            time.sleep(0.01)
            md_path = self.project / "dossier.md"
            pdf_path = self.project / "dossier.pdf"
            md_path.write_text("It is worth noting that we delve.\n", encoding="utf-8")
            pdf_path.write_bytes(b"%PDF-1.4 fake\n")
            ledger.record_tool_activity(
                "dedup-both",
                str(self.project),
                "Bash",
                {"command": "python3 build.py dossier.md -o dossier.pdf"},
            )
            docs_both = ledger.discover_turn_documents("dedup-both", str(self.project))
            self.assertEqual(len(docs_both), 1, docs_both)
            self.assertEqual(Path(docs_both[0]["path"]).name, "dossier.md")
            self.assertEqual(
                [Path(p).name for p in docs_both[0]["rebuilds"]], ["dossier.pdf"]
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                stop_hook.run(
                    {
                        "hook_event_name": "Stop",
                        "session_id": "dedup-both",
                        "cwd": str(self.project),
                    }
                )
            both_reply = json.loads(stdout.getvalue())
            self.assertEqual(both_reply["decision"], "block")
            self.assertIn(
                "Revise `dossier.md` and rebuild `dossier.pdf`.", both_reply["reason"]
            )

            ledger.mark_turn_start(
                "pdf-only", str(self.project), "generate pdf directly"
            )
            time.sleep(0.01)
            script = self.project / "render_report.py"
            script.write_text("print('pdf')\n", encoding="utf-8")
            only_pdf = self.project / "report.pdf"
            only_pdf.write_bytes(b"%PDF-1.4 standalone\n")
            ledger.record_tool_activity(
                "pdf-only", str(self.project), "Write", {"file_path": str(script)}
            )
            ledger.record_tool_activity(
                "pdf-only",
                str(self.project),
                "Bash",
                {"command": "python3 render_report.py -o report.pdf"},
            )
            docs_pdf = ledger.discover_turn_documents("pdf-only", str(self.project))
            self.assertEqual(len(docs_pdf), 1, docs_pdf)
            self.assertEqual(Path(docs_pdf[0]["path"]).name, "report.pdf")
            self.assertEqual(
                [Path(p).name for p in docs_pdf[0]["generator_hint"]],
                ["render_report.py"],
            )

            fake_lint = [
                {
                    "path": os.path.realpath(only_pdf),
                    "clean": False,
                    "register_used": "briefing",
                    "findings": [
                        {
                            "rule": "worth-noting",
                            "tier": 1,
                            "label": "worth noting",
                            "count": 1,
                            "occurrences": [
                                {
                                    "line": 5,
                                    "column": 1,
                                    "anchor": "page 2:line 5",
                                    "text": "It is worth noting",
                                }
                            ],
                        }
                    ],
                }
            ]
            stdout_pdf = io.StringIO()
            with (
                patch.object(stop_hook, "_load_prose_lint_module") as loader_mock,
                contextlib.redirect_stdout(stdout_pdf),
            ):
                fake_mod = unittest.mock.MagicMock()
                fake_mod.REWRITE_GUIDANCE = hook.REWRITE_GUIDANCE
                fake_mod.lint_paths.return_value = fake_lint
                fake_mod._deai_policy.return_value = None
                fake_mod.location.side_effect = hook.location
                fake_mod.render_findings.side_effect = hook.render_findings
                fake_mod.render_waivers.side_effect = hook.render_waivers
                loader_mock.return_value = fake_mod
                stop_hook.run(
                    {
                        "hook_event_name": "Stop",
                        "session_id": "pdf-only",
                        "cwd": str(self.project),
                    }
                )
            pdf_reply = json.loads(stdout_pdf.getvalue())
            self.assertEqual(pdf_reply["decision"], "block")
            self.assertIn(
                "Fix the prose in `render_report.py` / source and regenerate `report.pdf`.",
                pdf_reply["reason"],
            )
            self.assertIn("page 2:line 5", pdf_reply["reason"])

    def test_monotonic_stagnation_and_two_bounce_safety_exit(self):
        session = "stagnation-session"
        doc = self.project / "chapter.md"
        self.call_hook(
            HOOK,
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": session,
                "cwd": str(self.project),
                "prompt": "draft chapter",
            },
        )
        doc.write_text(
            "\n\n".join(["It is worth noting that the gate opened."] * 10) + "\n",
            encoding="utf-8",
        )
        self.call_hook(
            HOOK,
            {
                "hook_event_name": "PostToolUse",
                "session_id": session,
                "cwd": str(self.project),
                "tool_name": "Write",
                "tool_input": {
                    "file_path": str(doc),
                    "content": doc.read_text(encoding="utf-8"),
                },
            },
        )
        r1 = self.call_hook(
            STOP_HOOK,
            {"hook_event_name": "Stop", "session_id": session, "cwd": str(self.project)},
        )
        self.assertEqual(r1.get("decision"), "block", r1)
        self.assertIn("10 flagged prose hits", r1["reason"])
        self.assertIn("(pass 1/2)", r1["reason"])

        doc.write_text(
            "\n\n".join(["It is worth noting that the gate opened."] * 2) + "\n",
            encoding="utf-8",
        )
        self.call_hook(
            HOOK,
            {
                "hook_event_name": "PostToolUse",
                "session_id": session,
                "cwd": str(self.project),
                "tool_name": "Edit",
                "tool_input": {"file_path": str(doc)},
            },
        )
        r2 = self.call_hook(
            STOP_HOOK,
            {
                "hook_event_name": "Stop",
                "session_id": session,
                "cwd": str(self.project),
                "stop_hook_active": True,
            },
        )
        self.assertEqual(r2.get("decision"), "block", r2)
        self.assertIn("2 flagged prose hits", r2["reason"])
        self.assertIn("(pass 2/2)", r2["reason"])

        r3 = self.call_hook(
            STOP_HOOK,
            {
                "hook_event_name": "Stop",
                "session_id": session,
                "cwd": str(self.project),
                "stop_hook_active": True,
            },
        )
        self.assertNotEqual(r3.get("decision"), "block", r3)
        self.assertIn("systemMessage", r3)
        self.assertIn("releasing turn with 2 residual prose hits", r3["systemMessage"])

        r4 = self.call_hook(
            STOP_HOOK,
            {"hook_event_name": "Stop", "session_id": session, "cwd": str(self.project)},
        )
        self.assertEqual(r4, {})

    def test_session_key_parity_across_five_runtimes(self):
        """The prose ledger keys a turn by the same session id the touch ledger uses,
        so an OpenCode 2.x session (OPENCODE_SESSION_ID) gets its own watermark."""
        runtime_vars = (
            "CLAUDE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_ROOT_CONVERSATION_ID", "CURSOR_SESSION_ID", "CURSOR_TRACE_ID",
            "OPENCODE_SESSION_ID", "AGENT_DO_COORD_SESSION",
        )
        clean = {k: v for k, v in os.environ.items() if k not in runtime_vars}
        with patch.dict(os.environ, clean, clear=True):
            self.assertEqual(ledger.session_key({"session_id": "ses_abc123"}), "ses_abc123")
            for name in ("CLAUDE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID",
                         "CURSOR_SESSION_ID", "OPENCODE_SESSION_ID"):
                with self.subTest(runtime=name), patch.dict(os.environ, {name: f"{name.lower()}-1"}):
                    self.assertEqual(ledger.session_key({"cwd": str(self.project)}), f"{name.lower()}-1")
            self.assertTrue(ledger.session_key({"cwd": str(self.project)}).startswith("cwd-"))


if __name__ == "__main__":
    unittest.main()

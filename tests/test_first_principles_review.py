"""Executed Git, model-boundary and receipt tests without provider requests."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/agent-hygiene"))
sys.path.insert(0, str(ROOT / "lib"))
import first_principles_review as review  # noqa: E402
import ai_router  # noqa: E402
import hygiene  # noqa: E402
import models  # noqa: E402

PASS = {"verdict": "pass", "summary": "Owner fixed", "findings": []}
BLOCK = {
    "verdict": "block",
    "summary": "Wrong owner",
    "findings": [
        {
            "path": "source.py",
            "line": 2,
            "principle": "authoritative_boundary",
            "message": "Caller bypasses shared state",
            "remediation": "Fix the shared owner",
        }
    ],
}


def response(value=PASS):
    return SimpleNamespace(
        text=json.dumps(value), model="review-model", family="anthropic"
    )


class FirstPrinciplesReview(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="review-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.env = patch.dict(
            os.environ,
            {
                "AGENT_DO_HOME": str(Path(self.temp.name) / "state"),
                "AGENT_DO_AI": "0",
                "MANNA_SESSION_ID": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "core.hooksPath", str(Path(self.temp.name) / "empty-hooks"))
        self.write("source.py", "value = 1\n")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        self.head = self.git("rev-parse", "HEAD").decode().strip()
        self.manifest = {
            "touched": ["source.py"],
            "created_untracked": [],
            "deleted_or_moved": [],
            "baseline_head": self.head,
        }

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, check=True
        ).stdout

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def substantive(self):
        self.write(
            "source.py",
            "def owner(value):\n    if value:\n        return value\n    return None\n",
        )

    def test_empty_doc_test_and_literal_turns_skip(self):
        for paths, content in (
            ([], ""),
            (["README.md"], "# Example\n"),
            (["tests/test_owner.py"], "def test_owner():\n    assert True\n"),
            (["source.py"], "value = 2\n"),
        ):
            with self.subTest(paths=paths):
                for p in paths:
                    self.write(p, content)
                self.assertEqual(
                    review.needs_architectural_review(self.root, {"touched": paths}),
                    (False, []),
                )

    def test_comment_docstring_and_whitespace_only_skip(self):
        self.write(
            "source.py",
            '"""Old module."""\ndef owner():\n    """Old function."""\n    return 1\n',
        )
        self.git("add", ".")
        self.git("commit", "-qm", "docstrings")
        self.write(
            "source.py",
            '"""New module.\nMore detail.\n"""\n# note\ndef owner( ):\n    """New function."""\n    return   1 # comment\n',
        )
        self.assertEqual(
            review.needs_architectural_review(self.root, {"touched": ["source.py"]}),
            (False, []),
        )

    def test_non_python_whitespace_and_comments_skip_but_attributes_remain_code(self):
        for name in ("source.js", "source.rs", "source.c"):
            self.write(name, "a = 1;\nb = 2;\nc = 3;\nd = 4;\ne = 5;\n")
        self.git("add", ".")
        self.git("commit", "-qm", "non-python baseline")
        for name in ("source.js", "source.rs", "source.c"):
            self.write(name, "a=1; b=2; /* detail */ c=3; d=4; e=5; // note\n")
            self.assertFalse(
                review.needs_architectural_review(self.root, {"touched": [name]})[0]
            )
        old = review._code("#[derive(Debug)]\nstruct A {}\n", False)
        new = review._code("#[derive(Clone)]\nstruct A {}\n", False)
        self.assertNotEqual(old[2], new[2])
        self.assertNotEqual(
            review._code('const s = "a b";', False)[2],
            review._code('const s = "ab";', False)[2],
        )

    def test_new_control_and_interfaces_activate_across_languages(self):
        for name, text in (
            ("source.py", "if value:\n    value = 2\n"),
            ("source.py", "try:\n    run()\nexcept Exception:\n    raise\n"),
            ("source.js", "if (value) { run(); }\n"),
            ("source.rs", "fn run() {}\n"),
            ("source.js", "const run = () => 1;\n"),
        ):
            with self.subTest(name=name, text=text):
                self.write(name, text)
                self.assertEqual(
                    review.needs_architectural_review(self.root, {"touched": [name]}),
                    (True, [name]),
                )

    def test_claimed_worker_and_worktree_skip_before_git_or_models(self):
        self.substantive()
        self.write(
            ".manna/issues.jsonl",
            json.dumps({"status": "in_progress", "claimed_by": "worker"}) + "\n",
        )
        with patch.object(review, "_git", side_effect=AssertionError("must skip")):
            self.assertEqual(
                review.needs_architectural_review(
                    self.root, self.manifest, {"MANNA_SESSION_ID": "worker"}
                ),
                (False, []),
            )
            self.assertEqual(
                review.needs_architectural_review(
                    self.root / ".dev/worktrees/manna-mn-123456", self.manifest, {}
                ),
                (False, []),
            )
        self.assertTrue(
            review.needs_architectural_review(
                self.root, self.manifest, {"MANNA_SESSION_ID": "other"}
            )[0]
        )

    def test_symlinks_and_workflow_files_are_excluded(self):
        self.substantive()
        (self.root / "alias.py").symlink_to("source.py")
        self.write(".dev/work.py", "def run(): pass\n")
        self.write(".handoff/work.py", "def run(): pass\n")
        self.assertEqual(
            review.needs_architectural_review(
                self.root, {"touched": ["alias.py", ".dev/work.py", ".handoff/work.py"]}
            ),
            (False, []),
        )

    def test_many_code_lines_activate_without_constructs(self):
        self.write("source.py", "a=1\nb=2\nc=3\nd=4\ne=5\n")
        self.assertTrue(review.needs_architectural_review(self.root, self.manifest)[0])

    def test_packet_has_full_source_guidance_diff_tests_and_all_callers(self):
        self.write("AGENTS.md", "Engineering guidance\n" * 400)
        self.write("caller.py", "from source import owner\nowner(1)\n")
        self.write("tests/test_owner.py", "owner(1)\n")
        self.git("add", ".")
        self.git("commit", "-qm", "callers")
        self.substantive()
        self.manifest["touched"].append("tests/test_owner.py")
        packet = review.build_review_packet(self.root, self.manifest, ["source.py"], {})
        evidence = packet["messages"][1]["content"]
        self.assertIn((self.root / "AGENTS.md").read_text(), evidence)
        self.assertIn((self.root / "source.py").read_text(), evidence)
        self.assertIn("caller.py:2:owner(1)", evidence)
        self.assertIn("+++ b/tests/test_owner.py", evidence)
        self.assertNotIn("tests/test_owner.py:1:", evidence)

    def test_sibling_adapters_without_direct_identifier_are_included(self):
        self.write("hooks/claude/gate.py", "def owner():\n    return True\n")
        self.write("hooks/cursor/gate.py", "shared_runner()\n")
        self.git("add", ".")
        self.git("commit", "-qm", "adapters")
        packet = review.build_review_packet(
            self.root, self.manifest, ["hooks/claude/gate.py"], {}
        )
        self.assertIn(
            "hooks/cursor/gate.py:1: shared_runner()", packet["messages"][1]["content"]
        )

    def test_rival_family_routing_and_registry_budget(self):
        self.substantive()
        for variable, family in (
            ("CLAUDE_SESSION_ID", "anthropic"),
            ("CODEX_THREAD_ID", "openai"),
            ("ANTIGRAVITY_CONVERSATION_ID", "google"),
        ):
            with (
                self.subTest(variable=variable),
                patch.object(
                    models, "candidates", wraps=models.candidates
                ) as candidates,
                patch.object(
                    models, "input_token_budget", wraps=models.input_token_budget
                ) as budget,
            ):
                packet = review.build_review_packet(
                    self.root, self.manifest, ["source.py"], {variable: "author"}
                )
                self.assertEqual(packet["exclude_families"], {family})
                self.assertEqual(
                    candidates.call_args.kwargs["exclude_families"], {family}
                )
                self.assertEqual(budget.call_args.kwargs["fraction"], 0.75)

    def test_packet_admission_uses_token_estimate_with_exact_boundary(self):
        self.substantive()
        packet = review.build_review_packet(self.root, self.manifest, ["source.py"], {})
        payload = "".join(message["content"] for message in packet["messages"])
        tokens = models.estimate_tokens(payload)
        self.assertLess(tokens, len(payload.encode("utf-8")))
        with patch.object(models, "input_token_budget", return_value=tokens):
            admitted = review.build_review_packet(
                self.root, self.manifest, ["source.py"], {}
            )
        self.assertEqual(admitted["messages"], packet["messages"])
        with patch.object(models, "input_token_budget", return_value=tokens - 1):
            with self.assertRaisesRegex(ValueError, "Complete review evidence"):
                review.build_review_packet(self.root, self.manifest, ["source.py"], {})

    def test_oversized_packet_is_not_silently_truncated(self):
        self.substantive()
        with patch.object(models, "input_token_budget", return_value=10):
            with self.assertRaisesRegex(ValueError, "Complete review evidence"):
                review.build_review_packet(self.root, self.manifest, ["source.py"], {})

    def test_pass_receipt_cache_and_test_content_invalidation(self):
        self.substantive()
        self.write("tests/test_owner.py", "assert True\n")
        self.manifest["touched"].append("tests/test_owner.py")
        with (
            patch.object(ai_router, "ai_requested", return_value=True),
            patch.object(ai_router, "llm_call", return_value=response()) as call,
        ):
            first = review.review_manifest(
                self.root, self.manifest, environ={"CODEX_THREAD_ID": "author"}
            )
            self.assertTrue(first["executed"])
            self.assertTrue(review._receipt_path(first["receipt_key"]).is_file())
            self.assertEqual(review.review_manifest(self.root, self.manifest), first)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.kwargs["exclude_families"], {"openai"})
            self.assertEqual(call.call_args.kwargs["effort"], "high")
            self.write("tests/test_owner.py", "assert 1 == 1\n")
            self.assertNotEqual(
                review.review_manifest(self.root, self.manifest)["receipt_key"],
                first["receipt_key"],
            )
            self.assertEqual(call.call_count, 2)
            start = time.perf_counter()
            for _ in range(100):
                review.cached_receipt(first["receipt_key"])
            self.assertLess((time.perf_counter() - start) / 100, 0.002)

    def test_block_and_invalid_result_never_write_pass_receipt(self):
        self.substantive()
        for value in (
            BLOCK,
            {"verdict": "pass"},
            {**PASS, "findings": BLOCK["findings"]},
        ):
            with (
                patch.object(ai_router, "ai_requested", return_value=True),
                patch.object(ai_router, "llm_call", return_value=response(value)),
            ):
                result = review.review_manifest(self.root, self.manifest)
                self.assertIsNone(
                    review.cached_receipt(
                        review.review_snapshot(self.root, self.manifest, ["source.py"])[
                            0
                        ]
                    )
                )
                self.assertEqual(
                    result["verdict"], "block" if value is BLOCK else "pass"
                )

    def test_offline_and_provider_error_skip_without_secret_text(self):
        self.substantive()
        with (
            patch.object(ai_router, "ai_requested", return_value=False),
            patch.object(ai_router, "llm_call") as call,
        ):
            self.assertEqual(
                review.review_manifest(self.root, self.manifest)["skipped"],
                "ai_disabled_or_unconfigured",
            )
            call.assert_not_called()
        with (
            patch.object(ai_router, "ai_requested", return_value=True),
            patch.object(
                ai_router,
                "llm_call",
                side_effect=RuntimeError("sensitive request body"),
            ),
        ):
            result = review.review_manifest(self.root, self.manifest)
            self.assertEqual(result["skipped"], "review_unavailable")
            self.assertNotIn("sensitive", json.dumps(result))

    def test_total_wall_deadline_interrupts_sdk_retry_catch(self):
        self.substantive()
        old_handler = signal.getsignal(signal.SIGALRM)

        def slow(*args, **kwargs):
            try:
                time.sleep(0.4)
            except Exception:
                time.sleep(0.4)

        with (
            patch.object(ai_router, "ai_requested", return_value=True),
            patch.object(ai_router, "llm_call", side_effect=slow),
        ):
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                review.review_manifest(self.root, self.manifest, timeout_seconds=0.05)
            self.assertLess(time.monotonic() - start, 0.3)
        self.assertEqual(signal.getsignal(signal.SIGALRM), old_handler)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_concurrent_edit_cannot_save_stale_pass(self):
        self.substantive()

        def edit(*args, **kwargs):
            self.write("source.py", "def owner(): return 2\n")
            return response()

        with (
            patch.object(ai_router, "ai_requested", return_value=True),
            patch.object(ai_router, "llm_call", side_effect=edit),
        ):
            self.assertEqual(
                review.review_manifest(self.root, self.manifest)["skipped"],
                "review_unavailable",
            )
        self.assertEqual(list(review._receipt_path("unused").parent.glob("*.json")), [])

    def test_cli_review_reports_block_in_existing_schema_and_pass_receipt(self):
        self.substantive()
        for value, expected_code in ((BLOCK, 1), (PASS, 0)):
            with (
                patch.object(hygiene, "root_path", return_value=self.root),
                patch.object(ai_router, "ai_requested", return_value=True),
                patch.object(ai_router, "llm_call", return_value=response(value)),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                code = hygiene.main(["lint", "--review", "--json"])
            result = json.loads(output.getvalue())
            self.assertEqual(code, expected_code, result)
            self.assertEqual(result["schema"], "hygiene-audit-v1")
            self.assertEqual(result["review"]["verdict"], value["verdict"])
            if expected_code:
                self.assertEqual(
                    result["findings"][0]["rule"], "first-principles-shortcut"
                )
                self.assertEqual(result["findings"][0]["category"], "code_slop")

    def test_stdlib_audit_does_not_import_model_libraries(self):
        command = [
            sys.executable,
            "-S",
            str(ROOT / "tools/agent-hygiene/agent-hygiene"),
            "audit",
            "--public",
            "--json",
        ]
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(json.loads(result.stdout)["success"])


if __name__ == "__main__":
    unittest.main()

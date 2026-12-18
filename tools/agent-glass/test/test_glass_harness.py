"""Executed transport contracts with fake subprocesses, no model calls."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_harness as harness


PNG = b"\x89PNG\r\n\x1a\nfixture"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}
ANSWER = {"answer": "observed"}


class SelectionTests(unittest.TestCase):
    def test_ui_harness_aliases(self):
        for label, expected in (
            ("Antigravity", "agy"),
            ("AUTO (OAUTH)", "auto"),
            ("Direct API", "api"),
            (" Claude ", "claude"),
            ("CODEX", "codex"),
        ):
            self.assertEqual(harness.normalize_harness(label), expected)
        for bad in (None, "", "invalid"):
            with self.assertRaises(harness.HarnessError):
                harness.normalize_harness(bad)

    def test_full_model_alias_matrix_and_defaults(self):
        expected = {
            "opus": (
                "claude",
                "claude-opus-5-5",
                "anthropic/claude-opus-5-5",
                "high",
                180,
            ),
            "sonnet": (
                "claude",
                "claude-sonnet-5-5",
                "anthropic/claude-sonnet-5-5",
                "medium",
                120,
            ),
            "neon": ("agy", "gemini-4-neon", "google/gemini-4-neon", "high", 180),
            "carbon": ("agy", "gemini-4-carbon", "google/gemini-4-carbon", "high", 180),
            "astra": (
                "codex",
                "gpt-6-astra",
                "openrouter/openai/gpt-6-astra",
                "high",
                180,
            ),
            "sol": (
                "codex",
                "gpt-6-sol",
                "openrouter/openai/gpt-6.2-sol",
                "high",
                180,
            ),
        }
        self.assertEqual(set(harness.MODEL_CHOICES), set(expected))
        for key, values in expected.items():
            spec = harness.MODELS[key]
            self.assertEqual(
                (
                    spec.harness,
                    spec.cli_model,
                    spec.api_model,
                    spec.effort,
                    spec.timeout,
                ),
                values,
            )
            for alias in (
                key,
                spec.label,
                spec.cli_model,
                spec.api_model,
                spec.label.upper(),
            ):
                with self.subTest(alias=alias):
                    self.assertEqual(harness.normalize_model(" " + alias + " "), key)
        for bad in ("auto", "invalid", "", None):
            with self.assertRaises(harness.HarnessError):
                harness.normalize_model(bad)

    def test_effort_matrix(self):
        for backend, expected in {
            "claude": ("low", "medium", "high", "max", "max"),
            "agy": ("low", "medium", "high", "xhigh", "max"),
            "codex": ("low", "medium", "high", "xhigh", "xhigh"),
            "api": ("low", "medium", "high", "max", "max"),
        }.items():
            for requested, actual in zip(harness.EFFORT_CHOICES, expected):
                self.assertEqual(harness.normalize_effort(requested, backend), actual)
            self.assertEqual(harness.normalize_effort("med", backend), "medium")
        for bad in ("ultra", "", None):
            with self.assertRaises(harness.HarnessError):
                harness.normalize_effort(bad, "api")

    def test_explicit_family_and_implicit_flagship_matrix(self):
        for backend, flagship in {
            "claude": "opus",
            "agy": "neon",
            "codex": "astra",
        }.items():
            for key, spec in harness.MODELS.items():
                if spec.harness == backend:
                    self.assertEqual(harness.select_model(key, backend), key)
                else:
                    with self.assertRaisesRegex(harness.HarnessError, "incompatible"):
                        harness.select_model(key, backend)
                    self.assertEqual(
                        harness.select_model(key, backend, model_explicit=False),
                        flagship,
                    )
                for passthrough in ("auto", "api"):
                    self.assertEqual(harness.select_model(key, passthrough), key)
        with self.assertRaises(harness.HarnessError):
            harness.select_model("opus", "unknown")

    def test_auto_uses_only_matching_installed_cli(self):
        for key, spec in harness.MODELS.items():
            with patch.object(
                harness.shutil, "which", return_value="/bin/fake"
            ) as which:
                self.assertEqual(harness.select_harness("auto", key), spec.harness)
                which.assert_called_once_with(spec.harness)
            with patch.object(harness.shutil, "which", return_value=None):
                self.assertEqual(harness.select_harness("auto", key), "api")


class EnvironmentTests(unittest.TestCase):
    def test_all_identity_and_api_variables_removed_without_parent_mutation(self):
        names = [
            entry["name"]
            for entry in json.loads(
                (harness.ROOT / "lib/launch-identity.json").read_text()
            )["clear"]
        ]
        parent = {
            key: "fixture-only"
            for key in [
                *names,
                *harness.API_KEY_VARIABLES,
                "AGENT_DO_COORD_FUTURE_FIELD",
            ]
        }
        parent.update(
            HOME="/oauth-home", PATH="/bin", LANG="en_US.UTF-8", AGENT_DO_HOOK_SKIP="0"
        )
        with patch.dict(os.environ, parent, clear=True):
            before = dict(os.environ)
            child = harness.build_clean_harness_env()
            self.assertEqual(dict(os.environ), before)
        self.assertEqual(
            child,
            {
                "HOME": "/oauth-home",
                "PATH": "/bin",
                "LANG": "en_US.UTF-8",
                "AGENT_DO_HOOK_SKIP": "1",
            },
        )
        self.assertEqual(harness.build_clean_harness_env(parent), child)

    def test_contract_unreadable_or_malformed_fails_closed(self):
        for content in ("invalid", "{}", '{"clear": []}', '{"clear": [{}]}'):
            with (
                patch.object(Path, "read_text", return_value=content),
                self.assertRaises(harness.HarnessError),
            ):
                harness.build_clean_harness_env({})
        with (
            patch.object(Path, "read_text", side_effect=OSError()),
            self.assertRaises(harness.HarnessError),
        ):
            harness.build_clean_harness_env({})


class TransportTests(unittest.TestCase):
    def test_every_cli_stages_png_schema_prompt_and_reads_structured_output(self):
        for key, spec in harness.MODELS.items():
            captured = []
            with tempfile.TemporaryDirectory() as context:

                def run(argv, **kw):
                    captured.append(Path(kw["cwd"]))
                    staging = captured[-1]
                    self.assertEqual((staging / "frame-1.png").read_bytes(), PNG)
                    self.assertEqual((staging / "frame-2.png").read_bytes(), PNG)
                    sent_prompt = (
                        argv[argv.index("-p") + 1]
                        if spec.harness == "agy"
                        else kw["input"]
                    )
                    if spec.harness == "agy":
                        self.assertIsNone(kw["input"])
                    self.assertLess(
                        sent_prompt.index(str(staging / "frame-1.png")),
                        sent_prompt.index("SYSTEM:"),
                    )
                    self.assertIn(str(Path(context).resolve()), sent_prompt)
                    self.assertIn("USER:\nQuestion", sent_prompt)
                    self.assertEqual(kw["timeout"], spec.timeout)
                    self.assertTrue(kw["text"] and kw["capture_output"])
                    self.assertFalse(kw["check"])
                    self.assertEqual(kw["env"]["AGENT_DO_HOOK_SKIP"], "1")
                    self.assertNotIn("OPENAI_API_KEY", kw["env"])
                    self.assertNotIn("MANNA_SESSION_TOKEN", kw["env"])
                    self.assertNotIn("--bare", argv)
                    if spec.harness == "codex":
                        self.assertEqual(
                            argv[:7],
                            [
                                "codex",
                                "exec",
                                "--skip-git-repo-check",
                                "--ephemeral",
                                "-s",
                                "read-only",
                                "-m",
                            ],
                        )
                        self.assertEqual(argv[argv.index("-m") + 1], spec.cli_model)
                        self.assertIn('model_reasoning_effort="xhigh"', argv)
                        self.assertEqual(argv.count("-i"), 2)
                        self.assertEqual(argv[-1], "-")
                        schema = json.loads(
                            Path(argv[argv.index("--output-schema") + 1]).read_text()
                        )
                        Path(argv[argv.index("-o") + 1]).write_text(json.dumps(ANSWER))
                    else:
                        self.assertEqual(
                            argv[argv.index("--model") + 1], spec.cli_model
                        )
                        self.assertEqual(argv[argv.index("--effort") + 1], "max")
                        self.assertEqual(argv.count("--add-dir"), 2)
                        if spec.harness == "claude":
                            for flag in (
                                "--restricted",
                                "--strict-mcp-config",
                                "--no-session-persistence",
                            ):
                                self.assertIn(flag, argv)
                            self.assertEqual(argv[argv.index("--tools") + 1], "Read")
                            schema = json.loads(argv[argv.index("--json-schema") + 1])
                        else:
                            self.assertIn("--disable-slash-commands", argv)
                            self.assertNotIn("--mode", argv)
                            self.assertEqual(argv[-2], "-p")
                            schema = json.loads(
                                Path(argv[argv.index("--json-schema") + 1]).read_text()
                            )
                    self.assertEqual(schema, SCHEMA)
                    return subprocess.CompletedProcess(
                        argv, 0, json.dumps({"structured_output": ANSWER}), ""
                    )

                with (
                    self.subTest(model=key),
                    patch.dict(
                        os.environ,
                        {"OPENAI_API_KEY": "fake", "MANNA_SESSION_TOKEN": "fake"},
                    ),
                ):
                    result = harness.run_harness(
                        spec.harness,
                        key,
                        "max",
                        [
                            {"role": "system", "content": "Rules"},
                            {"role": "user", "content": "Question"},
                        ],
                        SCHEMA,
                        [PNG, PNG],
                        context_dirs=[context, context],
                        runner=run,
                    )
                self.assertEqual(result, ANSWER)
                self.assertFalse(captured[0].exists())

    def call(self, runner, backend="claude", schema=SCHEMA, images=None):
        key = {"claude": "opus", "agy": "neon", "codex": "astra"}[backend]
        return harness.run_harness(
            backend, key, "high", [], schema, images, runner=runner
        )

    def test_result_envelopes_and_domain_bodies(self):
        for backend in ("claude", "agy"):
            for body in (
                ANSWER,
                {"structured_output": ANSWER},
                {"result": json.dumps(ANSWER)},
                {
                    "type": "result",
                    "result": "```json\n" + json.dumps(ANSWER) + "\n```",
                    "is_error": False,
                },
            ):
                with self.subTest(backend=backend, body=body):
                    runner = Mock(
                        return_value=subprocess.CompletedProcess(
                            [], 0, json.dumps(body), ""
                        )
                    )
                    self.assertEqual(self.call(runner, backend), ANSWER)
        domain = {"result": "domain text"}
        runner = Mock(
            return_value=subprocess.CompletedProcess([], 0, json.dumps(domain), "")
        )
        self.assertEqual(
            self.call(runner, schema={"properties": {"result": {"type": "string"}}}),
            domain,
        )

    def test_transport_failures_clean_up_and_do_not_expose_child_output(self):
        captured = []
        for failure in (
            subprocess.TimeoutExpired("cli", 180, output="private"),
            OSError("private"),
            subprocess.CompletedProcess([], 1, "private", "private"),
        ):

            def run(argv, **kw):
                captured.append(Path(kw["cwd"]))
                if isinstance(failure, Exception):
                    raise failure
                return failure

            with self.assertRaises(harness.HarnessError) as error:
                self.call(run)
            self.assertNotIn("private", str(error.exception))
            self.assertFalse(captured[-1].exists())

    def test_auth_errors_only_classified_on_nonzero_exit(self):
        for stdout, stderr in (
            (json.dumps({"error": {"code": "unauthenticated"}}), ""),
            (json.dumps({"error": {"status_code": 401}}), ""),
            (
                json.dumps(
                    {
                        "type": "result",
                        "is_error": True,
                        "result": "Not logged in. Please run /login",
                    }
                ),
                "",
            ),
            ("Not logged in. Please run /login", ""),
            ("", "Not logged in. Please sign in"),
            ("", "Error: Authentication required"),
        ):
            with self.assertRaises(harness.HarnessUnauthenticated):
                self.call(
                    Mock(
                        return_value=subprocess.CompletedProcess([], 1, stdout, stderr)
                    )
                )
        self.assertEqual(
            self.call(
                Mock(
                    return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(ANSWER), "Not logged in"
                    )
                )
            ),
            ANSWER,
        )
        for text in (
            "network failed",
            "rate limit",
            "invalid model",
            "server returned 500",
            "user question: not logged in",
        ):
            with self.assertRaises(harness.HarnessError) as error:
                self.call(
                    Mock(return_value=subprocess.CompletedProcess([], 1, text, text))
                )
            self.assertNotIsInstance(error.exception, harness.HarnessUnauthenticated)

    def test_missing_codex_output_and_invalid_payloads_fail_closed(self):
        with self.assertRaisesRegex(harness.HarnessError, "output file"):
            self.call(
                Mock(
                    return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(ANSWER), ""
                    )
                ),
                "codex",
            )
        for text in (
            "invalid",
            "[]",
            '{"is_error": true}',
            '{"type": "error"}',
            '{"result": "invalid"}',
        ):
            with self.assertRaises(harness.HarnessError):
                self.call(
                    Mock(return_value=subprocess.CompletedProcess([], 0, text, ""))
                )

    def test_invalid_image_and_context_never_spawn(self):
        runner = Mock()
        for images in ([b"JPEG"], ["not bytes"]):
            with self.assertRaisesRegex(harness.HarnessError, "PNG"):
                self.call(runner, images=images)
        with self.assertRaisesRegex(harness.HarnessError, "context"):
            harness.run_harness(
                "claude",
                "opus",
                "high",
                [],
                SCHEMA,
                context_dirs=["/missing/glass-context"],
                runner=runner,
            )
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()

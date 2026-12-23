"""Executed transport contracts with fake subprocesses, no model calls."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from types import SimpleNamespace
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
                900,
            ),
            "sonnet": (
                "claude",
                "claude-sonnet-5-5",
                "anthropic/claude-sonnet-5-5",
                "medium",
                600,
            ),
            "neon": ("agy", "gemini-4-neon", "google/gemini-4-neon", "high", 900),
            "carbon": ("agy", "gemini-4-carbon", "google/gemini-4-carbon", "high", 900),
            "astra": (
                "codex",
                "gpt-6-astra",
                "openrouter/openai/gpt-6-astra",
                "high",
                900,
            ),
            "sol": (
                "codex",
                "gpt-6-sol",
                "openrouter/openai/gpt-6.2-sol",
                "high",
                900,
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
            "agy": ("low", "medium", "high", "xhigh", "xhigh"),
            "codex": ("low", "medium", "high", "xhigh", "xhigh"),
            "api": ("low", "medium", "high", "max", "max"),
        }.items():
            for requested, actual in zip(
                harness.EFFORT_CHOICES, ("auto", *expected), strict=True
            ):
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


class TimeoutTests(unittest.TestCase):
    def test_effective_timeout_defaults_overrides_and_invalid_values(self):
        for spec in harness.MODELS.values():
            for env in ({}, {"AGENT_DO_GLASS_TIMEOUT": ""}):
                self.assertEqual(
                    harness.effective_timeout(spec, env), float(spec.timeout)
                )
            for value, expected in (("0.2", 0.2), ("1200", 1200.0), (" 3e2 ", 300.0)):
                self.assertEqual(
                    harness.effective_timeout(spec, {"AGENT_DO_GLASS_TIMEOUT": value}),
                    expected,
                )
            for value in ("0", "-1", "bad", " ", "nan", "inf", "-inf", "1e999"):
                with self.subTest(value=value), self.assertRaisesRegex(
                    harness.HarnessError,
                    "AGENT_DO_GLASS_TIMEOUT must be a positive number of seconds",
                ):
                    harness.effective_timeout(spec, {"AGENT_DO_GLASS_TIMEOUT": value})

    def test_unary_override_applies_to_every_cli_and_stays_in_parent(self):
        for model, spec in harness.MODELS.items():
            runner = Mock(side_effect=subprocess.TimeoutExpired(spec.harness, 0.2))
            with patch.dict(os.environ, {"AGENT_DO_GLASS_TIMEOUT": "0.2"}):
                with self.assertRaisesRegex(
                    harness.HarnessError, "timed out after 0.2 seconds"
                ):
                    harness.run_harness(
                        spec.harness, model, "high", [], SCHEMA, runner=runner
                    )
            self.assertEqual(runner.call_args.kwargs["timeout"], 0.2)
            self.assertNotIn("AGENT_DO_GLASS_TIMEOUT", runner.call_args.kwargs["env"])

    def test_invalid_override_never_starts_unary_or_warm_worker(self):
        for value in ("0", "-1", "bad", "nan", "inf", " "):
            with patch.dict(os.environ, {"AGENT_DO_GLASS_TIMEOUT": value}):
                for model, spec in harness.MODELS.items():
                    runner = Mock()
                    with self.assertRaises(harness.HarnessError):
                        harness.run_harness(
                            spec.harness, model, "high", [], SCHEMA, runner=runner
                        )
                    runner.assert_not_called()
                pool = harness.WarmHarnessPool()
                try:
                    with patch.object(pool, "_worker") as worker, self.assertRaises(
                        harness.HarnessError
                    ):
                        pool.run("neon", "high", [], SCHEMA)
                    worker.assert_not_called()
                finally:
                    pool.close()


class WarmDeadlineTests(unittest.TestCase):
    """Advance a virtual monotonic clock at the stream boundary, without waiting minutes."""

    def run_stream(self, events, *, override="", spec_timeout=900, setup_delay=0):
        clock = SimpleNamespace(now=100.0)
        waits = []
        pending = iter(events)

        class Lines:
            def get(self, timeout):
                waits.append(timeout)
                delay, event = next(pending, (timeout, None))
                if delay >= timeout:
                    clock.now += timeout
                    raise harness.queue.Empty()
                clock.now += delay
                return json.dumps(event)

        worker = SimpleNamespace(
            briefing="",
            turn_seq=0,
            lines=Lines(),
            stderr=[],
            close=Mock(),
            process=SimpleNamespace(stdin=io.StringIO()),
        )

        def acquire(*args):
            clock.now += setup_delay
            return worker, False

        def prewarm(*args, **kwargs):
            clock.now += setup_delay
            worker.briefing = "Target briefing"

        pool = harness.WarmHarnessPool()
        try:
            with (
                patch.dict(os.environ, {"AGENT_DO_GLASS_TIMEOUT": override}),
                patch.dict(
                    harness.MODELS,
                    {"neon": replace(harness.MODELS["neon"], timeout=spec_timeout)},
                ),
                patch.object(
                    harness, "time", SimpleNamespace(monotonic=lambda: clock.now)
                ),
                patch.object(pool, "_worker", side_effect=acquire),
                patch.object(pool, "prewarm", side_effect=prewarm),
            ):
                try:
                    result = pool.run(
                        "neon",
                        "high",
                        [],
                        SCHEMA,
                        briefing="Target briefing" if setup_delay else "",
                    )
                except harness.HarnessError as exc:
                    result = str(exc)
            return result, clock.now - 100, waits, worker.close.called
        finally:
            pool.close()

    @staticmethod
    def result():
        return {
            "event": "result",
            "result": {"status": "SUCCESS", "response": json.dumps(ANSWER)},
        }

    def test_default_silence_and_startup_notifications_do_not_extend_idle_budget(self):
        for events in ([], [(800, {"event": "init"})], [(800, {"event": "system"})]):
            result, elapsed, _, closed = self.run_stream(events)
            self.assertEqual(result, "agy timed out after 900 seconds")
            self.assertEqual(elapsed, 900)
            self.assertTrue(closed)

    def test_live_events_extend_idle_deadline_but_stop_at_hard_cap(self):
        events = [
            (400, {"event": name})
            for name in ("thinking", "tool", "assistant", "step_update")
        ]
        result, elapsed, _, closed = self.run_stream(events + [(100, self.result())])
        self.assertEqual(result, ANSWER)
        self.assertEqual(elapsed, 1700)
        self.assertFalse(closed)
        result, elapsed, waits, closed = self.run_stream(
            events + [(300, self.result())]
        )
        self.assertEqual(result, "agy timed out after 1800 seconds")
        self.assertEqual(elapsed, 1800)
        self.assertEqual(waits[-1], 200)
        self.assertTrue(closed)

    def test_silence_after_activity_reports_actual_elapsed_time(self):
        result, elapsed, _, closed = self.run_stream([(600, {"event": "assistant"})])
        self.assertEqual(result, "agy timed out after 1500 seconds")
        self.assertEqual(elapsed, 1500)
        self.assertTrue(closed)

    def test_explicit_and_small_spec_deadlines_do_not_slide(self):
        for kwargs in ({"override": "0.2"}, {"spec_timeout": 0.2}, {"override": "900"}):
            timeout = float(kwargs.get("override", kwargs.get("spec_timeout")))
            result, elapsed, _, closed = self.run_stream(
                [
                    (timeout * 0.6, {"event": "thinking"}),
                    (timeout * 0.6, self.result()),
                ],
                **kwargs,
            )
            self.assertEqual(result, f"agy timed out after {timeout:g} seconds")
            self.assertAlmostEqual(elapsed, timeout)
            self.assertTrue(closed)

    def test_worker_acquisition_and_turn_zero_do_not_consume_request_budget(self):
        result, elapsed, waits, closed = self.run_stream(
            [(0.15, self.result())], override="0.2", setup_delay=600
        )
        self.assertEqual(result, ANSWER)
        self.assertAlmostEqual(elapsed, 1800.15)
        self.assertAlmostEqual(waits[0], 0.2)
        self.assertFalse(closed)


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
                "AGENT_DO_GLASS_TIMEOUT",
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
                        self.assertEqual(
                            argv[argv.index("--effort") + 1],
                            (
                                "max"
                                if spec.harness == "claude"
                                else "high" if key == "carbon" else "xhigh"
                            ),
                        )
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


# Exercise actual OS pipes and child reaping without launching a model or app.
STREAM_CHILD = r"""import json, sys, time
from pathlib import Path
for line in sys.stdin:
    event = json.loads(line)
    assert event["event"] == "user" and event["message"]["role"] == "user"
    prompt = event["message"]["content"]
    if "TEST:progress" in prompt:
        print(json.dumps({"event":"step_update","step":{"text_delta":'{"thought":"Checking the selected heading'}}), flush=True)
    if "TEST:timeout" in prompt:
        time.sleep(30)
    if "TEST:eof" in prompt:
        sys.exit(0)
    if "TEST:partial-eof" in prompt:
        print(json.dumps({"event":"assistant","message":"partial"}), flush=True)
        sys.exit(0)
    if "TEST:auth" in prompt:
        result = {"status":"ERROR", "error":"Not logged in. Please sign in"}
    elif "TEST:stderr-auth" in prompt:
        print("Authentication required", file=sys.stderr, flush=True)
        result = {"status":"ERROR"}
    elif "TEST:failure" in prompt:
        result = {"status":"ERROR", "error":"Context limit exceeded sk-fixture-only Bearer fixture-token AIzaFixtureOnly"}
    elif "TEST:malformed" in prompt:
        print("private bad json", flush=True)
        continue
    else:
        for frame in Path.cwd().glob("*.png"):
            assert frame.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        response = {"ready": True} if "Independent warmup check" in prompt else {"answer":prompt}
        if "TEST:schema" in prompt:
            response = {}
        result = {"status":"SUCCESS", "response":json.dumps(response)}
        if "TEST:tokens" in prompt:
            result["usage"] = {"input_tokens":8001,"cache_read_tokens":40000}
    print(json.dumps({"event":"result", "result":result}), flush=True)
"""


class WarmPoolTests(unittest.TestCase):
    def setUp(self):
        self.spawned = []
        self.real_popen = subprocess.Popen
        self.spawn_patch = patch.object(
            harness.subprocess, "Popen", side_effect=self.spawn
        )
        self.spawn_patch.start()
        self.addCleanup(self.spawn_patch.stop)
        self.pool = harness.WarmHarnessPool()
        self.addCleanup(self.pool.close)

    def spawn(self, argv, **kw):
        child = self.real_popen([sys.executable, "-u", "-c", STREAM_CHILD], **kw)
        self.spawned.append((child, argv, kw))
        return child

    def call(self, prompt="wording", **kwargs):
        return self.pool.run(
            "neon", "high", [{"role": "user", "content": prompt}], SCHEMA, **kwargs
        )

    def assert_reaped(self):
        for child, _, kw in self.spawned:
            self.assertIsNotNone(child.poll())
            self.assertFalse(Path(kw["cwd"]).exists())

    def test_default_neon_and_multiturn_ndjson_reuse_isolated_evidence(self):
        self.assertEqual(harness.DEFAULT_MODEL, "neon")
        first = self.call("first request", images=[PNG])["answer"]
        second = self.call("second request")["answer"]
        self.assertEqual(len(self.spawned), 1)
        child, argv, kw = self.spawned[0]
        self.assertIn("Independent Glass request #1", first)
        self.assertIn("Independent Glass request #2", second)
        self.assertIn("REQUIRED_JSON_SCHEMA", second)
        self.assertNotIn("first request", second)
        self.assertNotIn("turn-1-frame-1.png", second)
        self.assertIn("turn-1-frame-1.png", first)
        self.assertEqual(list(Path(kw["cwd"]).glob("*.png")), [])
        self.assertEqual(argv.count("--add-dir"), 1)
        self.assertNotIn("--json-schema", argv)
        self.assertEqual(argv[argv.index("--input-format") + 1], "stream-json")
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertEqual(kw["env"]["AGENT_DO_HOOK_SKIP"], "1")
        self.pool.close()
        self.assert_reaped()
        with self.assertRaisesRegex(harness.HarnessError, "closed"):
            self.call()

    def test_explicit_contexts_key_workers_and_do_not_merge_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            self.call()
            self.call(context_dirs=[directory, directory])
            self.call(context_dirs=[directory])
            self.pool.run("carbon", "high", [], SCHEMA)
            self.pool.run("neon", "low", [], SCHEMA)
            self.assertEqual(len(self.spawned), 4)
            self.assertEqual(self.spawned[1][1].count("--add-dir"), 2)

    def test_concurrent_turns_cannot_cross_responses(self):
        with ThreadPoolExecutor(max_workers=6) as executor:
            responses = list(
                executor.map(lambda i: self.call(f"turn value {i}")["answer"], range(6))
            )
        self.assertEqual(len(self.spawned), 1)
        for i, response in enumerate(responses):
            self.assertIn(f"USER:\nturn value {i}", response)

    def test_prewarm_idempotent_and_foreground_reuses_worker(self):
        self.assertEqual(self.pool.prewarm("neon", "high"), {"ready": True})
        self.pool.prewarm("neon", "high")
        self.assertIn("request #2", self.call()["answer"])
        self.assertEqual(len(self.spawned), 1)

    def test_target_briefing_is_seeded_once_and_public_status_streams_live(self):
        events = []
        first = self.pool.run(
            "neon",
            "low",
            [{"role": "user", "content": "TEST:progress"}],
            SCHEMA,
            briefing="Target PDF with p {font-size:12pt}",
            on_progress=events.append,
        )
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(
            events[0], {"phase": "thinking", "thought": "Checking the selected heading"}
        )
        self.assertIn("Reference the Turn-0 Target Briefing", first["answer"])
        self.assertIn("request #2", first["answer"])
        second = self.pool.run(
            "neon",
            "low",
            [{"role": "user", "content": "Second edit"}],
            SCHEMA,
            briefing="Updated current structure",
        )
        self.assertIn("request #3", second["answer"])
        worker = next(iter(self.pool._workers.values()))
        self.assertEqual(worker.briefing, "Target PDF with p {font-size:12pt}")
        self.pool.close()
        self.assert_reaped()

    def test_turn_and_token_limits_recycle(self):
        for _ in range(harness.MAX_WARM_TURNS):
            self.call()
        self.assert_reaped()
        self.call("TEST:tokens")
        self.assertEqual(len(self.spawned), 2)
        self.assert_reaped()
        self.call()
        self.assertEqual(len(self.spawned), 3)

    def test_timeout_closes_and_reaps_then_next_request_recovers(self):
        with patch.dict(
            harness.MODELS, {"neon": replace(harness.MODELS["neon"], timeout=0.2)}
        ):
            start = time.monotonic()
            with self.assertRaisesRegex(
                harness.HarnessError, "timed out after 0.2 seconds"
            ):
                self.call("TEST:timeout", images=[PNG])
            self.assertLess(time.monotonic() - start, 3)
        self.assert_reaped()
        self.call()
        self.assertEqual(len(self.spawned), 2)

    def test_environment_override_bounds_real_pipe_wait_and_is_not_inherited(self):
        with patch.dict(os.environ, {"AGENT_DO_GLASS_TIMEOUT": "0.2"}):
            start = time.monotonic()
            with self.assertRaisesRegex(
                harness.HarnessError, "timed out after 0.2 seconds"
            ):
                self.call("TEST:timeout")
            self.assertLess(time.monotonic() - start, 3)
        self.assert_reaped()
        self.assertNotIn("AGENT_DO_GLASS_TIMEOUT", self.spawned[0][2]["env"])

    def test_blocked_stdin_also_obeys_deadline(self):
        def blocked(argv, **kw):
            child = self.real_popen(
                [sys.executable, "-c", "import time; time.sleep(30)"], **kw
            )
            self.spawned.append((child, argv, kw))
            return child

        with (
            patch.object(harness.subprocess, "Popen", side_effect=blocked),
            patch.dict(
                harness.MODELS, {"neon": replace(harness.MODELS["neon"], timeout=0.2)}
            ),
        ):
            start = time.monotonic()
            with self.assertRaisesRegex(harness.HarnessError, "timed out"):
                self.call("x" * 2_000_000)
            self.assertLess(time.monotonic() - start, 3)
        self.assert_reaped()

    def test_close_interrupts_inflight_turn(self):
        errors = []

        def request():
            try:
                self.call("TEST:timeout")
            except harness.HarnessError as exc:
                errors.append(exc)

        thread = threading.Thread(target=request)
        thread.start()
        deadline = time.monotonic() + 2
        while not self.spawned and time.monotonic() < deadline:
            time.sleep(0.001)
        self.pool.close()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assert_reaped()

    def test_interrupted_turn_retires_stream_before_next_request(self):
        self.pool.prewarm("neon", "high")
        worker = next(iter(self.pool._workers.values()))
        with patch.object(worker.lines, "get", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.call("interrupted")
        self.assert_reaped()
        self.assertIn("next request", self.call("next request")["answer"])
        self.assertEqual(len(self.spawned), 2)

    def test_auth_and_invalid_results_fail_closed_without_raw_output(self):
        for tag in ("auth", "stderr-auth", "failure", "schema", "malformed"):
            with self.subTest(tag=tag):
                with self.assertRaises(harness.HarnessError) as caught:
                    self.call("TEST:" + tag, images=[PNG])
                self.assertEqual(
                    isinstance(caught.exception, harness.HarnessUnauthenticated),
                    "auth" in tag,
                )
                detail = str(caught.exception)
                self.assertNotIn("private", detail)
                if tag == "failure":
                    self.assertIn("Context limit exceeded", detail)
                    self.assertIn("[REDACTED]", detail)
                    for secret in (
                        "sk-fixture-only",
                        "fixture-token",
                        "AIzaFixtureOnly",
                    ):
                        self.assertNotIn(secret, detail)
                self.assert_reaped()

    def test_idle_broken_pipe_restarts_once(self):
        self.pool.prewarm("neon", "high")
        child = self.spawned[0][0]
        original = child.stdin
        child.stdin = Mock(write=Mock(side_effect=BrokenPipeError()))
        try:
            self.call()
        finally:
            original.close()
        self.assertEqual(len(self.spawned), 2)

    def test_idle_eof_restarts_once_but_partial_response_never_retries(self):
        self.pool.prewarm("neon", "high")
        with self.assertRaisesRegex(harness.HarnessError, "stream closed"):
            self.call("TEST:eof")
        self.assertEqual(len(self.spawned), 2)
        self.pool.prewarm("neon", "high")
        before = len(self.spawned)
        with self.assertRaisesRegex(harness.HarnessError, "stream closed"):
            self.call("TEST:partial-eof")
        self.assertEqual(len(self.spawned), before)
        self.assert_reaped()

    def test_validation_before_spawn_and_oneshot_runner_precedence(self):
        for kwargs in ({"images": [b"jpeg"]}, {"context_dirs": ["/missing/glass"]}):
            with self.assertRaises(harness.HarnessError):
                self.call(**kwargs)
        self.assertEqual(self.spawned, [])
        runner = Mock(
            return_value=subprocess.CompletedProcess([], 0, json.dumps(ANSWER), "")
        )
        self.assertEqual(
            harness.run_harness(
                "agy", "neon", "high", [], SCHEMA, runner=runner, warm_pool=self.pool
            ),
            ANSWER,
        )
        self.assertEqual(self.spawned, [])
        runner.assert_called_once()

    def test_background_prewarm_opt_out_and_errors(self):
        for env in (
            {"AGENT_DO_GLASS_NO_PREWARM": "1"},
            {"AGENT_DO_GLASS_TEST_MODEL": "fixture"},
        ):
            with patch.dict(os.environ, env):
                self.assertIsNone(self.pool.prewarm_async("neon", "high"))
        self.assertEqual(self.spawned, [])
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                self.pool, "prewarm", side_effect=harness.HarnessError("safe")
            ),
        ):
            thread = self.pool.prewarm_async("neon", "high")
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()

"""Readiness orchestration and v2 4-verb CLI skeleton unit tests (no live browser)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1]
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TOOL))
import design
from design_browser import Browser, DesignError, PageNotReady


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class TransportFixture(Browser):
    """Exercises production readiness orchestration without starting a browser."""

    def __init__(
        self,
        *,
        failure: str | None = None,
        checks: tuple[bool, ...] = (True,),
        step_ms: int = 25,
    ) -> None:
        super().__init__("readiness-unit-fixture")
        self.clock = Clock()
        self.calls: list[tuple[tuple[object, ...], int | None]] = []
        self.failure = failure
        self.checks = iter(checks)
        self.step_ms = step_ms
        self.measured = False
        self.closed = False

    def call(self, *args: object, timeout: int | None = None) -> dict:
        self.calls.append((args, timeout))
        self.clock.now += self.step_ms / 1000
        if args[0] == "wait":
            if args[1] == self.failure:
                raise DesignError("native wait timeout")
            return {"success": True, "data": {"waited": True}}
        if args[0] == "eval":
            script = str(args[1])
            if script == "({width:innerWidth,height:innerHeight})":
                value: object = {"width": 800, "height": 600}
            elif script.startswith("(/* Pure browser DOM line-box"):
                self.measured = True
                value = {"clean": True, "complete": True, "findings": {}}
            else:
                value = next(self.checks)
            return {"success": True, "data": {"result": value}}
        return {"success": True}

    def close(self) -> None:
        self.closed = True

    def measure_fixture(self, options: dict | None = None) -> dict:
        with patch("design_browser.time.monotonic", self.clock):
            return self.measure_dom_lines(
                "https://fixture.invalid", (800, 600), {"settle": options or {}}
            )


class SettleTests(unittest.TestCase):
    def test_default_waits_for_network_before_measurement(self) -> None:
        browser = TransportFixture()
        result = browser.measure_fixture()
        self.assertTrue(browser.measured)
        self.assertEqual(result["settle"]["status"], "ready")
        self.assertEqual(result["settle"]["elapsed_ms"], 25)
        self.assertEqual(
            [s["condition"] for s in result["settle"]["steps"]], ["networkidle"]
        )
        self.assertLess(
            next(i for i, c in enumerate(browser.calls) if c[0][0] == "wait"),
            len(browser.calls) - 1,
        )

    def test_text_readiness_survives_second_network_wait(self) -> None:
        browser = TransportFixture()
        result = browser.measure_fixture(
            {"ready_text": 'Done "loading"\nnow', "timeout_ms": 2000}
        )
        waits = [args for args, _ in browser.calls if args[0] == "wait"]
        self.assertEqual([w[1] for w in waits], ["--stable", "--text", "--stable"])
        self.assertEqual(waits[1][2], 'Done "loading"\nnow')
        self.assertTrue(all(int(a[-1]) > int(b[-1]) for a, b in zip(waits, waits[1:])))
        self.assertTrue(all(s["status"] == "passed" for s in result["settle"]["steps"]))

    def test_javascript_requires_boolean_and_rechecks_readiness(self) -> None:
        browser = TransportFixture(checks=(False, True))
        result = browser.measure_fixture({"ready_js": "window.ready === true"})
        waits = [args for args, _ in browser.calls if args[0] == "wait"]
        self.assertEqual(
            [w[1] for w in waits], ["--stable", "--fn", "--stable", "--fn", "--stable"]
        )
        self.assertEqual(waits[1][2], "((window.ready === true) === true)")
        checks = [
            s for s in result["settle"]["steps"] if s["condition"] == "ready_recheck"
        ]
        self.assertEqual([s["status"] for s in checks], ["not_ready", "passed"])
        self.assertEqual(result["settle"]["ready_js"], "window.ready === true")
        self.assertTrue(browser.measured)

    def test_network_failure_blocks_measurement_and_records_wait(self) -> None:
        browser = TransportFixture(failure="--stable")
        with self.assertRaises(PageNotReady) as raised:
            browser.measure_fixture()
        self.assertFalse(browser.measured)
        audit = raised.exception.audit
        assert audit is not None
        self.assertFalse(audit["clean"])
        self.assertFalse(audit["complete"])
        self.assertEqual(audit["measurement"], "not_run")
        self.assertEqual(audit["settle"]["steps"][0]["status"], "failed")
        self.assertEqual(audit["settle"]["elapsed_ms"], 25)

    def test_missing_ready_signal_blocks_measurement(self) -> None:
        for flag, options in [
            ("--text", {"ready_text": "Ready"}),
            ("--fn", {"ready_js": "false"}),
        ]:
            with self.subTest(flag=flag):
                browser = TransportFixture(failure=flag)
                with self.assertRaises(PageNotReady) as raised:
                    browser.measure_fixture(options)
                self.assertFalse(browser.measured)
                self.assertEqual(
                    raised.exception.settle["steps"][-1]["status"], "failed"
                )

    def test_all_waits_share_one_deadline(self) -> None:
        browser = TransportFixture(step_ms=40)
        with self.assertRaises(PageNotReady) as raised:
            browser.measure_fixture({"ready_text": "Ready", "timeout_ms": 100})
        self.assertFalse(browser.measured)
        self.assertIn("timeout expired", str(raised.exception))
        self.assertEqual(raised.exception.settle["elapsed_ms"], 120)

    def test_invalid_config_never_opens_browser(self) -> None:
        for config in [
            [],
            {"settle": []},
            {"settle": {"ready_text": ""}},
            {"settle": {"ready_js": "  "}},
            {"settle": {"timeout_ms": 0}},
            {"settle": {"timeout_ms": True}},
            {"settle": {"timeout_ms": 1.5}},
            {"settle": {"ready_text": "Ready", "ready_js": "true"}},
            {"settle": {"unknown": True}},
        ]:
            with self.subTest(config=config):
                browser = TransportFixture()
                with self.assertRaises(DesignError):
                    browser.measure_dom_lines(
                        "https://fixture.invalid", (800, 600), config
                    )  # type: ignore[arg-type]
                self.assertEqual(browser.calls, [])

    def test_native_wait_timeout_gets_transport_response_allowance(self) -> None:
        with patch("design_browser.agent_do", return_value='{"success":true}') as cli:
            Browser("fixture").call("wait", "--stable", "--timeout-ms", 1000, timeout=2)
        cli.assert_called_once_with(
            "browse",
            "--session",
            "fixture",
            "--json",
            "--timeout",
            "2",
            "wait",
            "--stable",
            "--timeout-ms",
            1000,
        )


class CliSkeletonTests(unittest.TestCase):
    def test_help_exposes_exact_four_stateless_verbs(self) -> None:
        help_text = design.build_parser().format_help()
        for verb in ("init", "asset", "canvas", "audit"):
            self.assertIn(verb, help_text)
        for dead in ("imagine", "reproduce", "ballot", "measure", "polish"):
            self.assertNotIn(f"  {dead} ", help_text)

    def test_all_four_verbs_parse_contract_flags_and_dispatch(self) -> None:
        parser = design.build_parser()
        invocations = [
            (
                [
                    "init",
                    "--explore",
                    "3",
                    "--archetype",
                    "almanac",
                    "--lint",
                    "--dir",
                    ".",
                    "--json",
                ],
                "init",
            ),
            (
                [
                    "asset",
                    "layers",
                    "editorial studio",
                    "--out",
                    "public/hero",
                    "--plates",
                    "3",
                    "--json",
                ],
                "asset",
            ),
            (
                [
                    "canvas",
                    "http://localhost:3000",
                    "--watch",
                    "--cdp",
                    "9222",
                    "--session",
                    "dev",
                    "--json",
                ],
                "canvas",
            ),
            (
                [
                    "audit",
                    "http://localhost:3000",
                    "--routes",
                    "/proto-1,/proto-2",
                    "--bolder",
                    "#hero",
                    "--viewports",
                    "375x812,1440x900",
                    "--no-vision",
                    "--json",
                ],
                "audit",
            ),
            (["audit", "--fast", "app/page.tsx", "app/globals.css", "--json"], "audit"),
        ]
        for argv, expected_verb in invocations:
            with self.subTest(argv=argv):
                parsed = parser.parse_args(argv)
                self.assertEqual(parsed.verb, expected_verb)

        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            project = Path(tmpdir)
            history_file = project / "history.json"
            with patch.dict(
                os.environ,
                {"AGENT_DO_DESIGN_HISTORY": str(history_file)},
                clear=False,
            ):
                # 1. init --explore 3 + --lint
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = design.main(
                        ["init", "--explore", "3", "--dir", str(project), "--json"]
                    )
                self.assertEqual(code, 0, err.getvalue())
                init_payload = json.loads(out.getvalue())
                self.assertEqual(len(init_payload["prototypes"]), 3)
                self.assertTrue((project / "DESIGN.md").is_file())
                self.assertTrue((project / ".design" / "tokens.css").is_file())

                # 2. audit --fast against a clean token-bound component
                comp = project / "Hero.tsx"
                comp.write_text(
                    "export function Hero() {\n"
                    "  return (\n"
                    '    <section style={{ background: "var(--color-paper)", color: "var(--color-ink)" }}>\n'
                    "      <h1>Precision Material Field</h1>\n"
                    "    </section>\n"
                    "  );\n"
                    "}\n",
                    encoding="utf-8",
                )
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = design.main(
                        [
                            "audit",
                            "--fast",
                            str(comp),
                            "--design",
                            str(project / "DESIGN.md"),
                            "--json",
                        ]
                    )
                self.assertEqual(code, 0, err.getvalue())
                audit_payload = json.loads(out.getvalue())
                self.assertTrue(audit_payload["clean"])

                # 3. asset svg dispatch (pure-vector mocked media_call)
                svg_bytes = (
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
                    '<g id="bg"><rect width="120" height="120" fill="#111111"/></g>'
                    '<g id="fg"><circle cx="60" cy="60" r="36" fill="#d95d39"/></g>'
                    "</svg>"
                )
                with patch(
                    "design_asset.media_call",
                    return_value={"text": svg_bytes, "images": []},
                ):
                    out, err = io.StringIO(), io.StringIO()
                    with (
                        contextlib.redirect_stdout(out),
                        contextlib.redirect_stderr(err),
                    ):
                        code = design.main(
                            [
                                "asset",
                                "svg",
                                "calibration reticle",
                                "--pure-vector",
                                "--design",
                                str(project / "DESIGN.md"),
                                "--out",
                                str(project / "public" / "mark"),
                                "--json",
                            ]
                        )
                self.assertEqual(code, 0, err.getvalue())
                asset_payload = json.loads(out.getvalue())
                self.assertEqual(asset_payload["kind"], "svg-layered")

                # 4. canvas dispatch (fail-closed validation on missing scheme without Stage 2 stub)
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = design.main(
                        [
                            "canvas",
                            "not-a-valid-url",
                            "--design",
                            str(project / "DESIGN.md"),
                            "--json",
                        ]
                    )
                self.assertEqual(code, 2)
                canvas_err = json.loads(err.getvalue())
                self.assertEqual(canvas_err["verb"], "canvas")
                self.assertNotIn("Stage 2", canvas_err["error"])


class WaitCommandTests(unittest.TestCase):
    def build(self, *args: str) -> subprocess.CompletedProcess[str]:
        script = 'source <(sed \'$d\' "$1"); shift; build_wait_cmd "$@"'
        return subprocess.run(
            [
                "bash",
                "-c",
                script,
                "fixture",
                str(ROOT / "tools/agent-browse/agent-browse"),
                *args,
            ],
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )

    def test_wait_conditions_are_json_encoded_and_bounded(self) -> None:
        cases = [
            ("--text", 'Ready "now"\\next\nline', "text"),
            ("--fn", '() => window.ready === "yes"', "expression"),
            ("--url", '**/ready?value="yes"', "url"),
        ]
        for flag, value, field in cases:
            with self.subTest(flag=flag):
                result = self.build(flag, value, "--timeout-ms", "1234")
                self.assertEqual(result.returncode, 0, result.stderr)
                command = json.loads(result.stdout)
                self.assertEqual(command[field], value)
                self.assertEqual(command["timeout"], 1234)
                self.assertEqual(
                    command["action"], "waitforfunction" if flag == "--fn" else "wait"
                )

    def test_network_selector_and_duration(self) -> None:
        for args, expected in [
            (
                ("--stable", "--timeout-ms", "2345"),
                {"state": "networkidle", "timeout": 2345},
            ),
            (('[data-ready="yes"]',), {"selector": '[data-ready="yes"]'}),
            (("20",), {"timeout": 20}),
        ]:
            result = self.build(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            command = json.loads(result.stdout)
            for key, value in expected.items():
                self.assertEqual(command[key], value)

    def test_invalid_waits_are_refused(self) -> None:
        for args in [
            (),
            ("--text",),
            ("--fn", ""),
            ("--stable", "--timeout-ms", "0"),
            ("--stable", "--timeout-ms", "NaN"),
            ("--unknown",),
            ("10", "--timeout-ms", "20"),
        ]:
            with self.subTest(args=args):
                result = self.build(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    (ROOT / ".dev").mkdir(exist_ok=True)
    unittest.main()

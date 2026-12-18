"""CLI workflows with real artifacts and headless Web/PDF I/O; model responses are fixtures.

Native AX and screenshot I/O are fixture boundaries. No desktop app launches.
"""

from contextlib import redirect_stdout, redirect_stderr
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from functools import partial
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

TEST_DIR = Path(__file__).resolve().parent
TOOL = TEST_DIR.parent
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TEST_DIR))
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(ROOT / "tools/agent-design"))
from test_glass_excel import fixture as workbook_fixture
from test_glass_pdf import fixture as pdf_fixture
import glass
import glass_excel as excel
import glass_pdf as pdf
from glass_session import GlassSession

ANSWER = {
    "answer": "Check the stated assumption against the inputs.",
    "citations": [],
    "contradictions": [],
    "suggested_edit": "Clarify the assumption.",
}


class GlassCLI(unittest.TestCase):
    def setUp(self):
        directory = ROOT / ".dev/glass-e2e"
        directory.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.response = self.root / "response.json"
        self.response.write_text(json.dumps(ANSWER))
        self.env = {
            **os.environ,
            "AGENT_DO_GLASS_TEST_MODEL": str(self.response),
            "AGENT_BROWSER_HEADED": "0",
        }
        self.env.pop("AGENT_OBSIDIAN_VAULT_PATH", None)

    def cli(self, *args, response=None, ok=True):
        if response is not None:
            self.response.write_text(json.dumps(response))
        process = subprocess.run(
            [sys.executable, str(TOOL / "glass.py"), *map(str, args), "--json"],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(process.returncode == 0, ok, process.stderr or process.stdout)
        return json.loads(process.stdout if ok else process.stderr)

    def test_exact_verbs_and_native_shorthand(self):
        self.assertEqual(
            set(glass.build_parser()._subparsers._group_actions[0].choices),
            {"open", "inspect", "ask", "apply", "undo"},
        )
        import glass_web_app

        with patch.object(glass_web_app, "run_canvas", return_value=0) as opened:
            self.assertEqual(glass.main(["--ios", "--metro"]), 0)
            self.assertTrue(opened.call_args.args[0].ios)

    def test_workbook_cli_threads_edits_and_out_of_order_undo(self):
        path = workbook_fixture(self.root / "financial.xlsx")
        snapshot = self.cli("inspect", path, "--select", "Assumptions!B4")
        self.assertIn("workbook", snapshot["snapshot"])
        before = path.read_bytes()
        asked = self.cli(
            "ask",
            path,
            "What drives this?",
            "--select",
            "Assumptions!B4",
            response=ANSWER,
        )
        self.assertEqual(path.read_bytes(), before)
        thread = asked["thread"]["thread_id"]
        self.cli(
            "ask", path, "What would disprove it?", "--thread", thread, response=ANSWER
        )
        self.assertEqual(len(self.cli("inspect", path)["threads"][0]["turns"]), 2)

        def plan(cell, value):
            return {
                "summary": "Changed " + cell,
                "edits": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": cell,
                        "value": value,
                    }
                ],
            }

        first = self.cli(
            "apply", path, "--from-thread", thread, response=plan("B4", 200)
        )["transaction"]
        self.cli("apply", path, "Increase cash", response=plan("B8", 12000))
        self.cli("undo", path, first["tx_id"])
        model = excel.load_workbook_model(path)
        self.assertEqual(model.sheets["Assumptions"].cells["B4"].value, 100)
        self.assertEqual(model.sheets["Assumptions"].cells["B8"].value, 12000)
        self.assertTrue(excel.verify_workbook_integrity(model)["ok"])
        with excel.ExcelGlassServer(path) as server:
            self.assertEqual(len(server.workbook()["threads"]), 1)
            self.assertEqual(len(server.workbook()["transactions"]), 1)
        self.cli("undo", path)

    def test_pdf_binder_cli_reflow_and_out_of_order_rebuild(self):
        path = self.root / "binder.pdf"
        pages = [
            ["Budget", "Revenue is 100 dollars."],
            ["Staffing", "There are twelve analysts."],
        ]
        pdf_fixture(path, pages)
        sources = []
        for index, lines in enumerate(pages):
            source = self.root / f"section-{index}.md"
            source.write_text("# " + lines[0] + "\n\n" + lines[1] + "\n")
            sources.append(source)
        path.with_suffix(".glass-sources.json").write_text(
            json.dumps(
                {
                    "sources": [
                        {"path": p.name, "pages": [i + 1]}
                        for i, p in enumerate(sources)
                    ]
                }
            )
        )
        self.assertEqual(len(self.cli("inspect", path)["snapshot"]["pages"]), 2)
        before = path.read_bytes()
        asked = self.cli(
            "ask",
            path,
            "Reconcile the staffing assumption",
            "--select",
            "p2",
            response=ANSWER,
        )
        self.assertEqual(before, path.read_bytes())

        def edit(source, search, replacement):
            return {
                "summary": "Updated source",
                "edits": [
                    {"path": str(source), "search": search, "replacement": replacement}
                ],
            }

        first = self.cli(
            "apply",
            path,
            "Update revenue",
            response=edit(sources[0], "100 dollars", "120 dollars"),
        )["transaction"]
        self.cli(
            "apply",
            path,
            "--from-thread",
            asked["thread"]["thread_id"],
            response=edit(sources[1], "twelve analysts", "fourteen analysts"),
        )
        self.cli("undo", path, first["tx_id"])
        text = "\n".join(p.text for p in pdf.index_pdf_document(path).pages)
        self.assertIn("100 dollars", text)
        self.assertIn("fourteen analysts", text)
        self.assertNotIn("120 dollars", text)

    def test_orphan_pdf_fit_mode_survives_cli_apply_and_undo(self):
        path = self.root / "orphan.pdf"
        pdf_fixture(
            path, [["A long heading", "Keep this separate body line."]], dark=True
        )
        before = path.read_bytes()
        result = self.cli(
            "apply",
            path,
            "Fit the heading on one line",
            "--select",
            "p1:35,50,300,38",
            "--harness",
            "codex",
            "--model",
            "astra",
            "--effort",
            "high",
            response={
                "summary": "Fit heading",
                "edits": [
                    {
                        "type": "replace_rect_text",
                        "page": 1,
                        "x": 35,
                        "y": 50,
                        "width": 300,
                        "height": 38,
                        "text": "A longer fitted heading",
                        "fit_mode": "single_line",
                    }
                ],
            },
        )
        index = pdf.index_pdf_document(path)
        self.assertIn("A longer fitted heading", index.pages[0].text)
        self.assertIn("Keep this separate body line.", index.pages[0].text)
        self.cli("undo", path, result["transaction"]["tx_id"])
        self.assertEqual(path.read_bytes(), before)

    def test_web_cli_headless_context_and_source_transactions(self):
        (self.root / "index.html").write_text(
            "<html><body><main><h1>Budget</h1><p>Revenue is 100.</p></main></body></html>"
        )
        (self.root / "DESIGN.md").write_text("# Design\n")
        source = self.root / "App.tsx"
        source.write_text(
            "export const App = () => <main>\n<h1>Budget</h1>\n<p>Revenue</p>\n<footer>Cash</footer>\n</main>;\n"
        )

        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(Handler, directory=str(self.root))
        )
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/"
        name = "glass-e2e-" + self.root.name
        self.addCleanup(
            lambda: subprocess.run(
                [str(ROOT / "agent-do"), "browse", "--session", name, "close"],
                capture_output=True,
            )
        )
        common = [
            "--session",
            name,
            "--select",
            "App.tsx:2",
            "--design",
            self.root / "DESIGN.md",
        ]
        self.assertIn(
            "landmarks", self.cli("inspect", url, *common)["snapshot"]["snapshot"]
        )
        before = source.read_bytes()
        asked = self.cli("ask", url, "Explain this page", *common, response=ANSWER)
        self.assertEqual(before, source.read_bytes())

        def edit(a, b):
            return {
                "summary": "Changed heading",
                "edits": [{"file": "App.tsx", "search": a, "replace": b}],
            }

        first = self.cli(
            "apply", url, "Change heading", *common, response=edit("Budget", "Plan")
        )["transaction"]
        self.cli(
            "apply",
            url,
            "--from-thread",
            asked["thread"]["thread_id"],
            *common,
            response=edit("Cash", "Reserves"),
        )
        self.cli("undo", url, first["tx_id"])
        self.assertIn("Budget", source.read_text())
        self.assertIn("Reserves", source.read_text())
        plan = edit("Budget", "Plan")
        plan["create_files"] = [{"file": "notes.css", "content": "/* Glass edit */\n"}]
        created = self.cli("apply", url, "Add a stylesheet", *common, response=plan)[
            "transaction"
        ]
        self.assertTrue((self.root / "notes.css").is_file())
        self.cli("undo", url, created["tx_id"])
        self.assertFalse((self.root / "notes.css").exists())
        self.assertIn("Budget", source.read_text())

    def test_swiftui_cli_with_ax_fixture_boundary(self):
        source = self.root / "View.swift"
        source.write_text("import SwiftUI\n// Title\n\n\n// Footer\n")
        (self.root / "DESIGN.md").write_text("# Design\n")
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)

        def context(session, anchor, question="", *, images=False, editing=False):
            return {
                "snapshot": {
                    "elements": [{"role": "heading", "source_file": str(source)}]
                },
                "sources": {str(source): source.read_text()},
            }, []

        def call(argv, response=ANSWER):
            self.response.write_text(json.dumps(response))
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.dict(os.environ, self.env),
                patch.object(GlassSession, "context", context),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = glass.main(argv + ["--json"])
            self.assertEqual(code, 0, err.getvalue())
            return json.loads(out.getvalue())

        target = ["--app", "FixtureApp"]
        call(["inspect", *target])
        before = source.read_bytes()
        call(["ask", "Why this heading?", *target])
        self.assertEqual(source.read_bytes(), before)

        def edit(a, b):
            return {
                "summary": "Changed source",
                "edits": [{"file": "View.swift", "search": a, "replace": b}],
            }

        first = call(["apply", "Change title", *target], edit("Title", "Plan"))[
            "transaction"
        ]
        call(["apply", "Change footer", *target], edit("Footer", "Reserves"))
        call(["undo", first["tx_id"], *target])
        self.assertIn("Title", source.read_text())
        self.assertIn("Reserves", source.read_text())


class Wave3Integration(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from glass_core import classify_target
        from dataclasses import asdict

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / "binder.pdf"
        self.path.write_bytes(b"PDF fixture boundary")
        self.sources = []
        self.pages = []
        for number in range(1, 42):
            text = f"Page {number}: revenue and expense assumptions remain available."
            source = self.root / f"section-{number}.md"
            source.write_text(text)
            self.sources.append(source)
            self.pages.append(
                pdf.PdfPage(
                    number,
                    text,
                    600,
                    800,
                    lines=[
                        {
                            "text": char,
                            "box_2d": [1.23456789, 2.3456789, 3.456789, 4.56789],
                        }
                        for char in text
                    ],
                    headings=[f"Section {number}"],
                )
            )
        self.css = self.root / "starry-print.css"
        self.css.write_text("h1 { white-space: nowrap; }")
        self.index = pdf.PdfIndex(self.path, self.pages, {}, "digest")
        self.backing = pdf.PdfSources(
            self.sources, dict(enumerate(self.sources, 1)), [self.css]
        )
        self.session = GlassSession(
            classify_target(str(self.path)),
            SimpleNamespace(harness="codex", model="astra", effort="max"),
        )
        self.old_context = {
            "toc": self.index.toc,
            "pages": [asdict(p) for p in self.pages],
            "artifact_sha256": "digest",
            "sources": {str(p): p.read_text() for p in self.sources + [self.css]},
            "orphan_pages": [],
        }

    def context(self, select="p20", *, editing=True, question="Fit on one line"):
        anchor = self.session.anchor(select)
        if select is None:
            anchor.locator.pop("page", None)
        with (
            patch.object(pdf, "index_pdf_document", return_value=self.index),
            patch.object(pdf, "discover_pdf_sources", return_value=self.backing),
        ):
            return self.session.context(anchor, question, editing=editing)[0]

    def test_41_page_context_preserves_text_geometry_and_scopes_sources(self):
        context = self.context()
        self.assertEqual(
            [p["text"] for p in context["pages"]], [p.text for p in self.pages]
        )
        self.assertEqual(
            [p["page"] for p in context["pages"] if "lines" in p], [19, 20, 21]
        )
        self.assertEqual(
            set(context["sources"]), {str(self.sources[19]), str(self.css)}
        )
        self.assertEqual(len(context["page_source_map"]), 41)
        before, after = (
            len(json.dumps(self.old_context).encode()),
            len(json.dumps(context).encode()),
        )
        self.assertLess(after, before / 5)
        print(
            f"\n41-page synthetic context JSON: {before} -> {after} bytes ({before / after:.2f}x); full text retained"
        )

    def test_whole_document_and_question_sources(self):
        self.assertEqual(len(self.context(None)["sources"]), 42)
        self.assertEqual(len(self.context(editing=False)["sources"]), 42)
        self.assertEqual(
            [p["page"] for p in self.context("p1")["pages"] if "lines" in p], [1, 2]
        )
        self.assertEqual(
            [p["page"] for p in self.context("p41")["pages"] if "lines" in p], [40, 41]
        )

    def test_raw_markdown_ocr_fitting_uses_visual_surgery_only_with_explicit_region(
        self,
    ):
        self.backing.stylesheets = []
        self.pages[19].lines[0]["ocr"] = True
        region = self.context("p20:10,20,200,40")
        self.assertEqual(region["sources"], {})
        self.assertEqual(region["edit_route"], "visual_region_surgery")
        self.assertTrue(self.context()["sources"])
        self.assertTrue(
            self.context("p20:10,20,200,40", question="Change revenue to 100")[
                "sources"
            ]
        )
        self.backing.stylesheets = [self.css]
        self.assertTrue(self.context("p20:10,20,200,40")["sources"])

    def test_unmapped_page_cannot_trigger_source_rebuild(self):
        self.backing.page_sources.pop(20)
        self.assertEqual(self.context()["sources"], {})

    def test_cli_and_event_choices_share_canonical_router(self):
        from glass_harness import MODELS
        from glass_core import GlassError

        for verb in ("open", "ask", "apply"):
            for model, spec in MODELS.items():
                args = glass.build_parser().parse_args(
                    [
                        verb,
                        str(self.path),
                        "--harness",
                        spec.harness,
                        "--model",
                        model,
                        "--effort",
                        "max",
                    ]
                )
                self.assertEqual(
                    (args.model, args.harness, args.effort),
                    (model, spec.harness, "max"),
                )
        args = glass.build_parser().parse_args(
            ["open", str(self.path), "--harness", "codex"]
        )
        from glass_core import classify_target

        self.assertEqual(
            GlassSession(classify_target(str(self.path)), args).router.model, "astra"
        )
        router = self.session.model_router(
            {"harness": "agy", "model": "Carbon", "effort": "low"}
        )
        self.assertEqual(
            (router.harness, router.model, router.effort), ("agy", "carbon", "low")
        )
        self.assertIn(self.root, router.context_dirs)
        with self.assertRaises(GlassError):
            self.session.model_router({"harness": "claude", "model": "astra"})

    def test_web_edit_and_ask_use_oauth_router_and_png_bytes(self):
        import glass_core
        import glass_web_app as web
        from glass_core import classify_target

        target = self.root / "App.tsx"
        target.write_text("export const App = () => <h1>Before</h1>;")
        live = web.LiveEditSession(
            project_root=self.root,
            cwd=self.root,
            target=classify_target("http://localhost:3000"),
            harness="codex",
            model="astra",
            effort="max",
            browser_screenshot=lambda: {"base64": "iVBORw0KGgo="},
        )
        packet = {
            "kind": "annotation",
            "comment": "Change heading",
            "sourceFile": str(target),
            "harness": "codex",
            "model": "sol",
            "effort": "low",
        }
        plan = {
            "summary": "Changed heading",
            "edits": [{"search": "Before", "replace": "After"}],
        }
        with (
            patch.object(glass_core, "run_harness", side_effect=[plan, ANSWER]) as run,
            patch.object(
                glass_core,
                "hydrate_credentials",
                side_effect=AssertionError("OAuth must not hydrate keys"),
            ),
        ):
            result = web.apply_live_canvas_event(packet, live)
            self.assertTrue(result["ok"], result)
            self.assertIn("After", target.read_text())
            result = web.apply_live_canvas_event(
                {**packet, "kind": "ask", "prompt": "Why?"}, live
            )
            self.assertTrue(result["ok"], result)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[:3], ("codex", "sol", "low"))
            self.assertIn(self.root, call.kwargs["context_dirs"])
        self.assertEqual(run.call_args.args[5], [b"\x89PNG\r\n\x1a\n"])

    def test_pdf_launch_forwards_controls_and_events_without_launching_app(self):
        from glass_session import open_document
        from unittest.mock import MagicMock

        args = glass.build_parser().parse_args(
            [
                "open",
                str(self.path),
                "--harness",
                "codex",
                "--model",
                "astra",
                "--effort",
                "max",
            ]
        )
        process = MagicMock()
        process.stdout = [
            json.dumps(
                {
                    "type": "ask_selection",
                    "page": 20,
                    "harness": "agy",
                    "model": "carbon",
                    "effort": "low",
                    "prompt": "Why?",
                }
            )
        ]
        with (
            patch.object(
                pdf, "ensure_pdf_glass_binary", return_value=Path("/fixture/pdf_glass")
            ),
            patch("glass_session.subprocess.Popen") as launch,
            patch.object(self.session, "ask") as ask,
        ):
            launch.return_value.__enter__.return_value = process
            open_document(self.session, args)
        command = launch.call_args.args[0]
        self.assertEqual(
            command[-6:],
            ["--harness", "codex", "--model", "astra", "--effort", "xhigh"],
        )
        self.assertEqual(
            (
                self.session.router.harness,
                self.session.router.model,
                self.session.router.effort,
            ),
            ("agy", "carbon", "low"),
        )
        ask.assert_called_once()


if __name__ == "__main__":
    unittest.main()

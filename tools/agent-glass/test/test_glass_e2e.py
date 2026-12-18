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

        def context(session, anchor, question="", *, images=False):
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


if __name__ == "__main__":
    unittest.main()

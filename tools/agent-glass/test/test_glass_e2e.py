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
import select
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.request import urlopen

TEST_DIR = Path(__file__).resolve().parent
TOOL = TEST_DIR.parent
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TEST_DIR))
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(ROOT / "tools/agent-design"))
from test_glass_excel import fixture as workbook_fixture  # noqa: E402
from test_glass_pdf import fixture as pdf_fixture  # noqa: E402
import glass  # noqa: E402
import glass_excel as excel  # noqa: E402
import glass_pdf as pdf  # noqa: E402
from glass_core import GlassModelRouter, classify_target  # noqa: E402
from glass_session import GlassSession, PROCESS_CATALOG, _TurnProgress  # noqa: E402

ANSWER = {
    "mechanics": "",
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

    def test_all_thirteen_processes_through_real_workbook_session(self):
        path = workbook_fixture(self.root / "processes.xlsx")
        with patch.dict(os.environ, {"AGENT_DO_GLASS_HOME": str(self.root / "vault")}):
            session = GlassSession(classify_target(str(path)))
            self.addCleanup(session.close)
            for number, (process, scene) in enumerate(PROCESS_CATALOG.items()):
                with self.subTest(process=process):
                    inquiry = scene["action"] == "answer"
                    response = {
                        "action": scene["action"],
                        "process": process,
                        "thought": "Checking the selected cells.",
                        "summary": "Updated growth." if not inquiry else "",
                        "edits": []
                        if inquiry
                        else [
                            {
                                "op": "set_cell",
                                "sheet": "Assumptions",
                                "cell": "B4",
                                "value": 200 + number,
                            }
                        ],
                        "mechanics": "",
                        "answer": "The growth assumption drives the forecast [Assumptions!B4]."
                        if inquiry
                        else "",
                        "citations": ["[Assumptions!B4]"] if inquiry else [],
                    }
                    session.router = GlassModelRouter(
                        model_callable=lambda *args, **kwargs: response
                    )
                    before = path.read_bytes()
                    anchor = session.anchor("Assumptions!B4")
                    events = []
                    with _TurnProgress(
                        events.append, session, "Inspect growth", anchor
                    ) as update:
                        result = session.interact(
                            "Inspect growth", anchor=anchor, on_progress=update
                        )
                    self.assertEqual(result["intent"], "ask" if inquiry else "apply")
                    routed = [event for event in events if event["process"] == process]
                    self.assertTrue(routed)
                    self.assertEqual(routed[0]["steps"][1]["state"], "active")
                    self.assertEqual(events[-1]["process"], process)
                    self.assertFalse(events[-1]["active"])
                    self.assertEqual(len(events[-1]["steps"]), 3 if inquiry else 4)
                    self.assertEqual(
                        events[-1]["boss_hp"],
                        0.0 if scene["family"] == "battle" else 1.0,
                    )
                    if inquiry:
                        self.assertEqual(path.read_bytes(), before)
                        self.assertNotIn("checkpoint", json.dumps(routed).lower())
                        self.assertIsNone(
                            result["thread"]["turns"][-1]["suggested_edit"]
                        )
                    else:
                        self.assertNotEqual(path.read_bytes(), before)
                        self.assertEqual(
                            excel.load_workbook_model(path)
                            .sheets["Assumptions"]
                            .cells["B4"]
                            .value,
                            200 + number,
                        )
                        self.assertEqual(
                            events[-1]["steps"][2]["label"],
                            "Recalculating dependent formulas",
                        )
            self.assertEqual(len(session.journal.list_transactions()), 9)

    def test_passive_discovery_routes_and_legacy_thread_apply(self):
        path = workbook_fixture(self.root / "passive-processes.xlsx")
        with patch.dict(os.environ, {"AGENT_DO_GLASS_HOME": str(self.root / "vault")}):
            session = GlassSession(classify_target(str(path)))
            self.addCleanup(session.close)
            before = path.read_bytes()
            for process in ("explain", "synthesize", "audit", "lineage"):
                response = {**ANSWER, "process": process}
                session.router = GlassModelRouter(
                    model_callable=lambda *args, **kwargs: response
                )
                events = []
                anchor = session.anchor("Assumptions!B4")
                with _TurnProgress(
                    events.append, session, "Explain growth", anchor, passive=True
                ) as update:
                    result = session.interact(
                        "Explain growth",
                        anchor=anchor,
                        passive=True,
                        on_progress=update,
                    )
                self.assertEqual(events[0]["process"], "explain")
                self.assertEqual(events[-1]["process"], process)
                self.assertTrue(all(len(event["steps"]) == 3 for event in events))
                self.assertNotIn("checkpoint", json.dumps(events).lower())
                self.assertEqual(path.read_bytes(), before)
            # Saved historical suggestions still drive explicit --from-thread edits.
            received = []

            def edit(*args, **kwargs):
                received.append(args)
                return {
                    "summary": "Updated assumption.",
                    "edits": [
                        {
                            "op": "set_cell",
                            "sheet": "Assumptions",
                            "cell": "B4",
                            "value": 300,
                        }
                    ],
                }

            session.router = GlassModelRouter(model_callable=edit)
            session.apply("", from_thread=result["thread"]["thread_id"])
            self.assertIn(ANSWER["suggested_edit"], json.dumps(received))
            self.assertEqual(
                excel.load_workbook_model(path).sheets["Assumptions"].cells["B4"].value,
                300,
            )

    def test_checkpoint_export_and_restore_cli(self):
        path = workbook_fixture(self.root / "versions.xlsx")
        original = path.read_bytes()
        self.cli(
            "apply",
            path,
            "Set growth",
            response={
                "summary": "Changed growth",
                "edits": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "value": 250,
                    }
                ],
            },
        )
        changed = path.read_bytes()
        cp = self.cli("undo", path, "--checkpoint", "Forecast")["checkpoint"]
        self.assertEqual(cp["label"], "Forecast")
        exported = self.root / "original.xlsx"
        self.cli("undo", path, "--export", exported, "--from", "original")
        self.assertEqual(exported.read_bytes(), original)
        self.cli("undo", path, "--revert", "original")
        self.assertEqual(path.read_bytes(), original)
        self.cli("undo", path, "--revert", cp["checkpoint_id"])
        self.assertEqual(path.read_bytes(), changed)
        history = self.cli("undo", path, "--list")
        self.assertEqual(len(history["checkpoints"]), 1)
        self.assertTrue(history["original"]["available"])
        self.cli("undo", path, "--from", "original", ok=False)
        self.cli("undo", path, "--export", path, ok=False)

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

    def open_pdf(self, path, *flags, events=(), ok=True):
        """Exercise CLI + session against real files, with only the window mocked."""
        process = MagicMock()
        process.stdout = [json.dumps(event) for event in events]
        popen = subprocess.Popen
        binary = str(pdf.ensure_pdf_glass_binary())
        window = MagicMock()
        window.__enter__.return_value = process

        def launch_boundary(command, *args, **kwargs):
            if command[:2] == [binary, "--ui"]:
                return window
            return popen(command, *args, **kwargs)

        out, err = io.StringIO(), io.StringIO()
        with (
            patch(
                "glass_session.subprocess.Popen", side_effect=launch_boundary
            ) as launch,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = glass.main(["open", str(path), *flags])
        self.assertEqual(code == 0, ok, err.getvalue())
        if not ok:
            self.assertFalse(
                any(c.args[0][:2] == [binary, "--ui"] for c in launch.call_args_list)
            )
        return [json.loads(c.args[0]) for c in process.stdin.write.call_args_list]

    def pdf_edit(self, path, page=1, **kwargs):
        return self.cli(
            "apply",
            path,
            "Highlight the heading",
            response={
                "summary": "Highlight heading",
                "edits": [
                    {
                        "type": "add_highlight",
                        "page": page,
                        "x": 35,
                        "y": 35,
                        "width": 300,
                        "height": 35,
                    }
                ],
            },
            **kwargs,
        )["transaction"]

    def open_workbook(self, path, *flags):
        """Start the real loopback CLI server, read its state, then interrupt it."""
        with subprocess.Popen(
            [sys.executable, str(TOOL / "glass.py"), "open", str(path), *flags],
            cwd=self.root,
            env={**self.env, "AGENT_DO_GLASS_EXCEL_BACKEND": "web"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as process:
            try:
                self.assertTrue(
                    select.select([process.stdout], [], [], 15)[0],
                    "Server did not start",
                )
                line = process.stdout.readline()
                self.assertTrue(line, "Server exited before reporting its URL")
                url = json.loads(line)["url"]
                with urlopen(url + "/api/workbook", timeout=10) as response:
                    result = json.load(response)
            finally:
                process.send_signal(signal.SIGINT)
                _, err = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, err)
            return result

    def test_workbook_open_resume_fresh_reset_and_named_session(self):
        path = workbook_fixture(self.root / "open.xlsx")
        self.cli("ask", path, "Default?", response=ANSWER)
        named = ["--session", "forecast"]
        self.cli("ask", path, "Named?", *named, response=ANSWER)
        self.cli(
            "apply",
            path,
            "Update price",
            *named,
            response={
                "summary": "Update price",
                "edits": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "value": 200,
                    }
                ],
            },
        )
        edited = path.read_bytes()
        state = self.open_workbook(path, *named)
        self.assertEqual(len(state["threads"]), 1)
        self.assertEqual(len(state["transactions"]), 1)
        state = self.open_workbook(path, *named, "--fresh")
        self.assertEqual(state["threads"], [])
        self.assertEqual(len(state["transactions"]), 1)
        self.assertEqual(path.read_bytes(), edited)
        state = self.open_workbook(path, *named, "--reset")
        self.assertEqual(state["threads"], [])
        self.assertEqual(state["transactions"], [])
        self.assertEqual(
            excel.load_workbook_model(path).sheets["Assumptions"].cells["B4"].value, 100
        )
        self.assertEqual(len(self.cli("inspect", path)["threads"]), 1)

    def test_pdf_default_resume_fresh_and_reset(self):
        path = self.root / "lifecycle.pdf"
        pdf_fixture(path, [["Baseline"]])
        baseline = path.read_bytes()
        self.cli("ask", path, "Why?", response=ANSWER)
        tx = self.pdf_edit(path)
        edited = path.read_bytes()
        self.assertNotEqual(edited, baseline)
        messages = self.open_pdf(path, events=[{"type": "ready"}])
        self.assertEqual(len(messages[0]["items"]), 1)
        self.assertEqual(messages[1]["items"][0]["id"], tx["tx_id"])
        self.assertEqual(path.read_bytes(), edited)
        messages = self.open_pdf(path, "--fresh", events=[{"type": "ready"}])
        self.assertEqual(messages[0]["items"], [])
        self.assertEqual(len(messages[1]["items"]), 1)
        self.assertEqual(path.read_bytes(), edited)
        self.cli("ask", path, "Again?", response=ANSWER)
        messages = self.open_pdf(path, "--reset", events=[{"type": "ready"}])
        self.assertEqual([m["items"] for m in messages], [[], []])
        self.assertEqual(path.read_bytes(), baseline)
        self.assertEqual(self.cli("undo", path, "--list")["transactions"], [])

    def test_cli_bulk_undo_clear_threads_and_lock_baseline(self):
        path = self.root / "bulk.pdf"
        pdf_fixture(path, [["First"], ["Second"]])
        baseline = path.read_bytes()
        first = self.pdf_edit(path)
        second = self.pdf_edit(path, 2)
        self.cli("ask", path, "Why?", response=ANSWER)
        result = self.cli("undo", path, "--all", "--clear-threads")
        self.assertEqual(result["reverted_count"], 2)
        self.assertEqual(
            [t["tx_id"] for t in result["reverted"]], [second["tx_id"], first["tx_id"]]
        )
        self.assertEqual(result["cleared_threads"], 1)
        self.assertEqual(path.read_bytes(), baseline)
        self.assertTrue(all(t["status"] == "undone" for t in result["transactions"]))
        self.pdf_edit(path)
        edited = path.read_bytes()
        self.cli("ask", path, "Keep?", response=ANSWER)
        result = self.cli("undo", path, "--lock-baseline")
        self.assertEqual(result["cleared_transactions"], 3)
        self.assertEqual(len(result["threads"]), 1)
        self.assertEqual(result["transactions"], [])
        result = self.cli("undo", path, "--clear-threads")
        self.assertEqual(result["cleared_threads"], 1)
        self.assertEqual(path.read_bytes(), edited)
        self.cli("undo", path, ok=False)
        self.assertEqual(self.cli("undo", path, "--all")["reverted_count"], 0)

    def test_named_sessions_isolate_pdf_and_excel_history(self):
        pdf_path = self.root / "named.pdf"
        pdf_fixture(pdf_path, [["Named PDF"]])
        workbook = workbook_fixture(self.root / "named.xlsx")
        for path in (pdf_path, workbook):
            with self.subTest(path=path):
                default = self.cli("ask", path, "Default?", response=ANSWER)["thread"][
                    "thread_id"
                ]
                named = self.cli(
                    "ask", path, "Named?", "--session", "forecast", response=ANSWER
                )["thread"]["thread_id"]
                self.assertEqual(
                    [t["thread_id"] for t in self.cli("inspect", path)["threads"]],
                    [default],
                )
                self.assertEqual(
                    [
                        t["thread_id"]
                        for t in self.cli("inspect", path, "--session", "forecast")[
                            "threads"
                        ]
                    ],
                    [named],
                )
                plan = (
                    {
                        "summary": "Highlight",
                        "edits": [
                            {
                                "type": "add_highlight",
                                "page": 1,
                                "x": 35,
                                "y": 35,
                                "width": 200,
                                "height": 30,
                            }
                        ],
                    }
                    if path == pdf_path
                    else {
                        "summary": "Update",
                        "edits": [
                            {
                                "op": "set_cell",
                                "sheet": "Assumptions",
                                "cell": "B4",
                                "value": 200,
                            }
                        ],
                    }
                )
                self.cli("apply", path, "Edit", "--session", "forecast", response=plan)
                if path == pdf_path:
                    messages = self.open_pdf(
                        path, "--session", "forecast", events=[{"type": "ready"}]
                    )
                    self.assertEqual(messages[0]["items"][0]["id"], named)
                    self.assertEqual(len(messages[1]["items"]), 1)
                self.assertEqual(self.cli("undo", path, "--list")["transactions"], [])
                result = self.cli(
                    "undo", path, "--all", "--clear-threads", "--session", "forecast"
                )
                self.assertEqual(result["reverted_count"], 1)
                self.assertEqual(result["threads"], [])
                self.assertEqual(
                    self.cli("inspect", path)["threads"][0]["thread_id"], default
                )

    def test_pdf_sidebar_lifecycle_events(self):
        path = self.root / "sidebar.pdf"
        pdf_fixture(path, [["Baseline"]])
        baseline = path.read_bytes()
        first = self.cli("ask", path, "First?", response=ANSWER)["thread"]["thread_id"]
        self.cli("ask", path, "Second?", response=ANSWER)
        self.pdf_edit(path)
        messages = self.open_pdf(
            path,
            events=[
                {"type": "dismiss_thread", "thread_id": first},
                {"type": "clear_threads"},
            ],
        )
        thread_messages = [m for m in messages if m["type"] == "threads"]
        self.assertEqual([len(m["items"]) for m in thread_messages], [1, 0])
        self.assertFalse(any(m["type"] == "reload_pdf" for m in messages))
        messages = self.open_pdf(path, events=[{"type": "revert_all"}])
        self.assertEqual(path.read_bytes(), baseline)
        self.assertEqual(
            [m["preserve_scroll"] for m in messages if m["type"] == "reload_pdf"],
            [True],
        )
        self.pdf_edit(path)
        edited = path.read_bytes()
        self.open_pdf(path, events=[{"type": "lock_baseline"}])
        self.assertEqual(path.read_bytes(), edited)
        self.assertEqual(self.cli("undo", path, "--list")["transactions"], [])
        self.pdf_edit(path)
        self.cli("ask", path, "Start over?", response=ANSWER)
        messages = self.open_pdf(path, events=[{"type": "start_over"}])
        self.assertEqual(path.read_bytes(), edited)
        self.assertTrue(any(m["type"] == "reload_pdf" for m in messages))
        self.assertEqual(self.cli("undo", path, "--list")["threads"], [])
        self.assertEqual(self.cli("undo", path, "--list")["transactions"], [])

    def test_passive_and_failed_reset_preserve_files_and_history(self):
        path = self.root / "refusal.pdf"
        pdf_fixture(path, [["Baseline"]])
        self.cli("ask", path, "Why?", response=ANSWER)
        self.pdf_edit(path)
        before = path.read_bytes()
        history = self.cli("undo", path, "--list")
        messages = self.open_pdf(
            path,
            "--passive",
            events=[{"type": k} for k in ("revert_all", "start_over", "lock_baseline")],
        )
        self.assertEqual([m["type"] for m in messages], ["status"] * 3)
        self.assertTrue(all("Passive" in m["text"] for m in messages))
        self.open_pdf(path, "--passive", "--reset", ok=False)
        self.assertEqual(self.cli("undo", path, "--list"), history)
        self.assertEqual(path.read_bytes(), before)
        path.write_bytes(before + b"\n% external change\n")
        changed = path.read_bytes()
        self.open_pdf(path, "--reset", ok=False)
        self.assertEqual(self.cli("undo", path, "--list"), history)
        self.assertEqual(path.read_bytes(), changed)
        self.open_pdf(path, "--passive", events=[{"type": "clear_threads"}])
        self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(self.cli("undo", path, "--list")["threads"], [])

    def test_lifecycle_flag_conflicts_and_canvas_forwarding(self):
        import glass_web_app

        for flags in (
            ["open", "file.pdf", "--fresh", "--reset"],
            ["undo", "file.pdf", "--all", "--lock-baseline"],
            ["undo", "file.pdf", "tx", "--all"],
            ["undo", "file.pdf", "tx", "--lock-baseline"],
            ["undo", "file.pdf", "--list", "--clear-threads"],
            ["undo", "tx", "--app", "FixtureApp", "--lock-baseline"],
        ):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()):
                self.assertEqual(glass.main(flags), 2)
        for target in (
            ["http://localhost:3000"],
            ["--app", "FixtureApp"],
            ["--ios", "--metro"],
        ):
            for flag in ("--fresh", "--reset"):
                with patch.object(glass_web_app, "run_canvas", return_value=0) as run:
                    self.assertEqual(
                        glass.main(["open", *target, flag, "--session", "named"]), 0
                    )
                    args = run.call_args.args[0]
                    self.assertTrue(getattr(args, flag[2:]))
                    self.assertEqual(args.session, "named")

    def test_source_backed_pdf_reset_restores_original_bytes(self):
        path = self.root / "source-reset.pdf"
        pdf_fixture(path, [["Revenue is 100 dollars."]])
        source = self.root / "source-reset.md"
        source.write_text("# Revenue\n\nRevenue is 100 dollars.\n")
        path.with_suffix(".glass-sources.json").write_text(
            json.dumps({"sources": [{"path": source.name, "pages": [1]}]})
        )
        baseline, source_baseline = path.read_bytes(), source.read_bytes()
        self.cli(
            "apply",
            path,
            "Update revenue",
            response={
                "summary": "Updated revenue",
                "edits": [
                    {
                        "path": str(source),
                        "search": "100 dollars",
                        "replacement": "120 dollars",
                    }
                ],
            },
        )
        self.cli("ask", path, "Why?", response=ANSWER)
        self.open_pdf(path, "--reset")
        self.assertEqual(path.read_bytes(), baseline)
        self.assertEqual(source.read_bytes(), source_baseline)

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
        # A restarted session must rebuild from sources after selective undo.
        before_history = self.cli("undo", path, "--list")
        edited_source = sources[1].read_bytes()
        rebuilt_pdf = path.read_bytes()
        sources[1].write_text("External conflicting source replacement")
        self.cli("undo", path, "--all", "--clear-threads", ok=False)
        self.assertEqual(self.cli("undo", path, "--list"), before_history)
        self.assertEqual(path.read_bytes(), rebuilt_pdf)
        sources[1].write_bytes(edited_source)
        self.open_pdf(path, "--reset")
        text = "\n".join(p.text for p in pdf.index_pdf_document(path).pages)
        self.assertIn("100 dollars", text)
        self.assertIn("twelve analysts", text)
        self.assertEqual(self.cli("undo", path, "--list")["transactions"], [])

    def test_standalone_redesign_cli_reopens_twin_and_restores_exact_original(self):
        directory = self.root / "documents"
        directory.mkdir()
        path = directory / "recipe.pdf"
        pdf_fixture(path, [["Recipe", "2 cups milk", "Chill for 2 hours."]])
        original = path.read_bytes()
        response = {
            "summary": "Redesign recipe",
            "edits": [
                {
                    "type": "redesign_pages",
                    "html": "<h1>Recipe</h1><p>2 cups milk</p><p>Chill for 2 hours.</p>",
                    "css": "@page {size:612pt 792pt;margin:0} body {background:#eef3e9} h1 {background:#15354f;color:white}",
                    "expected_page_count": 1,
                }
            ],
        }
        first = self.cli("apply", path, "redesign the recipe", response=response)[
            "transaction"
        ]
        redesigned = path.read_bytes()
        twin = Path(first["verifications"]["source_paths"][0]).parent
        self.assertEqual(list(directory.iterdir()), [path])
        self.assertTrue((twin / "glass-sources.json").exists())
        self.cli(
            "apply",
            path,
            "change the header palette to forest green",
            response={
                "summary": "Green header",
                "edits": [
                    {
                        "path": str(twin / "print.css"),
                        "search": "#15354f",
                        "replacement": "#16442e",
                    }
                ],
            },
        )
        self.assertNotEqual(path.read_bytes(), redesigned)
        self.cli("undo", path)
        self.assertEqual(path.read_bytes(), redesigned)
        self.cli("undo", path)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((twin / "glass-sources.json").exists())
        self.assertFalse((twin / "document.html").exists())
        self.assertFalse((twin / "print.css").exists())
        self.assertEqual(list(directory.iterdir()), [path])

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
        self.cli("undo", url, first["tx_id"], "--session", name)
        self.assertIn("Budget", source.read_text())
        self.assertIn("Reserves", source.read_text())
        plan = edit("Budget", "Plan")
        plan["create_files"] = [{"file": "notes.css", "content": "/* Glass edit */\n"}]
        created = self.cli("apply", url, "Add a stylesheet", *common, response=plan)[
            "transaction"
        ]
        self.assertTrue((self.root / "notes.css").is_file())
        self.cli("undo", url, created["tx_id"], "--session", name)
        self.assertFalse((self.root / "notes.css").exists())
        self.assertIn("Budget", source.read_text())

    def test_swiftui_cli_with_ax_fixture_boundary(self):
        source = self.root / "View.swift"
        source.write_text("import SwiftUI\n// Title\n\n\n// Footer\n")
        (self.root / "DESIGN.md").write_text("# Design\n")
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)

        def context(
            session, anchor, question="", *, images=False, editing=False, lossless=False
        ):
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
        env = patch.dict(
            os.environ, {"AGENT_DO_GLASS_HOME": str(self.root / "vault-home")}
        )
        env.start()
        self.addCleanup(env.stop)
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
                            "text": text,
                            "x": 40.0,
                            "y": 50.0,
                            "width": 360.0,
                            "height": 12.0,
                            # Keep a rich native payload to exercise context
                            # compaction, but use one real physical line.
                            "runs": [
                                {
                                    "text": char,
                                    "font_family": "Helvetica",
                                    "font_size": 12.0,
                                    "color": "#26262A",
                                    "italic": False,
                                    "bold": False,
                                }
                                for char in text
                            ],
                        }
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
            [p["page"] for p in context["pages"] if "text" in p], [19, 20, 21]
        )
        for row, source in zip(context["pages"], self.pages):
            self.assertNotIn("lines", row)
            self.assertNotIn("replacements", row)
            if "text" in row:
                self.assertEqual(row["text"], source.text)
            else:
                self.assertEqual(row["preview"], source.text[:240])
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
            f"\n41-page synthetic context JSON: {before} -> {after} bytes ({before / after:.2f}x); focused semantic text"
        )

    def test_whole_document_and_question_sources(self):
        self.assertEqual(len(self.context(None)["sources"]), 42)
        self.assertEqual(len(self.context(editing=False)["sources"]), 2)
        self.assertEqual(
            [p["page"] for p in self.context("p1")["pages"] if "text" in p], [1, 2]
        )
        self.assertEqual(
            [p["page"] for p in self.context("p41")["pages"] if "text" in p], [40, 41]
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
        self.assertEqual(router.context_dirs, ())
        from glass_core import GlassModelRouter

        self.assertEqual(
            GlassModelRouter(context_dirs=[self.root]).context_dirs, (self.root,)
        )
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
        # The Wave 2 Web patcher still explicitly grants cwd; the shared
        # GlassSession question router no longer adds directories implicitly.
        self.assertEqual(run.call_args_list[0].kwargs["context_dirs"], (self.root,))
        self.assertEqual(run.call_args_list[1].kwargs["context_dirs"], ())
        self.assertEqual(run.call_args.args[5], [b"\x89PNG\r\n\x1a\n"])

    def test_relative_pdf_source_plan_from_unrelated_cwd(self):
        from glass_core import ArtifactSnapshotUnit, TextPatchUnit
        from glass_session import resolve_pdf_source_edit_paths

        source = self.root / ".glass-sources" / "00-section.html"
        source.parent.mkdir()
        source.write_text("Before")
        context = {"sources": {str(source): "Before"}}
        before = self.session.journal.store_blob(self.path.read_bytes())
        after = self.session.journal.store_blob(b"Prepared PDF")
        units = [
            TextPatchUnit(str(source), "Before", "After"),
            ArtifactSnapshotUnit(
                str(self.path),
                before,
                after,
                str(self.session.journal.blob_dir / before),
                str(self.session.journal.blob_dir / after),
            ),
        ]
        plan = {
            "summary": "Changed source",
            "edits": [
                {
                    "path": ".glass-sources/00-section.html",
                    "search": "Before",
                    "replacement": "After",
                }
            ],
        }
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as unrelated:
            try:
                os.chdir(unrelated)
                with (
                    patch.object(self.session, "context", return_value=(context, [])),
                    patch.object(self.session, "_plan", return_value=plan),
                    patch.object(pdf, "index_pdf_document", return_value=self.index),
                    patch.object(
                        pdf,
                        "discover_pdf_sources",
                        return_value=pdf.PdfSources([source], {}, []),
                    ),
                    patch.object(
                        pdf,
                        "apply_source_backed_pdf_edit",
                        return_value={"units": units, "verifications": {}},
                    ) as apply,
                ):
                    self.session.apply("Change Before to After")
                self.assertEqual(apply.call_args.args[1][0]["path"], str(source))
            finally:
                os.chdir(previous)
        self.assertEqual(source.read_text(), "After")
        self.assertEqual(self.path.read_bytes(), b"Prepared PDF")
        other = self.root / "another" / source.name
        contexts = {str(source): "After", str(other): "Other"}
        for raw in (
            "../.glass-sources/00-section.html",
            "00-section.html",
            "/outside/00-section.html",
            "missing.html",
        ):
            with self.assertRaisesRegex(ValueError, "outside the selected context"):
                resolve_pdf_source_edit_paths([{"path": raw}], contexts, self.root)
        for raw in (
            str(source),
            ".glass-sources/00-section.html",
            "00-section.html",
            "./.glass-sources/00-section.html",
        ):
            edits = [{"path": raw}]
            resolve_pdf_source_edit_paths(edits, {str(source): "After"}, self.root)
            self.assertEqual(edits[0]["path"], str(source))

    def test_protocol_v2_blade_events_and_v1_compatibility_without_app(self):
        from glass_core import TextPatchUnit
        from glass_session import open_document

        self.session.journal.apply(
            "Edited PDF",
            "p1",
            [TextPatchUnit(str(self.path), "PDF fixture boundary", "Changed PDF")],
        )
        cp = self.session.save_checkpoint("First")["checkpoint"]
        for protocol in (1, 2):
            args = glass.build_parser().parse_args(["open", str(self.path)])
            process = MagicMock()
            events = [{"type": "ready", "protocol": protocol}]
            if protocol == 2:
                events += [
                    {"type": "interact", "prompt": "Change title"},
                    {"type": "save_checkpoint", "label": "Second"},
                    {"type": "new_chat"},
                    {"type": "revert_to", "target_id": "original"},
                    {"type": "revert_to", "target_id": cp["checkpoint_id"]},
                    {
                        "type": "export_copy",
                        "path": str(self.root / "export.pdf"),
                        "source_id": "original",
                    },
                ]
            process.stdout = [json.dumps(event) for event in events]
            with (
                patch.object(
                    pdf,
                    "ensure_pdf_glass_binary",
                    return_value=Path("/fixture/pdf_glass"),
                ),
                patch("glass_session.subprocess.Popen") as launch,
                patch.object(pdf, "index_pdf_document", return_value=self.index),
                patch.object(pdf, "discover_pdf_sources", return_value=self.backing),
                patch.object(
                    self.session, "interact", return_value={"intent": "apply"}
                ),
            ):
                launch.return_value.__enter__.return_value = process
                open_document(self.session, args)
            messages = [
                json.loads(c.args[0]) for c in process.stdin.write.call_args_list
            ]
            kinds = [m["type"] for m in messages]
            if protocol == 1:
                self.assertEqual(kinds, ["threads", "changes"])
            else:
                self.assertEqual(kinds.count("reload_pdf"), 3)
                self.assertNotIn("threads", kinds)
                self.assertNotIn("changes", kinds)
                states = [m for m in messages if m["type"] == "blade_state"]
                self.assertEqual(states[-1]["chat_items"], [])
                self.assertEqual(len(states[-1]["checkpoints"]), 2)
                self.assertEqual(
                    (self.root / "export.pdf").read_bytes(), b"PDF fixture boundary"
                )
                self.assertTrue(
                    all(m.get("text", "Ready") == "Ready" for m in messages)
                )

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
            patch.object(pdf, "index_pdf_document", return_value=self.index),
            patch.object(pdf, "discover_pdf_sources", return_value=self.backing),
            patch.object(self.session, "ask") as ask,
        ):
            launch.return_value.__enter__.return_value = process
            open_document(self.session, args)
        command = launch.call_args.args[0]
        self.assertEqual(
            command[-6:],
            ["--harness", "codex", "--model", "astra", "--effort", "max"],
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

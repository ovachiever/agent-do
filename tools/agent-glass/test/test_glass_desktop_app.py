"""Hermetic native host tests; AppleScript is compiled, never executed."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
import glass_desktop_app as desktop
import glass_excel as excel
import glass_session as sessions
from test_glass_excel import fixture


def window(number=1, title='Book ("quoted").xlsx', owner="Microsoft Excel"):
    return dict(
        window_id=number,
        pid=123,
        owner_name=owner,
        title=title,
        bounds={"x": 10, "y": 20, "width": 900, "height": 700},
    )


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.path = Path('/work/Planning (2026)/Book ("quoted").xlsx')
        self.target = desktop.NativeTarget(**window())
        self.runner = Mock(return_value=self.path.name + "\n" + self.path.stem)
        self.lister = Mock(return_value=[window()])
        self.adapter = desktop.ExcelDesktopAdapter(
            app_finder=lambda: True,
            osascript_runner=self.runner,
            window_lister=self.lister,
        )

    def test_availability_is_platform_and_installation_bound(self):
        for platform, installed, expected in (
            ("linux", True, False),
            ("darwin", False, False),
            ("darwin", True, True),
        ):
            with (
                self.subTest(platform=platform, installed=installed),
                patch.object(desktop.sys, "platform", platform),
            ):
                self.adapter.app_finder = Mock(return_value=installed)
                self.assertEqual(self.adapter.is_available(), expected)

    def test_open_passes_strings_as_arguments_and_targets_only_excel(self):
        self.lister.return_value = [window(owner="Other"), window(number=3)]
        with patch.object(self.adapter, "is_available", return_value=True):
            target = self.adapter.open_and_target(self.path, sheet="36-Month P&L")
        self.assertEqual(target.window_id, 3)
        script, argv = self.runner.call_args.args
        self.assertEqual(argv, [str(self.path), "36-Month P&L"])
        self.assertNotIn(str(self.path), script)
        self.assertNotIn("36-Month P&L", script)
        self.assertIn("on run argv", script)

    def test_cold_start_retry_and_ambiguous_windows_fail_closed(self):
        self.lister.side_effect = [[], [window(title="other.xlsx"), window()]]
        with patch.object(desktop.time, "sleep"):
            self.assertEqual(self.adapter._target(self.path, "").window_id, 1)
        self.lister.side_effect = None
        self.lister.return_value = [window(), window(number=2)]
        with patch.object(desktop.time, "monotonic", side_effect=[0, 6]):
            with self.assertRaisesRegex(core.GlassError, "unambiguous"):
                self.adapter._target(self.path, "")

    def test_empty_titles_match_pane_geometry_and_stacked_rank(self):
        front = window(2942, "")
        front["bounds"] = dict(x=0, y=30, width=2560, height=1327)
        back = window(2943, "")
        back["bounds"] = dict(x=579, y=274, width=1402, height=859)
        # The canonical onscreen window list excludes the minimized third workbook.
        self.lister.return_value = [front, back]
        description = "Book.xlsx\nBook\n1\n2\n1\n84\n2558\n1131"
        self.assertEqual(self.adapter._target(self.path, description).window_id, 2942)
        self.lister.return_value = [dict(front, window_id=42), front]
        self.assertEqual(self.adapter._target(self.path, description).window_id, 42)
        self.assertEqual(
            self.adapter._target(
                self.path, description.replace("\n1\n2\n", "\n2\n2\n")
            ).window_id,
            2942,
        )

    def test_rank_requires_matching_count_without_geometry(self):
        self.lister.return_value = [window(3, ""), window(4, "")]
        description = "Book\nBook\n2\n2\n999\n999\n2000\n500"
        self.assertEqual(self.adapter._target(self.path, description).window_id, 4)
        with patch.object(desktop.time, "monotonic", side_effect=[0, 6]):
            with self.assertRaisesRegex(core.GlassError, "unambiguous"):
                self.adapter._target(
                    self.path, description.replace("\n2\n2\n", "\n2\n3\n")
                )

    def test_monitor_fit_uses_local_screen_and_refreshes_target(self):
        for x, y in ((0, 30), (-2560, 30), (0, -1440), (2560, -1440)):
            with self.subTest(x=x, y=y):
                before = window(2942, "")
                before.update(
                    bounds=dict(x=x, y=y, width=2560, height=1327),
                    screen_bounds=dict(x=x, y=y, width=2560, height=1327),
                )
                after = dict(before, bounds=dict(x=x, y=y, width=2228, height=1327))
                self.lister.side_effect = [[before], [after]]
                self.runner.side_effect = [
                    f"Book\nBook\n1\n1\n{x + 1}\n{y + 54}\n2558\n1131",
                    f"Book\nBook\n1\n1\n{x + 1}\n{y + 54}\n2226\n1131",
                ]
                self.runner.reset_mock()
                with patch.object(self.adapter, "is_available", return_value=True):
                    target = self.adapter.open_and_target(self.path)
                self.assertEqual(self.runner.call_count, 2)
                self.assertEqual(
                    self.runner.call_args.args,
                    (desktop.FIT_WINDOW_SCRIPT, [str(self.path), "2226.0"]),
                )
                self.assertLessEqual(
                    target.bounds["x"] + target.bounds["width"] + 328,
                    target.screen_bounds["x"] + target.screen_bounds["width"],
                )

    def test_fit_preserves_windows_with_room_and_minimum_width(self):
        for x, width, screen_width in (
            (0, 900, 2560),
            (400, 2160, 2560),
            (0, 900, 1000),
        ):
            with self.subTest(x=x, width=width):
                row = window()
                row.update(
                    bounds=dict(x=x, y=30, width=width, height=900),
                    screen_bounds=dict(x=0, y=30, width=screen_width, height=900),
                )
                self.lister.return_value = [row]
                self.runner.return_value = (
                    f"Book\nBook\n1\n1\n{x + 1}\n84\n{width - 2}\n700"
                )
                self.runner.reset_mock()
                with patch.object(self.adapter, "is_available", return_value=True):
                    self.adapter.open_and_target(self.path)
                self.assertEqual(self.runner.call_count, 1)

    def test_flush_requires_explicit_acknowledgement(self):
        for reply, expected in (("saved\n", True), ("unchanged\n", False)):
            self.runner.return_value = reply
            self.assertEqual(
                self.adapter.flush_unsaved_changes(self.target, self.path), expected
            )
        self.runner.return_value = ""
        with self.assertRaisesRegex(core.GlassError, "acknowledgement"):
            self.adapter.flush_unsaved_changes(self.target, self.path)
        self.assertIn("save wb", self.runner.call_args.args[0])

    def test_selection_is_focus_free_and_transient_failures_are_empty(self):
        self.runner.return_value = "36-Month P&L\nB4:F18\n"
        result = self.adapter.read_selection(self.target, self.path)
        self.assertEqual(
            result,
            {
                "label": "36-Month P&L · B4:F18",
                "locator": {"sheet": "36-Month P&L", "range": "B4:F18"},
            },
        )
        self.assertNotIn("activate", self.runner.call_args.args[0])
        for reply in ("chart", "Log\nA1,C3", "Log\n"):
            self.runner.return_value = reply
            self.assertIsNone(self.adapter.read_selection(self.target, self.path))
        self.runner.side_effect = core.GlassError("modal edit mode")
        self.assertIsNone(self.adapter.read_selection(self.target, self.path))

    def test_citation_navigation_handles_quotes_and_default_sheet(self):
        self.runner.return_value = "selected\n"
        for citation, sheet, addr in (
            ("[Summary!C14]", "Summary", "C14"),
            ("Summary!B4:D10", "Summary", "B4:D10"),
            ("'36-Month P&L'!E12", "36-Month P&L", "E12"),
            ("'Erik''s Plan'!$E$12", "Erik's Plan", "$E$12"),
            ("C14", "", "C14"),
        ):
            with self.subTest(citation=citation):
                self.assertTrue(
                    self.adapter.navigate_citation(self.target, self.path, citation)
                )
                self.assertEqual(
                    self.runner.call_args.args[1], [str(self.path), sheet, addr]
                )
        self.runner.reset_mock()
        self.assertFalse(
            self.adapter.navigate_citation(
                self.target, self.path, 'do shell script "bad"'
            )
        )
        self.runner.assert_not_called()

    def test_reload_preserves_view_without_saving_and_returns_new_target(self):
        self.lister.side_effect = [[window()], [window(number=99)]]
        with patch.object(desktop.time, "sleep"):
            result = self.adapter.reload_from_disk(self.target, self.path)
        self.assertEqual(result.window_id, 99)
        script, argv = self.runner.call_args.args
        self.assertEqual(argv, [str(self.path)])
        self.assertIn("close wb saving no", script)
        self.assertNotIn("save wb", script)
        self.assertLess(
            script.index("close wb saving no"),
            script.index("open workbook workbook file name filePath"),
        )
        self.assertLess(
            script.index("open workbook workbook file name filePath"),
            script.index("set wb2 to my findWorkbook(filePath)"),
        )
        self.assertLess(
            script.index("set wb2 to my findWorkbook(filePath)"),
            script.index("set win2 to window 1 of wb2"),
        )
        for state in (
            "savedLeft",
            "savedTop",
            "savedWidth",
            "savedHeight",
            "savedSheet",
            "savedRow",
            "savedColumn",
            "savedAddr",
        ):
            self.assertGreaterEqual(script.count(state), 2)
        self.assertIn("if saved of wb is false then error", script)

    def test_scripts_avoid_excel_rejected_list_and_void_result_specifiers(self):
        for name in (
            "_FIND_WORKBOOK",
            "_DESCRIBE_WINDOW",
            "OPEN_SCRIPT",
            "FIT_WINDOW_SCRIPT",
            "FLUSH_SCRIPT",
            "SELECTION_SCRIPT",
            "NAVIGATE_SCRIPT",
            "RELOAD_SCRIPT",
        ):
            with self.subTest(script=name):
                script = " ".join(getattr(desktop, name).lower().split())
                for rejected in ("in workbooks", "in windows", "to open workbook"):
                    self.assertNotIn(rejected, script)

    def test_workbook_lookup_uses_indexed_full_path_and_explicit_missing_result(self):
        script = desktop._FIND_WORKBOOK
        self.assertIn("repeat with idx from 1 to (count of workbooks)", script)
        self.assertIn("set candidate to workbook idx", script)
        self.assertIn("set candidatePath to full name of candidate", script)
        self.assertIn(
            "if candidatePath is filePath or candidatePath is hfsPath then return candidate",
            script,
        )
        self.assertIn("return missing value\nend findWorkbookOrMissing", script)
        self.assertIn("set wb to my findWorkbookOrMissing(filePath)", script)
        self.assertIn(
            'if wb is missing value then error "The target workbook is no longer open"',
            script,
        )

    def test_window_rank_uses_indexed_windows_and_target_entry(self):
        script = desktop._DESCRIBE_WINDOW
        self.assertLess(
            script.index("set targetEntry to entry_index of win"),
            script.index("repeat with idx from 1 to (count of windows)"),
        )
        self.assertIn("set candidateWin to window idx", script)
        self.assertIn("entry_index of candidateWin is targetEntry", script)

    def test_open_reuses_workbook_and_resolves_void_open_before_sheet_activation(self):
        script = desktop.OPEN_SCRIPT
        self.assertTrue(script.startswith(desktop._FIND_WORKBOOK))
        run = script.split("on run argv", 1)[1]
        self.assertLess(
            run.index("set wb to my findWorkbookOrMissing(filePath)"),
            run.index("if wb is missing value then"),
        )
        self.assertIn(
            "if wb is missing value then\n"
            "            open workbook workbook file name filePath\n"
            "            set wb to my findWorkbook(filePath)\n"
            "        end if",
            run,
        )
        self.assertEqual(run.count("open workbook workbook file name filePath"), 1)
        self.assertLess(
            run.index("set wb to my findWorkbook(filePath)"),
            run.index(
                'if sheetName is not "" then activate object worksheet sheetName of wb'
            ),
        )
        self.assertIn("return my describeWorkbook(wb)", run)

    def test_transport_uses_stdin_and_argv_without_shell(self):
        with patch.object(
            desktop.subprocess, "run", return_value=SimpleNamespace(stdout="ok")
        ) as run:
            self.assertEqual(
                desktop._osascript(desktop.OPEN_SCRIPT, [str(self.path), 'a"b']), "ok"
            )
        self.assertEqual(
            run.call_args.args[0], ["osascript", "-", str(self.path), 'a"b']
        )
        self.assertEqual(run.call_args.kwargs["input"], desktop.OPEN_SCRIPT)
        self.assertNotIn("shell", run.call_args.kwargs)

    @unittest.skipUnless(
        sys.platform == "darwin" and Path("/Applications/Microsoft Excel.app").is_dir(),
        "Excel scripting dictionary is not installed",
    )
    def test_applescript_compiles_without_executing_excel(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in (
                "OPEN",
                "FLUSH",
                "SELECTION",
                "NAVIGATE",
                "RELOAD",
                "FIT_WINDOW",
            ):
                with self.subTest(script=name):
                    result = subprocess.run(
                        ["osacompile", "-o", str(Path(directory) / f"{name}.scpt")],
                        input=getattr(desktop, name + "_SCRIPT"),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)


class FakeHud:
    def __init__(self, events):
        self.events = iter(events)
        self.sent = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def send(self, value):
        self.sent.append(value)

    def receive(self, timeout):
        event = next(self.events, {"kind": "closed"})
        return event() if callable(event) else event


class NativeLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.path = fixture(self.root / "book.xlsx")
        self.original = self.path.read_bytes()
        self.model = Mock(return_value=self.answer())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )
        self.session = sessions.GlassSession(
            core.classify_target(str(self.path)), router=self.router
        )
        self.addCleanup(self.session.close)
        self.session.model_router = Mock(return_value=self.router)
        self.target = desktop.NativeTarget(**window(title=self.path.name))
        self.adapter = Mock(
            target_hint=desktop.ExcelDesktopAdapter.target_hint,
            quick_start=desktop.ExcelDesktopAdapter.quick_start,
        )
        self.adapter.open_and_target.return_value = self.target
        self.adapter.flush_unsaved_changes.return_value = False
        self.adapter.read_selection.return_value = self.selection("B4")
        self.adapter.reload_from_disk.return_value = desktop.NativeTarget(
            **window(2, self.path.name)
        )
        self.adapter.navigate_citation.return_value = True
        self.args = SimpleNamespace(sheet=None, passive=False)
        self.router.plan_or_answer = Mock(wraps=self.router.plan_or_answer)

    @staticmethod
    def selection(region):
        return {
            "label": "Assumptions · " + region,
            "locator": {"sheet": "Assumptions", "range": region},
        }

    @staticmethod
    def answer():
        return {
            "action": "answer",
            "process": "explain",
            "thought": "",
            "summary": "",
            "edits": [],
            "mechanics": "",
            "answer": "Monthly price is 100 [Assumptions!B4].",
            "citations": ["[Assumptions!B4]"],
        }

    @staticmethod
    def edit(cell, value):
        return {
            "action": "edit",
            "process": "draft",
            "thought": "",
            "summary": "Update input",
            "edits": [
                {"op": "set_cell", "sheet": "Assumptions", "cell": cell, "value": value}
            ],
            "mechanics": "",
            "answer": "",
            "citations": [],
        }

    def run_loop(self, events):
        self.hud = FakeHud(events)

        def screenshot(target, path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture image")
            return {
                "path": str(path),
                "pixel_width": 900,
                "pixel_height": 700,
                "scale": 1,
            }

        with (
            patch.object(
                desktop,
                "_osascript",
                side_effect=AssertionError("Real AppleEvents prohibited"),
            ),
            patch.object(
                desktop,
                "_windows",
                side_effect=AssertionError("Real discovery prohibited"),
            ),
            patch.object(desktop, "capture_target_screenshot", side_effect=screenshot),
            patch.object(
                desktop,
                "inspect_native_hierarchy",
                return_value={"elements": [{"id": "cell", "label": "B4"}]},
            ),
        ):
            result = desktop.open_native_document(
                self.session,
                self.args,
                self.adapter,
                hud_factory=lambda target: self.hud,
            )
        self.assertEqual(result, 0)
        self.assertTrue(self.hud.closed)
        return self.hud.sent

    def test_open_and_unchanged_answer_create_no_origin_or_checkpoint(self):
        self.run_loop([{"kind": "ready"}, {"kind": "closed"}])
        self.assertFalse(self.session.journal.path.exists())
        self.assertNotIn("origin", self.session.journal.read())
        self.run_loop([{"kind": "interact", "prompt": "Explain price"}])
        self.assertNotIn("origin", self.session.journal.read())
        self.assertEqual(self.session.journal.read().get("checkpoints", []), [])

    @unittest.skipUnless(sys.platform == "darwin", "Apple SDK required")
    def test_real_swift_decodes_exact_document_commands_without_windows(self):
        self.adapter.reload_from_disk.return_value = desktop.NativeTarget(
            **dict(
                window(2, self.path.name),
                bounds=dict(x=-2560, y=-1440, width=900, height=700),
            ),
            screen_bounds=dict(x=-2560, y=-1440, width=2560, height=1440),
        )
        sent = self.run_loop(
            [
                {"kind": "ready"},
                {"kind": "save_checkpoint", "label": "Manual"},
                {"kind": "revert_to", "target_id": "original"},
            ]
        )
        commands = [
            m
            for m in sent
            if m["type"] in {"blade_state", "host_selection", "tracking", "retarget"}
        ]
        self.assertEqual(
            {m["type"] for m in commands},
            {"blade_state", "host_selection", "tracking", "retarget"},
        )
        retarget = next(m["target"] for m in commands if m["type"] == "retarget")
        self.assertEqual(
            set(retarget), {"window_id", "pid", "owner_name", "title", "bounds"}
        )
        binary = desktop.ensure_canvas_glass_binary()
        result = subprocess.run(
            [str(binary), "--validate-commands"],
            input="".join(json.dumps(m) + "\n" for m in commands),
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            json.loads(result.stdout), {"ok": True, "commands": len(commands)}
        )
        invalid = dict(commands[0], quick_start="Select cells")
        rejected = subprocess.run(
            [str(binary), "--validate-commands"],
            input=json.dumps(invalid),
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertNotEqual(rejected.returncode, 0)

    def test_live_selection_clear_suppression_and_change(self):
        def change():
            self.adapter.read_selection.return_value = self.selection("B6")

        sent = self.run_loop(
            [None, {"kind": "clear_host_selection"}, None, None, change, None]
        )
        locators = [m["locator"] for m in sent if m["type"] == "host_selection"]
        self.assertEqual(
            locators,
            [self.selection("B4")["locator"], None, self.selection("B6")["locator"]],
        )

    def test_answer_flushes_manual_edits_and_never_reloads(self):
        def flush(*args):
            excel.write_workbook_mutations(
                self.path,
                [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "value": 222,
                    }
                ],
            )
            return True

        self.session._workbook_model()  # Deliberately cache the old file.
        self.adapter.flush_unsaved_changes.side_effect = flush
        sent = self.run_loop([{"kind": "interact", "prompt": "What is the price?"}])
        self.assertFalse([m for m in sent if m.get("state") == "error"])
        self.assertEqual(
            self.session._workbook_model().sheets["Assumptions"].cells["B4"].value, 222
        )
        self.adapter.reload_from_disk.assert_not_called()
        origin = self.session.journal.read()["origin"]["files"][str(self.path)]
        self.assertEqual(origin["sha256"], hashlib.sha256(self.original).hexdigest())
        self.assertEqual(self.session.journal.read().get("checkpoints", []), [])
        thread = self.session.store.list_threads()[0]
        self.assertEqual(thread["anchor"]["locator"], self.selection("B4")["locator"])

    def test_edit_selective_undo_revert_export_and_hashes(self):
        self.model.side_effect = [self.edit("B4", 150), self.edit("B8", 20000)]
        seen = []

        def reload(target, path):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            seen.append(digest)
            if len(seen) <= 2:
                tx = self.session.journal.list_transactions()[-1]
                self.assertTrue(tx["verifications"]["ok"])
                graph = excel.FormulaGraph(excel.load_workbook_model(path))
                self.assertEqual(
                    graph.describe(("Revenue & Pipeline", "C7"))["value"], 1800
                )
            return desktop.NativeTarget(**window(len(seen) + 1, self.path.name))

        self.adapter.reload_from_disk.side_effect = reload

        def undo():
            return {
                "kind": "undo_entry",
                "tx_id": self.session.journal.list_transactions()[0]["tx_id"],
            }

        def verify_undo():
            model = excel.load_workbook_model(self.path)
            self.assertEqual(model.sheets["Assumptions"].cells["B4"].value, 100)
            self.assertEqual(model.sheets["Assumptions"].cells["B8"].value, 20000)
            return {"kind": "revert_to", "target_id": "original"}

        exported = self.root / "copy.xlsx"
        sent = self.run_loop(
            [
                {"kind": "interact", "prompt": "Set price to 150"},
                {"kind": "interact", "prompt": "Set opening cash to 20000"},
                undo,
                verify_undo,
                {"kind": "save_checkpoint", "label": "Restored"},
                {"kind": "export_copy", "path": str(exported)},
                {"kind": "navigate_citation", "citation": "[Assumptions!B4]"},
            ]
        )
        self.assertFalse([m for m in sent if m.get("state") == "error"], sent)
        self.assertEqual(len(seen), 4)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(exported.read_bytes(), self.original)
        retargets = [m["target"]["window_id"] for m in sent if m["type"] == "retarget"]
        self.assertEqual(retargets, [2, 3, 4, 5])
        for i, message in enumerate(sent):
            if message["type"] == "retarget":
                self.assertEqual(sent[i - 1], {"type": "tracking", "paused": True})
        self.adapter.navigate_citation.assert_called_once()

    def test_whole_workbook_and_visual_anchor_have_no_fake_a1(self):
        sent = self.run_loop(
            [
                None,
                {"kind": "clear_host_selection"},
                {"kind": "interact", "prompt": "Explain workbook"},
                {
                    "kind": "interact",
                    "prompt": "Explain region",
                    "capture_mode": "marquee",
                    "rect": {"x": 2, "y": 3, "width": 40, "height": 50},
                },
            ]
        )
        self.assertFalse([m for m in sent if m.get("state") == "error"], sent)
        threads = self.session.store.list_threads()
        self.assertEqual(len(threads), 2)
        for thread in threads:
            self.assertNotIn("range", thread["anchor"]["locator"])
        self.assertEqual(threads[0]["anchor"]["label"], "Whole workbook")
        contexts = [
            call.kwargs["context"] for call in self.router.plan_or_answer.call_args_list
        ]
        self.assertEqual(contexts[0]["scope"], "whole_workbook")
        self.assertEqual(contexts[1]["visual_context"]["capture_mode"], "marquee")
        self.assertEqual(
            self.router.plan_or_answer.call_args.kwargs["images"], [b"fixture image"]
        )

    def test_explicit_selection_controls_and_thread_lifecycle(self):
        def delete():
            return {
                "kind": "delete_thread",
                "threadId": self.session.store.list_threads()[0]["thread_id"],
            }

        sent = self.run_loop(
            [
                {"kind": "ready", "protocol": 2},
                {"kind": "request_elements"},
                {
                    "kind": "model_controls",
                    "model": "astra",
                    "harness": "codex",
                    "effort": "high",
                },
                {
                    "kind": "interact",
                    "prompt": "Explain cash",
                    "host_selection": self.selection("B8")["locator"],
                },
                delete,
                {"kind": "new_chat"},
            ]
        )
        self.assertFalse([m for m in sent if m.get("state") == "error"])
        context = self.router.plan_or_answer.call_args.kwargs["context"]
        self.assertEqual(context["range"], "B8")
        self.assertEqual(self.session.store.list_threads(), [])
        self.assertIn(
            {"type": "elements", "items": [{"id": "cell", "label": "B4"}]}, sent
        )

    def test_reload_error_unpauses_and_blocks_further_data_operations(self):
        self.model.return_value = self.edit("B4", 150)
        self.adapter.reload_from_disk.side_effect = OSError("reload failed")
        sent = self.run_loop(
            [
                {"kind": "interact", "prompt": "Set price to 150"},
                {"kind": "interact", "prompt": "Set price to 200"},
            ]
        )
        self.assertIn({"type": "tracking", "paused": False}, sent)
        self.assertFalse([m for m in sent if m["type"] == "retarget"])
        self.assertEqual(len([m for m in sent if m.get("state") == "error"]), 2)
        self.assertEqual(self.router.plan_or_answer.call_count, 1)
        self.assertEqual(self.adapter.flush_unsaved_changes.call_count, 1)

    def test_save_error_blocks_model_and_passive_blocks_undo(self):
        self.adapter.flush_unsaved_changes.side_effect = core.GlassError("Save denied")
        sent = self.run_loop([{"kind": "interact", "prompt": "Explain"}])
        self.router.plan_or_answer.assert_not_called()
        self.assertEqual(sent[-1]["state"], "error")
        self.args.passive = True
        sent = self.run_loop([{"kind": "undo_entry", "tx_id": "tx-x"}])
        self.assertEqual(sent[-1]["state"], "error")
        self.adapter.reload_from_disk.assert_not_called()

    def test_passive_answer_and_thread_continuation_do_not_edit(self):
        self.args.passive = True
        self.model.return_value = {
            "mechanics": "",
            "answer": "Monthly price is 100.",
            "citations": [],
            "contradictions": [],
            "suggested_edit": None,
        }

        def follow_up():
            thread = self.session.store.list_threads()[0]
            return {
                "kind": "interact",
                "prompt": "Explain more",
                "threadId": thread["thread_id"],
            }

        sent = self.run_loop(
            [{"kind": "interact", "prompt": "Explain price"}, follow_up]
        )
        self.assertFalse([m for m in sent if m.get("state") == "error"], sent)
        self.assertEqual(len(self.session.store.list_threads()), 1)
        self.assertEqual(len(self.session.store.list_threads()[0]["turns"]), 2)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.session.journal.list_transactions(), [])
        self.adapter.reload_from_disk.assert_not_called()


if __name__ == "__main__":
    unittest.main()

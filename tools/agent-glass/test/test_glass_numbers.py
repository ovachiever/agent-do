"""Numbers fixtures and real loopback/journal tests. No live apps or model jobs."""

import http.client
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
import glass_session as sessions
import surfaces
from surfaces import numbers as n


def workbook():
    def table(name, values):
        cells = {}
        for row, values_row in enumerate(values, 1):
            for col, value in enumerate(values_row):
                cells[chr(65 + col) + str(row)] = {"value": value, "formula": None}
        return {
            "name": name,
            "row_count": len(values),
            "column_count": len(values[0]),
            "header_row_count": 1,
            "header_column_count": 0,
            "cells": cells,
        }

    revenue = table(
        "Revenue",
        [
            ["Month", "Sales", "Costs"],
            ["Jan", 120, 40],
            ["Feb", 180, 60],
            ["Total", 300, 100],
        ],
    )
    revenue["cells"]["B4"]["formula"] = "=SUM(B2:B3)"
    revenue["selection_range"] = "B2:C3"
    return {
        "sheets": [
            {
                "name": "Overview",
                "tables": [
                    revenue,
                    table("Costs", [["Category", "Cost"], ["Travel", 40]]),
                ],
            },
            {
                "name": "Forecast",
                "tables": [table("Revenue", [["Month", "Sales"], ["Mar", 210]])],
            },
        ]
    }


def package(model=None, extra=None):
    members = {
        n.MANIFEST: json.dumps(model or workbook()).encode(),
        "Index/Document.iwa": b"\x00\x00Opaque IWA table tokens\x00\x01",
        "Metadata/Properties.plist": plistlib.dumps({"title": "Quarterly revenue"}),
        "preview.jpg": b"\xff\xd8\xfffixture-preview",
        **(extra or {}),
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for key, data in members.items():
            archive.writestr(key, data)
    return stream.getvalue()


class FixtureBridge:
    """Independent fixture application: persists a manifest, never native IWA."""

    def __init__(self):
        self.writes = []
        self.corrupt = None

    def inspect(self, path):
        if Path(path).is_dir():
            return json.loads((Path(path) / n.MANIFEST).read_bytes())
        with zipfile.ZipFile(path) as archive:
            return json.loads(archive.read(n.MANIFEST))

    def mutate(self, path, edits):
        self.writes.append(Path(path))
        model = self.inspect(path)
        for op in edits:
            sheet = next(s for s in model["sheets"] if s["name"] == op["sheet"])
            table = next(t for t in sheet["tables"] if t["name"] == op["table"])
            if op["op"] == "set_cell":
                formula = op.get("formula")
                table["cells"][op["cell"]] = {
                    "value": 42 if formula else op["value"],
                    "formula": formula,
                }
            elif op["op"] == "set_range":
                start = op["range"].split(":")[0]
                row, col = int(start[1:]), ord(start[0]) - 65
                for i, values in enumerate(op["values_2d"]):
                    for j, value in enumerate(values):
                        table["cells"][chr(65 + col + j) + str(row + i)] = {
                            "value": value,
                            "formula": None,
                        }
            elif op["op"] in ("add_row", "delete_row"):
                adding = op["op"] == "add_row"
                at = op.get("at") if adding else op["row"]
                cells = {}
                for coord, cell in table["cells"].items():
                    row = int(coord[1:])
                    if not adding and row == at:
                        continue
                    cells[
                        coord[0]
                        + str(row + (1 if adding else -1) if row >= at else row)
                    ] = cell
                table["row_count"] += 1 if adding else -1
                table.pop("selection_range", None)
                if adding:
                    for col, value in enumerate(op["values"]):
                        cells[chr(65 + col) + str(at)] = {
                            "value": value,
                            "formula": None,
                        }
                table["cells"] = cells
            elif op["op"] == "rename_table":
                table["name"] = op["new_name"]
        if self.corrupt:
            self.corrupt(model)
        with zipfile.ZipFile(path) as archive:
            contents = [(i, archive.read(i)) for i in archive.infolist()]
        with zipfile.ZipFile(path, "w") as archive:
            for info, data in contents:
                archive.writestr(
                    info,
                    json.dumps(model).encode() if info.filename == n.MANIFEST else data,
                )


def answer():
    return {
        "action": "answer",
        "process": "explain",
        "thought": "Checking sales.",
        "summary": "",
        "edits": [],
        "answer": "Sales increased in February [Overview::Revenue!B3].",
        "mechanics": "Revenue::B4 uses =SUM(B2:B3).",
        "citations": ["Overview::Revenue!B3"],
    }


class NumbersTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        registry = surfaces.temporary_surfaces(
            n.SURFACE_ADAPTER, include_discovered=False
        )
        registry.__enter__()
        self.addCleanup(registry.__exit__, None, None, None)
        for function in ("run_osascript", "launch_mac_app", "list_cg_windows"):
            guard = patch.object(
                n, function, side_effect=AssertionError("Unexpected desktop operation")
            )
            guard.start()
            self.addCleanup(guard.stop)
        self.path = self.root / "Revenue.numbers"
        self.original = package()
        self.path.write_bytes(self.original)
        self.bridge = FixtureBridge()
        self.model = Mock(return_value=answer())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )
        self.session = self.new_session(self.path)

    def new_session(self, path, *, bridge=True):
        session = sessions.GlassSession(
            core.classify_target(str(path)),
            SimpleNamespace(
                numbers_bridge=self.bridge if bridge else None,
                numbers_app_finder=lambda: None,
            ),
            router=self.router,
        )
        session.model_router = Mock(return_value=self.router)
        self.addCleanup(session.close)
        return session

    def execute(self, *edits, session=None, context=None):
        session = session or self.session
        if context is None:
            context, _ = session.context(session.anchor())
        return session._execute_plan(
            "Update revenue",
            session.anchor(),
            context,
            "numbers",
            {"summary": "Updated revenue", "edits": list(edits)},
        )["transaction"]

    def op(self, operation="set_cell", **kwargs):
        return {"op": operation, "sheet": "Overview", "table": "Revenue", **kwargs}

    def table(self, path=None):
        return self.bridge.inspect(path or self.path)["sheets"][0]["tables"][0]

    def bundle(self):
        path = self.root / "Legacy.numbers"
        path.mkdir()
        with zipfile.ZipFile(io.BytesIO(self.original)) as archive:
            archive.extractall(path)
        return path

    def test_target_anchor_and_citation_ownership(self):
        self.assertEqual(core.classify_target(str(self.path)).kind, "numbers")
        self.assertEqual(core.classify_target(str(self.bundle())).kind, "numbers")
        for spec, expected in (
            (
                "Overview::Revenue!B2:D8",
                {"sheet": "Overview", "table": "Revenue", "range": "B2:D8"},
            ),
            ("Overview::Revenue", {"sheet": "Overview", "table": "Revenue"}),
            ("Revenue::A1", {"table": "Revenue", "range": "A1"}),
            ("sheet:Overview", {"sheet": "Overview"}),
        ):
            self.assertEqual(n.parse_anchor(spec), expected)
        # Lead ruling drp-89b5f6267bbe7ee0b81cb1b8: the sibling core-owner
        # mn-310bf9 routes double-colon tokens before Excel. That integration is
        # verified by the lead after both commits land, not monkeypatched here.
        qualified = n.extract_citation("Revenue", "[Overview::Revenue!B4]")
        self.assertEqual(qualified.kind, "numbers_range")
        self.assertEqual(
            qualified.locator,
            {
                "sheet": "Overview",
                "table": "Revenue",
                "range": "B4",
                "spec": "Overview::Revenue!B4",
            },
        )
        pills = core.extract_citations(
            "[Overview::Revenue] [Table Revenue::B4] [Sheet1!A1]"
        )
        self.assertEqual(
            [p["kind"] for p in pills],
            ["numbers_range", "numbers_range", "sheet_range"],
        )

    def test_invalid_anchors(self):
        for spec in (
            "",
            "::Revenue",
            "Overview::",
            "sheet:",
            "Revenue::A0",
            "Revenue::ZZZ1",
            "Revenue::A1000001",
            "Overview::Revenue!D8:B2",
            "Revenue::B2:A2",
            "Revenue::A1:A",
            "Overview::Revenue!",
            "a::b::c",
            "Sheet!A1",
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                n.parse_anchor(spec)
        self.assertIsNone(n.extract_citation("x", "[Sheet1!A1]"))

    def test_complete_inspection_and_selection_resolution(self):
        context, _ = self.session.context(
            self.session.anchor("Overview::Revenue!B2:C3")
        )
        self.assertEqual(len(context["sheets"][0]["tables"]), 2)
        self.assertEqual(
            context["sheets"][0]["tables"][0]["cells"]["B4"]["formula"], "=SUM(B2:B3)"
        )
        self.assertIn("plain business English", n.GRAMMAR)
        self.assertIn("mechanics", self.session.target_briefing())
        for selection in ("Revenue::B2", "Overview::Revenue!D2", "sheet:Absent"):
            with self.assertRaises(core.GlassError):
                self.session.context(self.session.anchor(selection))

    def test_set_cell_set_range_and_byte_exact_undo(self):
        first = self.execute(self.op(cell="B2", value=150))
        self.assertEqual(self.table()["cells"]["B2"]["value"], 150)
        second_bytes = self.path.read_bytes()
        second = self.execute(
            self.op("set_range", range="B2:C3", values_2d=[[155, 45], [185, 65]])
        )
        self.assertEqual(self.table()["cells"]["C3"]["value"], 65)
        self.assertNotIn(self.path, self.bridge.writes)
        self.session.undo(second["tx_id"])
        self.assertEqual(self.path.read_bytes(), second_bytes)
        self.session.undo(first["tx_id"])
        self.assertEqual(self.path.read_bytes(), self.original)
        with zipfile.ZipFile(self.path) as archive:
            self.assertEqual(
                archive.read("Index/Document.iwa"),
                b"\x00\x00Opaque IWA table tokens\x00\x01",
            )

    def test_rows_rename_and_whole_plan_readback(self):
        self.execute(
            self.op("add_row", at=3, values=["Extra", 30, 10]),
            self.op("delete_row", row=2),
            self.op("rename_table", new_name="Income"),
        )
        table = self.table()
        self.assertEqual(table["name"], "Income")
        self.assertEqual(table["row_count"], 4)
        self.assertEqual(table["cells"]["A2"]["value"], "Extra")
        self.session.undo()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_formula_and_null_assignment(self):
        self.execute(self.op(cell="C2", formula="=6*7"), self.op(cell="A2", value=None))
        self.assertEqual(self.table()["cells"]["C2"], {"value": 42, "formula": "=6*7"})
        self.assertIsNone(self.table()["cells"]["A2"]["value"])

    def test_plan_validation_precedes_any_bridge_write(self):
        bad = [
            self.op(cell="B0", value=4),
            self.op(cell="D2", value=4),
            self.op(cell="B2", formula="SUM(A1)"),
            self.op(cell="B2", formula="="),
            self.op(cell="B2", value="=1+2"),
            self.op(cell="B2", value=float("nan")),
            self.op("set_range", range="B2:C3", values_2d=[[1, 2]]),
            self.op("add_row", at=2, values=[1]),
            self.op("delete_row", row=True),
            self.op("rename_table", new_name="Costs"),
            self.op("delete_row", row=1),
        ]
        for op in bad:
            with self.subTest(op=op), self.assertRaises(core.GlassError):
                self.execute(self.op(cell="B2", value=999), op)
        self.assertFalse(self.bridge.writes)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_formula_error_gate_rejects_before_publish(self):
        for error in ("#REF!", "#DIV/0!", "#NAME?", "#VALUE!", "!"):
            self.bridge.corrupt = lambda model, error=error: model["sheets"][0][
                "tables"
            ][0]["cells"]["B2"].update(formatted_value=error)
            with self.subTest(error=error), self.assertRaisesRegex(
                core.GlassError, "formula error"
            ):
                self.execute(self.op(cell="B2", formula="=1/0"))
            self.assertEqual(self.path.read_bytes(), self.original)
            self.assertEqual(self.session.journal.list_transactions(), [])

    def test_readback_rejects_collateral_changes_and_lost_formula(self):
        for corrupt in (
            lambda m: m["sheets"][0]["tables"][1]["cells"]["B2"].update(value=999),
            lambda m: m["sheets"][0]["tables"][0]["cells"]["B4"].update(formula=None),
            lambda m: m["sheets"][0]["tables"][0]["cells"]["B4"].update(formula="=999"),
            lambda m: m["sheets"][0]["tables"][0].update(name="Wrong"),
        ):
            self.bridge.corrupt = corrupt
            with self.assertRaises(core.GlassError):
                self.execute(self.op(cell="B2", value=150))
            self.assertEqual(self.path.read_bytes(), self.original)

    def test_failed_native_write_preserves_source_and_history(self):
        def fail(path, edits):
            Path(path).write_bytes(b"partial staged save")
            raise core.GlassError("Native save failed")

        with patch.object(self.bridge, "mutate", side_effect=fail):
            with self.assertRaisesRegex(core.GlassError, "Native save failed"):
                self.execute(self.op(cell="B2", value=150))
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.session.journal.list_transactions(), [])

    def test_missing_or_malformed_bridge_model_fails_closed(self):
        for model in (
            {},
            {"sheets": [None]},
            {"sheets": [{"name": "x", "tables": [None]}]},
        ):
            with self.subTest(model=model), self.assertRaises(core.GlassError):
                n.validate_model(model)
        model = workbook()
        model["sheets"][0]["tables"][0]["cells"]["Z9"] = {"value": 1}
        with self.assertRaises(core.GlassError):
            n.validate_model(model)

    def test_checkpoint_original_export_and_conflicts(self):
        initial = self.session.save_checkpoint("Before")["checkpoint"]["checkpoint_id"]
        first = self.execute(self.op(cell="B2", value=150))
        changed = self.path.read_bytes()
        saved = self.session.save_checkpoint("Sales")["checkpoint"]["checkpoint_id"]
        second = self.execute(self.op(cell="C2", value=50))
        with self.assertRaises(core.GlassConflictError):
            self.session.undo(first["tx_id"])
        self.session.revert_to(saved)
        self.assertEqual(self.path.read_bytes(), changed)
        for source_id, expected in (
            ("original", self.original),
            (initial, self.original),
            (saved, changed),
            ("current", changed),
        ):
            dest = self.root / (source_id + ".numbers")
            self.session.export_copy(dest, source_id=source_id)
            self.assertEqual(dest.read_bytes(), expected)
        self.session.revert_to("original")
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(
            second["status"], "active"
        )  # returned receipt is immutable history

    def test_source_changed_during_planning_and_during_native_write(self):
        context, _ = self.session.context(self.session.anchor())
        self.path.write_bytes(package(extra={"other": b"external"}))
        with self.assertRaises(core.GlassConflictError):
            self.execute(self.op(cell="B2", value=150), context=context)
        self.path.write_bytes(self.original)
        self.bridge.corrupt = lambda m: self.path.write_bytes(
            package(extra={"external": b"new"})
        )
        with self.assertRaises(core.GlassConflictError):
            self.execute(self.op(cell="B2", value=150))
        with zipfile.ZipFile(self.path) as archive:
            self.assertEqual(archive.read("external"), b"new")

    def test_directory_bundle_readonly_ruling_and_current_export(self):
        path = self.bundle()
        before = n.package_members(path)
        session = self.new_session(path)
        context, _ = session.context(session.anchor())
        self.assertTrue(context["complete"])
        with self.assertRaisesRegex(core.GlassError, "Directory-bundle.*read-only"):
            self.execute(self.op(cell="B2", value=150), session=session)
        self.assertFalse(self.bridge.writes)
        self.assertEqual(n.package_members(path), before)
        dest = self.root / "Bundle-copy.numbers"
        session.export_copy(dest)
        self.assertEqual(n.package_members(dest), before)
        self.assertEqual(n.studio_state(session)["health"], "Read-only inspection")
        with self.assertRaises(core.GlassError):
            session.export_copy(self.root / "Earlier.numbers", source_id="original")

    def test_offline_manifest_and_metadata_are_honest_readonly(self):
        session = self.new_session(self.path, bridge=False)
        context, _ = session.context(session.anchor())
        self.assertEqual(context["source"], "embedded-manifest")
        with self.assertRaisesRegex(core.GlassError, "read-only"):
            self.execute(self.op(cell="B2", value=150), session=session)
        with zipfile.ZipFile(self.path, "w") as archive:
            archive.writestr("Index/Document.iwa", b"\x00Revenue table token\x00")
            archive.writestr(
                "Metadata/Properties.plist", plistlib.dumps({"title": "Quarterly"})
            )
            archive.writestr("preview.jpg", b"jpeg")
        context, _ = session.context(session.anchor())
        self.assertFalse(context["complete"])
        self.assertEqual(context["metadata"]["title"], "Quarterly")
        self.assertIn("Revenue table token", context["tokens"])
        self.assertIn("Read-only", n.studio_state(session)["health"])
        self.assertEqual(n.studio_media(session, {})[:2], (b"jpeg", "image/jpeg"))

    def test_package_rejects_unsafe_members_and_symlinks(self):
        for member in ("../escape", "/absolute", "a\\b"):
            self.path.write_bytes(package(extra={member: b"bad"}))
            with self.assertRaises(core.GlassError):
                n.package_members(self.path)
        path = self.bundle()
        (path / "escape").symlink_to(self.path)
        with self.assertRaises(core.GlassError):
            n.package_members(path)
        with patch.object(n, "MAX_PACKAGE", 10), self.assertRaises(core.GlassError):
            n.package_members(self.path)

    def test_studio_multitable_escape_and_formula_tooltips(self):
        model = workbook()
        model["sheets"][0]["tables"][0]["cells"]["A2"][
            "value"
        ] = '<img src=x onerror="bad()">'
        self.path.write_bytes(package(model))
        state = n.studio_state(self.session)
        html = state["view_html"]
        self.assertIn('data-numbers-tab="1"', html)
        self.assertIn('data-glass-select="Overview::Revenue"', html)
        self.assertIn('data-glass-select="Overview::Costs"', html)
        self.assertIn('data-glass-select="Overview::Revenue!B4"', html)
        self.assertIn('title="=SUM(B2:B3)"', html)
        self.assertIn('data-glass-label="Overview · Revenue · B4"', html)
        self.assertNotIn("<img src=x", html)

    def test_loopback_state_interact_and_undo(self):
        tx = self.execute(self.op(cell="B2", value=150))
        with surfaces.SurfaceStudioServer(self.session) as server:
            conn = http.client.HTTPConnection("127.0.0.1", server.server.server_port)
            self.addCleanup(conn.close)
            conn.request("GET", "/api/state")
            response = conn.getresponse()
            state = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertIn("Overview::Revenue!B4", state["surface"]["view_html"])
            for action, body in (
                (
                    "interact",
                    {"prompt": "Why did sales rise?", "select": "Overview::Revenue!B3"},
                ),
                ("undo", {"transaction_id": tx["tx_id"]}),
            ):
                conn.request(
                    "POST",
                    "/api/" + action,
                    json.dumps(body),
                    {"Content-Type": "application/json", "X-Glass-Token": server.token},
                )
                response = conn.getresponse()
                result = json.loads(response.read())
                self.assertEqual(response.status, 200, result)
                self.assertIn("state", result)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_loopback_model_edit_publishes_verified_snapshot(self):
        self.model.return_value = {
            **answer(),
            "action": "edit",
            "process": "model_data",
            "answer": "",
            "mechanics": "",
            "citations": [],
            "summary": "Updated January sales",
            "edits": [self.op(cell="B2", value=155)],
        }
        with surfaces.SurfaceStudioServer(self.session) as server:
            conn = http.client.HTTPConnection("127.0.0.1", server.server.server_port)
            self.addCleanup(conn.close)
            conn.request(
                "POST",
                "/api/interact",
                json.dumps(
                    {
                        "prompt": "Set January sales to 155",
                        "select": "Overview::Revenue!B2",
                    }
                ),
                {"Content-Type": "application/json", "X-Glass-Token": server.token},
            )
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 200, result)
            self.assertEqual(result["intent"], "apply")
            self.assertTrue(result["transaction"]["verifications"]["numbers_read_back"])
            self.assertEqual(self.table()["cells"]["B2"]["value"], 155)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.path = Path("/example/Revenue.numbers")
        self.bounds = {"x": -1200, "y": 40, "width": 900, "height": 700}
        self.window = {
            "window_id": 12,
            "pid": 47,
            "owner_name": "Numbers",
            "title": "Revenue",
            "bounds": self.bounds,
        }
        self.calls = []

        def run(script, argv):
            self.calls.append((script, argv))
            return json.dumps(
                {
                    "probe": {"open": True},
                    "open": {"name": "Revenue", "bounds": self.bounds},
                    "selection": {
                        "sheet": "Overview",
                        "table": "Revenue",
                        "range": "B2:C3",
                    },
                    "navigate": {"selected": True},
                    "flush": {"saved": True},
                    "reload": {"name": "Revenue", "bounds": self.bounds},
                }[argv[1]]
            )

        self.run = run
        self.launch = Mock(side_effect=AssertionError("Unexpected app launch"))
        self.adapter = n.NumbersDesktopAdapter(
            app_finder=lambda: Path("/Applications/Numbers.app"),
            osascript_runner=run,
            window_lister=lambda: [self.window],
            app_launcher=self.launch,
        )

    def test_native_selection_navigation_flush_reload(self):
        with patch.object(n.sys, "platform", "darwin"):
            target = self.adapter.open_and_target(self.path)
        self.assertEqual(target.window_id, 12)
        selection = self.adapter.read_selection(target, self.path)
        self.assertEqual(selection["label"], "Overview · Revenue · B2:C3")
        self.assertEqual(selection["locator"]["spec"], "Overview::Revenue!B2:C3")
        self.assertTrue(
            self.adapter.navigate_citation(target, self.path, "[Overview::Revenue!B4]")
        )
        self.assertFalse(
            self.adapter.navigate_citation(target, self.path, "[Sheet1!A1]")
        )
        self.assertTrue(self.adapter.flush_unsaved_changes(target, self.path))
        self.assertEqual(self.adapter.reload_from_disk(target, self.path).window_id, 12)
        for script, argv in self.calls:
            self.assertNotIn(str(self.path), script)
            self.assertEqual(argv[0], str(self.path))

    def test_native_launchservices_only_when_missing_and_ambiguous_windows_fail(self):
        calls = iter(
            [
                {"open": False},
                {"open": True},
                {"name": "Revenue", "bounds": self.bounds},
            ]
        )
        launcher = Mock()
        adapter = n.NumbersDesktopAdapter(
            app_finder=lambda: Path("/Numbers.app"),
            osascript_runner=lambda script, argv: json.dumps(next(calls)),
            window_lister=lambda: [self.window],
            app_launcher=launcher,
        )
        with patch.object(n.sys, "platform", "darwin"):
            adapter.open_and_target(self.path)
        launcher.assert_called_once_with(Path("/Numbers.app"), self.path)
        self.adapter.windows = lambda: [self.window, {**self.window, "window_id": 13}]
        with self.assertRaisesRegex(core.GlassError, "one exact"):
            self.adapter.target(self.path, {"name": "Revenue", "bounds": self.bounds})

    def test_bridge_transports_user_text_as_data_and_rejects_bad_receipts(self):
        runner = Mock(return_value='{"saved":true}')
        bridge = n.NumbersBridge(runner)
        edits = [
            {
                "op": "set_cell",
                "sheet": "O'Neil",
                "table": 'Say "hi"',
                "cell": "A1",
                "value": "a\nb",
            }
        ]
        bridge.mutate(self.path, edits)
        script, argv = runner.call_args.args
        self.assertNotIn("O'Neil", script)
        self.assertEqual(json.loads(argv[2])["edits"], edits)
        for result in ("no JSON", "[]", '{"saved":false}'):
            runner.return_value = result
            with self.assertRaises(core.GlassError):
                bridge.mutate(self.path, edits)

    @unittest.skipUnless(sys.platform == "darwin", "macOS compile-only check")
    def test_native_programs_compile_without_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            for language, source in (
                ("JavaScript", n.NUMBERS_PROGRAM),
                ("AppleScript", n.appleevent_script()),
            ):
                result = subprocess.run(
                    [
                        "osacompile",
                        "-l",
                        language,
                        "-o",
                        str(Path(directory) / (language + ".scpt")),
                        "-",
                    ],
                    input=source,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

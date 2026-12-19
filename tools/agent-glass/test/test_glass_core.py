"""Executed, zero-network contracts for the shared Glass substrate."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
import glass_harness as harness


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def file(self, name, text):
        path = self.root / name
        path.write_text(text)
        return path

    def anchor(self, kind="pdf_region", **locator):
        return core.GlassAnchor(
            "a1",
            kind,
            "Selected evidence",
            locator,
            {"source": "budget.md", "line": 42},
            "quote",
        )


class TargetTests(TempCase):
    def test_classification_matrix(self):
        for target, kind in [
            ("https://example.org/app", "web"),
            ("http://example.org/a.pdf?x=2", "pdf"),
            ("file:///a.html", "web"),
            ("file:///a.PDF", "pdf"),
            ("/a.xlsx", "excel"),
            ("/a.xlsm", "excel"),
            ("/a.csv", "excel"),
            ("/a.tsv", "excel"),
            ("/a.md", "doc"),
            ("/a.html", "doc"),
            ("/a.htm", "doc"),
        ]:
            with self.subTest(target=target):
                self.assertEqual(core.classify_target(target).kind, kind)
        self.assertEqual(core.classify_target(ios=True).kind, "native_app")
        self.assertEqual(core.classify_target(ios="device-42").ios, "device-42")
        self.assertEqual(core.classify_target(app=123).app, 123)
        self.assertEqual(
            core.classify_target(app="com.apple.TextEdit").kind, "native_app"
        )
        for kwargs in [
            {},
            {"raw_target": "ftp://host/a"},
            {"raw_target": "file://remote/a.pdf"},
            {"raw_target": "a.unsupported"},
            {"ios": True, "app": "x"},
        ]:
            with self.assertRaises(core.GlassError):
                core.classify_target(**kwargs)

    def test_sidecars_stable_separate_and_configurable(self):
        target = core.classify_target(str(self.root / "Budget.pdf"))
        self.assertEqual(
            core.sidecar_path_for(target), self.root / ".Budget.pdf.glass.json"
        )
        (self.root / ".git").mkdir()
        sidecar = core.sidecar_path_for(target)
        self.assertEqual(sidecar.parent, self.root / ".dev/glass")
        self.assertEqual(sidecar, target.sidecar_path)
        self.assertEqual(
            core.sidecar_path_for(target, directory=self.root / "notes").parent,
            self.root / "notes",
        )
        one = core.classify_target("https://a.test/report.pdf")
        two = core.classify_target("https://b.test/report.pdf")
        self.assertNotEqual(core.sidecar_path_for(one), core.sidecar_path_for(two))
        self.assertNotEqual(
            core.classify_target(app=1).sidecar_path,
            core.classify_target(app=2).sidecar_path,
        )
        self.assertFalse((self.root / "Budget.pdf").exists())

    def test_pdf_anchor_forms(self):
        for spec in ("p29", "page:29"):
            self.assertEqual(core.parse_anchor_spec("pdf", spec), {"page": 29})
        self.assertEqual(
            core.parse_anchor_spec("pdf", "p29:100,120,400,260"),
            {"page": 29, "rect_pt": [100.0, 120.0, 400.0, 260.0]},
        )
        self.assertEqual(
            core.parse_anchor_spec("pdf", "p29:'CAC Payback'"),
            {"page": 29, "quote": "CAC Payback"},
        )
        for spec in (
            "p0",
            "p29:1,2,0,4",
            "p29:nan,1,2,3",
            "p29:-1,2,3,4",
            "p1:''",
            "page:abc",
        ):
            with self.assertRaises(core.GlassError):
                core.parse_anchor_spec("pdf", spec)

    def test_sheet_and_source_anchors(self):
        self.assertEqual(
            core.parse_anchor_spec("excel", "Unit Economics!D14:G22"),
            {"sheet": "Unit Economics", "range": "D14:G22"},
        )
        self.assertEqual(
            core.parse_anchor_spec("excel", "'Owner''s Plan'!$d$14"),
            {"sheet": "Owner's Plan", "range": "D14"},
        )
        self.assertEqual(
            core.parse_anchor_spec("excel", "D14:G22"), {"range": "D14:G22"}
        )
        for spec in ("A0", "XFE1", "A1048577", "!A1", "A1:garbage"):
            with self.assertRaises(core.GlassError):
                core.parse_anchor_spec("excel", spec)
        for kind in ("web", "native_app", "doc"):
            self.assertEqual(
                core.parse_anchor_spec(kind, "src/App.tsx:42"),
                {"path": "src/App.tsx", "line": 42},
            )
        self.assertEqual(
            core.parse_anchor_spec("web", "button:nth-child(2)"),
            {"selector": "button:nth-child(2)"},
        )
        self.assertEqual(core.parse_anchor_spec("pdf", None), {})

    def test_citations(self):
        text = "[p. 14] [pp. 24-25] [Sheet 'Burn'!F19] [Assumptions!B6:B12] [src/file.tsx:42] [p. 29] [Unit Economics!D14]"
        pills = core.extract_citations(text + " [p. 14] [not a citation] [pp. 25-24]")
        self.assertEqual(len(pills), 7)
        self.assertEqual(pills[1]["locator"], {"page": 24, "end_page": 25})
        self.assertEqual(pills[2]["locator"], {"sheet": "Burn", "range": "F19"})
        self.assertEqual(
            pills[-1]["locator"], {"sheet": "Unit Economics", "range": "D14"}
        )
        self.assertEqual(pills[4]["locator"]["line"], 42)

    def test_anchor_roundtrip(self):
        anchor = self.anchor(page=29)
        self.assertEqual(
            core.GlassAnchor(**json.loads(json.dumps(asdict(anchor)))), anchor
        )
        with self.assertRaises(core.GlassError):
            self.anchor("pdf")


class MarginaliaTests(TempCase):
    def setUp(self):
        super().setUp()
        self.artifact = self.root / "report.pdf"
        self.artifact.write_bytes(b"original artifact bytes")
        self.store = core.MarginaliaStore(self.root / ".report.pdf.glass.json")

    def test_lifecycle_filters_promotion_and_artifact_immutability(self):
        original = self.artifact.read_bytes()
        thread = self.store.create_thread(
            self.anchor(page=29),
            "Why?",
            "See [p. 14]",
            suggested_edit="Fix denominator",
            model="opus",
        )
        tid = thread["thread_id"]
        self.store.reply_thread(
            tid,
            "What about costs?",
            "Include them [Unit Economics!D14]",
            suggested_edit="Include costs",
        )
        sheet = self.store.create_thread(
            self.anchor("sheet_range", sheet="Burn", range="F19"), "Cost?", "Ten"
        )
        self.assertEqual(len(self.store.list_threads(page=29)), 1)
        self.assertEqual(
            self.store.list_threads(sheet="Burn")[0]["thread_id"], sheet["thread_id"]
        )
        self.store.resolve_thread(tid, "Use net revenue")
        self.assertEqual(len(self.store.list_threads(status="resolved")), 1)
        with self.assertRaises(core.GlassError):
            self.store.reply_thread(tid, "x", "y")
        anchor, instruction = self.store.build_edit_instruction_from_thread(
            tid, "Keep layout"
        )
        self.assertEqual(anchor.locator, {"page": 29})
        for phrase in (
            "Fix denominator",
            "Include costs",
            "Use net revenue",
            "Keep layout",
            "What about costs?",
        ):
            self.assertIn(phrase, instruction)
        self.store.reopen_thread(tid)
        self.assertEqual(
            len(core.MarginaliaStore(self.store.path).list_threads(status="open")), 2
        )
        self.store.delete_thread(tid)
        self.assertEqual(len(self.store.list_threads()), 1)
        self.assertEqual(self.artifact.read_bytes(), original)

    def test_interleaved_instances_preserve_threads_and_other_sections(self):
        other = core.MarginaliaStore(self.store.path)
        self.store.create_thread(self.anchor(page=1), "a", "b")
        other.create_thread(self.anchor(page=2), "c", "d")
        data = json.loads(self.store.path.read_text())
        data["transactions"] = [{"tx_id": "existing"}]
        self.store.path.write_text(json.dumps(data))
        self.store.create_thread(self.anchor(page=3), "e", "f")
        self.assertEqual(len(other.list_threads()), 3)
        self.assertEqual(
            json.loads(self.store.path.read_text())["transactions"],
            [{"tx_id": "existing"}],
        )

    def test_atomic_replace_failure_preserves_old_json(self):
        self.store.create_thread(self.anchor(page=1), "a", "b")
        original = self.store.path.read_bytes()
        with patch.object(core.os, "replace", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.store.create_thread(self.anchor(page=2), "c", "d")
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(len(self.store.list_threads()), 1)
        self.assertEqual(list(self.root.glob("..report.pdf.glass.json.*")), [])

    def test_corrupt_sidecar_fails_closed(self):
        self.store.path.write_text("not JSON")
        with self.assertRaises(ValueError):
            self.store.create_thread(self.anchor(), "x", "y")
        self.assertEqual(self.store.path.read_text(), "not JSON")


class JournalTests(TempCase):
    def setUp(self):
        super().setUp()
        self.journal = core.TransactionJournal(
            self.root / ".dev/glass/target.glass.json"
        )
        self.base = "".join(f"line {i}\n" for i in range(30))
        self.path = self.file("source.md", self.base)

    def change(self, before, after, path=None):
        path = path or self.path
        path.write_bytes(after.encode())
        return self.journal.record(
            "edit", "anchor", [core.TextPatchUnit(str(path), before, after)]
        )

    def test_create_undo_and_failed_multi_file_publish(self):
        created = self.root / "new.tsx"
        unit = core.TextPatchUnit(
            str(created), "", "export const New = 1;\n", before_exists=False
        )
        tx = self.journal.apply("create", "new module", [unit])
        self.assertTrue(created.is_file())
        self.journal.undo(tx["tx_id"])
        self.assertFalse(created.exists())
        old = self.path.read_bytes()
        with patch.object(self.journal, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.journal.apply(
                    "batch",
                    "files",
                    [unit, core.TextPatchUnit(str(self.path), self.base, "changed")],
                )
        self.assertFalse(created.exists())
        self.assertEqual(self.path.read_bytes(), old)

    def test_external_revert_is_not_reported_as_a_successful_undo(self):
        tx = self.change(self.base, self.base.replace("line 2", "changed"))
        self.path.write_text(self.base)
        with self.assertRaises(core.GlassConflictError):
            self.journal.undo(tx["tx_id"])
        self.assertEqual(self.journal.list_transactions()[0]["status"], "active")

    def test_out_of_order_same_file_preserves_two_later_edits(self):
        first = self.base.replace("line 2\n", "first\n")
        second = first.replace("line 14\n", "second\n")
        third = second.replace("line 25\n", "third\n")
        t1 = self.change(self.base, first)
        t2 = self.change(first, second)
        t3 = self.change(second, third)
        self.journal.undo(t1["tx_id"])
        self.assertEqual(self.path.read_text(), third.replace("first\n", "line 2\n"))
        self.assertEqual(
            [t["status"] for t in self.journal.list_transactions()],
            ["undone", "active", "active"],
        )
        core.TransactionJournal(self.journal.path).undo(t2["tx_id"])
        self.assertEqual(
            self.path.read_text(), self.base.replace("line 25\n", "third\n")
        )
        self.journal.undo(t3["tx_id"])
        self.assertEqual(self.path.read_text(), self.base)

    def test_overlap_names_actual_conflicting_transaction_and_no_disk_write(self):
        first = self.base.replace("line 2\n", "first\n")
        second = first.replace("first\n", "overwritten\n")
        third = second.replace("line 25\n", "third\n")
        t1 = self.change(self.base, first)
        t2 = self.change(first, second)
        self.change(second, third)
        original_json = self.journal.path.read_bytes()
        with self.assertRaises(core.GlassConflictError) as error:
            self.journal.undo(t1["tx_id"])
        self.assertEqual(error.exception.tx_ids, [t2["tx_id"]])
        self.assertEqual(self.path.read_text(), third)
        self.assertEqual(self.journal.path.read_bytes(), original_json)

    def test_conflict_in_second_unit_leaves_first_unit_untouched(self):
        p2 = self.file("other.md", "after\n")
        self.path.write_text("after\n")
        t = self.journal.record(
            "two",
            "anchor",
            [
                core.TextPatchUnit(str(self.path), "before\n", "after\n"),
                core.TextPatchUnit(str(p2), "before\n", "after\n"),
            ],
        )
        p2.write_text("external\n")
        with self.assertRaises(core.GlassConflictError):
            self.journal.undo(t["tx_id"])
        self.assertEqual(self.path.read_text(), "after\n")
        self.assertEqual(p2.read_text(), "external\n")

    def test_pure_python_diff3_when_git_absent(self):
        first = self.base.replace("line 2\n", "first\n")
        second = first.replace("line 20\n", "second\n")
        t1 = self.change(self.base, first)
        self.change(first, second)
        with patch.object(core.shutil, "which", return_value=None):
            self.journal.undo(t1["tx_id"])
        self.assertEqual(
            self.path.read_text(), self.base.replace("line 20\n", "second\n")
        )
        with patch.object(core.shutil, "which", return_value=None):
            with self.assertRaises(core.GlassConflictError):
                core._merge_text("new\n", "old\n", "prior\n")
            self.assertEqual(
                core._merge_text("a\nx\nb\nc\n", "a\nb\nc\n", "a\nb\nz\n"),
                "a\nx\nb\nz\n",
            )
            self.assertEqual(
                core._merge_text("a\nc\nd\n", "a\nb\nc\nd\n", "a\nb\nc\nz\n"),
                "a\nc\nz\n",
            )

    def test_git_error_is_not_silently_fallback(self):
        with patch.object(
            core.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 10)
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                core._merge_text("a", "b", "c")

    def test_apply_verifies_staged_files_and_persists(self):
        def verify(staged):
            self.assertEqual(self.path.read_text(), self.base)
            self.assertEqual(staged[str(self.path)].read_text(), "new\n")
            return {"ok": True, "domain": "text"}

        t = self.journal.apply(
            "new",
            "anchor",
            [core.TextPatchUnit(str(self.path), self.base, "new\n")],
            verifier=verify,
        )
        self.assertEqual(t["verifications"]["domain"], "text")
        self.assertEqual(self.path.read_text(), "new\n")
        self.journal.undo(t["tx_id"])
        self.assertEqual(self.path.read_text(), self.base)

    def test_verification_failure_has_zero_effect(self):
        with self.assertRaises(core.GlassError):
            self.journal.apply(
                "new",
                "a",
                [core.TextPatchUnit(str(self.path), self.base, "new")],
                verifier=lambda _: {"ok": False},
            )
        self.assertEqual(self.path.read_text(), self.base)
        self.assertEqual(self.journal.list_transactions(), [])

    def test_sidecar_failure_rolls_back_all_published_files(self):
        p2 = self.file("other.md", "old")
        with patch.object(self.journal, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.journal.apply(
                    "new",
                    "a",
                    [
                        core.TextPatchUnit(str(self.path), self.base, "new"),
                        core.TextPatchUnit(str(p2), "old", "new"),
                    ],
                )
        self.assertEqual(self.path.read_text(), self.base)
        self.assertEqual(p2.read_text(), "old")

    def test_external_edit_during_verification_is_preserved(self):
        def verify(staged):
            self.path.write_text("external")
            return {"ok": True}

        with self.assertRaises(core.GlassConflictError):
            self.journal.apply(
                "x",
                "a",
                [core.TextPatchUnit(str(self.path), self.base, "new")],
                verifier=verify,
            )
        self.assertEqual(self.path.read_text(), "external")
        self.assertEqual(self.journal.list_transactions(), [])

    def test_duplicate_reserved_targets_and_repeated_undo_fail(self):
        u = core.TextPatchUnit(str(self.path), self.base, "new")
        with self.assertRaises(core.GlassError):
            self.journal.apply("x", "a", [u, u])
        with self.assertRaises(core.GlassError):
            self.journal.record(
                "x", "a", [core.TextPatchUnit(str(self.journal.path), "", "")]
            )
        t = self.journal.apply("x", "a", [u])
        self.journal.undo(t["tx_id"])
        with self.assertRaises(core.GlassError):
            self.journal.undo(t["tx_id"])

    def artifact_unit(self, path, before, after):
        b = self.journal.store_blob(before)
        a = self.journal.store_blob(after)
        return core.ArtifactSnapshotUnit(
            str(path),
            b,
            a,
            str(self.journal.blob_dir / b),
            str(self.journal.blob_dir / a),
        )

    def test_binary_blob_integrity_bounds_and_undo(self):
        path = self.root / "report.pdf"
        path.write_bytes(b"before")
        unit = self.artifact_unit(path, b"before", b"after")
        t = self.journal.apply("binary", "p1", [unit])
        self.assertEqual(path.read_bytes(), b"after")
        self.journal.undo(t["tx_id"])
        self.assertEqual(path.read_bytes(), b"before")
        self.journal.max_blob_bytes = 2
        with self.assertRaises(core.GlassError):
            self.journal.store_blob(b"too big")
        self.journal.max_blob_bytes = core.MAX_BLOB_BYTES
        Path(unit.before_blob_path).write_bytes(b"corrupt")
        with self.assertRaises(core.GlassError):
            self.journal.record("binary", "p1", [unit])

    def test_binary_later_edit_conflicts(self):
        path = self.root / "report.pdf"
        path.write_bytes(b"before")
        t1 = self.journal.apply(
            "1", "p1", [self.artifact_unit(path, b"before", b"one")]
        )
        t2 = self.journal.apply("2", "p1", [self.artifact_unit(path, b"one", b"two")])
        with self.assertRaises(core.GlassConflictError) as error:
            self.journal.undo(t1["tx_id"])
        self.assertIn(t2["tx_id"], error.exception.tx_ids)
        self.assertEqual(path.read_bytes(), b"two")

    def test_rebuild_uses_cherry_picked_staged_source(self):
        path = self.root / "report.pdf"
        first = self.base.replace("line 2\n", "first\n")
        second = first.replace("line 20\n", "second\n")
        self.path.write_text(first)
        path.write_bytes(first.encode())
        unit = self.artifact_unit(path, self.base.encode(), first.encode())
        t1 = self.journal.record(
            "1", "p1", [core.TextPatchUnit(str(self.path), self.base, first), unit]
        )
        self.change(first, second)
        path.write_bytes(second.encode())

        def rebuild(staged, output):
            self.assertEqual(self.path.read_text(), second)
            output.write_bytes(staged[str(self.path)].read_bytes())

        self.journal.rebuild_callback = rebuild
        self.journal.undo(t1["tx_id"])
        expected = second.replace("first\n", "line 2\n")
        self.assertEqual(path.read_bytes(), expected.encode())
        self.assertEqual(self.path.read_text(), expected)

    def test_rebuild_failure_publishes_nothing(self):
        path = self.root / "report.pdf"
        path.write_bytes(b"before")
        unit = self.artifact_unit(path, b"before", b"after")
        self.journal.rebuild_callback = lambda *_: None
        with self.assertRaises(core.GlassError):
            self.journal.apply(
                "x", "a", [core.TextPatchUnit(str(self.path), self.base, "new"), unit]
            )
        self.assertEqual(self.path.read_text(), self.base)
        self.assertEqual(path.read_bytes(), b"before")

    def test_record_requires_actual_applied_result(self):
        with self.assertRaises(core.GlassConflictError):
            self.journal.record(
                "not applied",
                "a",
                [core.TextPatchUnit(str(self.path), self.base, "not on disk")],
            )
        self.assertEqual(self.journal.list_transactions(), [])

    def test_rebuild_cannot_erase_later_direct_binary_edit(self):
        path = self.root / "report.pdf"
        self.path.write_text("first")
        path.write_bytes(b"first")
        t1 = self.journal.record(
            "1",
            "a",
            [
                core.TextPatchUnit(str(self.path), self.base, "first"),
                self.artifact_unit(path, b"before", b"first"),
            ],
        )
        t2 = self.journal.apply(
            "direct", "a", [self.artifact_unit(path, b"first", b"direct")]
        )
        self.journal.rebuild_callback = lambda sources, output: output.write_bytes(
            b"rebuilt"
        )
        with self.assertRaises(core.GlassConflictError) as error:
            self.journal.undo(t1["tx_id"])
        self.assertEqual(error.exception.tx_ids, [t2["tx_id"]])
        self.assertEqual(path.read_bytes(), b"direct")
        self.assertEqual(self.path.read_text(), "first")

    def test_external_blobs_are_imported_to_owned_store(self):
        import hashlib

        path = self.root / "report.pdf"
        path.write_bytes(b"after")
        before = self.file("before.backup", "before")
        after = self.file("after.backup", "after")
        unit = core.ArtifactSnapshotUnit(
            str(path),
            hashlib.sha256(b"before").hexdigest(),
            hashlib.sha256(b"after").hexdigest(),
            str(before),
            str(after),
        )
        tx = self.journal.record("binary", "a", [unit])
        self.assertEqual(
            Path(tx["units"][0]["before_blob_path"]).parent, self.journal.blob_dir
        )
        before.write_bytes(b"changed external backup")
        self.journal.undo(tx["tx_id"])
        self.assertEqual(path.read_bytes(), b"before")

    def test_write_failure_on_second_target_rolls_back_first(self):
        other = self.file("other.md", "old")
        atomic = core._atomic_bytes

        def fail_second(path, data):
            if path == other and data == b"new":
                raise OSError("failed second target")
            return atomic(path, data)

        with patch.object(core, "_atomic_bytes", side_effect=fail_second):
            with self.assertRaises(OSError):
                self.journal.apply(
                    "two",
                    "a",
                    [
                        core.TextPatchUnit(str(self.path), self.base, "new"),
                        core.TextPatchUnit(str(other), "old", "new"),
                    ],
                )
        self.assertEqual(self.path.read_text(), self.base)
        self.assertEqual(other.read_text(), "old")
        self.assertEqual(self.journal.list_transactions(), [])


class CellJournalTests(TempCase):
    """The fake engine stores cell states in JSON; it exercises callback semantics,
    not XLSX fidelity (owned and tested by the Excel adapter)."""

    def setUp(self):
        super().setUp()
        self.workbook = self.file(
            "book.xlsx",
            json.dumps(
                {"Unit Economics!B4": [1, None], "Unit Economics!F10": [2, "=1+1"]}
            ),
        )
        self.calls = []
        self.journal = core.TransactionJournal(
            self.root / ".dev/glass/book.glass.json", cell_applier=self.applier
        )

    def applier(self, path, cells):
        self.assertNotEqual(path, self.workbook)
        self.calls.append((path, cells))
        data = json.loads(path.read_text())
        for cell in cells:
            key = cell["sheet"] + "!" + cell["cell"]
            if data[key] != [cell["before_value"], cell["before_formula"]]:
                raise core.GlassConflictError("Stale workbook cell")
            data[key] = [cell["after_value"], cell["after_formula"]]
        path.write_text(json.dumps(data))

    def unit(
        self, cell="B4", before=1, after=10, before_formula=None, after_formula=None
    ):
        return core.CellPatchUnit(
            str(self.workbook),
            [
                {
                    "sheet": "Unit Economics",
                    "cell": cell,
                    "before_value": before,
                    "after_value": after,
                    "before_formula": before_formula,
                    "after_formula": after_formula,
                }
            ],
        )

    def test_disjoint_cells_and_formulas_survive_out_of_order_undo(self):
        t1 = self.journal.apply("1", "B4", [self.unit()])
        self.journal.apply("2", "F10", [self.unit("F10", 2, 4, "=1+1", "=2+2")])
        self.journal.undo(t1["tx_id"])
        self.assertEqual(
            json.loads(self.workbook.read_text()),
            {"Unit Economics!B4": [1, None], "Unit Economics!F10": [4, "=2+2"]},
        )

    def test_overlapping_cells_name_transaction_without_callback_or_write(self):
        t1 = self.journal.apply("1", "B4", [self.unit()])
        t2 = self.journal.apply("2", "B4", [self.unit("$b$4", 10, 20)])
        original = self.workbook.read_bytes()
        calls = len(self.calls)
        with self.assertRaises(core.GlassConflictError) as error:
            self.journal.undo(t1["tx_id"])
        self.assertEqual(error.exception.tx_ids, [t2["tx_id"]])
        self.assertEqual(len(self.calls), calls)
        self.assertEqual(self.workbook.read_bytes(), original)

    def test_external_cell_change_is_rejected_by_domain_applier(self):
        t1 = self.journal.apply("1", "B4", [self.unit()])
        self.workbook.write_text(json.dumps({"Unit Economics!B4": [99, None]}))
        with self.assertRaises(core.GlassConflictError):
            self.journal.undo(t1["tx_id"])
        self.assertEqual(
            json.loads(self.workbook.read_text())["Unit Economics!B4"], [99, None]
        )

    def test_missing_applier_cannot_change_workbook(self):
        self.journal.cell_applier = None
        original = self.workbook.read_bytes()
        with self.assertRaises(core.GlassError):
            self.journal.apply("1", "B4", [self.unit()])
        self.assertEqual(self.workbook.read_bytes(), original)

    def test_structural_snapshot_undo_and_later_change_block(self):
        before = self.workbook.read_bytes()
        self.workbook.write_bytes(b"new structure")
        unit = core.CellPatchUnit(
            str(self.workbook), [], base64.b64encode(before).decode()
        )
        t1 = self.journal.record("structure", "sheet", [unit])
        self.journal.undo(t1["tx_id"])
        self.assertEqual(self.workbook.read_bytes(), before)
        self.workbook.write_bytes(b"new structure")
        t2 = self.journal.record("structure", "sheet", [unit])
        self.workbook.write_bytes(b"external structure")
        with self.assertRaises(core.GlassConflictError):
            self.journal.undo(t2["tx_id"])
        self.assertEqual(self.workbook.read_bytes(), b"external structure")

    def test_invalid_cells_and_snapshot_fail_before_callbacks(self):
        unit = self.unit()
        unit.cells.append(dict(unit.cells[0]))
        with self.assertRaises(core.GlassError):
            self.journal.apply("x", "a", [unit])
        with self.assertRaises(core.GlassError):
            self.journal.record(
                "x", "a", [core.CellPatchUnit(str(self.workbook), [], "not base64")]
            )
        self.assertEqual(self.calls, [])


class RouterTests(TempCase):
    def setUp(self):
        super().setUp()
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.response = {
            "answer": "Reconcile revenue [p. 29]",
            "citations": ["[p. 29]"],
            "contradictions": ["Totals differ"],
            "suggested_edit": "Fix total",
        }

    def test_multimodal_forwarding_and_explicit_model_settings(self):
        calls = []

        def model(*args, **kwargs):
            calls.append((args, kwargs))
            return json.dumps(self.response)

        router = core.GlassModelRouter(model_callable=model)
        with patch.object(
            core, "hydrate_credentials", side_effect=AssertionError("credential access")
        ):
            for choice, (name, effort, timeout) in core.MODEL_CHOICES.items():
                result = router.ask_socratic(
                    "Why?",
                    target=core.classify_target("a.pdf"),
                    anchor=self.anchor(page=29),
                    context={"pages": [29]},
                    images=[b"PNG"],
                    model=choice,
                )
                self.assertEqual(result, self.response)
                args, kwargs = calls[-1]
                self.assertEqual(kwargs["images"], [b"PNG"])
                self.assertEqual(
                    (
                        kwargs["model_override"],
                        kwargs["effort"],
                        kwargs["timeout_seconds"],
                    ),
                    (name, effort, timeout),
                )
                self.assertIn("denominators", args[1][0]["content"])
                self.assertEqual(
                    json.loads(args[1][1]["content"])["anchor"]["locator"], {"page": 29}
                )

    def test_finite_environment_fixture_does_not_hydrate_or_network(self):
        path = self.file("models.json", json.dumps([self.response, self.response]))
        os.environ["AGENT_DO_GLASS_TEST_MODEL"] = str(path)
        with patch.object(
            core, "hydrate_credentials", side_effect=AssertionError("credential access")
        ):
            router = core.GlassModelRouter()
            self.assertEqual(router.ask_socratic("a"), self.response)
            self.assertEqual(router.ask_socratic("b"), self.response)
            with self.assertRaises(core.GlassError):
                router.ask_socratic("c")

    def test_malformed_model_outputs_fail_closed(self):
        for response in (
            "not json",
            [],
            {},
            {**self.response, "citations": "wrong"},
            {**self.response, "suggested_edit": 3},
        ):
            router = core.GlassModelRouter(model_callable=lambda *a, r=response, **k: r)
            with self.assertRaises(core.GlassError):
                router.ask_socratic("why")

    def test_credentials_allowlist_without_openai(self):
        seen = []

        def run(key):
            seen.append(key)
            return subprocess.CompletedProcess([], 0, "test-only-value\n")

        os.environ["OPENAI_API_KEY"] = "existing-not-read"
        os.environ["ANTHROPIC_API_KEY"] = "present"
        self.assertEqual(
            core.hydrate_credentials(run), ["GOOGLE_API_KEY", "OPENROUTER_API_KEY"]
        )
        self.assertEqual(seen, ["GOOGLE_API_KEY", "OPENROUTER_API_KEY"])
        self.assertEqual(os.environ["OPENAI_API_KEY"], "existing-not-read")
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "present")

    def test_real_router_seam_is_lazy_and_hydrates_once(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        llm = Mock(return_value=SimpleNamespace(text=json.dumps(self.response)))
        hydrate = Mock(return_value=[])
        with (
            patch.dict(sys.modules, {"ai_router": SimpleNamespace(llm_call=llm)}),
            patch.object(core, "hydrate_credentials", hydrate),
        ):
            router = core.GlassModelRouter("neon", harness="api")
            hydrate.assert_not_called()
            router.ask_socratic("one", images=[b"png"])
            router.ask_socratic("two")
        hydrate.assert_called_once()
        self.assertEqual(llm.call_count, 2)
        self.assertEqual(llm.call_args.kwargs["model_override"], "google/gemini-4-neon")

    def test_constructor_distinguishes_omitted_and_explicit_model(self):
        self.assertEqual(core.GlassModelRouter(harness="Antigravity").model, "neon")
        self.assertEqual(core.GlassModelRouter(harness="Direct API").harness, "api")
        self.assertEqual(core.GlassModelRouter(harness="Auto (OAuth)").harness, "auto")
        for backend, model in (("claude", "opus"), ("agy", "neon"), ("codex", "astra")):
            self.assertEqual(core.GlassModelRouter(harness=backend).model, model)
        for backend in ("agy", "codex"):
            with self.assertRaisesRegex(core.GlassError, "incompatible"):
                core.GlassModelRouter("opus", harness=backend)
        for kwargs in ({"model": "nope"}, {"effort": "ultra"}, {"harness": "nope"}):
            with self.assertRaises(core.GlassError):
                core.GlassModelRouter(**kwargs)
        self.assertEqual(
            core.GlassModelRouter("Opus 5.5", effort="med").effort, "medium"
        )

    def test_oauth_ask_and_plan_use_real_transport_seam_without_credentials(self):
        for backend, key in (("claude", "sonnet"), ("agy", "carbon"), ("codex", "sol")):
            calls = []

            def run(argv, **kwargs):
                calls.append((argv, kwargs))
                body = self.response if len(calls) == 1 else {"edits": []}
                if backend == "codex":
                    Path(argv[argv.index("-o") + 1]).write_text(json.dumps(body))
                return subprocess.CompletedProcess(
                    argv, 0, json.dumps({"structured_output": body}), ""
                )

            with (
                self.subTest(backend=backend),
                patch.object(
                    core,
                    "hydrate_credentials",
                    side_effect=AssertionError("Keychain accessed"),
                ),
                patch.object(
                    harness.subprocess,
                    "run",
                    side_effect=AssertionError("real subprocess"),
                ),
            ):
                router = core.GlassModelRouter(
                    key,
                    harness=backend,
                    effort="max",
                    harness_runner=run,
                    context_dirs=[self.root],
                )
                self.assertEqual(
                    router.ask_socratic("why", images=[b"\x89PNG\r\n\x1a\nfixture"]),
                    self.response,
                )
                self.assertEqual(
                    router.plan_structured_edit(
                        "change",
                        context={},
                        json_schema={
                            "type": "object",
                            "properties": {"edits": {"type": "array"}},
                        },
                        system_prompt="Domain rules",
                    ),
                    {"edits": []},
                )
                self.assertEqual(len(calls), 2)
                self.assertEqual(router.harness, backend)
                self.assertEqual(router.model, key)
                self.assertEqual(
                    router.effort, "xhigh" if backend == "codex" else "max"
                )
                self.assertEqual(
                    router.last_backend["model"], harness.MODELS[key].cli_model
                )

    def test_auto_prefers_matching_oauth_and_preserves_requested_model_after_override(
        self,
    ):
        run = Mock(
            return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(self.response), ""
            )
        )
        with (
            patch.object(harness.shutil, "which", return_value="fake-cli") as which,
            patch.object(
                core,
                "hydrate_credentials",
                side_effect=AssertionError("Keychain accessed"),
            ),
        ):
            router = core.GlassModelRouter(harness_runner=run)
            router.ask_socratic("why", model="Carbon")
            self.assertEqual((router.harness, router.model), ("agy", "carbon"))
            router.ask_socratic("again")
            self.assertEqual((router.harness, router.model), ("claude", "opus"))
            self.assertEqual(
                [call.args[0] for call in which.call_args_list], ["agy", "claude"]
            )

    def test_auto_missing_cli_uses_api_but_explicit_missing_cli_fails(self):
        from types import SimpleNamespace

        llm = Mock(return_value=self.response)
        with (
            patch.object(harness.shutil, "which", return_value=None),
            patch.object(core, "hydrate_credentials") as hydrate,
            patch.dict(sys.modules, {"ai_router": SimpleNamespace(llm_call=llm)}),
        ):
            router = core.GlassModelRouter("Astra", effort="xhigh")
            router.ask_socratic("why")
            self.assertEqual(router.harness, "api")
            self.assertEqual(
                router.last_backend,
                {
                    "harness": "api",
                    "model": "openrouter/openai/gpt-6-astra",
                    "effort": "max",
                },
            )
            self.assertEqual(llm.call_args.kwargs["effort"], "max")
            hydrate.assert_called_once()
        with patch.object(
            core, "hydrate_credentials", side_effect=AssertionError("Keychain accessed")
        ):
            router = core.GlassModelRouter(
                harness="claude", harness_runner=Mock(side_effect=FileNotFoundError())
            )
            with self.assertRaisesRegex(core.GlassError, "Could not execute"):
                router.ask_socratic("why")

    def test_api_metadata_uses_the_answering_provider_model(self):
        from types import SimpleNamespace

        response = SimpleNamespace(
            text=json.dumps(self.response), provider="google", model="gemini-4-neon"
        )
        llm = Mock(return_value=response)
        with (
            patch.object(core, "hydrate_credentials"),
            patch.dict(sys.modules, {"ai_router": SimpleNamespace(llm_call=llm)}),
        ):
            router = core.GlassModelRouter(harness="api")
            router.ask_socratic("why")
            self.assertEqual(router.last_backend["model"], "google/gemini-4-neon")
            self.assertEqual(router.model, "opus")

    def test_auto_auth_fallback_requires_requested_provider_credentials(self):
        from types import SimpleNamespace

        for model, required_key in (
            ("opus", "ANTHROPIC_API_KEY"),
            ("neon", "GOOGLE_API_KEY"),
            ("astra", "OPENROUTER_API_KEY"),
        ):
            for available in (False, True):
                seen = []

                def credentials(key):
                    seen.append(key)
                    return subprocess.CompletedProcess(
                        [],
                        0 if available and key == required_key else 1,
                        "fixture-only" if available and key == required_key else "",
                        "",
                    )

                llm = Mock(return_value=self.response)
                runner = Mock(
                    return_value=subprocess.CompletedProcess(
                        [], 1, '{"error":{"code":"unauthenticated"}}', ""
                    )
                )
                with (
                    self.subTest(model=model, available=available),
                    patch.dict(os.environ, {}, clear=True),
                    patch.object(harness.shutil, "which", return_value="fake-cli"),
                    patch.dict(
                        sys.modules, {"ai_router": SimpleNamespace(llm_call=llm)}
                    ),
                ):
                    router = core.GlassModelRouter(
                        model, harness_runner=runner, credential_runner=credentials
                    )
                    if available:
                        self.assertEqual(router.ask_socratic("why"), self.response)
                        self.assertEqual(router.harness, "api")
                        self.assertEqual(
                            llm.call_args.kwargs["model_override"],
                            harness.MODELS[model].api_model,
                        )
                    else:
                        with self.assertRaisesRegex(
                            core.GlassError, "credentials.*unavailable"
                        ):
                            router.ask_socratic("why")
                        llm.assert_not_called()
                    self.assertIn(required_key, seen)

    def test_explicit_auth_and_other_auto_failures_never_hydrate_or_fallback(self):
        for backend, failure in (
            ("claude", subprocess.CompletedProcess([], 1, "", "Not logged in")),
            ("auto", subprocess.CompletedProcess([], 1, "", "Rate limit")),
            ("auto", subprocess.CompletedProcess([], 0, "invalid JSON", "")),
            ("auto", subprocess.TimeoutExpired("fake", 180)),
        ):
            runner = (
                Mock(side_effect=failure)
                if isinstance(failure, Exception)
                else Mock(return_value=failure)
            )
            with (
                patch.object(harness.shutil, "which", return_value="fake-cli"),
                patch.object(
                    core,
                    "hydrate_credentials",
                    side_effect=AssertionError("Keychain accessed"),
                ),
            ):
                router = core.GlassModelRouter(harness=backend, harness_runner=runner)
                with self.assertRaises(core.GlassError):
                    router.ask_socratic("why")
                self.assertIsNone(router.last_backend)

    def test_test_seams_never_discover_or_spawn_cli_or_hydrate(self):
        path = self.file("fixture.json", json.dumps(self.response))
        with (
            patch.object(
                harness.shutil, "which", side_effect=AssertionError("CLI discovery")
            ),
            patch.object(
                harness.subprocess, "run", side_effect=AssertionError("subprocess")
            ),
            patch.object(
                core, "hydrate_credentials", side_effect=AssertionError("Keychain")
            ),
            patch.dict(os.environ, {"AGENT_DO_GLASS_TEST_MODEL": str(path)}),
        ):
            self.assertEqual(
                core.GlassModelRouter(harness="codex").ask_socratic("why"),
                self.response,
            )
            call = Mock(return_value=self.response)
            router = core.GlassModelRouter(
                "Sol", effort="med", harness="codex", model_callable=call
            )
            self.assertEqual(router.ask_socratic("why"), self.response)
            self.assertEqual(
                call.call_args.kwargs["model_override"], "openrouter/openai/gpt-6.2-sol"
            )
            self.assertEqual(call.call_args.kwargs["effort"], "medium")

    def test_structured_domain_plan_forwards_schema_and_images(self):
        calls = []

        def model(*a, **k):
            calls.append((a, k))
            return {"edits": []}

        schema = {"type": "object", "required": ["edits"]}
        router = core.GlassModelRouter(model_callable=model)
        result = router.plan_structured_edit(
            "change",
            context={"page": 1},
            json_schema=schema,
            system_prompt="Domain rules",
            model_choice="neon",
            images=[b"image"],
        )
        self.assertEqual(result, {"edits": []})
        self.assertEqual(calls[0][1]["json_schema"], schema)
        self.assertEqual(calls[0][1]["images"], [b"image"])

    def test_domain_verified_apply_and_failed_verification(self):
        path = self.file("a.md", "before")
        target = core.classify_target(str(path))
        router = core.GlassModelRouter(
            model_callable=lambda *a, **k: {
                "summary": "Fix",
                "edits": [{"after": "after"}],
            }
        )
        journal = core.TransactionJournal(self.root / "journal.json")

        def prepare(plan):
            return [core.TextPatchUnit(str(path), "before", plan["edits"][0]["after"])]

        with self.assertRaises(core.GlassError):
            router.apply(
                "fix",
                target=target,
                anchor=self.anchor(),
                context={},
                journal=journal,
                prepare=prepare,
                verify=lambda _: {"ok": False},
            )
        self.assertEqual(path.read_text(), "before")
        tx = router.apply(
            "fix",
            target=target,
            anchor=self.anchor(),
            context={},
            journal=journal,
            prepare=prepare,
            verify=lambda _: {"ok": True, "check": "domain"},
        )
        self.assertEqual(path.read_text(), "after")
        self.assertEqual(tx["verifications"], {"ok": True, "check": "domain"})

    def test_strict_additional_properties_on_all_structured_schemas(self):
        import glass_session as gs

        def assert_closed_objects(node, trail="root"):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(
                        node.get("additionalProperties"),
                        False,
                        f"{trail} missing additionalProperties: False",
                    )
                    self.assertIn("properties", node, f"{trail} missing properties")
                for k, v in node.items():
                    assert_closed_objects(v, f"{trail}.{k}")
            elif isinstance(node, list):
                for idx, v in enumerate(node):
                    assert_closed_objects(v, f"{trail}[{idx}]")

        assert_closed_objects(core.SOCRATIC_SCHEMA, "SOCRATIC_SCHEMA")
        for key in ("code", "pdf_source", "pdf_orphan", "excel"):
            assert_closed_objects(gs.edit_plan_schema(key), f"edit_plan_schema({key})")
        stripped = gs._strip_null_edit_fields(
            [
                {
                    "type": "replace_rect_text",
                    "page": 1,
                    "quote": "Hi",
                    "text": "Yo",
                    "x": None,
                },
            ],
            "pdf_orphan",
        )
        self.assertEqual(
            stripped,
            [{"type": "replace_rect_text", "page": 1, "quote": "Hi", "text": "Yo"}],
        )
        cleared_cell = gs._strip_null_edit_fields(
            [
                {
                    "op": "set_cell",
                    "sheet": "S1",
                    "cell": "A1",
                    "value": None,
                    "formula": None,
                }
            ],
            "excel",
        )
        self.assertEqual(
            cleared_cell,
            [{"op": "set_cell", "sheet": "S1", "cell": "A1", "value": None}],
        )

    def test_session_namespaced_sidecar_paths_and_validation(self):
        outside = self.root / "Deck.pdf"
        outside.write_bytes(b"%PDF-1.4")
        t_default = core.classify_target(str(outside))
        t_named = core.classify_target(str(outside), session="cfo-pass")
        self.assertEqual(
            core.sidecar_path_for(t_default, directory=None),
            outside.parent / ".Deck.pdf.glass.json"
            if core._repo_for(outside) is None
            else core.sidecar_path_for(t_default),
        )
        repo_dir = self.root / "repo"
        (repo_dir / ".git").mkdir(parents=True)
        in_repo = repo_dir / "Model.xlsx"
        in_repo.write_bytes(b"PK")
        r_default = core.classify_target(str(in_repo))
        r_named = core.classify_target(str(in_repo), session="audit_2")
        self.assertNotEqual(r_default.sidecar_path, r_named.sidecar_path)
        self.assertTrue(r_named.sidecar_path.name.endswith("--audit_2.glass.json"))
        with tempfile.TemporaryDirectory() as td:
            ext = (Path(td).resolve()) / "Binder.pdf"
            ext.write_bytes(b"%PDF-1.4")
            e1 = core.classify_target(str(ext))
            e2 = core.classify_target(str(ext), session="legal.1")
            self.assertEqual(e1.sidecar_path, ext.parent / ".Binder.pdf.glass.json")
            self.assertEqual(
                e2.sidecar_path, ext.parent / ".Binder.pdf.legal.1.glass.json"
            )
        for bad in ("../escape", ".hidden", "a/b", "bad space", "x" * 65):
            with self.assertRaises(core.GlassError):
                core.classify_target(str(outside), session=bad)

    def test_clear_threads_preserves_transactions(self):
        sidecar = self.root / "clear.glass.json"
        store = core.MarginaliaStore(sidecar)
        journal = core.TransactionJournal(sidecar)
        self.assertEqual(store.clear_threads(), 0)
        self.assertFalse(sidecar.exists())
        doc = self.root / "note.md"
        doc.write_text("alpha\n")
        journal.apply(
            "Edit 1", "p1", [core.TextPatchUnit(str(doc), "alpha\n", "beta\n")]
        )
        t1 = store.create_thread(self.anchor(), "Q1?", "A1")
        t2 = store.create_thread(self.anchor(), "Q2?", "A2")
        store.resolve_thread(t2["thread_id"], "done")
        self.assertEqual(store.clear_threads(status="open"), 1)
        self.assertEqual(
            [t["thread_id"] for t in store.list_threads()], [t2["thread_id"]]
        )
        self.assertEqual(store.clear_threads(), 1)
        self.assertEqual(store.list_threads(), [])
        self.assertEqual(len(journal.list_transactions()), 1)
        self.assertEqual(doc.read_text(), "beta\n")

    def test_revert_all_overlapping_and_all_or_nothing_rollback(self):
        sidecar = self.root / "revert.glass.json"
        journal = core.TransactionJournal(sidecar)
        f1 = self.root / "f1.txt"
        f2 = self.root / "f2.txt"
        f1.write_text("line 1\n")
        f2.write_text("orig 2\n")
        # Two overlapping edits on the exact same line of f1 + an edit on f2
        journal.apply(
            "Step 1", "a", [core.TextPatchUnit(str(f1), "line 1\n", "line 1b\n")]
        )
        journal.apply(
            "Step 2", "a", [core.TextPatchUnit(str(f1), "line 1b\n", "line 1c\n")]
        )
        journal.apply(
            "Step 3", "b", [core.TextPatchUnit(str(f2), "orig 2\n", "next 2\n")]
        )
        # External drift on f1 causes step 2/3 rollback to fail -> f2 must NOT stay half-reverted!
        f1.write_text("external drift\n")
        with self.assertRaises(core.GlassConflictError):
            journal.revert_all()
        self.assertEqual(f2.read_text(), "next 2\n")
        self.assertEqual(
            [t["status"] for t in journal.list_transactions()],
            ["active", "active", "active"],
        )
        # Restore f1 to expected state -> revert_all succeeds atomically across overlapping edits
        f1.write_text("line 1c\n")
        reverted = journal.revert_all()
        self.assertEqual(len(reverted), 3)
        self.assertEqual(f1.read_text(), "line 1\n")
        self.assertEqual(f2.read_text(), "orig 2\n")
        self.assertEqual(
            [t["status"] for t in journal.list_transactions()],
            ["undone", "undone", "undone"],
        )

    def test_lock_baseline_clears_history_and_collects_unshared_blobs(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            art = folder / "report.pdf"
            art.write_bytes(b"v2")
            j1 = core.TransactionJournal(folder / ".report.pdf.glass.json")
            j2 = core.TransactionJournal(folder / ".report.pdf.pass2.glass.json")
            shared_digest = j1.store_blob(b"v1")
            only_j1_digest = j1.store_blob(b"v2")
            only_j2_digest = j2.store_blob(b"v3")
            j1.record(
                "Edit A",
                "p1",
                [
                    core.ArtifactSnapshotUnit(
                        str(art),
                        shared_digest,
                        only_j1_digest,
                        str(j1.blob_dir / shared_digest),
                        str(j1.blob_dir / only_j1_digest),
                    )
                ],
            )
            art.write_bytes(b"v3")
            j2.record(
                "Edit B",
                "p1",
                [
                    core.ArtifactSnapshotUnit(
                        str(art),
                        shared_digest,
                        only_j2_digest,
                        str(j2.blob_dir / shared_digest),
                        str(j2.blob_dir / only_j2_digest),
                    )
                ],
            )
            self.assertEqual(j1.lock_baseline(), 1)
            self.assertEqual(j1.list_transactions(), [])
            self.assertFalse((j1.blob_dir / only_j1_digest).exists())
            self.assertTrue((j1.blob_dir / shared_digest).exists())
            self.assertEqual(j2.lock_baseline(), 1)
            self.assertFalse(j2.blob_dir.exists())


if __name__ == "__main__":
    unittest.main()

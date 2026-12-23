#!/usr/bin/env python3
"""Executed workbook, localhost API and headless browser checks; no desktop launch.

Run: python3 -S -m unittest discover -s tools/agent-glass/test -p test_glass_excel.py -v
"""

import copy
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from xml.etree import ElementTree as ET

MODULE = Path(__file__).resolve().parents[1] / "glass_excel.py"
sys.path.insert(0, str(MODULE.parent))
import glass_excel as excel  # noqa: E402


def fixture(path, *, opaque=False):
    ns, rel, pkg, ct = excel.NS, excel.REL, excel.PKG, excel.CT
    entries = {
        "[Content_Types].xml": f'<Types xmlns="{ct}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in (1, 2, 3)
        )
        + "</Types>",
        "_rels/.rels": f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{ns}" xmlns:r="{rel}"><workbookPr date1904="0"/><bookViews><workbookView activeTab="0"/></bookViews><sheets><sheet name="Assumptions" sheetId="1" r:id="rId1"/><sheet name="Revenue &amp; Pipeline" sheetId="2" r:id="rId2"/><sheet name="36-Month P&amp;L" sheetId="3" r:id="rId3"/></sheets><calcPr calcId="191029"/></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{pkg}">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in (1, 2, 3)
        )
        + f'<Relationship Id="rId4" Type="{rel}/styles" Target="styles.xml"/><Relationship Id="rId5" Type="{rel}/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
        "xl/sharedStrings.xml": f'<sst xmlns="{ns}" count="4" uniqueCount="4"><si><t>Monthly price</t></si><si><t>Monthly churn</t></si><si><r><t>Opening </t></r><r><t>cash</t></r></si><si><t>Units</t></si></sst>',
        "xl/styles.xml": f'<styleSheet xmlns="{ns}"><numFmts count="1"><numFmt numFmtId="164" formatCode="$#,##0.00"/></numFmts><fonts count="1"><font><sz val="11"/><name val="Helvetica Neue"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="5"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/><xf numFmtId="164" fontId="0" fillId="0" borderId="0"/><xf numFmtId="10"/><xf numFmtId="1"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{ns}"><dimension ref="A1:D12"/><cols><col min="1" max="1" width="24" customWidth="1"/></cols><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Scenario inputs</t></is></c></row><row r="4"><c r="A4" t="s"><v>0</v></c><c r="B4" s="1"><v>100</v></c></row><row r="6"><c r="A6" t="s"><v>1</v></c><c r="B6" s="2"><v>0.035</v></c></row><row r="8" ht="22" customHeight="1"><c r="A8" t="s"><v>2</v></c><c r="B8" s="1"><v>10000</v></c></row><row r="10"><c r="B10" t="b"><v>1</v></c><c r="C10" s="4"><v>46000</v></c></row><row r="12"><c r="D12" t="inlineStr"><is><r><t>rich </t></r><r><rPr><b/></rPr><t>text</t></r></is></c></row></sheetData><mergeCells count="1"><mergeCell ref="A1:D1"/></mergeCells><pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/></worksheet>',
        "xl/worksheets/sheet2.xml": f'<worksheet xmlns="{ns}"><dimension ref="A6:D7"/><sheetData><row r="6"><c r="A6" t="s"><v>3</v></c><c r="C6"><v>12</v></c><c r="D6"><v>24</v></c></row><row r="7"><c r="C7"><f>\'Assumptions\'!$B$4*C6</f><v>1200</v></c><c r="D7"><f>\'Assumptions\'!$B$4*D6</f><v>2400</v></c></row></sheetData></worksheet>',
        "xl/worksheets/sheet3.xml": f'<worksheet xmlns="{ns}"><dimension ref="A6:D8"/><sheetData><row r="6"><c r="C6"><f>SUM(\'Revenue &amp; Pipeline\'!C7:D7)</f><v>3600</v></c></row><row r="7"><c r="C7"><f>IF(C6&gt;0,C6*(1-Assumptions!B6),0)</f><v>3474</v></c></row><row r="8"><c r="C8"><f>Assumptions!B8+C7</f><v>13474</v></c></row></sheetData></worksheet>',
        "xl/theme/theme1.xml": b'<?xml version="1.0"?><opaque-preserved>theme bytes</opaque-preserved>',
        "docProps/custom.xml": b"<custom>untouched</custom>",
    }
    if opaque:
        entries["xl/charts/chart1.xml"] = (
            b"<opaque-chart><formula>Assumptions!B4</formula></opaque-chart>"
        )
        entries["xl/drawings/drawing1.xml"] = b"<opaque-drawing/>"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.comment = b"Glass preservation fixture"
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        vault = mock.patch.dict(
            os.environ,
            {"AGENT_DO_GLASS_HOME": str(Path(self.temp.name) / "vault-home")},
        )
        vault.start()
        self.addCleanup(vault.stop)
        self.path = fixture(Path(self.temp.name) / "financial.xlsx")

    def model(self):
        return excel.load_workbook_model(self.path)

    def write(self, *ops):
        return excel.write_workbook_mutations(self.path, list(ops))

    def set(self, cell, value=None, formula=None, sheet="Assumptions"):
        return self.write(
            {
                "op": "set_cell",
                "sheet": sheet,
                "cell": cell,
                "formula": formula,
                "value": value,
            }
        )

    def evaluate(self, formula):
        model = self.model()
        model.sheets["Assumptions"].cells["Z1"] = excel.Cell(formula=formula)
        return excel.FormulaGraph(model).value("Assumptions", "Z1")


class WorkbookTests(FixtureCase):
    def test_reference_case_blank_coercion_and_reference_text_rules(self):
        self.assertEqual(self.evaluate("=assumptions!b4"), 100)
        self.assertEqual(self.evaluate("=Z99"), 0)
        self.assertEqual(self.evaluate("=SUM(A4,B4,B10)"), 100)
        self.assertEqual(self.evaluate("=COUNT(B10,B4,A4)"), 1)
        self.assertEqual(self.evaluate('=COUNTA(A4,"")'), 2)
        self.set("E4", 1)
        self.set("E5", 2)
        self.set("E6", 2)
        self.assertEqual(self.evaluate("=MATCH(2.5,E4:E6,1)"), 3)
        self.assertEqual(self.evaluate("=MATCH(2,E4:E6,1)"), 3)
        self.assertEqual(self.evaluate("=MATCH(2,E4:E6,0)"), 2)

    def test_csv_preserves_numeric_lexemes_bom_and_line_endings(self):
        path = Path(self.temp.name) / "lexical.csv"
        path.write_bytes(b"\xef\xbb\xbfprice,units\n3.00,2\n")
        excel.write_workbook_mutations(
            path, [{"op": "set_cell", "sheet": "lexical", "cell": "B2", "value": 4}]
        )
        self.assertEqual(path.read_bytes(), b"\xef\xbb\xbfprice,units\n3.00,4\n")

    def test_rich_text_and_style_undo_restore_original_xml(self):
        studio = excel.ExcelGlassServer(self.path)
        before = ET.tostring(self.model().sheets["Assumptions"].cells["D12"].element)
        tx = studio.apply(
            {
                "ops": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "D12",
                        "value": "changed",
                    }
                ]
            }
        )
        studio.undo({"transaction_id": tx["transaction_id"]})
        self.assertEqual(
            ET.tostring(self.model().sheets["Assumptions"].cells["D12"].element), before
        )
        tx = studio.apply(
            {
                "ops": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "number_format": "0%",
                    }
                ]
            }
        )
        studio.undo({"transaction_id": tx["transaction_id"]})
        self.assertEqual(
            self.model().sheets["Assumptions"].cells["B4"].number_format, "$#,##0.00"
        )

    def test_undo_rejects_new_integrity_error_and_external_drift(self):
        studio = excel.ExcelGlassServer(self.path)
        tx = studio.apply(
            {
                "ops": [
                    {"op": "set_cell", "sheet": "Assumptions", "cell": "E4", "value": 2}
                ]
            }
        )
        studio.apply(
            {
                "ops": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "E5",
                        "formula": "=10/E4",
                    }
                ]
            }
        )
        original = self.path.read_bytes()
        with self.assertRaises(excel.IntegrityError):
            studio.undo({"transaction_id": tx["transaction_id"]})
        self.assertEqual(original, self.path.read_bytes())
        self.set("E4", 3)
        with self.assertRaisesRegex(ValueError, "outside this transaction"):
            studio.undo({"transaction_id": tx["transaction_id"]})

    def test_calculation_chain_is_invalidated_without_touching_other_parts(self):
        with zipfile.ZipFile(self.path) as archive:
            entries = {n: archive.read(n) for n in archive.namelist()}
        entries["xl/calcChain.xml"] = (
            f'<calcChain xmlns="{excel.NS}"><c r="C7" i="2"/></calcChain>'.encode()
        )
        rels = ET.fromstring(entries["xl/_rels/workbook.xml.rels"])
        ET.SubElement(
            rels,
            f"{{{excel.PKG}}}Relationship",
            Id="chain",
            Type=excel.REL + "/calcChain",
            Target="calcChain.xml",
        )
        entries["xl/_rels/workbook.xml.rels"] = ET.tostring(rels)
        types = ET.fromstring(entries["[Content_Types].xml"])
        ET.SubElement(
            types,
            f"{{{excel.CT}}}Override",
            PartName="/xl/calcChain.xml",
            ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml",
        )
        entries["[Content_Types].xml"] = ET.tostring(types)
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        self.set("B4", 200)
        with zipfile.ZipFile(self.path) as archive:
            self.assertNotIn("xl/calcChain.xml", archive.namelist())
            self.assertNotIn(b"calcChain", archive.read("xl/_rels/workbook.xml.rels"))
            self.assertNotIn(b"calcChain", archive.read("[Content_Types].xml"))

    def test_namespace_extensions_survive_changed_worksheet(self):
        with zipfile.ZipFile(self.path) as archive:
            entries = {n: archive.read(n) for n in archive.namelist()}
        source = entries["xl/worksheets/sheet1.xml"].decode()
        source = source.replace(
            "<worksheet ",
            '<worksheet xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac" mc:Ignorable="x14ac" ',
            1,
        )
        entries["xl/worksheets/sheet1.xml"] = source.encode()
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        self.set("B4", 200)
        with zipfile.ZipFile(self.path) as archive:
            output = archive.read("xl/worksheets/sheet1.xml")
            self.assertIn(b"xmlns:x14ac=", output)
            self.assertIn(b'mc:Ignorable="x14ac"', output)
            ET.fromstring(output)

    def test_read_typed_cells_styles_rich_text_and_bounds(self):
        model = self.model()
        self.assertEqual(
            model.sheet_names, ["Assumptions", "Revenue & Pipeline", "36-Month P&L"]
        )
        sheet = model.sheets["Assumptions"]
        self.assertEqual(sheet.cells["A8"].value, "Opening cash")
        self.assertEqual(sheet.cells["D12"].value, "rich text")
        self.assertIs(sheet.cells["B10"].value, True)
        self.assertEqual(sheet.cells["B4"].format_hint, "currency")
        self.assertEqual(sheet.cells["B6"].format_hint, "percent")
        self.assertEqual(sheet.cells["C10"].format_hint, "date")
        self.assertEqual(sheet.merged_ranges, ["A1:D1"])
        self.assertEqual((sheet.max_row, sheet.max_column), (12, 4))
        self.assertEqual(model.sheets["36-Month P&L"].cells["C8"].value, 13474)

    def test_empty_batch_is_exact_byte_roundtrip(self):
        original = self.path.read_bytes()
        self.assertEqual(self.write()["diffs"], [])
        self.assertEqual(self.path.read_bytes(), original)

    def test_lossless_untouched_parts_and_cells(self):
        fixture(self.path, opaque=True)
        with zipfile.ZipFile(self.path) as z:
            before = {n: z.read(n) for n in z.namelist()}
        self.set("B8", 20000)
        with zipfile.ZipFile(self.path) as z:
            for name in before:
                if name not in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet3.xml"):
                    self.assertEqual(z.read(name), before[name], name)
            self.assertEqual(z.comment, b"Glass preservation fixture")
            root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
            rich = root.find(f".//{excel.q('c')}[@r='D12']")
            self.assertEqual(len(rich.findall(f"{excel.q('is')}/{excel.q('r')}")), 2)
            self.assertEqual(root.find(f".//{excel.q('row')}[@r='8']").get("ht"), "22")

    def test_cross_sheet_direct_transitive_edges_and_labels(self):
        graph = excel.FormulaGraph(self.model())
        direct = graph.precedents("'36-Month P&L'!C8")
        self.assertEqual(
            {(d["sheet"], d["cell"]) for d in direct},
            {("Assumptions", "B8"), ("36-Month P&L", "C7")},
        )
        transitive = graph.precedents("'36-Month P&L'!C8", True)
        price = next(
            d for d in transitive if d["sheet"] == "Assumptions" and d["cell"] == "B4"
        )
        self.assertEqual(price["label"], "Monthly price")
        dependents = graph.dependents("Assumptions!B4", True)
        self.assertIn(
            ("36-Month P&L", "C8"), {(d["sheet"], d["cell"]) for d in dependents}
        )
        self.assertEqual(graph.value("36-Month P&L", "C7"), 3474)

    def test_formula_functions_and_lazy_branches(self):
        cases = {
            "=1+2*3^2": 19,
            "=-2^2": 4,
            "=2^3^2": 64,
            "=50%*200": 100,
            '=IF(1<2,"yes",1/0)': "yes",
            "=IFERROR(1/0,42)": 42,
            "=IFERROR(#REF!,7)": 7,
            "=SUM(B4,B8)": 10100,
            "=AVERAGE(B4,B8)": 5050,
            "=MIN(B4,B8)": 100,
            "=MAX(B4,B8)": 10000,
            "=COUNT(B4:B8)": 3,
            "=COUNTA(A4:A8)": 3,
            "=ABS(-12)": 12,
            "=ROUND(2.675,2)": 2.68,
            "=ROUND(-2.5,0)": -3,
            "=SUMPRODUCT(B4:B8,B4:B8)": 100010000.001225,
            "=NPV(0.1,100,100)": 100 / 1.1 + 100 / 1.1**2,
            "=INDEX(B4:B8,3)": 0.035,
            "=INDEX('Revenue & Pipeline'!C6:D7,2,2)": 2400,
            '=MATCH("Monthly churn",A4:A8,0)': 3,
            '=INDEX(B4:B8,MATCH("Monthly churn",A4:A8,0))': 0.035,
            "=IF(1<>2,3,4)": 3,
            "=IF(2<=2,3,4)": 3,
            "=IF(2>=2,3,4)": 3,
            '=IF("FALSE",3,4)': 4,
            "=IFERROR(UNKNOWN(2),5)": 5,
        }
        for formula, expected in cases.items():
            with self.subTest(formula=formula):
                actual = self.evaluate(formula)
                if isinstance(expected, float):
                    self.assertAlmostEqual(actual, expected)
                else:
                    self.assertEqual(actual, expected)

    def test_errors_reject_atomically(self):
        for formula, error in (
            ("=1/0", "#DIV/0!"),
            ("=#REF!", "#REF!"),
            ("=Missing!A1", "#REF!"),
            ("=NOPE(1)", "#NAME?"),
            ('="text"*2', "#VALUE!"),
        ):
            with self.subTest(formula=formula):
                before = self.path.read_bytes()
                with self.assertRaises(excel.IntegrityError) as caught:
                    self.set("C4", formula=formula)
                self.assertIn(error, {d["error"] for d in caught.exception.diagnostics})
                self.assertEqual(self.path.read_bytes(), before)
                self.assertFalse(list(self.path.parent.glob(".glass-*")))

    def test_cycle_including_unused_if_branch_is_rejected(self):
        before = self.path.read_bytes()
        with self.assertRaises(excel.IntegrityError) as caught:
            self.write(
                {
                    "op": "set_cell",
                    "sheet": "Assumptions",
                    "cell": "E1",
                    "formula": "=F1",
                },
                {
                    "op": "set_cell",
                    "sheet": "Assumptions",
                    "cell": "F1",
                    "formula": "=IF(TRUE,1,E1)",
                },
            )
        self.assertIn("#CYCLE!", {d["error"] for d in caught.exception.diagnostics})
        self.assertEqual(self.path.read_bytes(), before)

    def test_recalculated_caches_and_exact_diffs(self):
        result = self.set("B4", 200)
        model = self.model()
        self.assertEqual(model.sheets["36-Month P&L"].cells["C8"].value, 16948)
        diff = next(
            d
            for d in result["diffs"]
            if d["sheet"] == "Assumptions" and d["cell"] == "B4"
        )
        self.assertEqual(
            diff,
            {
                "sheet": "Assumptions",
                "cell": "B4",
                "before_value": 100,
                "before_formula": None,
                "after_value": 200,
                "after_formula": None,
            },
        )
        self.assertEqual(result["patch_unit"]["kind"], "sheet_cells")
        self.assertIsNone(result["patch_unit"]["structure_snapshot_b64"])

    def test_formula_cache_string_and_boolean_types(self):
        self.set("C4", formula='=IF(B4>0,"profit","loss")')
        self.assertEqual(self.model().sheets["Assumptions"].cells["C4"].value, "profit")
        self.set("C5", formula="=B4>0")
        self.assertIs(self.model().sheets["Assumptions"].cells["C5"].value, True)

    def test_set_range_shape_and_merged_cell_rejections(self):
        self.write(
            {
                "op": "set_range",
                "sheet": "Assumptions",
                "range": "E4:F5",
                "values_2d": [[2, 3], ["=SUM(E4:F4)", "=E5*2"]],
            }
        )
        self.assertEqual(self.model().sheets["Assumptions"].cells["F5"].value, 10)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.write(
                {
                    "op": "set_range",
                    "sheet": "Assumptions",
                    "range": "E4:F5",
                    "values_2d": [[2]],
                }
            )
        with self.assertRaises(ValueError):
            self.set("B1", 2)
        self.assertEqual(before, self.path.read_bytes())

    def test_number_format_preserves_base_style(self):
        self.write(
            {
                "op": "set_cell",
                "sheet": "Assumptions",
                "cell": "B4",
                "number_format": "0.000%",
            }
        )
        self.assertEqual(
            self.model().sheets["Assumptions"].cells["B4"].number_format, "0.000%"
        )
        self.assertEqual(
            self.model().sheets["Assumptions"].cells["B8"].number_format, "$#,##0.00"
        )

    def test_add_rename_delete_sheet_and_quoted_references(self):
        result = self.write(
            {"op": "add_sheet", "sheet": "Owner's Plan"},
            {
                "op": "set_cell",
                "sheet": "Owner's Plan",
                "cell": "A1",
                "formula": "=Assumptions!B4",
            },
        )
        self.assertIsNotNone(result["patch_unit"]["structure_snapshot_b64"])
        self.write(
            {"op": "rename_sheet", "sheet": "Assumptions", "new_name": "Driver's case"}
        )
        model = self.model()
        self.assertEqual(
            model.sheets["Owner's Plan"].cells["A1"].formula, "='Driver''s case'!B4"
        )
        self.assertEqual(excel.FormulaGraph(model).value("36-Month P&L", "C8"), 13474)
        self.write({"op": "delete_sheet", "sheet": "Owner's Plan"})
        self.assertNotIn("Owner's Plan", self.model().sheets)
        before = self.path.read_bytes()
        with self.assertRaises(excel.IntegrityError):
            self.write({"op": "delete_sheet", "sheet": "Driver's case"})
        self.assertEqual(before, self.path.read_bytes())

    def test_insert_delete_rows_shift_absolute_cross_sheet_ranges(self):
        self.set("F1", formula="=SUM(B4:B8)")
        self.set("F2", formula='="B4:B8"')
        self.write(
            {"op": "insert_rows", "sheet": "Assumptions", "start": 4, "count": 2}
        )
        model = self.model()
        self.assertEqual(model.sheets["Assumptions"].cells["B6"].value, 100)
        self.assertEqual(
            model.sheets["Revenue & Pipeline"].cells["C7"].formula,
            "='Assumptions'!$B$6*C6",
        )
        self.assertEqual(
            model.sheets["Assumptions"].cells["F1"].formula, "=SUM(B6:B10)"
        )
        self.assertEqual(model.sheets["Assumptions"].cells["F2"].formula, '="B4:B8"')
        self.write(
            {"op": "delete_rows", "sheet": "Assumptions", "start": 4, "count": 2}
        )
        self.assertEqual(
            self.model().sheets["Assumptions"].cells["F1"].formula, "=SUM(B4:B8)"
        )
        before = self.path.read_bytes()
        with self.assertRaises(excel.IntegrityError):
            self.write(
                {"op": "delete_rows", "sheet": "Assumptions", "start": 4, "count": 1}
            )
        self.assertEqual(before, self.path.read_bytes())

    def test_range_shrinks_when_rows_deleted(self):
        self.set("F1", formula="=SUM(E4:E8)")
        self.write(
            {"op": "delete_rows", "sheet": "Assumptions", "start": 5, "count": 1}
        )
        self.assertEqual(
            self.model().sheets["Assumptions"].cells["F1"].formula, "=SUM(E4:E7)"
        )

    def test_unsupported_structural_features_refuse_without_corruption(self):
        fixture(self.path, opaque=True)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Structural edits"):
            self.write({"op": "insert_rows", "sheet": "Assumptions", "start": 2})
        self.assertEqual(original, self.path.read_bytes())

    def test_shared_formula_translation(self):
        with zipfile.ZipFile(self.path) as z:
            entries = {n: z.read(n) for n in z.namelist()}
        root = ET.fromstring(entries["xl/worksheets/sheet2.xml"])
        first = root.find(f".//{excel.q('c')}[@r='C7']/{excel.q('f')}")
        second = root.find(f".//{excel.q('c')}[@r='D7']/{excel.q('f')}")
        first.attrib.update({"t": "shared", "si": "0", "ref": "C7:D7"})
        second.attrib.update({"t": "shared", "si": "0"})
        second.text = None
        entries["xl/worksheets/sheet2.xml"] = ET.tostring(root)
        with zipfile.ZipFile(self.path, "w") as z:
            for n, b in entries.items():
                z.writestr(n, b)
        self.assertEqual(
            self.model().sheets["Revenue & Pipeline"].cells["D7"].formula,
            "='Assumptions'!$B$4*D6",
        )
        self.set("B4", 200)
        self.assertEqual(
            self.model().sheets["Revenue & Pipeline"].cells["D7"].value, 4800
        )

    def test_csv_tsv_unicode_quotes_and_formulas(self):
        for suffix, separator in ((".csv", ","), (".tsv", "\t")):
            path = Path(self.temp.name) / ("rows" + suffix)
            import csv

            with path.open("w", newline="") as f:
                writer = csv.writer(f, delimiter=separator)
                writer.writerows(
                    [["Label", "Amount"], ['quoted " value\nα', 3], ["Total", "=B2*2"]]
                )
            model = excel.load_workbook_model(path)
            self.assertEqual(excel.FormulaGraph(model).value("rows", "B3"), 6)
            excel.write_workbook_mutations(
                path, [{"op": "set_cell", "sheet": "rows", "cell": "B2", "value": 7}]
            )
            model = excel.load_workbook_model(path)
            self.assertEqual(
                model.sheets["rows"].cells["A2"].value, 'quoted " value\nα'
            )
            self.assertEqual(excel.FormulaGraph(model).value("rows", "B3"), 14)

    def test_stale_write_and_os_replace_failure_preserve_source(self):
        before = self.model()
        candidate = copy.deepcopy(before)
        excel._set_cell(candidate, {"sheet": "Assumptions", "cell": "B4", "value": 150})
        self.set("B4", 200)
        current = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            excel._commit_model(before, candidate)
        self.assertEqual(self.path.read_bytes(), current)
        with mock.patch.object(excel.os, "replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.set("B4", 300)
        self.assertEqual(self.path.read_bytes(), current)
        self.assertFalse(list(self.path.parent.glob(".glass-*")))

    def test_resource_limits_and_no_code_execution(self):
        for formula in (
            "=__import__('os').system('echo nope')",
            "=A1:XFD1048576",
            "=A0+1",
        ):
            self.assertIn(self.evaluate(formula), ("#NAME?", "#REF!", "#VALUE!"))
        with self.assertRaises(ValueError):
            excel.cells_in_range("A1:XFD1048576")

    def test_out_of_order_cell_undo_keeps_independent_edit_and_recalculates(self):
        studio = excel.ExcelGlassServer(self.path)
        one = studio.apply(
            {
                "ops": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "value": 200,
                    }
                ]
            }
        )
        studio.apply(
            {
                "ops": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B8",
                        "value": 20000,
                    }
                ]
            }
        )
        studio.undo(
            {
                "transaction_id": one["transaction_id"],
                "sheet": "Assumptions",
                "cell": "B4",
            }
        )
        model = self.model()
        self.assertEqual(model.sheets["Assumptions"].cells["B4"].value, 100)
        self.assertEqual(model.sheets["Assumptions"].cells["B8"].value, 20000)
        self.assertEqual(model.sheets["36-Month P&L"].cells["C8"].value, 23474)

    def test_undo_one_cell_from_multi_cell_transaction_and_conflicts(self):
        studio = excel.ExcelGlassServer(self.path)
        tx = studio.apply(
            {
                "ops": [
                    {
                        "op": "set_range",
                        "sheet": "Assumptions",
                        "range": "E4:F4",
                        "values_2d": [[2, 3]],
                    }
                ]
            }
        )
        studio.undo(
            {
                "transaction_id": tx["transaction_id"],
                "sheet": "Assumptions",
                "cell": "E4",
            }
        )
        self.assertNotIn("E4", self.model().sheets["Assumptions"].cells)
        self.assertEqual(self.model().sheets["Assumptions"].cells["F4"].value, 3)
        studio.apply(
            {
                "ops": [
                    {"op": "set_cell", "sheet": "Assumptions", "cell": "F4", "value": 5}
                ]
            }
        )
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Later workbook edits"):
            studio.undo(
                {
                    "transaction_id": tx["transaction_id"],
                    "sheet": "Assumptions",
                    "cell": "F4",
                }
            )
        self.assertEqual(before, self.path.read_bytes())


class ServerTests(FixtureCase):
    def request(self, server, route, body=None, headers=None):
        request = urllib.request.Request(
            server.url + route,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Content-Type": "application/json",
                "X-Glass-Token": server.token,
                **(headers or {}),
            },
        )
        try:
            response = urllib.request.urlopen(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            payload = response.read()
            return response.status, (
                json.loads(payload)
                if "application/json" in response.headers["Content-Type"]
                else payload.decode()
            )

    def post(self, server, action, body=None):
        code, result = self.request(server, "/api/" + action, body or {})
        self.assertEqual(code, 200, result)
        return result

    def test_sprite_assets_load_during_work_and_refuse_unknown_or_unsafe_paths(self):
        with excel.ExcelGlassServer(self.path) as server, server.lock:
            from glass_sprites import load_sprite_manifest

            for name in (
                asset["filename"] for asset in load_sprite_manifest()["assets"].values()
            ):
                with (
                    self.subTest(name=name),
                    urllib.request.urlopen(
                        server.url + "/assets/sprites/" + name, timeout=2
                    ) as response,
                ):
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers["Content-Type"], "image/png")
                    self.assertEqual(
                        response.headers.get_all("Cache-Control"),
                        ["public, max-age=3600"],
                    )
                    self.assertTrue(response.read().startswith(b"\x89PNG\r\n\x1a\n"))
            for name in (
                "../glass.py",
                "%2e%2e%2fglass.py",
                "..%5cglass.py",
                "%00.png",
                "unknown.png",
                "sprites.json",
            ):
                with (
                    self.subTest(name=name),
                    self.assertRaises(urllib.error.HTTPError) as caught,
                ):
                    urllib.request.urlopen(
                        server.url + "/assets/sprites/" + name, timeout=2
                    )
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()

    def test_progress_template_uses_single_checklist_and_pixel_arena(self):
        html = MODULE.with_name("excel_glass_ui.html").read_text()
        self.assertNotIn("Apply Edit →", html)
        self.assertNotIn("turn.suggested_edit", html)
        self.assertIn("Inspecting selection", html)
        self.assertIn("Analyzing request", html)
        self.assertNotIn("Saving answer or checkpoint", html)
        self.assertNotIn("progressTitle", html)
        self.assertNotIn("progress-heading", html)
        self.assertNotIn("progressElapsed", html)
        self.assertIn(".step-elapsed", html)
        self.assertIn("font-variant-numeric:tabular-nums", html)
        self.assertIn("thought:''", html)
        self.assertIn("min-height:0", html)
        self.assertIn('aria-live="polite" hidden', html)
        self.assertIn("prefers-reduced-motion:reduce", html)
        self.assertIn("image-rendering:pixelated", html)
        for name in ("arena-bg", "prism-hero", "prism-slash", "boss-golem"):
            self.assertIn(f"/assets/sprites/{name}.png", html)
        template = html.split('<template id="progressTemplate">')[1].split(
            "</template>"
        )[0]
        self.assertNotIn("<svg", template)
        self.assertLess(
            template.index('id="bossEncounter"'), template.index('id="progressSteps"')
        )

    def test_interact_streams_all_process_scenes_and_dynamic_checklists(self):
        from glass_core import GlassModelRouter
        from glass_session import PROCESS_CATALOG, steps_for_process

        with excel.ExcelGlassServer(self.path) as server:
            for index, (process, scene) in enumerate(PROCESS_CATALOG.items()):
                snapshots = []

                def generate(*args, on_progress, **kwargs):
                    snapshots.append(self.request(server, "/api/progress")[1])
                    on_progress({"phase": "think", "action": scene["action"]})
                    on_progress({"phase": "think", "process": process, "thought": ""})
                    with server.progress_lock:
                        server._progress["started_monotonic"] -= 12
                    snapshots.append(self.request(server, "/api/progress")[1])
                    return {
                        "action": scene["action"],
                        "process": process,
                        "thought": "",
                        "mechanics": "",
                        "answer": "Price is an input.",
                        "citations": ["Assumptions!B4"],
                        "summary": "Updated price",
                        "edits": [
                            {
                                "op": "set_cell",
                                "sheet": "Assumptions",
                                "cell": "B4",
                                "value": 200 + index,
                            }
                        ],
                    }

                with (
                    self.subTest(process=process),
                    mock.patch.object(
                        GlassModelRouter, "plan_or_answer", side_effect=generate
                    ),
                ):
                    result = self.post(
                        server,
                        "interact",
                        {
                            "prompt": "Work with this selection",
                            "sheet": "Assumptions",
                            "range": "B4",
                            "progress_id": process,
                        },
                    )
                    neutral, live = snapshots
                    self.assertIsNone(neutral["process"])
                    self.assertEqual(
                        [s["label"] for s in neutral["steps"]],
                        ["Inspecting selection", "Analyzing request"],
                    )
                    self.assertEqual(neutral["thought"], "")
                    self.assertEqual(live["request_id"], process)
                    self.assertEqual(live["process"], process)
                    self.assertEqual(live["scene_family"], scene["family"])
                    self.assertEqual(live["scene_completion"], scene["completion"])
                    self.assertEqual(live["gauge_mode"], scene["gauge_mode"])
                    self.assertTrue(live["active"] and live["boss_mode"])
                    for field in ("backdrop", "actor", "mote", "prop"):
                        self.assertEqual(live[field + "_asset"], scene[field])
                    expected = steps_for_process(
                        process,
                        target_kind="excel",
                        model_title=server.glass.router.model.title(),
                        localized=True,
                    )
                    self.assertEqual(
                        [{k: s[k] for k in ("id", "label")} for s in live["steps"]],
                        expected,
                    )
                    self.assertEqual(
                        len(expected), 3 if scene["action"] == "answer" else 4
                    )
                    if scene["action"] == "answer":
                        self.assertNotIn("Saving checkpoint", str(live["steps"]))
                    finished = result["progress"]
                    self.assertEqual(finished["process"], process)
                    self.assertEqual(
                        finished["boss_hp"], 1 if scene["gauge_mode"] == "fill" else 0
                    )
                    self.assertEqual(finished["thought"], "")
                    self.assertTrue(
                        all(s["state"] == "done" for s in finished["steps"])
                    )

    def test_custom_ask_progress_is_inquiry_without_generic_thoughts(self):
        snapshots = []

        def answer(*args, **kwargs):
            snapshots.append(server.progress())
            return {"mechanics": "", "answer": "An input.", "citations": []}

        with excel.ExcelGlassServer(self.path, ask_handler=answer) as server:
            original_update = server._update_progress

            def capture(event):
                original_update(event)
                snapshots.append(server.progress())

            with mock.patch.object(server, "_update_progress", side_effect=capture):
                result = self.post(
                    server,
                    "ask",
                    {
                        "question": "Explain price",
                        "sheet": "Assumptions",
                        "range": "B4",
                    },
                )
            snapshots.append(result["progress"])
            for snapshot in snapshots:
                self.assertEqual(snapshot["thought"], "")
                self.assertEqual(snapshot["process"], "explain")
                self.assertEqual(len(snapshot["steps"]), 3)
                self.assertEqual(snapshot["gauge_mode"], "fill")

    def test_reading_history_rotates_on_identical_server_turns(self):
        from glass_session import READING_CATALOG

        server = excel.ExcelGlassServer(self.path)
        self.addCleanup(server.close)
        recent = []
        for _ in range(6):
            with server._progress_turn("Inspect", {}):
                snapshot = server.progress()
                key = snapshot["reading_scene"]
                self.assertIn(key, READING_CATALOG)
                self.assertNotIn(key, recent[-4:])
                recent.append(key)
                self.assertFalse(snapshot["boss_mode"])
                started = server._progress["started_monotonic"]
                with mock.patch.object(
                    excel.time, "monotonic", return_value=started + 3
                ):
                    self.assertTrue(server.progress()["boss_mode"])
                server._update_progress({"process": "lineage", "phase": "think"})
                self.assertIsNone(server.progress()["reading_scene"])
                self.assertTrue(server.progress()["boss_mode"])
            self.assertFalse(server.progress()["active"])
            self.assertTrue(server.progress()["boss_mode"])
        self.assertEqual(len(server._recent_readings), 4)

    def test_progress_rejects_unknown_and_inconsistent_process_events(self):
        server = excel.ExcelGlassServer(self.path)
        anchor = server.glass.anchor("Assumptions!B4")
        for event in (
            {"process": "unknown"},
            {"action": "unknown"},
            {"action": "answer", "process": "fix_formula"},
        ):
            with self.subTest(event=event), self.assertRaises(ValueError):
                with server._progress_turn("Explain price", anchor) as update:
                    update(event)
            self.assertTrue(server.progress()["failed"])
            self.assertIsNone(server._progress)

    def test_progress_is_live_during_each_model_route_and_clears_on_failure(self):
        from glass_core import GlassModelRouter

        answer = {
            "mechanics": "",
            "answer": "Price is an input.",
            "citations": [],
            "thought": "Checking price",
            "action": "answer",
            "summary": "",
            "edits": [],
            "suggested_edit": None,
        }
        plan = {
            "summary": "Raised price",
            "edits": [
                {"op": "set_cell", "sheet": "Assumptions", "cell": "B4", "value": 200}
            ],
        }
        for route, method, payload, result in [
            ("interact", "plan_or_answer", {"prompt": "Explain price"}, answer),
            ("ask", "ask_socratic", {"question": "Explain price"}, answer),
            (
                "apply",
                "plan_structured_edit",
                {"instruction": "Set price to 200"},
                plan,
            ),
        ]:
            with self.subTest(route=route), excel.ExcelGlassServer(self.path) as server:
                idle = self.request(server, "/api/progress")[1]
                self.assertFalse(idle["active"])
                self.assertFalse(idle["boss_mode"])
                self.assertEqual(idle["steps"], [])
                for failed in (False, True):
                    entered, release = threading.Event(), threading.Event()

                    def generate(*args, on_progress, **kwargs):
                        on_progress(
                            {
                                "phase": "thinking",
                                "action": "edit" if route == "apply" else "answer",
                                "process": (
                                    "fix_formula" if route == "apply" else "lineage"
                                ),
                                "thought": "Checking  price\nagainst the formula",
                            }
                        )
                        entered.set()
                        if not release.wait(10):
                            raise AssertionError(
                                "Test did not release the model fixture"
                            )
                        if failed:
                            raise ValueError("Model fixture refused")
                        return result

                    with (
                        mock.patch.object(
                            GlassModelRouter, method, side_effect=generate
                        ),
                        ThreadPoolExecutor(max_workers=1) as pool,
                    ):
                        future = pool.submit(
                            self.request,
                            server,
                            "/api/" + route,
                            {
                                **payload,
                                "sheet": "Assumptions",
                                "range": "B4",
                                "effort": "auto",
                                "progress_id": "test-turn",
                            },
                        )
                        try:
                            self.assertTrue(entered.wait(5))
                            # GET must finish while POST still holds the workbook lock.
                            with urllib.request.urlopen(
                                server.url + "/api/progress", timeout=2
                            ) as response:
                                live = json.load(response)
                                self.assertEqual(
                                    response.headers["Cache-Control"], "no-store"
                                )
                            self.assertTrue(live["active"])
                            self.assertEqual(live["request_id"], "test-turn")
                            self.assertEqual(
                                live["thought"], "Checking price against the formula"
                            )
                            self.assertEqual(
                                [s["state"] for s in live["steps"]],
                                ["done", "active"]
                                + ["pending"] * (2 if route == "apply" else 1),
                            )
                            self.assertFalse(live["boss_mode"])
                            self.assertFalse(future.done())
                            with server.progress_lock:
                                server._progress["started_monotonic"] -= 12
                            boss = self.request(server, "/api/progress")[1]
                            self.assertGreaterEqual(boss["elapsed_ms"], 12000)
                            self.assertTrue(boss["boss_mode"])
                            self.assertEqual(
                                boss["boss_name"],
                                (
                                    "Formula Lich"
                                    if route == "apply"
                                    else "The Crystal Still"
                                ),
                            )
                            if route == "apply":
                                self.assertLess(boss["boss_hp"], live["boss_hp"])
                            else:
                                self.assertGreater(boss["boss_hp"], live["boss_hp"])
                        finally:
                            release.set()
                        code, response = future.result(timeout=5)
                    self.assertEqual(code, 400 if failed else 200, response)
                    finished = self.request(server, "/api/progress")[1]
                    self.assertFalse(finished["active"])
                    self.assertEqual(finished["failed"], failed)
                    self.assertIsNone(server._progress)
                    self.assertEqual(finished, self.request(server, "/api/progress")[1])
                    if failed:
                        self.assertEqual(
                            [s["state"] for s in finished["steps"]],
                            ["done", "failed"]
                            + ["pending"] * (2 if route == "apply" else 1),
                        )
                    else:
                        self.assertEqual(response["progress"], finished)
                        self.assertTrue(
                            all(s["state"] == "done" for s in finished["steps"])
                        )
                        self.assertEqual(
                            finished["boss_hp"], 0 if route == "apply" else 1
                        )
                    self.assertEqual(
                        server.workbook()["model_controls"]["effort"], "auto"
                    )

    def test_progress_direct_edits_auto_effort_and_origin_guard(self):
        with excel.ExcelGlassServer(self.path) as server:
            for effort in ("max", "auto"):
                result = self.post(
                    server,
                    "apply",
                    {
                        "ops": [
                            {
                                "op": "set_cell",
                                "sheet": "Assumptions",
                                "cell": "B4",
                                "value": 201 if effort == "max" else 202,
                            }
                        ],
                        "effort": effort,
                    },
                )
                self.assertFalse(result["progress"]["active"])
                self.assertFalse(result["progress"]["failed"])
                self.assertFalse(result["progress"]["boss_mode"])
                self.assertEqual(server.workbook()["model_controls"]["effort"], effort)
                self.assertTrue(server.workbook()["model_controls"]["effort_explicit"])
            self.assertEqual(
                self.request(
                    server,
                    "/api/progress",
                    headers={"Origin": "https://example.invalid"},
                )[0],
                403,
            )
            self.assertEqual(
                self.request(
                    server, "/api/progress", headers={"Host": "example.invalid"}
                )[0],
                403,
            )
            self.assertEqual(self.request(server, "/api/progress", {})[0], 404)

    def test_headless_live_progress_checklist_boss_and_failure(self):
        from glass_core import GlassModelRouter
        from glass_web_app import BrowseDaemonClient
        import uuid

        client = BrowseDaemonClient("glass-progress-test-" + uuid.uuid4().hex[:12])
        self.addCleanup(
            lambda: client.request({"action": "close"}) if client.ping() else None
        )
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        fail = False

        def generate(*args, on_progress, **kwargs):
            on_progress(
                {
                    "phase": "thinking",
                    "action": "answer",
                    "process": "lineage",
                    "thought": "Checking <img src=x> against the formula",
                }
            )
            entered.set()
            if not release.wait(20):
                raise AssertionError("Test did not release the model fixture")
            if fail:
                raise ValueError("Model fixture refused")
            return {
                "action": "answer",
                "thought": "Checked price",
                "mechanics": "",
                "answer": "Price is an input.",
                "citations": [],
                "summary": "",
                "edits": [],
                "suggested_edit": None,
            }

        with (
            excel.ExcelGlassServer(self.path) as server,
            mock.patch.object(GlassModelRouter, "plan_or_answer", side_effect=generate),
        ):
            client.ensure_started(headed=False, cdp_port=None)

            def evaluate(script):
                return client.request({"action": "evaluate", "script": script})[
                    "result"
                ]

            def wait(expression):
                evaluate(
                    "new Promise((resolve,reject)=>{const observer=new MutationObserver(check);const timeout=setTimeout(()=>{observer.disconnect();reject(new Error('DOM condition timed out'));},10000);function check(){if("
                    + expression
                    + "){observer.disconnect();clearTimeout(timeout);resolve(true);}}observer.observe(document.body,{subtree:true,childList:true,attributes:true,characterData:true});check();})"
                )

            client.request({"action": "viewport", "width": 1280, "height": 900})
            client.request(
                {"action": "navigate", "url": server.url, "waitUntil": "load"}
            )
            self.assertTrue(evaluate("window.__GLASS_READY__"))
            self.assertTrue(
                evaluate("progressCard.hidden && $('bossEncounter').hidden")
            )
            self.assertEqual(
                evaluate("Array.from($('effort').options,o=>o.text)"),
                ["Auto", "Low", "Med", "High", "XHigh", "Max"],
            )
            # Exercise renderer states directly, then run real turn/poll lifecycles below.
            for boss, key in (
                ("Line-Wrap Hydra", "hydra"),
                ("Slop Wyrm", "wyrm"),
                ("Formula Lich", "lich"),
                ("Drift Specter", "specter"),
                ("Layout Golem", "golem"),
                ("Unknown foe", "golem"),
            ):
                snapshot = {
                    "active": True,
                    "elapsed_ms": 12300,
                    "boss_mode": True,
                    "boss_name": boss,
                    "boss_hp": 1,
                    "thought": "Preparing response",
                    "steps": [{"label": "Preparing response", "state": "active"}],
                }
                evaluate("renderProgress(" + json.dumps(snapshot) + ");true")
                self.assertTrue(evaluate("$('progressThought').hidden"))
                self.assertIn(
                    f"/assets/sprites/boss-{key}.png",
                    evaluate("getComputedStyle($('bossFoe')).backgroundImage"),
                )
                snapshot["boss_hp"] = 0.5
                self.assertEqual(
                    evaluate(
                        "renderProgress(" + json.dumps(snapshot) + ");"
                        "[$('bossEncounter').classList.contains('hit'),"
                        "getComputedStyle($('bossFoe')).backgroundPosition]"
                    ),
                    [True, "100% 0px"],
                )
            self.assertTrue(
                evaluate(
                    "Promise.all(Array.from(progressCard.querySelectorAll('.boss-arena,.prism-hero-sprite,.prism-slash-sprite,.boss-foe-sprite'),el=>new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image.naturalWidth>0);image.onerror=()=>reject(new Error('Sprite failed to load'));image.src=getComputedStyle(el).backgroundImage.slice(5,-2);}))).then(loaded=>loaded.every(Boolean))"
                )
            )
            from glass_session import PROCESS_CATALOG

            for process, scene in PROCESS_CATALOG.items():
                with self.subTest(scene=process):
                    fill = scene["gauge_mode"] == "fill"
                    snapshot.update(
                        active=True,
                        failed=False,
                        boss_name=scene["title"],
                        process=process,
                        scene_family=scene["family"],
                        scene_completion=scene["completion"],
                        gauge_mode=scene["gauge_mode"],
                        boss_hp=0 if fill else 1,
                        **{
                            field + "_asset": scene[field]
                            for field in ("backdrop", "actor", "mote", "prop")
                        },
                    )
                    evaluate("renderProgress(" + json.dumps(snapshot) + ");true")
                    self.assertFalse(
                        evaluate("$('bossEncounter').classList.contains('complete')")
                    )
                    self.assertEqual(
                        evaluate("$('bossHp').style.width"), "0%" if fill else "100%"
                    )
                    for element, field in (
                        ("bossEncounter", "backdrop"),
                        ("sceneActor", "actor"),
                        ("sceneMote", "mote"),
                        ("bossFoe", "prop"),
                    ):
                        self.assertIn(
                            "/assets/sprites/" + scene[field] + ".png",
                            evaluate(
                                "getComputedStyle($("
                                + json.dumps(element)
                                + ")).backgroundImage"
                            ),
                        )
                    self.assertTrue(
                        evaluate(
                            "Promise.all(['bossEncounter','sceneActor','sceneMote','bossFoe'].map(id=>new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image.naturalWidth>0);image.onerror=()=>reject(new Error('Sprite failed: '+id));image.src=getComputedStyle($(id)).backgroundImage.slice(5,-2);}))).then(loaded=>loaded.every(Boolean))"
                        )
                    )
                    snapshot["boss_hp"] = 0.5
                    self.assertEqual(
                        evaluate(
                            "renderProgress("
                            + json.dumps(snapshot)
                            + ");$('bossEncounter').classList.contains('hit')"
                        ),
                        not fill,
                    )
                    snapshot.update(active=False, failed=True)
                    evaluate("renderProgress(" + json.dumps(snapshot) + ");true")
                    self.assertFalse(
                        evaluate("$('bossEncounter').classList.contains('complete')")
                    )
                    self.assertIn("Stopped", evaluate("$('bossName').textContent"))
                    snapshot.update(failed=False, boss_hp=1 if fill else 0)
                    evaluate("renderProgress(" + json.dumps(snapshot) + ");true")
                    self.assertEqual(
                        evaluate("$('bossName').textContent"), scene["completion"]
                    )
                    self.assertEqual(
                        evaluate("$('bossHp').style.width"), "100%" if fill else "0%"
                    )
                    self.assertEqual(
                        evaluate("$('bossEncounter').classList.contains('victory')"),
                        not fill,
                    )
                    if fill:
                        for motion in ("no-preference", "reduce"):
                            client.request(
                                {"action": "emulatemedia", "reducedMotion": motion}
                            )
                            self.assertEqual(
                                evaluate("getComputedStyle($('bossFoe')).opacity"), "1"
                            )
                            self.assertEqual(
                                evaluate(
                                    "getComputedStyle($('bossFoe')).animationName"
                                ),
                                "none",
                            )
                            self.assertEqual(
                                evaluate("getComputedStyle($('sceneActor')).opacity"),
                                "1",
                            )
                        client.request(
                            {"action": "emulatemedia", "reducedMotion": "no-preference"}
                        )
                    else:
                        self.assertEqual(
                            evaluate("getComputedStyle($('bossFoe')).animationName"),
                            "boss-defeat",
                        )
            client.request({"action": "emulatemedia", "reducedMotion": "reduce"})
            self.assertTrue(
                evaluate(
                    "Array.from(progressCard.querySelectorAll('*'),el=>getComputedStyle(el).animationName).every(name=>name==='none')"
                )
            )
            self.assertEqual(
                evaluate(
                    "getComputedStyle(document.querySelector('.prism-slash-sprite')).display"
                ),
                "none",
            )
            client.request({"action": "emulatemedia", "reducedMotion": "no-preference"})
            for long_wait, fail in [(False, False), (True, False), (True, True)]:
                with self.subTest(long_wait=long_wait, failed=fail):
                    entered.clear()
                    release.clear()
                    try:
                        self.assertEqual(
                            evaluate(
                                "$('question').value='Explain the price';$('askForm').requestSubmit();[progressCard.hidden,$('progressSteps').children.length,$('bossEncounter').hidden,$('progressThought').hidden]"
                            ),
                            [False, 2, True, True],
                        )
                        self.assertTrue(entered.wait(5))
                        wait("$('progressThought').textContent.includes('<img src=x>')")
                        self.assertEqual(
                            evaluate(
                                "$('progressThought').querySelectorAll('img').length"
                            ),
                            0,
                        )
                        self.assertEqual(
                            evaluate(
                                "Array.from($('progressSteps').children,s=>s.dataset.state)"
                            ),
                            ["done", "active", "pending"],
                        )
                        self.assertTrue(
                            evaluate(
                                "document.querySelectorAll('.step-elapsed').length===1 && !!document.querySelector('#progressSteps li[data-state=active] > .step-elapsed')"
                            )
                        )
                        self.assertTrue(evaluate("!$('progressThought').hidden"))
                        self.assertEqual(
                            evaluate(
                                "getComputedStyle(document.querySelector('[data-state=active] .step-mark')).animationName"
                            ),
                            "progress-spin",
                        )
                        self.assertTrue(evaluate("$('bossEncounter').hidden"))
                        if long_wait:
                            with server.progress_lock:
                                server._progress["started_monotonic"] -= 12
                            wait("!$('bossEncounter').hidden")
                            self.assertEqual(
                                evaluate("$('bossName').textContent"),
                                "The Crystal Still",
                            )
                            self.assertEqual(
                                evaluate(
                                    "$('bossEncounter').getBoundingClientRect().height"
                                ),
                                68,
                            )
                            self.assertGreaterEqual(
                                float(
                                    evaluate(
                                        "document.querySelector('.step-elapsed').textContent.slice(0,-1)"
                                    )
                                ),
                                12,
                            )
                            self.assertLess(
                                evaluate(
                                    "Number($('bossHp').parentElement.getAttribute('aria-valuenow'))"
                                ),
                                100,
                            )
                            self.assertIn(
                                "/assets/sprites/prop-discovery.png",
                                evaluate(
                                    "getComputedStyle($('bossFoe')).backgroundImage"
                                ),
                            )
                            self.assertEqual(
                                evaluate(
                                    "getComputedStyle($('bossEncounter')).imageRendering"
                                ),
                                "pixelated",
                            )
                        self.assertFalse(
                            evaluate("$('bossEncounter').classList.contains('victory')")
                        )
                        screenshot_dir = os.environ.get("GLASS_EXCEL_SCREENSHOT_DIR")
                        if screenshot_dir and not fail:
                            destination = Path(screenshot_dir).resolve()
                            destination.mkdir(parents=True, exist_ok=True)
                            client.request(
                                {
                                    "action": "screenshot",
                                    "path": str(
                                        destination
                                        / (
                                            "progress-boss.png"
                                            if long_wait
                                            else "progress-fast.png"
                                        )
                                    ),
                                }
                            )
                        if long_wait and not fail:
                            client.request(
                                {"action": "viewport", "width": 375, "height": 812}
                            )
                            self.assertTrue(
                                evaluate(
                                    "progressCard.getBoundingClientRect().width <= $('chat').clientWidth"
                                )
                            )
                            self.assertTrue(
                                evaluate(
                                    "$('bossEncounter').scrollWidth <= $('bossEncounter').clientWidth"
                                )
                            )
                            if screenshot_dir:
                                client.request(
                                    {
                                        "action": "screenshot",
                                        "path": str(
                                            destination / "progress-mobile.png"
                                        ),
                                    }
                                )
                            client.request(
                                {"action": "viewport", "width": 1280, "height": 900}
                            )
                    finally:
                        release.set()
                    wait("!state.busy")
                    self.assertTrue(evaluate("progressTurn===null"))
                    self.assertEqual(
                        evaluate("$('bossEncounter').classList.contains('complete')"),
                        long_wait and not fail,
                    )
                    self.assertEqual(
                        evaluate("progressCard.classList.contains('failed')"), fail
                    )
                    self.assertTrue(
                        evaluate(
                            "document.querySelectorAll('.step-elapsed').length===1 && !!$('progressSteps').lastElementChild.querySelector('.step-elapsed')"
                        )
                    )
                    if long_wait and not fail:
                        self.assertEqual(
                            evaluate("$('bossName').textContent"), "PROVEN!"
                        )
                        self.assertEqual(
                            evaluate(
                                "getComputedStyle(document.querySelector('.prism-hero-sprite')).backgroundPosition"
                            ),
                            "100% 0px",
                        )
                        self.assertEqual(
                            evaluate(
                                "getComputedStyle(document.querySelector('.prism-slash-sprite')).display"
                            ),
                            "none",
                        )
                    if fail:
                        self.assertEqual(
                            evaluate("$('status').textContent"), "Model fixture refused"
                        )
                    wait("progressCard.hidden")
                    self.assertEqual(
                        evaluate("document.querySelectorAll('.progress-card').length"),
                        1,
                    )

    def test_interact_routes_through_session_and_retains_turns_and_receipts(self):
        from glass_core import GlassModelRouter

        answer = {
            "mechanics": "",
            "answer": "Price comes from Assumptions!B4.",
            "citations": ["Assumptions!B4"],
            "thought": "Checking price.",
            "action": "answer",
            "summary": "",
            "edits": [],
            "suggested_edit": "Set price to 200",
        }
        plan = {
            "action": "edit",
            "thought": "Updating price.",
            "mechanics": "",
            "answer": "",
            "citations": [],
            "suggested_edit": None,
            "summary": "Raised price",
            "edits": [
                {"op": "set_cell", "sheet": "Assumptions", "cell": "B4", "value": 200}
            ],
        }
        with (
            excel.ExcelGlassServer(self.path) as server,
            mock.patch.object(
                GlassModelRouter,
                "plan_or_answer",
                side_effect=[answer, answer, answer, plan],
            ) as planned,
        ):
            before = self.path.read_bytes()
            result = self.post(
                server,
                "interact",
                {
                    "prompt": "Why does price change?",
                    "sheet": "Assumptions",
                    "range": "B4",
                    "harness": "agy",
                    "model": "carbon",
                    "effort": "low",
                },
            )
            self.assertEqual(result["intent"], "ask")
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(
                planned.call_args.kwargs["context"]["selection"]["range"], "B4"
            )
            self.assertEqual(server.glass.router.model, "carbon")
            thread_id = result["thread"]["thread_id"]
            self.assertEqual(
                result["blade_state"]["chat_items"][0]["turns"][0].get(
                    "contradictions", []
                ),
                [],
            )
            reply = self.post(
                server,
                "interact",
                {"prompt": "What supports it?", "thread_id": thread_id},
            )
            self.assertEqual(len(reply["blade_state"]["chat_items"]), 2)
            self.assertEqual(len(planned.call_args.kwargs["context"]["history"]), 1)
            whole = self.post(
                server,
                "interact",
                {"prompt": "Compare the sheets", "scope": "workbook"},
            )
            self.assertEqual(
                planned.call_args.kwargs["context"]["selection"]["scope"], "workbook"
            )
            self.assertEqual(len(planned.call_args.kwargs["context"]["workbook"]), 3)
            self.assertEqual(whole["intent"], "ask")
            changed = self.post(
                server,
                "interact",
                {"prompt": "Set price to 200", "sheet": "Assumptions", "range": "B4"},
            )
            self.assertEqual(changed["intent"], "apply")
            self.assertEqual(planned.call_count, 4)
            self.assertEqual(
                planned.call_args.kwargs["context"]["selection"]["range"], "B4"
            )
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 200)
            blade = changed["blade_state"]
            self.assertEqual(blade["active_edit_count"], 1)
            self.assertEqual(blade["chat_items"][-1]["kind"], "edit_receipt")
            self.assertTrue(blade["chat_items"][-1]["can_undo"])
            self.assertEqual(blade["transactions"][0]["diffs"][0]["cell"], "B4")
            self.assertTrue(blade["integrity"]["ok"])
            self.post(
                server, "undo", {"transaction_id": changed["transaction"]["tx_id"]}
            )
            self.assertFalse(server.workbook()["chat_items"][-1]["can_undo"])
            self.assertEqual(server.workbook()["active_edit_count"], 0)

    def test_versions_new_chat_and_non_destructive_restore(self):
        original = self.path.read_bytes()
        with excel.ExcelGlassServer(self.path) as server:

            def edit(value):
                return self.post(
                    server,
                    "apply",
                    {
                        "ops": [
                            {
                                "op": "set_cell",
                                "sheet": "Assumptions",
                                "cell": "B4",
                                "value": value,
                            }
                        ]
                    },
                )

            server.glass.store.create_thread(
                server.glass.anchor("Assumptions!B4"), "Why?", "Input"
            )
            edit(200)
            first_bytes = self.path.read_bytes()
            first = self.post(server, "save_checkpoint", {"label": "Budget"})[
                "checkpoint"
            ]
            edit(300)
            second_bytes = self.path.read_bytes()
            second = self.post(server, "save_checkpoint", {"label": "Forecast"})[
                "checkpoint"
            ]
            cleared = self.post(server, "new_chat")["blade_state"]
            self.assertEqual(cleared["threads"], [])
            self.assertEqual(cleared["chat_items"], [])
            self.assertEqual(cleared["active_edit_count"], 2)
            self.assertEqual(len(cleared["checkpoints"]), 2)
            self.assertTrue(cleared["original"]["available"])
            self.assertEqual(self.path.read_bytes(), second_bytes)
            for target, expected, count in [
                (first["checkpoint_id"], first_bytes, 1),
                ("original", original, 0),
                (second["checkpoint_id"], second_bytes, 2),
            ]:
                restored = self.post(server, "revert_to", {"target_id": target})[
                    "blade_state"
                ]
                self.assertEqual(self.path.read_bytes(), expected)
                self.assertEqual(restored["active_edit_count"], count)
                self.assertEqual(len(restored["checkpoints"]), 2)
                self.assertTrue(restored["integrity"]["ok"])
                self.assertEqual(restored["chat_items"], [])
            code, result = self.request(
                server, "/api/revert_to", {"target_id": "missing"}
            )
            self.assertEqual(code, 400, result)
            self.assertEqual(self.path.read_bytes(), second_bytes)

    def test_export_download_and_explicit_copy_preserve_all_snapshots(self):
        from glass_core import _doc_id

        original = self.path.read_bytes()
        with excel.ExcelGlassServer(self.path) as server:
            self.post(
                server,
                "apply",
                {
                    "ops": [
                        {
                            "op": "set_cell",
                            "sheet": "Assumptions",
                            "cell": "B4",
                            "value": 200,
                        }
                    ]
                },
            )
            changed = self.path.read_bytes()
            checkpoint = self.post(server, "save_checkpoint", {"label": "Saved"})[
                "checkpoint"
            ]
            journal = server.glass.store.path.read_bytes()
            for source, expected in [
                ("current", changed),
                ("original", original),
                (checkpoint["checkpoint_id"], changed),
            ]:
                for post in (False, True):
                    route = "/api/export_download" + (
                        "" if post else "?source_id=" + source
                    )
                    request = urllib.request.Request(
                        server.url + route,
                        data=(
                            json.dumps({"source_id": source}).encode() if post else None
                        ),
                        headers={
                            "Content-Type": "application/json",
                            "X-Glass-Token": server.token,
                        },
                    )
                    with urllib.request.urlopen(request, timeout=30) as response:
                        self.assertEqual(response.status, 200)
                        self.assertIn(
                            'attachment; filename="financial-copy.xlsx"',
                            response.headers["Content-Disposition"],
                        )
                        self.assertEqual(
                            response.headers["Content-Type"],
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                        payload = response.read()
                    self.assertEqual(payload, expected)
                    downloaded = Path(self.temp.name) / "download.xlsx"
                    downloaded.write_bytes(payload)
                    self.assertTrue(excel.verify_workbook_integrity(downloaded)["ok"])
                    self.assertIsNone(_doc_id(downloaded))
                exported = Path(self.temp.name) / (source + ".xlsx")
                self.post(
                    server, "export", {"source_id": source, "path": str(exported)}
                )
                self.assertEqual(exported.read_bytes(), expected)
                self.assertIsNone(_doc_id(exported))
            self.assertEqual(self.path.read_bytes(), changed)
            self.assertEqual(server.glass.store.path.read_bytes(), journal)
            self.assertFalse(list(self.path.parent.glob(".glass-download-*")))
            self.assertEqual(
                self.request(server, "/api/export", {"path": str(self.path)})[0], 400
            )
            self.assertEqual(
                self.request(server, "/api/export_download?source_id=missing")[0], 400
            )

    def test_csv_export_is_a_clean_standalone_download(self):
        path = Path(self.temp.name) / "forecast.csv"
        path.write_text("Item,Value\nCost,10\nTotal,=B2*2\n")
        with excel.ExcelGlassServer(path) as server:
            with urllib.request.urlopen(
                server.url + "/api/export_download"
            ) as response:
                self.assertIn(
                    'filename="forecast-copy.csv"',
                    response.headers["Content-Disposition"],
                )
                self.assertEqual(response.read(), path.read_bytes())
                self.assertEqual(response.headers.get_content_type(), "text/csv")

    def test_headless_companion_controls_and_keyboard_workflow(self):
        from glass_core import GlassModelRouter
        from glass_web_app import BrowseDaemonClient
        import uuid

        client = BrowseDaemonClient("glass-excel-test-" + uuid.uuid4().hex[:12])
        self.addCleanup(
            lambda: client.request({"action": "close"}) if client.ping() else None
        )
        answer = {
            "mechanics": "Assumptions!B4 supplies the unit price. <b>Literal evidence</b>",
            "answer": "Price is an input. Compare the forecast.",
            "citations": ["Assumptions!B4"],
            "thought": "Checking price.",
            "action": "answer",
            "summary": "",
            "edits": [],
            "suggested_edit": "Set price to 300",
        }
        plan = {
            "summary": "Raised price",
            "edits": [
                {"op": "set_cell", "sheet": "Assumptions", "cell": "B4", "value": 300}
            ],
        }
        with (
            excel.ExcelGlassServer(self.path) as server,
            mock.patch.object(GlassModelRouter, "plan_or_answer", return_value=answer),
            mock.patch.object(
                GlassModelRouter, "plan_structured_edit", return_value=plan
            ),
        ):
            client.ensure_started(headed=False, cdp_port=None)

            def act(action, **args):
                return client.request({"action": action, **args})

            def evaluate(script):
                return act("evaluate", script=script)["result"]

            def assert_over_white_contrast(selector, minimum, pseudo=None):
                ratio = evaluate(
                    """(() => {
                  const node = document.querySelector("""
                    + json.dumps(selector)
                    + """);
                  const rgba = value => {
                    const p = value.match(/[\\d.]+/g).map(Number);
                    return [...p.slice(0,3), p.length > 3 ? p[3] : 1];
                  };
                  const over = (f,b) => f.slice(0,3).map((c,i) => c*f[3]+b[i]*(1-f[3]));
                  const lum = c => c.map(v => v/255).map(v => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4)
                    .reduce((n,v,i) => n+v*[.2126,.7152,.0722][i],0);
                  const layers = [];
                  for (let el=node; el; el=el.parentElement) {
                    layers.unshift(rgba(getComputedStyle(el).backgroundColor));
                    if (el.matches('aside')) break;
                  }
                  const bg = layers.reduce((b,f) => over(f,b), [255,255,255]);
                  const style = getComputedStyle(node,"""
                    + json.dumps(pseudo)
                    + """);
                  const ink = rgba(style.color);
                  ink[3] *= Number(style.opacity);
                  const a = lum(over(ink,bg)), b = lum(bg);
                  return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
                })()"""
                )
                self.assertGreaterEqual(ratio, minimum, (selector, pseudo, ratio))

            def wait(expression):
                # Observe real DOM changes without eval, which the UI CSP rejects.
                evaluate(
                    "new Promise((resolve,reject)=>{"
                    "const observer=new MutationObserver(check);"
                    "const timer=setTimeout(()=>{observer.disconnect();reject(new Error(document.getElementById('status').textContent));},15000);"
                    "function check(){if(("
                    + expression
                    + ")&&!state.busy){observer.disconnect();clearTimeout(timer);resolve(true);}}"
                    "observer.observe(document.body,{subtree:true,childList:true,attributes:true,characterData:true});check();})"
                )

            act("viewport", width=1280, height=900)
            act("navigate", url=server.url, waitUntil="load")
            self.assertTrue(evaluate("window.__GLASS_READY__"))
            evaluate("document.body.style.background = '#fff'")
            assert_over_white_contrast(".quick-start dd", 7)
            assert_over_white_contrast("#question", 7)
            assert_over_white_contrast("#question", 4.5, "::placeholder")
            assert_over_white_contrast("#anchorLabel", 4.5)
            assert_over_white_contrast("#status", 4.5)
            self.assertEqual(
                evaluate(
                    "getComputedStyle(document.querySelector('aside')).backgroundColor"
                ),
                "rgba(8, 19, 36, 0.72)",
            )
            for selector in (".quick-start", ".composer-dock"):
                self.assertEqual(
                    evaluate(
                        "getComputedStyle(document.querySelector("
                        + json.dumps(selector)
                        + ")).backgroundColor"
                    ),
                    "rgba(9, 22, 40, 0.82)",
                )
            self.assertEqual(
                evaluate("document.querySelector('.blade-brand').textContent"),
                "agent-doglass",
            )
            self.assertEqual(
                evaluate("document.getElementById('chatTab').textContent"),
                "Ask & Edit",
            )
            self.assertEqual(
                evaluate("document.getElementById('modelPill').textContent"), "Neon ⌄"
            )
            self.assertEqual(
                evaluate("[state.model, $('effort').value, $('harness').value]"),
                ["neon", "auto", "auto"],
            )
            self.assertEqual(
                evaluate(
                    "Array.from(document.querySelectorAll('[data-model]'), b=>b.dataset.model)"
                ),
                ["neon", "carbon", "opus", "sonnet", "astra", "sol"],
            )
            self.assertEqual(
                evaluate(
                    "Array.from(document.querySelectorAll('.quick-start dt'), el=>el.textContent)"
                ),
                ["Target", "Ask", "Edit live"],
            )
            self.assertIn(
                "Every formula is checked before saving.",
                evaluate("document.querySelector('.quick-start').textContent"),
            )
            self.assertEqual(evaluate("$('newChat').textContent"), "+ New")
            self.assertEqual(
                evaluate(
                    "[$('question').placeholder, $('question').getAttribute('aria-label')]"
                ),
                ["Ask a question or describe a live edit…"] * 2,
            )
            self.assertTrue(
                evaluate(
                    "document.querySelector('.blade-masthead').getBoundingClientRect().bottom "
                    "<= document.querySelector('.blade-nav').getBoundingClientRect().top"
                )
            )
            act("click", selector="#modelPill")
            self.assertTrue(
                evaluate(
                    "$('modelMenu').getBoundingClientRect().top "
                    ">= document.querySelector('.blade-header').getBoundingClientRect().bottom - 1"
                )
            )
            act("press", key="Escape")
            self.assertEqual(
                evaluate(
                    "document.querySelector('aside').getBoundingClientRect().width"
                ),
                320,
            )
            self.assertEqual(
                evaluate(
                    "document.querySelector('.layout').getBoundingClientRect().bottom"
                ),
                900,
            )
            act("click", selector='td[data-cell="B4"]')
            self.assertEqual(
                evaluate("$('anchorLabel').textContent"), "Selected: Assumptions!B4"
            )
            self.assertTrue(
                evaluate(
                    "document.querySelector('.selection-chip').classList.contains('selected') && !$('clearSelection').hidden"
                )
            )
            screenshot_dir = os.environ.get("GLASS_EXCEL_SCREENSHOT_DIR")
            if screenshot_dir:
                destination = Path(screenshot_dir).resolve()
                destination.mkdir(parents=True, exist_ok=True)
                act("screenshot", path=str(destination / "quick-start.png"))
            act("click", selector="#clearSelection")
            self.assertEqual(
                evaluate("$('anchorLabel').textContent"),
                "Whole workbook · Click or drag cells to target a range",
            )
            self.assertTrue(
                evaluate(
                    "!document.querySelector('.selection-chip').classList.contains('selected') && $('clearSelection').hidden"
                )
            )
            act("fill", selector="#location", value="A1:D10")
            act("press", selector="#location", key="Enter")
            wait("$('anchorLabel').textContent==='Selected: Assumptions!A1:D10'")
            self.assertFalse(evaluate("$('clearSelection').hidden"))
            act("click", selector='td[data-cell="B4"]')
            act("press", key="Enter")
            self.assertTrue(evaluate("document.getElementById('editor').open"))
            act("fill", selector="#editValues", value="200")
            act("click", selector="#editForm button[type=submit]")
            wait(
                "!document.getElementById('editor').open && document.getElementById('historyTab').textContent==='History (1)'"
            )
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 200)
            act("click", selector="#historyTab")
            act("click", selector="#saveCheckpoint")
            act("fill", selector="#checkpointLabel", value="Budget")
            act("click", selector="#checkpointForm button[type=submit]")
            wait(
                "!document.getElementById('checkpointDialog').open && document.querySelector('.checkpoint')!==null"
            )
            self.assertEqual(
                evaluate(
                    "document.querySelector('#history').lastElementChild.classList.contains('original')"
                ),
                True,
            )
            if screenshot_dir:
                act("screenshot", path=str(destination / "history.png"))
            act("click", selector="#chatTab")
            act("fill", selector="#question", value="Why does price change?")
            act("press", selector="#question", key="Enter")
            wait(
                "document.querySelector('#chat .thread')!==null && !document.getElementById('send').disabled"
            )
            self.assertIn(
                "Compare the forecast.",
                evaluate("document.getElementById('chat').textContent"),
            )
            self.assertTrue(evaluate("document.querySelector('.quick-start')===null"))
            self.assertNotIn("Apply Edit →", evaluate("$('chat').textContent"))
            self.assertTrue(
                evaluate(
                    "Array.from(document.querySelectorAll('#chat .thread button'),b=>b.textContent).includes('Reply')"
                )
            )
            assert_over_white_contrast("#chat .thread .answer", 7)
            assert_over_white_contrast("#chat .thread .pill", 4.5)
            self.assertFalse(
                evaluate("document.querySelector('.glass-mechanics').open")
            )
            self.assertEqual(
                evaluate("document.querySelector('.glass-mechanics b')"), None
            )
            act("click", selector=".glass-mechanics summary")
            evaluate("refresh().then(() => true)")
            self.assertTrue(evaluate("document.querySelector('.glass-mechanics').open"))
            assert_over_white_contrast(".glass-mechanics p", 4.5)
            answer["process"] = "audit"
            act("fill", selector="#question", value="Audit that price")
            act("press", selector="#question", key="Enter")
            wait("document.querySelectorAll('.glass-mechanics').length===2")
            self.assertEqual(
                evaluate(
                    "Array.from(document.querySelectorAll('.glass-mechanics'),d=>d.open)"
                ),
                [True, True],
            )
            act("click", selector=".glass-mechanics >> nth=1 >> summary")
            evaluate("refresh().then(() => true)")
            self.assertEqual(
                evaluate(
                    "Array.from(document.querySelectorAll('.glass-mechanics'),d=>d.open)"
                ),
                [True, False],
            )
            answer.update(action="edit", process="model_data", **plan)
            act("fill", selector="#question", value="Set price to 300")
            act("press", selector="#question", key="Enter")
            wait("document.getElementById('historyTab').textContent==='History (2)'")
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 300)
            assert_over_white_contrast("#chat .receipt p", 7)
            act("click", selector="#chat .receipt >> nth=-1 >> button")
            wait("document.getElementById('historyTab').textContent==='History (1)'")
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 200)
            act("click", selector="#newChat")
            wait(
                "document.querySelector('#chat .receipt')===null && document.querySelector('#chat .thread')===null"
            )
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 200)
            self.assertTrue(evaluate("document.querySelector('.quick-start')!==null"))
            act("click", selector="#historyTab")
            act("click", selector=".original button:text-is('Revert')")
            wait("document.getElementById('historyTab').textContent==='History'")
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 100)
            act("click", selector=".checkpoint button:text-is('Revert')")
            wait("document.getElementById('historyTab').textContent==='History (1)'")
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 200)
            act("click", selector=".edit details summary")
            act(
                "click",
                selector='.cell-change button[aria-label="Undo Assumptions!B4"]',
            )
            wait("document.getElementById('historyTab').textContent==='History'")
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 100)
            act("press", key="Meta+Shift+s")
            wait("document.getElementById('status').textContent==='Copy downloaded'")
            act("press", key="Meta+k")
            self.assertEqual(
                evaluate("document.getElementById('anchorLabel').textContent"),
                "Whole workbook · Click or drag cells to target a range",
            )
            act("fill", selector="#question", value="First line")
            act("press", selector="#question", key="Shift+Enter")
            self.assertEqual(
                evaluate("document.getElementById('question').value"), "First line\n"
            )
            act("click", selector="#modelPill")
            act("click", selector='button[data-model="sonnet"]')
            self.assertIn(
                "Sonnet 5.5",
                evaluate("document.getElementById('modelPill').textContent"),
            )
            act("press", key="Meta+Backslash")
            self.assertEqual(
                evaluate(
                    "document.querySelector('main').getBoundingClientRect().width"
                ),
                1280,
            )
            act("press", key="Meta+Backslash")
            act("viewport", width=390, height=844)
            self.assertLessEqual(
                evaluate(
                    "document.querySelector('aside').getBoundingClientRect().right"
                ),
                390,
            )
            self.assertLessEqual(
                evaluate(
                    "document.getElementById('status').getBoundingClientRect().bottom"
                ),
                844,
            )
            self.assertTrue(
                evaluate(
                    "['.blade-masthead','.blade-nav','.selection-chip'].every(selector=>{"
                    "const el=document.querySelector(selector);return el.scrollWidth<=el.clientWidth;})"
                )
            )
            if screenshot_dir:
                act("screenshot", path=str(destination / "mobile.png"))

    def test_companion_contract_and_new_actions_fail_closed(self):
        from glass_core import classify_target
        from glass_session import GlassSession
        from types import SimpleNamespace

        glass = GlassSession(
            classify_target(str(self.path)), SimpleNamespace(passive=True)
        )
        with excel.ExcelGlassServer(self.path, glass_session=glass) as server:
            code, html = self.request(server, "/")
            self.assertEqual(code, 200)
            for selector in (
                'id="chatTab"',
                'id="historyTab"',
                'id="modelPill"',
                'id="newChat"',
                'id="saveCheckpoint"',
                'id="exportCopy"',
                'id="editCells"',
                'id="editor"',
                'id="toggleBlade"',
            ):
                self.assertIn(selector, html)
            for obsolete in (
                'class="dock"',
                'id="model"',
                "Clear Threads",
                "Revert All",
                "Revert &amp; Start Over",
                "Lock Baseline",
                "state.mode=",
            ):
                self.assertNotIn(obsolete, html)
            for action in (
                "interact",
                "new_chat",
                "save_checkpoint",
                "revert_to",
                "export",
                "export_download",
            ):
                self.assertEqual(
                    self.request(
                        server, "/api/" + action, {}, {"X-Glass-Token": "bad"}
                    )[0],
                    403,
                )
                self.assertEqual(
                    self.request(
                        server,
                        "/api/" + action,
                        {},
                        {"Origin": "https://elsewhere.example"},
                    )[0],
                    403,
                )
            self.assertEqual(
                self.request(server, "/api/revert_to", {"target_id": "original"})[0],
                400,
            )
            self.assertEqual(
                self.request(server, "/api/interact", {"prompt": " "})[0], 400
            )
            self.assertEqual(
                self.request(
                    server, "/api/interact", {"prompt": "Why?", "scope": "other"}
                )[0],
                400,
            )
            self.assertFalse(server.workbook()["capabilities"]["natural_language_edit"])
            with (
                mock.patch.object(
                    glass, "ask", return_value={"answer": "Read only"}
                ) as asked,
                mock.patch.object(glass, "apply") as apply,
            ):
                result = self.post(server, "interact", {"prompt": "Set price to 200"})
                self.assertEqual(result["intent"], "ask")
                asked.assert_called_once()
                apply.assert_not_called()

    def test_http_end_to_end_and_handler_contract(self):
        observed = []

        def ask(question, context, model_choice="neon"):
            observed.append((question, context, model_choice))
            return {
                "mechanics": "",
                "answer": "Price is an input.",
                "citations": [{"sheet": "Assumptions", "cell": "B4"}],
                "contradictions": [],
                "suggested_edit": "Set price to 200",
            }

        def edit(instruction, context, model_choice="neon"):
            return {
                "summary": instruction,
                "ops": [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "value": 200,
                    }
                ],
            }

        with excel.ExcelGlassServer(
            self.path, ask_handler=ask, nl_apply_handler=edit
        ) as server:
            self.assertEqual(server.server.server_address[0], "127.0.0.1")
            status, html = self.request(server, "/")
            self.assertEqual(status, 200)
            self.assertIn(server.token, html)
            self.assertNotIn("__GLASS_TOKEN__", html)
            status, workbook = self.request(server, "/api/workbook")
            self.assertEqual(status, 200)
            self.assertEqual(len(workbook["sheets"]), 3)
            self.assertEqual(
                workbook["model_controls"],
                {
                    "model": "neon",
                    "effort": "auto",
                    "harness": "auto",
                    "effort_explicit": False,
                },
            )
            status, _ = self.request(server, "/api/ask", {"question": "Why?"})
            self.assertEqual(status, 200)
            self.assertEqual(observed.pop()[2], "neon")
            status, inspect = self.request(
                server, "/api/inspect-range", {"sheet": "Assumptions", "range": "B4:B8"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(inspect["stats"]["count"], 3)
            status, answer = self.request(
                server,
                "/api/ask",
                {
                    "sheet": "Assumptions",
                    "range": "B4",
                    "question": "Why?",
                    "model": "carbon",
                    "harness": "agy",
                    "effort": "low",
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(observed[0][2], "carbon")
            self.assertEqual(
                (server.glass.router.harness, server.glass.router.effort),
                ("agy", "low"),
            )
            self.assertEqual(answer["suggested_edit"], "Set price to 200")
            status, _ = self.request(
                server, "/api/ask", {"question": "Compare sheets", "scope": "workbook"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(observed[-1][1]["workbook"]), 3)
            status, applied = self.request(
                server,
                "/api/apply",
                {
                    "instruction": "Set price to 200",
                    "harness": "codex",
                    "model": "astra",
                    "effort": "max",
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(
                (
                    server.glass.router.harness,
                    server.glass.router.model,
                    server.glass.router.effort,
                ),
                ("codex", "astra", "max"),
            )
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 200)
            status, undone = self.request(
                server, "/api/undo", {"transaction_id": applied["transaction_id"]}
            )
            self.assertEqual(status, 200)
            self.assertTrue(undone["integrity"]["ok"])
            self.assertEqual(self.model().sheets["Assumptions"].cells["B4"].value, 100)

    def test_http_lifecycle_preserves_independent_state_and_persists(self):
        from glass_core import GlassAnchor
        from glass_session import GlassSession
        from glass_core import classify_target

        # Cover both standalone construction and the attached GlassSession path.
        for attached in (False, True):
            with self.subTest(attached=attached):
                glass = (
                    GlassSession(classify_target(str(self.path), session="attached"))
                    if attached
                    else None
                )
                with excel.ExcelGlassServer(self.path, glass_session=glass) as server:

                    def post(action, body=None):
                        code, result = self.request(
                            server, "/api/" + action, body or {}
                        )
                        self.assertEqual(code, 200, result)
                        return result

                    def thread():
                        return server.glass.store.create_thread(
                            GlassAnchor(
                                "a",
                                "sheet_range",
                                "Price",
                                {"sheet": "Assumptions", "range": "B4"},
                                {},
                            ),
                            "Why?",
                            "An input.",
                            citations=[],
                        )["thread_id"]

                    def edit(value):
                        return post(
                            "apply",
                            {
                                "ops": [
                                    {
                                        "op": "set_cell",
                                        "sheet": "Assumptions",
                                        "cell": "B4",
                                        "value": value,
                                    }
                                ]
                            },
                        )

                    first, second = thread(), thread()
                    edit(200)
                    edited = self.path.read_bytes()
                    post("delete_thread", {"thread_id": first})
                    self.assertEqual(
                        [t["thread_id"] for t in server.glass.store.list_threads()],
                        [second],
                    )
                    post("clear_threads")
                    self.assertEqual(self.path.read_bytes(), edited)
                    self.assertEqual(server.glass.store.list_threads(), [])
                    thread()
                    edit(300)
                    post("revert_all")
                    self.assertEqual(
                        self.model().sheets["Assumptions"].cells["B4"].value, 100
                    )
                    self.assertEqual(len(server.glass.store.list_threads()), 1)
                    edit(400)
                    post("lock_baseline")
                    self.assertEqual(
                        self.model().sheets["Assumptions"].cells["B4"].value, 400
                    )
                    self.assertEqual(server.glass.journal.list_transactions(), [])
                    self.assertEqual(len(server.glass.store.list_threads()), 1)
                    edit(500)
                    post("start_over")
                    self.assertEqual(
                        self.model().sheets["Assumptions"].cells["B4"].value, 400
                    )
                    self.assertEqual(server.glass.store.list_threads(), [])
                    self.assertEqual(server.glass.journal.list_transactions(), [])
                    snapshot = post("clear_threads")
                    self.assertTrue(snapshot["ok"])
                    sidecar = server.glass.store.path
                from glass_core import MarginaliaStore, TransactionJournal

                self.assertEqual(MarginaliaStore(sidecar).list_threads(), [])
                self.assertEqual(TransactionJournal(sidecar).list_transactions(), [])
                self.set("B4", 100)

    def test_http_start_over_conflict_preserves_threads_and_all_edits(self):
        with excel.ExcelGlassServer(self.path) as server:
            server.glass.store.create_thread(
                server.glass.anchor("'Assumptions'!B4"), "Why?", "Input", citations=[]
            )
            for cell, value in (("B4", 200), ("B5", 30)):
                code, result = self.request(
                    server,
                    "/api/apply",
                    {
                        "ops": [
                            {
                                "op": "set_cell",
                                "sheet": "Assumptions",
                                "cell": cell,
                                "value": value,
                            }
                        ]
                    },
                )
                self.assertEqual(code, 200, result)
            self.set(
                "B4", 999
            )  # Later human edit conflicts with the earlier transaction.
            book, sidecar = self.path.read_bytes(), server.glass.store.path.read_bytes()
            code, result = self.request(server, "/api/start_over", {})
            self.assertEqual(code, 400, result)
            self.assertEqual(self.path.read_bytes(), book)
            self.assertEqual(server.glass.store.path.read_bytes(), sidecar)

    def test_http_lifecycle_requires_token_and_refuses_passive_revert(self):
        from glass_session import GlassSession
        from glass_core import classify_target
        from types import SimpleNamespace

        glass = GlassSession(
            classify_target(str(self.path)), SimpleNamespace(passive=True)
        )
        with excel.ExcelGlassServer(self.path, glass_session=glass) as server:
            for action in (
                "delete_thread",
                "clear_threads",
                "revert_all",
                "start_over",
                "lock_baseline",
            ):
                self.assertEqual(
                    self.request(
                        server, "/api/" + action, {}, {"X-Glass-Token": "wrong"}
                    )[0],
                    403,
                )
                self.assertEqual(self.request(server, "/api/" + action)[0], 404)
            for action in ("revert_all", "start_over", "lock_baseline"):
                self.assertEqual(self.request(server, "/api/" + action, {})[0], 400)
            self.assertEqual(self.request(server, "/api/clear_threads", {})[0], 200)

    def test_http_refusal_missing_handler_and_invalid_batch(self):
        from unittest.mock import patch
        from glass_core import GlassModelRouter

        with (
            excel.ExcelGlassServer(self.path) as server,
            patch.object(
                GlassModelRouter,
                "ask_socratic",
                side_effect=NotImplementedError("provider unavailable"),
            ),
        ):
            self.assertEqual(
                self.request(server, "/api/ask", {"question": "Why?"})[0], 503
            )
            before = self.path.read_bytes()
            status, result = self.request(
                server,
                "/api/apply",
                {
                    "ops": [
                        {
                            "op": "set_cell",
                            "sheet": "Assumptions",
                            "cell": "B4",
                            "formula": "=1/0",
                        }
                    ]
                },
            )
            self.assertEqual(status, 422)
            self.assertTrue(result["diagnostics"])
            self.assertEqual(before, self.path.read_bytes())
            self.assertEqual(
                self.request(
                    server, "/api/apply", {"ops": []}, {"X-Glass-Token": "wrong"}
                )[0],
                403,
            )
            self.assertEqual(
                self.request(
                    server,
                    "/api/apply",
                    {"ops": []},
                    {"Origin": "https://attacker.example"},
                )[0],
                403,
            )
            self.assertEqual(
                self.request(
                    server, "/api/workbook", headers={"Host": "attacker.example"}
                )[0],
                403,
            )
            self.assertEqual(self.request(server, "/unknown")[0], 404)
            self.assertEqual(self.request(server, "/api/apply", {"ops": "bad"})[0], 400)


def enterprise_model(path, rows=3500, formula_rows=1682):
    """Large deterministic enterprise workload, without external spreadsheet tools."""
    evidence = excel.Sheet(
        "Evidence",
        {"A1": excel.Cell(value="Identifier"), "Q1": excel.Cell(value="Due date")},
    )
    for row in range(2, rows + 1):
        evidence.cells[f"A{row}"] = excel.Cell(value=f"ID{row}")
        evidence.cells[f"Q{row}"] = excel.Cell(value=46569)
    evidence.bounds()
    dashboard = excel.Sheet(
        "Dashboard",
        {
            "A1": excel.Cell(value="Delivery overview"),
            "E15": excel.Cell(value="Due July"),
        },
    )
    for row in range(2, formula_rows + 2):
        dashboard.cells[f"A{row}"] = excel.Cell(value=f"ID{row}")
        dashboard.cells[f"E{row}"] = excel.Cell(
            formula=f"COUNTIFS(Evidence!$A:$A,$A{row},Evidence!$Q:$Q,DATE(2027,7,1))"
        )
    dashboard.cells["F16"] = excel.Cell(formula="RANK(E16,E16:E26)+COUNTIF(E16:E26,1)")
    dashboard.cells["G16"] = excel.Cell(formula="ROUNDDOWN(12.345,2)")
    dashboard.cells["H16"] = excel.Cell(
        formula='HYPERLINK("https://example.test","Evidence")'
    )
    dashboard.cells["I16"] = excel.Cell(formula='COUNTIF(Evidence!A:A,"*"&A16&" (*")')
    dashboard.bounds()
    return excel.WorkbookModel(
        Path(path), {"Evidence": evidence, "Dashboard": dashboard}
    )


def legacy_error_fixture(path, formula="UNKNOWN_ADDIN(1)"):
    fixture(path)
    with zipfile.ZipFile(path) as archive:
        entries = {n: archive.read(n) for n in archive.namelist()}
    entries["xl/worksheets/sheet3.xml"] = entries["xl/worksheets/sheet3.xml"].replace(
        b"Assumptions!B8+C7", formula.encode()
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


class EnterpriseFormulaTests(FixtureCase):
    def test_saved_display_cache_is_inspection_only_and_integrity_stays_strict(self):
        # Excel stores an add-in result that the local evaluator cannot reproduce.
        path = legacy_error_fixture(self.path)
        with zipfile.ZipFile(path) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        xml = ET.fromstring(entries["xl/worksheets/sheet3.xml"])
        cell = next(c for c in xml.iter(excel.q("c")) if c.get("r") == "C8")
        cell.set("t", "str")
        cell.find(excel.q("v")).text = "Visible evidence score"
        entries["xl/worksheets/sheet3.xml"] = ET.tostring(xml)
        with zipfile.ZipFile(path, "w") as archive:
            for name, value in entries.items():
                archive.writestr(name, value)
        model = self.model()
        graph = excel.FormulaGraph(model)
        loaded = model.sheets["36-Month P&L"].cells["C8"]
        self.assertEqual(loaded.cached_value, "Visible evidence score")
        self.assertEqual(graph.value("36-Month P&L", "C8"), "#NAME?")
        described = graph.describe(("36-Month P&L", "C8"))
        self.assertEqual(described["value"], "Visible evidence score")
        self.assertEqual(described["evaluator_note"], "#NAME?")
        self.assertFalse(excel.verify_workbook_integrity(model)["ok"])
        for cached, expected in (
            (None, "#NAME?"),
            ("", "#NAME?"),
            ("#N/A", "#NAME?"),
            (0, 0),
            (False, False),
            ("# records", "# records"),
        ):
            loaded.cached_value = cached
            self.assertEqual(graph.describe(("36-Month P&L", "C8"))["value"], expected)
        loaded.formula = "=1/0"
        loaded.cached_value = 500
        self.assertEqual(
            excel.FormulaGraph(model).describe(("36-Month P&L", "C8"))["value"],
            "#DIV/0!",
        )
        before = path.read_bytes()
        with self.assertRaises(excel.IntegrityError):
            self.set("B4", formula="=NEW_UNKNOWN_FUNCTION(1)")
        self.assertEqual(path.read_bytes(), before)

    def test_formula_templates_preserve_absolute_refs_strings_and_offsets(self):
        self.assertEqual(
            excel.formula_template(
                '=INDEX(Data!$B$2:$B$59,MATCH($E17,Data!$A$2:$A$59,0))+A16+SUM(1:16)+N("A17")',
                "F17",
                "row",
            ),
            '=INDEX(Data!$B$2:$B$59,MATCH($E{row},Data!$A$2:$A$59,0))+A{row-1}+SUM({row-16}:{row-1})+N("A17")',
        )
        self.assertEqual(
            excel.formula_template("=B$2+$A$1+A3+SUM(A:B)", "C3", "column"),
            "={column-1}$2+$A$1+{column-2}3+SUM({column-2}:{column-1})",
        )

    def test_enterprise_range_graph_and_audit_performance(self):
        import time

        model = enterprise_model(self.path, rows=3319)
        started = time.perf_counter()
        graph = excel.FormulaGraph(model)
        for row in range(2, 1684):
            self.assertEqual(graph.value("Dashboard", f"E{row}"), 1)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5, f"graph plus range evaluation: {elapsed:.3f}s")
        self.assertEqual(len(graph.range_cache), 2)
        dependencies = graph.edges[("Dashboard", "E2")]
        self.assertEqual(
            dependencies | {("Dashboard", "Z1")},
            set(dependencies) | {("Dashboard", "Z1")},
        )
        self.assertIs(
            graph.edges[("Dashboard", "E2")].parts[0],
            graph.edges[("Dashboard", "E3")].parts[0],
        )
        started = time.perf_counter()
        self.assertEqual(
            excel.verify_workbook_integrity(model), {"ok": True, "errors": []}
        )
        audit = time.perf_counter() - started
        self.assertLess(audit, 1.0, f"full audit: {audit:.3f}s")
        print(
            f"Enterprise 1682-formula receipt: graph+evaluate={elapsed:.4f}s, full audit={audit:.4f}s"
        )

    def test_enterprise_function_values(self):
        cases = {
            "DATE(2027,7,1)": 46569,
            "DATE(2026,19,1)": 46569,
            "DATE(1900,1,1)": 1,
            "DATE(1900,2,28)": 59,
            "DATE(1900,2,29)": 60,
            "DATE(1900,3,0)": 60,
            "DATE(1900,3,1)": 61,
            "YEAR(46569)": 2027,
            "MONTH(46569)": 7,
            "DAY(46569)": 1,
            "DAY(60)": 29,
            "ROUNDDOWN(-12.345,2)": -12.34,
            "ROUNDUP(-12.341,2)": -12.35,
            "ROUNDDOWN(125,-1)": 120,
            "INT(-2.1)": -3,
            "MOD(-3,2)": 1,
            "MOD(3,0)": "#DIV/0!",
            'HYPERLINK("https://example.test","Open")': "Open",
            'HYPERLINK("https://example.test")': "https://example.test",
            "IFNA(#N/A,7)": 7,
            "IFNA(1,1/0)": 1,
            "IFNA(1/0,7)": "#DIV/0!",
            "_xlfn._xlws.IFS(FALSE,1/0,TRUE,3)": 3,
            "IFS(FALSE,1)": "#N/A",
            "AND(TRUE,1,NOT(FALSE))": True,
            "OR(FALSE,0)": False,
            "ISBLANK(Z9)": True,
            "ISNUMBER(2)": True,
            "ISNUMBER(TRUE)": False,
            'ISTEXT("a")': True,
            "ISERROR(1/0)": True,
            "ISNA(#N/A)": True,
            "ISNA(1/0)": False,
            'LEN("ABC")': 3,
            'TRIM(" a  b ")': "a b",
            'LOWER("AbC")': "abc",
            'UPPER("AbC")': "ABC",
            'LEFT("abcd",2)': "ab",
            'RIGHT("abcd",0)': "",
            'MID("abcd",2,2)': "bc",
            'LEFT("abcd",-1)': "#VALUE!",
            'MID("abcd",0,2)': "#VALUE!",
            "COUNTIF(B4,100)": 1,
            "SUMIF(B4,100)": 100,
            'NOT("TRUE")': False,
            'IFS("FALSE",1,TRUE,2)': 2,
            'AND("bad",TRUE)': "#VALUE!",
            'COUNTIF(B4:B8,">0")': 3,
            'COUNTIFS(B4:B8,">0",B4:B8,"<1000")': 2,
            'SUMIF(B4:B8,">99")': 10100,
            'SUMIFS(B4:B8,B4:B8,">99")': 10100,
            'AVERAGEIF(B4:B8,">99")': 5050,
            'AVERAGEIFS(B4:B8,B4:B8,">99")': 5050,
            'AVERAGEIF(B4:B8,">100000")': "#DIV/0!",
            "SUMIFS(B4:B8,A1:A2,1)": "#VALUE!",
            "RANK(100,B4:B8)": 2,
            "_xlfn.RANK.EQ(100,B4:B8,1)": 2,
            "RANK(5,B4:B8)": "#N/A",
            "SUM(4:4)": 100,
        }
        for formula, expected in cases.items():
            with self.subTest(formula=formula):
                self.assertEqual(self.evaluate(formula), expected)
        model = self.model()
        model.date1904 = True
        model.sheets["Assumptions"].cells["Z1"] = excel.Cell(formula="DATE(1904,1,1)")
        self.assertEqual(excel.FormulaGraph(model).value("Assumptions", "Z1"), 0)

    def test_criteria_index_wildcards_numeric_and_escaping(self):
        matrix = excel.Matrix(
            [
                ["Alpha (x)"],
                ["alpha (*)"],
                ["literal*"],
                ["literal?"],
                ["12"],
                [12],
                [None],
                ["BETA"],
            ]
        )
        cases = {
            "*ALPHA (*": {0, 1},
            "literal~*": {2},
            "literal~?": {3},
            "?ETA": {7},
            "=12": {4, 5},
            ">=12": {4, 5},
            "<>12": {0, 1, 2, 3, 6, 7},
            "": {6},
        }
        for criterion, expected in cases.items():
            with self.subTest(criterion=criterion):
                self.assertEqual(matrix.matching(criterion), expected)
                self.assertIs(matrix.matching(criterion), matrix.matching(criterion))

    def test_whole_reference_translation_structural_and_cycles(self):
        self.assertEqual(
            excel.split_reference("'Revenue & Pipeline'!$A:$Q", "Other"),
            ("Revenue & Pipeline", "A:Q"),
        )
        self.assertEqual(
            excel.translate_formula("SUM(A:C,$A:$Q,1:5,$1:$5)", 2, 1),
            "SUM(B:D,$A:$Q,3:7,$1:$5)",
        )
        self.assertEqual(excel._transform_rows("$A:$Q", 2, 2, False), "$A:$Q")
        self.assertEqual(excel._transform_rows("$1:$5", 2, 2, False), "$1:$7")
        self.assertEqual(excel._transform_rows("$1:$5", 2, 2, True), "$1:$3")
        self.set("F1", formula="=SUM(B:B)")
        self.write(
            {"op": "insert_rows", "sheet": "Assumptions", "start": 2, "count": 1}
        )
        self.assertEqual(
            self.model().sheets["Assumptions"].cells["F1"].formula, "=SUM(B:B)"
        )
        model = self.model()
        model.sheets["Assumptions"].cells["B20"] = excel.Cell(formula="SUM(B:B)")
        model.sheets["Assumptions"].bounds()
        self.assertIn(
            {"sheet": "Assumptions", "cell": "B20", "error": "#CYCLE!"},
            excel.verify_workbook_integrity(model)["errors"],
        )

    def test_delta_gate_preserves_legacy_errors_and_rejects_new_changed_and_touched(
        self,
    ):
        for legacy in ("UNKNOWN_ADDIN(1)", "#N/A"):
            with self.subTest(legacy=legacy):
                legacy_error_fixture(self.path, legacy)
                audit = excel.verify_workbook_integrity(self.path)
                self.assertFalse(audit["ok"])
                self.assertTrue(self.set("B4", value=200)["ok"])
                self.assertEqual(
                    excel.verify_workbook_integrity(self.path)["errors"],
                    audit["errors"],
                )
                before = self.path.read_bytes()
                for sheet, cell, formula in (
                    ("Assumptions", "B4", "1/0"),
                    ("Assumptions", "B4", "UNKNOWN_ADDIN(2)"),
                    ("36-Month P&L", "C8", legacy),
                    ("36-Month P&L", "C8", "#REF!"),
                ):
                    with self.assertRaises(excel.IntegrityError):
                        self.set(cell, formula="=" + formula, sheet=sheet)
                    self.assertEqual(self.path.read_bytes(), before)
        legacy_error_fixture(self.path, "C8")
        with self.assertRaises(excel.IntegrityError):
            self.set("B4", value=200)


if __name__ == "__main__":
    unittest.main()

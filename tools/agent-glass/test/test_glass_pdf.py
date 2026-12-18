"""Headless integration tests: native PDFKit, real PDF fixtures, deai and Chromium.

Run: python3 -m unittest discover -s tools/agent-glass/test -p test_glass_pdf.py -v
No --ui, NSApplication launch, desktop installation, or model API call occurs.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

MODULE = Path(__file__).resolve().parents[1] / "glass_pdf.py"
spec = importlib.util.spec_from_file_location("glass_pdf", MODULE)
pdf = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pdf
spec.loader.exec_module(pdf)


def fixture(path: Path, pages: list[list[str]], *, image: bool = False) -> None:
    """Small real vector PDF, including a selectable table and optional RGB image."""
    objects: list[bytes] = [
        b"",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    kids = []
    for lines in pages:
        page_id = len(objects) + 1
        kids.append(f"{page_id} 0 R")
        stream_id = page_id + 1
        image_id = page_id + 2
        resources = "/Font << /F1 3 0 R >>" + (
            f" /XObject << /Im1 {image_id} 0 R >>" if image else ""
        )
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << {resources} >> /Contents {stream_id} 0 R >>".encode()
        )
        commands = ["BT /F1 14 Tf 40 740 Td 22 TL"]
        for i, line in enumerate(lines):
            text = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(("T* " if i else "") + f"({text}) Tj")
        commands.append("ET 0.2 0.4 0.7 RG 40 570 500 1 re S")
        if image:
            commands.append("q 80 0 0 60 40 440 cm /Im1 Do Q")
        stream = "\n".join(commands).encode()
        objects.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
        )
        if image:
            pixels = zlib.compress(bytes([30, 100, 180]) * 4)
            objects.append(
                f"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(pixels)} >>\nstream\n".encode()
                + pixels
                + b"\nendstream"
            )
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = (
        f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(kids)}] >>".encode()
    )
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    path.write_bytes(data)


class PdfIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = pdf.ensure_pdf_glass_binary()
        cls.root = MODULE.parents[2] / ".dev/glass-test"
        cls.root.mkdir(parents=True, exist_ok=True)

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("AGENT_OBSIDIAN_VAULT_PATH", None)
        self.temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.binder = self.work / "Complete Budget Binder (00-02).pdf"
        self.sections = [
            [
                "00 - Budget overview",
                "Revenue grew from $1,200 to $1,500.",
                "Account    Actual    Plan",
                "Sales    $1,200    $1,500",
            ],
            [
                "01 - Staffing plan",
                "The team has twelve analysts.",
                "Hiring starts in April.",
            ],
            [
                "02 - Cash forecast",
                "Cash closes at $9,000 in June.",
                "See page 1 for the revenue plan.",
            ],
        ]
        fixture(self.binder, self.sections)
        self.sources = []
        for rows in self.sections:
            source = self.work / f"{rows[0]}.md"
            text = "# " + rows[0] + "\n\n" + "\n\n".join(rows[1:]) + "\n"
            if rows is self.sections[0]:
                text = (
                    "# "
                    + rows[0]
                    + "\n\n"
                    + rows[1]
                    + "\n\n| Account | Actual | Plan |\n| --- | --- | --- |\n| Sales | $1,200 | $1,500 |\n"
                )
            source.write_text(text)
            self.sources.append(source)
        self.orphan_dir = self.work / "orphan"
        self.orphan_dir.mkdir()
        self.orphan = self.orphan_dir / "Statement.pdf"
        fixture(
            self.orphan,
            [["Account statement", "Balance $4,200", "Payment due in July."]],
            image=True,
        )

    def native(self, *args):
        return json.loads(
            subprocess.run(
                [str(self.binary), *map(str, args)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )

    def test_binary_cache_and_native_self_test(self):
        before = self.binary.stat().st_mtime_ns
        self.assertEqual(pdf.ensure_pdf_glass_binary(), self.binary)
        self.assertEqual(self.binary.stat().st_mtime_ns, before)
        self.assertTrue(self.native("--self-test")["ok"])

    def test_inspect_binder_coordinates_and_page_filter(self):
        data = self.native("--inspect", self.binder, "--pages", "2,3")
        self.assertEqual(data["page_count"], 3)
        self.assertEqual([p["page"] for p in data["pages"]], [2, 3])
        for page in data["pages"]:
            self.assertEqual((page["width_pt"], page["height_pt"]), (612, 792))
            self.assertTrue(page["lines"])
            for line in page["lines"]:
                self.assertTrue(all(0 <= x <= 1000 for x in line["box_2d"]))
                self.assertAlmostEqual(line["box_2d"][0], line["y"] / 792 * 1000)
        self.assertIn("twelve analysts", data["pages"][0]["text"])

    def test_retina_crop_png(self):
        out = pdf.render_pdf_page(
            self.binder,
            1,
            self.work / "crop.png",
            crop={"x": 40, "y": 40, "width": 300, "height": 100},
        )
        self.assertEqual(struct.unpack(">II", out.read_bytes()[16:24]), (600, 200))
        self.assertGreater(out.stat().st_size, 1000)

    def test_native_bad_inputs_fail_without_output(self):
        for args in [
            ("--inspect", self.binder, "--pages", "0"),
            (
                "--render",
                self.binder,
                "--page",
                "1",
                "--out",
                self.work / "bad.png",
                "--crop",
                "-1,0,100,100",
            ),
        ]:
            run = subprocess.run(
                [str(self.binary), *map(str, args)], capture_output=True, text=True
            )
            self.assertNotEqual(run.returncode, 0)
            self.assertFalse(json.loads(run.stdout)["ok"])
        self.assertFalse((self.work / "bad.png").exists())

    def test_full_binder_retrieval_and_source_line_mapping(self):
        index = pdf.index_pdf_document(self.binder)
        sources = pdf.discover_pdf_sources(self.binder, index=index)
        self.assertEqual(sources.paths, self.sources)
        self.assertEqual(len(sources.page_sources), 3)
        match = sources.locate(index, 2, "The team has twelve analysts.")
        self.assertEqual(
            (match.path, match.line_start, match.line_end), (self.sources[1], 3, 3)
        )
        context = index.context(3, "Compare revenue on page 1")
        self.assertEqual(len(context["toc"]), 3)
        self.assertEqual(context["cross_references"][0]["page"], 1)
        self.assertTrue(Path(context["image_path"]).is_file())

    def test_forty_page_binder(self):
        path = self.work / "long.pdf"
        fixture(
            path,
            [
                [f"Section {n}", f"Project {n} revenue is ${n * 100}."]
                for n in range(1, 43)
            ],
        )
        index = pdf.index_pdf_document(path)
        self.assertEqual(index.page_count, 42)
        self.assertEqual(index.retrieve("Compare page 29")[0].page, 29)

    def test_ambiguous_sources_fail_closed(self):
        duplicate = self.work / "duplicate.md"
        duplicate.write_bytes(self.sources[1].read_bytes())
        sources = pdf.discover_pdf_sources(self.binder)
        self.assertNotIn(2, sources.page_sources)
        with self.assertRaisesRegex(pdf.PdfError, "partially mapped"):
            pdf.apply_source_backed_pdf_edit(
                self.binder,
                [
                    {
                        "path": str(self.sources[0]),
                        "search": "$1,200",
                        "replacement": "$2,000",
                    }
                ],
            )

    def test_explicit_manifest_and_vault_discovery(self):
        vault = self.work / "vault"
        vault.mkdir()
        for source in self.sources:
            source.rename(vault / source.name)
        with patch.dict(os.environ, {"AGENT_OBSIDIAN_VAULT_PATH": str(vault)}):
            sources = pdf.discover_pdf_sources(self.binder)
        self.assertEqual(len(sources.paths), 3)
        manifest = self.binder.with_suffix(".glass-sources.json")
        manifest.write_text(
            json.dumps(
                {
                    "sources": [
                        {"path": str(p), "pages": [i]}
                        for i, p in enumerate(sources.paths, 1)
                    ]
                }
            )
        )
        self.assertEqual(pdf.discover_pdf_sources(self.binder).manifest, manifest)

    def test_source_reflow_real_deai_and_revert(self):
        before_pdf = self.binder.read_bytes()
        before_text = self.sources[0].read_text()
        result = pdf.apply_source_backed_pdf_edit(
            self.binder,
            [
                {
                    "path": str(self.sources[0]),
                    "search": "Revenue grew from $1,200 to $1,500.",
                    "replacement": "Revenue grew from $1,200 to $1,800.",
                },
                {
                    "path": str(self.sources[0]),
                    "search": "| Sales | $1,200 | $1,500 |",
                    "replacement": "| Sales | $1,200 | $1,800 |",
                },
            ],
        )
        index = pdf.index_pdf_document(self.binder)
        self.assertEqual(index.page_count, 3)
        self.assertIn("$1,800", index.pages[0].text)
        self.assertIn("twelve analysts", index.pages[1].text)
        self.assertTrue(result["verifications"]["deai"][str(self.sources[0])]["clean"])
        self.assertEqual(set(result), {"summary", "units", "verifications"})
        # Replay Core descriptors only, no second production journal in this adapter.
        for unit in reversed(result["units"]):
            path = Path(unit["path"])
            if unit["kind"] == "text_file":
                path.write_text(unit["before_text"])
            else:
                self.assertEqual(pdf._sha(path), unit["after_sha256"])
                path.write_bytes(Path(unit["before_blob_path"]).read_bytes())
        self.assertEqual(self.binder.read_bytes(), before_pdf)
        self.assertEqual(self.sources[0].read_text(), before_text)

    def test_lint_failure_does_not_modify_sources_or_pdf(self):
        before = self.binder.read_bytes(), self.sources[1].read_bytes()
        with self.assertRaisesRegex(pdf.PdfError, "deai"):
            pdf.apply_source_backed_pdf_edit(
                self.binder,
                [
                    {
                        "path": str(self.sources[1]),
                        "search": "The team has twelve analysts.",
                        "replacement": "It is important to note that we delve into a rich tapestry of innovation.",
                    }
                ],
            )
        self.assertEqual(
            (self.binder.read_bytes(), self.sources[1].read_bytes()), before
        )

    def test_one_rewrite_pass_then_real_deai(self):
        calls = []

        def rewrite(text, report):
            calls.append(report)
            return text.replace(
                "It is important to note that the team has twelve analysts.",
                "The team has fourteen analysts.",
            )

        result = pdf.apply_source_backed_pdf_edit(
            self.binder,
            [
                {
                    "path": str(self.sources[1]),
                    "search": "The team has twelve analysts.",
                    "replacement": "It is important to note that the team has twelve analysts.",
                }
            ],
            rewrite=rewrite,
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(result["verifications"]["deai"][str(self.sources[1])]["clean"])
        self.assertIn(
            "fourteen analysts", pdf.index_pdf_document(self.binder).pages[1].text
        )

    def test_stale_index_blocks_mutation(self):
        index = pdf.index_pdf_document(self.orphan)
        fixture(self.orphan, [["Other document"]])
        with self.assertRaisesRegex(pdf.PdfError, "changed since"):
            pdf.apply_orphan_pdf_edit(
                self.orphan, [{"type": "delete_pages", "pages": [1]}], index=index
            )

    def test_orphan_vector_edit_metadata_and_binary_revert(self):
        self.assertFalse(pdf.discover_pdf_sources(self.orphan).paths)
        before = self.orphan.read_bytes()
        result = pdf.apply_orphan_pdf_edit(
            self.orphan,
            [
                {
                    "type": "replace_rect_text",
                    "page": 1,
                    "rect_pt": {"x": 38, "y": 60, "width": 300, "height": 40},
                    "text": "Balance $6,300",
                    "font_size": 14,
                }
            ],
        )
        index = pdf.index_pdf_document(self.orphan)
        self.assertIn("Balance $6,300", index.pages[0].text)
        self.assertEqual(index.pages[0].replacements[0]["text"], "Balance $6,300")
        self.assertNotIn("Balance $4,200", index.pages[0].text)
        # Independent extractor proves text was drawn into the PDF, not only
        # echoed from the editorial annotation by our own inspector.
        extracted = subprocess.run(
            ["pdftotext", str(self.orphan), "-"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertIn("Balance $6,300", extracted)
        self.assertFalse(result["verifications"]["security_redaction"])
        self.assertEqual(result["verifications"]["method"], "cover_and_redraw")
        pdf.render_pdf_page(self.orphan, 1, self.work / "edited.png")
        unit = result["units"][0]
        self.orphan.write_bytes(Path(unit["before_blob_path"]).read_bytes())
        self.assertEqual(self.orphan.read_bytes(), before)

    def test_vector_surgery_preserves_pixels_outside_selection(self):
        original = self.work / "original.pdf"
        original.write_bytes(self.orphan.read_bytes())
        pdf.apply_orphan_pdf_edit(
            self.orphan,
            [
                {
                    "type": "replace_rect_text",
                    "page": 1,
                    "x": 38,
                    "y": 60,
                    "width": 300,
                    "height": 40,
                    "text": "Balance $6,300",
                    "font_size": 14,
                }
            ],
        )
        rasters = []
        for name, path in [("before", original), ("after", self.orphan)]:
            prefix = self.work / name
            subprocess.run(
                ["pdftoppm", "-r", "72", "-singlefile", str(path), str(prefix)],
                check=True,
                capture_output=True,
            )
            header, size, depth, pixels = (
                prefix.with_suffix(".ppm").read_bytes().split(b"\n", 3)
            )
            self.assertEqual((header, size, depth), (b"P6", b"612 792", b"255"))
            rasters.append(pixels)
        for y in range(792):
            for start, end in [(0, 37), (339, 612)] if 59 <= y <= 101 else [(0, 612)]:
                a, b = (y * 612 + start) * 3, (y * 612 + end) * 3
                self.assertEqual(
                    rasters[0][a:b], rasters[1][a:b], f"Outside selection at row {y}"
                )

    def test_failed_rebuild_leaves_binder_and_sources_unchanged(self):
        before = self.binder.read_bytes(), self.sources[1].read_bytes()
        with patch.object(
            pdf, "_compile_sources", side_effect=pdf.PdfError("Printer unavailable")
        ):
            with self.assertRaisesRegex(pdf.PdfError, "Printer unavailable"):
                pdf.apply_source_backed_pdf_edit(
                    self.binder,
                    [
                        {
                            "path": str(self.sources[1]),
                            "search": "twelve analysts",
                            "replacement": "fourteen analysts",
                        }
                    ],
                )
        self.assertEqual(
            (self.binder.read_bytes(), self.sources[1].read_bytes()), before
        )

    def test_overflow_rejected_and_page_operations(self):
        before = self.binder.read_bytes()
        with self.assertRaises(pdf.PdfError):
            pdf.apply_orphan_pdf_edit(
                self.binder,
                [
                    {
                        "type": "replace_rect_text",
                        "page": 1,
                        "x": 40,
                        "y": 40,
                        "width": 30,
                        "height": 10,
                        "text": "Many words " * 20,
                    }
                ],
            )
        self.assertEqual(self.binder.read_bytes(), before)
        pdf.apply_orphan_pdf_edit(
            self.binder,
            [
                {"type": "reorder_pages", "pages": [3, 1, 2]},
                {"type": "delete_pages", "pages": [3]},
                {
                    "type": "add_highlight",
                    "page": 1,
                    "x": 40,
                    "y": 40,
                    "width": 200,
                    "height": 20,
                },
                {
                    "type": "add_callout",
                    "page": 2,
                    "x": 550,
                    "y": 100,
                    "width": 30,
                    "height": 30,
                    "text": "Check this total",
                },
            ],
        )
        index = pdf.index_pdf_document(self.binder)
        self.assertEqual(index.page_count, 2)
        self.assertIn("Cash forecast", index.pages[0].text)

    def test_quote_only_replacement_uses_available_line_leading(self):
        pdf.apply_orphan_pdf_edit(
            self.orphan,
            [
                {
                    "type": "replace_rect_text",
                    "page": 1,
                    "quote": "Balance $4,200",
                    "text": "Balance $6,300",
                }
            ],
        )
        page = pdf.index_pdf_document(self.orphan).pages[0]
        self.assertIn("Balance $6,300", page.text)
        self.assertNotIn("Balance $4,200", page.text)
        self.assertIn("Payment due in July.", page.text)

    def test_orphan_html_lift_promotes_to_source_reflow(self):
        result = pdf.lift_orphan_pdf_to_html(self.orphan)
        self.assertEqual(result["verifications"]["images_extracted"], 1)
        sources = pdf.discover_pdf_sources(self.orphan)
        self.assertTrue(sources.paths)
        self.assertEqual(set(sources.page_sources), {1})
        pdf.apply_source_backed_pdf_edit(
            self.orphan,
            [
                {
                    "path": str(sources.paths[0]),
                    "search": "Balance $4,200",
                    "replacement": "Balance $8,400",
                }
            ],
            sources=sources,
        )
        self.assertIn(
            "Balance $8,400", pdf.index_pdf_document(self.orphan).pages[0].text
        )

    def test_lift_undo_removes_active_source_binding(self):
        before = self.orphan.read_bytes()
        result = pdf.lift_orphan_pdf_to_html(self.orphan)
        for unit in reversed(result["units"]):
            target = Path(unit["path"])
            if unit["kind"] == "text_file":
                target.write_text(unit["before_text"])
            else:
                target.write_bytes(Path(unit["before_blob_path"]).read_bytes())
        self.assertEqual(self.orphan.read_bytes(), before)
        self.assertFalse(pdf.discover_pdf_sources(self.orphan).paths)

    def test_rasterized_body_vision_ocr_and_obsidian_binder_mapping(self):
        # Rasterize the first binder page to PNG, then wrap it in a header-only HTML PDF
        # (reproducing Chrome-composited / scanned multi-brief binders).
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            page_png = tmp / "raster_body.png"
            pdf.render_pdf_page(self.binder, 1, page_png)
            vault = tmp / "vault"
            inbox = vault / "+"
            inbox.mkdir(parents=True, exist_ok=True)
            brief0 = inbox / "00 - Helios - Cash Forecast Brief.md"
            brief1 = inbox / "01 - Helios - Hiring Plan Brief.md"
            unrelated = inbox / "00 - Personal Grocery List.md"
            brief0.write_text(
                "# Cash forecast\n\nCash runway extends twenty-four months.\n"
            )
            brief1.write_text(
                "# Hiring plan\n\nEngineering adds four builders in Q3.\n"
            )
            unrelated.write_text("# Groceries\n\nApples and coffee.\n")
            out_dir = tmp / "transfer"
            out_dir.mkdir(exist_ok=True)
            raster_binder = out_dir / "Helios - Complete Portfolio Binder (00-01).pdf"
            html_doc = tmp / "raster_binder.html"
            html_doc.write_text(
                f"""<!doctype html><html><body style="margin:0;padding:0">
                <div style="font-size:9px;padding:8px 24px">H E L I O S · BRIEF 00 · CASH FORECAST</div>
                <img src="file://{page_png}" style="width:540px;display:block;margin:12px auto" />
                </body></html>"""
            )
            pdf._compile_sources(
                [(html_doc, html_doc.read_text())], "", raster_binder, tmp
            )
            idx = pdf.index_pdf_document(raster_binder)
            self.assertGreaterEqual(idx.pages[0].word_count, 8)
            self.assertIn("forecast", idx.pages[0].text.casefold())
            old_vault = os.environ.get("AGENT_OBSIDIAN_VAULT_PATH")
            os.environ["AGENT_OBSIDIAN_VAULT_PATH"] = str(vault)
            try:
                sources = pdf.discover_pdf_sources(raster_binder, index=idx)
            finally:
                if old_vault is None:
                    os.environ.pop("AGENT_OBSIDIAN_VAULT_PATH", None)
                else:
                    os.environ["AGENT_OBSIDIAN_VAULT_PATH"] = old_vault
            self.assertEqual(sources.page_sources.get(1), brief0.resolve())
            self.assertNotIn(unrelated.resolve(), sources.paths)


if __name__ == "__main__":
    unittest.main()

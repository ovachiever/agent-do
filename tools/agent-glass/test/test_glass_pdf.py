"""Headless integration tests: native PDFKit, real PDF fixtures, deai and Chromium.

Run: python3 -m unittest discover -s tools/agent-glass/test -p test_glass_pdf.py -v
No --ui, NSApplication launch, desktop installation, or model API call occurs.
"""

from __future__ import annotations

from collections import Counter
import json
import base64
import hashlib
import html
import os
from pathlib import Path
import re
import random
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zlib

MODULE = Path(__file__).resolve().parents[1] / "glass_pdf.py"
sys.path.insert(0, str(MODULE.parent))
import glass_core as core  # noqa: E402
import glass_pdf as pdf  # noqa: E402
from glass_session import GlassSession  # noqa: E402

DOC_ID = "0123456789abcdef0123456789abcdef"


def fixture(
    path: Path,
    pages: list[list[str]],
    *,
    image: bool = False,
    form: bool = False,
    dark: bool = False,
    font_size: int = 14,
    keywords: str | None = None,
) -> None:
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
        if form:
            resources = f"/XObject << /Form1 {stream_id + 1} 0 R >>"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << {resources} >> /Contents {stream_id} 0 R >>".encode()
        )
        commands = (
            ["0.04 0.08 0.15 rg 0 0 612 792 re f 0.90 0.70 0.30 rg"] if dark else []
        )
        commands.append(
            f"BT /F1 {font_size} Tf 40 720 Td 38 TL"
            if dark
            else f"BT /F1 {font_size} Tf 40 740 Td 22 TL"
        )
        for i, line in enumerate(lines):
            text = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(("T* " if i else "") + f"({text}) Tj")
        commands.append("ET 0.2 0.4 0.7 RG 40 570 500 1 re S")
        if image:
            commands.append("q 80 0 0 60 40 440 cm /Im1 Do Q")
        stream = "\n".join(commands).encode()
        if form:
            objects.append(b"<< /Length 10 >>\nstream\n/Form1 Do\n\nendstream")
        objects.append(
            (
                (
                    "<< /Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                    if form
                    else "<< "
                )
                + f"/Length {len(stream)} >>\nstream\n"
            ).encode()
            + stream
            + b"\nendstream"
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
    info_id = None
    if keywords is not None:
        objects.append(f"<< /Keywords ({keywords}) >>".encode())
        info_id = len(objects)
    write_fixture_objects(path, objects, info_id=info_id)


def write_fixture_objects(path, objects, *, info_id=None):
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
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R"
            + (f" /Info {info_id} 0 R" if info_id else "")
            + f" >>\nstartxref\n{xref}\n%%EOF\n"
        ).encode()
    )
    path.write_bytes(data)


def raster_fixture(path, width, height, pixels):
    image = zlib.compress(pixels)
    stream = b"q 612 0 0 792 0 0 cm /Im1 Do Q"
    write_fixture_objects(
        path,
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /XObject << /Im1 5 0 R >> >> /Contents 4 0 R >>",
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
            f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(image)} >>\nstream\n".encode()
            + image
            + b"\nendstream",
        ],
    )


def sparse_fixture(
    objects, *, trailer=b"", header=b"%PDF-1.7\r\n%\xe2\xe3\xcf\xd3\r\n"
):
    """Independent classic-xref writer with arbitrary IDs, generations and order."""
    data = bytearray(header)
    entries = []
    for (number, generation), body in objects:
        entries.append((number, generation, len(data)))
        data.extend(f"{number} {generation} obj\n".encode() + body + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 1\n0000000000 65535 f \n")
    for number, generation, offset in sorted(entries):
        data.extend(f"{number} 1\n{offset:010d} {generation:05d} n \n".encode())
    data.extend(b"trailer\n<< /Size 9999 " + trailer + b" >>\n")
    data.extend(f"startxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def dense_objects(test, data):
    """Check emitted offsets and Size independently of the production parser."""
    xref = int(data.rsplit(b"startxref", 1)[1].split()[0])
    lines = data[xref:].splitlines()
    test.assertEqual(lines[0], b"xref")
    first, count = map(int, lines[1].split())
    test.assertEqual(first, 0)
    test.assertEqual(lines[2], b"0000000000 65535 f ")
    offsets = []
    for number, line in enumerate(lines[3 : count + 2], 1):
        test.assertRegex(line, rb"^\d{10} 00000 n $")
        offset = int(line.split()[0])
        test.assertTrue(data[offset:].startswith(f"{number} 0 obj\n".encode()))
        offsets.append(offset)
    test.assertEqual(len(offsets), count - 1)
    test.assertEqual(lines[count + 2], b"trailer")
    trailer = b"\n".join(lines[count + 3 :])
    test.assertEqual(int(re.search(rb"/Size (\d+)", trailer)[1]), count)
    offsets.append(xref)
    return [data[a:b] for a, b in zip(offsets, offsets[1:])]


class PdfCompaction(unittest.TestCase):
    def test_lexical_spans_preserve_opaque_bytes_and_remap_real_references(self):
        payload = b"\x00\xff12 0 R\nendstream\nendobj\nxref\n(12 0 R)\r\n"
        literal = b"(outer (12 0 R) escaped \\(12 0 R\\) \\\r\n tail)"
        comment = b"% 12 0 R\r\n"
        leaf = b"<< /Value " + literal + b" /Hex <313220302052> " + comment + b">>"
        data = sparse_fixture(
            [
                (
                    (90, 4),
                    b"<< /Refs [12\x00% between\n0 R 45 7 R] /Literal "
                    + literal
                    + b" /Nested << /Length 999 /Size 777 >> >>",
                ),
                (
                    (45, 7),
                    b"<< /Length 88 2 R /Nested << /Length 999 >> >>\nstream\r\n"
                    + payload
                    + b"\r\nendstream",
                ),
                ((12, 0), leaf),
                ((88, 2), str(len(payload)).encode()),
                ((500, 0), leaf),
            ],
            trailer=b"/Root 90 4 R /Info 500 0 R /Nested << /Size 123 >>",
        )
        result = pdf.compact_pdfunite_output(data)
        objects = dense_objects(self, result)
        self.assertEqual(len(objects), 4)
        self.assertTrue(result.startswith(b"%PDF-1.7\r\n%\xe2\xe3\xcf\xd3\r\n"))
        self.assertIn(b"/Refs [3\x00% between\n0 R 2 0 R]", objects[0])
        self.assertIn(b"/Length 4 0 R /Nested << /Length 999 >>", objects[1])
        self.assertIn(payload, objects[1])
        self.assertIn(literal, objects[0])
        self.assertIn(literal, objects[2])
        self.assertIn(comment, objects[2])
        self.assertIn(b"/Hex <313220302052>", objects[2])
        self.assertIn(b"/Root 1 0 R /Info 3 0 R /Nested << /Size 123 >>", result)
        self.assertEqual(pdf.compact_pdfunite_output(result), result)

    def test_leaf_deduplication_requires_exact_bytes_and_no_outbound_refs(self):
        # Even a hash collision cannot merge unequal bodies. Referencing objects
        # retain identity, including two byte-identical parent-bearing records.
        data = sparse_fixture(
            [
                ((12, 0), b"(same)"),
                ((20, 0), b" \n(same)\t"),
                ((30, 0), b"(different)"),
                ((40, 0), b"<< /Parent 12 0 R >>"),
                ((50, 0), b"<< /Parent 12 0 R >>"),
            ],
            trailer=b"/Root 40 0 R",
        )
        with patch.object(pdf.hashlib, "sha256") as digest:
            digest.return_value.digest.return_value = b"collision"
            result = pdf.compact_pdfunite_output(data)
        objects = dense_objects(self, result)
        self.assertEqual(len(objects), 4)
        self.assertIn(b"(same)", objects[0])
        self.assertIn(b"(different)", objects[1])
        self.assertIn(b"/Parent 1 0 R", objects[2])
        self.assertIn(b"/Parent 1 0 R", objects[3])

    def test_direct_length_escaped_names_and_stream_endings(self):
        for eol in (b"\n", b"\r\n"):
            for ending in (b"", b"\n", b"\r", b"\r\n"):
                with self.subTest(eol=eol, ending=ending):
                    payload = b"12 0 R\x00\xffendstream"
                    body = (
                        f"<< /Le#6egth {len(payload)} /Empty [] >>\nstream".encode()
                        + eol
                        + payload
                        + ending
                        + b"endstream"
                    )
                    result = pdf.compact_pdfunite_output(
                        sparse_fixture(
                            [
                                ((12, 0), body),
                                ((90, 0), body),
                            ],
                            trailer=b"/Root 12 0 R",
                        )
                    )
                    self.assertEqual(len(dense_objects(self, result)), 1)
                    self.assertIn(payload + ending + b"endstream", result)

    def test_malformed_or_unsupported_inputs_fail_closed(self):
        good = sparse_fixture(
            [((12, 0), b"<< /Value (safe) >>")], trailer=b"/Root 12 0 R"
        )
        invalid = [
            good.replace(b"%PDF-1.7", b"%PDF-1.X"),
            good.replace(b"12 0 obj", b"13 0 obj"),
            good.replace(b"endobj", b"broken"),
            good.replace(b"%%EOF", b"%%BAD"),
            good.replace(b"/Root 12 0 R", b"/Root 99 0 R"),
            good.replace(b"/Size 9999", b"/Size 9999 /Prev 0"),
            good.replace(b"/Size 9999", b"/Size 9999 /XRefStm 0"),
            good.replace(b"/Size 9999", b"/Size 9999 /Encrypt 12 0 R"),
        ]
        # A live xref entry must address the object header, not preceding EOL.
        offset = len(b"%PDF-1.7\r\n%\xe2\xe3\xcf\xd3\r\n")
        invalid.append(
            good.replace(
                f"{offset:010d} 00000 n".encode(), f"{offset - 1:010d} 00000 n".encode()
            )
        )
        for body in (
            b"<< /Length 1 >>\nstream\nabc\nendstream",
            b"<< /Length 99999 >>\nstream\nabc\nendstream",
            b"<< /Length -1 >>\nstream\nabc\nendstream",
            b"<< /Nested << /Length 3 >> >>\nstream\nabc\nendstream",
            b"<< /Length 12 0 R >>\nstream\nabc\nendstream",
            b"<< /Length 3 /Length 4 >>\nstream\nabc\nendstream",
            b"<< /Length 3 >>\nstream abc\nendstream",
            b"(unterminated",
            b"<nothex>",
            b"[1 2",
            b"<< /Bad#name 1 >>",
        ):
            invalid.append(sparse_fixture([((12, 0), body)], trailer=b"/Root 12 0 R"))
        for number, data in enumerate(invalid):
            with self.subTest(case=number), self.assertRaises(pdf.PdfError):
                pdf.compact_pdfunite_output(data)


class PdfBinaryCacheTests(unittest.TestCase):
    def test_cache_separates_checkouts_and_invalidates_changed_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            binaries = []
            with (
                patch.object(Path, "home", return_value=root / "home"),
                patch.object(pdf, "_run", return_value="") as compile_swift,
            ):
                for checkout in ("primary", "worktree"):
                    tool = root / checkout / "agent-glass"
                    tool.mkdir(parents=True)
                    source = tool / "pdf_glass.swift"
                    source.write_text("print(#filePath)\n")
                    with patch.object(pdf, "TOOL", tool):
                        binary = pdf.ensure_pdf_glass_binary()
                        self.assertEqual(
                            compile_swift.call_args.args[0][3], str(source)
                        )
                        self.assertTrue(os.access(binary, os.X_OK))
                        calls = compile_swift.call_count
                        self.assertEqual(pdf.ensure_pdf_glass_binary(), binary)
                        self.assertEqual(compile_swift.call_count, calls)
                        binaries.append(binary)
                self.assertNotEqual(*binaries)
                self.assertEqual(compile_swift.call_count, 2)
                source.write_text("print(#filePath, 2)\n")
                with patch.object(pdf, "TOOL", tool):
                    self.assertNotEqual(pdf.ensure_pdf_glass_binary(), binaries[-1])
                self.assertEqual(compile_swift.call_count, 3)

    def test_symlink_alias_reuses_resolved_source_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tool = root / "agent-glass"
            tool.mkdir()
            source = tool / "pdf_glass.swift"
            source.write_text("print(#filePath)\n")
            alias = root / "alias"
            alias.symlink_to(tool, target_is_directory=True)
            with (
                patch.object(Path, "home", return_value=root / "home"),
                patch.object(pdf, "_run", return_value="") as compile_swift,
            ):
                with patch.object(pdf, "TOOL", alias):
                    binary = pdf.ensure_pdf_glass_binary()
                self.assertEqual(compile_swift.call_args.args[0][3], str(source))
                with patch.object(pdf, "TOOL", tool):
                    self.assertEqual(pdf.ensure_pdf_glass_binary(), binary)
                self.assertEqual(compile_swift.call_count, 1)


# Native fixture writer and independent character probe. It never creates an
# NSApplication or a window and never reads Glass editorial annotations.
RECIPE_SWIFT = r"""
import AppKit
import PDFKit
let args = CommandLine.arguments
func ink(_ hex: Int) -> NSColor {
  NSColor(srgbRed: Double((hex >> 16) & 255) / 255, green: Double((hex >> 8) & 255) / 255,
          blue: Double(hex & 255) / 255, alpha: 1)
}
if args[1] == "probe" {
  let page = PDFDocument(url: URL(fileURLWithPath: args[2]))!.page(at: 0)!
  var rows = [[String: Any]]()
  let plain = (page.string ?? "") as NSString
  for i in 0..<min(page.numberOfCharacters, plain.length) {
    guard let selection = page.selection(for: NSRange(location: i, length: 1)),
          let a = selection.attributedString, a.length > 0 else { continue }
    let attrs = a.attributes(at: 0, effectiveRange: nil)
    let font = attrs[.font] as! NSFont
    let color = (attrs[.foregroundColor] as! NSColor).usingColorSpace(.sRGB)!
    let rect = selection.bounds(for: page)
    rows.append(["text": plain.substring(with: NSRange(location: i, length: 1)), "font": font.fontName, "size": font.pointSize,
                 "color": String(format: "#%02X%02X%02X", Int((color.redComponent * 255).rounded()),
                                 Int((color.greenComponent * 255).rounded()), Int((color.blueComponent * 255).rounded())),
                 "x": rect.minX, "y": 792 - rect.maxY, "width": rect.width, "height": rect.height])
  }
  print(String(data: try! JSONSerialization.data(withJSONObject: rows), encoding: .utf8)!)
} else {
  let data = NSMutableData()
  var media = CGRect(x: 0, y: 0, width: 612, height: 792)
  let cg = CGContext(consumer: CGDataConsumer(data: data)!, mediaBox: &media, nil)!
  cg.beginPDFPage(nil)
  cg.setFillColor(NSColor.white.cgColor); cg.fill(media)
  NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: false)
  func line(_ x: CGFloat, _ y: CGFloat, _ parts: [(String, String, CGFloat, Int)]) {
    let text = NSMutableAttributedString(string: "")
    for (copy, font, size, color) in parts {
      text.append(NSAttributedString(string: copy, attributes: [.font: NSFont(name: font, size: size)!, .foregroundColor: ink(color)]))
    }
    let precision = args.count > 3 && args[3] == "precision"
    let left = precision && x == 48 ? 46.8 : x
    let top = precision && [238, 274, 340].contains(y) ? y + 1.4 : y
    text.draw(at: CGPoint(x: left, y: 792 - top - text.size().height))
  }
  func body(_ text: String, _ size: CGFloat = 10.2) -> (String, String, CGFloat, Int) { (text, "Helvetica", size, 0x26262A) }
  func bold(_ text: String) -> (String, String, CGFloat, Int) { (text, "Helvetica-Bold", 10.8, 0x18181A) }
  func bullet(_ text: String, _ y: CGFloat) { line(48, y, [("• ", "Helvetica", 10.2, 0xB35208), body(text)]) }
  func step(_ number: String, _ text: String, _ y: CGFloat) { line(320, y, [(number + "  ", "Courier-Bold", 10, 0xB35208), body(text, 10.8)]) }
  line(48, 40, [("SNICKERS SALAD FOR FAMILY GATHERINGS", "Helvetica-Bold", 20, 0x18181A)])
  line(48, 80, [body("A chilled apple dessert with a crisp finish and a creamy dressing.", 12)])
  for (x, title, value) in [(48.0, "PREP", "15 minutes"), (220.0, "CHILL TIME", "2 hours"), (408.0, "SERVING", "8 people")] {
    line(x, 130, [(title, "Helvetica-Bold", 10, 0xB35208)])
    line(x, 146, [body(value)])
  }
  cg.setStrokeColor(ink(0xD8D1C8).cgColor); cg.setLineWidth(1)
  cg.move(to: CGPoint(x: 300, y: 792 - 190)); cg.addLine(to: CGPoint(x: 300, y: 792 - 390)); cg.strokePath()
  line(48, 194, [("INGREDIENTS", "Helvetica-Bold", 12, 0x18181A)])
  line(320, 194, [("DIRECTIONS", "Helvetica-Bold", 12, 0x18181A)])
  bullet("4 Granny Smith apples, chopped", 224)
  line(59, 238, [body("into small bite-sized pieces")])
  bullet("1 cup cold milk", 260)
  bullet("1/2 cup caramel sauce", 284)
  bullet("2 cups whipped topping, thawed", 308)
  line(59, 322, [body("and folded until smooth.")])
  step("01", "Chop the apples into small pieces", 224)
  line(342, 238, [body("and keep them chilled until needed.", 10.8)])
  line(320, 260, [("02  ", "Courier-Bold", 10, 0xB35208), body("Whisk ", 10.8), bold("1 cup cold milk"), body(" with", 10.8)])
  line(342, 274, [body("the pudding mix for ", 10.8), bold("2 minutes"), body(" until thick.", 10.8)])
  step("05", "Fold in the apples and topping.", 300)
  line(320, 326, [("06  ", "Courier-Bold", 10, 0xB35208), body("Just before serving, add ", 10.8), bold("1/2 cup")])
  line(342, 340, [bold("caramel sauce."), body(" Stir gently to combine.", 10.8)])
  line(342, 366, [("Day-of note: keep the bowl chilled.", "Helvetica-Oblique", 10.8, 0x26262A)])
  line(48, 752, [body("FAMILY RECIPE COLLECTION                                      SERVE COLD AND SHARE WITH FRIENDS", 9)])
  if args.count > 3 && args[3] == "rule" {
    cg.setStrokeColor(NSColor.black.cgColor)
    cg.move(to: CGPoint(x: 48, y: 792 - 340)); cg.addLine(to: CGPoint(x: 290, y: 792 - 340)); cg.strokePath()
  }
  cg.endPDFPage(); cg.closePDF()
  try! (data as Data).write(to: URL(fileURLWithPath: args[2]))
}
"""


class RecipeLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = MODULE.parents[2] / ".dev/mn-a9210f/recipe-tests"
        cls.root.mkdir(parents=True, exist_ok=True)
        source = cls.root / "fixture.swift"
        source.write_text(RECIPE_SWIFT)
        cls.helper = cls.root / "recipe-fixture"
        subprocess.run(
            ["xcrun", "swiftc", str(source), "-o", str(cls.helper)],
            check=True,
            capture_output=True,
        )
        pdf.ensure_pdf_glass_binary()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.path = self.work / "recipe.pdf"
        self.environment = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.work / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        subprocess.run([str(self.helper), "fixture", str(self.path)], check=True)

    def probe(self):
        rows = json.loads(
            subprocess.check_output(
                [str(self.helper), "probe", str(self.path)],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        )
        return [dict(row, text=char) for row in rows for char in row["text"]]

    def characters(self, rows, text):
        # Covered source streams remain extractable by design. The new vector
        # stream is last, so inspect its actual character attributes directly.
        glyphs = [r for r in rows if not r["text"].isspace()]
        copy = "".join(r["text"] for r in glyphs)
        target = "".join(text.split())
        start = copy.rfind(target)
        self.assertGreaterEqual(start, 0, repr(copy))
        return glyphs[start : start + len(target)]

    def block(self, index, text):
        return next(b for b in index.page(1).blocks if text in b.text)

    def test_reading_order_typography_and_quote_locations(self):
        index = pdf.index_pdf_document(self.path)
        row = index.page(1)
        self.assertLess(
            row.text.index("and folded until smooth."), row.text.index("DIRECTIONS")
        )
        self.assertLess(row.text.index("15 minutes"), row.text.index("CHILL TIME"))
        self.assertLess(row.text.index("2 hours"), row.text.index("SERVING"))
        milk = self.block(index, "• 1 cup cold milk")
        step = self.block(index, "02")
        self.assertEqual(milk.style["color"], "#26262A")
        self.assertEqual(milk.style["prefix"]["color"], "#B35208")
        self.assertAlmostEqual(milk.hanging_indent_pt, 11, delta=0.5)
        self.assertAlmostEqual(step.hanging_indent_pt, 22, delta=0.5)
        self.assertIn("**1 cup cold milk**", step.styled_text)
        self.assertIn("Helvetica-Bold", step.style["inline_bold"]["font_family"])
        self.assertEqual(step.style["prefix"]["font_family"], "Courier-Bold")
        self.assertNotEqual(milk.column_id, step.column_id)
        rect = index.selection_rect(1, "1/2 cup caramel sauce. Stir gently")
        self.assertGreater(rect["height"], 20)
        with self.assertRaisesRegex(pdf.PdfError, "ambiguous"):
            index.selection_rect(1, "1 cup cold milk")
        with self.assertRaisesRegex(pdf.PdfError, "Unknown block_id"):
            pdf.apply_orphan_pdf_edit(
                self.path,
                [
                    {
                        "type": "replace_rect_text",
                        "page": 1,
                        "block_id": "p1:b999",
                        "text": "No",
                    }
                ],
                index=index,
            )

    def test_column_flow_does_not_cross_graphics_or_bottom_boundary(self):
        for obstacle in ("rule", "bottom"):
            with self.subTest(obstacle=obstacle):
                subprocess.run(
                    [str(self.helper), "fixture", str(self.path), obstacle], check=True
                )
                index = pdf.index_pdf_document(self.path)
                apple = self.block(index, "• 4 Granny")
                follower = self.block(index, "• 1 cup cold milk")
                if obstacle == "bottom":
                    column = [
                        b
                        for b in index.page(1).blocks
                        if b.column_id == apple.column_id
                    ]
                    bottom = (
                        max(b.rect_pt["y"] + b.rect_pt["height"] for b in column) + 1
                    )
                    for block in column:
                        block.column_free_bottom_pt = bottom
                original = self.path.read_bytes()
                # The tight original box must reject copy that only fitted by
                # consuming paragraph whitespace, even at the font-size floor.
                with self.assertRaisesRegex(pdf.PdfError, "overflows"):
                    pdf.apply_orphan_pdf_edit(
                        self.path,
                        [
                            dict(
                                type="replace_rect_text",
                                page=1,
                                block_id=apple.block_id,
                                text="• 8 Granny Smith apples, chopped into small bite-sized pieces for serving in a generous chilled bowl alongside fresh berries and crunchy candy pieces with a little extra sauce to coat every piece evenly",
                            )
                        ],
                        index=index,
                    )
                self.assertEqual(self.path.read_bytes(), original)
                pdf.apply_orphan_pdf_edit(
                    self.path,
                    [
                        dict(
                            type="replace_rect_text",
                            page=1,
                            block_id=apple.block_id,
                            text="• 8 Granny Smith apples, chopped into small bite-sized pieces for serving in a chilled bowl alongside berries and candy pieces",
                        )
                    ],
                    index=index,
                )
                after = pdf.index_pdf_document(self.path)
                changed = self.block(after, "• 8 Granny")
                self.assertLess(changed.style["font_size"], apple.style["font_size"])
                self.assertGreaterEqual(
                    changed.style["font_size"], apple.style["font_size"] * 0.65
                )
                self.assertAlmostEqual(
                    self.block(after, "• 1 cup cold milk").rect_pt["y"],
                    follower.rect_pt["y"],
                )
                self.assertEqual(len(after.page(1).replacements), 1)

    def assert_numbered_step_geometry(self, extra_line):
        subprocess.run(
            [str(self.helper), "fixture", str(self.path), "precision"], check=True
        )
        before = pdf.index_pdf_document(self.path)
        original_rows = self.probe()
        originals = [self.block(before, token) for token in ("01", "02", "05", "06")]
        changes = [
            "01 Chop the pears into small pieces and keep them chilled until needed."
            + (
                " Set aside in a bowl and refrigerate until guests arrive."
                if extra_line
                else ""
            ),
            "02 Whisk **2 cups cold milk** with the pudding mix for **4 minutes** until thick.",
        ]
        pdf.apply_orphan_pdf_edit(
            self.path,
            [
                dict(
                    type="replace_rect_text", page=1, block_id=block.block_id, text=text
                )
                for block, text in zip(originals, changes)
            ],
            index=before,
        )
        after = pdf.index_pdf_document(self.path)
        rows = self.probe()
        updated = [self.block(after, token) for token in ("01", "02", "05", "06")]

        # Cover-and-redraw retains original streams. Subtract their unchanged
        # glyphs so PDFKit's geometric reading order cannot interleave old copy.
        def glyph_key(row):
            return tuple(
                round(value, 3) if isinstance(value, float) else value
                for _, value in sorted(row.items())
            )

        covered = Counter(glyph_key(row) for row in original_rows)
        rendered = []
        for row in rows:
            key = glyph_key(row)
            if covered[key]:
                covered[key] -= 1
            else:
                rendered.append(row)
        rows = original_rows + rendered

        def geometry(glyphs, text):
            # PDFKit may extract the marker rail before the body column.
            chars = self.characters(
                [r for r in glyphs if "Helvetica" in r["font"]],
                text.split(maxsplit=1)[1].replace("**", ""),
            )
            body = [r for r in chars if "Helvetica" in r["font"]]
            return (
                min(r["y"] for r in body),
                max(r["y"] + r["height"] for r in body),
                len({round(r["y"], 1) for r in body}),
                max(r["x"] + r["width"] for r in chars),
            )

        old_geometry = [geometry(original_rows, b.text) for b in originals]
        new_geometry = [geometry(rows, b.text) for b in updated]
        self.assertAlmostEqual(new_geometry[0][0], old_geometry[0][0], delta=1.5)
        self.assertEqual(new_geometry[0][2], old_geometry[0][2] + int(extra_line))
        for block, bounds in zip(updated, new_geometry):
            self.assertLessEqual(bounds[3], 565.2 + 1.5)
            self.assertAlmostEqual(block.style["font_size"], 10.8, delta=0.01)
        for i in range(len(originals) - 1):
            old_gap = old_geometry[i + 1][0] - old_geometry[i][1]
            new_gap = new_geometry[i + 1][0] - new_geometry[i][1]
            self.assertAlmostEqual(new_gap, old_gap, delta=2.5)
            old_rect, old_next = originals[i].rect_pt, originals[i + 1].rect_pt
            new_rect, new_next = updated[i].rect_pt, updated[i + 1].rect_pt
            self.assertAlmostEqual(
                new_next["y"] - new_rect["y"] - new_rect["height"],
                old_next["y"] - old_rect["y"] - old_rect["height"],
                delta=2.5,
            )
        expected_shift = originals[0].line_step_pt if extra_line else 0
        self.assertAlmostEqual(
            new_geometry[1][0] - old_geometry[1][0], expected_shift, delta=1.5
        )

    def test_numbered_steps_preserve_margins_baselines_and_gaps(self):
        self.assert_numbered_step_geometry(extra_line=False)

    def test_numbered_steps_shift_followers_by_one_exact_line(self):
        self.assert_numbered_step_geometry(extra_line=True)

    def test_direct_rectangle_uses_body_and_prefix_runs_and_whole_apply_has_blocks(
        self,
    ):
        index = pdf.index_pdf_document(self.path)
        milk = self.block(index, "• 1 cup cold milk")
        pdf.apply_orphan_pdf_edit(
            self.path,
            [
                dict(
                    type="replace_rect_text",
                    page=1,
                    rect_pt=dict(milk.rect_pt, width=220, height=18),
                    text="• 2 cups cold milk",
                )
            ],
            index=index,
        )
        rows = self.probe()
        self.assertEqual(
            self.characters(rows, "• 2 cups cold milk")[0]["color"], "#B35208"
        )
        self.assertTrue(
            all(
                r["color"] == "#26262A"
                for r in self.characters(rows, "2 cups cold milk")
            )
        )
        session = GlassSession(core.classify_target(str(self.path)))
        self.addCleanup(session.close)

        def plan(instruction, context, pictures, grammar, schema_key, on_progress):
            self.assertEqual(schema_key, "pdf_orphan")
            self.assertNotIn("page", context["selection"])
            block = next(
                b
                for b in context["pages"][0]["blocks"]
                if "• 2 cups cold milk" in b["text"]
            )
            return dict(
                summary="Update milk",
                edits=[
                    dict(
                        type="replace_rect_text",
                        page=1,
                        block_id=block["block_id"],
                        text="• 3 cups cold milk",
                    )
                ],
            )

        with patch.object(session, "_plan", side_effect=plan):
            result = session.apply("update the milk quantity")
        self.assertEqual(result["transaction"]["anchor_label"], "Whole PDF")
        self.assertIn(
            "• 3 cups cold milk", pdf.index_pdf_document(self.path).page(1).text
        )

    def test_shared_paragraph_gaps_do_not_interleave_columns(self):
        for offset in (0, 19):
            lines = [
                dict(
                    text=text,
                    x=x + offset,
                    y=y,
                    width=100,
                    height=10,
                    font_size=10,
                    font_family="Helvetica",
                )
                for x, y, text in [
                    (40, 40, "Left first"),
                    (300, 40, "Right first"),
                    (40, 100, "Left second"),
                    (300, 100, "Right second"),
                ]
            ]
            row = pdf.PdfPage(1, "", 600, 800, lines=lines)
            self.assertEqual(
                row.text, "Left first\n\nLeft second\n\nRight first\n\nRight second"
            )
            self.assertEqual(row.blocks[0].column_id, row.blocks[1].column_id)
            self.assertNotEqual(row.blocks[1].column_id, row.blocks[2].column_id)

    def test_page_bounds_preserve_symmetric_and_observed_margins(self):
        for left, observed_right, expected_right in (
            (46.8, 500, 565.2),
            (54, 500, 558),
            (72, 500, 540),
            (72, 580, 580),
            (12, 500, 594),
        ):
            with self.subTest(left=left, observed_right=observed_right):
                lines = [
                    dict(text=text, x=x, y=775, width=width, height=10, font_size=10)
                    for text, x, width in (
                        ("Left column", left, 120),
                        ("Right column", 320, observed_right - 320),
                    )
                ]
                page = pdf.PdfPage(1, "", 612, 792, lines=lines)
                right = page.blocks[-1].layout_rect_pt
                self.assertAlmostEqual(right["x"] + right["width"], expected_right)
                for block in page.blocks:
                    self.assertEqual(block.column_free_bottom_pt, 785)
                    self.assertEqual(block.layout_rect_pt["height"], 10)

    def test_two_gear_redesign_vault_followup_and_exact_recovery(self):
        documents = self.work / "documents"
        documents.mkdir()
        self.path = self.path.rename(documents / "recipe.pdf")
        original = self.path.read_bytes()
        session = GlassSession(core.classify_target(str(self.path)))
        self.addCleanup(session.close)
        edits, contexts = [], []

        def answer(*args, **kwargs):
            contexts.append(json.loads(args[1][-1]["content"])["context"])
            return dict(
                action="edit",
                process="restyle",
                thought="Updating recipe.",
                summary="Update recipe",
                edits=list(edits),
                answer="",
                mechanics="",
                citations=[],
            )

        session.router = core.GlassModelRouter(model_callable=answer)
        index = pdf.index_pdf_document(self.path)
        for block in index.page(1).blocks:
            text = (
                block.styled_text.replace("4 Granny", "8 Granny")
                .replace("1 cup cold milk", "2 cups cold milk")
                .replace("1/2 cup caramel", "1 cup caramel")
            )
            if text != block.styled_text:
                edits.append(
                    dict(
                        type="replace_rect_text",
                        page=1,
                        block_id=block.block_id,
                        text=text,
                    )
                )
        session.interact("double the apples, milk and caramel in this recipe")
        doubled = self.path.read_bytes()
        row = pdf.index_pdf_document(self.path).page(1)
        markup = (
            "<header><h1>" + html.escape(row.blocks[0].text) + "</h1></header><main>"
        )
        markup += (
            "".join(
                "<section class='card'><p>" + html.escape(b.text) + "</p></section>"
                for b in row.blocks[1:]
            )
            + "</main>"
        )
        css = """@page { size: 612pt 792pt; margin: 0; }
body { background: #f4eddf; font: 10pt Helvetica; color: #17212b; }
header { background: #17324d; color: white; padding: 20pt; }
h1 { font: bold 22pt Georgia; margin: 0; }
main { display: grid; grid-template-columns: 1fr 1fr; gap: 5pt; padding: 16pt; }
.card { background: white; border-top: 2pt solid #bd712d; padding: 5pt; }
p { margin: 0; line-height: 1.15; }"""
        edits[:] = [
            dict(type="redesign_pages", html=markup, css=css, expected_page_count=1)
        ]
        session.interact(
            "give this recipe a complete visual redesign; new layout, new colors, etc."
        )
        redesigned = self.path.read_bytes()
        self.assertNotEqual(redesigned, doubled)
        self.assertEqual(list(documents.iterdir()), [self.path])
        twin = session._vault_twin_dir()
        for name in ("document.html", "print.css", "glass-sources.json"):
            self.assertTrue((twin / name).is_file())
        page = pdf.index_pdf_document(self.path).page(1)
        self.assertEqual((page.width_pt, page.height_pt), (612, 792))
        self.assertEqual(pdf.index_pdf_document(self.path).page_count, 1)
        self.assertIn("2 cups cold milk", page.text)
        self.assertIn("8 Granny", page.text)
        self.assertEqual(contexts[-1]["pages"][0]["width_pt"], 612)
        for scale in (1, 2):
            rendered = pdf.render_pdf_page(
                self.path, 1, self.work / f"redesign-{scale}.png", scale=scale
            )
            from test_glass_sprites import read_rgba_png

            width, height, rgba = read_rgba_png(rendered)
            self.assertEqual((width, height), (612 * scale, 792 * scale))
            self.assertIn(bytes([23, 50, 77, 255]), rgba)
        evidence = MODULE.parents[2] / ".dev/mn-442cd1"
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / "recipe-redesigned.pdf").write_bytes(redesigned)
        pdf.render_pdf_page(self.path, 1, evidence / "recipe-redesigned.png", scale=1)
        edits[:] = [
            dict(path=str(twin / "print.css"), search="#17324d", replacement="#143d2b")
        ]
        session.interact("change the header palette to deep forest green")
        self.assertIn(str(twin / "print.css"), contexts[-1]["sources"])
        self.assertNotEqual(self.path.read_bytes(), redesigned)
        active = session.journal.list_transactions()
        with self.assertRaisesRegex(
            core.GlassConflictError, "Cannot remove a file with later changes"
        ):
            session.undo(active[-2]["tx_id"])
        session.undo()
        self.assertEqual(self.path.read_bytes(), redesigned)
        self.assertEqual(session._active_vault_manifest(), twin / "glass-sources.json")
        session.undo()
        self.assertEqual(self.path.read_bytes(), doubled)
        self.assertFalse((twin / "glass-sources.json").exists())
        self.assertFalse((twin / "document.html").exists())
        self.assertFalse((twin / "print.css").exists())
        session.revert_to("original")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(documents.iterdir()), [self.path])

    def test_whole_page_two_turn_typesetting_reflow_and_exact_undo(self):
        original = self.path.read_bytes()
        session = GlassSession(core.classify_target(str(self.path)))
        self.addCleanup(session.close)
        before = pdf.index_pdf_document(self.path)
        edits = []
        changes = {
            "• 4 Granny": "• 8 Granny Smith apples, chopped into small bite-sized pieces for serving in a generous chilled bowl alongside fresh berries and crunchy candy pieces",
            "• 1 cup cold milk": "• 2 cups cold milk, chilled well before slowly adding to the mixture",
            "• 1/2 cup caramel": "• 1 cup caramel sauce",
            "02": "02 Whisk **2 cups cold milk** with the pudding mix for **4 minutes** until thick.",
            "06": "06 Just before serving, add **1 cup caramel sauce.** Stir gently to combine.",
        }
        for match, text in changes.items():
            edits.append(
                dict(
                    type="replace_rect_text",
                    page=1,
                    block_id=self.block(before, match).block_id,
                    text=text,
                )
            )
        contexts = []

        def answer(*args, **kwargs):
            contexts.append(json.loads(args[1][-1]["content"])["context"])
            return dict(
                action="edit",
                process="draft",
                thought="Updating quantities.",
                summary="Double recipe",
                edits=edits,
                answer="",
                mechanics="",
                citations=[],
            )

        session.router = core.GlassModelRouter(model_callable=answer)
        result = session.interact("please double this recipe")
        self.assertEqual(result["intent"], "apply")
        self.assertEqual(
            len(contexts[0]["pages"][0]["blocks"]), len(before.page(1).blocks)
        )
        self.assertEqual(session.anchor().label, "Whole PDF")
        (self.root / "original.pdf").write_bytes(original)
        (self.root / "edited.pdf").write_bytes(self.path.read_bytes())
        after = pdf.index_pdf_document(self.path)
        self.assertEqual(
            len(after.page(1).replacements),
            len({r["rect_pt"]["y"] for r in after.page(1).replacements}),
        )
        for record in after.page(1).replacements:
            self.assertEqual(record["composition_passes"], 1)
        apple = self.block(after, "• 8 Granny")
        self.assertAlmostEqual(apple.style["font_size"], 10.2, delta=0.01)
        milk = self.block(after, "• 2 cups cold milk")
        self.assertGreater(
            milk.rect_pt["y"], self.block(before, "• 1 cup cold milk").rect_pt["y"]
        )
        rows = self.probe()
        apple_chars = self.characters(rows, "8 Granny Smith apples,")
        self.assertTrue(all(r["color"] == "#26262A" for r in apple_chars))
        self.assertTrue(all("Helvetica" in r["font"] for r in apple_chars))
        step = self.block(after, "02 Whisk")
        step_prefix = [
            r
            for r in rows
            if r["text"] in "02"
            and 320 <= r["x"] < 333
            and step.rect_pt["y"] - 0.1 <= r["y"] <= step.rect_pt["y"] + 14
        ]
        self.assertGreaterEqual(len(step_prefix), 4)
        self.assertTrue(
            all(
                r["color"] == "#B35208" and "Courier-Bold" in r["font"]
                for r in step_prefix
            ),
            step_prefix,
        )
        for phrase in ("2 cups cold milk", "1 cup caramel sauce."):
            bold = self.characters(rows, phrase)
            self.assertTrue(all("Helvetica-Bold" in r["font"] for r in bold), bold)
            self.assertTrue(all(r["color"] == "#18181A" for r in bold))
        self.assertNotIn("**", "".join(r["text"] for r in rows))
        milk_lines = [
            r
            for r in rows
            if r["y"] >= milk.rect_pt["y"] - 1
            and r["y"] < milk.rect_pt["y"] + milk.rect_pt["height"]
            and 48 <= r["x"] < 295
        ]
        self.assertTrue(any(abs(r["x"] - 59) < 0.6 for r in milk_lines))
        # A second turn uses restored rich editorial styles, not PDFKit index 0.
        second = self.block(after, "02 Whisk")
        edits[:] = [
            dict(
                type="replace_rect_text",
                page=1,
                block_id=second.block_id,
                text="02 Whisk **3 cups cold milk** with the pudding mix for **4 minutes** until thick.",
            )
        ]
        session.interact("increase only the milk in the second step")
        final = pdf.index_pdf_document(self.path)
        self.assertEqual(
            self.block(final, "02 Whisk").style["prefix"]["color"], "#B35208"
        )
        self.assertTrue(
            all(
                "Helvetica-Bold" in r["font"]
                for r in self.characters(self.probe(), "3 cups cold milk")
            )
        )
        session.undo()
        session.undo()
        self.assertEqual(self.path.read_bytes(), original)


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

    def pixels(self, path, page=1):
        prefix = self.work / (path.stem + f"-render-{page}")
        subprocess.run(
            [
                "pdftoppm",
                "-r",
                "72",
                "-f",
                str(page),
                "-singlefile",
                str(path),
                str(prefix),
            ],
            check=True,
            capture_output=True,
        )
        header, size, depth, pixels = (
            prefix.with_suffix(".ppm").read_bytes().split(b"\n", 3)
        )
        self.assertEqual((header, size, depth), (b"P6", b"612 792", b"255"))
        return pixels

    def test_form_xobjects_remain_vector_compact_and_selectable_after_mutate_merge_slice(
        self,
    ):
        source = self.work / "forms.pdf"
        lines = [
            [
                f"Member {i}",
                *[
                    f"Native vector line {n} contains selectable characters."
                    for n in range(20)
                ],
            ]
            for i in range(3)
        ]
        fixture(source, lines, form=True)
        before = self.native("--inspect", source)
        untouched = self.pixels(source, 2)
        out = self.work / "forms-edited.pdf"
        ops = self.work / "ops.json"
        ops.write_text(
            json.dumps(
                [
                    {
                        "type": "replace_rect_text",
                        "page": 1,
                        "x": 40,
                        "y": 37,
                        "width": 300,
                        "height": 22,
                        "text": "Updated member",
                        "font_size": 14,
                    }
                ]
            )
        )
        self.native("--mutate", source, "--ops-json", ops, "--out", out)
        after = self.native("--inspect", out)
        self.assertEqual(after["pages"][1]["raw_text"], before["pages"][1]["raw_text"])
        self.assertEqual(after["pages"][2]["raw_text"], before["pages"][2]["raw_text"])
        self.assertEqual(self.pixels(out, 2), untouched)
        self.assertIn("Updated member", after["pages"][0]["text"])
        self.assertNotIn("Member 0", after["pages"][0]["text"])
        self.assertNotRegex(out.read_bytes(), rb"/Subtype\s*/Image")
        # The fixture uses unembedded Standard-14 Helvetica. CoreGraphics embeds
        # its font subsets; allow that fixed cost, but never page-size rasters.
        self.assertLess(out.stat().st_size, source.stat().st_size * 2 + 32768)
        sliced = self.work / "sliced.pdf"
        merged = self.work / "merged.pdf"
        self.native("--slice-pdf", out, "--pages", "2,1", "--out", sliced)
        self.native("--merge-pdfs", merged, sliced, source)
        merged_data = self.native("--inspect", merged)
        self.assertEqual(merged_data["page_count"], 5)
        self.assertEqual(
            merged_data["pages"][0]["raw_text"], before["pages"][1]["raw_text"]
        )
        self.assertEqual(
            merged_data["pages"][1]["replacements"][0]["text"], "Updated member"
        )
        self.assertFalse(merged_data["pages"][2]["replacements"])
        self.assertNotRegex(merged.read_bytes(), rb"/Subtype\s*/Image")

    def test_scanned_gold_header_ink_font_inference_and_single_line_fit(self):
        vector = self.work / "gold.pdf"
        fixture(vector, [["STARRY LABS"]], dark=True, font_size=30)
        scan = self.work / "scan.pdf"
        raster_fixture(scan, 612, 792, self.pixels(vector))
        op = {
            "type": "replace_rect_text",
            "page": 1,
            "x": 36,
            "y": 44,
            "width": 240,
            "height": 34,
            "text": "STARRY LABS INSTITUTIONAL RESEARCH",
            "color": "auto",
            "fit_mode": "single_line",
        }
        pdf.apply_orphan_pdf_edit(scan, [op])
        row = self.native("--inspect", scan)["pages"][0]
        replacement = row["replacements"][0]
        self.assertGreaterEqual(replacement["font_size"], 5.5)
        self.assertLess(replacement["font_size"], 20)
        self.assertEqual(replacement["fit_mode"], "single_line")
        red, green, blue = replacement["color_rgb"]
        self.assertGreater(red, 0.8)
        self.assertGreater(green, 0.6)
        self.assertLess(blue, 0.45)
        self.assertIn(op["text"], row["raw_text"])
        lines = [
            line
            for line in self.native("--inspect", scan)["pages"][0]["lines"]
            if line["text"] == op["text"]
        ]
        self.assertEqual(len(lines), 1)
        # Independent extraction sees one actual rendered line inside the rectangle.
        bbox = subprocess.run(
            ["pdftotext", "-bbox-layout", str(scan), "-"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        words = re.findall(
            r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)"[^>]*>([^<]+)</word>',
            bbox,
        )
        self.assertEqual(" ".join(w[4] for w in words), op["text"])
        self.assertTrue(
            all(
                float(w[0]) >= 36
                and float(w[2]) <= 276.1
                and float(w[1]) >= 44
                and float(w[3]) <= 78.1
                for w in words
            )
        )
        self.assertEqual(len({w[1] for w in words}), 1)
        inferred = self.work / "inferred.pdf"
        raster_fixture(inferred, 612, 792, self.pixels(vector))
        pdf.apply_orphan_pdf_edit(inferred, [dict(op, text="NEW", single_line=True)])
        inferred_record = self.native("--inspect", inferred)["pages"][0][
            "replacements"
        ][0]
        self.assertGreater(inferred_record["font_size"], 14)

    def test_wrap_strict_auto_shrink_and_invalid_fit_leave_original(self):
        op = {
            "type": "replace_rect_text",
            "page": 1,
            "x": 40,
            "y": 40,
            "width": 150,
            "height": 18,
            "text": "Updated budget",
            "font_size": 20,
            "fit_mode": "wrap",
        }
        before = self.binder.read_bytes()
        with self.assertRaisesRegex(pdf.PdfError, "overflows"):
            pdf.apply_orphan_pdf_edit(self.binder, [op])
        self.assertEqual(self.binder.read_bytes(), before)
        pdf.apply_orphan_pdf_edit(self.binder, [dict(op, fit_mode="auto")])
        record = self.native("--inspect", self.binder)["pages"][0]["replacements"][0]
        self.assertGreaterEqual(record["font_size"], 14)
        self.assertLess(record["font_size"], 20)
        before = self.binder.read_bytes()
        with self.assertRaisesRegex(pdf.PdfError, "Invalid fit_mode"):
            pdf.apply_orphan_pdf_edit(self.binder, [dict(op, fit_mode="bad")])
        self.assertEqual(self.binder.read_bytes(), before)

    def manifest_fixture(self):
        first = self.work / "first.html"
        second = self.work / "second.htm"
        first.write_text(
            "<!doctype html><html><head><link rel='stylesheet' href='shared.css'><style>@page {size:letter;margin:36pt} p {font:14pt Helvetica}</style></head><body><h1>First brief</h1><p>The team has twelve analysts.</p></body></html>"
        )
        second.write_text(
            "<!doctype html><html><head><link rel='stylesheet' href='shared.css'><style>@page {size:letter;margin:36pt}</style></head><body><h1>Second brief</h1><p>Cash closes at $9,000 in June.</p></body></html>"
        )
        css = self.work / "shared.css"
        css.write_text("body {color: #102030}")
        target = self.work / "members.pdf"
        pdf._compile_sources(
            [(p, p.read_text()) for p in [first, second]],
            css.read_text(),
            target,
            self.work,
        )
        manifest = target.with_suffix(".glass-sources.json")
        manifest.write_text(
            json.dumps(
                {
                    "sources": [
                        {"path": first.name, "pages": [1], "label": "Keep me"},
                        {"path": second.name, "pages": [2]},
                    ],
                    "stylesheets": [css.name],
                    "version": 1,
                },
                indent=2,
            )
            + "\n"
        )
        return target, manifest, first, second, css

    def test_unified_one_turn_source_binder_two_edits_preserve_40_vector_pages(self):
        target = self.work / "source-binder.pdf"
        first = self.work / "selected.html"
        other = self.work / "untouched.html"
        css = self.work / "style.css"
        text = "The team has twelve analysts."
        first.write_text(f"<html><body><p>{text}</p></body></html>")
        other.write_text(
            "\n".join(f"<section>Untouched section {n}</section>" for n in range(2, 42))
        )
        css.write_text("@page {size:letter;margin:40pt} p {font:14pt Helvetica}")
        fixture(target, [[text]] + [[f"Untouched section {n}"] for n in range(2, 42)])
        original = target.read_bytes()
        streams = re.findall(rb"stream\n(.*?)\nendstream", original, re.S)[1:]
        target.with_suffix(".glass-sources.json").write_text(
            json.dumps(
                {
                    "sources": [
                        {"path": first.name, "pages": [1]},
                        {"path": other.name, "pages": list(range(2, 42))},
                    ],
                    "stylesheets": [css.name],
                }
            )
        )
        calls = []

        def model(*args, **kwargs):
            calls.append(kwargs)
            old, new = ("twelve", "ten") if len(calls) == 1 else ("ten", "eight")
            payload = json.loads(args[1][1]["content"])
            self.assertNotIn(str(other), payload["context"]["sources"])
            self.assertNotIn("raw_sources", payload["context"])
            self.assertIn("selection_geometry", payload["context"])
            return {
                "thought": "Shortening the selected line.",
                "action": "edit",
                "summary": "Shortened the line.",
                "edits": [{"path": str(first), "search": old, "replacement": new}],
                "answer": "",
                "mechanics": "",
                "citations": [],
                "process": "fit_line",
            }

        session = GlassSession(
            core.classify_target(str(target)),
            router=core.GlassModelRouter(model_callable=model),
        )
        self.addCleanup(session.close)
        with (
            patch.object(
                pdf, "_slice_pdf", side_effect=AssertionError("Quartz slice forbidden")
            ),
            patch.object(
                pdf, "_merge_pdfs", side_effect=AssertionError("Quartz merge forbidden")
            ),
            patch.object(
                pdf, "index_pdf_document", wraps=pdf.index_pdf_document
            ) as indexer,
            patch.object(
                pdf,
                "render_pdf_page",
                side_effect=AssertionError("Vector screenshot forbidden"),
            ),
        ):
            session._pdf_state()
            preserved_page = session._pdf_state()[0].page(41)
            indexer.reset_mock()
            times = []
            for turn, word in enumerate(("twelve", "ten"), 1):
                progress = []
                start = time.monotonic()
                result = session.interact(
                    "get this to fit on one line",
                    f"p1:'The team has {word} analysts.'",
                    on_progress=progress.append,
                )
                times.append(time.monotonic() - start)
                self.assertEqual(result["intent"], "apply")
                self.assertEqual(len(calls), turn)
                self.assertEqual(calls[-1]["effort"], "low")
                for stream in streams:
                    self.assertIn(stream, target.read_bytes())
                self.assertLess(target.stat().st_size, 2 * len(original) + 100000)
                self.assertEqual(
                    session._pdf_state()[0].page(41).text, preserved_page.text
                )
                self.assertEqual(session._pdf_state()[0].page_count, 41)
                self.assertEqual(
                    [p["phase"] for p in progress],
                    ["locate", "think", "thinking", "verify", "publish"],
                )
            self.assertTrue(
                all(c.kwargs.get("pages") == [1] for c in indexer.call_args_list)
            )
        self.assertIn("eight", first.read_text())
        self.assertEqual(len(session.journal.list_transactions()), 2)
        print(
            f"\n41-page source two-turn fixture: {times}, {len(original)} -> {target.stat().st_size} bytes; untouched streams preserved"
        )

    def test_in_process_deai_matches_cli_payload(self):
        path = self.work / "lint.md"
        path.write_text("Cash grew by ten percent.\n")
        expected = json.loads(
            subprocess.run(
                [
                    str(pdf.REPO / "agent-do"),
                    "deai",
                    "lint",
                    str(path),
                    "--register",
                    "auto",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
        with patch.object(
            pdf.subprocess, "run", side_effect=AssertionError("No lint subprocess")
        ):
            self.assertEqual(pdf._lint(path), expected)

    def test_incremental_manifest_page_shift_prepare_publish_and_journal_undo(self):
        sys.path.insert(0, str(MODULE.parent))
        from glass_core import TransactionJournal

        target, manifest, first, second, css = self.manifest_fixture()
        originals = {p: p.read_bytes() for p in [target, manifest, first, second, css]}
        untouched = self.native("--inspect", target)["pages"][1]["raw_text"]
        untouched_pixels = self.pixels(target, 2)
        with patch.object(
            pdf, "_compile_sources", wraps=pdf._compile_sources
        ) as compile_sources:
            result = pdf.apply_source_backed_pdf_edit(
                target,
                [
                    {
                        "path": str(first),
                        "search": "</body>",
                        "replacement": '<p style="break-before:page">The new page contains the revised staffing plan.</p></body>',
                    }
                ],
                prepare_only=True,
            )
        self.assertEqual(compile_sources.call_count, 1)
        self.assertEqual(compile_sources.call_args.args[0][0][0], first)
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)
        self.assertTrue(
            any(
                u["path"] == str(manifest) and u["kind"] == "text_file"
                for u in result["units"]
            )
        )
        journal = TransactionJournal(self.work / "journal.json")
        entry = journal.apply(
            result["summary"],
            "First brief",
            result["units"],
            verifications=result["verifications"],
        )
        manifest_after = json.loads(manifest.read_text())
        self.assertEqual([m["pages"] for m in manifest_after["sources"]], [[1, 2], [3]])
        self.assertEqual(manifest_after["sources"][0]["label"], "Keep me")
        rows = self.native("--inspect", target)["pages"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[2]["raw_text"], untouched)
        self.assertEqual(self.pixels(target, 3), untouched_pixels)
        self.assertIn("Second brief", rows[2]["text"])
        self.assertNotIn("Second brief", rows[1]["text"])
        self.assertTrue(result["verifications"]["deai"][str(first)]["clean"])
        journal.undo(entry["tx_id"])
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)

    def test_shared_stylesheet_recompiles_each_member_independently(self):
        target, manifest, first, second, css = self.manifest_fixture()
        with patch.object(
            pdf, "_compile_sources", wraps=pdf._compile_sources
        ) as compile_sources:
            result = pdf.apply_source_backed_pdf_edit(
                target,
                [{"path": str(css), "search": "#102030", "replacement": "#203040"}],
            )
        self.assertEqual(compile_sources.call_count, 2)
        self.assertEqual(
            [call.args[0][0][0] for call in compile_sources.call_args_list],
            [first, second],
        )
        self.assertEqual(result["verifications"]["preserved_members"], [])
        rows = self.native("--inspect", target)["pages"]
        self.assertEqual(len(rows), 2)
        self.assertIn("First brief", rows[0]["text"])
        self.assertNotIn("Second brief", rows[0]["text"])
        self.assertIn("Second brief", rows[1]["text"])
        pixels = self.pixels(target)
        colors = {pixels[i : i + 3] for i in range(0, len(pixels), 3)}
        self.assertIn(bytes([32, 48, 64]), colors)
        self.assertNotIn(bytes([16, 32, 48]), colors)

    def test_html_prose_lint_excludes_code_and_blocks_dirty_visible_copy(self):
        target, manifest, first, second, css = self.manifest_fixture()
        text = "<style>delve into tapestry</style><script>rich tapestry</script><svg><text>delve into</text></svg><p>Cash <strong>grew</strong> by 10%.</p><p hidden>delve into</p>"
        self.assertEqual(pdf._lint_prose(first, text), "Cash grew by 10%.\n")
        before = {p: p.read_bytes() for p in [target, manifest, first]}
        with self.assertRaisesRegex(pdf.PdfError, "deai"):
            pdf.apply_source_backed_pdf_edit(
                target,
                [
                    {
                        "path": str(first),
                        "search": "The team has twelve analysts.",
                        "replacement": "It is important to note that we delve into a rich tapestry of innovation.",
                    }
                ],
            )
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_redesign_autofit_preserves_text_geometry_and_full_bleed(self):
        text = "Account statement Balance $4,200 Payment due in July."
        result = pdf.apply_orphan_pdf_edit(
            self.orphan,
            [
                {
                    "type": "redesign_pages",
                    "html": "<div class='page'><p>" + text + "</p></div>",
                    "css": "body {color:white} .page {background:#123456; height:830pt; padding-top:790pt} p {margin:0;font:12pt Helvetica}",
                    "expected_page_count": 1,
                }
            ],
        )
        attempts = result["verifications"]["fit_attempts"]
        self.assertGreater(attempts[0]["page_count"], 1)
        self.assertEqual(attempts[-1]["page_count"], 1)
        self.assertGreater(len(attempts), 1)
        row = pdf.index_pdf_document(self.orphan).page(1)
        self.assertEqual((row.width_pt, row.height_pt), (612, 792))
        self.assertIn("Payment due in July.", row.text)
        pixels = self.pixels(self.orphan)
        self.assertEqual(pixels[-3:], bytes([18, 52, 86]))
        self.assertEqual(pixels[:3], bytes([18, 52, 86]))

    def test_redesign_rejects_overflow_empty_text_and_invalid_plans_without_publication(
        self,
    ):
        original = self.orphan.read_bytes()
        twin = self.work / "twin"
        invalid = [
            {"html": ""},
            {"html": "<p>Fine</p>", "css": 4},
            {"html": "<p>Fine</p>", "pages": []},
            {"html": "<p>Fine</p>", "pages": [1, 1]},
            {"html": "<p>Fine</p>", "pages": [2]},
            {"html": "<p>Fine</p>", "expected_page_count": 0},
            {"html": "<p>Fine</p>", "expected_page_count": True},
            {"html": "<div style='height:2000pt'>Fine</div>", "expected_page_count": 1},
            {"html": "<div style='width:40pt;height:40pt;background:red'></div>"},
        ]
        for op in invalid:
            with self.subTest(op=op), self.assertRaises(pdf.PdfError):
                pdf.apply_orphan_pdf_edit(
                    self.orphan, [{"type": "redesign_pages", **op}], vault_twin_dir=twin
                )
            self.assertEqual(self.orphan.read_bytes(), original)
            self.assertFalse((twin / "glass-sources.json").exists())
        with self.assertRaisesRegex(pdf.PdfError, "only PDF operation"):
            pdf.apply_orphan_pdf_edit(
                self.orphan,
                [{"type": "redesign_pages"}, {"type": "delete_pages", "pages": [1]}],
            )

    def test_redesign_refuses_network_and_active_assets_before_print(self):
        cases = [
            ('<img src="https://example.com/image.png">', ""),
            ('<img src="//example.com/image.png">', ""),
            ('<link href="https://example.com/style.css">', ""),
            ('<script src="https://example.com/script.js"></script>', ""),
            ('<img src="assets/../outside.png">', ""),
            ('<p style="background:url(https://example.com/a)">Text</p>', ""),
            ("<p>Text</p>", '@import "https://example.com/fonts.css";'),
            ("<p>Text</p>", r"p {background:u\72l(https://example.com/a)}"),
            ("<p>Text</p>", "p {background:url(//example.com/a)}"),
        ]
        with patch.object(pdf, "_compile_sources") as compile_sources:
            for markup, css in cases:
                with (
                    self.subTest(markup=markup, css=css),
                    self.assertRaises(pdf.PdfError),
                ):
                    pdf.apply_orphan_pdf_edit(
                        self.orphan,
                        [{"type": "redesign_pages", "html": markup, "css": css}],
                    )
            compile_sources.assert_not_called()

    def test_redesign_deai_delta_rewrite_and_original_prose(self):
        bad = "<p>It is important to note that we delve into a rich tapestry of innovation.</p>"
        original = self.orphan.read_bytes()
        with self.assertRaisesRegex(pdf.PdfError, "deai"):
            pdf.apply_orphan_pdf_edit(
                self.orphan, [{"type": "redesign_pages", "html": bad}]
            )
        self.assertEqual(original, self.orphan.read_bytes())
        calls = []

        def rewrite(text, report):
            calls.append(report)
            return "<p>Account statement. Balance $4,200. Payment due in July.</p>"

        result = pdf.apply_orphan_pdf_edit(
            self.orphan, [{"type": "redesign_pages", "html": bad}], rewrite=rewrite
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(result["verifications"]["deai"]["clean"])

    def test_redesign_embedded_images_and_lossless_partial_splice(self):
        assets = self.work / "twin" / "assets"
        images = pdf.extract_pdf_embedded_images(self.orphan, assets)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["page"], 1)
        self.assertTrue((assets.parent / images[0]["src"]).exists())
        self.assertEqual(images, pdf.extract_pdf_embedded_images(self.orphan, assets))
        with patch.object(pdf.shutil, "which", return_value=None):
            self.assertEqual(pdf.extract_pdf_embedded_images(self.orphan, assets), [])
        rendered = pdf.apply_orphan_pdf_edit(
            self.orphan,
            [
                {
                    "type": "redesign_pages",
                    "html": '<p>Account statement Balance $4,200 Payment due in July.</p><img src="'
                    + images[0]["src"]
                    + '">',
                    "css": "img {width:80pt;height:60pt}",
                }
            ],
            vault_twin_dir=assets.parent,
        )
        self.assertEqual(rendered["verifications"]["method"], "vault_print_redesign")
        self.assertIn(bytes([30, 100, 180]), self.pixels(self.orphan))
        before_first, before_last = self.pixels(self.binder, 1), self.pixels(
            self.binder, 3
        )
        result = pdf.apply_orphan_pdf_edit(
            self.binder,
            [
                {
                    "type": "redesign_pages",
                    "html": "<h1>Staffing plan</h1><p>The team has twelve analysts. Hiring starts in April.</p>",
                    "css": "body{background:#ddeeff}",
                    "expected_page_count": 1,
                }
            ],
            anchor_page=2,
            vault_twin_dir=self.work / "partial-twin",
        )
        self.assertEqual(result["verifications"]["method"], "partial_print_redesign")
        self.assertEqual(len(result["units"]), 1)
        self.assertEqual(pdf.index_pdf_document(self.binder).page_count, 3)
        self.assertEqual(before_first, self.pixels(self.binder, 1))
        self.assertEqual(before_last, self.pixels(self.binder, 3))
        self.assertFalse((self.work / "partial-twin").exists())

    def test_redesign_selective_undo_restart_checkpoint_and_external_overwrite(self):
        with patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.work / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        ):
            original = self.orphan.read_bytes()
            session = GlassSession(core.classify_target(str(self.orphan)))
            self.addCleanup(session.close)
            edits = [
                {
                    "type": "redesign_pages",
                    "html": "<h1>Account statement</h1><p>Balance $4,200</p><p>Payment due in July.</p>",
                    "css": "h1 {color:#123456}\np {font-size:12pt}",
                }
            ]

            def answer(*args, **kwargs):
                return dict(
                    action="edit",
                    process="restyle",
                    thought="Updating design.",
                    summary="Revise design",
                    edits=list(edits),
                    answer="",
                    mechanics="",
                    citations=[],
                )

            session.router = core.GlassModelRouter(model_callable=answer)
            session.interact("redesign the statement")
            redesigned = self.orphan.read_bytes()
            twin = session._vault_twin_dir()
            first = session.journal.list_transactions()[-1]["tx_id"]
            checkpoint = session.save_checkpoint("Redesigned")["checkpoint"][
                "checkpoint_id"
            ]
            edits[:] = [
                dict(
                    path=str(twin / "print.css"),
                    search="#123456",
                    replacement="#456789",
                )
            ]
            session.interact("change the palette")
            second = session.journal.list_transactions()[-1]["tx_id"]
            edits[:] = [
                dict(
                    path=str(twin / "document.html"),
                    search="July",
                    replacement="August",
                )
            ]
            session.interact("change the payment month")
            third = session.journal.list_transactions()[-1]["tx_id"]
            session.undo(second)
            session.close()
            session = GlassSession(core.classify_target(str(self.orphan)))
            self.addCleanup(session.close)
            self.assertEqual(
                session._active_vault_manifest(), twin / "glass-sources.json"
            )
            self.assertIn("August", session._pdf_state()[0].page(1).text)
            self.assertIn("#123456", (twin / "print.css").read_text())
            with self.assertRaisesRegex(
                core.GlassConflictError, "Cannot remove a file with later changes"
            ):
                session.undo(first)
            session.undo(third)
            self.assertEqual(self.orphan.read_bytes(), redesigned)
            session.undo(first)
            self.assertEqual(self.orphan.read_bytes(), original)
            session.revert_to(checkpoint)
            self.assertEqual(self.orphan.read_bytes(), redesigned)
            self.assertEqual(
                session._active_vault_manifest(), twin / "glass-sources.json"
            )
            fixture(self.orphan, [["Unrelated replacement document"]])
            with self.assertRaisesRegex(core.GlassConflictError, "outside Glass"):
                session._pdf_state()
            session.revert_to(checkpoint)
            (twin / "print.css").write_text("body { color: red }")
            with self.assertRaisesRegex(
                core.GlassConflictError, "source changed outside"
            ):
                session.revert_all()
            session.revert_to(checkpoint)
            session.revert_all()
            self.assertEqual(self.orphan.read_bytes(), original)
            self.assertFalse((twin / "glass-sources.json").exists())
            self.assertEqual(list(self.orphan_dir.iterdir()), [self.orphan])

    def test_binary_cache_and_native_self_test(self):
        before = self.binary.stat().st_mtime_ns
        self.assertEqual(pdf.ensure_pdf_glass_binary(), self.binary)
        self.assertEqual(self.binary.stat().st_mtime_ns, before)
        self.assertTrue(self.native("--self-test")["ok"])

    def test_progress_sprites_and_retina_preview(self):
        preview = self.work / "boss-preview.png"
        with patch.dict(os.environ, {"AGENT_DO_GLASS_BOSS_PREVIEW_PNG": str(preview)}):
            report = self.native("--self-test")["progress_visual"]
        self.assertEqual(report["active_label_count"], 1)
        self.assertTrue(report["timer_in_active_row"])
        self.assertTrue(report["timer_in_terminal_row"])
        assets = json.loads((MODULE.parent / "assets/sprites/sprites.json").read_text())
        self.assertEqual(
            report["assets"],
            {
                name: [asset["width"], asset["height"]]
                for name, asset in assets["assets"].items()
            },
        )
        self.assertEqual(report["distinct_scene_renders"], 13)
        self.assertEqual(set(report["scenes"]), set(assets["processes"]))
        self.assertEqual(
            report["optimistic_labels"],
            ["Reading selection and context", "Analyzing request"],
        )
        for key, expected in assets["processes"].items():
            with self.subTest(scene=key):
                actual = report["scenes"][key]
                for field in (
                    "family",
                    "completion",
                    "backdrop",
                    "actor",
                    "mote",
                    "prop",
                    "gauge_mode",
                ):
                    self.assertEqual(actual[field], expected[field])
                fill = expected["gauge_mode"] == "fill"
                self.assertEqual(actual["gauge"], 1 if fill else 0)
                self.assertEqual(actual["prop_opacity"], 1 if fill else 0.28)
                self.assertEqual((actual["actor_frame"], actual["prop_frame"]), (3, 3))
                active = preview.with_name(
                    f"boss-preview-{key}-active.png"
                ).read_bytes()
                complete = preview.with_name(
                    f"boss-preview-{key}-complete.png"
                ).read_bytes()
                self.assertNotEqual(active, complete)
                self.assertEqual(
                    list(struct.unpack(">II", complete[16:24])), [544, 136]
                )
        self.assertGreater(report["arena_colors"], 100)
        png = preview.read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", png[16:24])
        self.assertEqual([width, height], report["preview_pixels"])
        self.assertEqual(width, 584)
        self.assertGreater(height, 136)

    def test_dark_glass_contrast_and_retina_preview_over_white(self):
        preview = self.work / "light-background.png"
        with patch.dict(
            os.environ, {"AGENT_DO_GLASS_LIGHT_BG_PREVIEW_PNG": str(preview)}
        ):
            report = self.native("--self-test")["light_background"]

        def luminance(rgb):
            linear = [
                c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                for c in rgb[:3]
            ]
            return sum(c * w for c, w in zip(linear, (0.2126, 0.7152, 0.0722)))

        self.assertEqual(report["backing"], [255, 255, 255])
        panel = [0.50 * c / 255 + 0.50 for c in (8, 19, 36)]
        for actual, expected, pixel in zip(
            report["panel"], panel, report["panel_pixel"]
        ):
            self.assertAlmostEqual(actual, expected, places=6)
            self.assertAlmostEqual(pixel, expected, delta=0.015)
        self.assertGreaterEqual(report["delta_luminance"], 0.06)
        self.assertAlmostEqual(
            report["delta_luminance"],
            luminance(panel) - luminance(report["dark_panel"]),
        )
        self.assertAlmostEqual(report["panel_luminance"], luminance(panel))
        minimums = {
            "quick_start": 7,
            "quick_start_accent": 7,
            "prompt": 7,
            "answer": 7,
            "receipt": 7,
            "undone": 7,
            "whole_pdf_hint": 5.5,
            "saved": 5.5,
            "composer": 7,
            "placeholder": 4.5,
            "target": 7,
        }
        self.assertTrue(minimums.keys() <= report["samples"].keys())
        self.assertTrue(any(k.startswith("history_") for k in report["samples"]))
        # Rebuild the actual two-layer hierarchy independently of the native contrast report.
        surfaces = {
            "quick_start": [((9, 23, 42), 0.78)],
            "quick_start_accent": [((9, 23, 42), 0.78)],
            "prompt": [((15, 36, 66), 0.78)],
            "answer": [((9, 22, 40), 0.78)],
            "receipt": [((10, 41, 34), 0.80)],
            "undone": [((12, 26, 43), 0.76)],
            "whole_pdf_hint": [((8, 20, 38), 0.76)],
            "saved": [((8, 20, 38), 0.76)],
            "composer": [((8, 20, 38), 0.76), ((5, 12, 23), 0.72)],
            "placeholder": [((8, 20, 38), 0.76), ((5, 12, 23), 0.72)],
            "target": [((8, 20, 38), 0.76), ((12, 37, 66), 0.90)],
        }
        for name, sample in report["samples"].items():
            with self.subTest(surface=name):
                fg, bg = sample["foreground"], sample["background"]
                layers = surfaces.get(name, [])
                if name.startswith("history_"):
                    layers = [((12, 26, 43), 0.76)]
                if name.startswith("progress_"):
                    layers = [((11, 25, 46), 0.82)]
                expected = panel
                for rgb, alpha in layers:
                    expected = [
                        c / 255 * alpha + p * (1 - alpha) for c, p in zip(rgb, expected)
                    ]
                for actual, wanted in zip(bg, expected):
                    self.assertAlmostEqual(actual, wanted)
                rendered = [fg[i] * fg[3] + bg[i] * (1 - fg[3]) for i in range(3)]
                a, b = luminance(rendered), luminance(bg)
                ratio = (max(a, b) + 0.05) / (min(a, b) + 0.05)
                self.assertAlmostEqual(ratio, sample["contrast"])
                self.assertGreaterEqual(
                    ratio,
                    minimums.get(name, 4.5 if name.startswith("progress_") else 5.5),
                )
        png = preview.read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(list(struct.unpack(">II", png[16:24])), [640, 1700])
        self.assertEqual(report["preview_pixels"], [640, 1700])

    def test_sprite_directory_override_is_authoritative(self):
        sprites = self.work / "sprites"
        sprites.mkdir()
        originals = MODULE.parent / "assets/sprites"
        for source in originals.iterdir():
            (sprites / source.name).write_bytes(source.read_bytes())
        with patch.dict(os.environ, {"AGENT_DO_GLASS_SPRITES_DIR": str(sprites)}):
            self.assertEqual(
                len(self.native("--self-test")["progress_visual"]["assets"]),
                len(json.loads((originals / "sprites.json").read_text())["assets"]),
            )
            # A broken override must fail the asset self-test, not silently use bundled art.
            (sprites / "boss-lich.png").write_bytes(b"not a PNG")
            result = subprocess.run(
                [str(self.binary), "--self-test"], capture_output=True, text=True
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Missing or invalid sprite asset: boss-lich",
            json.loads(result.stdout)["error"],
        )

    def test_sprite_manifest_is_required_and_fails_closed(self):
        for index, content in enumerate(
            (
                None,
                "not json",
                "{}",
                '{"assets": []}',
                '{"assets": {}}',
                '{"assets": {"../escape": {}}}',
            )
        ):
            with self.subTest(content=content):
                sprites = self.work / f"invalid-sprites-{index}"
                sprites.mkdir()
                if content is not None:
                    (sprites / "sprites.json").write_text(content)
                with patch.dict(
                    os.environ, {"AGENT_DO_GLASS_SPRITES_DIR": str(sprites)}
                ):
                    result = subprocess.run(
                        [str(self.binary), "--self-test"],
                        capture_output=True,
                        text=True,
                    )
                self.assertNotEqual(result.returncode, 0)
                report = json.loads(result.stdout)
                self.assertFalse(report["ok"])
                self.assertIn("Missing or malformed sprite manifest", report["error"])

    def test_live_engine_state_renders_in_the_companion_blade(self):
        environment = patch.dict(
            os.environ, {"AGENT_DO_GLASS_HOME": str(self.work / "glass-home")}
        )
        environment.start()
        self.addCleanup(environment.stop)
        session = GlassSession(
            core.GlassTarget("pdf", str(self.orphan), str(self.orphan))
        )

        def render():
            state = self.work / "state.json"
            state.write_text(
                json.dumps({"type": "blade_state", **session.blade_state()})
            )
            return self.native("--self-test", "--blade-state", state)

        header = {
            "brand": "agent-do glass",
            "model": "Neon ⌄",
            "chat_title": "Ask & Edit",
            "history_title": "History",
            "new_thread": "+ New",
            "target": "Whole PDF · Highlight text or ⌥-drag an area to target",
        }
        shown = render()
        self.assertEqual(
            {k: shown[k] for k in header},
            header,
        )
        self.assertEqual(
            [line.split(":")[0] for line in shown["chat"]],
            ["Target", "Ask", "Edit live"],
        )
        self.assertIn("⌥-drag any area on the page", shown["chat"][0])
        thread = session.store.create_thread(
            session.anchor("p1:40,40,200,30"),
            "Is the balance due?",
            "Yes, in July [p. 1].",
            citations=["[p. 1]"],
            suggested_edit="Say due in July.",
        )
        session.store.reply_thread(thread["thread_id"], "All of it?", "All of it.")
        tx = [
            session.journal.apply(
                f"Set balance to {amount}",
                "p1",
                pdf.apply_orphan_pdf_edit(
                    self.orphan,
                    [
                        {
                            "type": "replace_rect_text",
                            "page": 1,
                            "quote": before,
                            "text": f"Balance {amount}",
                        }
                    ],
                    prepare_only=True,
                )["units"],
            )
            for before, amount in (
                ("Balance $4,200", "$5,000"),
                ("Balance $5,000", "$6,000"),
            )
        ]
        session.save_checkpoint("Reviewed")
        session.undo(tx[1]["tx_id"])
        shown = render()
        self.assertEqual(shown["history_title"], "History (1)")
        self.assertEqual(
            shown["chat"],
            [
                "Is the balance due?",
                "Yes, in July [p. 1].",
                "All of it?",
                "All of it.",
                "✎ Set balance to $5,000 · p. 1",
                "✎ Set balance to $6,000 · p. 1 · Undone",
            ],
        )
        self.assertNotIn("Apply Edit →", shown["chat_actions"])
        for action in ("Reply", "Undo"):
            self.assertEqual(shown["chat_actions"].count(action), 1, action)
        self.assertRegex(shown["history"][0], r"^Checkpoint 1 · “Reviewed” · ")
        self.assertEqual(
            shown["history"][1:],
            ["Set balance to $5,000 · p. 1", "Original (Before Glass)"],
        )
        self.assertEqual(
            shown["history_actions"],
            ["Revert", "Export…", "Undo", "Revert", "Export Original…"],
        )
        session.revert_to("original")
        self.assertEqual(
            render()["history_actions"][-2:], ["Current", "Export Original…"]
        )
        session.new_chat()
        self.assertIn("⌥-drag any area on the page", render()["chat"][0])

    def test_native_writes_keep_document_identity_and_permissions(self):
        operations = self.work / "operations.json"
        operations.write_text(
            json.dumps([{"type": "reorder_pages", "pages": [2, 1, 3]}])
        )
        self.binder.chmod(0o640)
        core._stamp_doc_id(self.binder, DOC_ID)
        fresh = self.work / "fresh.pdf"
        for args in (
            ("--mutate", self.binder, "--ops-json", operations, "--out", self.binder),
            ("--merge-pdfs", self.binder, self.binder, self.orphan),
            ("--slice-pdf", self.binder, "--pages", "1,2", "--out", self.binder),
            ("--slice-pdf", self.binder, "--pages", "1", "--out", fresh),
        ):
            inode = self.binder.stat().st_ino
            self.native(*args)
            self.assertEqual(core._doc_id(self.binder), DOC_ID)
            self.assertEqual(self.binder.stat().st_mode & 0o777, 0o640)
            self.assertEqual(self.binder.stat().st_ino == inode, args[-1] == fresh)
        self.assertEqual(pdf.index_pdf_document(self.binder).page_count, 2)
        self.assertIsNone(core._doc_id(fresh))
        core._stamp_doc_id(self.orphan, DOC_ID)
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
        self.assertEqual(core._doc_id(self.orphan), DOC_ID)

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
        core._stamp_doc_id(self.binder, DOC_ID)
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
        self.assertEqual(core._doc_id(self.binder), DOC_ID)
        self.assertTrue(result["verifications"]["deai"][str(self.sources[0])]["clean"])
        self.assertEqual(
            set(result), {"summary", "units", "verifications", "index", "sources"}
        )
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

    def test_preexisting_deai_terms_elsewhere_do_not_block_clean_edit_and_session_rewrites_new_slop(
        self,
    ):
        target, manifest, first, second, css = self.manifest_fixture()
        # Seed pre-existing domain words ("architecture", "engines") in an untouched paragraph.
        seeded = first.read_text().replace(
            "</body>",
            "<p>The five-service architecture runs four deterministic calculation engines.</p></body>",
        )
        first.write_text(seeded)
        reseed = self.work / "reseed"
        reseed.mkdir()
        pdf._compile_sources(
            [(first, first.read_text()), (second, second.read_text())],
            css.read_text(),
            target,
            reseed,
            stylesheets={css: css.read_text()},
        )
        # 1. A clean edit on another sentence succeeds despite pre-existing words elsewhere.
        result = pdf.apply_source_backed_pdf_edit(
            target,
            [
                {
                    "path": str(first),
                    "search": "The team has twelve analysts.",
                    "replacement": "The group employs fourteen analysts.",
                }
            ],
        )
        self.assertTrue(result["verifications"]["deai"][str(first)]["clean"])
        self.assertIn("fourteen analysts", pdf.index_pdf_document(target).pages[0].text)

        # 2. GlassSession.apply automatically runs its 1-pass whole-sentence rewrite when
        # the planner's first replacement introduces a new deai prose tell.
        class StubRouter(core.GlassModelRouter):
            def __init__(self):
                super().__init__(model="opus", harness="auto", effort="high")
                self.calls = 0

            def plan_structured_edit(self, instruction, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "summary": "Update analyst headcount",
                        "edits": [
                            {
                                "path": first.name,
                                "search": "The group employs fourteen analysts.",
                                "replacement": "It is important to note that we delve into sixteen analysts.",
                            }
                        ],
                    }
                return {
                    "summary": "Clean rewrite",
                    "edits": [
                        {
                            "path": str(first),
                            "search": "It is important to note that we delve into sixteen analysts.",
                            "replacement": "The division employs sixteen analysts.",
                        }
                    ],
                }

        with patch.dict(
            os.environ, {"AGENT_DO_GLASS_HOME": str(self.work / "glass-home-rewrite")}
        ):
            router = StubRouter()
            session = GlassSession(
                core.GlassTarget("pdf", str(target), str(target)), router=router
            )
            applied = session.apply("Raise analyst count to sixteen", select="p1")
            self.assertEqual(router.calls, 2)
            self.assertEqual(applied["transaction"]["status"], "active")
            self.assertIn(
                "sixteen analysts", pdf.index_pdf_document(target).pages[0].text
            )

    def test_standalone_pdf_keeps_implicit_vault_markdown_readonly_and_preserves_single_line_font_size(
        self,
    ):
        with tempfile.TemporaryDirectory() as external_dir:
            ext = Path(external_dir)
            vault = ext / "vault"
            vault.mkdir()
            (vault / "Standalone Deck.md").write_text(
                "# Standalone Deck\n\nAccount statement\n\nBalance $4,200\n\nPayment due in July.\n"
            )
            transfer = ext / "transfer"
            transfer.mkdir()
            standalone = transfer / "Standalone Deck.pdf"
            standalone.write_bytes(self.orphan.read_bytes())
            with patch.dict(
                os.environ,
                {
                    "AGENT_DO_GLASS_HOME": str(ext / "glass-home"),
                    "AGENT_OBSIDIAN_VAULT_PATH": str(vault),
                },
            ):
                session = GlassSession(
                    core.GlassTarget("pdf", str(standalone), str(standalone))
                )
                anchor = session.anchor("p1")
                read_ctx, _ = session.context(anchor, "summarize", editing=False)
                edit_ctx, _ = session.context(anchor, "change wording", editing=True)
                self.assertEqual(len(read_ctx["sources"]), 1)
                self.assertEqual(edit_ctx["sources"], {})
                idx = pdf.index_pdf_document(standalone)
                rect = idx.selection_rect(1, "Balance $4,200")
                pdf.apply_orphan_pdf_edit(
                    standalone,
                    [
                        {
                            "type": "replace_rect_text",
                            "page": 1,
                            "quote": "Balance $4,200",
                            **rect,
                            "text": "Updated institutional balance $4,200 confirmed",
                            "fit_mode": "auto",
                        }
                    ],
                )
                self.assertFalse((transfer / ".dev").exists())
                inspected = self.native("--inspect", standalone, "--pages", "1")
                self.assertGreaterEqual(
                    inspected["pages"][0]["replacements"][0]["font_size"],
                    rect["height"] * 0.9,
                )

    def test_stale_index_blocks_mutation(self):
        index = pdf.index_pdf_document(self.orphan)
        fixture(self.orphan, [["Other document"]])
        with self.assertRaisesRegex(pdf.PdfError, "changed since"):
            pdf.apply_orphan_pdf_edit(
                self.orphan, [{"type": "delete_pages", "pages": [1]}], index=index
            )

    def test_filtered_index_keeps_document_page_numbers_and_count(self):
        with patch.object(pdf, "_native", wraps=pdf._native) as native:
            index = pdf.index_pdf_document(self.binder, pages=[3, 1])
        native.assert_called_once_with("--inspect", str(self.binder), "--pages", "3,1")
        self.assertEqual(index.page_count, 3)
        self.assertEqual({p.page for p in index.pages}, {1, 3})
        self.assertIn("Cash forecast", index.page(3).text)
        with self.assertRaisesRegex(pdf.PdfError, "not indexed"):
            index.page(2)
        for pages in ([], [0], [-1], [True], [1.5], [4]):
            with self.subTest(pages=pages), self.assertRaises(pdf.PdfError):
                pdf.index_pdf_document(self.binder, pages=pages)
        with patch.object(pdf.shutil, "which", return_value=None):
            portable = pdf.index_pdf_document(self.binder, pages=[3])
        self.assertEqual(portable.page_count, 3)
        self.assertEqual([p.page for p in portable.pages], [3])

    def test_multipage_orphan_splice_preserves_untouched_vector_bytes_and_work_budget(
        self,
    ):
        source = self.work / "vector-binder.pdf"
        fixture(
            source,
            [[f"Member {n}", "Selectable vector body"] for n in range(41)],
            form=True,
        )
        before = source.read_bytes()
        streams = re.findall(rb"stream\n(.*?)\nendstream", before, re.S)
        untouched_pixels = self.pixels(source, 2)
        index = pdf.index_pdf_document(source)
        started = time.monotonic()
        with patch.object(pdf, "_native", wraps=pdf._native) as native:
            result = pdf.apply_orphan_pdf_edit(
                source,
                [
                    {
                        "type": "replace_rect_text",
                        "page": 1,
                        "quote": "Member 0",
                        "text": "Updated member",
                        "font_size": 14,
                    }
                ],
                index=index,
            )
        elapsed = time.monotonic() - started
        # A deterministic speed budget: exactly one single-page mutation and
        # one single-page inspection, regardless of the binder's page count.
        self.assertEqual(
            [c.args[0] for c in native.call_args_list], ["--mutate", "--inspect"]
        )
        inspect = native.call_args_list[1].args
        self.assertEqual(inspect[2:], ("--pages", "1"))
        self.assertNotEqual(inspect[1], str(source))
        after = source.read_bytes()
        for stream in streams[2:]:
            self.assertIn(stream, after)
        self.assertEqual(self.pixels(source, 2), untouched_pixels)
        # Touched-page rendering can rasterize the edited page. Untouched
        # Form XObject streams must survive byte-for-byte and stay selectable.
        text = pdf._run(["pdftotext", "-raw", str(source), "-"]).split("\f")
        self.assertIn("Updated member", text[0])
        for n in range(1, 41):
            self.assertIn(f"Member {n}", text[n])
        self.assertEqual(result["verifications"]["page_count"], 41)
        self.assertLess(len(after), len(before) + 1_000_000)
        print(
            f"\n41-page splice: {elapsed:.3f}s, {len(before)} -> {len(after)} bytes; 1 page inspected"
        )

    def test_three_turn_41_page_splice_is_dense_bounded_and_lossless(self):
        source = self.orphan_dir / "shared-form-binder.pdf"
        rng = random.Random(130)
        # A shared, reference-free vector Form with a substantial compressed
        # binary payload exposes leaf duplication independently of xref growth.
        commands = b"BT /F1 14 Tf 40 680 Td (Shared vector body) Tj ET\n"
        commands += (
            b"\n".join(b"% " + rng.randbytes(64).hex().encode() for _ in range(2048))
            + b"\n"
        )
        shared = zlib.compress(commands)
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Type /XObject /Subtype /Form /BBox [0 0 612 792] "
            b"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 "
            b"/BaseFont /Helvetica >> >> >> /Filter /FlateDecode "
            + f"/Length {len(shared)} >>\nstream\n".encode()
            + shared
            + b"\nendstream",
        ]
        streams, kids = [], []
        for page in range(1, 42):
            number = len(objects) + 1
            kids.append(f"{number} 0 R")
            content = zlib.compress(
                f"BT /F1 14 Tf 40 740 Td (Member {page:02d}) Tj ET\n/Shared Do\n".encode()
            )
            streams.append(content)
            objects.extend(
                [
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 3 0 R >> /XObject << /Shared 4 0 R >> >> "
                    f"/Contents {number + 1} 0 R >>".encode(),
                    f"<< /Filter /FlateDecode /Length {len(content)} >>\nstream\n".encode()
                    + content
                    + b"\nendstream",
                ]
            )
        objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count 41 >>".encode()
        write_fixture_objects(source, objects)

        def png_pixels():
            prefix = self.work / "shared-render"
            subprocess.run(
                ["pdftoppm", "-png", "-r", "72", str(source), str(prefix)],
                check=True,
                capture_output=True,
            )
            pages = {}
            for path in self.work.glob("shared-render-*.png"):
                data = path.read_bytes()
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                p, chunks, header = 8, [], b""
                while p < len(data):
                    length = int.from_bytes(data[p : p + 4], "big")
                    kind, chunk = data[p + 4 : p + 8], data[p + 8 : p + 8 + length]
                    if kind == b"IHDR":
                        header = chunk
                    elif kind == b"IDAT":
                        chunks.append(chunk)
                    p += length + 12
                # Equal IHDR and decoded scanlines imply bit-identical pixels;
                # PNG ancillary metadata is deliberately outside this check.
                pages[int(path.stem.rsplit("-", 1)[1])] = hashlib.sha256(
                    header + zlib.decompress(b"".join(chunks))
                ).digest()
            self.assertEqual(len(pages), 41)
            return pages

        baseline = png_pixels()
        baseline_size = source.stat().st_size
        session = GlassSession(core.classify_target(str(source)))
        self.addCleanup(session.close)
        edited, sizes, counts = {}, [], []
        with patch.object(
            pdf, "apply_orphan_pdf_edit", wraps=pdf.apply_orphan_pdf_edit
        ) as apply:
            for page in (1, 20, 40):
                text = f"Updated member {page:02d}"
                plan = {
                    "summary": "Edit binder heading",
                    "edits": [
                        {
                            "type": "replace_rect_text",
                            "page": page,
                            "quote": f"Member {page:02d}",
                            "text": text,
                        }
                    ],
                }
                anchor = session.anchor(f"p{page}:'Member {page:02d}'")
                with patch.object(session, "_plan", return_value=plan):
                    session.apply("Rewrite heading", anchor=anchor)
                edited[page] = text
                data = source.read_bytes()
                sizes.append(len(data))
                counts.append(len(dense_objects(self, data)))
                self.assertEqual(data.count(shared), 1)
                self.assertNotRegex(data, rb"/Subtype\s*/Image\b")
                rendered = png_pixels()
                extracted = pdf._run(["pdftotext", "-raw", str(source), "-"]).split(
                    "\f"
                )
                for untouched in set(range(1, 42)) - edited.keys():
                    self.assertIn(streams[untouched - 1], data)
                    self.assertEqual(rendered[untouched], baseline[untouched])
                    self.assertIn(f"Member {untouched:02d}", extracted[untouched - 1])
                    self.assertIn("Shared vector body", extracted[untouched - 1])
                # Inspect the published file, independently of Glass's cached
                # index, so page carriers and journal publication are exercised.
                inspected = pdf.index_pdf_document(source)
                cached, _ = session._pdf_state()
                self.assertEqual(cached.sha256, pdf._sha(source))
                for changed, replacement in edited.items():
                    self.assertIn(replacement, extracted[changed - 1])
                    self.assertEqual(
                        [r["text"] for r in inspected.page(changed).replacements],
                        [replacement],
                    )
                    self.assertEqual(
                        cached.page(changed).replacements,
                        inspected.page(changed).replacements,
                    )
                self.assertEqual(pdf.compact_pdfunite_output(data), data)
            self.assertEqual(apply.call_count, 3)
            self.assertTrue(all(c.kwargs["prepare_only"] for c in apply.call_args_list))
        self.assertLess(max(sizes), baseline_size * 2)
        self.assertLess(max(sizes) - min(sizes), 100_000)
        self.assertLess(max(counts), counts[0] * 2)
        self.assertLessEqual(counts[2] - counts[1], counts[1] - counts[0] + 2)
        print(f"\n41-page three-turn splice: bytes={sizes}; live objects={counts}")

    def test_splice_evaluates_structural_and_region_operations_in_order(self):
        result = pdf.apply_orphan_pdf_edit(
            self.binder,
            [
                {"type": "reorder_pages", "pages": [3, 1, 2]},
                {
                    "type": "replace_rect_text",
                    "page": 1,
                    "quote": "02 - Cash forecast",
                    "text": "Updated forecast",
                },
                {"type": "delete_pages", "pages": [2]},
                {
                    "type": "replace_rect_text",
                    "page": 2,
                    "quote": "01 - Staffing plan",
                    "text": "Updated staffing",
                },
                {
                    "type": "add_callout",
                    "page": 2,
                    "quote": "Hiring starts in April.",
                    "text": "Review date",
                },
                {"type": "reorder_pages", "pages": [2, 1]},
            ],
        )
        self.assertEqual(result["verifications"]["page_count"], 2)
        index = pdf.index_pdf_document(self.binder)
        self.assertIn("Updated staffing", index.page(1).text)
        self.assertIn("Updated forecast", index.page(2).text)
        self.assertIn("twelve analysts", index.page(1).text)

    def test_structural_only_splice_never_calls_pdfkit_and_single_page_is_copied(self):
        index = pdf.index_pdf_document(self.binder)
        original_pixels = self.pixels(self.binder, 3)
        with (
            patch.object(pdf, "_native") as native,
            patch.object(pdf, "_run", wraps=pdf._run) as run,
        ):
            result = pdf.apply_orphan_pdf_edit(
                self.binder,
                [
                    {"type": "reorder_pages", "pages": [3, 1, 2]},
                    {"type": "delete_pages", "pages": [2, 3, 3]},
                ],
                index=index,
            )
        native.assert_not_called()
        self.assertEqual([c.args[0][0] for c in run.call_args_list], ["pdfseparate"])
        self.assertEqual(result["verifications"]["page_count"], 1)
        self.assertEqual(self.pixels(self.binder), original_pixels)

    def test_splice_preserves_editorial_records_across_repeat_edits_and_page_moves(
        self,
    ):
        pdf.apply_orphan_pdf_edit(
            self.binder,
            [
                {
                    "type": "replace_rect_text",
                    "page": 1,
                    "quote": "00 - Budget overview",
                    "text": "First replacement",
                }
            ],
        )
        index = pdf.index_pdf_document(self.binder)
        self.assertEqual(index.page(1).replacements[0]["text"], "First replacement")
        pdf.apply_orphan_pdf_edit(
            self.binder,
            [
                {"type": "reorder_pages", "pages": [3, 2, 1]},
                {
                    "type": "replace_rect_text",
                    "page": 3,
                    "quote": "First replacement",
                    "text": "Final replacement",
                },
                {"type": "delete_pages", "pages": [2]},
                {"type": "reorder_pages", "pages": [2, 1]},
            ],
            index=index,
        )
        result = pdf.index_pdf_document(self.binder)
        self.assertEqual(result.page_count, 2)
        self.assertEqual(
            [r["text"] for r in result.page(1).replacements], ["Final replacement"]
        )
        self.assertNotIn("First replacement", result.page(1).text)
        self.assertEqual(result.page(2).replacements, [])

    def test_legacy_keywords_migrate_once_then_use_lossless_splice(self):
        records = [
            [
                {
                    "text": "Legacy replacement",
                    "rect_pt": {"x": 40, "y": 38, "width": 300, "height": 24},
                    "font_size": 14,
                    "method": "cover_and_redraw",
                    "security_redaction": False,
                }
            ],
            [],
            [],
        ]
        encoded = base64.b64encode(json.dumps(records).encode()).decode()
        fixture(
            self.binder,
            [["Legacy replacement"], ["Second heading"], ["Untouched third page"]],
            form=True,
            keywords="Glass editorial replacement:" + encoded,
        )
        index = pdf.index_pdf_document(self.binder)
        self.assertTrue(index.metadata["legacy_editorial_metadata"])
        untouched = self.pixels(self.binder, 3)
        result = pdf.apply_orphan_pdf_edit(
            self.binder,
            [
                {
                    "type": "replace_rect_text",
                    "page": 2,
                    "quote": "Second heading",
                    "text": "Second replacement",
                }
            ],
            index=index,
        )
        self.assertNotIn("mutations", result["verifications"]["native"])
        self.assertEqual(self.pixels(self.binder, 3), untouched)
        migrated = pdf.index_pdf_document(self.binder)
        self.assertFalse(migrated.metadata["legacy_editorial_metadata"])
        self.assertEqual(
            [r["text"] for r in migrated.page(1).replacements], ["Legacy replacement"]
        )
        self.assertEqual(
            [r["text"] for r in migrated.page(2).replacements], ["Second replacement"]
        )
        with patch.object(pdf, "_native", wraps=pdf._native) as native:
            pdf.apply_orphan_pdf_edit(
                self.binder,
                [{"type": "reorder_pages", "pages": [3, 1, 2]}],
                index=migrated,
            )
        native.assert_not_called()
        moved = pdf.index_pdf_document(self.binder)
        self.assertEqual(moved.page(2).replacements[0]["text"], "Legacy replacement")
        self.assertEqual(moved.page(3).replacements[0]["text"], "Second replacement")

    def test_orphan_session_reuses_untouched_index_after_publish_and_reedit(self):
        source = self.orphan_dir / "cached.pdf"
        fixture(
            source,
            [["First heading"], ["Second heading"], ["Third heading"]],
            form=True,
        )
        session = GlassSession(core.classify_target(str(source)))
        self.addCleanup(session.close)
        with patch.object(
            pdf, "index_pdf_document", wraps=pdf.index_pdf_document
        ) as inspect:
            for old, new in (
                ("First heading", "Second version"),
                ("Second version", "Final version"),
            ):
                anchor = session.anchor(f"p1:'{old}'")
                plan = {
                    "summary": "Edit heading",
                    "edits": [
                        {
                            "type": "replace_rect_text",
                            "page": 1,
                            "quote": old,
                            "text": new,
                        }
                    ],
                }
                with patch.object(session, "_plan", return_value=plan):
                    session.apply("Rewrite heading", anchor=anchor)
                cached, _ = session._pdf_state()
                self.assertIn(new, cached.page(1).text)
                self.assertIn("Third heading", cached.page(3).text)
                self.assertEqual(cached.sha256, pdf._sha(source))
            self.assertEqual(
                inspect.call_count, 3
            )  # One initial binder + two touched pages.
            self.assertEqual(
                [c.kwargs for c in inspect.call_args_list[1:]],
                [{"pages": [1]}, {"pages": [1]}],
            )
            fixture(source, [["External change"]])
            self.assertEqual(session._pdf_state()[0].page_count, 1)
            self.assertEqual(inspect.call_count, 4)

    def test_invalid_operations_fail_before_any_pdf_processing(self):
        index = pdf.index_pdf_document(self.binder)
        before = self.binder.read_bytes()
        invalid = [
            {"type": "unknown"},
            *[{"type": "add_highlight", "page": n, "x": 40} for n in (0, 4, True, "1")],
            *[
                {"type": "delete_pages", "pages": ns}
                for ns in ([], [0], [4], [1, 2, 3])
            ],
            *[
                {"type": "reorder_pages", "pages": ns}
                for ns in ([1, 1, 3], [1, 2], [1, 2, 4])
            ],
        ]
        with patch.object(pdf, "_native") as native, patch.object(pdf, "_run") as run:
            for op in invalid:
                with self.subTest(op=op), self.assertRaises(pdf.PdfError):
                    pdf.apply_orphan_pdf_edit(self.binder, [op], index=index)
            with self.assertRaises(pdf.PdfError):
                pdf.apply_orphan_pdf_edit(
                    self.binder,
                    [
                        {"type": "delete_pages", "pages": [1]},
                        {"type": "add_highlight", "page": 3, "x": 40},
                    ],
                    index=index,
                )
        native.assert_not_called()
        run.assert_not_called()
        self.assertEqual(self.binder.read_bytes(), before)

    def test_compaction_failure_prevents_artifact_recording_and_publication(self):
        before = self.binder.read_bytes()
        with (
            patch.object(
                pdf,
                "compact_pdfunite_output",
                side_effect=pdf.PdfError("Invalid PDF xref"),
            ) as compact,
            patch.object(pdf, "_artifact_unit", wraps=pdf._artifact_unit) as artifact,
            self.assertRaisesRegex(pdf.PdfError, "Invalid PDF xref"),
        ):
            pdf.apply_orphan_pdf_edit(
                self.binder, [{"type": "reorder_pages", "pages": [3, 2, 1]}]
            )
        compact.assert_called_once()
        artifact.assert_not_called()
        self.assertEqual(self.binder.read_bytes(), before)

    def test_splice_failure_and_prepare_only_preserve_original(self):
        index = pdf.index_pdf_document(self.binder)
        before = self.binder.read_bytes()
        operation = {
            "type": "replace_rect_text",
            "page": 2,
            "quote": "01 - Staffing plan",
            "text": "Updated staffing",
        }
        run = pdf._run

        def fail_merge(args, **kwargs):
            if args[0] == "pdfunite":
                raise pdf.PdfError("merge failed")
            return run(args, **kwargs)

        with (
            patch.object(pdf, "_run", side_effect=fail_merge),
            self.assertRaisesRegex(pdf.PdfError, "merge failed"),
        ):
            pdf.apply_orphan_pdf_edit(self.binder, [operation], index=index)
        self.assertEqual(self.binder.read_bytes(), before)
        result = pdf.apply_orphan_pdf_edit(
            self.binder, [operation], index=index, prepare_only=True
        )
        self.assertEqual(self.binder.read_bytes(), before)
        self.assertNotEqual(
            Path(result["units"][0]["after_blob_path"]).read_bytes(), before
        )

    def test_native_path_without_splice_tools_scopes_verification(self):
        which = pdf.shutil.which
        for missing in ("pdfseparate", "pdfunite"):
            with self.subTest(missing=missing):
                index = pdf.index_pdf_document(self.binder)
                with (
                    patch.object(
                        pdf.shutil,
                        "which",
                        side_effect=lambda name: (
                            None if name == missing else which(name)
                        ),
                    ),
                    patch.object(
                        pdf, "index_pdf_document", wraps=pdf.index_pdf_document
                    ) as inspect,
                ):
                    result = pdf.apply_orphan_pdf_edit(
                        self.binder,
                        [
                            {
                                "type": "replace_rect_text",
                                "page": 2,
                                "quote": "01 - Staffing plan",
                                "text": "Updated staffing",
                            }
                        ],
                        index=index,
                        prepare_only=True,
                    )
                self.assertEqual(inspect.call_count, 1)
                self.assertEqual(inspect.call_args.kwargs, {"pages": [2]})
                self.assertEqual(result["verifications"]["page_count"], 3)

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
        core._stamp_doc_id(self.orphan, DOC_ID)
        result = pdf.lift_orphan_pdf_to_html(self.orphan)
        self.assertEqual(core._doc_id(self.orphan), DOC_ID)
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

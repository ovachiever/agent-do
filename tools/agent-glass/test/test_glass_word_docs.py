"""Real OOXML packages, journals, and HTTP; native/model calls are injected.

No application is opened or installed and no paid model call is made.
"""

import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zipfile

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import glass_core as core  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402
from surfaces import word_docs as word  # noqa: E402


def package(*, comments=True, revisions=True, extra_paragraphs=0):
    w = word.w
    root = ET.Element(w("document"))
    body = ET.SubElement(root, w("body"))

    def paragraph(text, style=None):
        p = ET.SubElement(body, w("p"))
        if style:
            ET.SubElement(ET.SubElement(p, w("pPr")), w("pStyle"), {w("val"): style})
        p.append(word._run(text))
        return p

    paragraph("Service agreement", "Heading1")
    p = paragraph('"Client" means the buyer. See Section 1.1.')
    p[0].insert(0, ET.Element(w("rPr")))
    if comments:
        p.insert(0, ET.Element(w("commentRangeStart"), {w("id"): "7"}))
        ET.SubElement(p, w("commentRangeEnd"), {w("id"): "7"})
        ET.SubElement(ET.SubElement(p, w("r")), w("commentReference"), {w("id"): "7"})
    paragraph("Payment", "Heading2")
    paragraph("Payment is due in thirty days.\tNo fee.\nContact the office.")
    tbl = ET.SubElement(body, w("tbl"))
    ET.SubElement(tbl, w("tblPr"))
    grid = ET.SubElement(tbl, w("tblGrid"))
    for _ in range(2):
        ET.SubElement(grid, w("gridCol"), {w("w"): "2400"})
    for ri, row in enumerate((("Item", "Price"), ("Paper", "12"))):
        tr = ET.SubElement(tbl, w("tr"))
        if ri == 0:
            ET.SubElement(ET.SubElement(tr, w("trPr")), w("tblHeader"))
        for text in row:
            tc = ET.SubElement(tr, w("tc"))
            ET.SubElement(tc, w("tcPr"))
            ET.SubElement(tc, w("p")).append(word._run(text))
    p = paragraph("Total: ")
    if revisions:
        for kind, text, identifier in (
            ("del", "eleven", "11"),
            ("ins", "twelve", "12"),
        ):
            revision = ET.SubElement(
                p,
                w(kind),
                {
                    w("id"): identifier,
                    w("author"): "Reviewer",
                    w("date"): "2026-01-02T03:04:05Z",
                },
            )
            revision.append(word._run(text, deleted=kind == "del"))
    for _ in range(extra_paragraphs):
        paragraph("Distant passage. " * 40)
    section = ET.SubElement(body, w("sectPr"))
    ET.SubElement(section, w("pgSz"), {w("w"): "12240", w("h"): "15840"})
    ET.SubElement(
        section,
        w("pgMar"),
        {
            w("top"): "1440",
            w("bottom"): "1440",
            w("left"): "1440",
            w("right"): "1440",
            w("header"): "720",
            w("footer"): "720",
            w("gutter"): "0",
        },
    )
    styles = ET.Element(w("styles"))
    for name in ("Normal", "Heading1", "Heading2", "ListParagraph"):
        style = ET.SubElement(
            styles, w("style"), {w("type"): "paragraph", w("styleId"): name}
        )
        ET.SubElement(style, w("name"), {w("val"): name})
        if name.startswith("Heading"):
            ET.SubElement(
                ET.SubElement(style, w("pPr")),
                w("outlineLvl"),
                {w("val"): str(int(name[-1]) - 1)},
            )
    types = ET.Element(f"{{{word.CT}}}Types")
    for ext, mime in (
        ("xml", "application/xml"),
        ("rels", "application/vnd.openxmlformats-package.relationships+xml"),
    ):
        ET.SubElement(
            types, f"{{{word.CT}}}Default", {"Extension": ext, "ContentType": mime}
        )
    for part, mime in (
        ("document", "document.main"),
        ("styles", "styles"),
        ("numbering", "numbering"),
    ):
        ET.SubElement(
            types,
            f"{{{word.CT}}}Override",
            {
                "PartName": f"/word/{part}.xml",
                "ContentType": f"application/vnd.openxmlformats-officedocument.wordprocessingml.{mime}+xml",
            },
        )
    rels = ET.Element(f"{{{word.REL}}}Relationships")
    for i, name in enumerate(("styles", "numbering"), 1):
        ET.SubElement(
            rels,
            f"{{{word.REL}}}Relationship",
            {"Id": f"rId{i}", "Type": word.OFFICE_REL + name, "Target": name + ".xml"},
        )
    package_rels = ET.Element(f"{{{word.REL}}}Relationships")
    ET.SubElement(
        package_rels,
        f"{{{word.REL}}}Relationship",
        {
            "Id": "rId1",
            "Type": word.OFFICE_REL + "officeDocument",
            "Target": "word/document.xml",
        },
    )
    parts = {
        "word/document.xml": ET.tostring(root),
        "word/styles.xml": ET.tostring(styles),
        "[Content_Types].xml": ET.tostring(types),
        "word/_rels/document.xml.rels": ET.tostring(rels),
        "_rels/.rels": ET.tostring(package_rels),
        "word/numbering.xml": ET.tostring(ET.Element(w("numbering"))),
        "word/header1.xml": b'<w:hdr xmlns:w="' + word.W.encode() + b'"/>',
        "word/media/image1.png": b"untouched binary\x00\xff",
        "customXml/item1.xml": b"<custom>Keep exact bytes</custom>",
    }
    if comments:
        root_comments = ET.Element(w("comments"))
        c = ET.SubElement(
            root_comments, w("comment"), {w("id"): "7", w("author"): "Editor"}
        )
        ET.SubElement(c, w("p")).append(word._run("Check the definition."))
        parts["word/comments.xml"] = ET.tostring(root_comments)
        ET.SubElement(
            types,
            f"{{{word.CT}}}Override",
            {
                "PartName": "/word/comments.xml",
                "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml",
            },
        )
        ET.SubElement(
            rels,
            f"{{{word.REL}}}Relationship",
            {
                "Id": "rId7",
                "Type": word.OFFICE_REL + "comments",
                "Target": "comments.xml",
            },
        )
        parts["[Content_Types].xml"], parts["word/_rels/document.xml.rels"] = (
            ET.tostring(types),
            ET.tostring(rels),
        )
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.comment = b"original archive comment"
        for name, data in parts.items():
            archive.writestr(name, data)
    return stream.getvalue()


def plan(*edits):
    return {
        "action": "edit",
        "process": "draft",
        "thought": "Updating the document.",
        "summary": "Updated document",
        "edits": list(edits),
        "answer": "",
        "mechanics": "",
        "citations": [],
    }


def answer():
    return {
        "action": "answer",
        "process": "explain",
        "thought": "Reading the payment clause.",
        "summary": "",
        "edits": [],
        "answer": "Payment is due in thirty days [¶4].",
        "mechanics": "The payment clause follows the definition in [¶2].",
        "citations": ["¶4"],
    }


def socratic_answer():
    return {
        "process": "explain",
        "answer": answer()["answer"],
        "mechanics": answer()["mechanics"],
        "citations": ["¶4"],
        "contradictions": [],
        "suggested_edit": None,
    }


class WordSurfaceTests(unittest.TestCase):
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
            word.SURFACE_ADAPTER, include_discovered=False
        )
        registry.__enter__()
        self.addCleanup(registry.__exit__, None, None, None)
        self.path = self.root / "agreement.docx"
        self.original = package()
        self.path.write_bytes(self.original)
        self.model = Mock(return_value=answer())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )
        self.session = sessions.GlassSession(
            core.classify_target(str(self.path)), router=self.router
        )
        self.session.model_router = Mock(return_value=self.router)
        self.addCleanup(self.session.close)
        # A surprise desktop call is a test failure, not a test launch.
        native = patch.object(
            word,
            "run_osascript",
            side_effect=AssertionError("Unexpected live AppleEvent"),
        )
        native.start()
        self.addCleanup(native.stop)

    def execute(self, *edits, instruction="Revise the document", rewrite=False):
        context, _ = self.session.context(self.session.anchor())
        return self.session._execute_plan(
            instruction,
            self.session.anchor(),
            context,
            "word_doc",
            plan(*edits),
            allow_rewrite=rewrite,
        )

    def test_target_anchor_and_citations_preserve_pdf(self):
        for suffix in (".docx", ".pages", ".DOCX"):
            self.assertEqual(core.classify_target("sample" + suffix).kind, "word_doc")
        for spec, expected in (
            ("para:4", {"paragraph": 4}),
            ("p4", {"paragraph": 4}),
            ("¶4", {"paragraph": 4}),
            ("§2.1", {"section": "2.1"}),
            ("sec:2.1", {"section": "2.1"}),
            ("tbl:1:R2C3", {"table": 1, "row": 2, "col": 3}),
            ("para:4:'quote'", {"paragraph": 4, "quote": "quote"}),
        ):
            self.assertEqual(core.parse_anchor_spec("word_doc", spec), expected)
            self.assertEqual(core.parse_anchor_spec("word_block", spec), expected)
        for bad in (
            "para:0",
            "p-1",
            "sec:2.0",
            "tbl:0",
            "tbl:1:R0C1",
            "para:9-2",
            "p. 14",
            "tbl:1junk",
        ):
            with self.assertRaises(core.GlassError):
                word.parse_anchor(bad)
        pills = core.extract_citations(
            "[¶12] [¶12-15] [Para 12] [§2.1] [Section 2.1] [Table 1, R2C3] [p. 14]"
        )
        self.assertEqual(len([p for p in pills if p["kind"] == "word_block"]), 6)
        self.assertEqual(pills[-1]["kind"], "pdf_region")
        self.assertIsNone(word.extract_citation("[p. 14]", "p. 14"))

    def test_index_context_comments_revisions_tables_and_bounds(self):
        doc = word.DocxDocument(self.path)
        self.assertEqual([e["section"] for e in doc.outline], ["1", "1.1"])
        self.assertEqual(word._text(doc.paragraph(5)), "Total: twelve")
        self.assertEqual([r["text"] for r in doc.revisions], ["eleven", "twelve"])
        self.assertEqual(doc.comments[0]["id"], "7")
        self.assertEqual(doc.blocks[1]["comment_ids"], ["7"])
        self.assertTrue(doc.blocks[4]["rows"][0]["header"])
        self.assertEqual(doc.blocks[4]["rows"][1]["cells"][1]["text"], "12")
        snapshot = self.session.inspect("§1.1")["snapshot"]
        self.assertEqual(
            snapshot["artifact_sha256"], hashlib.sha256(self.original).hexdigest()
        )
        self.assertTrue(snapshot["mechanics"]["defined_terms"])
        self.assertTrue(snapshot["mechanics"]["cross_clause_references"])
        for anchor in ("para:99", "tbl:1:R99C1", "para:4:'not present'"):
            with self.assertRaises(core.GlassError):
                self.session.inspect(anchor)
        self.path.write_bytes(package(extra_paragraphs=160))
        context, _ = self.session.context(self.session.anchor("para:2"))
        self.assertTrue(any(b.get("truncated") for b in context["blocks"]))

    def test_direct_operations_preservation_and_byte_exact_undo(self):
        tx = self.execute(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due in ten days.",
            },
            {
                "op": "insert_paragraph",
                "after_paragraph": 4,
                "text": "Contact the office.",
                "style": "Normal",
            },
            {"op": "delete_paragraph", "paragraph": 6},
            {"op": "set_table_cell", "table": 1, "row": 2, "col": 2, "text": "20"},
        )
        doc = word.DocxDocument(self.path)
        self.assertEqual(word._text(doc.paragraph(4)), "Payment is due in ten days.")
        self.assertEqual(word._text(doc.cell(1, 2, 2)), "20")
        before = word.DocxDocument(self.original)
        for name, data in before.parts.items():
            if name != "word/document.xml":
                self.assertEqual(doc.parts[name], data, name)
        self.assertEqual(doc.zip_comment, before.zip_comment)
        self.session.undo(tx["transaction"]["tx_id"])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_native_redlines_for_replace_insert_delete(self):
        self.execute(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due tomorrow.",
                "track_changes": True,
            },
            {
                "op": "insert_paragraph",
                "before_paragraph": 4,
                "text": "Please confirm.",
                "track_changes": True,
            },
            {"op": "delete_paragraph", "paragraph": 3, "track_changes": True},
        )
        doc = word.DocxDocument(self.path)
        paragraph = doc.paragraph(5)
        self.assertEqual(word._text(paragraph), "Payment is due tomorrow.")
        self.assertIsNotNone(paragraph.find("w:del/w:r/w:delText", word.NS))
        self.assertIsNotNone(paragraph.find("w:ins/w:r/w:t", word.NS))
        self.assertIsNotNone(doc.paragraph(3).find("w:pPr/w:rPr/w:del", word.NS))
        self.assertIsNotNone(doc.paragraph(4).find("w:pPr/w:rPr/w:ins", word.NS))
        identifiers = [
            n.get(word.w("id"))
            for n in doc.body.iter()
            if n.tag in {word.w("ins"), word.w("del")}
        ]
        self.assertEqual(len(identifiers), len(set(identifiers)))
        self.assertTrue(
            all(
                r["author"] == word.AUTHOR
                for r in doc.revisions
                if r["id"] not in {"11", "12"}
            )
        )
        self.session.undo()
        self.execute(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due tomorrow.",
                "track_changes": True,
            },
            instruction="Please redline the payment clause",
        )
        self.assertIsNotNone(
            word.DocxDocument(self.path).paragraph(4).find(word.w("ins"))
        )

    def test_comment_wiring_created_once(self):
        self.path.write_bytes(package(comments=False))
        self.execute(
            {"op": "add_comment", "paragraph": 2, "text": "Confirm this definition."},
            {"op": "add_comment", "paragraph": 4, "text": "Confirm the date."},
        )
        doc = word.DocxDocument(self.path)
        self.assertEqual(len(doc.comments), 2)
        overrides = [
            n
            for n in doc.trees["[Content_Types].xml"]
            if n.get("PartName") == "/word/comments.xml"
        ]
        rels = [
            n
            for n in doc.trees["word/_rels/document.xml.rels"]
            if n.get("Type") == word.OFFICE_REL + "comments"
        ]
        self.assertEqual((len(overrides), len(rels)), (1, 1))
        for block in (doc.blocks[1], doc.blocks[3]):
            self.assertEqual(len(block["comment_ids"]), 1)
            paragraph = doc.paragraph(block["paragraph"])
            self.assertEqual(
                paragraph.find("w:r/w:commentReference", word.NS).get(word.w("id")),
                block["comment_ids"][0],
            )

    def test_restyle_units_and_existing_parts(self):
        self.execute(
            {
                "op": "restyle_document",
                "heading_font": "Aptos Display",
                "body_font": "Georgia",
                "accent_hex": "#234567",
                "body_hex": "102030",
                "base_size_pt": 12,
                "line_spacing": 18,
                "page_margin_pt": 36,
            }
        )
        doc = word.DocxDocument(self.path)
        normal = doc.styles["Normal"]
        self.assertEqual(normal.find("w:rPr/w:sz", word.NS).get(word.w("val")), "24")
        self.assertEqual(
            normal.find("w:pPr/w:spacing", word.NS).attrib,
            {word.w("line"): "360", word.w("lineRule"): "exact"},
        )
        self.assertEqual(
            normal.find("w:rPr/w:rFonts", word.NS).get(word.w("ascii")), "Georgia"
        )
        self.assertEqual(
            doc.styles["Heading1"].find("w:rPr/w:color", word.NS).get(word.w("val")),
            "234567",
        )
        self.assertEqual(
            doc.body.find("w:sectPr/w:pgMar", word.NS).get(word.w("left")), "720"
        )
        self.assertEqual(
            doc.parts["word/media/image1.png"],
            word.DocxDocument(self.original).parts["word/media/image1.png"],
        )

    def test_lint_delta_atomic_rejection_and_one_rewrite(self):
        for text in (
            "Payment is due today—please confirm.",
            "We delve into the details.",
        ):
            for op in (
                {"op": "replace_paragraph", "paragraph": 4, "text": text},
                {"op": "add_comment", "paragraph": 4, "text": text},
                {"op": "set_table_cell", "table": 1, "row": 2, "col": 2, "text": text},
            ):
                with self.assertRaisesRegex(core.GlassError, "deai"):
                    self.execute(op)
                self.assertEqual(self.path.read_bytes(), self.original)
                self.assertEqual(self.session.journal.list_transactions(), [])
        self.model.return_value = plan(
            {
                "op": "replace_paragraph",
                "paragraph": 1,
                "text": "Payment is due today. Please confirm.",
            }
        )
        self.execute(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due today—please confirm.",
            },
            rewrite=True,
        )
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(
            word._text(word.DocxDocument(self.path).paragraph(4)),
            "Payment is due today. Please confirm.",
        )

    def test_invalid_plan_protected_structure_and_conflicts(self):
        for edit in (
            {"op": "set_table_cell", "table": True, "row": 1, "col": 1, "text": "x"},
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "x",
                "track_changes": "yes",
            },
            {
                "op": "insert_paragraph",
                "text": "x",
                "before_paragraph": 1,
                "after_paragraph": 2,
            },
            {"op": "restyle_document", "line_spacing": float("nan")},
            {"op": "restyle_document", "body_hex": "<script>"},
            {"op": "missing"},
        ):
            with self.assertRaises(core.GlassError):
                self.execute(edit)
        doc = word.DocxDocument(self.path)
        ET.SubElement(doc.paragraph(4), word.w("drawing"))
        with self.assertRaisesRegex(core.GlassError, "protected"):
            doc.mutate({"op": "replace_paragraph", "paragraph": 4, "text": "x"})
        context, _ = self.session.context(self.session.anchor())
        self.path.write_bytes(package(comments=False))
        with self.assertRaises(core.GlassConflictError):
            self.session._execute_plan(
                "Edit",
                self.session.anchor(),
                context,
                "word_doc",
                plan({"op": "replace_paragraph", "paragraph": 4, "text": "x"}),
            )

    def test_session_ask_interact_apply_checkpoints_export_and_original(self):
        self.model.return_value = socratic_answer()
        self.assertIn("Payment", self.session.ask("When is payment due?")["answer"])
        self.model.return_value = plan(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due in ten days.",
            }
        )
        self.session.interact("Change the payment deadline", select="para:4")
        checkpoint_bytes = self.path.read_bytes()
        checkpoint = self.session.save_checkpoint("Ten days")
        self.model.return_value = plan(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due in five days.",
            }
        )
        self.session.apply("Shorten the deadline", select="para:4")
        export = self.root / "copy.docx"
        self.session.export_copy(export)
        self.assertEqual(export.read_bytes(), self.path.read_bytes())
        cp_id = checkpoint.get("checkpoint", checkpoint)["checkpoint_id"]
        self.session.revert_to(cp_id)
        self.assertEqual(self.path.read_bytes(), checkpoint_bytes)
        self.session.revert_to("original")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_existing_prose_baseline_and_failed_rewrite(self):
        doc = word.DocxDocument(self.path)
        doc.mutate(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Pay today—please confirm.",
            }
        )
        self.path.write_bytes(doc.to_bytes())
        self.execute(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Pay tomorrow—please confirm.",
            }
        )
        before = self.path.read_bytes()
        self.model.return_value = plan(
            {
                "op": "replace_paragraph",
                "paragraph": 1,
                "text": "Pay tomorrow—please confirm—thank you.",
            }
        )
        with self.assertRaisesRegex(core.GlassError, "deai"):
            self.execute(
                {"op": "add_comment", "paragraph": 4, "text": "Check this—please."},
                rewrite=True,
            )
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_namespaces_and_merged_cells_fail_closed(self):
        doc = word.DocxDocument(self.path)
        original_xml = doc.parts["word/document.xml"]
        root = ET.fromstring(original_xml)
        mc = "http://schemas.openxmlformats.org/markup-compatibility/2006"
        root.set(f"{{{mc}}}Ignorable", "w14")
        root.set("xmlns:w14", "http://schemas.microsoft.com/office/word/2010/wordml")
        doc.parts["word/document.xml"] = ET.tostring(root)
        doc.trees["word/document.xml"] = ET.fromstring(doc.parts["word/document.xml"])
        doc.body = doc.trees["word/document.xml"].find(word.w("body"))
        doc.reindex()
        doc.mutate(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": "Payment is due tomorrow.",
            }
        )
        saved = word.DocxDocument(doc.to_bytes())
        self.assertIn(b"xmlns:w14=", saved.parts["word/document.xml"])
        self.assertEqual(
            saved.trees["word/document.xml"].get(f"{{{mc}}}Ignorable"), "w14"
        )
        cell = saved.cell(1, 2, 1)
        ET.SubElement(
            cell.find(word.w("tcPr")), word.w("gridSpan"), {word.w("val"): "2"}
        )
        with self.assertRaisesRegex(core.GlassError, "Merged"):
            saved.mutate(
                {
                    "op": "set_table_cell",
                    "table": 1,
                    "row": 2,
                    "col": 2,
                    "text": "change",
                }
            )

    def test_table_redlines_remain_visible_in_index_and_studio(self):
        doc = word.DocxDocument(self.path)
        paragraph = doc.cell(1, 2, 1).find(word.w("p"))
        deleted = ET.SubElement(
            paragraph, word.w("del"), {word.w("id"): "100", word.w("author"): "Editor"}
        )
        deleted.append(word._run("old table value", deleted=True))
        inserted = ET.SubElement(
            paragraph, word.w("ins"), {word.w("id"): "101", word.w("author"): "Editor"}
        )
        inserted.append(word._run("new table value"))
        doc.changed.add("word/document.xml")
        self.path.write_bytes(doc.to_bytes())
        context = self.session.inspect("tbl:1")["snapshot"]
        self.assertTrue(
            any(
                r.get("table") == 1 and r["kind"] == "del" for r in context["revisions"]
            )
        )
        html = word.studio_state(self.session)["view_html"]
        self.assertIn('<del title="Editor">old table value</del>', html)
        self.assertIn('<ins title="Editor">new table value</ins>', html)

    def test_http_studio_lifecycle_and_escaped_content(self):
        self.model.return_value = socratic_answer()
        doc = word.DocxDocument(self.path)
        doc.mutate(
            {
                "op": "replace_paragraph",
                "paragraph": 4,
                "text": '<script>alert("x")</script>',
            }
        )
        self.path.write_bytes(doc.to_bytes())
        state = word.studio_state(self.session)
        self.assertIn('data-glass-select="para:4"', state["view_html"])
        self.assertIn('data-glass-select="tbl:1:R2C2"', state["view_html"])
        self.assertIn("<ins ", state["view_html"])
        self.assertIn("<del ", state["view_html"])
        self.assertIn("word-comment", state["view_html"])
        self.assertNotIn("<script>alert", state["view_html"])
        with surfaces.SurfaceStudioServer(self.session) as server:
            url = urlsplit(server.url)
            connection = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", "/api/state")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read())["target_kind"], "word_doc")
            connection.request(
                "POST",
                "/api/ask",
                json.dumps({"prompt": "When is payment due?", "select": "para:4"}),
                {"Content-Type": "application/json", "X-Glass-Token": server.token},
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 200, response.read())
        self.assertIsNone(server.server)

    def pages_session(self, path, runner=None):
        session = sessions.GlassSession(
            core.classify_target(str(path)),
            SimpleNamespace(pages_runner=runner),
            router=self.router,
        )
        self.addCleanup(session.close)
        return session

    def test_pages_offline_preview_file_and_directory_are_read_only(self):
        path = self.root / "notes.pages"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(
                "QuickLook/Text.txt", "First paragraph.\nSecond paragraph."
            )
            archive.writestr("Index/Document.iwa", b"opaque")
        bundle = self.root / "bundle.pages"
        (bundle / "QuickLook").mkdir(parents=True)
        (bundle / "QuickLook/Text.txt").write_text("Bundle paragraph.")
        with patch.object(word, "find_mac_app", return_value=None):
            for target in (path, bundle):
                session = self.pages_session(target)
                context, _ = session.context(session.anchor())
                self.assertFalse(context["editable"])
                self.assertIn("may be stale", context["source"])
                before = word._package_sha(target)
                with self.assertRaisesRegex(core.GlassError, "Offline .iwa"):
                    session._execute_plan(
                        "Edit",
                        session.anchor(),
                        context,
                        "word_doc",
                        plan(
                            {
                                "op": "replace_paragraph",
                                "paragraph": 1,
                                "text": "Updated.",
                            }
                        ),
                    )
                self.assertEqual(word._package_sha(target), before)
        opaque = self.root / "opaque.pages"
        with zipfile.ZipFile(opaque, "w") as archive:
            archive.writestr("Index/Document.iwa", b"opaque")
        with patch.object(word, "find_mac_app", return_value=None):
            session = self.pages_session(opaque)
            with self.assertRaisesRegex(core.GlassError, "no readable preview"):
                session.inspect()

    def test_pages_injected_native_candidate_verify_publish_and_undo(self):
        path = self.root / "native.pages"

        def write(path, state):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("fixture.json", json.dumps(state))
                archive.writestr("Index/Document.iwa", b"native boundary fixture")

        def read(path):
            with zipfile.ZipFile(path) as archive:
                return json.loads(archive.read("fixture.json"))

        calls = []

        def runner(script, argv):
            calls.append((script, argv))
            if script == word.PAGES_CLOSE_SCRIPT:
                return "closed"
            state = read(argv[0])
            if script == word.PAGES_INSPECT_SCRIPT:
                return json.dumps(state)
            self.assertEqual(script, word.PAGES_EDIT_SCRIPT)
            self.assertNotEqual(Path(argv[0]), path)
            op, index, text = argv[1], int(argv[2]) - 1, argv[3]
            if op == "replace_paragraph":
                state["paragraphs"][index] = text
            elif op.startswith("insert_"):
                state["paragraphs"].insert(index + int(op == "insert_after"), text)
            elif op == "delete_paragraph":
                del state["paragraphs"][index]
            elif op == "set_table_cell":
                ti, ri, ci = (int(v) - 1 for v in argv[4:7])
                state["tables"][ti][ri][ci] = text
            write(argv[0], state)
            return "saved"

        write(
            path,
            {
                "paragraphs": ["First paragraph.", "Second paragraph."],
                "tables": [[["A", "B"], ["C", "D"]]],
            },
        )
        original = path.read_bytes()
        session = self.pages_session(path, runner)
        context, _ = session.context(session.anchor())
        result = session._execute_plan(
            "Edit",
            session.anchor(),
            context,
            "word_doc",
            plan(
                {
                    "op": "replace_paragraph",
                    "paragraph": 1,
                    "text": "Revised paragraph.",
                },
                {
                    "op": "insert_paragraph",
                    "after_paragraph": 1,
                    "text": "New paragraph.",
                },
                {"op": "delete_paragraph", "paragraph": 3},
                {
                    "op": "set_table_cell",
                    "table": 1,
                    "row": 2,
                    "col": 2,
                    "text": "Changed",
                },
            ),
        )
        self.assertEqual(
            read(path)["paragraphs"], ["Revised paragraph.", "New paragraph."]
        )
        self.assertEqual(read(path)["tables"][0][1][1], "Changed")
        session.undo(result["transaction"]["tx_id"])
        self.assertEqual(path.read_bytes(), original)
        context, _ = session.context(session.anchor())
        count = len(calls)
        with self.assertRaisesRegex(core.GlassError, "tracked changes"):
            session._execute_plan(
                "Please redline this",
                session.anchor(),
                context,
                "word_doc",
                plan(
                    {
                        "op": "replace_paragraph",
                        "paragraph": 1,
                        "text": "New",
                        "track_changes": True,
                    }
                ),
            )
        self.assertEqual(len(calls), count)

    def test_typed_redline_intent_and_negation_through_session(self):
        for tracked, prompt in (
            (True, "Please propose edits to the payment clause"),
            (False, "Do not track changes; replace the payment deadline"),
        ):
            self.model.return_value = plan(
                {
                    "op": "replace_paragraph",
                    "paragraph": 4,
                    "text": "Payment is due tomorrow.",
                    "track_changes": tracked,
                }
            )
            self.session.apply(prompt, select="para:4")
            paragraph = word.DocxDocument(self.path).paragraph(4)
            self.assertEqual(paragraph.find(word.w("ins")) is not None, tracked)
            self.session.undo()
        self.assertIn("sole authority", word.GRAMMAR)
        self.assertIn("negation", word.GRAMMAR)

    def test_pages_quicklook_pdf_preview_uses_real_headless_extraction(self):
        from test_glass_pdf import fixture as pdf_fixture

        preview = self.root / "preview.pdf"
        pdf_fixture(
            preview, pages=[["Readable Pages preview", "Payment is due Friday."]]
        )
        path = self.root / "preview.pages"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("QuickLook/Preview.pdf", preview.read_bytes())
            archive.writestr("Index/Document.iwa", b"opaque")
        with patch.object(word, "find_mac_app", return_value=None):
            context = self.pages_session(path).inspect()["snapshot"]
        self.assertIn("QuickLook PDF", context["source"])
        self.assertTrue(
            any("Payment is due Friday" in b["text"] for b in context["blocks"])
        )

    def test_pages_bundle_does_not_call_native_autosave_even_when_installed(self):
        path = self.root / "legacy.pages"
        path.mkdir()
        (path / "preview.txt").write_text("Read-only bundle.")
        native = Mock(side_effect=AssertionError("Bundle inspection must not autosave"))
        session = self.pages_session(path, native)
        self.assertFalse(session.inspect()["snapshot"]["editable"])
        native.assert_not_called()

    def test_candidate_failure_leaves_original_and_history_unchanged(self):
        with self.assertRaisesRegex(core.GlassError, "Unknown paragraph style"):
            self.execute(
                {
                    "op": "replace_paragraph",
                    "paragraph": 4,
                    "text": "First valid edit.",
                },
                {
                    "op": "insert_paragraph",
                    "before_paragraph": 1,
                    "text": "Second edit.",
                    "style": "MissingStyle",
                },
            )
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.session.journal.list_transactions(), [])

    def test_native_adapters_target_flush_selection_navigation_reload(self):
        for adapter_type in (word.WordDesktopAdapter, word.PagesDesktopAdapter):
            app = adapter_type.app_name
            responses = {
                "probe": "agreement.docx\n10\n20\n810\n920",
                "flush": "saved",
                "selection": "4\nPayment is due",
                "navigate": "selected",
                "reload": "agreement.docx\n10\n20\n810\n920",
            }
            runner = Mock(side_effect=lambda script, argv: responses[argv[1]])
            windows = Mock(
                return_value=[
                    {
                        "window_id": 20,
                        "pid": 123,
                        "owner_name": app,
                        "title": "agreement.docx",
                        "bounds": {"x": 10, "y": 20, "width": 800, "height": 900},
                    }
                ]
            )
            launcher = Mock()
            adapter = adapter_type(
                app_finder=lambda: Path("/Applications") / (app + ".app"),
                osascript_runner=runner,
                window_lister=windows,
                app_launcher=launcher,
            )
            with patch.object(word.sys, "platform", "darwin"):
                target = adapter.open_and_target(self.path)
            launcher.assert_not_called()
            self.assertEqual(target.window_id, 20)
            self.assertTrue(adapter.flush_unsaved_changes(target, self.path))
            if adapter_type is word.WordDesktopAdapter:
                self.assertEqual(
                    adapter.read_selection(target, self.path)["locator"]["paragraph"], 4
                )
                responses["selection"] = "4\n"
                self.assertEqual(
                    adapter.read_selection(target, self.path)["locator"],
                    {"paragraph": 4},
                )
                self.assertTrue(adapter.navigate_citation(target, self.path, "[§1.1]"))
                self.assertEqual(runner.call_args.args[1][-1], "3")
                self.assertFalse(
                    adapter.navigate_citation(target, self.path, "[p. 14]")
                )
            else:
                self.assertIsNone(adapter.read_selection(target, self.path))
                self.assertFalse(adapter.navigate_citation(target, self.path, "[¶4]"))
            self.assertEqual(
                adapter.reload_from_disk(target, self.path).bounds["x"], 10
            )
            responses["flush"] = "missing"
            with self.assertRaisesRegex(core.GlassError, "acknowledgement"):
                adapter.flush_unsaved_changes(target, self.path)
            windows.return_value *= 2
            with (
                patch.object(word.sys, "platform", "darwin"),
                self.assertRaisesRegex(core.GlassError, "unambiguous"),
            ):
                adapter.open_and_target(self.path)

    def test_native_launch_is_injected_and_timeout_is_explicit(self):
        runner = Mock(return_value="missing")
        launcher = Mock()
        adapter = word.WordDesktopAdapter(
            app_finder=lambda: Path("/Applications/Microsoft Word.app"),
            osascript_runner=runner,
            app_launcher=launcher,
            open_timeout=0,
        )
        with (
            patch.object(word.sys, "platform", "darwin"),
            self.assertRaisesRegex(core.GlassError, "Timed out"),
        ):
            adapter.open_and_target(self.path)
        launcher.assert_called_once()
        self.assertNotIn(str(self.path), runner.call_args.args[0])
        self.assertEqual(runner.call_args.args[1][0], str(self.path.resolve()))

    @unittest.skipUnless(
        sys.platform == "darwin"
        and Path("/Applications/Microsoft Word.app").is_dir()
        and Path("/Applications/Pages.app").is_dir(),
        "Word and Pages scripting dictionaries are required for compile-only checks",
    )
    def test_applescripts_compile_without_executing_apps(self):
        for name in (
            "WORD_COMPANION_SCRIPT",
            "PAGES_COMPANION_SCRIPT",
            "PAGES_INSPECT_SCRIPT",
            "PAGES_EDIT_SCRIPT",
            "PAGES_CLOSE_SCRIPT",
        ):
            with self.subTest(script=name):
                result = subprocess.run(
                    ["osacompile", "-o", str(self.root / (name + ".scpt"))],
                    input=getattr(word, name),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

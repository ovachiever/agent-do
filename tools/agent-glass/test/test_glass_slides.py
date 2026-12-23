"""Real OOXML and loopback sessions; native calls and model replies are fixtures."""

from base64 import b64decode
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
import uuid
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET
import zipfile

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import glass_core as core  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402
from surfaces import slides as s  # noqa: E402


def fixture():
    """Two ordered slides (slide2 before slide1), a table, group, image and notes."""
    members = {}
    pres = ET.Element(s.q("p:presentation"))
    ids = s.sub(pres, "p:sldIdLst")
    for n in (2, 1):
        ET.SubElement(ids, s.q("p:sldId"), {"id": str(255 + n), s.q("r:id"): f"rId{n}"})
    s.sub(pres, "p:sldSz", cx=720 * s.EMU, cy=405 * s.EMU)
    s.sub(pres, "p:notesSz", cx=540 * s.EMU, cy=720 * s.EMU)
    s.sub(s.sub(s.sub(pres, "p:defaultTextStyle"), "a:lvl1pPr"), "a:defRPr", sz=1800)
    members["ppt/presentation.xml"] = s.dump(pres)
    rels = ET.Element(s.q("rel:Relationships"))
    for n in (1, 2):
        s.sub(
            rels,
            "rel:Relationship",
            Id=f"rId{n}",
            Type=s.REL + "slide",
            Target=f"slides/slide{n}.xml",
        )
    s.sub(
        rels,
        "rel:Relationship",
        Id="rId3",
        Type=s.REL + "slideMaster",
        Target="slideMasters/slideMaster1.xml",
    )
    members["ppt/_rels/presentation.xml.rels"] = s.dump(rels)
    for n in (1, 2):
        root = ET.Element(s.q("p:sld"))
        tree = s.empty_tree(s.sub(root, "p:cSld"))
        s.new_shape(
            tree,
            2,
            {
                "role": "title",
                "text": f"Revenue {n}",
                "x_pt": 30,
                "y_pt": 20,
                "width_pt": 660,
                "height_pt": 70,
                "font_size_pt": 28,
            },
        )
        s.new_shape(
            tree,
            3,
            {
                "role": "body",
                "text": "Sales increased.",
                "x_pt": 30,
                "y_pt": 100,
                "width_pt": 660,
                "height_pt": 100,
                "font_size_pt": 18,
            },
        )
        if n == 2:
            frame = s.sub(tree, "p:graphicFrame")
            nv = s.sub(frame, "p:nvGraphicFramePr")
            s.sub(nv, "p:cNvPr", id=4, name="Metrics")
            s.sub(nv, "p:cNvGraphicFramePr")
            s.sub(nv, "p:nvPr")
            xf = s.sub(frame, "p:xfrm")
            s.sub(xf, "a:off", x=30 * s.EMU, y=220 * s.EMU)
            s.sub(xf, "a:ext", cx=400 * s.EMU, cy=100 * s.EMU)
            table = s.sub(
                s.sub(
                    s.sub(frame, "a:graphic"), "a:graphicData", uri=s.NS["a"] + "/table"
                ),
                "a:tbl",
            )
            s.sub(table, "a:tblPr")
            grid = s.sub(table, "a:tblGrid")
            for _ in range(2):
                s.sub(grid, "a:gridCol", w=200 * s.EMU)
            for values in (("Year", "Sales"), ("2026", "120")):
                row = s.sub(table, "a:tr", h=50 * s.EMU)
                for value in values:
                    cell = s.sub(row, "a:tc")
                    body = s.sub(cell, "a:txBody")
                    s.sub(body, "a:bodyPr")
                    s.sub(body, "a:lstStyle")
                    s.replace_text(body, value)
                    s.sub(cell, "a:tcPr")
            group = s.sub(tree, "p:grpSp")
            nv = s.sub(group, "p:nvGrpSpPr")
            s.sub(nv, "p:cNvPr", id=5, name="Group")
            s.sub(nv, "p:cNvGrpSpPr")
            s.sub(nv, "p:nvPr")
            xf = s.sub(s.sub(group, "p:grpSpPr"), "a:xfrm")
            for tag, attrs in (
                ("a:off", {"x": 0, "y": 0}),
                ("a:ext", {"cx": 720 * s.EMU, "cy": 405 * s.EMU}),
                ("a:chOff", {"x": 0, "y": 0}),
                ("a:chExt", {"cx": 720 * s.EMU, "cy": 405 * s.EMU}),
            ):
                s.sub(xf, tag, **attrs)
            s.new_shape(
                group,
                6,
                {
                    "role": "caption",
                    "text": "Reviewed",
                    "x_pt": 440,
                    "y_pt": 220,
                    "width_pt": 200,
                    "height_pt": 50,
                },
            )
            pic = s.sub(tree, "p:pic")
            nv = s.sub(pic, "p:nvPicPr")
            s.sub(nv, "p:cNvPr", id=7, name="Logo")
            s.sub(nv, "p:cNvPicPr")
            s.sub(nv, "p:nvPr")
            blip = s.sub(s.sub(pic, "p:blipFill"), "a:blip")
            blip.set(s.q("r:embed"), "rId3")
            s.sub(s.sub(pic.find("p:blipFill", s.NS), "a:stretch"), "a:fillRect")
            xf = s.sub(s.sub(pic, "p:spPr"), "a:xfrm")
            s.sub(xf, "a:off", x=620 * s.EMU, y=330 * s.EMU)
            s.sub(xf, "a:ext", cx=60 * s.EMU, cy=40 * s.EMU)
        s.sub(s.sub(root, "p:clrMapOvr"), "a:masterClrMapping")
        members[f"ppt/slides/slide{n}.xml"] = s.dump(root)
        rels = ET.Element(s.q("rel:Relationships"))
        s.sub(
            rels,
            "rel:Relationship",
            Id="rId1",
            Type=s.REL + "slideLayout",
            Target="../slideLayouts/slideLayout1.xml",
        )
        if n == 2:
            s.sub(
                rels,
                "rel:Relationship",
                Id="rId3",
                Type=s.REL + "image",
                Target="../media/image1.png",
            )
        members[f"ppt/slides/_rels/slide{n}.xml.rels"] = s.dump(rels)
    layout = ET.Element(s.q("p:sldLayout"), {"type": "blank"})
    s.empty_tree(s.sub(layout, "p:cSld"))
    s.sub(s.sub(layout, "p:clrMapOvr"), "a:masterClrMapping")
    members["ppt/slideLayouts/slideLayout1.xml"] = s.dump(layout)
    master = ET.Element(s.q("p:sldMaster"))
    s.empty_tree(s.sub(master, "p:cSld"))
    s.sub(
        master,
        "p:clrMap",
        bg1="lt1",
        tx1="dk1",
        bg2="lt2",
        tx2="dk2",
        accent1="accent1",
        accent2="accent2",
        accent3="accent3",
        accent4="accent4",
        accent5="accent5",
        accent6="accent6",
        hlink="hlink",
        folHlink="folHlink",
    )
    lid = s.sub(s.sub(master, "p:sldLayoutIdLst"), "p:sldLayoutId", id="2147483649")
    lid.set(s.q("r:id"), "rId1")
    members["ppt/slideMasters/slideMaster1.xml"] = s.dump(master)
    for part, target, kind in (
        (
            "ppt/slideLayouts/slideLayout1.xml",
            "../slideMasters/slideMaster1.xml",
            "slideMaster",
        ),
        (
            "ppt/slideMasters/slideMaster1.xml",
            "../slideLayouts/slideLayout1.xml",
            "slideLayout",
        ),
    ):
        r = ET.Element(s.q("rel:Relationships"))
        s.sub(r, "rel:Relationship", Id="rId1", Type=s.REL + kind, Target=target)
        members[s.rel_path(part)] = s.dump(r)
    root_rels = ET.Element(s.q("rel:Relationships"))
    s.sub(
        root_rels,
        "rel:Relationship",
        Id="rId1",
        Type=s.REL + "officeDocument",
        Target="ppt/presentation.xml",
    )
    members["_rels/.rels"] = s.dump(root_rels)
    ct = ET.Element(s.q("ct:Types"))
    s.sub(
        ct,
        "ct:Default",
        Extension="rels",
        ContentType="application/vnd.openxmlformats-package.relationships+xml",
    )
    s.sub(ct, "ct:Default", Extension="xml", ContentType="application/xml")
    s.sub(ct, "ct:Default", Extension="png", ContentType="image/png")
    for part, kind in (
        ("ppt/presentation.xml", "presentation.main"),
        ("ppt/slides/slide1.xml", "slide"),
        ("ppt/slides/slide2.xml", "slide"),
        ("ppt/slideLayouts/slideLayout1.xml", "slideLayout"),
        ("ppt/slideMasters/slideMaster1.xml", "slideMaster"),
    ):
        s.sub(
            ct,
            "ct:Override",
            PartName="/" + part,
            ContentType="application/vnd.openxmlformats-officedocument.presentationml."
            + kind
            + "+xml",
        )
    members["[Content_Types].xml"] = s.dump(ct)
    members["ppt/media/image1.png"] = b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    )
    members["custom/opaque.bin"] = bytes(range(256))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.comment = b"Preserve this archive comment"
        for key, value in members.items():
            archive.writestr(key, value)
    deck = s.PptxDeck(buffer.getvalue())
    deck.mutate(
        {"op": "set_speaker_notes", "slide": 1, "text": "Discuss the sales figures."}
    )
    return deck.package.bytes()


def plan(*edits):
    return {
        "action": "edit",
        "process": "draft",
        "thought": "Updating the slide.",
        "summary": "Updated slide",
        "edits": list(edits),
        "answer": "",
        "mechanics": "",
        "citations": [],
    }


def answer():
    return {
        "action": "answer",
        "process": "explain",
        "thought": "Reading the deck.",
        "summary": "",
        "edits": [],
        "answer": "Sales increased [Slide 1].",
        "mechanics": "Read the first slide.",
        "citations": ["Slide 1"],
    }


class SlidesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        scope = surfaces.temporary_surfaces(s.SURFACE_ADAPTER, include_discovered=False)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.path = self.root / "sales.pptx"
        self.original = fixture()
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
        # Any accidental native or model integration is a test failure.
        for name in ("run_osascript", "launch_mac_app", "list_cg_windows"):
            guard = patch.object(
                s, name, side_effect=AssertionError("No live desktop calls")
            )
            guard.start()
            self.addCleanup(guard.stop)

    def edit(self, *ops):
        self.model.return_value = plan(*ops)
        return self.session.apply("Update the deck")

    def deck(self):
        return s.PptxDeck(self.path.read_bytes())

    def test_targets_anchors_and_citations(self):
        for name in ("deck.pptx", "deck.PPTX", "deck.key"):
            self.assertEqual(core.classify_target(str(self.root / name)).kind, "slides")
        for spec, loc in (
            ("s2", {"slide": 2}),
            ("slide:3", {"slide": 3}),
            ("s2:#4", {"slide": 2, "shape_id": 4}),
            ("s1:notes", {"slide": 1, "notes": True}),
            ("s2:'Revenue'", {"slide": 2, "quote": "Revenue"}),
            ("s1:shape:Title 1", {"slide": 1, "shape": "Title 1"}),
        ):
            self.assertEqual(s.parse_anchor(spec), loc)
        for spec in (
            "s0",
            "s-1",
            "s2:#0",
            "s2:",
            "s2:shape:",
            "s2:''",
            "s2:'oops",
            "s2junk",
        ):
            with self.assertRaises(core.GlassError, msg=spec):
                s.parse_anchor(spec)
        for token, loc in (
            ("[Slide 4]", {"slide": 4}),
            ("[Slides 2-5]", {"slides": [2, 3, 4, 5]}),
            ("[s4]", {"slide": 4}),
            ("[Slide 4: Notes]", {"notes": True}),
            ("[Slide 4 · Title 1]", {"shape": "Title 1"}),
        ):
            pill = s.extract_citation(token, token)
            self.assertEqual(pill.kind, "slide_shape")
            for k, v in loc.items():
                self.assertEqual(pill.locator[k], v)
        for token in ("[Slide 0]", "[Slides 6-4]", "[Page 1]"):
            self.assertIsNone(s.extract_citation(token, token))
        self.assertEqual(self.session.anchor().label, "Whole deck")
        self.assertEqual(len(core.extract_citations("See [Slide 1].", [])), 1)

    def test_index_order_geometry_shapes_tables_notes(self):
        deck = self.deck()
        self.assertEqual(deck.parts, ["ppt/slides/slide2.xml", "ppt/slides/slide1.xml"])
        self.assertEqual((deck.width, deck.height), (720, 405))
        slide = deck.slides[0]
        self.assertEqual(slide["title"], "Revenue 2")
        self.assertEqual(slide["notes"], "Discuss the sales figures.")
        self.assertEqual(
            [p["kind"] for p in slide["shapes"]],
            ["sp", "sp", "graphicFrame", "grpSp", "sp", "pic"],
        )
        self.assertEqual(slide["shapes"][0]["box"]["x_pt"], 30)
        self.assertEqual(
            slide["shapes"][2]["rows"], [["Year", "Sales"], ["2026", "120"]]
        )
        self.assertEqual(deck.package.bytes(), self.original)
        context = self.session.inspect("s1:notes")["snapshot"]
        self.assertEqual(context["slide_count"], 2)
        self.assertEqual(len(context["slides"]), 1)
        self.assertTrue(context["outline"][0]["has_notes"])
        self.assertEqual(
            context["artifact_sha256"], hashlib.sha256(self.original).hexdigest()
        )
        with self.assertRaises(core.GlassError):
            self.session.inspect("s4")

    def test_surgical_text_styling_notes_table_and_preservation(self):
        self.edit(
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "Sales **grew**.\nCosts fell.",
            },
            {
                "op": "set_table_cell",
                "slide": 1,
                "shape_name": "Metrics",
                "row": 2,
                "col": 2,
                "text": "140",
            },
            {"op": "set_speaker_notes", "slide": 2, "text": "Check the source."},
        )
        deck = self.deck()
        shape = deck.slides[0]["shapes"][1]
        self.assertEqual(shape["text"], "Sales grew.\nCosts fell.")
        self.assertTrue(
            next(r for r in shape["paragraphs"][0]["runs"] if r["text"] == "grew")[
                "bold"
            ]
        )
        self.assertEqual(shape["paragraphs"][0]["runs"][0]["font_size_pt"], 18)
        self.assertEqual(deck.slides[0]["shapes"][2]["rows"][1][1], "140")
        self.assertEqual(deck.slides[1]["notes"], "Check the source.")
        old = s.Package(self.original)
        for name in (
            "custom/opaque.bin",
            "ppt/media/image1.png",
            "ppt/slideMasters/slideMaster1.xml",
            "ppt/slideLayouts/slideLayout1.xml",
        ):
            self.assertEqual(old.members[name], deck.package.members[name])
        self.assertEqual(deck.package.comment, old.comment)
        self.session.undo()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_structural_edits_and_redesign(self):
        self.edit(
            {
                "op": "add_slide",
                "at": 2,
                "title": "Next quarter",
                "bullets": ["Review sales", "Set targets"],
            }
        )
        self.assertEqual(
            [x["title"] for x in self.deck().slides],
            ["Revenue 2", "Next quarter", "Revenue 1"],
        )
        self.edit(
            {"op": "reorder_slides", "order": [3, 1, 2]},
            {"op": "delete_slides", "slides": [2]},
        )
        self.assertEqual(
            [x["title"] for x in self.deck().slides], ["Revenue 1", "Next quarter"]
        )
        elements = [
            {
                "role": "card",
                "x_pt": 30,
                "y_pt": 30,
                "width_pt": 300,
                "height_pt": 160,
                "text": "Sales grew.",
                "fill_hex": "FFFFFF",
                "text_hex": "172B4D",
                "border_hex": "334455",
                "font_size_pt": 24,
                "bold": True,
                "align": "center",
            },
            {
                "role": "title",
                "x_pt": 360,
                "y_pt": 30,
                "width_pt": 300,
                "height_pt": 160,
                "text": "Next steps",
                "font_size_pt": 24,
            },
        ]
        self.edit(
            {
                "op": "redesign_slide",
                "slide": 1,
                "background_hex": "E4EAF1",
                "elements": elements,
            }
        )
        deck = self.deck()
        self.assertEqual(deck.slides[0]["background_hex"], "E4EAF1")
        root = deck.package.root(deck.parts[0])
        self.assertEqual(root.find(".//a:prstGeom", s.NS).get("prst"), "roundRect")
        self.assertEqual(len(deck.slides[0]["shapes"]), 2)
        for part in deck.parts:
            ET.fromstring(deck.package.members[part])

    def test_gates_leave_artifact_and_history_unchanged(self):
        base = {
            "role": "card",
            "x_pt": 30,
            "y_pt": 30,
            "width_pt": 300,
            "height_pt": 160,
            "text": "Sales grew.",
        }
        invalid = [
            {"op": "replace_shape_text", "slide": 1, "shape_id": 3, "text": "A" * 5000},
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "We delve into sales.",
            },
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "Sales—grew.",
            },
            {"op": "replace_shape_text", "slide": 1, "quote": "", "text": "Sales"},
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "shape_name": "body",
                "text": "Sales",
            },
            {
                "op": "set_table_cell",
                "slide": 1,
                "shape_id": 4,
                "row": 0,
                "col": 1,
                "text": "5",
            },
            {"op": "reorder_slides", "order": [1, 1]},
            {"op": "delete_slides", "slides": [1, 2]},
            {"op": "redesign_slide", "slide": 1, "elements": [{**base, "x_pt": 700}]},
            {
                "op": "redesign_slide",
                "slide": 1,
                "elements": [{**base, "width_pt": float("nan")}],
            },
            {"op": "redesign_slide", "slide": 1, "elements": [base, base]},
            {
                "op": "redesign_slide",
                "slide": 1,
                "elements": [{**base, "fill_hex": "FFFFFF", "text_hex": "EEEEEE"}],
            },
        ]
        for op in invalid:
            with self.subTest(op=op["op"]):
                with self.assertRaises(core.GlassError):
                    self.edit(op)
                self.assertEqual(self.path.read_bytes(), self.original)
                self.assertEqual(self.session.journal.list_transactions(), [])

    def test_session_answer_interact_checkpoint_export_and_external_conflict(self):
        self.model.return_value = {
            "process": "explain",
            "answer": "Sales increased [Slide 1].",
            "mechanics": "Read the slide.",
            "citations": ["Slide 1"],
            "contradictions": [],
            "suggested_edit": None,
        }
        self.assertIn("Sales increased", self.session.ask("Explain")["answer"])
        self.model.return_value = plan(
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "Sales grew.",
            }
        )
        result = self.session.interact("Update sales")
        self.assertIn("transaction", result)
        edited = self.path.read_bytes()
        checkpoint = self.session.save_checkpoint("Reviewed")["checkpoint"][
            "checkpoint_id"
        ]
        self.edit({"op": "set_speaker_notes", "slide": 1, "text": "Review costs."})
        self.session.revert_to(checkpoint)
        self.assertEqual(self.path.read_bytes(), edited)
        dest = self.root / "copy.pptx"
        self.session.export_copy(dest, source_id="original")
        self.assertEqual(dest.read_bytes(), self.original)
        self.session.revert_to("original")
        self.assertEqual(self.path.read_bytes(), self.original)

        def conflict(*args, **kwargs):
            self.path.write_bytes(b"outside edit")
            return plan({"op": "set_speaker_notes", "slide": 1, "text": "Notes"})

        self.model.side_effect = conflict
        with self.assertRaises(core.GlassConflictError):
            self.session.apply("Edit")
        self.assertEqual(self.path.read_bytes(), b"outside edit")

    def test_selective_undo_rebases_later_snapshot(self):
        first = self.edit(
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "First edit.",
            }
        )["transaction"]["tx_id"]
        self.edit(
            {
                "op": "replace_shape_text",
                "slide": 2,
                "shape_id": 3,
                "text": "Second edit.",
            }
        )
        self.session.undo(first)
        self.assertEqual(self.deck().slides[0]["shapes"][1]["text"], "Sales increased.")
        self.assertEqual(self.deck().slides[1]["shapes"][1]["text"], "Second edit.")
        self.session.undo()
        self.assertEqual(self.path.read_bytes(), self.original)
        first = self.edit(
            {"op": "replace_shape_text", "slide": 1, "shape_id": 3, "text": "First."}
        )["transaction"]["tx_id"]
        self.edit(
            {"op": "replace_shape_text", "slide": 1, "shape_id": 2, "text": "Title"}
        )
        self.session.undo(first)
        self.assertEqual(self.deck().slides[0]["shapes"][1]["text"], "Sales increased.")
        self.assertEqual(self.deck().slides[0]["title"], "Title")
        self.session.undo()
        self.assertEqual(self.path.read_bytes(), self.original)
        first = self.edit(
            {"op": "replace_shape_text", "slide": 1, "shape_id": 3, "text": "First."}
        )["transaction"]["tx_id"]
        self.edit(
            {"op": "replace_shape_text", "slide": 1, "shape_id": 3, "text": "Second."}
        )
        before = self.path.read_bytes()
        with self.assertRaises(core.GlassConflictError):
            self.session.undo(first)
        self.assertEqual(self.path.read_bytes(), before)

    def request(self, server, method, path, payload=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server.server_port, timeout=10
        )
        headers = {"Content-Type": "application/json", "X-Glass-Token": server.token}
        conn.request(
            method, path, json.dumps(payload) if payload is not None else None, headers
        )
        response = conn.getresponse()
        status, value = response.status, json.loads(response.read())
        conn.close()
        return status, value

    def test_loopback_state_interact_and_undo(self):
        with surfaces.SurfaceStudioServer(self.session) as server:
            code, state = self.request(server, "GET", "/api/state")
            self.assertEqual(code, 200)
            self.assertIn('data-glass-select="s1:#2"', state["surface"]["view_html"])
            self.assertIn('data-glass-select="s1:notes"', state["surface"]["view_html"])
            self.assertEqual(
                self.request(
                    server,
                    "POST",
                    "/api/interact",
                    {"prompt": "Explain", "select": "s1"},
                )[0],
                200,
            )
            self.model.return_value = plan(
                {
                    "op": "replace_shape_text",
                    "slide": 1,
                    "shape_id": 3,
                    "text": "Sales grew.",
                }
            )
            code, result = self.request(
                server, "POST", "/api/interact", {"prompt": "Update", "select": "s1:#3"}
            )
            self.assertEqual(code, 200, result)
            self.assertEqual(
                self.request(
                    server,
                    "POST",
                    "/api/undo",
                    {"transaction_id": result["transaction"]["tx_id"]},
                )[0],
                200,
            )
            self.assertEqual(self.path.read_bytes(), self.original)

    def test_studio_escapes_content_and_scripts_parse(self):
        self.edit(
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "<script>x</script>",
            }
        )
        state = s.studio_state(self.session)
        self.assertNotIn("<script>x</script>", state["view_html"])
        self.assertIn("&lt;script&gt;", state["view_html"])
        for source in (s.STUDIO_SCRIPT, s.KEYNOTE_PROGRAM, s.POWERPOINT_PROGRAM):
            result = subprocess.run(
                ["node", "--check"], input=source, text=True, capture_output=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_native_adapters_mocked_exact_path_selection_navigation_reload(self):
        for cls, owner in (
            (s.PowerPointDesktopAdapter, "Microsoft PowerPoint"),
            (s.KeynoteDesktopAdapter, "Keynote"),
        ):
            calls = []

            def runner(script, argv):
                calls.append((script, argv))
                return json.dumps(
                    {
                        "probe": {"open": True},
                        "open": {"name": "sales.pptx"},
                        "selection": {"slide": 2, "shape": "body"},
                        "navigate": {"selected": True},
                        "flush": {"saved": True},
                        "reload": {"name": "sales.pptx"},
                    }[argv[1]]
                )

            window = {
                "window_id": 7,
                "pid": 11,
                "owner_name": owner,
                "title": "sales.pptx",
                "bounds": {"x": 20, "y": 30, "width": 900, "height": 700},
            }
            adapter = cls(
                app_finder=lambda: Path("/fake/app"),
                osascript_runner=runner,
                window_lister=lambda: [window],
                app_launcher=Mock(side_effect=AssertionError("No launches")),
            )
            with patch.object(s.sys, "platform", "darwin"):
                target = adapter.open_and_target(self.path)
            selected = adapter.read_selection(target, self.path)
            self.assertEqual(selected["locator"], {"slide": 2, "shape": "body"})
            self.assertEqual(
                adapter.selection_anchor(self.session, None, selected).locator,
                {"slide": 2, "shape": "body"},
            )
            self.assertTrue(adapter.flush_unsaved_changes(target, self.path))
            self.assertTrue(adapter.navigate_citation(target, self.path, "[Slide 2]"))
            self.assertFalse(adapter.navigate_citation(target, self.path, "[Page 2]"))
            self.assertEqual(
                adapter.reload_from_disk(target, self.path).bounds, target.bounds
            )
            self.assertTrue(
                all(call[1][0] == str(self.path.resolve()) for call in calls)
            )
            self.assertTrue(all(str(self.path) not in call[0] for call in calls))
            adapter.windows = lambda: [window, {**window, "window_id": 8}]
            with self.assertRaises(core.GlassError):
                adapter.target(self.path, {"name": "sales.pptx"})

    def test_backend_routing(self):
        with (
            patch.object(s.PowerPointDesktopAdapter, "is_available", return_value=True),
            patch.object(s.KeynoteDesktopAdapter, "is_available", return_value=True),
        ):
            self.assertIsInstance(
                s.desktop_adapter_factory(self.session, None),
                s.PowerPointDesktopAdapter,
            )
            with patch.dict(os.environ, {"AGENT_DO_GLASS_BACKEND": "web"}):
                self.assertIsNone(s.desktop_adapter_factory(self.session, None))
            with patch.dict(os.environ, {"AGENT_DO_GLASS_SLIDES_APP": "keynote"}):
                self.assertIsInstance(
                    s.desktop_adapter_factory(self.session, None),
                    s.KeynoteDesktopAdapter,
                )
        with (
            patch.object(
                s.PowerPointDesktopAdapter, "is_available", return_value=False
            ),
            patch.object(s.KeynoteDesktopAdapter, "is_available", return_value=True),
        ):
            self.assertIsInstance(
                s.desktop_adapter_factory(self.session, None), s.KeynoteDesktopAdapter
            )

    def test_offline_keynote_zip_and_directory_fail_closed(self):
        path = self.root / "offline.key"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(
                "Index/Document.iwa", b"\x01\x02Readable package metadata\x00"
            )
            archive.writestr("preview.jpg", b"jpeg preview")
        deck = s.KeynoteDeck(path, app_finder=lambda: None)
        self.assertTrue(deck.offline)
        self.assertEqual(deck.slides, [])
        self.assertEqual(deck.preview, (b"jpeg preview", "image/jpeg"))
        options = SimpleNamespace(slides_app_finder=lambda: None)
        session = sessions.GlassSession(
            core.classify_target(str(path)), options, router=self.router
        )
        self.addCleanup(session.close)
        context = session.inspect()["snapshot"]
        self.assertIsNone(context["slide_count"])
        with self.assertRaisesRegex(core.GlassError, "IWA writes"):
            s.apply_edits(
                session,
                "",
                session.anchor(),
                context,
                "slides",
                plan({"op": "set_speaker_notes", "slide": 1, "text": "Notes"}),
            )
        bundle = self.root / "bundle.key"
        (bundle / "Index").mkdir(parents=True)
        (bundle / "Index/Document.iwa").write_bytes(b"Readable package metadata")
        session = sessions.GlassSession(
            core.classify_target(str(bundle)), options, router=self.router
        )
        self.addCleanup(session.close)
        self.assertTrue(session.inspect()["snapshot"]["offline"])
        with self.assertRaisesRegex(core.GlassError, "single-file"):
            s.apply_edits(
                session,
                "",
                session.anchor(),
                {},
                "slides",
                plan({"op": "set_skipped", "slide": 1, "skipped": True}),
            )

    def test_keynote_staged_mutation_and_exact_undo(self):
        path = self.root / "regular.key"
        before = b"Keynote fixture before"
        path.write_bytes(before)
        model = {
            "width": 720,
            "height": 405,
            "slides": [
                {
                    "slide": 1,
                    "title": "Title",
                    "shapes": [
                        {
                            "shape_id": 1,
                            "name": "Title",
                            "placeholder": "title",
                            "kind": "sp",
                            "text": "Title",
                            "box": {
                                "x_pt": 30,
                                "y_pt": 30,
                                "width_pt": 660,
                                "height_pt": 100,
                            },
                            "paragraphs": [],
                            "rows": [],
                            "cols": 0,
                        }
                    ],
                    "notes": "Notes",
                    "skipped": False,
                }
            ],
        }
        calls = []

        def runner(script, argv):
            calls.append(argv)
            if argv[1] == "mutate":
                self.assertNotEqual(argv[0], str(path))
                self.assertEqual(path.read_bytes(), before)
                payload = json.loads(argv[2])
                model["slides"][0]["notes"] = payload["edits"][0]["text"]
                Path(argv[0]).write_bytes(b"Keynote fixture after")
            return json.dumps(model)

        options = SimpleNamespace(slides_appleevent_runner=runner)
        session = sessions.GlassSession(
            core.classify_target(str(path)), options, router=self.router
        )
        self.addCleanup(session.close)
        context = session.inspect()["snapshot"]
        result = s.apply_edits(
            session,
            "",
            session.anchor(),
            context,
            "slides",
            plan({"op": "set_speaker_notes", "slide": 1, "text": "New notes."}),
        )
        session.journal.apply("Notes", "Slide 1", result["units"])
        self.assertEqual(path.read_bytes(), b"Keynote fixture after")
        session.undo()
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(any(v[1] == "mutate" for v in calls))

    def test_malformed_package_refusal(self):
        with self.assertRaises(core.GlassError):
            s.PptxDeck(b"invalid")
        deck = self.deck()
        deck.package.members["ppt/presentation.xml"] = (
            b'<!DOCTYPE x [<!ENTITY y "boom">]><x/>'
        )
        with self.assertRaises(core.GlassError):
            s.PptxDeck(deck.package.bytes())
        with self.assertRaises(core.GlassError):
            s.resolve_part("ppt/slides/slide1.xml", "../../../outside")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "Document.iwa").write_bytes(b"Do not read external package content")
        bundle = self.root / "linked.key"
        bundle.mkdir()
        (bundle / "Index").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(core.GlassError, "Offline Keynote inspection"):
            s.KeynoteDeck(bundle, app_finder=lambda: None)

    def test_compatibility_namespace_survives_edit_and_media_is_scoped(self):
        deck = self.deck()
        part = deck.parts[0]
        raw = deck.package.members[part]
        raw = raw.replace(
            b"<p:sld ",
            b'<p:sld xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" mc:Ignorable="p14" ',
            1,
        )
        self.assertIn(b'mc:Ignorable="p14"', raw)
        deck.package.members[part] = raw
        self.path.write_bytes(deck.package.bytes())
        self.edit(
            {
                "op": "replace_shape_text",
                "slide": 1,
                "shape_id": 3,
                "text": "Sales grew.",
            }
        )
        updated = self.deck().package.members[part]
        namespaces = dict(
            pair for _, pair in ET.iterparse(io.BytesIO(updated), events=("start-ns",))
        )
        self.assertEqual(
            namespaces["p14"],
            "http://schemas.microsoft.com/office/powerpoint/2010/main",
        )
        self.assertEqual(
            ET.fromstring(updated).get(
                "{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable"
            ),
            "p14",
        )
        data, mime, _ = s.studio_media(self.session, {"slide": "1", "shape": "7"})
        self.assertEqual(mime, "image/png")
        self.assertEqual(data, deck.package.members["ppt/media/image1.png"])
        with self.assertRaises(core.GlassError):
            s.studio_media(self.session, {"slide": "../../outside", "shape": "7"})

    def test_group_coordinate_transform_and_missing_font_refusal(self):
        deck = self.deck()
        root = deck.package.root(deck.parts[0])
        xf = root.find(".//p:grpSp/p:grpSpPr/a:xfrm", s.NS)
        xf.find("a:off", s.NS).set("x", str(100 * s.EMU))
        xf.find("a:off", s.NS).set("y", str(50 * s.EMU))
        xf.find("a:ext", s.NS).set("cx", str(360 * s.EMU))
        xf.find("a:ext", s.NS).set("cy", str(202.5 * s.EMU).split(".")[0])
        deck.package.put(deck.parts[0], root)
        changed = s.PptxDeck(deck.package.bytes())
        grouped = next(p for p in changed.slides[0]["shapes"] if p["shape_id"] == 6)
        self.assertEqual(
            grouped["box"], {"x_pt": 320, "y_pt": 160, "width_pt": 100, "height_pt": 25}
        )
        self.assertEqual(grouped["local_box"]["width_pt"], 200)
        body = ET.Element(s.q("p:txBody"))
        with self.assertRaisesRegex(core.GlassError, "resolved font"):
            s.check_fit("Text", {"width_pt": 300, "height_pt": 100}, body)

    def test_replacement_preserves_unchanged_mixed_runs(self):
        body = ET.Element(s.q("p:txBody"))
        s.sub(body, "a:bodyPr")
        p = s.sub(body, "a:p")
        for value, ink in (("Revenue ", "FF0000"), ("rose", "0000FF")):
            r = s.sub(p, "a:r")
            rp = s.sub(r, "a:rPr", sz=2400)
            s.sub(s.sub(rp, "a:solidFill"), "a:srgbClr", val=ink)
            s.sub(r, "a:t").text = value
        s.replace_text(body, "Revenue **rose** again")
        parsed = s.paragraphs(body)[0]["runs"]
        self.assertEqual(
            next(r for r in parsed if r["text"] == "Revenue ")["color_hex"], "FF0000"
        )
        rose = next(r for r in parsed if r["text"] == "rose")
        self.assertEqual(rose["color_hex"], "0000FF")
        self.assertTrue(rose["bold"])

    def test_headless_studio_rail_shapes_notes_and_citations(self):
        from glass_web_app import BrowseDaemonClient

        client = BrowseDaemonClient("glass-slides-test-" + uuid.uuid4().hex[:12])
        self.addCleanup(
            lambda: client.request({"action": "close"}) if client.ping() else None
        )
        with surfaces.SurfaceStudioServer(self.session) as server:
            client.ensure_started(headed=False, cdp_port=None)
            client.request({"action": "viewport", "width": 1280, "height": 900})
            client.request(
                {"action": "navigate", "url": server.url, "waitUntil": "load"}
            )

            def evaluate(script):
                return client.request({"action": "evaluate", "script": script}).get(
                    "result"
                )

            self.assertTrue(evaluate("window.__GLASS_READY__"))
            client.request({"action": "click", "selector": "[data-slide-thumb='2']"})
            self.assertFalse(
                evaluate("document.querySelector('[data-slide-page=\"2\"]').hidden")
            )
            client.request(
                {
                    "action": "click",
                    "selector": "[data-slide-page='2'] [data-glass-select='s2:#3']",
                }
            )
            self.assertEqual(evaluate("state.selection.select"), "s2:#3")
            evaluate(
                "citation({label:'Slide 1 title',locator:{slide:1,shape:'title'}}).click()"
            )
            self.assertEqual(evaluate("state.selection.select"), "s1:#2")
            self.assertFalse(
                evaluate("document.querySelector('[data-slide-page=\"1\"]').hidden")
            )
            evaluate(
                "citation({label:'Notes',locator:{slide:2,notes:true,spec:'s2:notes'}}).click()"
            )
            self.assertEqual(evaluate("state.selection.select"), "s2:notes")
            self.assertTrue(
                evaluate("document.documentElement.scrollWidth<=window.innerWidth")
            )


if __name__ == "__main__":
    unittest.main()

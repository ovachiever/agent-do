"""Real notes, canvases, journals, and HTTP; model and desktop I/O are fixtures."""

import copy
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote, urlsplit

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import glass_core as core  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402
from surfaces import obsidian_canvas as obs  # noqa: E402


def card(key, x=0, y=0, **values):
    return {
        "id": key,
        "type": "text",
        "x": x,
        "y": y,
        "width": 160,
        "height": 100,
        "text": key,
        **values,
    }


def board():
    return {
        "nodes": [
            {
                "id": "g",
                "type": "group",
                "x": -30,
                "y": -50,
                "width": 520,
                "height": 200,
                "label": "Research",
            },
            card("n1", text="Start here"),
            card("n2", 250, text="Next step"),
        ],
        "edges": [{"id": "e1", "fromNode": "n1", "toNode": "n2", "label": "supports"}],
    }


def reply(edits=None):
    return {
        "action": "edit" if edits else "answer",
        "process": "draft" if edits else "explain",
        "thought": "Reading the selected source.",
        "summary": "Updated source" if edits else "",
        "edits": edits or [],
        "answer": "" if edits else "The next step is linked [[Roadmap]].",
        "mechanics": "" if edits else "Follow the connection from n1 to n2.",
        "citations": [] if edits else ["[[Roadmap]]"],
    }


class ObsidianTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "Vault"
        self.vault.mkdir()
        (self.vault / ".obsidian").mkdir()
        self.path = self.vault / "Board.canvas"
        self.path.write_text(json.dumps(board(), indent=2) + "\n")
        self.note = self.vault / "Roadmap.md"
        self.note.write_text(
            '---\ntitle: "Roadmap" # retain quoting\nstatus: draft\nnested:\n  count: 2\n---\n# Plan\nFirst step. [[Other]] #work\n\n## Detail\nA detail.\n\n# Next\nLater.\n'
        )
        (self.vault / "Other.md").write_text(
            "# Other\nSee [[Roadmap#Plan|the plan]] and ![[Roadmap]].\n"
        )
        self.env = patch.dict(
            os.environ,
            {
                "AGENT_OBSIDIAN_VAULT_PATH": str(self.vault),
                "AGENT_DO_GLASS_HOME": str(self.root / "history"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.scope = surfaces.temporary_surfaces(
            obs.SURFACE_ADAPTER, include_discovered=False
        )
        self.scope.__enter__()
        self.addCleanup(self.scope.__exit__, None, None, None)
        self.model = Mock(return_value=reply())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self, path=None):
        session = sessions.GlassSession(
            core.classify_target(str(path or self.path)), router=self.router
        )
        self.addCleanup(session.close)
        session.model_router = Mock(return_value=self.router)
        return session

    def apply(self, session, *edits):
        self.model.return_value = reply(list(edits))
        return session.apply("Update the selected source", anchor=session.anchor())

    def test_routing_vault_uri_and_plain_markdown_compatibility(self):
        for raw, kind in (
            (str(self.path), "obsidian"),
            (str(self.note), "obsidian"),
            ("/a.md", "doc"),
            (str(self.root / "plain.md"), "doc"),
            ("obsidian://open?vault=Vault&file=Roadmap", "obsidian"),
            ("obsidian://Vault/Roadmap", "obsidian"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(core.classify_target(raw).kind, kind)
        uri = "obsidian://open?path=" + quote(str(self.note), safe="")
        self.assertEqual(core.classify_target(uri).path, str(self.note))
        for uri in (
            "obsidian://open?vault=Vault&file=../secret",
            "obsidian://missing/Note",
            "obsidian://open?vault=Vault",
            "obsidian://open?vault=Vault&file=a&file=b",
        ):
            with self.assertRaises(core.GlassError):
                core.classify_target(uri)

    def test_config_vault_discovery(self):
        home = self.root / "home"
        config = home / ".config/obsidian/obsidian.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"vaults": {"abc": {"path": str(self.vault)}}}))
        with (
            patch.dict(os.environ, {"AGENT_OBSIDIAN_VAULT_PATH": ""}),
            patch.object(Path, "home", return_value=home),
        ):
            self.assertEqual(
                core.classify_target("obsidian://open?vault=abc&file=Roadmap").path,
                str(self.note),
            )

    def test_anchor_and_citation_grammar(self):
        expected = {
            "node:n1": {"node_id": "n1"},
            "edge:e1": {"edge_id": "e1"},
            "group:g": {"node_id": "g", "group": True},
            "sec:Plan": {"heading": "Plan"},
            "#Plan": {"heading": "Plan"},
            "lines:10-25": {"line_start": 10, "line_end": 25},
        }
        for spec, loc in expected.items():
            self.assertEqual(obs.parse_anchor(spec), loc)
        for invalid in (
            "node:",
            "edge: ",
            "group:",
            "sec:",
            "#",
            "lines:25-10",
            "lines:0-5",
            "garbage",
        ):
            with self.assertRaises(core.GlassError):
                obs.parse_anchor(invalid)
        pills = core.extract_citations(
            "[Node n1] [Card: Start here] [Note: Other] [#Plan] [[Roadmap]] [[Roadmap#Plan]] [Wiki: Other]"
        )
        self.assertEqual(len(pills), 7)
        self.assertEqual(pills[4]["label"], "[[Roadmap]]")
        self.assertEqual(pills[5]["locator"], {"note": "Roadmap", "heading": "Plan"})
        self.assertEqual(core.extract_citations("[ordinary words]"), [])
        self.assertEqual(core.extract_citations("[p. 3]")[0]["kind"], "pdf_region")

    def test_obsidian_and_visual_node_citations_have_disjoint_ownership(self):
        from surfaces import visual_assets

        with surfaces.temporary_surfaces(
            obs.SURFACE_ADAPTER,
            visual_assets.SURFACE_ADAPTER,
            include_discovered=False,
        ):
            pills = core.extract_citations("See [Node n1] and [Node #arrow2].")
            self.assertEqual(
                [(pill["kind"], pill["locator"]) for pill in pills],
                [
                    ("obsidian_node", {"node_id": "n1"}),
                    ("visual_region", {"element_id": "arrow2"}),
                ],
            )
        for spacing in (" ", "  ", "\t"):
            with self.subTest(spacing=spacing):
                self.assertIsNone(obs.extract_citation("node", f"Node{spacing}#arrow2"))
                self.assertEqual(
                    obs.extract_citation("node", f"Node{spacing}n1").locator,
                    {"node_id": "n1"},
                )

    def test_canvas_validation_fields_ids_and_geometry(self):
        obs.parse_canvas("{}")
        for mutate in (
            lambda d: d["nodes"].append(copy.deepcopy(d["nodes"][1])),
            lambda d: d["edges"].append(copy.deepcopy(d["edges"][0])),
            lambda d: d["edges"][0].update(toNode="absent"),
            lambda d: d["nodes"][0].update(width=0),
            lambda d: d["nodes"][0].update(x=True),
            lambda d: d["nodes"][0].update(y=0.5),
            lambda d: d["nodes"][1].update(color="red"),
            lambda d: d["nodes"][1].update(file="wrong-type.md"),
            lambda d: d["edges"][0].update(fromSide="middle"),
            lambda d: d["nodes"][0].update(backgroundStyle="stretch"),
        ):
            data = board()
            mutate(data)
            with self.assertRaises(core.GlassError):
                obs.parse_canvas(json.dumps(data))
        with self.assertRaisesRegex(core.GlassError, "Duplicate JSON"):
            obs.parse_canvas('{"nodes": [], "nodes": []}')

    def test_context_topology_and_linked_file_preview(self):
        data = board()
        data["nodes"].append(
            {
                "id": "f",
                "type": "file",
                "x": 600,
                "y": 0,
                "width": 200,
                "height": 200,
                "file": "Roadmap.md",
                "subpath": "#Next",
            }
        )
        self.path.write_text(json.dumps(data))
        session = self.session()
        context, pictures = session.context(session.anchor())
        self.assertFalse(pictures)
        self.assertEqual(context["mechanics"]["groups"]["g"], ["n1", "n2"])
        self.assertEqual(context["mechanics"]["outbound"]["n1"], ["e1"])
        self.assertEqual(context["mechanics"]["inbound"]["n2"], ["e1"])
        self.assertEqual(context["mechanics"]["overlaps"], [])
        self.assertIn("Later.", context["nodes"][-1]["linked_note"]["snippet"])
        self.assertNotIn("First step", context["nodes"][-1]["linked_note"]["snippet"])
        selected, _ = session.context(session.anchor("node:n1"))
        self.assertEqual(len(selected["nodes"]), 1)

    def test_context_budget_and_symlink_escape(self):
        data = board()
        data["nodes"][1]["text"] = "a" * 2000
        external = self.root / "secret.md"
        external.write_text("PRIVATE")
        (self.vault / "leak.md").symlink_to(external)
        data["nodes"].append(
            {
                "id": "f",
                "type": "file",
                "x": 600,
                "y": 0,
                "width": 100,
                "height": 100,
                "file": "leak.md",
            }
        )
        self.path.write_text(json.dumps(data))
        session = self.session()
        ctx, _ = session.context(session.anchor())
        self.assertTrue(ctx["truncated"])
        self.assertIn("escapes", ctx["nodes"][-1]["linked_note_error"])
        self.assertNotIn("PRIVATE", json.dumps(ctx))

    def test_all_layout_modes_are_deterministic_and_nonoverlapping(self):
        source = board()
        source["nodes"].extend(
            card(f"n{i}", width=80 + i * 21, height=50 + i * 13) for i in range(3, 10)
        )
        source["edges"].extend(
            [
                {"id": "cycle1", "fromNode": "n2", "toNode": "n3"},
                {"id": "cycle2", "fromNode": "n3", "toNode": "n2"},
            ]
        )
        for mode in ("grid", "hierarchy", "clusters"):
            first = copy.deepcopy(source)
            second = copy.deepcopy(source)
            obs.auto_layout(first, mode)
            obs.auto_layout(second, mode)
            self.assertEqual(first, second)
            self.assertEqual(obs.topology(first)["overlaps"], [])
            self.assertIn("n1", obs.topology(first)["groups"]["g"])

    def test_mutations_atomic_nudge_edges_and_pruning(self):
        session = self.session()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(core.GlassError, "overlap"):
            self.apply(
                session,
                {
                    "op": "add_node",
                    "id": "new",
                    "node_type": "text",
                    "x": 0,
                    "y": 0,
                    "width": 100,
                    "height": 100,
                    "text": "New card",
                },
            )
        self.assertEqual(self.path.read_bytes(), before)
        result = self.apply(
            session,
            {
                "op": "add_node",
                "id": "new",
                "node_type": "text",
                "x": 0,
                "y": 0,
                "width": 100,
                "height": 100,
                "text": "New card",
                "auto_nudge": True,
            },
        )
        self.assertTrue(result["transaction"]["verifications"]["nudges"])
        self.assertEqual(
            obs.topology(json.loads(self.path.read_text()))["overlaps"], []
        )
        self.apply(
            session,
            {"op": "update_node", "id": "new", "text": "Revised card"},
            {"op": "add_edge", "id": "e2", "fromNode": "new", "toNode": "n1"},
        )
        self.apply(session, {"op": "remove_node", "id": "n1"})
        data = json.loads(self.path.read_text())
        self.assertEqual(data["edges"], [])
        before = self.path.read_bytes()
        with self.assertRaisesRegex(core.GlassError, "Dangling"):
            self.apply(
                session,
                {"op": "add_edge", "id": "bad", "fromNode": "n1", "toNode": "new"},
            )
        self.assertEqual(before, self.path.read_bytes())

    def test_deai_rejects_new_canvas_and_note_prose(self):
        for path, edit in (
            (self.path, {"op": "update_node", "id": "n1", "text": "First—second"}),
            (
                self.note,
                {"op": "append_section", "heading": "Bad", "text": "First—second"},
            ),
        ):
            session = self.session(path)
            before = path.read_bytes()
            with self.assertRaisesRegex(core.GlassError, "deai"):
                self.apply(session, edit)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(session.journal.list_transactions(), [])

    def test_note_index_sections_links_embeds_tags_and_backlinks(self):
        session = self.session(self.note)
        context, _ = session.context(session.anchor("sec:Plan"))
        self.assertEqual(context["frontmatter"]["nested"], {"count": 2})
        self.assertEqual(
            [h["heading"] for h in context["headings"]], ["Plan", "Detail", "Next"]
        )
        self.assertEqual(context["outgoing"][0]["note"], "Other")
        self.assertIn("work", context["tags"])
        self.assertEqual(context["backlinks"]["items"][0]["note"], "Other.md")
        self.assertNotIn("Later.", context["text"])
        other = obs.parse_note((self.vault / "Other.md").read_text())
        self.assertTrue(other["outgoing"][1]["embed"])
        with patch.object(obs, "MAX_SCAN", 1):
            self.assertTrue(obs.backlinks(self.note)["truncated"])

    def test_heading_ambiguity_fences_and_frontmatter_errors(self):
        model = obs.parse_note("```md\n# Not a heading\n```\n# Real\ntext\n")
        self.assertEqual([h["heading"] for h in model["headings"]], ["Real"])
        for text in ("---\na: 1\n", "---\n- list\n---\n", "---\na: 1\na: 2\n---\n"):
            with self.assertRaises(core.GlassError):
                obs.parse_note(text)
        with self.assertRaisesRegex(core.GlassError, "exactly one"):
            obs.mutate_note(
                "# Same\na\n# Same\nb\n",
                [{"op": "replace_section", "heading": "Same", "replacement": "x"}],
            )

    def test_frontmatter_edits_preserve_other_source_bytes_and_body(self):
        before = self.note.read_text()
        after = obs.mutate_note(
            before, [{"op": "set_frontmatter", "key": "status", "value": "ready"}]
        )
        self.assertEqual(after, before.replace("status: draft", "status: ready"))
        after = obs.mutate_note(
            after,
            [
                {
                    "op": "set_frontmatter",
                    "key": "nested",
                    "value": {"count": 3, "items": [1, 2]},
                }
            ],
        )
        self.assertEqual(obs.parse_note(after)["frontmatter"]["nested"]["count"], 3)
        self.assertIn('title: "Roadmap" # retain quoting', after)
        self.assertEqual(obs.parse_note(after)["body"], obs.parse_note(before)["body"])
        added = obs.mutate_note(
            "# Note\nBody\n", [{"op": "set_frontmatter", "key": "name", "value": "A"}]
        )
        self.assertEqual(obs.parse_note(added)["frontmatter"], {"name": "A"})

    def test_stdlib_written_frontmatter_reads_in_active_runtime(self):
        expected = {"big": 1e20, "small": [1e-20], "literal": "true"}
        with patch.dict(sys.modules, {"yaml": None}):
            updated = obs._set_frontmatter(self.note.read_text(), "numbers", expected)
        self.assertEqual(obs.parse_note(updated)["frontmatter"]["numbers"], expected)

    def test_note_session_inspect_ask_interact_apply_undo_checkpoint_export(self):
        session = self.session(self.note)
        original = self.note.read_bytes()
        self.assertIsInstance(session.inspect(), dict)
        self.model.return_value = {
            "process": "explain",
            "answer": "Follow [[Other]].",
            "mechanics": "Read the link.",
            "citations": ["[[Other]]"],
            "contradictions": [],
            "suggested_edit": "",
        }
        self.assertIn("answer", session.ask("What is linked?", anchor=session.anchor()))
        self.model.return_value = reply()
        self.assertIn(
            "answer", session.interact("Explain the plan", anchor=session.anchor())
        )
        self.model.return_value = reply(
            [
                {
                    "op": "replace_section",
                    "heading": "Next",
                    "replacement": "A revised step.\n",
                }
            ]
        )
        session.interact("Revise the next step", anchor=session.anchor("sec:Next"))
        checkpoint = session.save_checkpoint("Revised")
        self.assertTrue(checkpoint)
        tx = self.apply(
            session, {"op": "set_frontmatter", "key": "status", "value": "ready"}
        )["transaction"]
        session.undo(tx["tx_id"])
        self.assertEqual(
            obs.parse_note(self.note.read_text())["frontmatter"]["status"], "draft"
        )
        exported = self.root / "copy.md"
        session.export_copy(exported)
        self.assertEqual(exported.read_bytes(), self.note.read_bytes())
        session.revert_to("original")
        self.assertEqual(self.note.read_bytes(), original)

    def test_canvas_history_roundtrip_and_external_change_conflict(self):
        session = self.session()
        original = self.path.read_bytes()
        self.apply(session, {"op": "auto_layout", "mode": "grid"})
        session.save_checkpoint("Grid")
        self.apply(session, {"op": "update_node", "id": "n1", "text": "Revised"})
        session.undo()
        exported = self.root / "copy.canvas"
        session.export_copy(exported)
        obs.parse_canvas(exported.read_text())
        session.revert_to("original")
        self.assertEqual(self.path.read_bytes(), original)
        context, _ = session.context(session.anchor())
        self.path.write_text(json.dumps({"nodes": [], "edges": []}))
        with self.assertRaises(core.GlassConflictError):
            session._execute_plan(
                "Change",
                session.anchor(),
                context,
                "obsidian",
                reply([{"op": "auto_layout"}]),
            )

    def test_selective_undo_preserves_later_independent_note_edit(self):
        session = self.session(self.note)
        first = self.apply(
            session, {"op": "set_frontmatter", "key": "status", "value": "ready"}
        )["transaction"]
        self.apply(
            session,
            {
                "op": "replace_section",
                "heading": "Next",
                "replacement": "Later revision.\n",
            },
        )
        session.undo(first["tx_id"])
        self.assertEqual(
            obs.parse_note(self.note.read_text())["frontmatter"]["status"], "draft"
        )
        self.assertIn("Later revision.", self.note.read_text())

    def test_selective_canvas_undo_rejects_dangling_edges_atomically(self):
        session = self.session()
        first = self.apply(
            session,
            {
                "op": "add_node",
                "id": "later",
                "node_type": "text",
                "x": 600,
                "y": 0,
                "width": 100,
                "height": 100,
                "text": "Later",
            },
        )["transaction"]
        self.apply(
            session,
            {"op": "add_edge", "id": "later-edge", "fromNode": "n1", "toNode": "later"},
        )
        before = self.path.read_bytes()
        journal = session.journal.path.read_bytes()
        with self.assertRaisesRegex(core.GlassError, "Dangling"):
            session.undo(first["tx_id"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(session.journal.path.read_bytes(), journal)
        session.undo()
        result = session.undo(first["tx_id"])
        self.assertTrue(
            result["transaction"]["undo_verifications"]["obsidian_undo_validated"]
        )

    def test_undo_domain_verifier_rejection_preserves_journal(self):
        session = self.session(self.note)
        tx = self.apply(
            session, {"op": "set_frontmatter", "key": "status", "value": "ready"}
        )["transaction"]
        before, journal = self.note.read_bytes(), session.journal.path.read_bytes()
        for rejected in (None, {"ok": False}, True):
            with self.assertRaisesRegex(core.GlassError, "Domain undo"):
                session.journal.undo(tx["tx_id"], verifier=lambda prepared: rejected)
            self.assertEqual(self.note.read_bytes(), before)
            self.assertEqual(session.journal.path.read_bytes(), journal)

    def test_edit_contract_rejects_unknown_fields_and_ambiguous_search(self):
        session = self.session(self.note)
        before = self.note.read_bytes()
        for edit in (
            {
                "op": "append_section",
                "heading": "New",
                "text": "Text",
                "surprise": True,
            },
            {
                "op": "replace_section",
                "heading": "Plan",
                "search": "First",
                "replacement": "Second",
            },
            {"op": "append_section", "heading": 12, "text": "Text"},
            {"op": "set_frontmatter", "key": "status"},
        ):
            with self.assertRaises(core.GlassError):
                self.apply(session, edit)
        self.assertEqual(self.note.read_bytes(), before)

    def test_link_selection_cannot_edit_the_wrong_note(self):
        session = self.session(self.note)
        self.model.return_value = reply(
            [{"op": "append_section", "heading": "Wrong", "text": "Text"}]
        )
        before = self.note.read_bytes()
        with self.assertRaisesRegex(core.GlassError, "referenced note"):
            session.apply("Edit the linked note", anchor=session.anchor("wiki:Other"))
        self.assertEqual(before, self.note.read_bytes())

    def test_context_budget_includes_edges_and_frontmatter(self):
        data = board()
        data["edges"] = [
            {"id": str(i), "fromNode": "n1", "toNode": "n2", "label": "long " * 1000}
            for i in range(100)
        ]
        self.path.write_text(json.dumps(data))
        session = self.session()
        context, _ = session.context(session.anchor())
        self.assertLessEqual(len(json.dumps(context)), obs.MAX_CONTEXT)
        self.assertTrue(context["truncated"])

    def test_studio_escapes_content_and_renders_spatial_geometry(self):
        data = board()
        data["nodes"][1]["text"] = '<script>alert("bad")</script> [[Roadmap]]'
        self.path.write_text(json.dumps(data))
        state = obs.studio_state(self.session())
        markup = state["view_html"]
        self.assertNotIn("<script>alert", markup)
        for expected in (
            'data-glass-select="node:n1"',
            'data-glass-select="edge:e1"',
            'data-glass-select="wiki:Roadmap"',
            "viewBox=",
            "foreignObject",
            "group-frame",
            "marker-end=",
        ):
            self.assertIn(expected, markup)
        note = obs.studio_state(self.session(self.note))["view_html"]
        for expected in (
            'data-glass-select="sec:Plan"',
            "Linked from",
            "Other.md",
            "property",
        ):
            self.assertIn(expected, note)

    def test_studio_script_syntax(self):
        script = self.root / "studio.js"
        script.write_text(obs.STUDIO_SCRIPT)
        result = subprocess.run(
            ["node", "--check", str(script)], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_studio_pan_zoom_fit_and_keyboard_execute(self):
        script = self.root / "studio-interaction.js"
        script.write_text(
            r"""
const assert=require('node:assert/strict'), vm=require('node:vm');
const handlers={}, fits={}, windowEvents={};let view='0 0 600 400',captured=false,clicked=false;
const svg={dataset:{},getAttribute:()=>view,setAttribute:(k,v)=>{view=v},
 addEventListener:(k,f)=>handlers[k]=f,getScreenCTM:()=>({inverse:()=>({})}),
 setPointerCapture:()=>{captured=true},hasPointerCapture:()=>captured,releasePointerCapture:()=>{captured=false}};
const fit={addEventListener:(k,f)=>fits[k]=f};
global.window={addEventListener:(k,f)=>windowEvents[k]=f};
global.document={querySelector:s=>s==='.obsidian-board'?svg:fit};
global.DOMPoint=class{constructor(x,y){this.x=x;this.y=y}matrixTransform(){return this}};
global.MouseEvent=class{constructor(type,opts){this.type=type;this.bubbles=opts.bubbles}};
"""
            + obs.STUDIO_SCRIPT
            + r"""
const event=(extras={})=>({preventDefault(){},target:{closest:()=>null},clientX:100,clientY:100,pointerId:1,button:0,...extras});
handlers.wheel(event({deltaY:1}));assert(Number(view.split(' ')[2])>600);
fits.click();assert.equal(view,'0 0 600 400');
handlers.keydown(event({key:'ArrowRight'}));assert.equal(Number(view.split(' ')[0]),60);
handlers.keydown(event({key:'+'}));assert(Number(view.split(' ')[2])<600);
fits.click();handlers.pointerdown(event());assert(captured);
handlers.pointermove(event({clientX:125,clientY:140}));assert.equal(view,'-25 -40 600 400');
handlers.pointerup(event());assert(!captured);
handlers.keydown(event({key:'Enter',target:{closest:()=>({dispatchEvent:e=>{clicked=e.type==='click'&&e.bubbles}})}}));assert(clicked);
windowEvents['glass:surface-render']();assert(svg.dataset.bound==='1');
"""
        )
        result = subprocess.run(["node", str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_crlf_frontmatter_and_note_body_are_lossless(self):
        before = '---\r\ntitle: "Quoted" # comment\r\nstatus: draft\r\n---\r\n# Heading\r\nBody.\r\n'
        after = obs.mutate_note(
            before, [{"op": "set_frontmatter", "key": "status", "value": "ready"}]
        )
        self.assertEqual(after, before.replace("status: draft", "status: ready"))
        session = self.session(self.note)
        self.note.write_bytes(before.encode())
        self.apply(
            session, {"op": "set_frontmatter", "key": "status", "value": "ready"}
        )
        session.undo()
        self.assertEqual(self.note.read_bytes(), before.encode())

    def test_canvas_wikilink_selection_reads_linked_note(self):
        session = self.session()
        context, _ = session.context(session.anchor("wiki:Roadmap#Next"))
        self.assertIn("Later.", context["linked_note"]["snippet"])
        self.assertNotIn("First step", context["linked_note"]["snippet"])

    def test_real_loopback_http_state_edit_undo_and_export(self):
        session = self.session()
        with surfaces.SurfaceStudioServer(session, obs.SURFACE_ADAPTER) as server:
            address = urlsplit(server.url)
            conn = http.client.HTTPConnection(
                address.hostname, address.port, timeout=10
            )
            self.addCleanup(conn.close)
            conn.request("GET", "/api/state")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            state = json.loads(response.read())
            self.assertEqual(state["target_kind"], "obsidian")
            self.model.return_value = reply(
                [{"op": "update_node", "id": "n1", "text": "HTTP edit"}]
            )
            headers = {
                "Content-Type": "application/json",
                "X-Glass-Token": server.token,
            }
            conn.request(
                "POST",
                "/api/apply",
                json.dumps({"instruction": "Edit the card"}),
                headers,
            )
            response = conn.getresponse()
            payload = response.read()
            self.assertEqual(response.status, 200, payload)
            self.assertEqual(
                json.loads(self.path.read_text())["nodes"][1]["text"], "HTTP edit"
            )
            conn.request("POST", "/api/undo", "{}", headers)
            response = conn.getresponse()
            self.assertEqual(response.status, 200, response.read())
            conn.request("GET", "/api/export_download?source_id=current")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            obs.parse_canvas(response.read().decode())
            conn.request(
                "POST", "/api/apply", "{}", {"Content-Type": "application/json"}
            )
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            response.read()

    def desktop(self, windows=None):
        window = {
            "window_id": 7,
            "pid": 42,
            "owner_name": "Obsidian",
            "title": "Roadmap - Vault - Obsidian",
            "bounds": {"x": 0, "y": 0, "width": 900, "height": 700},
        }
        launch = Mock()
        adapter = obs.ObsidianDesktopAdapter(
            app_finder=lambda: Path("/Applications/Obsidian.app"),
            app_launcher=launch,
            window_lister=lambda: windows if windows is not None else [window],
            osascript_runner=Mock(return_value="saved"),
            open_timeout=0.5,
        )
        return adapter, launch

    def test_native_adapter_targets_and_navigates_without_launching_apps(self):
        adapter, launch = self.desktop()
        with patch.object(obs.sys, "platform", "darwin"):
            target = adapter.open_and_target(self.note)
        self.assertEqual(target.window_id, 7)
        self.assertIn("obsidian://open?path=", launch.call_args.args[1])
        self.assertTrue(adapter.navigate_citation(target, self.note, "[[Other]]"))
        self.assertIn("Other.md", launch.call_args.args[1])
        self.assertFalse(adapter.navigate_citation(target, self.note, "[Node n1]"))
        self.assertIsNone(adapter.read_selection(target, self.note))
        self.assertFalse(adapter.flush_unsaved_changes(target, self.note))
        self.assertEqual(adapter.reload_from_disk(target, self.note).window_id, 7)

    def test_native_window_ambiguity_fails_closed(self):
        adapter, _ = self.desktop([])
        adapter.open_timeout = 0
        with self.assertRaisesRegex(core.GlassError, "unambiguous"):
            adapter._target(self.note)

    def test_nonvault_canvas_uses_studio_even_when_obsidian_is_installed(self):
        with (
            patch.object(obs.sys, "platform", "darwin"),
            patch.object(
                obs, "find_mac_app", return_value=Path("/Applications/Obsidian.app")
            ),
        ):
            outside = obs.ObsidianDesktopAdapter(path=self.root / "outside.canvas")
            inside = obs.ObsidianDesktopAdapter(path=self.path)
            self.assertFalse(outside.is_available())
            self.assertTrue(inside.is_available())

    def test_web_backend_and_unavailable_native_use_shared_studio(self):
        session = self.session()
        server = Mock()
        server.__enter__ = Mock(return_value=server)
        server.__exit__ = Mock(return_value=False)
        server.url = "http://127.0.0.1:1234"
        for backend, available in (("web", True), ("auto", False)):
            with (
                patch.dict(
                    os.environ,
                    {
                        "AGENT_DO_GLASS_BACKEND": backend,
                        "AGENT_DO_GLASS_NO_BROWSER": "1",
                    },
                ),
                patch.object(surfaces, "SurfaceStudioServer", return_value=server),
                patch.object(
                    obs.ObsidianDesktopAdapter, "is_available", return_value=available
                ),
                patch("glass_desktop_app.open_native_document") as native,
            ):
                self.assertEqual(
                    surfaces.open_surface_document(
                        session, SimpleNamespace(), obs.SURFACE_ADAPTER
                    ),
                    0,
                )
                native.assert_not_called()


class StdlibFrontmatterTests(unittest.TestCase):
    def setUp(self):
        unavailable = patch.dict(sys.modules, {"yaml": None})
        unavailable.start()
        self.addCleanup(unavailable.stop)

    def test_scalars_lists_nested_mappings_and_comments(self):
        note = """---
title: "A # title" # trailing comment
author: 'O''Brien'
plain: Bob's plan # comment
count: 42
negative: -7
ratio: 2.5
enabled: true
disabled: false
missing: null
empty:
quoted_number: "42"
tags: [alpha, 'b, c', "d#e", 2, false, null]
items:
  - one
  - "two: three"
  - 4
nested:
  count: 3
  items: [1, 2]
---
# Body
Keep this.
"""
        parsed = obs.parse_note(note)
        self.assertEqual(
            parsed["frontmatter"],
            {
                "title": "A # title",
                "author": "O'Brien",
                "plain": "Bob's plan",
                "count": 42,
                "negative": -7,
                "ratio": 2.5,
                "enabled": True,
                "disabled": False,
                "missing": None,
                "empty": None,
                "quoted_number": "42",
                "tags": ["alpha", "b, c", "d#e", 2, False, None],
                "items": ["one", "two: three", 4],
                "nested": {"count": 3, "items": [1, 2]},
            },
        )
        self.assertIs(type(parsed["frontmatter"]["enabled"]), bool)
        self.assertIs(type(parsed["frontmatter"]["count"]), int)
        self.assertEqual(parsed["body"], "# Body\nKeep this.\n")

    def test_rejects_invalid_ambiguous_and_unsupported_yaml(self):
        for content in (
            "- list\n",
            "scalar\n",
            "42\n",
            "false\n",
            "[]\n",
            "{}\n",
            "a: 1\na: 2\n",
            'a: 1\n"a": 2\n',
            "nested:\n  a: 1\n  a: 2\n",
            'nested: {"a": 1, "a": 2}\n',
            "a: [one, two\n",
            "a: [one,, two]\n",
            "a: [one, two] extra\n",
            "a: [one # missing close before comment]\n",
            "a: - invalid list\n",
            'a: {"value": NaN}\n',
            'a: "unclosed\n',
            "a: 'unclosed\n",
            'a: "ok" extra\n',
            "a: value\n  unexpected: child\n",
            "a:\n\t- item\n",
            "a:\n  b: 1\n c: 2\n",
            "a: |\n  multiline\n",
            "a: *alias\n",
            "a: &anchor value\n",
            "a: !!str 42\n",
            "<<: other\n",
        ):
            with self.subTest(content=content), self.assertRaises(core.GlassError):
                obs.parse_note("---\n" + content + "---\nBody\n")
        with self.assertRaisesRegex(core.GlassError, "Unterminated"):
            obs.parse_note("---\na: 1\n")

    def test_edits_preserve_unrelated_source_comments_and_line_endings(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                before = (
                    '---\ntitle: "Roadmap" # keep quoting\ntags:\n'
                    "  - one\n  - two\n# keep this comment\n"
                    "status: draft\n---\n# Body\nUntouched.\n"
                ).replace("\n", newline)
                after = obs._set_frontmatter(before, "tags", ["three", "four"])
                self.assertEqual(
                    after,
                    before.replace(
                        "tags:\n  - one\n  - two\n".replace("\n", newline),
                        'tags: ["three", "four"]' + newline,
                    ),
                )
                changed = obs._set_frontmatter(after, "status", "ready")
                self.assertEqual(
                    changed, after.replace("status: draft", "status: ready")
                )
                added = obs._set_frontmatter(
                    changed, "new", {"count": 3, "items": [1, 2]}
                )
                self.assertIn(changed.split("status: ready")[0], added)
                self.assertEqual(
                    obs.parse_note(added)["frontmatter"]["new"],
                    {"count": 3, "items": [1, 2]},
                )
                self.assertEqual(
                    obs.parse_note(added)["body"], obs.parse_note(before)["body"]
                )

    def test_roundtrip_generated_values_and_quoted_keys(self):
        for value in (
            "ready",
            "true",
            "",
            "42",
            "line\nbreak",
            'quotes " and # marks',
            "Unicode café",
            None,
            True,
            False,
            42,
            -7,
            1.5,
            1e20,
            [],
            ["a,b", "[brackets]", 'a"b', "it's", [1, False]],
            {"brackets": "}]", "items": [1, {"key": "quoted, text"}]},
        ):
            with self.subTest(value=value):
                updated = obs._set_frontmatter("# Body\n", "odd: key", value)
                self.assertEqual(
                    obs.parse_note(updated)["frontmatter"], {"odd: key": value}
                )
                self.assertEqual(obs.parse_note(updated)["body"], "# Body\n")
                replaced = obs._set_frontmatter(updated, "odd: key", "replaced")
                self.assertEqual(
                    obs.parse_note(replaced)["frontmatter"], {"odd: key": "replaced"}
                )

    def test_empty_frontmatter_and_no_frontmatter(self):
        for before in (
            "# Body\n",
            "---\n---\n# Body\n",
            "---\n# comment\n...\n# Body\n",
        ):
            with self.subTest(before=before):
                self.assertEqual(obs.parse_note(before)["frontmatter"], {})
                after = obs._set_frontmatter(before, "name", "A")
                self.assertEqual(obs.parse_note(after)["frontmatter"], {"name": "A"})
                self.assertEqual(obs.parse_note(after)["body"], "# Body\n")

    def test_unsupported_values_fail_before_returning_an_edit(self):
        cyclic = []
        cyclic.append(cyclic)
        for value in ({1, 2}, float("inf"), float("nan"), cyclic):
            with self.subTest(value=type(value)), self.assertRaises(core.GlassError):
                obs._set_frontmatter("# Body\n", "value", value)


if __name__ == "__main__":
    unittest.main()

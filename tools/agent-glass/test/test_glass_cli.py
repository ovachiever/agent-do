"""Headless CLI/session contracts; no desktop, browser, or model processes."""

from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
import io
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import struct
import zlib
from base64 import b64decode
from types import SimpleNamespace
import unittest
import zipfile
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass
import glass_core as core
import glass_harness as harness
import glass_session as sessions
import glass_pdf as pdf
import glass_sprites as sprites
import build_boss_sprites as sprite_build


class SessionTests(unittest.TestCase):
    def test_dual_layer_turns_persist_defaults_and_process_expansion(self):
        session = sessions.GlassSession(core.classify_target(str(self.path)))
        self.addCleanup(session.close)
        anchor = session.anchor("p2")
        for process, mechanics, expanded in (
            ("explain", "Inputs are added together.", False),
            ("synthesize", "Inputs are added together.", False),
            ("lineage", "Inputs are added together.", True),
            ("audit", "Inputs are added together.", True),
            ("audit", "   ", False),
        ):
            response = {
                "answer": "Revenue grew.",
                "mechanics": mechanics,
                "process": process,
                "citations": ["Page 2"],
            }
            first = session._record_answer("Why?", anchor, None, response)
            session._record_answer(
                "Explain again", anchor, first["thread"]["thread_id"], response
            )
            turns = session.store.list_threads()[-1]["turns"]
            self.assertEqual([t["mechanics"] for t in turns], [mechanics] * 2)
            self.assertEqual([t["mechanics_open"] for t in turns], [expanded] * 2)
            self.assertEqual(first["citation_pills"][0]["locator"], {"page": 2})
        saved = json.loads(session.store.path.read_text())
        for turn in saved["threads"][0]["turns"]:
            turn.pop("mechanics")
            turn.pop("mechanics_open")
        session.store.path.write_text(json.dumps(saved))
        before = session.store.path.read_bytes()
        items = session.blade_state()["chat_items"]
        self.assertEqual(len(items), 10)
        self.assertEqual(items[0]["turns"][0]["mechanics"], "")
        self.assertIs(items[0]["turns"][0]["mechanics_open"], False)
        for item in items:
            self.assertTrue(
                {"answer", "mechanics", "mechanics_open", "citations"}
                <= item["turns"][0].keys()
            )
        self.assertEqual(
            before,
            session.store.path.read_bytes(),
            "Reading defaults must not rewrite old history",
        )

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
        self.path = self.root / "binder.pdf"
        self.path.write_bytes(b"pdf fixture")
        self.source = self.root / "source.md"
        self.source.write_text("Inline source evidence")
        self.style = self.root / "style.css"
        self.style.write_text("p { color: black }")
        self.sources = pdf.PdfSources(
            [self.source], {n: self.source for n in range(1, 41)}, [self.style]
        )
        self.index = pdf.PdfIndex(
            self.path,
            [
                pdf.PdfPage(
                    n,
                    (f"Page {n} selectable body " * 100)
                    + (" crossreference" if n == 32 else ""),
                    600,
                    800,
                    lines=[
                        {
                            "text": "Selectable text"
                            + (" crossreference" if n == 32 else ""),
                            "x": 1,
                            "y": 2,
                            "width": 50,
                            "height": 12,
                            "coordinates": "x" * 2000,
                        }
                    ],
                    headings=[f"Section {n}"],
                    replacements=[{"private_coordinates": True}],
                )
                for n in range(1, 41)
            ],
            {},
            "fixture",
        )
        self.indexer = patch.object(pdf, "index_pdf_document", return_value=self.index)
        self.discovery = patch.object(
            pdf, "discover_pdf_sources", return_value=self.sources
        )
        self.index_mock = self.indexer.start()
        self.source_mock = self.discovery.start()
        self.addCleanup(self.indexer.stop)
        self.addCleanup(self.discovery.stop)
        self.session = sessions.GlassSession(core.classify_target(str(self.path)))
        self.addCleanup(self.session.close)

    def test_unified_answer_and_passive_never_mutate(self):
        answer = {
            "thought": "Checking the selected sentence.",
            "action": "answer",
            "process": "explain",
            "summary": "",
            "edits": [],
            "mechanics": "",
            "answer": "The text is selectable [p. 20].",
            "citations": ["[p. 20]"],
        }
        model = Mock(return_value=answer)
        self.session.router = core.GlassModelRouter(model_callable=model)
        with patch.object(self.session, "_execute_plan") as apply:
            result = self.session.interact(
                "What does this mean?", "p20:'Selectable text'"
            )
            self.assertEqual(result["intent"], "ask")
            self.assertEqual(len(self.session.store.list_threads()), 1)
            apply.assert_not_called()
        self.assertEqual(model.call_count, 1)
        schema = model.call_args.kwargs["json_schema"]
        self.assertEqual(
            list(schema["properties"]),
            [
                "action",
                "process",
                "thought",
                "summary",
                "edits",
                "answer",
                "mechanics",
                "citations",
            ],
        )
        model.return_value = {
            "mechanics": "",
            "answer": "An explanation.",
            "citations": [],
            "contradictions": [],
            "suggested_edit": "Shorten it.",
        }
        with patch.object(self.session.router, "plan_or_answer") as plan:
            self.assertEqual(
                self.session.interact("Change this", "p20", passive=True)["intent"],
                "ask",
            )
            plan.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"pdf fixture")
        self.assertFalse(self.session.journal.list_transactions())

    def test_progress_phases_are_empty_and_streamed_status_survives(self):
        real_thought = "Checking the selected sentence against the source."
        answer = {
            "thought": real_thought,
            "action": "answer",
            "process": "explain",
            "summary": "",
            "edits": [],
            "mechanics": "",
            "answer": "The text is selectable.",
            "citations": [],
        }

        def streamed(*args, **kwargs):
            kwargs["on_progress"]({"phase": "thinking", "thought": real_thought})
            kwargs["on_progress"]({"phase": "tool", "thought": "Reading source.md"})
            return answer

        for passive, method in ((False, "plan_or_answer"), (True, "ask_socratic")):
            events = []
            with patch.object(self.session.router, method, side_effect=streamed):
                self.session.interact(
                    "What does this mean?",
                    "p20",
                    passive=passive,
                    on_progress=events.append,
                )
            self.assertEqual(
                [event["thought"] for event in events],
                ["", "", real_thought, "Reading source.md", ""],
            )

        events = []
        ticker = sessions._TurnProgress(
            events.append, self.session, "fit", {"quote": "x"}, mode="apply"
        )
        with ticker as update:
            update({"phase": "thinking", "thought": real_thought})
            update({"phase": "verify", "thought": ""})
            update({"phase": "publish", "thought": ""})
        self.assertEqual(events[0]["thought"], "")
        self.assertEqual(events[1]["thought"], real_thought)
        self.assertTrue(all(event["thought"] == "" for event in events[2:]))
        self.assertFalse(ticker.thread.is_alive())

    def test_source_windows_are_compact_for_answers_and_keep_full_conflict_guard(self):
        lines = [f"<p>Paragraph {n}</p>\n" for n in range(1000)]
        lines[500] = "<p>Selectable text</p>\n"
        self.source.write_text("".join(lines))
        other = self.root / "unrelated.html"
        other.write_text("Unrelated material" * 20000)
        self.sources.paths.append(other)
        self.sources.page_sources[1] = other
        anchor = self.session.anchor("p20:'Selectable text'")
        for editing in (False, True):
            context, _ = self.session.context(anchor, editing=editing)
            self.assertNotIn(str(other), context["sources"])
            self.assertLess(len(context["sources"][str(self.source)]), 3000)
            self.assertEqual(
                context["raw_sources"][str(self.source)], self.source.read_text()
            )
            self.assertNotIn("raw_sources", self.session._model_context(context))
            self.assertEqual(
                context["selection_geometry"]["lines"][0]["characters"], 15
            )
            self.assertEqual(context["selection_geometry"]["rect_pt"]["width"], 50)
        context["artifact_sha256"] = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.source.write_text(self.source.read_text() + "Outside the source window")
        with self.assertRaisesRegex(core.GlassConflictError, "Source changed"):
            self.session._execute_plan(
                "Shorten",
                anchor,
                context,
                "pdf_source",
                {
                    "summary": "Shortened text",
                    "edits": [
                        {
                            "path": str(self.source),
                            "search": "Selectable text",
                            "replacement": "Text",
                        }
                    ],
                },
            )

    def test_target_briefing_caps_styles_and_prewarm_uses_low(self):
        self.style.write_text("p {color:black}\n" * 2000)
        briefing = json.loads(self.session.target_briefing())
        self.assertLessEqual(sum(map(len, briefing["stylesheets"].values())), 16384)
        self.assertEqual(briefing["kind"], "pdf")
        self.assertIn("public status", briefing["rules"])

    def test_session_routers_share_pool_without_implicit_directory_permissions(self):
        self.assertEqual(self.session.router.context_dirs, ())
        other = self.session.model_router({"model": "carbon"})
        self.assertIs(other._warm_pool, self.session._warm_pool)
        self.session.context(self.session.anchor("p20"))
        self.assertEqual(self.session.router.context_dirs, ())
        explicit = core.GlassModelRouter(context_dirs=[self.root])
        self.assertEqual(explicit.context_dirs, (self.root,))

    def test_pdf_context_contains_semantics_only_and_scales_by_selection(self):
        context, pictures = self.session.context(
            self.session.anchor("p20"), "crossreference", editing=True
        )
        pages = {row["page"]: row for row in context["pages"]}
        self.assertEqual({p for p, row in pages.items() if "text" in row}, {19, 20, 21})
        self.assertEqual(pages[32]["preview"], self.index.page(32).text[:240])
        self.assertEqual(context["sources"][str(self.source)], self.source.read_text())
        encoded = json.dumps(context)
        for forbidden in ('"lines"', '"replacements"', '"coordinates"'):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual(
            (pages[20]["width_pt"], pages[20]["height_pt"]),
            (self.index.page(20).width_pt, self.index.page(20).height_pt),
        )
        self.assertNotIn("width_pt", pages[32])
        self.assertEqual(pictures, [])
        answer_context, _ = self.session.context(
            self.session.anchor("p20"), "crossreference"
        )
        self.assertIn("text", answer_context["pages"][31])
        whole = self.session.anchor()
        whole.locator.pop("page", None)
        whole_context, _ = self.session.context(whole, "crossreference", editing=True)
        self.assertIn("text", whole_context["pages"][31])
        self.assertIn(str(self.source), whole_context["sources"])

    def test_whole_pdf_visible_page_and_small_document_block_context(self):
        self.source_mock.return_value = pdf.PdfSources([], {})
        anchor = self.session.anchor()
        self.assertNotIn("page", anchor.locator)
        self.assertEqual(anchor.label, "Whole PDF")
        anchor.locator["visible_page"] = 20
        context, _ = self.session.context(anchor, "translate this", editing=True)
        self.assertIn("blocks", context["pages"][19])
        self.assertEqual(context["pages"][19]["blocks"][0]["block_id"], "p20:b1")
        self.assertNotIn("text", context["pages"][0])
        self.index.pages = self.index.pages[:6]
        anchor.locator.clear()
        context, _ = self.session.context(
            anchor, "please double this recipe", editing=True
        )
        self.assertTrue(
            all("text" in row and row["blocks"] for row in context["pages"])
        )
        selected = self.session.anchor("p1:'Selectable text'")
        context, _ = self.session.context(selected, editing=True)
        self.assertEqual(context["selection_geometry"]["selected_block_ids"], ["p1:b1"])
        self.assertIn(
            "block_id", sessions.EDIT_ITEM_SCHEMAS["pdf_orphan"]["properties"]
        )

    def test_orphan_redesign_context_carries_dimensions_images_and_two_gear_schema(
        self,
    ):
        self.sources.paths = []
        self.sources.page_sources = {}
        self.sources.stylesheets = []
        image = {
            "page": 1,
            "src": "assets/page-1-image-1.png",
            "width": 80,
            "height": 60,
        }
        anchor = self.session.anchor()
        anchor.locator.clear()
        with patch.object(
            pdf, "extract_pdf_embedded_images", return_value=[image]
        ) as extract:
            context, _ = self.session.context(
                anchor, "redesign the palette and grid", editing=True
            )
        self.assertEqual(
            len([p for p in context["pages"] if "text" in p]), len(self.index.pages)
        )
        self.assertEqual(context["embedded_images"], [image])
        self.assertEqual(
            extract.call_args.args[1], self.session._vault_twin_dir() / "assets"
        )
        properties = sessions.EDIT_ITEM_SCHEMAS["pdf_orphan"]["properties"]
        self.assertIn("redesign_pages", properties["type"]["enum"])
        for name in ("html", "css", "expected_page_count"):
            self.assertIn(name, properties)
        selected = self.session.anchor("p20:'Selectable text'")
        for prompt in (
            "redesign",
            "retheme",
            "palette",
            "theme",
            "makeover",
            "modernize",
            "columns",
            "cards",
            "grid",
            "header",
        ):
            self.assertTrue(
                self.session._needs_visual_evidence(selected, prompt, editing=True),
                prompt,
            )

    def test_native_prompt_event_preserves_viewport_without_selecting_page(self):
        events = [
            {"type": "interact", "prompt": "Translate this page", "visible_page": 20},
            {
                "type": "interact",
                "prompt": "Translate selection",
                "page": 3,
                "quote": "Selected",
            },
            {"type": "closed"},
        ]
        args = SimpleNamespace(reset=False, fresh=False, passive=False, page=1)
        with (
            patch.object(sessions.subprocess, "Popen") as popen,
            patch.object(
                pdf, "ensure_pdf_glass_binary", return_value=Path("fixture-helper")
            ),
            patch.object(
                self.session, "interact", return_value={"intent": "ask"}
            ) as interact,
        ):
            process = popen.return_value.__enter__.return_value
            process.stdout = io.StringIO(
                "".join(json.dumps(event) + "\n" for event in events)
            )
            process.stdin = io.StringIO()
            process.poll.return_value = 0
            self.assertEqual(sessions.open_document(self.session, args), 0)
        self.assertEqual(interact.call_count, 2)
        whole, selected = [call.kwargs["anchor"] for call in interact.call_args_list]
        self.assertEqual(whole.locator, {"visible_page": 20})
        self.assertEqual(whole.label, "Whole PDF")
        self.assertEqual(selected.locator, {"page": 3, "quote": "Selected"})

    def test_pdf_cache_reuses_then_invalidates_all_stat_and_option_inputs(self):
        self.session._pdf_state()
        self.session._pdf_state()
        self.index_mock.assert_called_once()
        self.source_mock.assert_called_once()
        for path in (
            self.path,
            self.source,
            self.style,
            self.path.with_suffix(".glass-sources.json"),
        ):
            path.write_bytes(
                path.read_bytes() + b" changed" if path.exists() else b"new manifest"
            )
            before = self.index_mock.call_count
            self.session._pdf_state()
            self.assertEqual(self.index_mock.call_count, before + 1)
        before = self.index_mock.call_count
        self.session.options = SimpleNamespace(source=self.source)
        self.session._pdf_state()
        self.assertEqual(self.index_mock.call_count, before + 1)
        with patch.dict(os.environ, {"AGENT_OBSIDIAN_VAULT_PATH": str(self.root)}):
            self.session._pdf_state()
            self.assertEqual(self.index_mock.call_count, before + 2)
        self.source.unlink()
        self.session._pdf_state()
        self.assertEqual(self.index_mock.call_count, before + 3)

    def test_cache_rejects_target_change_while_loading(self):
        def changed(path):
            path.write_bytes(b"changed during load")
            return self.index

        self.index_mock.side_effect = changed
        with self.assertRaisesRegex(core.GlassConflictError, "during indexing"):
            self.session._pdf_state()
        self.assertIsNone(self.session._pdf_cache)

    def test_async_cache_warm_and_foreground_read_serialize(self):
        self.session.router.prewarm_async = Mock()
        warm = self.session.prewarm_async()
        threads = [threading.Thread(target=self.session._pdf_state) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in [warm, *threads]:
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
        self.index_mock.assert_called_once()
        self.source_mock.assert_called_once()
        self.assertIs(self.session.prewarm_async(), warm)
        self.session.router.prewarm_async.assert_called_once()
        self.session.close()
        self.assertIsNone(self.session._pdf_cache)

    def test_visual_gate_pdf_vector_ocr_and_region(self):
        anchor = self.session.anchor("p20:'Selectable text'")
        for prompt in (
            "Rewrite the sentence",
            "What is the total?",
            "Explain the profile",
        ):
            for editing in (False, True):
                self.assertFalse(
                    self.session._needs_visual_evidence(anchor, prompt, editing=editing)
                )
        for prompt in (
            "Fit on one line",
            "Inspect typography",
            "Change font size",
            "Check color contrast",
            "Look at spacing",
        ):
            self.assertEqual(
                self.session._needs_visual_evidence(anchor, prompt, editing=True),
                prompt == "Check color contrast",
            )
        region = self.session.anchor("p20:1,2,50,12")
        self.assertTrue(
            self.session._needs_visual_evidence(region, "Rewrite", editing=True)
        )
        region.locator["quote"] = "Selectable text"
        self.assertFalse(
            self.session._needs_visual_evidence(region, "Rewrite", editing=True)
        )
        for lines in ([], [{"text": "OCR text", "ocr": True}]):
            self.index.page(20).lines = lines
            self.assertTrue(
                self.session._needs_visual_evidence(
                    anchor, "What is the total?", editing=False
                )
            )

    def test_visual_gate_excel_web_native_matrix(self):
        for kind in ("excel", "web", "native_app"):
            self.session.target = replace(self.session.target, kind=kind)
            anchor = core.GlassAnchor("a", "dom", "label", {"selector": "#title"}, {})
            self.assertFalse(
                self.session._needs_visual_evidence(
                    anchor, "Rewrite title", editing=True
                )
            )
            self.assertFalse(
                self.session._needs_visual_evidence(
                    anchor, "What is the total?", editing=False
                )
            )
            self.assertTrue(
                self.session._needs_visual_evidence(
                    anchor, "Inspect layout", editing=False
                )
            )
            self.assertEqual(
                self.session._needs_visual_evidence(
                    anchor, "Change color", editing=True
                ),
                kind != "excel",
            )
            if kind != "excel":
                anchor.locator = {"rect": [1, 2, 3, 4]}
                self.assertTrue(
                    self.session._needs_visual_evidence(anchor, "Rewrite", editing=True)
                )
                anchor.locator = {}
                self.assertTrue(
                    self.session._needs_visual_evidence(anchor, "Rewrite", editing=True)
                )

    def test_pdf_quote_gate_ignores_unrelated_ocr_but_requires_selected_ocr(self):
        anchor = self.session.anchor("p20:'Selectable text'")
        row = self.index.page(20)
        row.lines.append({"text": "Raster logo", "ocr": True})
        for editing in (False, True):
            self.assertFalse(
                self.session._needs_visual_evidence(
                    anchor, "Explain this sentence", editing=editing
                )
            )
        self.assertFalse(
            self.session._needs_visual_evidence(anchor, "Change font", editing=True)
        )
        row.lines.append({"text": "Selectable text", "ocr": True})
        self.assertTrue(
            self.session._needs_visual_evidence(
                anchor, "Rewrite sentence", editing=True
            )
        )
        row.lines = [{"text": "Raster logo", "ocr": True}]
        self.assertTrue(
            self.session._needs_visual_evidence(
                anchor, "Rewrite sentence", editing=True
            )
        )
        anchor.locator.pop("quote")
        self.assertTrue(
            self.session._needs_visual_evidence(anchor, "Explain", editing=False)
        )

    def test_orphan_apply_passes_cached_index(self):
        self.index.sha256 = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.source_mock.return_value = pdf.PdfSources([], {})
        anchor = self.session.anchor("p20:'Selectable text'")
        edits = [
            {
                "type": "replace_rect_text",
                "page": 20,
                "quote": "Selectable text",
                "text": "Updated text",
            }
        ]
        progress = []
        with (
            patch.object(
                self.session,
                "_plan",
                return_value={"summary": "Edit text", "edits": edits},
            ),
            patch.object(
                pdf,
                "apply_orphan_pdf_edit",
                side_effect=pdf.PdfError("stop at mutation"),
            ) as apply,
        ):
            with self.assertRaisesRegex(pdf.PdfError, "stop at mutation"):
                self.session.apply(
                    "Rewrite sentence", anchor=anchor, on_progress=progress.append
                )
        self.assertEqual([e["phase"] for e in progress], ["locate", "think", "verify"])
        self.assertTrue(all(e["thought"] == "" for e in progress))
        self.index_mock.assert_called_once()
        apply.assert_called_once()
        self.assertEqual(apply.call_args.args, (self.path.resolve(), edits))
        self.assertIs(apply.call_args.kwargs["index"], self.index)
        self.assertEqual(apply.call_args.kwargs["summary"], "Edit text")
        self.assertTrue(apply.call_args.kwargs["prepare_only"])

    def test_canvas_reload_requests_document_load_before_returning(self):
        import glass_web_app as web

        client = Mock(socket_path=self.root / "browse.sock")
        client.request.return_value = {}
        live = Mock()
        context = {
            "project_root": self.root,
            "tokens": {},
            "primitives": {},
            "proto_routes": [],
            "design_path": None,
        }
        args = SimpleNamespace(url="http://localhost:3000", json=True)
        with (
            patch.object(web, "load_design_context", return_value=context),
            patch.object(web, "build_configured_overlay_script", return_value=""),
            patch.object(web, "LiveEditSession", return_value=live),
            patch.object(web, "BrowseDaemonClient", return_value=client),
            patch.object(web, "_prepare_session_lifecycle"),
            patch.object(
                web, "_push_blade", side_effect=lambda session: session.browser_reload()
            ),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(web.run_canvas(args), 0)
        client.request.assert_any_call({"action": "reload", "waitUntil": "load"})

    def test_ask_and_apply_use_gate_not_unconditional_images(self):
        anchor = self.session.anchor("p20:'Selectable text'")
        response = {
            "mechanics": "",
            "answer": "Answer",
            "citations": [],
            "suggested_edit": None,
        }
        self.session.router.ask_socratic = Mock(return_value=response)
        with patch.object(
            self.session, "context", wraps=self.session.context
        ) as context:
            self.session.ask("What is the total?", anchor=anchor)
            self.assertFalse(context.call_args.kwargs["images"])
        with (
            patch.object(self.session, "context", return_value=({}, [])) as context,
            patch.object(
                self.session,
                "_plan",
                side_effect=core.GlassError("stop before mutation"),
            ),
        ):
            with self.assertRaisesRegex(core.GlassError, "stop before mutation"):
                self.session.apply("Rewrite sentence", anchor=anchor)
            self.assertFalse(context.call_args.kwargs["images"])

    def test_workbook_anchor_and_context_reuse_real_parse_then_external_change(self):
        path = self.root / "book.csv"
        path.write_text("Name,Value\nInput,2\n")
        session = sessions.GlassSession(core.classify_target(str(path)))
        self.addCleanup(session.close)
        with patch.object(
            sessions.excel,
            "load_workbook_model",
            wraps=sessions.excel.load_workbook_model,
        ) as load:
            anchor = session.anchor()
            context, _ = session.context(anchor)
            self.assertEqual(load.call_count, 1)
            path.write_text("Name,Value\nInput,200\n")
            session.context(anchor)
            self.assertEqual(load.call_count, 2)
            session._invalidate_cache()
            session.context(anchor)
            self.assertEqual(load.call_count, 3)

    def test_xlsx_archive_cache_is_invalidated_by_workbook_mutation_and_undo(self):
        path = self.root / "book.xlsx"
        excel = sessions.excel
        with zipfile.ZipFile(path, "w") as archive:
            entries = {
                "[Content_Types].xml": f'<Types xmlns="{excel.CT}"><Default Extension="xml" ContentType="application/xml"/></Types>',
                "xl/workbook.xml": f'<workbook xmlns="{excel.NS}" xmlns:r="{excel.REL}"><sheets><sheet name="Inputs" sheetId="1" r:id="rId1"/></sheets></workbook>',
                "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{excel.PKG}"><Relationship Id="rId1" Type="{excel.REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
                "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{excel.NS}"><sheetData><row r="1"><c r="A1"><v>2</v></c></row></sheetData></worksheet>',
            }
            for name, text in entries.items():
                archive.writestr(name, text)
        session = sessions.GlassSession(core.classify_target(str(path)))
        self.addCleanup(session.close)
        with patch.object(
            excel, "load_workbook_model", wraps=excel.load_workbook_model
        ) as load:
            anchor = session.anchor("Inputs!A1")
            session.context(anchor)
            self.assertEqual(load.call_count, 1)
        self.assertEqual(
            session._workbook_model().sheets["Inputs"].cells["A1"].value, 2
        )
        session.apply_workbook(
            [{"op": "set_cell", "sheet": "Inputs", "cell": "A1", "value": 200}],
            "Changed input",
        )
        self.assertIsNone(session._workbook_cache)
        self.assertEqual(
            session._workbook_model().sheets["Inputs"].cells["A1"].value, 200
        )
        session.undo()
        self.assertIsNone(session._workbook_cache)
        self.assertEqual(
            session._workbook_model().sheets["Inputs"].cells["A1"].value, 2
        )

    def test_mutation_and_undo_revert_clear_cache_even_on_failure(self):
        for action, method, kwargs in (
            (lambda: self.session.undo("tx-1"), "undo", {}),
            (lambda: self.session.revert_to("original"), "revert_to", {}),
            (lambda: self.session.revert_all(), "revert_all", {}),
        ):
            self.session._pdf_state()
            with patch.object(
                self.session.journal,
                method,
                side_effect=core.GlassError("failed mutation"),
            ):
                with self.assertRaises(core.GlassError):
                    action()
            self.assertIsNone(self.session._pdf_cache)


class CLIAndRouterTests(unittest.TestCase):
    def test_api_timeout_defaults_and_override_reach_provider(self):
        for model, spec in harness.MODELS.items():
            for override, expected in (("", spec.timeout), ("0.2", 0.2)):
                provider = Mock(return_value={"answer": "ok"})
                router = core.GlassModelRouter(model, harness="api")
                with (
                    patch.dict(os.environ, {"AGENT_DO_GLASS_TIMEOUT": override}),
                    patch.dict(
                        sys.modules, {"ai_router": SimpleNamespace(llm_call=provider)}
                    ),
                    patch.object(core, "hydrate_credentials") as hydrate,
                ):
                    self.assertEqual(router._call([], {}, [], None), {"answer": "ok"})
                self.assertEqual(provider.call_args.kwargs["timeout_seconds"], expected)
                hydrate.assert_called_once()

    def test_invalid_api_timeout_fails_before_credentials_or_provider(self):
        for value in ("0", "-1", "bad", "nan", "inf", " "):
            router = core.GlassModelRouter("neon", harness="api")
            provider = Mock()
            with (
                patch.dict(os.environ, {"AGENT_DO_GLASS_TIMEOUT": value}),
                patch.dict(
                    sys.modules, {"ai_router": SimpleNamespace(llm_call=provider)}
                ),
                patch.object(core, "hydrate_credentials") as hydrate,
            ):
                with self.assertRaisesRegex(
                    harness.HarnessError, "positive number of seconds"
                ):
                    router._api_call("neon", [], {}, [])
                with self.assertRaisesRegex(
                    core.GlassError, "positive number of seconds"
                ):
                    router._call([], {}, [], None)
            hydrate.assert_not_called()
            provider.assert_not_called()

    def test_pdf_subprocess_default_budget_and_explicit_override(self):
        with patch.object(
            pdf.subprocess, "run", return_value=SimpleNamespace(stdout="ok")
        ) as run:
            self.assertEqual(pdf._run(["pdf-helper"]), "ok")
            self.assertEqual(run.call_args.kwargs["timeout"], 300)
            pdf._run(["pdf-helper"], timeout=12)
            self.assertEqual(run.call_args.kwargs["timeout"], 12)

    def test_parser_and_router_default_and_auto_fallback(self):
        for verb in ("open", "ask", "apply"):
            args = glass.build_parser().parse_args([verb, "binder.pdf"])
            self.assertIs(args.model, harness.DEFAULT_MODEL)
            self.assertEqual(args.model, "neon")
        router = core.GlassModelRouter()
        self.assertEqual(
            (router.model, router.harness, router.effort), ("neon", "auto", "auto")
        )
        with (
            patch.object(harness.shutil, "which", return_value=None),
            patch.object(router, "_api_call", return_value={"answer": "ok"}) as api,
        ):
            router._call([], {"required": ["answer"]}, [], None)
            self.assertEqual(api.call_args.args[0], "neon")
            self.assertEqual(router.harness, "api")

    def test_warm_auth_fallback_and_explicit_failure(self):
        for backend in ("auto", "agy"):
            pool = Mock()
            pool.run.side_effect = harness.HarnessUnauthenticated(
                "agy is unauthenticated"
            )
            router = core.GlassModelRouter(harness=backend, warm_pool=pool)
            with (
                patch.object(harness.shutil, "which", return_value="agy"),
                patch.object(
                    router, "_api_call", return_value={"answer": "api"}
                ) as api,
            ):
                if backend == "auto":
                    self.assertEqual(router._call([], {}, [], None), {"answer": "api"})
                    self.assertTrue(api.call_args.kwargs["require_credentials"])
                else:
                    with self.assertRaises(core.GlassError):
                        router._call([], {}, [], None)
                    api.assert_not_called()

    def test_router_prewarm_override_guards(self):
        for kwargs in (
            {"model_callable": Mock()},
            {"harness_runner": Mock()},
            {"harness": "api"},
            {"model": "opus"},
        ):
            pool = Mock()
            with patch.object(harness.shutil, "which", return_value="fake"):
                router = core.GlassModelRouter(warm_pool=pool, **kwargs)
                router.prewarm_async()
                pool.prewarm_async.assert_not_called()
        pool = Mock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(harness.shutil, "which", return_value="agy"),
        ):
            router = core.GlassModelRouter(warm_pool=pool)
            router.prewarm_async()
            pool.prewarm_async.assert_called_once_with("neon", "low", (), briefing="")
        router.close()
        pool.close.assert_called_once()

    def test_open_document_closes_on_setup_error_without_app_launch(self):
        session = Mock(target=SimpleNamespace(kind="pdf"))
        args = SimpleNamespace(reset=False, fresh=False)
        with patch.object(
            pdf,
            "ensure_pdf_glass_binary",
            side_effect=RuntimeError("fixture setup failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "fixture setup failure"):
                sessions.open_document(session, args)
        session.prewarm_async.assert_called_once()
        session.close.assert_called_once()

    def test_workbook_open_closes_session_and_server(self):
        session = Mock(target=SimpleNamespace(kind="excel"))
        args = SimpleNamespace(reset=False, fresh=False, sheet=None)
        server = Mock(url="http://localhost:9999")
        with (
            patch.object(sessions.excel, "ExcelGlassServer") as factory,
            redirect_stdout(io.StringIO()),
        ):
            factory.return_value.start.return_value = server
            self.assertEqual(sessions.open_document(session, args), 0)
        server.worker.join.assert_called_once()
        server.close.assert_called_once()
        session.close.assert_called_once()

    def test_cli_closes_one_shot_sessions_on_success_and_failure(self):
        for failure in (False, True):
            session = Mock()
            session.inspect.return_value = {"snapshot": {}}
            if failure:
                session.inspect.side_effect = core.GlassError("fixture error")
            with (
                patch.object(sessions, "GlassSession", return_value=session),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(
                    glass.main(["inspect", "binder.pdf"]), 2 if failure else 0
                )
            session.close.assert_called_once()


class DesktopRoutingTests(unittest.TestCase):
    def test_excel_backend_routing_and_browser_policy(self):
        import glass_desktop_app as desktop

        class Output(io.StringIO):
            def isatty(self):
                return True

        for backend, available, native, browser in (
            ("auto", True, True, False),
            ("auto", False, False, True),
            ("native", False, True, False),
            ("web", True, False, True),
        ):
            with self.subTest(backend=backend, available=available):
                session = Mock(
                    target=SimpleNamespace(kind="excel"), path=Path("/fixture.xlsx")
                )
                args = SimpleNamespace(reset=False, fresh=False, sheet="36-Month P&L")
                server = SimpleNamespace(
                    url="http://127.0.0.1:9999", worker=Mock(), close=Mock()
                )
                server.start = lambda: server
                created = []

                def factory(*args, **kwargs):
                    created.append(args)
                    return server

                with (
                    patch.dict(
                        os.environ,
                        {
                            "AGENT_DO_GLASS_EXCEL_BACKEND": backend,
                            "AGENT_DO_GLASS_NO_BROWSER": "0",
                        },
                    ),
                    patch.object(sessions.excel, "ExcelGlassServer", factory),
                    patch.object(
                        desktop.ExcelDesktopAdapter,
                        "is_available",
                        return_value=available,
                    ),
                    patch.object(
                        desktop, "open_native_document", return_value=0
                    ) as open_native,
                    patch.object(sessions.webbrowser, "open") as open_browser,
                    redirect_stdout(Output()) as output,
                ):
                    self.assertEqual(sessions.open_document(session, args), 0)
                self.assertEqual(open_native.called, native)
                self.assertEqual(open_browser.called, browser)
                self.assertEqual(bool(created), not native)
                if not native:
                    expected = "http://127.0.0.1:9999/?sheet=36-Month+P%26L"
                    self.assertEqual(json.loads(output.getvalue())["url"], expected)
                    open_browser.assert_called_once_with(expected)
                    server.worker.join.assert_called_once()
                    server.close.assert_called_once()
                session.close.assert_called_once()

    def test_invalid_backend_closes_session_without_launching(self):
        import glass_desktop_app as desktop

        session = Mock(target=SimpleNamespace(kind="excel"), path=Path("/fixture.xlsx"))
        args = SimpleNamespace(reset=False, fresh=False, sheet=None)
        with (
            patch.dict(os.environ, {"AGENT_DO_GLASS_EXCEL_BACKEND": "bad"}),
            patch.object(desktop, "open_native_document") as native,
            patch.object(sessions.excel, "ExcelGlassServer") as server,
            self.assertRaisesRegex(core.GlassError, "auto, native, or web"),
        ):
            sessions.open_document(session, args)
        native.assert_not_called()
        server.assert_not_called()
        session.close.assert_called_once()

    def test_browser_opt_out_and_noninteractive_stdout(self):
        for tty, opt_out in ((True, "1"), (False, "0")):
            with self.subTest(tty=tty, opt_out=opt_out):
                session = Mock(
                    target=SimpleNamespace(kind="excel"), path=Path("/fixture.xlsx")
                )
                args = SimpleNamespace(reset=False, fresh=False, sheet=None)
                server = SimpleNamespace(
                    url="http://127.0.0.1:9999", worker=Mock(), close=Mock()
                )
                server.start = lambda: server
                output = io.StringIO()
                output.isatty = lambda: tty
                with (
                    patch.dict(
                        os.environ,
                        {
                            "AGENT_DO_GLASS_EXCEL_BACKEND": "web",
                            "AGENT_DO_GLASS_NO_BROWSER": opt_out,
                        },
                    ),
                    patch.object(
                        sessions.excel, "ExcelGlassServer", lambda *a, **kw: server
                    ),
                    patch.object(sessions.webbrowser, "open") as browser,
                    redirect_stdout(output),
                ):
                    sessions.open_document(session, args)
                browser.assert_not_called()
                server.close.assert_called_once()


class OneTurnContracts(unittest.TestCase):
    def test_adaptive_effort_preserves_public_auto_and_explicit_override(self):
        for backend, model, local in (
            ("agy", "neon", "low"),
            ("claude", "opus", "medium"),
            ("codex", "astra", "medium"),
        ):
            router = core.GlassModelRouter(
                model, harness=backend, model_callable=Mock()
            )
            for loc in (
                {"quote": "text"},
                {"selector": "h1"},
                {"path": "file.py"},
                {"range": "A1:C5"},
            ):
                self.assertEqual(router.effective_effort("Fit this", loc), local)
                self.assertEqual(
                    router.effective_effort("Reconcile across all pages", loc), "high"
                )
            for loc in (
                {},
                {"rect_pt": [1, 2, 3, 4]},
                {"range": "A:Z"},
                {"range": "A1:XFD1048576"},
                {"scope": "workbook", "range": "A1:B5"},
            ):
                self.assertEqual(router.effective_effort("Check it", loc), "high")
            for effort in harness.EFFORT_CHOICES[1:]:
                pinned = core.GlassModelRouter(model, harness=backend, effort=effort)
                self.assertEqual(
                    pinned.effective_effort("audit", {"quote": "x"}), effort
                )
            self.assertEqual(router.effort, "auto")
        calls = Mock(
            return_value={
                "mechanics": "",
                "answer": "OK",
                "citations": [],
                "contradictions": [],
                "suggested_edit": None,
            }
        )
        router = core.GlassModelRouter("neon", model_callable=calls)
        router.ask_socratic(
            "Fit?",
            anchor=core.GlassAnchor("a", "pdf_region", "Selected", {"quote": "x"}, {}),
        )
        self.assertEqual(calls.call_args.kwargs["effort"], "low")
        self.assertEqual(router.effort, "auto")
        router.ask_socratic("Audit the whole document")
        self.assertEqual(calls.call_args.kwargs["effort"], "high")

    def test_stream_public_status_partial_escapes_throttle_and_reasoning_exclusion(
        self,
    ):
        events = []
        stream = harness._PublicStatusStream(events.append)
        with patch.object(harness.time, "monotonic", side_effect=[1, 1.01, 1.2, 1.21]):
            for chunk in (
                '{"thought":"Checking ',
                "the ",
                '\\"heading\\"',
                ' now"}',
            ):
                stream.feed({"event": "step_update", "step": {"text_delta": chunk}})
        self.assertEqual(len(events), 2)
        self.assertEqual(events[-1]["thought"], 'Checking the "heading"')
        stream.feed(
            {
                "event": "step_update",
                "step": {"type": "thinking", "text_delta": '{"thought":"private"}'},
            }
        )
        stream.finish({"thought": 'Checking the "heading" now'})
        self.assertEqual(events[-1]["thought"], 'Checking the "heading" now')
        self.assertNotIn("private", json.dumps(events))
        stream.feed({"event": "step_update", "step": {"type": "tool_call"}})

    def test_long_turn_progress_advances_within_every_step_and_completes(self):
        for count in (1, 4, 16):
            steps = [{"id": str(n), "label": str(n)} for n in range(count)]
            for process, scene in sessions.PROCESS_CATALOG.items():
                fill = scene["gauge_mode"] == "fill"
                for step in steps:
                    values = []
                    for elapsed in (0, 10, 60, 180, 480, 900, 1800):
                        with patch.object(
                            sessions.time, "monotonic", return_value=elapsed
                        ):
                            state = sessions.compute_progress_state(
                                steps=steps,
                                active_step_id=step["id"],
                                thought="",
                                started_monotonic=0,
                                effort="high",
                                localized=False,
                                seed="long turn",
                                process=process,
                            )
                        values.append(state["boss_hp"])
                        self.assertGreater(state["boss_hp"], 0.08)
                        self.assertLessEqual(state["boss_hp"], 1.0)
                        if fill:
                            self.assertLess(state["boss_hp"], 0.95)
                    with self.subTest(count=count, process=process, step=step["id"]):
                        for before, after in zip(values, values[1:]):
                            self.assertGreater(
                                after if fill else before, before if fill else after
                            )
                state = sessions.compute_progress_state(
                    steps=steps,
                    active_step_id=None,
                    thought="",
                    started_monotonic=0,
                    effort="high",
                    localized=False,
                    seed="done",
                    process=process,
                )
                self.assertEqual(state["boss_hp"], 1.0 if fill else 0.0)

    def test_progress_thresholds_completion_and_ticker_cleanup(self):
        steps = [
            {"id": i, "label": i} for i in ("locate", "think", "verify", "publish")
        ]
        for elapsed, expected in ((2.999, False), (3.0, True), (6, True)):
            with patch.object(sessions.time, "monotonic", return_value=100 + elapsed):
                state = sessions.compute_progress_state(
                    steps=steps,
                    active_step_id="think",
                    thought="Checking text",
                    started_monotonic=100,
                    effort="low",
                    localized=True,
                    seed="fit text",
                    process="fit_line",
                )
            self.assertEqual(state["boss_mode"], expected)
            self.assertEqual(state["boss_name"], "Line-Wrap Hydra")
            self.assertEqual(state["steps"][0]["state"], "done")
        seed = "reading"
        with patch.object(sessions.time, "monotonic", return_value=106):
            state = sessions.compute_progress_state(
                steps=steps,
                active_step_id="think",
                thought="Checking",
                started_monotonic=100,
                effort="high",
                localized=False,
                seed=seed,
            )
        self.assertTrue(state["boss_mode"])
        events = []
        session = SimpleNamespace(
            router=core.GlassModelRouter(),
            target=SimpleNamespace(kind="pdf"),
            next_reading_scene=lambda seed: sessions.select_reading_scene(
                seed, target_kind="pdf"
            ),
        )
        ticker = sessions._TurnProgress(
            events.append, session, "fit", {"quote": "x"}, mode="apply"
        )
        with self.assertRaises(ValueError):
            with ticker as update:
                update({"phase": "verify", "thought": "Verifying"})
                raise ValueError("Stop")
        self.assertFalse(ticker.thread.is_alive())
        self.assertFalse(events[-1]["active"])
        self.assertEqual(events[-1]["boss_hp"], 0.0)
        self.assertIn("Stopped", events[-1]["thought"])
        self.assertEqual(events[-1]["steps"][2]["state"], "failed")
        self.assertEqual(events[-1]["steps"][3]["state"], "pending")


class ProcessStateMachineTests(unittest.TestCase):
    discovery = {"explain", "synthesize", "audit", "lineage"}
    craft = {"restyle", "structure", "model_data", "draft"}
    battle = {"fit_line", "cut_slop", "fix_layout", "fix_formula", "reconcile_drift"}

    def response(self, process):
        action = "answer" if process in self.discovery else "edit"
        return {
            "action": action,
            "process": process,
            "thought": "Checking the target.",
            "summary": "Updated target." if action == "edit" else "",
            "edits": (
                [{"file": "x", "search": "a", "replace": "b"}]
                if action == "edit"
                else []
            ),
            "mechanics": "",
            "answer": (
                "This follows from the supplied evidence." if action == "answer" else ""
            ),
            "citations": [],
        }

    def test_all_processes_domain_steps_and_scene_gauges(self):
        self.assertEqual(
            set(sessions.PROCESS_CATALOG), self.discovery | self.craft | self.battle
        )
        for process in sessions.PROCESS_CATALOG:
            for target in ("pdf", "excel", "web", "native_app"):
                for localized in (True, False):
                    with self.subTest(
                        process=process, target=target, localized=localized
                    ):
                        inquiry = process in self.discovery
                        steps = sessions.steps_for_process(
                            process,
                            target_kind=target,
                            model_title="Astra",
                            localized=localized,
                        )
                        ids = [step["id"] for step in steps]
                        self.assertEqual(
                            ids,
                            (
                                ["locate", "think", "publish"]
                                if inquiry
                                else ["locate", "think", "verify", "publish"]
                            ),
                        )
                        labels = " ".join(row["label"] for row in steps)
                        self.assertIn("Astra", labels)
                        if inquiry:
                            self.assertNotIn("typesetting", labels.lower())
                            self.assertNotIn("checkpoint", labels.lower())
                        else:
                            expected = {
                                "pdf": "Verifying and typesetting",
                                "excel": "Recalculating dependent formulas",
                            }.get(target, "Applying live source patch")
                            self.assertEqual(steps[2]["label"], expected)
                        states = []
                        for index, phase in enumerate(ids + [None]):
                            with patch.object(
                                sessions.time, "monotonic", return_value=100 + index
                            ):
                                states.append(
                                    sessions.compute_progress_state(
                                        steps=steps,
                                        active_step_id=phase,
                                        thought="",
                                        started_monotonic=100,
                                        effort="low",
                                        localized=localized,
                                        seed="test",
                                        process=process,
                                    )
                                )
                        fill = process not in self.battle
                        gauges = [state["boss_hp"] for state in states]
                        self.assertEqual(gauges, sorted(gauges, reverse=not fill))
                        self.assertEqual(gauges[-1], 1.0 if fill else 0.0)
                        for state in states:
                            self.assertEqual(
                                state["gauge_mode"], "fill" if fill else "drain"
                            )
                            self.assertEqual(
                                state["scene_family"],
                                (
                                    "discovery"
                                    if inquiry
                                    else "craft" if fill else "battle"
                                ),
                            )
                            scene = sessions.PROCESS_CATALOG[process]
                            for field, key in (
                                ("boss_name", "title"),
                                ("scene_completion", "completion"),
                                ("backdrop_asset", "backdrop"),
                                ("actor_asset", "actor"),
                                ("mote_asset", "mote"),
                                ("prop_asset", "prop"),
                            ):
                                self.assertEqual(state[field], scene[key])
                            self.assertGreaterEqual(state["boss_hp"], 0)
                            self.assertLessEqual(state["boss_hp"], 1)

    def test_schema_order_validation_and_subtraction(self):
        for schema in sessions.INTERACT_SCHEMA.values():
            self.assertEqual(
                list(schema["properties"]),
                [
                    "action",
                    "process",
                    "thought",
                    "summary",
                    "edits",
                    "answer",
                    "mechanics",
                    "citations",
                ],
            )
            self.assertNotIn("suggested_edit", json.dumps(schema))
        self.assertNotIn("suggested_edit", sessions.INTERACT_PROMPT)
        schema = sessions.INTERACT_SCHEMA["code"]
        for process in sessions.PROCESS_CATALOG:
            answer = self.response(process)
            events = []
            model = Mock(return_value=answer)
            router = core.GlassModelRouter(model_callable=model)
            kwargs = dict(
                context={},
                json_schema=schema,
                system_prompt=sessions.INTERACT_PROMPT,
                on_progress=events.append,
            )
            self.assertEqual(router.plan_or_answer("Inspect target", **kwargs), answer)
            self.assertEqual(events[-1]["process"], process)
            self.assertEqual(events[-1]["action"], answer["action"])
            for invalid in (
                "unknown",
                [],
                None,
                "draft" if process in self.discovery else "explain",
            ):
                model.return_value = {**answer, "process": invalid}
                with (
                    self.subTest(process=process, invalid=invalid),
                    self.assertRaises(core.GlassError),
                ):
                    router.plan_or_answer("Inspect target", **kwargs)
            model.return_value = {**answer, "suggested_edit": "Unrequested change"}
            with self.assertRaises(core.GlassError):
                router.plan_or_answer("Inspect target", **kwargs)

    def test_mechanics_validation_and_shared_voice(self):
        for prompt in (sessions.INTERACT_PROMPT, core.SOCRATIC_PROMPT):
            self.assertIn(core.ANSWER_VOICE, prompt)
        kwargs = dict(
            context={},
            json_schema=sessions.INTERACT_SCHEMA["code"],
            system_prompt=sessions.INTERACT_PROMPT,
        )
        for process in ("explain", "fix_formula"):
            response = self.response(process)
            model = Mock(return_value=response)
            router = core.GlassModelRouter(model_callable=model)
            for invalid in (None, 1, [], {}):
                model.return_value = {**response, "mechanics": invalid}
                with self.assertRaises(core.GlassError):
                    router.plan_or_answer("Explain", **kwargs)
            model.return_value = {k: v for k, v in response.items() if k != "mechanics"}
            with self.assertRaises(core.GlassError):
                router.plan_or_answer("Explain", **kwargs)
            model.return_value = {**response, "mechanics": "The inputs are multiplied."}
            if process == "explain":
                self.assertEqual(
                    router.plan_or_answer("Explain", **kwargs)["mechanics"],
                    model.return_value["mechanics"],
                )
            else:
                with self.assertRaises(core.GlassError):
                    router.plan_or_answer("Change", **kwargs)
        response = {
            "process": "lineage",
            "answer": "Evidence drives the ranking.",
            "mechanics": "Scores add weighted evidence.",
            "citations": [],
            "contradictions": [],
            "suggested_edit": None,
        }
        model = Mock(return_value=response)
        router = core.GlassModelRouter(model_callable=model)
        self.assertEqual(router.ask_socratic("Why?"), response)
        for invalid in (None, 1, [], {}):
            model.return_value = {**response, "mechanics": invalid}
            with self.assertRaises(core.GlassError):
                router.ask_socratic("Why?")

    def test_nonstreaming_backends_emit_final_route(self):
        response = self.response("synthesize")
        for backend in ("fixture", "callable", "api"):
            with self.subTest(backend=backend):
                events = []
                router = core.GlassModelRouter(
                    harness="api", model_callable=Mock(return_value=response)
                )
                router._fixtures = [response] if backend == "fixture" else None
                if backend == "api":
                    router.model_callable = None
                with patch.object(router, "_api_call", return_value=response) as api:
                    router.plan_or_answer(
                        "Summarize",
                        context={},
                        json_schema=sessions.INTERACT_SCHEMA["code"],
                        system_prompt=sessions.INTERACT_PROMPT,
                        on_progress=events.append,
                    )
                self.assertEqual(
                    events[-1],
                    {
                        "phase": "thinking",
                        "action": "answer",
                        "process": "synthesize",
                        "thought": response["thought"],
                    },
                )
                self.assertEqual(api.call_count, int(backend == "api"))

    def test_route_tokens_arrive_before_status_with_every_chunk_boundary(self):
        for process in sessions.PROCESS_CATALOG:
            response = self.response(process)
            prefix = json.dumps({k: response[k] for k in ("action", "process")})[:-1]
            events = []
            stream = harness._PublicStatusStream(events.append)
            with patch.object(harness.time, "monotonic", return_value=1):
                for character in prefix:
                    stream.feed(
                        {"event": "step_update", "step": {"text_delta": character}}
                    )
            self.assertEqual(
                events[0],
                {"phase": "think", "action": response["action"], "thought": ""},
            )
            self.assertEqual(events[-1]["process"], process)
            self.assertEqual(events[-1]["thought"], "")
            stream.feed(
                {
                    "event": "step_update",
                    "step": {"text_delta": ', "thought":"Checking'},
                }
            )
            stream.finish(response)
            self.assertEqual(events[-1]["thought"], response["thought"])

    def test_stream_ignores_nested_fields_and_private_events(self):
        events = []
        stream = harness._PublicStatusStream(events.append)
        for kind in ("thinking", "reasoning", "thinking_delta", "reasoning_delta"):
            stream.feed(
                {
                    "event": "step_update",
                    "step": {
                        "type": kind,
                        "text_delta": json.dumps(self.response("audit")),
                    },
                }
            )
        stream.feed(
            {
                "event": "step_update",
                "step": {
                    "text_delta": json.dumps(
                        {
                            "edits": [
                                {
                                    "action": "edit",
                                    "process": "draft",
                                    "thought": "private nested",
                                }
                            ],
                            "answer": '"process":"audit"',
                            "action": "answer",
                            "process": "explain",
                        }
                    )
                },
            }
        )
        self.assertEqual(
            events,
            [
                {
                    "phase": "think",
                    "action": "answer",
                    "process": "explain",
                    "thought": "",
                }
            ],
        )

    def test_t0_modes_and_live_checklist_swap(self):
        session = SimpleNamespace(
            router=core.GlassModelRouter(),
            target=SimpleNamespace(kind="pdf"),
            next_reading_scene=lambda seed: sessions.select_reading_scene(
                seed, target_kind="pdf"
            ),
        )
        for mode, passive, expected in (
            ("ask", False, "explain"),
            (None, True, "explain"),
            ("apply", False, "fix_layout"),
            (None, False, None),
        ):
            events = []
            ticker = sessions._TurnProgress(
                events.append,
                session,
                "Inspect",
                {"quote": "x"},
                mode=mode,
                passive=passive,
            )
            ticker._emit()
            self.assertEqual(events[0]["process"], expected)
            self.assertEqual(
                len(events[0]["steps"]),
                2 if expected is None else 3 if expected == "explain" else 4,
            )
        ticker = sessions._TurnProgress(
            events.append, session, "Inspect", {}, mode="apply"
        )
        self.assertEqual(ticker.process, "draft")
        for process in sessions.PROCESS_CATALOG:
            ticker = sessions._TurnProgress(events.append, session, "Inspect", {})
            ticker.update({"action": sessions.PROCESS_CATALOG[process]["action"]})
            ticker.update({"process": process})
            self.assertEqual(events[-1]["process"], process)
            self.assertEqual(events[-1]["steps"][1]["state"], "active")
            self.assertEqual(
                len(events[-1]["steps"]), 3 if process in self.discovery else 4
            )

    def test_socratic_schema_and_legacy_default(self):
        self.assertEqual(next(iter(core.SOCRATIC_SCHEMA["properties"])), "process")
        model = Mock(
            return_value={
                "mechanics": "",
                "answer": "OK",
                "citations": [],
                "contradictions": [],
                "suggested_edit": None,
            }
        )
        router = core.GlassModelRouter(model_callable=model)
        self.assertEqual(router.ask_socratic("Why?")["process"], "explain")
        for process in self.discovery:
            model.return_value["process"] = process
            self.assertEqual(router.ask_socratic("Why?")["process"], process)
        model.return_value["process"] = "draft"
        with self.assertRaises(core.GlassError):
            router.ask_socratic("Why?")


class TwoActSceneTests(unittest.TestCase):
    def test_reading_catalog_matches_both_canonical_sources(self):
        self.assertEqual(len(sessions.READING_CATALOG), 13)
        self.assertEqual(sessions.READING_CATALOG, sprites.READING_SCENES)
        self.assertEqual(
            sessions.READING_CATALOG, sprites.load_sprite_manifest()["reading_scenes"]
        )
        for primary in sessions.SURFACE_READING_AFFINITY.values():
            self.assertEqual(len(set(primary)), 4)
            self.assertTrue(set(primary) <= sessions.READING_CATALOG.keys())

    @unittest.skipUnless(sys.platform == "darwin", "Apple SDK required")
    def test_native_manifest_loading_refuses_missing_malformed_and_unsafe(self):
        from glass_desktop_app import ensure_canvas_glass_binary

        for binary in (pdf.ensure_pdf_glass_binary(), ensure_canvas_glass_binary()):
            for manifest in (None, "{", json.dumps({"assets": {"../outside": {}}})):
                with self.subTest(binary=binary.name, manifest=manifest):
                    with tempfile.TemporaryDirectory() as directory:
                        if manifest is not None:
                            (Path(directory) / "sprites.json").write_text(manifest)
                        result = subprocess.run(
                            [str(binary), "--self-test"],
                            capture_output=True,
                            text=True,
                            env={**os.environ, "AGENT_DO_GLASS_SPRITES_DIR": directory},
                        )
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(
                            "Missing or malformed sprite manifest", result.stdout
                        )

    def test_surface_weighting_and_all_reading_scenes_are_reachable(self):
        for target, primary in sessions.SURFACE_READING_AFFINITY.items():
            choices = [
                sessions.select_reading_scene(str(i), target_kind=target)
                for i in range(2100)
            ]
            self.assertEqual(set(choices), set(sessions.READING_CATALOG))
            # Four preferred scenes have 12/21 of the deck's weight, rather
            # than 4/13. A fixed seed census keeps this test reproducible.
            fraction = sum(key in primary for key in choices) / len(choices)
            self.assertGreater(fraction, 0.52, target)
            self.assertLess(fraction, 0.62, target)
        for target in ("excel", "numbers", "data_sql"):
            self.assertEqual(
                set(sessions.SURFACE_READING_AFFINITY[target]),
                {"ticker_tape", "apothecary_scale", "clockmaker", "map_dividers"},
            )
        for target in ("pdf", "visual_asset", "slides"):
            self.assertTrue(
                {"jeweler_loupe", "light_table", "darkroom_tray"}
                <= set(sessions.SURFACE_READING_AFFINITY[target])
            )

    def test_identical_turns_rotate_reading_and_stream_into_action(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "page.html"
            path.write_text("<p>Target</p>")
            session = sessions.GlassSession(core.classify_target(str(path)))
            self.addCleanup(session.close)
            recent = []
            for process in ("restyle", "fix_layout", "lineage") * 2:
                events = []
                ticker = sessions._TurnProgress(events.append, session, "Inspect", {})
                with patch.object(
                    sessions.time, "monotonic", return_value=ticker.started + 3
                ):
                    with ticker:
                        reading = events[-1]
                        key = reading["reading_scene"]
                        self.assertNotIn(key, recent[-4:])
                        recent.append(key)
                        self.assertIsNone(reading["process"])
                        self.assertTrue(reading["boss_mode"])
                        self.assertEqual(
                            reading["actor_asset"],
                            sessions.READING_CATALOG[key]["actor"],
                        )
                        stream = harness._PublicStatusStream(ticker.update)
                        action = sessions.PROCESS_CATALOG[process]["action"]
                        for chunk in (
                            '{"action":' + json.dumps(action),
                            ',"process":' + json.dumps(process),
                            ',"thought":"Reading the selected target"',
                        ):
                            stream.feed(
                                {
                                    "event": "step_update",
                                    "step_update": {"text_delta": chunk},
                                }
                            )
                        # No finish() call: the live wire alone must morph the scene.
                        self.assertEqual(events[-1]["process"], process)
                        self.assertIsNone(events[-1]["reading_scene"])
                        self.assertEqual(
                            events[-1]["actor_asset"],
                            sessions.PROCESS_CATALOG[process]["actor"],
                        )
                        for step in ticker.steps[2:]:
                            ticker.update({"phase": step["id"]})
                            self.assertTrue(events[-1]["boss_mode"])
                self.assertFalse(events[-1]["active"])
                self.assertTrue(events[-1]["boss_mode"])
            self.assertEqual(len(session._recent_readings), 4)

    def test_step_update_envelopes_case_variants_and_nested_spoofs(self):
        for envelope in ("step_update", "step", "data"):
            for delta_key in ("text_delta", "textDelta"):
                events = []
                stream = harness._PublicStatusStream(events.append)
                response = json.dumps(
                    {
                        "edits": [
                            {
                                "action": "answer",
                                "process": "lineage",
                                "text": '"action":"edit","process":"fix_layout"',
                            }
                        ],
                        "answer": '"process":"audit"',
                        "action": "edit",
                        "process": "restyle",
                        "thought": "Checking the selected styles",
                    }
                )
                with patch.object(harness.time, "monotonic", side_effect=range(10000)):
                    for character in response:
                        stream.feed(
                            {"event": "step_update", envelope: {delta_key: character}}
                        )
                self.assertEqual(events[-1]["phase"], "think")
                self.assertEqual(events[-1]["action"], "edit")
                self.assertEqual(events[-1]["process"], "restyle")
                self.assertEqual(events[-1]["thought"], "Checking the selected styles")
                self.assertTrue(
                    all(e.get("process", "restyle") == "restyle" for e in events)
                )
                self.assertTrue(all(e.get("action", "edit") == "edit" for e in events))
        for key in ("tool_call", "toolCall"):
            events = []
            harness._PublicStatusStream(events.append).feed(
                {"event": "step_update", "step_update": {key: {"name": "inspect"}}}
            )
            self.assertEqual(events[0]["phase"], "tool")


class BrowserProvisioningTests(unittest.TestCase):
    def test_first_launch_cleanup_does_not_leak_return_trap_to_caller(self):
        script = (
            Path(__file__).resolve().parents[2] / "agent-browse/agent-browse"
        ).read_text()
        provision = (
            "ensure_browser_runtime() {"
            + script.split("ensure_browser_runtime() {", 1)[1].split(
                "\nstart_daemon() {", 1
            )[0]
        )
        # Run the production shell function with only package/network I/O faked.
        # An adversarial filename also proves the cleanup path is quoted as data.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "space ' quote $(touch injected)"
            root.mkdir()
            for status in ("0", "1"):
                shell = (
                    "set -euo pipefail\n"
                    + provision
                    + r"""
TMPDIR_ACTUAL="$1"
DAEMON_DIR="$1"
AGENT_BROWSER_EXECUTABLE_PATH=/fixture/browser
fixture_status="$2"
npm() { return "$fixture_status"; }
caller() {
    local actual=0
    ensure_browser_runtime || actual=$?
    [[ "$actual" == "$fixture_status" ]]
}
caller "$@"
[[ ! -d "$TMPDIR_ACTUAL/agent-browse-provision.lock" ]]
[[ -z "$(trap -p RETURN)" ]]
caller "$@"
[[ ! -e injected ]]
"""
                )
                result = subprocess.run(
                    ["bash", "-c", shell, "fixture", str(root), status],
                    capture_output=True,
                    text=True,
                    cwd=root,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


def rgba_png(width, height, pixels):
    """Tiny independent test encoder. Fixtures are never production sprite assets."""

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    rows = b"".join(
        b"\0" + bytes(pixels[y * width * 4 : (y + 1) * width * 4])
        for y in range(height)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def read_rgba_png(path):
    """Decode and CRC-check noninterlaced 8-bit RGBA PNGs using the stdlib."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    position, payload = 8, bytearray()
    ended = False
    while position < len(data):
        length = struct.unpack_from(">I", data, position)[0]
        kind = data[position + 4 : position + 8]
        body = data[position + 8 : position + 8 + length]
        crc = struct.unpack_from(">I", data, position + 8 + length)[0]
        assert zlib.crc32(kind + body) == crc, (path, kind)
        if kind == b"IHDR":
            width, height, depth, color, compression, filtering, interlace = (
                struct.unpack(">IIBBBBB", body)
            )
            assert (depth, color, compression, filtering, interlace) == (8, 6, 0, 0, 0)
        elif kind == b"IDAT":
            payload.extend(body)
        elif kind == b"IEND":
            ended = True
        position += length + 12
    assert ended and position == len(data)
    raw = zlib.decompress(payload)
    stride = width * 4
    assert len(raw) == (stride + 1) * height
    pixels, previous = bytearray(), bytearray(stride)
    for y in range(height):
        offset = y * (stride + 1)
        filter_type, row = raw[offset], bytearray(raw[offset + 1 : offset + 1 + stride])
        assert 0 <= filter_type <= 4
        for x in range(stride):
            left = row[x - 4] if x >= 4 else 0
            above = previous[x]
            upper_left = previous[x - 4] if x >= 4 else 0
            prediction = left + above - upper_left
            distances = [abs(prediction - v) for v in (left, above, upper_left)]
            paeth = (left, above, upper_left)[distances.index(min(distances))]
            row[x] = (
                row[x] + (0, left, above, (left + above) // 2, paeth)[filter_type]
            ) % 256
        pixels.extend(row)
        previous = row
    return width, height, pixels


class SpriteAssetTests(unittest.TestCase):
    def test_all_assets_have_valid_dimensions_alpha_density_and_no_chroma(self):
        manifest = sprites.load_sprite_manifest()
        keys = set(sprite_build.ASSET_KEYS)
        self.assertEqual(set(manifest["assets"]), keys)
        self.assertEqual(manifest["bosses"], sprite_build.BOSSES)
        for key in keys:
            with self.subTest(asset=key):
                asset = manifest["assets"][key]
                path = sprites.SPRITES_DIR / asset["filename"]
                width, height, pixels = read_rgba_png(path)
                self.assertEqual(
                    (width, height),
                    (560, 112) if key in sprite_build.BACKDROPS else (256, 64),
                )
                self.assertEqual((asset["width"], asset["height"]), (width, height))
                self.assertEqual(
                    asset["sha256"], hashlib.sha256(path.read_bytes()).hexdigest()
                )
                if key in sprite_build.BACKDROPS:
                    self.assertTrue(all(a == 255 for a in pixels[3::4]))
                    continue
                self.assertEqual(
                    (asset["frame_width"], asset["frame_height"], asset["frame_count"]),
                    (64, 64, 4),
                )
                self.assertEqual(set(pixels[3::4]), {0, 255})
                for i in range(0, len(pixels), 4):
                    r, g, b, a = pixels[i : i + 4]
                    self.assertFalse(r > 210 and b > 210 and g < 60 and a > 0)
                    if a == 0:
                        self.assertEqual((r, g, b), (0, 0, 0))
                for frame in range(4):
                    alpha = [
                        pixels[(y * width + frame * 64 + x) * 4 + 3]
                        for y in range(64)
                        for x in range(64)
                    ]
                    density = sum(a == 255 for a in alpha) / 4096
                    self.assertGreaterEqual(density, 0.04)
                    self.assertLessEqual(density, 0.85)
                    self.assertEqual([alpha[i] for i in (0, 63, 4032, 4095)], [0] * 4)
                    points = [
                        (x, y)
                        for y in range(64)
                        for x in range(64)
                        if alpha[y * 64 + x]
                    ]
                    xs, ys = [x for x, y in points], [y for x, y in points]
                    self.assertLessEqual(abs((min(xs) + max(xs)) / 2 - 32), 0.5)
                    if sprite_build.mode_for(key) == "projectile":
                        self.assertLessEqual(abs((min(ys) + max(ys)) / 2 - 32), 0.5)
                    else:
                        self.assertEqual(max(ys), 61)

    def test_shared_helpers_and_path_boundaries(self):
        urls = sprites.sprite_data_urls()
        self.assertEqual(set(urls), set(sprite_build.ASSET_KEYS))
        for key, url in urls.items():
            self.assertTrue(url.startswith("data:image/png;base64,"))
            self.assertEqual(
                b64decode(url.split(",", 1)[1]),
                (sprites.SPRITES_DIR / f"{key}.png").read_bytes(),
            )
        urls.clear()
        self.assertGreaterEqual(len(sprites.sprite_data_urls()), 8)
        self.assertEqual(
            len(sprites.sprite_data_urls()),
            len(sprites.load_sprite_manifest()["assets"]),
        )
        for name, key in sprite_build.BOSSES.items():
            self.assertEqual(sprites.boss_key_for_name(name), key)
        self.assertEqual(sprites.boss_key_for_name("UNKNOWN"), "boss-golem")
        self.assertEqual(sprites.boss_key_for_name("HYDRA"), "boss-hydra")
        self.assertEqual(
            sprites.resolve_sprite_file("boss-golem.png"),
            sprites.SPRITES_DIR / "boss-golem.png",
        )
        for path in (
            "../boss-golem.png",
            "sub/boss-golem.png",
            "sub\\boss.png",
            "/boss-golem.png",
            "",
            "sprites.json",
            "missing.png",
            "bad\0.png",
        ):
            self.assertIsNone(sprites.resolve_sprite_file(path))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assets = root / "assets"
            assets.mkdir()
            (root / "outside.png").write_bytes(b"outside")
            (assets / "escape.png").symlink_to(root / "outside.png")
            (assets / "loop.png").symlink_to(assets / "loop.png")
            with patch.object(sprites, "SPRITES_DIR", assets):
                self.assertIsNone(sprites.resolve_sprite_file("escape.png"))
                self.assertIsNone(sprites.resolve_sprite_file("loop.png"))


@unittest.skipUnless(
    sys.platform == "darwin", "Native packer requires macOS CoreGraphics"
)
class SpritePackerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.packer = cls.root / "sprite-packer"
        subprocess.run(
            [
                "swiftc",
                "-O",
                str(Path(sprites.__file__).with_name("sprite_packer.swift")),
                "-o",
                str(cls.packer),
            ],
            check=True,
            capture_output=True,
            timeout=240,
        )

    def fixture(self, count=4, *, far_accessory=False):
        width, height = 512, 288
        pixels = bytearray([255, 0, 255, 255] * width * height)

        def rect(left, top, w, h, color):
            for y in range(top, top + h):
                for x in range(left, left + w):
                    pixels[(y * width + x) * 4 : (y * width + x + 1) * 4] = bytes(color)

        for n in range(count):
            x = 10 + n * (490 // count)
            # Unequal offsets and bounds deliberately cross mathematical grid cells.
            w, h, top = 52 + n * 3, 60 + n * 5, 80 + n * 7
            rect(x - 2, top - 2, w + 4, h + 4, (160, 50, 160, 255))
            rect(x, top, w, h, (35, 110 + n * 10, 180, 255))
            rect(x + 10, top + 10, 8, 10, (255, 0, 255, 255))
            rect(x + w + 3, top + 20, 4, 5, (60, 230, 240, 255))
            if n == 0:
                # A thin source extremity may vanish under nearest sampling;
                # registration must use the resulting opaque silhouette.
                rect(x + 2, top + h, 1, 1, (35, 110, 180, 255))
        rect(500, 280, 1, 1, (0, 255, 0, 255))  # subthreshold border dust
        if far_accessory:
            rect(240, 250, 4, 4, (0, 255, 0, 255))
        return rgba_png(width, height, pixels)

    def run_packer(self, data, mode="fighter"):
        source, output = self.root / "input.png", self.root / "output.png"
        source.write_bytes(data)
        result = subprocess.run(
            [str(self.packer), mode, str(source), str(output)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result, output

    def test_native_extraction_holes_spill_accessories_scale_and_registration(self):
        result, output = self.run_packer(self.fixture())
        self.assertEqual(result.returncode, 0, result.stderr)
        width, height, pixels = read_rgba_png(output)
        self.assertEqual((width, height), (256, 64))
        bounds = []
        for frame in range(4):
            points = [
                (x, y)
                for y in range(64)
                for x in range(64)
                if pixels[(y * width + frame * 64 + x) * 4 + 3]
            ]
            bounds.append(
                (
                    min(x for x, y in points),
                    min(y for x, y in points),
                    max(x for x, y in points),
                    max(y for x, y in points),
                )
            )
            self.assertEqual(bounds[-1][3], 61)
            self.assertLessEqual(bounds[-1][2] - bounds[-1][0] + 1, 58)
            self.assertLessEqual(bounds[-1][3] - bounds[-1][1] + 1, 58)
            colors = [
                tuple(
                    pixels[
                        (y * width + frame * 64 + x)
                        * 4 : (y * width + frame * 64 + x)
                        * 4
                        + 3
                    ]
                )
                for x, y in points
            ]
            self.assertIn((60, 230, 240), colors)  # detached accessory survives
            self.assertNotIn((160, 50, 160), colors)  # two-pixel fringe removed
            left, top, right, bottom = bounds[-1]
            self.assertTrue(
                any(
                    pixels[(y * width + frame * 64 + x) * 4 + 3] == 0
                    for y in range(top + 6, top + 15)
                    for x in range(left + 6, left + 15)
                )
            )
        # A common scale preserves the deliberate height differences.
        heights = [bottom - top + 1 for left, top, right, bottom in bounds]
        self.assertEqual(heights, sorted(set(heights)))
        result, output = self.run_packer(self.fixture(), "projectile")
        self.assertEqual(result.returncode, 0, result.stderr)
        _, _, pixels = read_rgba_png(output)
        for frame in range(4):
            ys = [
                y
                for y in range(64)
                for x in range(64)
                if pixels[(y * 256 + frame * 64 + x) * 4 + 3]
            ]
            self.assertLessEqual(abs((min(ys) + max(ys)) / 2 - 32), 0.5)

    def test_native_rejects_wrong_count_and_remote_blobs(self):
        for data in (
            self.fixture(3),
            self.fixture(5),
            self.fixture(far_accessory=True),
        ):
            result, _ = self.run_packer(data)
            self.assertNotEqual(result.returncode, 0)
        result, _ = self.run_packer(b"invalid PNG")
        self.assertNotEqual(result.returncode, 0)

    def test_native_arena_is_opaque_and_center_cropped_without_vertical_flip(self):
        pixels = bytearray([6, 14, 28, 255] * 560 * 200)
        for y in range(136, 156):  # last 20 rows of central 112px crop
            for x in range(560):
                pixels[(y * 560 + x) * 4 : (y * 560 + x + 1) * 4] = bytes(
                    (50, 80, 90, 255)
                )
        result, output = self.run_packer(rgba_png(560, 200, pixels), "arena")
        self.assertEqual(result.returncode, 0, result.stderr)
        width, height, packed = read_rgba_png(output)
        self.assertEqual((width, height), (560, 112))
        self.assertEqual(set(packed[3::4]), {255})
        self.assertEqual(tuple(packed[:4]), (6, 14, 28, 255))
        self.assertEqual(tuple(packed[-4:]), (50, 80, 90, 255))

    def test_generator_retries_extraction_and_publishes_only_a_complete_set(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "assets"
            image = self.fixture()
            calls, failures = [], []

            def media(*args, **kwargs):
                calls.append(kwargs)
                return {
                    "model": "gemini-nano-banana-3",
                    "images": [{"mime_type": "image/png", "data": image}],
                    "usage": {},
                }

            def run(command, **kwargs):
                if command[0] == "swiftc":
                    path = Path(command[-1])
                    path.write_bytes(self.packer.read_bytes())
                    path.chmod(0o755)
                    return subprocess.CompletedProcess(command, 0)
                if command[1] == "fighter" and not failures:
                    failures.append(True)
                    return subprocess.CompletedProcess(
                        command, 1, "", "Expected 4 primary pose clusters; found 5"
                    )
                return subprocess.run(command, **kwargs)

            with (
                patch.object(sprite_build, "ROOT", root),
                patch.object(sprite_build, "SPRITES_DIR", output),
            ):
                evidence = sprite_build.build(media_call=media, run=run)
            self.assertEqual(len(calls), len(sprite_build.ASSET_KEYS) + 1)
            self.assertTrue(all(call["model"] == sprite_build.MODEL for call in calls))
            self.assertEqual(
                len(list(output.glob("*.png"))), len(sprite_build.ASSET_KEYS)
            )
            self.assertEqual(
                len(json.loads((output / "sprites.json").read_text())["assets"]),
                len(sprite_build.ASSET_KEYS),
            )

            # Repacking all saved images never spends another model request.
            forbidden = Mock(side_effect=AssertionError("Unexpected model call"))
            with (
                patch.object(sprite_build, "ROOT", root),
                patch.object(sprite_build, "SPRITES_DIR", output),
            ):
                sprite_build.build(
                    resume=evidence, force=True, media_call=forbidden, run=run
                )
            forbidden.assert_not_called()
            self.assertTrue((evidence / "previous" / "sprites.json").is_file())

            before = {p.name: p.read_bytes() for p in output.iterdir()}

            def rejected(command, **kwargs):
                if command[0] == "swiftc":
                    return run(command, **kwargs)
                return subprocess.CompletedProcess(
                    command, 1, "", "Expected 4 primary pose clusters; found 3"
                )

            calls.clear()
            with (
                patch.object(sprite_build, "ROOT", root),
                patch.object(sprite_build, "SPRITES_DIR", output),
            ):
                with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
                    sprite_build.build(force=True, media_call=media, run=rejected)
            self.assertEqual(len(calls), 3)
            self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, before)

            (evidence / "arena-bg-1.source").write_bytes(b"changed generation")
            with (
                patch.object(sprite_build, "ROOT", root),
                patch.object(sprite_build, "SPRITES_DIR", output),
            ):
                with self.assertRaisesRegex(RuntimeError, "evidence changed"):
                    sprite_build.build(
                        resume=evidence, force=True, media_call=forbidden, run=run
                    )
            self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, before)

    def test_generator_refuses_other_models(self):
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(sprite_build, "ROOT", Path(folder)),
                patch.object(sprite_build, "SPRITES_DIR", Path(folder) / "assets"),
            ):
                with self.assertRaisesRegex(RuntimeError, "different model"):
                    sprite_build.build(
                        media_call=Mock(return_value={"model": "another-image-model"}),
                        run=Mock(),
                    )

    def test_visual_review_archives_rejected_assets_and_keeps_original_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "assets"
            media = Mock(
                return_value={
                    "model": "gemini-nano-banana-3",
                    "images": [{"mime_type": "image/png", "data": self.fixture()}],
                }
            )

            def run(command, **kwargs):
                if command[0] == "swiftc":
                    Path(command[-1]).write_bytes(self.packer.read_bytes())
                    Path(command[-1]).chmod(0o755)
                    return subprocess.CompletedProcess(command, 0)
                return subprocess.run(command, **kwargs)

            with (
                patch.object(sprite_build, "ROOT", root),
                patch.object(sprite_build, "SPRITES_DIR", output),
            ):
                evidence = sprite_build.build(media_call=media, run=run)
                self.assertEqual(media.call_count, len(sprite_build.ASSET_KEYS))
                for attempt in (2, 3):
                    sprite_build.build(
                        resume=evidence,
                        reject="prism-slash",
                        reason="Only energy projectiles",
                        media_call=media,
                        run=run,
                    )
                    self.assertEqual(
                        media.call_count, len(sprite_build.ASSET_KEYS) + attempt - 1
                    )
                    manifest = json.loads((output / "sprites.json").read_text())
                    self.assertEqual(
                        manifest["assets"]["prism-slash"]["generation_attempt"], attempt
                    )
                with self.assertRaisesRegex(RuntimeError, "all 3 generation attempts"):
                    sprite_build.build(
                        resume=evidence,
                        reject="prism-slash",
                        reason="Still wrong",
                        media_call=media,
                        run=run,
                    )
                self.assertEqual(media.call_count, len(sprite_build.ASSET_KEYS) + 2)
                self.assertFalse((output / "prism-slash.png").exists())
                self.assertEqual(
                    {path.stem for path in output.glob("*.png")},
                    set(sprite_build.ASSET_KEYS) - {"prism-slash"},
                )
                self.assertEqual(
                    len(list(evidence.glob("rejected-assets-*/sprites.json"))), 3
                )


class EnterpriseContextTests(unittest.TestCase):
    def test_table_preview_and_patterns_keep_values_and_nonuniform_formulas(self):
        excel = sessions.excel
        cells = {"A1": excel.Cell(value="Item"), "B1": excel.Cell(value="Score")}
        for row in range(2, 42):
            cells[f"A{row}"] = excel.Cell(value=row)
            cells[f"B{row}"] = excel.Cell(formula=f"=A{row}*2")
        cells["B22"].formula = "=A22*3"
        sheet = excel.Sheet("Scores", cells)
        sheet.bounds()
        model = excel.WorkbookModel(self.path, {sheet.name: sheet})
        graph = excel.FormulaGraph(model)
        context = self.session._workbook_context(
            model, {"sheet": "Scores", "range": "A2:B41"}, "Explain scores", graph
        )
        preview = context["table_preview"]
        self.assertEqual(preview["header_row"], 1)
        self.assertEqual(
            [column["header"] for column in preview["columns"]], ["Item", "Score"]
        )
        self.assertEqual(preview["rows"][0], {"row": 2, "values": [2, 4]})
        self.assertEqual(len(preview["rows"]), 30)
        self.assertTrue(preview["truncated"])
        patterns = context["formula_patterns"]
        self.assertEqual(
            [(p["range"], p["count"]) for p in patterns],
            [("B2:B21", 20), ("B23:B41", 19)],
        )
        self.assertTrue(all(p["formula_template"] == "=A{row}*2" for p in patterns))
        values = {c["cell"]: c for c in context["cells"]}
        self.assertEqual(values["B22"]["formula"], "=A22*3")
        self.assertEqual(values["B22"]["value"], 66)
        self.assertNotIn("formula", values["B21"])
        self.assertEqual(values["B21"]["formula_pattern"], patterns[0]["id"])
        self.assertEqual(values["B41"]["value"], 82)
        self.assertLess(
            len(json.dumps(self.session._model_context(context)).encode()), 56000
        )
        active = self.session._workbook_context(
            model, {"sheet": "Scores"}, "Explain", graph
        )
        self.assertEqual(active["table_preview"]["header_row"], 1)
        self.assertEqual(active["table_preview"]["rows"][0]["values"], [2, 4])

    def test_column_formula_patterns_and_unbounded_preview_are_bounded(self):
        excel = sessions.excel
        sheet = excel.Sheet("Wide")
        for col in range(1, 21):
            sheet.cells[excel.coordinate(1, col)] = excel.Cell(value=f"Month {col}")
            sheet.cells[excel.coordinate(2, col)] = excel.Cell(value=col)
            sheet.cells[excel.coordinate(3, col)] = excel.Cell(
                formula=f"={excel.coordinate(2, col)}*2"
            )
        sheet.bounds()
        model = excel.WorkbookModel(self.path, {sheet.name: sheet})
        context = self.session._workbook_context(
            model,
            {"sheet": "Wide", "range": "A1:T3"},
            "Explain",
            excel.FormulaGraph(model),
        )
        self.assertEqual(len(context["table_preview"]["columns"]), 12)
        self.assertEqual(context["formula_patterns"][0]["range"], "A3:T3")
        self.assertEqual(
            context["formula_patterns"][0]["formula_template"], "={column}2*2"
        )

    def setUp(self):
        from test_glass_excel import enterprise_model

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "book.csv"
        self.path.write_text("a,b\n1,2\n")
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.session = sessions.GlassSession(core.classify_target(str(self.path)))
        self.addCleanup(self.session.close)
        self.model = enterprise_model(self.path)
        for i in range(10):
            sh = sessions.excel.Sheet(
                f"Tab {i}", {"A1": sessions.excel.Cell(value=f"Title {i}")}
            )
            sh.bounds()
            self.model.sheets[sh.name] = sh

    def test_large_range_and_whole_workbook_are_bounded_with_semantic_landmarks(self):
        excel = sessions.excel
        original = excel.FormulaGraph.describe
        for loc in (
            {"sheet": "Dashboard", "range": "E16:L26"},
            {"sheet": "Dashboard", "scope": "workbook"},
            {"sheet": "Dashboard", "range": "A1:L1000"},
        ):
            with self.subTest(loc=loc):
                calls = []

                def describe(graph, key):
                    calls.append(key)
                    return original(graph, key)

                with (
                    patch.object(
                        self.session, "_workbook_model", return_value=self.model
                    ),
                    patch.object(excel.FormulaGraph, "describe", describe),
                ):
                    context, _ = self.session.context(
                        SimpleNamespace(locator=loc), "explain due dates"
                    )
                self.assertLess(len(calls), 700)
                wire = self.session._model_context(context)
                size = len(json.dumps(wire).encode())
                self.assertLess(size, 56000)
                self.assertEqual(set(wire["workbook"]), set(self.model.sheets))
                self.assertLessEqual(
                    sum(map(len, context["workbook"].values())),
                    60 if loc.get("range") else 240,
                )
                self.assertEqual(len(wire["sheets"]), 12)
                self.assertIn("surrounding_headers", wire)
                self.assertTrue(wire["integrity"]["ok"])
                self.assertLessEqual(len(wire.get("cells", [])), 250)
                for key in (
                    "precedents",
                    "dependents",
                    "transitive_precedents",
                    "transitive_dependents",
                ):
                    self.assertLessEqual(len(wire.get(key, [])), 40)
                if loc.get("range") == "E16:L26":
                    self.assertIn(
                        "Delivery overview",
                        [c["value"] for c in wire["surrounding_headers"]],
                    )
                    self.assertIn(
                        ("Evidence", "Q"),
                        {
                            (
                                c["sheet"],
                                "".join(ch for ch in c["cell"] if ch.isalpha()),
                            )
                            for c in wire["precedents"]
                        },
                    )
                    self.assertGreater(wire["precedents_total_count"], 40)
                if loc.get("range") == "A1:L1000":
                    self.assertEqual(context["cells_total_count"], 12000)
                    self.assertEqual(context["cells"][199]["cell"], "H17")
                    self.assertEqual(context["cells"][-1]["cell"], "L1000")
                print(
                    f"Enterprise context {loc}: {size} bytes, {len(calls)} described cells"
                )

    def test_context_caps_error_payload_and_extreme_values_without_mutating_inspection(
        self,
    ):
        error = {"sheet": "Evidence", "cell": "A2", "error": "#NAME?"}
        context = {
            "workbook": {"Evidence": [{"cell": "A1", "value": "漢" * 100000}]},
            "sheets": [{"name": "Evidence", "headers": []}],
            "integrity": {"ok": False, "errors": [error] * 2400},
        }
        shaped = self.session._model_context(context)
        self.assertLess(len(json.dumps(shaped).encode()), 56000)
        self.assertEqual(shaped["integrity"]["error_count"], 2400)
        self.assertEqual(len(shaped["integrity"]["errors"]), 20)
        self.assertEqual(len(context["workbook"]["Evidence"][0]["value"]), 100000)
        self.assertTrue(shaped["context_truncated"])
        with self.assertRaisesRegex(core.GlassError, "directory"):
            self.session._model_context(
                {"workbook": {str(i) + "x" * 31: [] for i in range(2000)}}
            )

    def test_small_context_preserves_all_cells_and_lossless_inspect(self):
        snapshot = self.session.inspect()["snapshot"]
        self.assertEqual(len(snapshot["workbook"]["book"]), 4)
        for key in ("workbook", "cells", "sheets"):
            if key in snapshot:
                self.assertEqual(
                    self.session._model_context(snapshot)[key], snapshot[key]
                )
        with (
            patch.object(self.session, "_workbook_model", return_value=self.model),
            patch.object(
                self.session,
                "anchor",
                return_value=SimpleNamespace(
                    locator={"sheet": "Dashboard", "scope": "workbook"}
                ),
            ),
        ):
            # inspect serializes the real anchor dataclass; exercise the same lossless path here.
            full, _ = self.session.context(
                SimpleNamespace(locator={"sheet": "Dashboard", "scope": "workbook"}),
                lossless=True,
            )
        self.assertEqual(
            sum(map(len, full["workbook"].values())),
            sum(len(s.cells) for s in self.model.sheets.values()),
        )

    def test_session_delta_gate_publication_undo_and_new_errors(self):
        from test_glass_excel import legacy_error_fixture

        path = legacy_error_fixture(self.root / "legacy.xlsx")
        session = sessions.GlassSession(core.classify_target(str(path)))
        self.addCleanup(session.close)
        tx = session.apply_workbook(
            [{"op": "set_cell", "sheet": "Assumptions", "cell": "B4", "value": 200}],
            "Change price",
        )
        self.assertEqual(
            sessions.excel.load_workbook_model(path)
            .sheets["Assumptions"]
            .cells["B4"]
            .value,
            200,
        )
        self.assertFalse(sessions.excel.verify_workbook_integrity(path)["ok"])
        session.undo(tx["tx_id"])
        self.assertEqual(
            sessions.excel.load_workbook_model(path)
            .sheets["Assumptions"]
            .cells["B4"]
            .value,
            100,
        )
        before = path.read_bytes()
        with self.assertRaises(sessions.excel.IntegrityError):
            session.apply_workbook(
                [
                    {
                        "op": "set_cell",
                        "sheet": "Assumptions",
                        "cell": "B4",
                        "formula": "=1/0",
                    }
                ],
                "Bad price",
            )
        self.assertEqual(path.read_bytes(), before)

    def test_harness_unary_error_reason_and_warm_effort_at_transport_boundary(self):
        for raw, expected in (
            ({}, "agy reported an error response"),
            ("", "agy reported an error response"),
            (
                {"message": "Context limit exceeded"},
                "agy reported an error response: Context limit exceeded",
            ),
        ):
            run = Mock(
                return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps({"is_error": True, "error": raw}), ""
                )
            )
            with self.assertRaises(harness.HarnessError) as caught:
                harness.run_harness("agy", "neon", "max", [], {}, runner=run)
            self.assertEqual(str(caught.exception), expected)
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index("--effort") + 1], "xhigh")
        pool = harness.WarmHarnessPool()
        self.addCleanup(pool.close)
        for model, expected in (("neon", "xhigh"), ("carbon", "high")):
            with patch.object(
                pool,
                "_worker",
                side_effect=harness.HarnessError("test transport boundary"),
            ) as worker:
                with self.assertRaisesRegex(
                    harness.HarnessError, "test transport boundary"
                ):
                    pool.run(model, "max", [], {})
            self.assertEqual(worker.call_args.args[2], expected)

    def test_harness_error_details_and_agy_effort_limits(self):
        for raw in ({}, "", None):
            self.assertEqual(
                harness._format_harness_error("agy", raw),
                "agy reported an error response",
            )
        self.assertEqual(
            harness._format_harness_error(
                "agy", {"message": "context\n limit\t exceeded"}
            ),
            "agy reported an error response: context limit exceeded",
        )
        for raw in (
            "Bearer abc123 sk-example-key AIzaexample-key",
            {"error": {"message": "Bearer abc123 sk-example-key"}},
        ):
            text = harness._format_harness_error("agy", raw)
            self.assertIn("[REDACTED]", text)
            self.assertNotIn("abc123", text)
            self.assertNotIn("sk-example-key", text)
        self.assertEqual(
            len(harness._format_harness_error("agy", "a" * 1000).split(": ", 1)[1]), 180
        )
        for effort, model, expected in (
            ("max", "neon", "xhigh"),
            ("max", "carbon", "high"),
            ("xhigh", "carbon", "high"),
            ("high", "carbon", "high"),
        ):
            self.assertEqual(harness.normalize_effort(effort, "agy", model), expected)


if __name__ == "__main__":
    unittest.main()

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


class SessionTests(unittest.TestCase):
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
                            "text": "Selectable text",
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
            "summary": "",
            "edits": [],
            "answer": "The text is selectable [p. 20].",
            "citations": ["[p. 20]"],
            "suggested_edit": None,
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
        self.assertEqual(next(iter(schema["properties"])), "thought")
        model.return_value = {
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
        for forbidden in ('"lines"', '"replacements"', '"coordinates"', '"width_pt"'):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual(pictures, [])
        answer_context, _ = self.session.context(
            self.session.anchor("p20"), "crossreference"
        )
        self.assertIn("text", answer_context["pages"][31])
        whole = self.session.anchor()
        whole.locator.pop("page")
        whole_context, _ = self.session.context(whole, "crossreference", editing=True)
        self.assertIn("text", whole_context["pages"][31])
        self.assertIn(str(self.source), whole_context["sources"])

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
                self.session.apply("Rewrite sentence", anchor=anchor)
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
        response = {"answer": "Answer", "citations": [], "suggested_edit": None}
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
                ' now","action":"answer"}',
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

    def test_progress_thresholds_completion_and_ticker_cleanup(self):
        steps = [
            {"id": i, "label": i} for i in ("locate", "think", "verify", "publish")
        ]
        for elapsed, expected in ((6, False), (10.999, False), (11, True)):
            with patch.object(sessions.time, "monotonic", return_value=100 + elapsed):
                state = sessions.compute_progress_state(
                    steps=steps,
                    active_step_id="think",
                    thought="Checking text",
                    started_monotonic=100,
                    effort="low",
                    localized=True,
                    seed="fit text",
                )
            self.assertEqual(state["boss_mode"], expected)
            self.assertEqual(state["boss_name"], "Line-Wrap Hydra")
            self.assertEqual(state["steps"][0]["state"], "done")
        seed = next(
            str(n) for n in range(100) if sessions.zlib.crc32(str(n).encode()) % 4 == 0
        )
        with patch.object(sessions.time, "monotonic", return_value=106.5):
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
            router=core.GlassModelRouter(), target=SimpleNamespace(kind="pdf")
        )
        ticker = sessions._TurnProgress(events.append, session, "fit", {"quote": "x"})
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


if __name__ == "__main__":
    unittest.main()

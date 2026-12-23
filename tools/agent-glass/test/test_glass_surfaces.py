"""Drop-in surface contracts with real journals and HTTP, fixture model replies.

Native host operations are mocked. No desktop application is launched.
"""

from dataclasses import replace
import hashlib
import http.client
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import glass_core as core  # noqa: E402
import glass_desktop_app as desktop  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402


EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["text"],
    "properties": {"text": {"type": "string"}},
}


def citation(label, token):
    if token.startswith("tile:"):
        return {"label": label, "kind": "tile", "locator": {"selector": token}}
    return None


def context(session, anchor, question="", **kwargs):
    content = session.path.read_bytes() if session.path else b"remote tile"
    return {
        "text": content.decode(),
        "artifact_sha256": hashlib.sha256(content).hexdigest(),
    }, []


def edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    return {
        "units": [
            core.TextPatchUnit(
                str(session.path), context["text"], plan["edits"][0]["text"]
            )
        ],
        "verifications": {"surface": True},
    }


def adapter(**kwargs):
    return surfaces.GlassSurfaceAdapter(
        **{
            "kind": "tiles",
            "anchor_kind": "tile",
            "suffixes": (".tiles",),
            "schemes": ("tiles",),
            "parse_anchor": lambda spec: {"selector": spec},
            "extract_citation": citation,
            "edit_schemas": {"tiles_edit": EDIT_SCHEMA},
            "default_schema_key": "tiles_edit",
            "build_context": context,
            "apply_edits": edits,
            "target_briefing": lambda session: {"tile_count": 1},
            "studio_state": lambda session: {
                "title": "Tiles",
                "subtitle": "A document",
                "health": "Ready",
                "view_html": '<div data-glass-marquee data-glass-select="tile:1" data-glass-label="Tile 1">Alpha</div>',
            },
            **kwargs,
        }
    )


def answer():
    return {
        "action": "answer",
        "process": "explain",
        "thought": "Reading the tile.",
        "summary": "",
        "edits": [],
        "answer": "Alpha [tile:1].",
        "mechanics": "Read the selected tile.",
        "citations": ["tile:1"],
    }


def plan(text="Beta\n"):
    return {
        "action": "edit",
        "process": "draft",
        "thought": "Updating the tile.",
        "summary": "Updated tile",
        "edits": [{"text": text}],
        "answer": "",
        "mechanics": "",
        "citations": [],
    }


class ShippedSurfaceTests(unittest.TestCase):
    def test_every_shipped_surface_has_reading_affinity(self):
        with surfaces.temporary_surfaces(include_discovered=True):
            self.assertLessEqual(
                {surface.kind for surface in surfaces.registered_surfaces()},
                set(sessions.SURFACE_READING_AFFINITY),
            )


class SurfaceTests(unittest.TestCase):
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
        self.adapter = adapter()
        scope = surfaces.temporary_surfaces(self.adapter, include_discovered=False)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.path = self.root / "example.tiles"
        self.path.write_text("Alpha\n")
        self.model = Mock(return_value=answer())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )
        self.session = sessions.GlassSession(
            core.classify_target(str(self.path)), router=self.router
        )
        self.session.model_router = Mock(return_value=self.router)
        self.addCleanup(self.session.close)

    def test_registry_duplicates_atomic_replace_and_isolation(self):
        for field, value in (
            ("kind", "tiles"),
            ("anchor_kind", "tile"),
            ("suffixes", (".tiles",)),
            ("schemes", ("tiles",)),
            ("edit_schemas", {"tiles_edit": EDIT_SCHEMA}),
        ):
            with self.subTest(field=field):
                other = surfaces.GlassSurfaceAdapter("other", "other_anchor")
                setattr(other, field, value)
                with self.assertRaisesRegex(core.GlassError, "Duplicate"):
                    surfaces.register_surface(other)
                self.assertEqual(surfaces.registered_surfaces(), (self.adapter,))
        replacement = replace(self.adapter, whole_label="All tiles")
        surfaces.register_surface(replacement, replace=True)
        self.assertIs(surfaces.surface_for_kind("tiles"), replacement)
        with self.assertRaisesRegex(RuntimeError, "test"):
            with surfaces.temporary_surfaces(include_discovered=False):
                self.assertEqual(surfaces.registered_surfaces(), ())
                raise RuntimeError("test")
        self.assertIs(surfaces.surface_for_kind("tiles"), replacement)
        with self.assertRaises(core.GlassError):
            with surfaces.temporary_surfaces(replacement):
                pass
        self.assertIs(surfaces.surface_for_kind("tiles"), replacement)

    def test_real_module_discovery_sorted_and_atomic(self):
        directory = self.root / "plugins"
        directory.mkdir()
        for name in ("zeta", "alpha"):
            (directory / (name + ".py")).write_text(
                "from surfaces import GlassSurfaceAdapter\n"
                f"SURFACE_ADAPTERS = [GlassSurfaceAdapter('{name}', '{name}_anchor')]\n"
            )
        (directory / "_ignored.py").write_text(
            "raise RuntimeError('must not import')\n"
        )
        with patch.object(
            surfaces, "__file__", str(directory / "__init__.py")
        ), patch.object(surfaces, "__path__", [str(directory)]), patch.object(
            surfaces, "_registry", {}
        ), patch.object(
            surfaces, "_discovered", False
        ):
            importlib.invalidate_caches()
            self.assertEqual(
                [a.kind for a in surfaces.discover_surfaces()], ["alpha", "zeta"]
            )
            self.assertEqual(
                surfaces.registered_anchor_kinds(), {"alpha_anchor", "zeta_anchor"}
            )
            (directory / "bad.py").write_text(
                "from surfaces import GlassSurfaceAdapter\nSURFACE_ADAPTER = GlassSurfaceAdapter('alpha', 'duplicate')\n"
            )
            surfaces._registry, surfaces._discovered = {}, False
            importlib.invalidate_caches()
            with self.assertRaisesRegex(core.GlassError, "Duplicate"):
                surfaces.discover_surfaces()
            self.assertEqual(surfaces._registry, {})
        for name in ("alpha", "zeta", "bad"):
            sys.modules.pop("surfaces." + name, None)

    def test_target_precedence_custom_match_and_bundle_identity(self):
        for raw, kind in (
            (str(self.path), "tiles"),
            ("tiles://remote", "tiles"),
            ("a.csv", "excel"),
            ("/a.md", "doc"),
            ("file:///a.html", "web"),
            ("file:///a.PDF", "pdf"),
            ("https://host/a.tiles", "web"),
            ("https://host/a.pdf", "pdf"),
        ):
            self.assertEqual(core.classify_target(raw).kind, kind)
        for raw in ("ftp://host/a", "a.unsupported", "file://elsewhere/a.tiles"):
            with self.assertRaises(core.GlassError):
                core.classify_target(raw)
        self.adapter.match_target = lambda raw, parsed: (
            "tiles" if raw.endswith("vault.md") else None
        )
        self.assertEqual(core.classify_target("vault.md").kind, "tiles")
        self.assertEqual(core.classify_target("/a.md").kind, "doc")
        self.adapter.match_target = lambda raw, parsed: (
            core.GlassTarget("tiles", raw, str(self.path))
            if parsed.scheme == "tiles"
            else None
        )
        target = core.classify_target("tiles://remote", session="review")
        self.assertEqual(target.path, str(self.path))
        self.assertEqual(target.session, "review")
        bundle = self.root / "bundle.tiles"
        bundle.mkdir()
        with self.assertRaisesRegex(core.GlassError, "existing local file"):
            sessions.GlassSession(core.classify_target(str(bundle)))
        self.adapter.allows_package_dir = True
        session = sessions.GlassSession(core.classify_target(str(bundle)))
        self.addCleanup(session.close)
        self.assertEqual(
            session.target.sidecar_path, core.classify_target(str(bundle)).sidecar_path
        )
        self.assertIn("vault", str(session.target.sidecar_path))
        session.save_checkpoint("Empty bundle")
        missing = core.classify_target(str(self.root / "missing.tiles"))
        self.assertEqual(missing.sidecar_path, missing.sidecar_path)

    def test_anchor_citations_and_dynamic_schemas(self):
        anchor = self.session.anchor("tile:1")
        self.assertEqual(anchor.kind, "tile")
        self.assertEqual(core.parse_anchor_spec("tile", "tile:1"), anchor.locator)
        self.assertEqual(self.session.anchor().label, "Whole target")
        pills = core.extract_citations(
            "[p. 2] [Sheet1!A1] [source.py:3] [tile:1] [tile:1]"
        )
        self.assertEqual(
            [p["kind"] for p in pills],
            ["pdf_region", "sheet_range", "doc_span", "tile"],
        )
        self.assertIs(sessions.get_edit_item_schema("tiles_edit"), EDIT_SCHEMA)
        self.assertIs(
            sessions.get_interact_schema("tiles_edit")["properties"]["edits"]["items"],
            EDIT_SCHEMA,
        )
        self.assertEqual(
            sessions._strip_null_edit_fields([{"value": None}], "tiles_edit"),
            [{"value": None}],
        )
        with self.assertRaises(core.GlassError):
            sessions.get_edit_item_schema("absent")
        self.assertEqual(json.loads(self.session.target_briefing())["tile_count"], 1)
        self.assertTrue(
            self.session._needs_visual_evidence(
                anchor, "Describe its color", editing=False
            )
        )
        self.adapter.needs_visual_evidence = lambda *args: False
        self.assertFalse(
            self.session._needs_visual_evidence(
                anchor, "Describe its color", editing=False
            )
        )

    def test_session_inspect_ask_interact_apply_conflict_undo_and_export(self):
        self.assertEqual(self.session.inspect()["snapshot"]["text"], "Alpha\n")
        self.model.return_value = {
            k: v
            for k, v in {
                **answer(),
                "contradictions": [],
                "suggested_edit": None,
            }.items()
            if k in core.SOCRATIC_SCHEMA["required"]
        }
        result = self.session.ask("What is this?", "tile:1")
        self.assertEqual(result["mechanics"], answer()["mechanics"])
        self.assertEqual(result["citation_pills"][0]["kind"], "tile")
        self.model.return_value = answer()
        self.assertEqual(self.session.interact("Explain")["intent"], "ask")
        self.model.return_value = plan()
        result = self.session.interact("Change Alpha to Beta", "tile:1")
        self.assertEqual(result["intent"], "apply")
        self.assertEqual(self.path.read_text(), "Beta\n")
        self.session.undo(result["transaction"]["tx_id"])
        self.assertEqual(self.path.read_text(), "Alpha\n")
        self.session.apply("Change it")
        checkpoint = self.session.save_checkpoint("Beta")["checkpoint"]["checkpoint_id"]
        self.model.return_value = plan("Gamma\n")
        self.session.apply("Change again")
        self.session.revert_to(checkpoint)
        self.assertEqual(self.path.read_text(), "Beta\n")
        self.session.revert_to("original")
        self.assertEqual(self.path.read_text(), "Alpha\n")
        destination = self.root / "copy.tiles"
        self.session.export_copy(destination)
        self.assertEqual(destination.read_bytes(), self.path.read_bytes())

        def external_change(*args, **kwargs):
            self.path.write_text("Outside edit\n")
            return plan()

        self.model.side_effect = external_change
        with self.assertRaises(core.GlassConflictError):
            self.session.apply("Change")
        self.assertEqual(self.path.read_text(), "Outside edit\n")

    def test_hook_overrides_and_surface_progress(self):
        self.adapter.default_anchor = lambda session, select: core.GlassAnchor(
            "a", "tile", "Custom", {"spec": select}, {}
        )
        anchor = self.session.anchor("tile:7")
        self.assertEqual(anchor.label, "Custom")
        self.adapter.edit_context = lambda *args: (
            {"text": "Alpha\n"},
            [],
            "tiles_edit",
            "Tile grammar",
        )
        self.assertEqual(
            self.session._edit_context(anchor, "change")[3], "Tile grammar"
        )
        self.adapter.apply_edits = lambda *args, **kwargs: {
            "transaction": {"tx_id": "owned"}
        }
        self.model.return_value = plan()
        self.assertEqual(self.session.apply("Change")["transaction"]["tx_id"], "owned")
        self.adapter.undo = Mock(return_value={"undone": "owned"})
        self.assertEqual(self.session.undo("owned"), {"undone": "owned"})
        self.adapter.export_copy = Mock(return_value={"exported": True})
        self.assertEqual(
            self.session.export_copy(self.root / "copy"), {"exported": True}
        )
        self.adapter.can_export = False
        self.assertFalse(self.session.blade_state()["capabilities"]["can_export"])
        with self.assertRaises(core.GlassError):
            self.session.export_copy(self.root / "copy")
        self.adapter.subject_plural = "tiles"
        for process, scene in sessions.PROCESS_CATALOG.items():
            steps = sessions.steps_for_process(
                process, target_kind="tiles", model_title="Astra", localized=False
            )
            expected = (
                self.adapter.citation_step_label
                if scene["action"] == "answer"
                else self.adapter.verify_step_label
            )
            self.assertIn(expected, [s["label"] for s in steps])

    def test_deai_delta_counts_occurrences_and_new_matches(self):
        baseline = "We delve into the results.\nOld\u2014text.\n"
        self.assertTrue(
            surfaces.lint_prose_delta(baseline, baseline + "The result is clear.\n")[
                "ok"
            ]
        )
        self.assertFalse(surfaces.lint_prose_delta("Plain text.", baseline)["ok"])
        self.assertFalse(
            surfaces.lint_prose_delta("One\u2014two", "One\u2014two\u2014three")["ok"]
        )
        self.assertFalse(
            surfaces.lint_prose_delta("We delve.", "We delve. They delve.")["ok"]
        )

    def request(self, server, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", urlsplit(server.url).port, timeout=5
        )
        data = json.dumps(body).encode() if body is not None else None
        defaults = (
            {"Content-Type": "application/json", "X-Glass-Token": server.token}
            if method == "POST"
            else {}
        )
        connection.request(
            method, path, body=data, headers={**defaults, **(headers or {})}
        )
        response = connection.getresponse()
        code, response_headers, payload = (
            response.status,
            dict(response.getheaders()),
            response.read(),
        )
        connection.close()
        if response_headers.get("Content-Type") == "application/json":
            payload = json.loads(payload)
        return code, response_headers, payload

    def test_http_contract_auth_range_and_lifecycle(self):
        media = self.root / "preview.mp4"
        media.write_bytes(b"0123456789")
        self.adapter.studio_media = lambda session, query: (
            media
            if query.get("file")
            else (b"abcdefghij", "video/mp4", {"X-Preview": "yes"})
        )
        with surfaces.SurfaceStudioServer(self.session) as server:
            code, headers, html = self.request(server, "GET", "/")
            self.assertEqual(code, 200)
            self.assertIn(server.token.encode(), html)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(
                self.request(server, "GET", "/api/state")[2]["target_kind"], "tiles"
            )
            self.assertFalse(self.request(server, "GET", "/api/progress")[2]["active"])
            for query in ("", "?file=1"):
                code, headers, payload = self.request(
                    server, "GET", "/api/media" + query, headers={"Range": "bytes=0-3"}
                )
                self.assertEqual((code, len(payload)), (206, 4))
                self.assertEqual(headers["Content-Range"], "bytes 0-3/10")
            self.assertEqual(
                self.request(
                    server, "GET", "/api/media", headers={"Range": "bytes=-3"}
                )[2],
                b"hij",
            )
            self.assertEqual(
                self.request(
                    server, "GET", "/api/media", headers={"Range": "bytes=99-"}
                )[0],
                416,
            )
            for headers in (
                {"Host": "evil.test"},
                {"Origin": "https://evil.test"},
                {"X-Glass-Token": "bad"},
            ):
                self.assertEqual(
                    self.request(
                        server, "POST", "/api/interact", {"prompt": "Explain"}, headers
                    )[0],
                    403,
                )
            self.assertEqual(
                self.request(
                    server, "POST", "/api/interact", {}, {"Content-Type": "text/plain"}
                )[0],
                415,
            )
            self.assertEqual(
                self.request(server, "POST", "/api/interact", [], {})[0], 400
            )
            self.assertEqual(self.request(server, "GET", "/api/undo")[0], 404)
            result = self.request(
                server,
                "POST",
                "/api/interact",
                {
                    "prompt": "Explain",
                    "select": "tile:1",
                    "locator": {"rect": [0, 0, 0.5, 0.5]},
                    "label": "Region",
                    "progress_id": "turn",
                },
            )
            self.assertEqual(result[0], 200, result[2])
            self.assertEqual(result[2]["thread"]["anchor"]["label"], "Region")
            self.assertEqual(result[2]["progress"]["request_id"], "turn")
            self.model.return_value = plan()
            result = self.request(server, "POST", "/api/interact", {"prompt": "Update"})
            self.assertEqual(result[0], 200, result[2])
            tx_id = result[2]["transaction"]["tx_id"]
            self.assertEqual(
                self.request(server, "POST", "/api/save_checkpoint", {"label": "Beta"})[
                    0
                ],
                200,
            )
            self.assertEqual(
                self.request(server, "GET", "/api/export_download")[2], b"Beta\n"
            )
            self.assertEqual(
                self.request(server, "POST", "/api/undo", {"transaction_id": tx_id})[0],
                200,
            )
            self.assertEqual(self.path.read_text(), "Alpha\n")
            self.session.options = SimpleNamespace(passive=True)
            self.assertEqual(
                self.request(server, "POST", "/api/revert_all", {})[0], 400
            )

    def test_progress_remains_readable_during_model_call(self):
        entered, release = threading.Event(), threading.Event()

        def slow_model(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return answer()

        self.model.side_effect = slow_model
        with surfaces.SurfaceStudioServer(self.session) as server:
            results = []
            worker = threading.Thread(
                target=lambda: results.append(
                    self.request(server, "POST", "/api/interact", {"prompt": "Explain"})
                )
            )
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(
                    self.request(server, "GET", "/api/progress")[2]["active"]
                )
            finally:
                release.set()
                worker.join(5)
            self.assertEqual(results[0][0], 200, results)

    def test_generic_native_uri_selection_whole_and_visual(self):
        self.adapter.requires_local_file = False
        session = sessions.GlassSession(
            core.classify_target("tiles://remote"), router=self.router
        )
        self.addCleanup(session.close)
        session.interact = Mock(return_value={"intent": "ask"})
        session.model_router = Mock(return_value=self.router)
        target = desktop.NativeTarget(
            1, 2, "Tiles", "Remote", {"x": 0, "y": 0, "width": 900, "height": 700}
        )
        native = SimpleNamespace(
            target_hint="Whole tile",
            quick_start=self.adapter.quick_start,
            open_and_target=Mock(return_value=target),
            flush_unsaved_changes=Mock(return_value=True),
            read_selection=Mock(
                return_value={"label": "Tile 1", "locator": {"spec": "tile:1"}}
            ),
            navigate_citation=Mock(return_value=False),
            citation_error="Not a tile reference",
            selection_anchor=Mock(
                side_effect=lambda s, loc, selected: s.anchor(
                    (loc or selected["locator"])["spec"]
                )
            ),
            whole_anchor=Mock(side_effect=lambda s, **kwargs: s.anchor()),
            visual_anchor=Mock(
                side_effect=lambda s, anchor_id, shot, event, **kwargs: s.anchor(
                    "tile:visual"
                )
            ),
        )

        def clear_selection():
            native.read_selection.return_value = None
            return {"kind": "interact", "prompt": "Explain whole"}

        events = iter(
            [
                {"kind": "ready"},
                {"kind": "interact", "prompt": "Explain selection"},
                clear_selection,
                {
                    "kind": "interact",
                    "prompt": "Explain image",
                    "capture_mode": "region",
                    "rect": [0, 0, 0.5, 0.5],
                },
                {"kind": "navigate_citation", "citation": "bad"},
                {"kind": "closed"},
            ]
        )
        sent = []

        class Hud:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def send(self, value):
                sent.append(value)

            def receive(self, **kwargs):
                event = next(events)
                return event() if callable(event) else event

        with patch.object(
            desktop, "capture_target_screenshot", return_value={"path": "fixture.png"}
        ), patch.object(
            desktop,
            "ensure_canvas_glass_binary",
            side_effect=AssertionError("No live host"),
        ):
            self.assertEqual(
                desktop.open_native_document(
                    session,
                    SimpleNamespace(passive=False),
                    native,
                    hud_factory=lambda target: Hud(),
                ),
                0,
            )
        native.selection_anchor.assert_called_once()
        native.whole_anchor.assert_called_once()
        native.visual_anchor.assert_called_once()
        self.assertEqual(session.interact.call_count, 3)
        self.assertTrue(any(s.get("message") == "Not a tile reference" for s in sent))
        self.assertFalse(session.journal.read().get("origin"))

    def test_native_backend_refusal_and_custom_open(self):
        with patch.dict(os.environ, {"AGENT_DO_GLASS_BACKEND": "native"}):
            with self.assertRaisesRegex(core.GlassError, "unavailable"):
                surfaces.open_surface_document(
                    self.session, SimpleNamespace(), self.adapter
                )
        self.adapter.open_document = Mock(return_value=7)
        self.assertEqual(
            surfaces.open_surface_document(
                self.session, SimpleNamespace(), self.adapter
            ),
            7,
        )

    def test_studio_javascript_parses(self):
        html = (TOOL / "surfaces/_studio_ui.html").read_text()
        script = html.split("<script>", 1)[1].split("</script>", 1)[0]
        result = subprocess.run(
            ["node", "--check"], input=script, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_headless_studio_selection_chat_history_and_scenes(self):
        from glass_web_app import BrowseDaemonClient

        original_state = self.adapter.studio_state
        self.adapter.studio_state = lambda session: {
            **original_state(session),
            "script": "window.addEventListener('glass:surface-render',()=>{window.surfaceRenders=(window.surfaceRenders||0)+1;});",
        }
        client = BrowseDaemonClient("glass-surface-test-" + uuid.uuid4().hex[:12])
        self.addCleanup(
            lambda: client.request({"action": "close"}) if client.ping() else None
        )
        with surfaces.SurfaceStudioServer(self.session) as server:
            client.ensure_started(headed=False, cdp_port=None)

            def evaluate(script):
                return client.request({"action": "evaluate", "script": script}).get(
                    "result"
                )

            client.request({"action": "viewport", "width": 1280, "height": 900})
            client.request(
                {"action": "navigate", "url": server.url, "waitUntil": "load"}
            )
            self.assertTrue(evaluate("window.__GLASS_READY__"))
            self.assertEqual(evaluate("window.surfaceRenders"), 1)
            evaluate("GlassStudio.refresh()")
            self.assertEqual(evaluate("window.surfaceRenders"), 2)
            self.assertEqual(
                evaluate("document.querySelectorAll('.quick-start > div').length"), 3
            )
            client.request({"action": "click", "selector": "[data-glass-select]"})
            self.assertEqual(evaluate("$('anchorLabel').textContent"), "Tile 1")
            self.assertTrue(
                evaluate(
                    "document.querySelector('[data-glass-select]').classList.contains('glass-selected')"
                )
            )
            evaluate("GlassStudio.clearSelection()")
            self.assertEqual(evaluate("$('anchorLabel').textContent"), "Whole target")
            evaluate("GlassStudio.setSelection('tile:1','Region',{rect:[0,0,0.5,0.5]})")
            self.assertEqual(evaluate("context().locator.rect"), [0, 0, 0.5, 0.5])
            for process, scene in sessions.PROCESS_CATALOG.items():
                snapshot = sessions.compute_progress_state(
                    steps=sessions.steps_for_process(
                        process,
                        target_kind="tiles",
                        model_title="Astra",
                        localized=False,
                    ),
                    active_step_id="think",
                    thought="",
                    started_monotonic=time.monotonic() - 80,
                    effort="high",
                    localized=False,
                    seed="surface",
                    process=process,
                )
                evaluate("renderProgress(" + json.dumps(snapshot) + ")")
                self.assertIn(
                    scene["actor"], evaluate("$('sceneActor').style.backgroundImage")
                )
            evaluate("$('question').value='Explain'; $('askForm').requestSubmit()")
            evaluate(
                "new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error('UI turn timeout')),10000);const tick=()=>{if(!state.busy){clearTimeout(timer);resolve(true);}else setTimeout(tick,20);};tick();})"
            )
            self.assertEqual(
                evaluate("document.querySelectorAll('.glass-mechanics').length"), 1
            )
            self.assertEqual(
                evaluate("document.querySelector('.glass-mechanics p').textContent"),
                answer()["mechanics"],
            )
            evaluate("citation({label:'Tile',locator:{selector:'tile:1'}}).click()")
            self.assertEqual(evaluate("state.selection.select"), "tile:1")
            self.model.return_value = plan()
            evaluate("$('question').value='Update'; $('askForm').requestSubmit()")
            evaluate(
                "new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error('UI edit timeout')),10000);const tick=()=>{if(!state.busy){clearTimeout(timer);resolve(true);}else setTimeout(tick,20);};tick();})"
            )
            self.assertEqual(self.path.read_text(), "Beta\n")
            self.assertEqual(
                evaluate("document.querySelectorAll('.receipt').length"), 1
            )
            client.request({"action": "click", "selector": "#historyTab"})
            self.assertEqual(
                evaluate("document.querySelectorAll('.version-node.edit').length"), 1
            )
            evaluate("mutate('/api/undo',{})")
            self.assertEqual(self.path.read_text(), "Alpha\n")
            self.assertEqual(
                evaluate(
                    "document.querySelector('.version-node.edit button').textContent"
                ),
                "undone",
            )
            evaluate("mutate('/api/save_checkpoint',{label:'Reviewed'})")
            self.assertEqual(
                evaluate(
                    "document.querySelectorAll('.version-node.checkpoint').length"
                ),
                1,
            )
            self.assertEqual(
                evaluate("api('/api/state').then(s=>s.target_kind)"), "tiles"
            )

            # Terminal scene visibility is owned by the real completion path.
            held = evaluate(
                """(async () => {
              const turn = beginProgress();
              endProgress(turn,{active:false,boss_mode:true,failed:false,boss_hp:1,
                gauge_mode:'fill',scene_completion:'READ!',steps:[]});
              const immediate = !progressCard.hidden && $('bossName').textContent === 'READ!';
              await new Promise(resolve=>setTimeout(resolve,900));
              const retained = !progressCard.hidden;
              await new Promise(resolve=>setTimeout(resolve,500));
              return {immediate,retained,dismissed:progressCard.hidden};
            })()"""
            )
            self.assertEqual(
                held, {"immediate": True, "retained": True, "dismissed": True}
            )

            evaluate((TOOL / "inspect-overlay.js").read_text())
            result = evaluate(
                """(async () => {
              const api=window.__AGENT_DO_CANVAS__;
              api.updateConfig({liveEdit:true});
              const p={active:true,elapsed_ms:3000,boss_mode:true,boss_name:'Reading',
                boss_hp:0.4,gauge_mode:'fill',scene_completion:'READ!',thought:'',
                steps:[{id:'think',label:'Reading target',state:'active'}]};
              const done={...p,active:false,boss_hp:1,steps:[{id:'think',label:'Read target',state:'done'}]};
              api.setProgress(p); api.setProgress(done);
              const directClears=api.getBladeState().progress===null;
              api.setLiveStatus({state:'applying'});api.setProgress(p);
              api.setLiveStatus({state:'saved'});api.setBladeState({chat_items:[],progress:null});
              api.setProgress(done);
              const immediate=api.getBladeState();
              api.setBladeState({chat_items:[],progress:null});
              api.setLiveStatus({state:'saved'});
              await new Promise(resolve=>setTimeout(resolve,700));
              const retained=api.getBladeState().bossVisible;
              api.setProgress(done);
              await new Promise(resolve=>setTimeout(resolve,650));
              const dismissed=api.getBladeState().progress===null;
              api.setLiveStatus({state:'applying'});api.setProgress(p);api.setProgress(done);
              api.setLiveStatus({state:'saved'});
              await api.submitPrompt('Next turn');
              await new Promise(resolve=>setTimeout(resolve,1300));
              const nextSurvives=api.getBladeState().progress.active && api.getBladeState().progress.elapsed_ms===0;
              api.setProgress({...done,failed:true});
              const failureClears=api.getBladeState().progress===null;
              return {directClears,immediate:immediate.bossVisible && immediate.stream.some(t=>t.includes('READ!')),
                retained,dismissed,nextSurvives,failureClears};
            })()"""
            )
            self.assertTrue(all(result.values()), result)


if __name__ == "__main__":
    unittest.main()

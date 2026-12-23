"""Fixture device/AX transports; real sessions, journal transactions and HTTP.

No adb process, Xcode, emulator, desktop application or model is launched.
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
import zlib

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import glass_core as core  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402
from surfaces import extended_ui as ui  # noqa: E402


def png(width=400, height=800):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    pixels = b"".join(b"\0" + b"\x66\x99\xcc" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


XML = b"""<?xml version="1.0"?><hierarchy rotation="0">
<node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.app" content-desc="" clickable="false" enabled="true" bounds="[0,0][400,800]">
<node index="0" text="Pay now" resource-id="com.app:id/pay_btn" class="android.widget.Button" package="com.app" content-desc="Checkout" clickable="true" enabled="true" bounds="[0,100][400,200]" />
<node index="1" text="Basket" resource-id="com.app:id/title" class="android.widget.TextView" package="com.app" content-desc="" clickable="false" enabled="true" bounds="[10,20][390,90]" />
</node></hierarchy>\nUI hierchary dumped to: /dev/tty\n"""


def answer():
    return dict(
        action="answer",
        process="explain",
        thought="",
        summary="",
        edits=[],
        answer="Pay now [Widget #pay_btn]",
        mechanics="Read the selected widget.",
        citations=["Widget #pay_btn"],
    )


def edit(file="app/MainActivity.kt", search="Pay now", replace="Pay securely"):
    return dict(
        action="edit",
        process="draft",
        thought="",
        summary="Update checkout label",
        edits=[dict(op="patch_source", file=file, search=search, replace=replace)],
        answer="",
        mechanics="",
        citations=[],
    )


class ExtendedUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        repo = patch.object(core, "_repo_for", return_value=self.root)
        repo.start()
        self.addCleanup(repo.stop)
        self.env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "glass"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.scope = surfaces.temporary_surfaces(
            ui.SURFACE_ADAPTER, include_discovered=False
        )
        self.scope.__enter__()
        self.addCleanup(self.scope.__exit__, None, None, None)
        self.png = png()
        self.adb = Mock(side_effect=self.run_adb)
        self.inject = patch.object(ui, "ADB_RUNNER", self.adb)
        self.inject.start()
        self.addCleanup(self.inject.stop)
        real_run = subprocess.run

        def only_merge(argv, **kwargs):
            if len(argv) > 1 and argv[1] == "merge-file":
                return real_run(argv, **kwargs)
            raise AssertionError(f"Live device/desktop process forbidden: {argv}")

        self.process_guard = patch.object(ui.subprocess, "run", side_effect=only_merge)
        self.process_guard.start()
        self.addCleanup(self.process_guard.stop)
        self.path = self.write(
            "app/MainActivity.kt",
            '@Composable\r\nfun Checkout() { Text("Pay now") /* pay_btn */ }\r\n',
        )
        self.write("app/Other.kt", "fun other() {}\n")
        self.write(
            "app/src/main/res/layout/checkout.xml",
            '<Button id="pay_btn" text="Pay now"/>\n',
        )
        self.write(
            "app/src/main/res/values/strings.xml",
            '<resources><string name="pay_btn">Pay now</string></resources>\n',
        )
        self.write(
            "Views/CardView.swift",
            'struct CardView: View { var body: some View { Text("Pay now") } }\n#Preview { CardView() }\n',
        )
        self.write(
            "Views/OldView.swift",
            "struct Demo: PreviewProvider { static var previews: some View { CardView() } }\n",
        )
        self.write("node_modules/Ignore.tsx", 'export const Pay = "Pay now";')
        self.model = Mock(return_value=answer())
        self.session = self.make_session()

    def write(self, relative, text):
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def run_adb(self, argv, **kwargs):
        self.assertTrue(kwargs["check"])
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], 30)
        if "uiautomator" in argv:
            content = XML
        elif "screencap" in argv:
            content = self.png
        elif "dumpsys" in argv:
            content = (
                b"mResumedActivity: ActivityRecord{abc u0 com.app/.MainActivity t1}\n"
            )
        else:
            self.fail(f"Unexpected adb command: {argv}")
        return subprocess.CompletedProcess(argv, 0, content, b"")

    def make_session(self, target="android://emulator-5554/com.app", source=None):
        router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )
        session = sessions.GlassSession(
            core.classify_target(target),
            SimpleNamespace(project_root=self.project, source=source),
            router=router,
        )
        self.addCleanup(session.close)
        return session

    def preview(self, session, *, images=False):
        return {
            "elements": [
                {
                    "id": "0.1",
                    "identifier": "pay_btn",
                    "role": "AXButton",
                    "title": "Pay now",
                    "frame": dict(x=0, y=100, width=400, height=100),
                    "enabled": True,
                }
            ],
            "content_bounds": dict(x=50, y=40, width=400, height=800),
            **({"png": self.png} if images else {}),
        }

    def apply(self, plan=None, session=None):
        session = session or self.session
        self.model.return_value = plan or edit()
        return session.apply("Update the checkout label")["transaction"]

    def test_classification_anchors_and_citations(self):
        for target in (
            "android://",
            "android://emulator-5554/com.app",
            "xcode-preview://",
            "xcode-preview://CardView.swift",
        ):
            self.assertEqual(core.classify_target(target).kind, "extended_ui")
        for target in (
            "xcode-preview://../secret.swift",
            "android://--help",
            "android://s/../../app",
            "android://s?command=x",
        ):
            with self.assertRaises(core.GlassError):
                core.classify_target(target)
        for spec, expected in (
            ("id:com.app:id/pay_btn", {"widget_id": "com.app:id/pay_btn"}),
            ("node:0", {"node_index": 0}),
            ("bounds:0,100,400,200", {"bounds": [0, 100, 400, 200]}),
            ("app/Main.kt:24", {"path": "app/Main.kt", "line": 24}),
            ("text:'Pay now'", {"text": "Pay now"}),
        ):
            self.assertEqual(self.session.anchor(spec).locator, expected)
        for spec in (
            "node:-1",
            "bounds:-1,0,10,10",
            "bounds:2,0,1,1",
            "app/Main.kt:0",
            "app/Main.kt:-2",
            "../Main.kt:2",
        ):
            with self.assertRaises(core.GlassError, msg=spec):
                ui.parse_anchor(spec)
        pills = core.extract_citations(
            "See [Widget #pay_btn], [View CardView], [Bounds 0,100,400,200], [app/Main.kt:24]."
        )
        self.assertEqual(
            [p["kind"] for p in pills],
            ["ui_widget", "ui_widget", "ui_widget", "doc_span"],
        )
        self.assertEqual(pills[0]["locator"], {"widget_id": "pay_btn"})

    def test_android_hierarchy_selection_images_and_ranking(self):
        context, pictures = self.session.context(
            self.session.anchor("id:com.app:id/pay_btn"), images=True
        )
        self.assertEqual(pictures, [self.png])
        self.assertEqual(context["selected_nodes"][0]["node_index"], 1)
        self.assertEqual(context["selected_nodes"][0]["bounds"], [0, 100, 400, 200])
        self.assertEqual(context["source_candidates"][0]["path"], "app/MainActivity.kt")
        self.assertIn("Compose", context["source_candidates"][0]["matches"])
        self.assertNotIn("node_modules/Ignore.tsx", context["sources"])
        for call in self.adb.call_args_list:
            self.assertEqual(call.args[0][1:3], ["-s", "emulator-5554"])
        self.adb.reset_mock()
        self.session.context(self.session.anchor(), images=False)
        self.assertFalse(any("screencap" in c.args[0] for c in self.adb.call_args_list))

    def test_android_malformed_and_wrong_package_fail_closed(self):
        for payload in (
            b"permission denied",
            XML.replace(b"[0,100][400,200]", b"[-1,0][2,3]"),
            XML.replace(b"</node>", b""),
        ):
            with self.assertRaises(core.GlassError):
                ui.parse_android_xml(payload)
        with self.assertRaises(core.GlassError):
            ui.parse_android_xml(XML, "other.app")
        with self.assertRaises(core.GlassError):
            ui.png_size(b"not png")
        self.adb.side_effect = subprocess.CalledProcessError(1, "adb")
        with self.assertRaises(core.GlassError):
            self.session.context(self.session.anchor())

    def test_stale_widget_selection_refuses_unrelated_source_context(self):
        for selection in (
            "id:missing",
            "node:900",
            "text:'Gone'",
            "bounds:900,900,999,999",
        ):
            with self.assertRaisesRegex(core.GlassError, "no longer present"):
                self.session.context(self.session.anchor(selection))

    def test_preview_source_mapping_and_source_directory(self):
        session = self.make_session("xcode-preview://CardView.swift", self.project)
        with patch.object(ui, "PREVIEW_INSPECTOR", self.preview):
            ctx, pictures = session.context(session.anchor("id:pay_btn"), images=True)
        self.assertEqual(pictures, [self.png])
        self.assertEqual(ctx["source_candidates"][0]["path"], "Views/CardView.swift")
        self.assertEqual(ctx["selected_nodes"][0]["class"], "AXButton")
        self.assertIn("Views/OldView.swift", ctx["sources"])
        self.assertNotIn("app/MainActivity.kt", ctx["sources"])
        session.options.source = self.path
        with self.assertRaisesRegex(core.GlassError, "directory"):
            ui.project_root(session)

    def test_cross_platform_files_rank_by_resource_and_text(self):
        self.write("lib/pay.dart", 'Widget checkout() { return Text("Pay now"); }')
        self.write(
            "src/Pay.tsx", "export function Pay() { return <Text>Pay now</Text>; }"
        )
        self.write("src/Pay.jsx", "export const Pay = () => <Text>Pay now</Text>;")
        self.write("app/JavaView.java", 'class JavaView { String text = "Pay now"; }')
        ctx, _ = self.session.context(self.session.anchor())
        for file in ("lib/pay.dart", "src/Pay.tsx", "src/Pay.jsx", "app/JavaView.java"):
            self.assertIn(file, ctx["sources"])

    def test_patch_undo_checkpoint_and_original_restore_exact_bytes(self):
        original = self.path.read_bytes()
        tx = self.apply()
        self.assertIn(b"Pay securely", self.path.read_bytes())
        self.assertIn(b"\r\n", self.path.read_bytes())
        self.assertEqual(tx["units"][0]["kind"], "text_file")
        self.session.undo(tx["tx_id"])
        self.assertEqual(self.path.read_bytes(), original)
        self.apply()
        saved = self.path.read_bytes()
        cp = self.session.save_checkpoint("Secure checkout")["checkpoint"]
        self.apply(edit(search="Pay securely", replace="Pay today"))
        self.session.revert_to(cp["checkpoint_id"])
        self.assertEqual(self.path.read_bytes(), saved)
        self.session.revert_to("original")
        self.assertEqual(self.path.read_bytes(), original)

    def test_checkpoint_before_any_edit_tracks_sources(self):
        original = self.path.read_bytes()
        cp = self.session.save_checkpoint("Before edits")["checkpoint"]
        self.assertIn(str(self.path), cp["files"])
        self.apply()
        self.session.revert_to(cp["checkpoint_id"])
        self.assertEqual(self.path.read_bytes(), original)

    def test_restore_refuses_changed_project_and_redirected_source(self):
        self.apply()
        other = self.root / "other-project"
        other.mkdir()
        self.session.options.source = other
        for action in (
            self.session.undo,
            self.session.save_checkpoint,
            lambda: self.session.revert_to("original"),
            self.session.revert_all,
        ):
            with self.assertRaises(core.GlassError):
                action()
        self.session.options.source = None
        saved = self.path.with_suffix(".saved")
        self.path.rename(saved)
        outside = self.root / "outside.kt"
        outside.write_text("fun outside() {}")
        self.path.symlink_to(outside)
        with self.assertRaises(core.GlassError):
            self.session.undo()
        self.assertEqual(outside.read_text(), "fun outside() {}")

    def test_revert_all_restores_sources_and_clears_requested_history(self):
        original = self.path.read_bytes()
        self.apply()
        result = self.session.revert_all(clear_threads=True, lock_baseline=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(result["reverted_count"], 1)
        self.assertEqual(self.session.journal.list_transactions(), [])

    def test_selective_undo_preserves_later_independent_edit(self):
        self.path.write_text(
            'fun Checkout() {\n  Text("Pay now")\n}\n\nfun other() {}\n'
        )
        first = self.apply()
        self.apply(edit(search="other()", replace="otherButton()"))
        self.session.undo(first["tx_id"])
        text = self.path.read_text()
        self.assertIn("Pay now", text)
        self.assertIn("otherButton()", text)

    def test_confined_patches_reject_escape_symlink_missing_and_unseen(self):
        outside = self.root / "outside.kt"
        outside.write_text("fun outside() {}")
        (self.project / "linked.kt").symlink_to(outside)
        for name in ("../outside.kt", str(outside), "linked.kt", "missing.kt"):
            with self.assertRaises(core.GlassError, msg=name):
                self.apply(edit(file=name))
        self.assertEqual(outside.read_text(), "fun outside() {}")
        ctx, _ = self.session.context(self.session.anchor())
        hidden = self.write("app/New.kt", "fun late() {}")
        with self.assertRaisesRegex(core.GlassError, "inspected"):
            ui.apply_edits(
                self.session,
                "",
                self.session.anchor(),
                ctx,
                "extended_ui",
                edit(file=str(hidden), search="late", replace="later"),
            )

    def test_unique_search_and_structure_rejections_never_write(self):
        original = self.path.read_bytes()
        for plan in (
            edit(search="no such text"),
            edit(search=""),
            edit(search="}", replace=""),
            edit(search="Pay now", replace='Pay now"\n}'),
        ):
            with self.assertRaises(core.GlassError):
                self.apply(plan)
            self.assertEqual(self.path.read_bytes(), original)
        self.path.write_text('fun a() { val a = "same"; val b = "same" }')
        with self.assertRaisesRegex(core.GlassError, "exactly once"):
            self.apply(edit(search="same", replace="other"))
        xml = "app/src/main/res/layout/checkout.xml"
        original_xml = (self.project / xml).read_bytes()
        with self.assertRaisesRegex(core.GlassError, "Malformed"):
            self.apply(edit(file=xml, search="/>", replace=">"))
        self.assertEqual((self.project / xml).read_bytes(), original_xml)

    def test_preview_invalid_swift_and_valid_edit(self):
        session = self.make_session("xcode-preview://CardView.swift")
        with patch.object(ui, "PREVIEW_INSPECTOR", self.preview):
            with self.assertRaisesRegex(core.GlassError, "Unbalanced"):
                self.apply(
                    edit(
                        file="Views/CardView.swift",
                        search="#Preview { CardView() }",
                        replace="#Preview { CardView()",
                    ),
                    session,
                )
            self.apply(edit(file="Views/CardView.swift"), session)
            self.assertIn(
                "Pay securely", (self.project / "Views/CardView.swift").read_text()
            )

    def test_syntax_lexer_respects_comments_strings_and_nested_delimiters(self):
        ui.verify_syntax('fun a() { val x = """raw\\""" }', ".kt")
        ui.verify_syntax("void a() { var x = r'raw\\'; }", ".dart")
        for suffix, text in (
            (
                ".swift",
                'struct A { let x = #"{raw}"#; let y = """[literal]""" /* { /* [ */ } */ }',
            ),
            (".kt", 'fun a() { val x = """{[("""; /* } */ } // {'),
            (".dart", "void a() { var x = r'{[('; }"),
            (".tsx", 'function A() { return <Text value={"("}>Hello</Text>; }'),
            (".jsx", "const x = `literal { text`;"),
            (".java", "class A { char c = '}'; }"),
            (".json", '{"ok": [1, 2]}'),
        ):
            ui.verify_syntax(text, suffix)
        for text in ("{(]}", "{", "/* unterminated", '"unterminated'):
            with self.assertRaises(core.GlassError):
                ui.verify_syntax(text, ".swift")
        with self.assertRaises(core.GlassError):
            ui.verify_syntax('{"x":}', ".json")

    def test_stale_context_and_staged_candidate_are_verified(self):
        ctx, _ = self.session.context(self.session.anchor())
        self.path.write_bytes(self.path.read_bytes() + b"// external\n")
        with self.assertRaises(core.GlassConflictError):
            ui.apply_edits(
                self.session, "", self.session.anchor(), ctx, "extended_ui", edit()
            )
        ctx, _ = self.session.context(self.session.anchor())
        outcome = ui.apply_edits(
            self.session, "", self.session.anchor(), ctx, "extended_ui", edit()
        )
        staged = self.root / "staged.kt"
        staged.write_text("wrong candidate")
        with self.assertRaisesRegex(core.GlassError, "Staged source"):
            outcome["verifier"]({str(self.path): staged})

    def test_multi_file_failure_is_atomic(self):
        original = self.path.read_bytes()
        plan = edit()
        plan["edits"] += edit(
            file="app/src/main/res/layout/checkout.xml", search="/>", replace=">"
        )["edits"]
        with self.assertRaises(core.GlassError):
            self.apply(plan)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.session.journal.list_transactions(), [])

    def test_studio_escaped_overlays_media_and_http_interact_undo(self):
        with surfaces.SurfaceStudioServer(self.session) as server:
            address = urlsplit(server.url)
            conn = http.client.HTTPConnection(
                address.hostname, address.port, timeout=10
            )
            self.addCleanup(conn.close)

            def request(method, path, body=None):
                headers = {
                    "Content-Type": "application/json",
                    "X-Glass-Token": server.token,
                }
                conn.request(method, path, json.dumps(body) if body else None, headers)
                response = conn.getresponse()
                content = response.read()
                self.assertEqual(response.status, 200, content)
                return content

            state = json.loads(request("GET", "/api/state"))
            html = state["surface"]["view_html"]
            self.assertIn('data-glass-select="id:com.app:id/pay_btn"', html)
            self.assertIn('data-glass-select="app/MainActivity.kt:1"', html)
            self.assertEqual(request("GET", "/api/media"), self.png)
            self.model.return_value = edit()
            result = json.loads(
                request(
                    "POST",
                    "/api/interact",
                    {
                        "prompt": "Change checkout label",
                        "select": "id:com.app:id/pay_btn",
                    },
                )
            )
            self.assertIn(b"Pay securely", self.path.read_bytes())
            request(
                "POST", "/api/undo", {"transaction_id": result["transaction"]["tx_id"]}
            )
            self.assertIn(b"Pay now", self.path.read_bytes())
        malicious = XML.replace(b"Pay now", b"&lt;script&gt;bad&lt;/script&gt;")
        with patch.object(
            ui,
            "_adb",
            side_effect=lambda s, *a: self.png
            if "screencap" in a
            else malicious
            if "uiautomator" in a
            else b"",
        ):
            html = ui.studio_state(self.session)["view_html"]
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_preview_studio_and_default_transport_use_existing_window(self):
        session = self.make_session("xcode-preview://CardView.swift")
        window = dict(
            window_id=12,
            pid=123,
            owner_name="Xcode",
            title="CardView.swift",
            bounds=dict(x=50, y=40, width=400, height=800),
        )
        with (
            patch.object(ui.sys, "platform", "darwin"),
            patch.object(ui, "list_cg_windows", return_value=[window]),
            patch.object(
                ui, "inspect_native_hierarchy", return_value=self.preview(session)
            ),
            patch.object(ui, "capture_target_screenshot") as capture,
        ):
            capture.side_effect = lambda target, path: path.write_bytes(self.png)
            state = ui.studio_state(session)
            self.assertIn("id:pay_btn", state["view_html"])
            adapter = ui.desktop_adapter(session, None)
            self.assertTrue(adapter.is_available())
            self.assertEqual(adapter.open_and_target(None).window_id, 12)
            self.assertFalse(adapter.flush_unsaved_changes(None, None))
            self.assertTrue(
                adapter.navigate_citation(None, None, "[Views/CardView.swift:1]")
            )
            self.assertEqual(
                adapter.read_selection(None, None)["locator"]["path"],
                "Views/CardView.swift",
            )
            self.assertEqual(adapter.reload_from_disk(None, None).window_id, 12)
        with patch.object(ui.sys, "platform", "linux"):
            self.assertFalse(adapter.is_available())
        with (
            patch.object(ui.sys, "platform", "darwin"),
            patch.object(
                ui, "list_cg_windows", side_effect=core.GlassError("No native helper")
            ),
        ):
            self.assertFalse(adapter.is_available())

    def test_android_hud_transforms_device_pixels_and_rejects_ambiguous_viewport(self):
        adapter = ui.AndroidEmulatorDesktopAdapter(self.session)
        target = ui.NativeTarget(
            window_id=1,
            pid=2,
            owner_name="Emulator",
            title="emulator-5554",
            bounds=dict(x=0, y=0, width=250, height=450),
        )
        screen = {
            "role": "AXImage",
            "label": "Device display",
            "frame": dict(x=10, y=30, width=200, height=400),
        }
        with patch.object(
            ui, "inspect_native_hierarchy", return_value={"elements": [screen]}
        ):
            elements = adapter.inspect_elements(target, None)
            self.assertEqual(
                elements[1]["frame"], dict(x=10, y=80, width=200, height=50)
            )
            with patch.object(adapter, "open_and_target", return_value=target):
                anchor = adapter.visual_anchor(
                    self.session,
                    "a",
                    {"path": "ignored"},
                    dict(capture_mode="click", element=elements[1]),
                )
                self.assertEqual(anchor.locator, {"node_index": 1})
                anchor = adapter.visual_anchor(
                    self.session,
                    "b",
                    {},
                    dict(
                        capture_mode="marquee",
                        rect=dict(x=10, y=80, width=200, height=50),
                    ),
                )
                self.assertEqual(anchor.locator, {"bounds": [0, 100, 400, 200]})
        with patch.object(
            ui, "inspect_native_hierarchy", return_value={"elements": []}
        ):
            with self.assertRaisesRegex(core.GlassError, "viewport"):
                adapter.inspect_elements(target, None)

    def test_preview_and_emulator_window_ambiguity_fails_closed(self):
        window = dict(
            window_id=1,
            pid=2,
            owner_name="Emulator",
            title="emulator-9999",
            bounds=dict(x=0, y=0, width=400, height=800),
        )
        with (
            patch.object(ui.sys, "platform", "darwin"),
            patch.object(ui, "list_cg_windows", return_value=[window]),
        ):
            self.assertFalse(
                ui.AndroidEmulatorDesktopAdapter(self.session).is_available()
            )
        session = self.make_session("xcode-preview://")
        windows = [
            dict(window, owner_name="Xcode"),
            dict(window, window_id=2, owner_name="Xcode"),
        ]
        with (
            patch.object(ui.sys, "platform", "darwin"),
            patch.object(ui, "list_cg_windows", return_value=windows),
        ):
            self.assertFalse(ui.XcodePreviewDesktopAdapter(session).is_available())
            with self.assertRaisesRegex(core.GlassError, "unambiguous"):
                ui.inspect_preview(session)


if __name__ == "__main__":
    unittest.main()

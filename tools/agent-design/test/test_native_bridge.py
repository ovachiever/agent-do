"""Native bridge verification. Only --self-test executes the native binary; no GUI."""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import design_native_bridge as bridge


def frame(x=0, y=0, width=100, height=200):
    return dict(x=x, y=y, width=width, height=height)


def target(**kwargs):
    return bridge.NativeTarget(
        window_id=42,
        pid=99,
        owner_name="Simulator",
        title="iPhone 16 Pro",
        bounds=frame(),
        **kwargs,
    )


def encode(values):
    result = ""
    for value in values:
        number = (abs(value) << 1) | int(value < 0)
        while True:
            digit = number & 31
            number >>= 5
            result += bridge._BASE64[digit | (32 if number else 0)]
            if not number:
                break
    return result


@contextmanager
def metro_server(routes):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            value = routes.get(self.path)
            self.send_response(200 if value is not None else 404)
            self.end_headers()
            if value is not None:
                self.wfile.write(
                    value if isinstance(value, bytes) else json.dumps(value).encode()
                )

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class NativeCompileTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Apple SDK required")
    def test_compile_cache_and_execute_headless_self_test(self):
        # A fresh isolated home proves compilation, not just reuse of a prior binary.
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
        ):
            binary = bridge.ensure_canvas_glass_binary()
            before = binary.stat().st_mtime_ns
            with patch.object(
                bridge, "_run", side_effect=AssertionError("cache recompiled")
            ):
                self.assertEqual(bridge.ensure_canvas_glass_binary(), binary)
            self.assertEqual(binary.stat().st_mtime_ns, before)
            completed = subprocess.run(
                [str(binary), "--self-test"],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            self.assertTrue(json.loads(completed.stdout)["ok"])
            self.assertEqual(completed.stderr, "")
            self.assertFalse(list(binary.parent.glob(".canvas-glass-*")))

    def test_failed_build_does_not_publish_cache(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
        ):
            with patch.object(
                bridge, "_run", side_effect=bridge.NativeBridgeError("compiler failed")
            ):
                with self.assertRaises(bridge.NativeBridgeError):
                    bridge.ensure_canvas_glass_binary()
            self.assertEqual(list((Path(tmp) / ".agent-do/cache/design").iterdir()), [])


class GeometryTests(unittest.TestCase):
    def test_normalized_box_is_content_relative_clipped_and_y_first(self):
        self.assertEqual(
            bridge.normalize_box(frame(20, 10, 40, 20), frame(300, 90, 100, 100)),
            [100, 200, 300, 600],
        )
        self.assertEqual(
            bridge.normalize_box(frame(-10, -10, 200, 200), frame(0, 0, 100, 100)),
            [0, 0, 1000, 1000],
        )
        for invalid in [frame(width=0), frame(height=float("nan"))]:
            with self.assertRaises(bridge.NativeBridgeError):
                bridge.normalize_box(frame(), invalid)

    def test_smallest_hit_and_marquee_intersection(self):
        parent = {"id": "parent", "frame": frame()}
        child = {"id": "child", "frame": frame(10, 10, 20, 20)}
        other = {"id": "other", "frame": frame(60, 60, 20, 20)}
        elements = [parent, child, other]
        self.assertEqual(bridge.hit_test_element(elements, 15, 15), child)
        self.assertIsNone(bridge.hit_test_element(elements, 500, 500))
        self.assertEqual(
            bridge.hit_test_marquee(elements, frame(35, 35, -30, -30)), [parent, child]
        )
        self.assertEqual(bridge.hit_test_marquee(elements, frame(30, 30, 0, 0)), [])

    def test_png_ihdr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.png"
            path.write_bytes(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", 1179, 2556)
            )
            self.assertEqual(bridge.png_dimensions(path), (1179, 2556))
            path.write_bytes(b"not a png")
            with self.assertRaises(bridge.NativeBridgeError):
                bridge.png_dimensions(path)


class SourceTests(unittest.TestCase):
    def test_v3_delta_mapping_unmapped_segments_and_indexed_maps(self):
        data = {
            "version": 3,
            "sources": ["app/A.tsx", "app/B.tsx"],
            "names": ["A", "B"],
            "mappings": encode([0, 0, 4, 2, 0])
            + ","
            + encode([10])
            + ";"
            + encode([3, 1, -2, -1, 1]),
        }
        smap = bridge.SourceMap(data)
        self.assertEqual(smap.resolve(1, 5)["source_line"], 5)
        self.assertIsNone(smap.resolve(1, 10))
        self.assertIsNone(smap.resolve(2, 2))
        self.assertEqual(
            smap.resolve(2, 3),
            {
                "source_file": "app/B.tsx",
                "source_line": 3,
                "source_column": 1,
                "component_name": "B",
            },
        )
        indexed = bridge.SourceMap(
            {
                "version": 3,
                "sections": [{"offset": {"line": 2, "column": 4}, "map": data}],
            }
        )
        self.assertIsNone(indexed.resolve(3, 3))
        self.assertEqual(indexed.resolve(3, 4)["source_file"], "app/A.tsx")
        self.assertEqual(indexed.resolve(4, 3)["source_file"], "app/B.tsx")
        with self.assertRaises(ValueError):
            bridge.SourceMap({"version": 3, "mappings": "g"})

    def test_metro_probe_source_map_and_workspace_identifier_copy_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app").mkdir()
            (root / "screens").mkdir()
            (root / "app/Home.tsx").write_text(
                'export function Home() {\nreturn <Text testID="welcome">Welcome home</Text>;\n}\n'
            )
            (root / "screens/Settings.swift").write_text(
                'struct SettingsView: View {\n Text("Preferences")\n .accessibilityIdentifier("settings-title")\n}\n'
            )
            smap = {
                "version": 3,
                "sources": ["app/Home.tsx"],
                "names": ["Home"],
                "mappings": encode([0, 0, 1, 0, 0]),
            }
            routes = {
                "/status": b"packager-status:running",
                "/json": [
                    {
                        "id": "hermes",
                        "url": "/index.bundle?platform=ios",
                        "webSocketDebuggerUrl": "ws://localhost/debugger",
                    }
                ],
                "/index.map?platform=ios": smap,
            }
            with metro_server(routes) as url:
                client = bridge.MetroInspectorClient(url, project_root=root)
                probe = client.probe()
                self.assertTrue(probe["running"])
                self.assertEqual(probe["targets"][0]["id"], "hermes")
                self.assertIsNotNone(
                    client.load_source_map("/index.bundle?platform=ios")
                )
                client.index_workspace()
                for element, path, line, component in [
                    ({"identifier": "welcome"}, "app/Home.tsx", 2, "Home"),
                    ({"label": "Welcome home"}, "app/Home.tsx", 2, "Home"),
                    (
                        {"identifier": "settings-title"},
                        "screens/Settings.swift",
                        3,
                        "SettingsView",
                    ),
                    (
                        {"title": "Preferences"},
                        "screens/Settings.swift",
                        2,
                        "SettingsView",
                    ),
                ]:
                    result = client.resolve_element(element)
                    self.assertEqual(
                        (
                            result["source_file"],
                            result["source_line"],
                            result["component_name"],
                        ),
                        (path, line, component),
                    )
                mapped = client.resolve_element(
                    {"bundle_url": "/index.bundle?platform=ios", "generated_line": 1}
                )
                self.assertEqual(mapped["source_resolution"], "sourcemap")
                self.assertEqual(mapped["source_line"], 2)
                self.assertIsNone(client.load_source_map("/missing.bundle"))
                self.assertTrue(client.diagnostics)

    def test_ambiguous_copy_and_cached_sources_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / ".expo").mkdir()
            for name in ["One", "Two"]:
                (root / f"src/{name}.jsx").write_text(
                    f"function {name}() {{ return <Text>Save</Text> }}"
                )
            (root / ".expo/cache.map").write_text(
                json.dumps(
                    {
                        "version": 3,
                        "sources": ["components/Cached.tsx"],
                        "sourcesContent": [
                            'const Cached = () => <Text testID="cached">Cached</Text>'
                        ],
                        "mappings": "AAAA",
                    }
                )
            )
            client = bridge.MetroInspectorClient(project_root=root)
            client.index_workspace()
            self.assertEqual(
                client.resolve_element({"label": "Save"})["source_resolution"],
                "ambiguous",
            )
            self.assertEqual(
                client.resolve_element({"identifier": "cached"})["source_file"],
                "components/Cached.tsx",
            )
            self.assertEqual(
                client.resolve_element({"label": "unknown"})["source_resolution"],
                "unresolved",
            )
            self.assertIsNone(client._relative_source("../../outside.tsx"))

    def test_unavailable_or_malformed_metro_is_reported(self):
        with metro_server(
            {"/status": b"packager-status:running", "/json": {"bad": True}}
        ) as url:
            client = bridge.MetroInspectorClient(url)
            self.assertFalse(client.probe()["running"])
            self.assertTrue(client.diagnostics)


class TargetTests(unittest.TestCase):
    def test_simulator_owner_names(self):
        for owner in (
            "Simulator",
            "Device Hub",
            "DeviceHub",
            "DEVICE HUB",
            "simulator",
        ):
            self.assertTrue(bridge.is_simulator_owner(owner))
        for owner in ("Finder", "Device Hub Helper", "", "Simulator Preview"):
            self.assertFalse(bridge.is_simulator_owner(owner))

    @patch.object(
        bridge, "ensure_canvas_glass_binary", return_value=Path("/fixture/glass")
    )
    def test_all_simulator_hosts_filter_desktop_windows_and_pair_devices(self, _):
        devices = {
            "devices": {
                "iOS-runtime": [
                    {"state": "Booted", "name": "iPhone 17 Pro", "udid": "PHONE"},
                    {"state": "Booted", "name": "iPad Pro", "udid": "TABLET"},
                ]
            }
        }
        for owner in ("Simulator", "Device Hub", "DeviceHub"):
            windows = [
                dict(
                    window_id=1,
                    pid=90,
                    owner_name="Finder",
                    title="iPhone 17 Pro",
                    bounds=frame(),
                ),
                dict(
                    window_id=42,
                    pid=99,
                    owner_name=owner,
                    title="iPhone 17 Pro – iOS 26.4.1",
                    bounds=frame(),
                ),
                dict(
                    window_id=43,
                    pid=99,
                    owner_name=owner,
                    title="iPad Pro – iOS 26.4.1",
                    bounds=frame(),
                ),
            ]
            with (
                self.subTest(owner=owner),
                patch.object(
                    bridge,
                    "_run",
                    side_effect=[json.dumps(windows), json.dumps(devices)],
                ) as run,
            ):
                result = bridge.discover_native_target(ios=True, window_id=42)
                self.assertEqual(
                    (result.udid, result.name, result.runtime),
                    ("PHONE", "iPhone 17 Pro", "iOS-runtime"),
                )
                self.assertEqual(result.owner_name, owner)
                self.assertEqual(
                    run.call_args_list[0].args[0], ["/fixture/glass", "--list-windows"]
                )
            with (
                self.subTest(owner=owner, ambiguous=True),
                patch.object(
                    bridge,
                    "_run",
                    side_effect=[json.dumps(windows), json.dumps(devices)],
                ),
                self.assertRaisesRegex(bridge.NativeBridgeError, "unambiguous"),
            ):
                bridge.discover_native_target(ios=True)
            with (
                self.subTest(owner=owner, mixed=True),
                patch.object(
                    bridge,
                    "_run",
                    side_effect=[json.dumps(windows[:2]), json.dumps(devices)],
                ),
            ):
                self.assertEqual(bridge.discover_native_target(ios=True).udid, "PHONE")

    @patch.object(
        bridge, "ensure_canvas_glass_binary", return_value=Path("/fixture/glass")
    )
    def test_explicit_simulator_app_pairs_opportunistically(self, _):
        for app, owner in (
            ("Device Hub", "Device Hub"),
            (99, "DeviceHub"),
            ("Simulator", "Simulator"),
        ):
            window = dict(
                window_id=42,
                pid=99,
                owner_name=owner,
                title="iPhone 17 Pro – iOS 26.4.1",
                bounds=frame(),
            )
            booted = {"state": "Booted", "name": "iPhone 17 Pro", "udid": "PHONE"}
            for reply, udid in (
                (json.dumps({"devices": {"iOS-runtime": [booted]}}), "PHONE"),
                (json.dumps({"devices": {}}), None),
                (
                    json.dumps(
                        {
                            "devices": {
                                "iOS-runtime": [booted, dict(booted, udid="OTHER")]
                            }
                        }
                    ),
                    None,
                ),
                (bridge.NativeBridgeError("simctl unavailable"), None),
                ("not json", None),
            ):
                with (
                    self.subTest(app=app, reply=reply),
                    patch.object(
                        bridge, "_run", side_effect=[json.dumps([window]), reply]
                    ) as run,
                ):
                    result = bridge.discover_native_target(app=app)
                    self.assertEqual(result.udid, udid)
                    self.assertEqual(result.window_id, 42)
                    self.assertEqual(run.call_count, 2)

    @patch.object(
        bridge, "ensure_canvas_glass_binary", return_value=Path("/fixture/glass")
    )
    def test_ios_requires_booted_pair_but_desktop_never_queries_simctl(self, _):
        window = dict(
            window_id=42, pid=99, owner_name="Device Hub", title="", bounds=frame()
        )
        for reply in (
            json.dumps({"devices": {}}),
            bridge.NativeBridgeError("simctl failed"),
        ):
            with (
                patch.object(bridge, "_run", side_effect=[json.dumps([window]), reply]),
                self.assertRaises(bridge.NativeBridgeError),
            ):
                bridge.discover_native_target(ios=True)
        window["owner_name"] = "Notes"
        with patch.object(bridge, "_run", return_value=json.dumps([window])) as run:
            self.assertIsNone(bridge.discover_native_target(app="Notes").udid)
            self.assertEqual(run.call_count, 1)

    @patch.object(
        bridge, "ensure_canvas_glass_binary", return_value=Path("/fixture/canvas-glass")
    )
    def test_discovery_launch_is_explicit_and_target_is_unique(self, _):
        window = dict(
            window_id=42,
            pid=99,
            owner_name="Simulator",
            title="iPhone 16 Pro",
            bounds=frame(),
        )
        devices = {
            "devices": {
                "iOS-runtime": [
                    {"state": "Booted", "name": "iPhone 16 Pro", "udid": "UDID"}
                ]
            }
        }
        with patch.object(
            bridge, "_run", side_effect=[json.dumps([window]), json.dumps(devices)]
        ) as run:
            result = bridge.discover_native_target(ios=True)
            self.assertEqual(result.udid, "UDID")
            self.assertEqual(run.call_count, 2)
        with patch.object(
            bridge,
            "_run",
            side_effect=[json.dumps([window]), json.dumps(devices), "launched"],
        ) as run:
            bridge.discover_native_target(ios="com.example.app")
            self.assertEqual(
                run.call_args.args[0],
                ["xcrun", "simctl", "launch", "UDID", "com.example.app"],
            )
        with patch.object(bridge, "_run", return_value=json.dumps([window, window])):
            with self.assertRaises(bridge.NativeBridgeError):
                bridge.discover_native_target(app="Simulator")

    @patch.object(
        bridge, "ensure_canvas_glass_binary", return_value=Path("/fixture/canvas-glass")
    )
    def test_capture_uses_device_framebuffer_and_reports_scale(self, _):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "capture.png"

            def run(args):
                if "screenshot" in args or args[0] == "screencapture":
                    out.write_bytes(
                        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                        + struct.pack(">II", 200, 400)
                    )
                    return ""
                return json.dumps({"content_bounds": frame()})

            with patch.object(bridge, "_run", side_effect=run) as mock:
                self.assertEqual(
                    bridge.capture_target_screenshot(target(udid="UDID"), out)["scale"],
                    2,
                )
                self.assertEqual(
                    mock.call_args_list[0].args[0][:5],
                    ["xcrun", "simctl", "io", "UDID", "screenshot"],
                )
                bridge.capture_target_screenshot(target(), out)
                self.assertEqual(
                    mock.call_args.args[0][:5],
                    ["screencapture", "-l", "42", "-x", "-o"],
                )
            with patch.object(
                bridge, "_run", side_effect=bridge.NativeBridgeError("capture denied")
            ) as mock:
                with self.assertRaises(bridge.NativeBridgeError):
                    bridge.capture_target_screenshot(target(udid="UDID"), out)
                self.assertEqual(mock.call_count, 1)

    @patch.object(
        bridge, "ensure_canvas_glass_binary", return_value=Path("/fixture/canvas-glass")
    )
    def test_inspection_normalizes_and_enriches_without_gui(self, _):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app").mkdir()
            (root / "app/Main.tsx").write_text(
                'function Main() { return <Text testID="title">Hello</Text> }'
            )
            hierarchy = {
                "trusted": True,
                "window_bounds": frame(),
                "content_bounds": frame(),
                "elements": [{"identifier": "title", "frame": frame(10, 20, 30, 40)}],
            }
            with patch.object(
                bridge, "_run", return_value=json.dumps(hierarchy)
            ) as run:
                result = bridge.inspect_native_hierarchy(
                    target(), project_root=root, metro_url=None
                )
                self.assertEqual(result["elements"][0]["box_2d"], [100, 100, 300, 400])
                self.assertEqual(result["elements"][0]["source_file"], "app/Main.tsx")
                self.assertEqual(
                    run.call_args.args[0][-4:], ["--pid", "99", "--window-id", "42"]
                )


class TransportTests(unittest.TestCase):
    def test_ndjson_partial_and_multiple_events_and_quit(self):
        # A tiny Python protocol peer exercises real pipes without launching AppKit.
        peer = (
            'import sys,json; print(json.dumps({"kind":"ready"}),flush=True); '
            'line=sys.stdin.readline(); print(json.dumps({"kind":"closed","command":json.loads(line)}),flush=True)'
        )
        hud = bridge.GlassHudProcess(target())
        hud.process = subprocess.Popen(
            [sys.executable, "-c", peer],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
        )
        try:
            self.assertEqual(hud.receive(3)["kind"], "ready")
            hud.send({"type": "quit"})
            self.assertEqual(hud.receive(3)["command"], {"type": "quit"})
        finally:
            hud.close()
        self.assertIsNone(hud.process)

    def test_fragmented_event_is_buffered(self):
        hud = bridge.GlassHudProcess(target())
        read_fd, write_fd = os.pipe()

        class Process:
            stdout = os.fdopen(read_fd, "rb", buffering=0)

        hud.process = Process()
        try:
            os.write(write_fd, b'{"kind":')
            self.assertIsNone(hud.receive(0.1))
            os.write(write_fd, b'"ready"}\n{"kind":"closed"}\n')
            self.assertEqual(hud.receive(0.1), {"kind": "ready"})
            self.assertEqual(hud.receive(0.1), {"kind": "closed"})
        finally:
            hud.process.stdout.close()
            os.close(write_fd)


if __name__ == "__main__":
    unittest.main(verbosity=2)

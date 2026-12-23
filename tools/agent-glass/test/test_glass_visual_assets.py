"""Real binary fixtures, journals and loopback HTTP; model replies are fixtures.

No desktop apps, network providers or image-generation services are invoked.
"""

import base64
import http.client
import json
import os
import shutil
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
from glass_session import GlassSession
from surfaces import SurfaceStudioServer
from surfaces import visual_assets as visual

SVG = b"""<?xml version="1.0" encoding="UTF-8"?>\r\n<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200" viewBox="0 0 400 200">
<defs><linearGradient id="gradient"><stop offset="0" stop-color="#ff0000"/><stop offset="1" stop-color="rgb(0,0,255)"/></linearGradient><marker id="arrow"><path d="M0 0L4 2L0 4Z"/></marker></defs>
<g font-family="Helvetica"><rect id="box1" x="10" y="10" width="180" height="60" fill="#ff0000"/>
<text id="label" x="20" y="40" font-size="16">Alpha</text>
<text id="second" x="220" y="120" font-size="16">Beta</text>
<line id="arrow2" x1="190" y1="40" x2="220" y2="100" stroke="#ff0000"/>
<circle id="dot" cx="350" cy="150" r="10" style="fill:#ff0000;stroke:#333"/>
</g></svg>"""


def png(w=4, h=3, channels=4, filters=False):
    """Encode real PNG pixels, optionally using all five PNG row filters."""
    rows = [
        bytes((x * 31 + y * 17) % 256 for x in range(w * channels)) for y in range(h)
    ]
    raw, previous = bytearray(), bytes(w * channels)
    for y, row in enumerate(rows):
        mode = y % 5 if filters else 0
        raw.append(mode)
        for x, value in enumerate(row):
            a, b, c = (
                row[x - channels] if x >= channels else 0,
                previous[x],
                previous[x - channels] if x >= channels else 0,
            )
            if mode == 4:
                p = a + b - c
                values = (a, b, c)
                predictor = min(values, key=lambda v: abs(p - v))
            else:
                predictor = (0, a, b, (a + b) // 2)[mode]
            raw.append((value - predictor) % 256)
        previous = row
    chunk = visual._png_chunk
    header = struct.pack(
        ">IIBBBBB", w, h, 8, {1: 0, 2: 4, 3: 2, 4: 6}[channels], 0, 0, 0
    )
    return visual.PNG_MAGIC + chunk(b"IHDR", header) + chunk(
        b"IDAT", zlib.compress(raw)
    ) + chunk(b"IEND", b""), rows


def jpeg(w=3, h=2):
    """One grayscale MCU: zero DC + EOB, canonical one-bit Huffman codes."""

    def segment(marker, payload):
        return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload

    quant = segment(0xDB, b"\0" + bytes([1] * 64))
    dc = b"\0\x01" + bytes(15) + b"\0"
    ac = b"\x10\x01" + bytes(15) + b"\0"
    huffman = segment(0xC4, dc + ac)
    frame = segment(0xC0, struct.pack(">BHHB", 8, h, w, 1) + b"\x01\x11\0")
    scan = segment(0xDA, b"\x01\x01\0\0\x3f\0")
    return b"\xff\xd8" + quant + frame + huffman + scan + b"\x3f\xff\xd9"


def webp(extended=False):
    # A complete 1x1 lossy VP8 keyframe. RIFF wrappers are generated below.
    original = base64.b64decode(
        "UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA"
    )
    if not extended:
        return original
    payload = bytes(10)
    body = b"WEBPVP8X" + struct.pack("<I", len(payload)) + payload + original[12:]
    return b"RIFF" + struct.pack("<I", len(body)) + body


def lossless_webp():
    # Complete 4x3 RGBA VP8L bitstream; generated once from png() with a
    # reference encoder. Runtime tests require only stdlib base64 decoding.
    return base64.b64decode(
        "UklGRlIAAABXRUJQVlA4TEYAAAAvA4AAEF9AFgzyLoK88rdJgkjbhnb27l/IIWG2cerbCR3IqWnbgA29Cb2OLvQ7SAlSgu35ARAEkKimkMIKK6ywa0T/Q5oP"
    )


def edit_plan(*edits):
    return {
        "action": "edit",
        "process": "restyle",
        "thought": "Updating the visual.",
        "summary": "Updated visual",
        "edits": list(edits),
        "answer": "",
        "mechanics": "",
        "citations": [],
    }


class VisualAssetsTests(unittest.TestCase):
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
        self.model = Mock()
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self, suffix=".svg", content=SVG):
        path = self.root / ("visual" + suffix)
        path.write_bytes(content)
        session = GlassSession(core.classify_target(str(path)), router=self.router)
        session.model_router = Mock(return_value=self.router)
        self.addCleanup(session.close)
        return session

    def apply(self, session, *ops):
        self.model.return_value = edit_plan(*ops)
        return session.apply("Update the selected visual")

    def test_target_anchor_and_citation_contract(self):
        for suffix in visual.SURFACE_ADAPTER.suffixes:
            self.assertEqual(
                core.classify_target("visual" + suffix).kind, "visual_asset"
            )
        for spec, locator in [
            ("node:box1", {"element_id": "box1"}),
            ("#arrow2", {"element_id": "arrow2"}),
            ("svg:3", {"svg_index": 3}),
            ("region:0.1,0.2,0.5,0.4", {"rect": [0.1, 0.2, 0.5, 0.4]}),
            ("text:'Alpha'", {"quote": "Alpha"}),
        ]:
            self.assertEqual(core.parse_anchor_spec("visual_asset", spec), locator)
        for spec in (
            "svg:-1",
            "#",
            "text:''",
            "region:nan,0,1,1",
            "region:0,0,inf,1",
            "region:0,0,0,1",
            "region:-1,0,2,3",
            "region:0,1,2",
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                visual.parse_anchor(spec)
        pills = core.extract_citations(
            "See [SVG #box1], [Node #arrow2], [Region 0.1,0.2,0.5,0.4]."
        )
        self.assertEqual(len(pills), 3)
        self.assertTrue(all(p["kind"] == "visual_region" for p in pills))
        self.assertEqual(pills[2]["locator"]["rect"], [0.1, 0.2, 0.5, 0.4])

    def test_svg_tree_palette_geometry_selection(self):
        session = self.session()
        info = session.inspect("#label")["snapshot"]
        self.assertEqual(info["viewBox"], [0, 0, 400, 200])
        self.assertIn("#ff0000", info["palette"])
        self.assertIn("Helvetica", info["font_families"])
        self.assertEqual([d["tag"] for d in info["defs"]], ["linearGradient", "marker"])
        self.assertIn("Alpha", info["selected_node"])
        self.assertFalse(info["mechanics"]["text_collisions"])
        self.assertTrue(
            any(
                e["tag"] == "rect" and e["bbox"] == [10, 10, 180, 60]
                for e in info["elements"]
            )
        )
        self.assertIn("svg_xml", info)

    def test_raster_headers_and_actual_multimodal_pixels(self):
        for suffix, data, dims, mode in [
            (".png", png()[0], (4, 3), "RGBA"),
            (".jpg", jpeg(), (3, 2), "L"),
            (".jpeg", jpeg(), (3, 2), "L"),
            (".webp", webp(), (1, 1), "RGB"),
            (".webp", webp(True), (1, 1), "RGB"),
            (".webp", lossless_webp(), (4, 3), "RGBA"),
        ]:
            with self.subTest(suffix=suffix, size=len(data)):
                info = visual.inspect_raster(data)
                self.assertEqual((info["width"], info["height"]), dims)
                self.assertEqual(info["color_mode"], mode)
                self.assertEqual(info["file_size"], len(data))
                session = self.session(suffix, data)
                context, pictures = session.context(session.anchor(), images=True)
                self.assertEqual(pictures, [data])
                self.assertTrue(
                    session._needs_visual_evidence(
                        session.anchor(), "Describe", editing=True
                    )
                )
                self.assertEqual(context["bit_depth"], 8)
        session = self.session(".png", png()[0])
        self.assertEqual(
            session.inspect("region:0.25,0,0.5,1")["snapshot"]["selected_pixels"],
            [1, 0, 2, 3],
        )

    def test_raster_truncation_corruption_and_bounded_dimensions(self):
        fixtures = [png()[0], jpeg(), webp(), webp(True)]
        for data in fixtures:
            for cut in (1, 5, len(data) // 2):
                with (
                    self.subTest(size=len(data), cut=cut),
                    self.assertRaises(core.GlassError),
                ):
                    visual.inspect_raster(data[:-cut])
        corrupt = bytearray(png()[0])
        corrupt[32] ^= 1
        with self.assertRaisesRegex(core.GlassError, "checksum"):
            visual.inspect_raster(bytes(corrupt))
        with self.assertRaises(core.GlassError):
            visual.inspect_raster(b"not an image")
        with self.assertRaises(core.GlassError):
            visual.mutate_raster(
                png()[0], {"op": "resize_image", "width": 1000000, "height": 1000000}
            )

    def test_svg_gear_one_gear_two_and_byte_exact_undo(self):
        session = self.session()
        tx = self.apply(
            session,
            {"op": "set_svg_text", "element_id": "label", "text": "Gamma"},
            {
                "op": "set_svg_attrs",
                "element_id": "box1",
                "attrs": {"rx": "8", "stroke": ""},
            },
            {"op": "recolor_palette", "mapping": {"#ff0000": "#00ff00"}},
        )["transaction"]
        self.assertEqual(tx["units"][0]["kind"], "text_file")
        info = session.inspect()["snapshot"]
        self.assertIn("#00ff00", info["palette"])
        self.assertNotIn("#ff0000", info["palette"])
        self.assertIn("Gamma", session.path.read_text())
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), SVG)
        redesigned = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 300"><rect id="bg" width="500" height="300" fill="#ccc"/><text id="title" x="20" y="40">New diagram</text></svg>'
        self.apply(session, {"op": "replace_svg", "svg_xml": redesigned})
        self.assertEqual(session.inspect()["snapshot"]["viewBox"], [0, 0, 500, 300])
        session.revert_to("original")
        self.assertEqual(session.path.read_bytes(), SVG)

    def test_svg_security_prose_and_layout_fail_before_journal(self):
        session = self.session()
        unsafe = [
            "<script>alert(1)</script>",
            '<rect onclick="alert(1)"/>',
            '<image href="https://example.com/a.png"/>',
            '<image href="//example.com/a.png"/>',
            '<use href="javascript:alert(1)"/>',
            "<style>body{display:none}</style>",
            '<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">bad</div></foreignObject>',
        ]
        for snippet in unsafe:
            xml = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
                + snippet
                + "</svg>"
            )
            with self.subTest(snippet=snippet), self.assertRaises(core.GlassError):
                self.apply(session, {"op": "replace_svg", "svg_xml": xml})
            self.assertEqual(session.path.read_bytes(), SVG)
        for operation in [
            {"op": "set_svg_text", "element_id": "label", "text": "We delve into it."},
            {"op": "set_svg_text", "element_id": "label", "text": "One\u2014two"},
            {
                "op": "set_svg_attrs",
                "element_id": "second",
                "attrs": {"x": "20", "y": "40"},
            },
            {"op": "set_svg_attrs", "element_id": "label", "attrs": {"x": "390"}},
            {"op": "set_svg_attrs", "element_id": "box1", "attrs": {"onload": "bad()"}},
        ]:
            with self.subTest(operation=operation), self.assertRaises(core.GlassError):
                self.apply(session, operation)
            self.assertEqual(session.path.read_bytes(), SVG)
        self.assertEqual(session.journal.list_transactions(), [])

    def test_svg_locator_ambiguity_and_dtd(self):
        with self.assertRaises(core.GlassError):
            visual.mutate_svg(
                SVG, [{"op": "set_svg_text", "element_id": "absent", "text": "X"}]
            )
        with self.assertRaises(core.GlassError):
            visual.mutate_svg(
                SVG, [{"op": "set_svg_text", "svg_index": 999, "text": "X"}]
            )
        with self.assertRaises(core.GlassError):
            visual.parse_svg(
                b'<!DOCTYPE svg [<!ENTITY x "text">]><svg width="1" height="1">&x;</svg>'
            )
        with self.assertRaises(core.GlassError):
            visual.parse_svg(b'<svg viewBox="0 0 0 4"/>')
        with self.assertRaises(core.GlassError):
            visual.parse_svg(b"<html/>")

    def test_svg_transform_metrics_and_preview_isolation(self):
        xml = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><g transform="translate(100,20) scale(2)"><text id="label" x="10" y="20">Hi</text></g></svg>'
        info = visual.inspect_svg(xml)
        box = next(e["bbox"] for e in info["elements"] if e["tag"] == "text")
        for actual, expected in zip(box, [120, 34.4, 41.6, 32]):
            self.assertAlmostEqual(actual, expected)
        with self.assertRaisesRegex(core.GlassError, "out_of_viewbox"):
            visual.mutate_svg(
                xml,
                [
                    {
                        "op": "set_svg_attrs",
                        "element_id": "label",
                        "attrs": {"transform": "translate(500,0)"},
                    }
                ],
            )
        for attr in (
            'style="position:fixed;inset:0"',
            'style="fill:u\\72l(//evil)"',
            'fill="u\\72l(//evil)"',
            'xml:base="//example.com"',
        ):
            with self.subTest(attr=attr), self.assertRaises(core.GlassError):
                visual.parse_svg(f'<svg width="1" height="1" {attr}/>'.encode())
        session = self.session(
            content=SVG.replace(
                b'id="box1"',
                b'id="visualZoom" data-glass-select="node:stolen" class="glass-marquee"',
            )
        )
        html = visual.studio_state(session)["view_html"]
        self.assertEqual(html.count('id="visualZoom"'), 1)
        self.assertNotIn('data-glass-select="node:stolen"', html)
        self.assertNotIn('class="glass-marquee"', html)

    def test_svg_path_and_group_geometry_estimates(self):
        for source, expected in (
            ("M10 20 h30 v40 h-30 z", [10, 20, 30, 40]),
            ("M0 0 Q10 20 20 0 T40 0", [0, -20, 40, 40]),
            ("M0 0 C10 20 30 20 40 0 S70 -20 80 0", [0, -20, 80, 40]),
        ):
            self.assertEqual(visual._path_bounds(source), expected)
        self.assertIsNone(visual._path_bounds("M0 0 A10 10 0 0 1 20 0"))
        info = visual.inspect_svg(SVG)
        group = next(e for e in info["elements"] if e["tag"] == "g")
        self.assertIsNotNone(group["bbox"])
        self.assertIsNotNone(
            next(e for e in info["elements"] if e["tag"] == "path")["bbox"]
        )

    @unittest.skipUnless(Path("/usr/bin/sips").is_file(), "sips requires macOS")
    def test_real_sips_jpeg_crop_resize_and_metadata(self):
        session = self.session(".jpg", jpeg())
        original = session.path.read_bytes()
        self.assertIn("metadata", session.inspect()["snapshot"])
        tx = self.apply(session, {"op": "resize_image", "width": 6, "height": 4})[
            "transaction"
        ]
        info = visual.inspect_raster(session.path.read_bytes())
        self.assertEqual((info["width"], info["height"]), (6, 4))
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), original)
        tx = self.apply(
            session, {"op": "crop_region", "x": 1, "y": 0, "width": 2, "height": 2}
        )["transaction"]
        info = visual.inspect_raster(session.path.read_bytes())
        self.assertEqual((info["width"], info["height"]), (2, 2))
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), original)

    @unittest.skipUnless(
        shutil.which("magick") or shutil.which("convert"),
        "WebP transforms require an image-tool encoder",
    )
    def test_real_image_tool_webp_transform_and_undo(self):
        original = lossless_webp()
        session = self.session(".webp", original)
        for op, dims in (
            ({"op": "resize_image", "width": 7, "height": 2}, (7, 2)),
            ({"op": "crop_region", "x": 1, "y": 1, "width": 2, "height": 2}, (2, 2)),
        ):
            tx = self.apply(session, op)["transaction"]
            info = visual.inspect_raster(session.path.read_bytes())
            self.assertEqual((info["width"], info["height"]), dims)
            self.assertEqual(info["format"], "webp")
            session.undo(tx["tx_id"])
            self.assertEqual(session.path.read_bytes(), original)

    def test_png_filters_crop_and_resize_preserve_pixels(self):
        for channels in (1, 2, 3, 4):
            original, rows = png(5, 5, channels, filters=True)
            self.assertEqual(visual._png_decode(original)[2], rows)
            cropped = visual.mutate_raster(
                original, {"op": "crop_region", "x": 1, "y": 2, "width": 3, "height": 2}
            )
            self.assertEqual(
                visual._png_decode(cropped)[2],
                [r[channels : 4 * channels] for r in rows[2:4]],
            )
            enlarged = visual.mutate_raster(
                original, {"op": "resize_image", "width": 10, "height": 10}
            )
            decoded = visual._png_decode(enlarged)[2]
            self.assertEqual(decoded[0][:channels], rows[0][:channels])
            self.assertEqual(decoded[1], decoded[0])
            self.assertEqual(decoded[-1][-channels:], rows[-1][-channels:])
        with self.assertRaises(core.GlassError):
            visual.mutate_raster(
                png()[0], {"op": "crop_region", "x": 3, "y": 2, "width": 2, "height": 2}
            )

    def test_multistep_rejection_is_atomic_and_label_box_gate(self):
        session = self.session()
        with self.assertRaisesRegex(core.GlassError, "text_box_overflow"):
            self.apply(
                session,
                {
                    "op": "set_svg_text",
                    "element_id": "label",
                    "text": "A label wider than its box",
                },
            )
        self.assertEqual(session.path.read_bytes(), SVG)
        original = png()[0]
        session = self.session(".png", original)
        with self.assertRaises(core.GlassError):
            self.apply(
                session,
                {"op": "resize_image", "width": 8, "height": 6},
                {"op": "crop_region", "x": 7, "y": 5, "width": 3, "height": 3},
            )
        self.assertEqual(session.path.read_bytes(), original)
        self.assertEqual(session.journal.list_transactions(), [])

    def test_png_decode_rejects_invalid_compressed_pixels(self):
        chunks = visual._png_chunks(png()[0])
        corrupt = visual.PNG_MAGIC + b"".join(
            visual._png_chunk(k, b"invalid" if k == b"IDAT" else v) for k, v in chunks
        )
        with self.assertRaisesRegex(core.GlassError, "compressed pixels"):
            visual.mutate_raster(
                corrupt, {"op": "resize_image", "width": 2, "height": 2}
            )

    def test_raster_journal_checkpoint_revert_export(self):
        original = png()[0]
        session = self.session(".png", original)
        tx = self.apply(
            session, {"op": "crop_region", "x": 0.25, "y": 0, "width": 0.5, "height": 1}
        )["transaction"]
        self.assertEqual(tx["units"][0]["kind"], "binary_artifact")
        cropped = session.path.read_bytes()
        checkpoint = session.save_checkpoint("Cropped")["checkpoint"]["checkpoint_id"]
        self.apply(session, {"op": "resize_image", "width": 8, "height": 6})
        session.revert_to(checkpoint)
        self.assertEqual(session.path.read_bytes(), cropped)
        destination = self.root / "original.png"
        session.export_copy(destination, source_id="original")
        self.assertEqual(destination.read_bytes(), original)
        session.revert_to("original")
        self.assertEqual(session.path.read_bytes(), original)
        tx = self.apply(session, {"op": "resize_image", "width": 8, "height": 6})[
            "transaction"
        ]
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), original)

    def test_runner_is_explicit_verified_and_does_not_receive_live_path(self):
        original = png()[0]
        session = self.session(".png", original)
        op = {"op": "generate_edit", "prompt": "Add a caption", "region": [0, 0, 1, 1]}
        with self.assertRaisesRegex(core.GlassError, "No raster generation"):
            self.apply(session, op)
        for result in (b"invalid", jpeg(), "not bytes", png()[0][:-4]):
            with (
                patch.object(visual, "RASTER_EDIT_RUNNER", return_value=result),
                self.assertRaises(core.GlassError),
            ):
                self.apply(session, op)
            self.assertEqual(session.path.read_bytes(), original)
        output = png(2, 2)[0]
        with patch.object(visual, "RASTER_EDIT_RUNNER", return_value=output) as runner:
            tx = self.apply(session, op)["transaction"]
            runner.assert_called_once_with(original, op)
        self.assertEqual(session.path.read_bytes(), output)
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), original)

    def request(self, server, method, path, body=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", urlsplit(server.url).port, timeout=5
        )
        headers = {"Content-Type": "application/json", "X-Glass-Token": server.token}
        connection.request(
            method,
            path,
            body=json.dumps(body) if body is not None else None,
            headers=headers,
        )
        response = connection.getresponse()
        code, headers, data = (
            response.status,
            dict(response.getheaders()),
            response.read(),
        )
        connection.close()
        return (
            code,
            headers,
            json.loads(data) if headers["Content-Type"] == "application/json" else data,
        )

    def test_loopback_state_media_interact_and_export(self):
        for suffix, data in ((".svg", SVG), (".png", png()[0])):
            session = self.session(suffix, data)
            with SurfaceStudioServer(session) as server:
                status, _, state = self.request(server, "GET", "/api/state")
                self.assertEqual(status, 200)
                html = state["surface"]["view_html"]
                self.assertIn("data-glass-marquee", html)
                self.assertIn("visualZoom", html)
                if suffix == ".svg":
                    self.assertIn('data-glass-select="node:box1"', html)
                    self.assertIn('id="visual-', html)
                status, headers, media = self.request(server, "GET", "/api/media")
                self.assertEqual((status, media), (200, data))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.model.return_value = {
                    "action": "answer",
                    "process": "explain",
                    "thought": "Reading the visual.",
                    "summary": "",
                    "edits": [],
                    "answer": "A diagram.",
                    "mechanics": "Read the selected region.",
                    "citations": ["Region 0,0,1,1"],
                }
                status, _, result = self.request(
                    server,
                    "POST",
                    "/api/interact",
                    {"prompt": "Explain", "locator": {"rect": [0, 0, 1, 1]}},
                )
                self.assertEqual(status, 200)
                self.assertEqual(result["intent"], "ask")
                self.assertEqual(
                    self.request(server, "GET", "/api/export_download")[2], data
                )

    def test_concurrent_file_change_blocks_publication(self):
        session = self.session()

        def change(*args, **kwargs):
            session.path.write_bytes(SVG + b"\n")
            return edit_plan(
                {"op": "set_svg_text", "element_id": "label", "text": "Gamma"}
            )

        self.model.side_effect = change
        with self.assertRaises(core.GlassConflictError):
            session.apply("Change label")
        self.assertEqual(session.path.read_bytes(), SVG + b"\n")
        self.assertEqual(session.journal.list_transactions(), [])


if __name__ == "__main__":
    unittest.main()

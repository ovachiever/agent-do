#!/usr/bin/env python3
"""First-principles unit tests for `tools/agent-design/design_asset.py` (`svg`, `layers`, `photo`)."""

from __future__ import annotations

from base64 import b64encode
import contextlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
from typing import Callable
import unittest
from unittest.mock import patch
import zlib

TOOL_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = TOOL_DIR.parents[1]
sys.path.insert(0, str(TOOL_DIR))
sys.path.insert(0, str(ROOT_DIR / "lib"))

import design  # noqa: E402
import design_asset  # noqa: E402
from design_browser import DesignError  # noqa: E402


# ── Real Multi-Filter RFC 2083 PNG Synthesizer for First-Principles Verification ─


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return (
        struct.pack(">I4s", len(payload), chunk_type) + payload + struct.pack(">I", crc)
    )


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def synthesize_png(
    width: int,
    height: int,
    pixel_fn: Callable[[int, int], tuple[int, ...]],
    *,
    color_type: int = 6,
    filter_for_row: Callable[[int], int] = lambda y: y % 5,
) -> tuple[bytes, bytes]:
    """Encode a real PNG applying forward RFC 2083 scanline filters 0..4; returns `(png_bytes, expected_rgba_bytes)`."""
    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    prev_raw = bytearray(stride)
    filtered_stream = bytearray()
    expected_rgba = bytearray(width * height * 4)

    for y in range(height):
        row = bytearray(stride)
        for x in range(width):
            px = pixel_fn(x, y)
            if color_type == 6:
                r, g, b, a = px
                base = x * 4
                row[base : base + 4] = bytes((r, g, b, a))
                rgba_pos = (y * width + x) * 4
                expected_rgba[rgba_pos : rgba_pos + 4] = bytes((r, g, b, a))
            else:
                r, g, b = px[:3]
                base = x * 3
                row[base : base + 3] = bytes((r, g, b))
                rgba_pos = (y * width + x) * 4
                expected_rgba[rgba_pos : rgba_pos + 4] = bytes((r, g, b, 255))

        ftype = filter_for_row(y)
        encoded = bytearray(stride)
        if ftype == 0:  # None
            encoded[:] = row
        elif ftype == 1:  # Sub
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                encoded[i] = (row[i] - left) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                encoded[i] = (row[i] - prev_raw[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                encoded[i] = (row[i] - ((left + prev_raw[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev_raw[i]
                up_left = prev_raw[i - bpp] if i >= bpp else 0
                encoded[i] = (row[i] - _paeth(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"unsupported test filter {ftype}")

        filtered_stream.append(ftype)
        filtered_stream.extend(encoded)
        prev_raw = row

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    compressed = zlib.compress(bytes(filtered_stream), level=6)
    mid = len(compressed) // 2
    # Split across 2 IDAT chunks to exercise multi-IDAT concatenation too.
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed[:mid])
        + _png_chunk(b"IDAT", compressed[mid:])
        + _png_chunk(b"IEND", b"")
    )
    return png_bytes, bytes(expected_rgba)


def synthesize_minimal_jpeg_header(width: int, height: int) -> bytes:
    """Build a valid SOI + APP0 + SOF0 + EOI JPEG header carrying exact `(width, height)`."""
    app0_payload = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    app0 = b"\xff\xe0" + struct.pack(">H", len(app0_payload) + 2) + app0_payload
    sof0_body = (
        struct.pack(">BHHB", 8, height, width, 3)
        + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    )
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_body) + 2) + sof0_body
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


class StdlibPngDecoderTests(unittest.TestCase):
    def test_reconstructs_all_five_filters_byte_for_byte_rgba(self) -> None:
        def gradient_px(x: int, y: int) -> tuple[int, int, int, int]:
            r = (x * 17 + y * 31) & 0xFF
            g = (x * 9 ^ (y * 13)) & 0xFF
            b = (255 - ((x * 5 + y * 7) & 0xFF)) & 0xFF
            a = 255 if (10 <= x < 42 and 8 <= y < 32) else 0
            return (r, g, b, a)

        png_data, expected_rgba = synthesize_png(
            50, 40, gradient_px, color_type=6, filter_for_row=lambda y: y % 5
        )
        info = design_asset.decode_png(png_data)
        self.assertEqual((info.width, info.height), (50, 40))
        self.assertEqual(info.color_type, 6)
        self.assertEqual(info.filters_seen, (0, 1, 2, 3, 4))
        self.assertEqual(info.rgba_bytes, expected_rgba)
        # Cutout spans x in [10..41] on width 50 -> [0.2, ..., 0.84]; y in [8..31] on height 40 -> [0.2, ..., 0.8]
        self.assertEqual(info.focal_bbox, [0.2, 0.2, 0.84, 0.8])

    def test_each_individual_filter_and_rgb_color_type_2(self) -> None:
        for filter_id in (0, 1, 2, 3, 4):
            with self.subTest(filter_id=filter_id):
                png_data, expected_rgba = synthesize_png(
                    24,
                    18,
                    lambda x, y: (
                        (x * 23 + y) & 0xFF,
                        (y * 41) & 0xFF,
                        ((x + y) * 19) & 0xFF,
                    ),
                    color_type=2,
                    filter_for_row=lambda _y, f=filter_id: f,
                )
                info = design_asset.decode_png(png_data)
                self.assertEqual(info.color_type, 2)
                self.assertEqual(info.filters_seen, (filter_id,))
                self.assertEqual(info.opaque_ratio, 1.0)
                self.assertEqual(info.transparent_ratio, 0.0)
                self.assertEqual(info.rgba_bytes, expected_rgba)

    def test_rejects_corrupt_crc_and_unknown_filter(self) -> None:
        png_data, _ = synthesize_png(8, 8, lambda _x, _y: (10, 20, 30, 255))
        tampered = png_data[:-6] + b"\xff" + png_data[-5:]
        with self.assertRaises(DesignError) as crc_ctx:
            design_asset.decode_png(tampered)
        self.assertIn("png_crc_mismatch", str(crc_ctx.exception))

        # Inject illegal scanline filter 9 with valid CRC
        ihdr = struct.pack(">IIBBBBB", 4, 2, 8, 6, 0, 0, 0)
        bad_raw = bytes([9]) + bytes(16) + bytes([0]) + bytes(16)
        bad_png = (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bad_raw))
            + _png_chunk(b"IEND", b"")
        )
        with self.assertRaises(DesignError) as flt_ctx:
            design_asset.decode_png(bad_png)
        self.assertIn("png_invalid_filter", str(flt_ctx.exception))


class LayersPipelineTests(unittest.TestCase):
    def _make_valid_four_plates(self, w: int = 120, h: int = 80) -> list[bytes]:
        bg, _ = synthesize_png(
            w, h, lambda x, y: (220, 214, 204, 255), filter_for_row=lambda y: y % 5
        )
        mid1, _ = synthesize_png(
            w,
            h,
            lambda x, y: (90, 110, 130, 255 if (12 <= x < 60 and 20 <= y < 60) else 0),
            filter_for_row=lambda y: (y + 1) % 5,
        )
        mid2, _ = synthesize_png(
            w,
            h,
            lambda x, y: (140, 95, 70, 255 if (30 <= x < 90 and 12 <= y < 68) else 0),
            filter_for_row=lambda y: (y + 2) % 5,
        )
        fg, _ = synthesize_png(
            w,
            h,
            lambda x, y: (30, 35, 42, 255 if (60 <= x < 108 and 16 <= y < 64) else 0),
            filter_for_row=lambda y: (y + 4) % 5,
        )
        return [bg, mid1, mid2, fg]

    def test_valid_inpainted_four_plate_stage_writes_manifest_css_and_tsx(self) -> None:
        plates = self._make_valid_four_plates()
        fake_response = {
            "provider": "google",
            "model": "gemini-nano-banana-3",
            "text": "Decomposed 4 plates",
            "inline_data": [{"mime_type": "image/png", "data": p} for p in plates],
            "usage": {"totalTokenCount": 890},
            "elapsed_ms": 1240,
        }

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "public" / "visuals" / "hero-stage"
            stdout = io.StringIO()
            with (
                patch(
                    "design_asset.media_call", return_value=fake_response
                ) as mock_call,
                contextlib.redirect_stdout(stdout),
            ):
                rc = design.main(
                    [
                        "asset",
                        "layers",
                        "architectural travertine studio",
                        "--out",
                        str(out_dir),
                        "--plates",
                        "4",
                        "--aspect",
                        "16:9",
                        "--json",
                    ]
                )

            self.assertEqual(rc, 0)
            mock_call.assert_called_once()
            _, kwargs = mock_call.call_args
            self.assertEqual(kwargs["thinking_level"], "HIGH")
            self.assertEqual(kwargs["image_config"]["task"], "LAYER_DECOMPOSITION")
            self.assertEqual(kwargs["image_config"]["background"], "TRANSPARENT")

            result = json.loads(stdout.getvalue())
            self.assertTrue(result["success"])
            self.assertEqual(result["kind"], "depth-stage")
            self.assertEqual(result["plate_count"], 4)
            self.assertEqual(result["max_shift_px"], 22)
            self.assertGreaterEqual(result["bleed_px"], result["max_shift_px"])

            layers_json = json.loads(
                (out_dir / "layers.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                [p["depth"] for p in layers_json["plates"]], [0.15, 0.433, 0.717, 1.0]
            )
            self.assertEqual(
                layers_json["plates"][1]["focal_bbox"], [0.1, 0.25, 0.5, 0.75]
            )
            self.assertEqual(
                layers_json["plates"][3]["focal_bbox"], [0.5, 0.2, 0.9, 0.8]
            )
            self.assertTrue(
                layers_json["plates"][0]["src"].startswith(
                    "/visuals/hero-stage/plate-0-bg."
                )
            )

            css_text = (out_dir / "depth-stage.css").read_text(encoding="utf-8")
            self.assertIn("--bleed: calc(var(--max-shift, 22px) * 1.3);", css_text)
            self.assertIn("overflow: clip;", css_text)
            self.assertIn("animation-timeline: view();", css_text)
            self.assertIn("@media (prefers-reduced-motion: no-preference)", css_text)

            tsx_text = (out_dir / "HeroStage.tsx").read_text(encoding="utf-8")
            self.assertIn('data-asset-kind="depth-stage"', tsx_text)
            self.assertIn('data-focal-bbox="[0.5, 0.2, 0.9, 0.8]"', tsx_text)

    def test_punched_out_layer0_alpha_hole_fails_closed(self) -> None:
        plates = self._make_valid_four_plates(100, 100)
        # Punch a 10x10 transparent hole (1% transparent -> 99.0% opaque < 99.9%) in Layer 0!
        punched_bg, _ = synthesize_png(
            100,
            100,
            lambda x, y: (200, 200, 200, 0 if (45 <= x < 55 and 45 <= y < 55) else 255),
        )
        plates[0] = punched_bg

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "punched-stage"
            with self.assertRaises(DesignError) as ctx:
                design_asset.process_layer_plates(
                    plates,
                    out_dir=out_dir,
                    slug="punched-stage",
                    component_name="PunchedStage",
                    api_aspect="16:9",
                    css_aspect="16 / 9",
                )
            self.assertIn("layer0_inpainting_incomplete", str(ctx.exception))
            self.assertFalse(
                out_dir.exists(), "fail-closed check must not write partial stage files"
            )

    def test_registration_mismatch_and_invalid_plate_counts_fail_closed(self) -> None:
        plates = self._make_valid_four_plates(120, 80)
        mismatched_fg, _ = synthesize_png(
            120,
            82,
            lambda x, y: (30, 30, 30, 255 if (20 <= x < 60 and 20 <= y < 60) else 0),
        )
        plates[3] = mismatched_fg

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(DesignError) as ctx:
                design_asset.process_layer_plates(
                    plates,
                    out_dir=Path(tmp) / "bad-reg",
                    slug="bad-reg",
                    component_name="BadReg",
                    api_aspect="16:9",
                    css_aspect="16 / 9",
                )
            self.assertIn("plate_registration_mismatch", str(ctx.exception))

            # Fewer than 3 plates rejected
            with self.assertRaises(DesignError) as count_ctx:
                design_asset.process_layer_plates(
                    plates[:2],
                    out_dir=Path(tmp) / "too-few",
                    slug="too-few",
                    component_name="TooFew",
                    api_aspect="16:9",
                    css_aspect="16 / 9",
                )
            self.assertIn("invalid_plate_count", str(count_ctx.exception))


class SvgPipelineTests(unittest.TestCase):
    SAMPLE_DESIGN_MD = """---
colors:
  surface: "oklch(97% 0.01 85)"
  ink: "#141619"
  primary: "oklch(56% 0.19 28)"
  heading: "{colors.ink}"
typography:
  headline-display:
    fontFamily: "'Instrument Serif', Georgia, serif"
  body-md:
    fontFamily: "'Plus Jakarta Sans', system-ui, sans-serif"
  data-numeral:
    fontFamily: "'JetBrains Mono', monospace"
---
# DESIGN.md
"""

    def test_hybrid_svg_extracts_base64_plates_binds_oklab_tokens_and_stays_under_4kb(
        self,
    ) -> None:
        embedded_png, _ = synthesize_png(
            64, 36, lambda x, y: ((x * 3) & 0xFF, (y * 6) & 0xFF, 140, 255)
        )
        b64_png = b64encode(embedded_png).decode("ascii")
        # oklch(56% 0.19 28) is a warm vermilion (~ #c84628); #15171a is perceptually near #141619 (--color-ink).
        raw_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 675">
  <defs>
    <linearGradient id="sheen"><stop offset="0%" stop-color="#ffffff"/></linearGradient>
  </defs>
  <g id="background-layer">
    <rect width="1200" height="675" fill="#f9f6f0" stroke="none"/>
    <image width="1200" height="675" href="data:image/png;base64,{b64_png}"/>
  </g>
  <g id="vector-artwork">
    <path d="M100 100 L400 100" stroke="#c84628" stroke-width="2" fill="none"/>
    <circle cx="250" cy="250" r="40" fill="url(#sheen)" stroke="currentColor"/>
  </g>
  <g id="typography-layer">
    <text x="100" y="180" font-family="Georgia" font-size="48" font-weight="700" fill="#15171a"> Precision Craft </text>
    <text x="100" y="230" font-family="Inter" font-size="16" fill="#141619">Live vector copy</text>
    <text x="100" y="270" class="tabular-mono" font-size="14" fill="#c84628">99.94%</text>
  </g>
</svg>"""

        fake_resp = {
            "provider": "google",
            "model": "gemini-nano-banana-3",
            "text": "",
            "inline_data": [
                {"mime_type": "image/svg+xml", "data": raw_svg.encode("utf-8")}
            ],
            "usage": {},
            "elapsed_ms": 980,
        }

        with tempfile.TemporaryDirectory() as tmp:
            design_md = Path(tmp) / "DESIGN.md"
            design_md.write_text(self.SAMPLE_DESIGN_MD, encoding="utf-8")
            out_dir = Path(tmp) / "public" / "visuals" / "hero-diagram"
            stdout = io.StringIO()

            with (
                patch("design_asset.media_call", return_value=fake_resp),
                contextlib.redirect_stdout(stdout),
            ):
                rc = design.main(
                    [
                        "asset",
                        "svg",
                        "precision editorial diagram",
                        "--out",
                        str(out_dir),
                        "--design",
                        str(design_md),
                        "--json",
                    ]
                )

            self.assertEqual(rc, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["kind"], "svg-layered")
            self.assertLess(payload["inline_svg_bytes"], 4096)
            self.assertEqual(len(payload["extracted_plates"]), 1)
            plate_file = out_dir / payload["extracted_plates"][0]["file"]
            self.assertTrue(plate_file.is_file())
            self.assertGreater(plate_file.stat().st_size, 0)

            svg_out = (out_dir / "hero-diagram.svg").read_text(encoding="utf-8")
            self.assertNotIn("data:image/", svg_out)
            self.assertIn('data-asset-kind="svg-layered"', svg_out)
            self.assertIn('data-layer="background-layer"', svg_out)
            self.assertIn('data-layer="typography-layer"', svg_out)
            self.assertIn("var(--color-primary)", svg_out)
            self.assertIn("var(--color-surface)", svg_out)
            self.assertTrue(
                "var(--color-ink)" in svg_out or "var(--color-heading)" in svg_out
            )
            # Sentinels must stay intact
            self.assertIn('fill="none"', svg_out)
            self.assertIn('fill="url(#sheen)"', svg_out)
            self.assertIn('stroke="currentColor"', svg_out)
            # Fonts bound to CSS custom properties
            self.assertIn('font-family="var(--font-display)"', svg_out)
            self.assertIn('font-family="var(--font-body)"', svg_out)
            self.assertIn('font-family="var(--font-mono)"', svg_out)

            tsx_out = (out_dir / "HeroDiagram.tsx").read_text(encoding="utf-8")
            self.assertNotIn("data:image/", tsx_out)
            self.assertIn('data-asset-kind="svg-layered"', tsx_out)
            self.assertIn("strokeWidth=", tsx_out)
            self.assertIn('"/visuals/hero-diagram/hero-diagram-plate-0.', tsx_out)
            self.assertEqual(
                payload["live_text"], ["Precision Craft", "Live vector copy", "99.94%"]
            )

    def test_pure_vector_rejects_embedded_image_and_accepts_pure_paths(self) -> None:
        tiny_png, _ = synthesize_png(4, 4, lambda _x, _y: (0, 0, 0, 255))
        hybrid_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            f'<image width="64" height="64" href="data:image/png;base64,{b64encode(tiny_png).decode("ascii")}"/>'
            "</svg>"
        )
        tokens = design_asset.DesignTokens(
            colors={},
            fonts={
                "display": "var(--font-display)",
                "body": "var(--font-body)",
                "mono": "var(--font-mono)",
            },
            font_families={},
        )
        with tempfile.TemporaryDirectory() as tmp:
            bad_dir = Path(tmp) / "bad-pure"
            with self.assertRaises(DesignError) as ctx:
                design_asset.process_svg_xml(
                    hybrid_svg,
                    out_dir=bad_dir,
                    slug="icon",
                    component_name="Icon",
                    tokens=tokens,
                    pure_vector=True,
                )
            self.assertIn("svg_pure_vector_violation", str(ctx.exception))
            self.assertFalse(bad_dir.exists())

            clean_svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
                '<path d="M4 12h16" stroke="#111111" stroke-width="2"/>'
                "</svg>"
            )
            good_dir = Path(tmp) / "good-pure"
            manifest = design_asset.process_svg_xml(
                clean_svg,
                out_dir=good_dir,
                slug="arrow-icon",
                component_name="ArrowIcon",
                tokens=tokens,
                pure_vector=True,
            )
            self.assertTrue(manifest["pure_vector"])
            self.assertEqual(manifest["extracted_plates"], [])
            self.assertTrue((good_dir / "arrow-icon.svg").is_file())

    def test_rejects_xss_script_foreign_object_event_handlers_and_doctype(self) -> None:
        tokens = design_asset.DesignTokens(
            colors={},
            fonts={
                "display": "var(--font-display)",
                "body": "var(--font-body)",
                "mono": "var(--font-mono)",
            },
            font_families={},
        )
        hostile_payloads = [
            (
                '<svg viewBox="0 0 10 10"><script>alert(1)</script></svg>',
                "svg_unsafe_element",
            ),
            (
                '<svg viewBox="0 0 10 10"><foreignObject><div>xss</div></foreignObject></svg>',
                "svg_unsafe_element",
            ),
            (
                '<svg viewBox="0 0 10 10" onload="alert(1)"><rect width="10" height="10"/></svg>',
                "svg_unsafe_attribute",
            ),
            (
                '<svg viewBox="0 0 10 10"><a href="javascript:alert(1)"><text>x</text></a></svg>',
                "svg_unsafe_uri",
            ),
            (
                '<!DOCTYPE svg [<!ENTITY xxe "bad">]><svg viewBox="0 0 10 10"/>',
                "svg_unsafe_xml",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for idx, (xml_blob, expected_code) in enumerate(hostile_payloads):
                with self.subTest(expected_code=expected_code, idx=idx):
                    with self.assertRaises(DesignError) as ctx:
                        design_asset.process_svg_xml(
                            xml_blob,
                            out_dir=Path(tmp) / f"xss-{idx}",
                            slug="xss",
                            component_name="Xss",
                            tokens=tokens,
                            pure_vector=False,
                        )
                    self.assertIn(expected_code, str(ctx.exception))


class WikimediaAndLocalPhotoTests(unittest.TestCase):
    def test_wikimedia_filtering_license_enforcement_and_html_sanitization(
        self,
    ) -> None:
        fixture_api_response = {
            "query": {
                "pages": [
                    {
                        "index": 1,
                        "title": "File:Tiny_thumbnail.jpg",
                        "imageinfo": [
                            {
                                "width": 1024,
                                "height": 768,
                                "mime": "image/jpeg",
                                "url": "https://upload.wikimedia.org/tiny.jpg",
                                "extmetadata": {"LicenseShortName": {"value": "CC0"}},
                            }
                        ],
                    },
                    {
                        "index": 2,
                        "title": "File:Architecture_Vector_Icon.svg",
                        "imageinfo": [
                            {
                                "width": 2400,
                                "height": 1600,
                                "mime": "image/svg+xml",
                                "url": "https://upload.wikimedia.org/icon.svg",
                                "extmetadata": {"LicenseShortName": {"value": "CC0"}},
                            }
                        ],
                    },
                    {
                        "index": 3,
                        "title": "File:Alpine_Region_Overview.jpg",
                        "categories": [
                            {"title": "Category:Locator maps of Switzerland"}
                        ],
                        "imageinfo": [
                            {
                                "width": 2400,
                                "height": 1600,
                                "mime": "image/jpeg",
                                "url": "https://upload.wikimedia.org/map.jpg",
                                "extmetadata": {
                                    "LicenseShortName": {"value": "CC BY 4.0"}
                                },
                            }
                        ],
                    },
                    {
                        "index": 4,
                        "title": "File:NonCommercial_Studio.jpg",
                        "imageinfo": [
                            {
                                "width": 2400,
                                "height": 1600,
                                "mime": "image/jpeg",
                                "url": "https://upload.wikimedia.org/nc.jpg",
                                "extmetadata": {
                                    "LicenseShortName": {"value": "CC BY-NC 4.0"}
                                },
                            }
                        ],
                    },
                    {
                        "index": 5,
                        "title": "File:Travertine_Courtyard_At_Dawn.png",
                        "categories": [{"title": "Category:Architectural photography"}],
                        "imageinfo": [
                            {
                                "width": 2000,
                                "height": 1333,
                                "thumbwidth": 1800,
                                "thumbheight": 1200,
                                "mime": "image/png",
                                "url": "https://upload.wikimedia.org/orig/travertine.png",
                                "thumburl": "https://upload.wikimedia.org/thumb/travertine-1800.png",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Travertine_Courtyard_At_Dawn.png",
                                "extmetadata": {
                                    "Artist": {
                                        "value": '<a href="//commons.wikimedia.org/wiki/User:Mies" class="extiw">Clara &amp; Studio</a><script>evil()</script>'
                                    },
                                    "Credit": {
                                        "value": '<span class="int-own-work">Own work</span>'
                                    },
                                    "LicenseShortName": {
                                        "value": "<b>CC BY-SA 4.0</b>"
                                    },
                                    "LicenseUrl": {
                                        "value": "//creativecommons.org/licenses/by-sa/4.0/"
                                    },
                                    "ImageDescription": {
                                        "value": "<p>Morning sun across <i>travertine</i> stone courtyard.</p>"
                                    },
                                },
                            }
                        ],
                    },
                ]
            }
        }

        filtered = design_asset.filter_wikimedia_candidates(fixture_api_response)
        self.assertEqual(len(filtered), 1)
        winner = filtered[0]
        self.assertEqual(winner["artist"], "Clara & Studio")
        self.assertEqual(winner["credit"], "Own work")
        self.assertEqual(winner["license"], "CC BY-SA 4.0")
        self.assertEqual(
            winner["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/"
        )
        self.assertEqual(
            winner["alt"], "Morning sun across travertine stone courtyard."
        )

        # Test full CLI photo execution with mocked HTTP transport (1800x1200 PNG download)
        hi_res_png, _ = synthesize_png(
            1800,
            120,
            lambda x, y: (190, 182, 170, 255),
            color_type=2,
            filter_for_row=lambda _y: 0,
        )

        def fake_http_get(url: str, *, accept: str = "*/*", timeout: int = 30) -> bytes:
            if "w/api.php" in url:
                return json.dumps(fixture_api_response).encode("utf-8")
            return hi_res_png

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "public" / "visuals" / "editorial-photo"
            stdout = io.StringIO()
            with (
                patch("design_asset._http_get_bytes", side_effect=fake_http_get),
                contextlib.redirect_stdout(stdout),
            ):
                rc = design.main(
                    [
                        "asset",
                        "photo",
                        "travertine courtyard architecture",
                        "--out",
                        str(out_dir),
                        "--json",
                    ]
                )

            self.assertEqual(rc, 0)
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["kind"], "credited-photo")
            self.assertEqual(len(result["photos"]), 1)
            photo = result["photos"][0]
            self.assertEqual(photo["artist"], "Clara & Studio")
            self.assertEqual(photo["width"], 1800)
            self.assertTrue((out_dir / photo["file"]).is_file())
            self.assertTrue((out_dir / "credits.json").is_file())

            tsx_text = (out_dir / "EditorialPhoto.tsx").read_text(encoding="utf-8")
            self.assertIn("export function CreditedPhoto", tsx_text)
            self.assertIn("export function PhotoCredits", tsx_text)
            self.assertIn('data-asset-kind="credited-photo"', tsx_text)
            self.assertIn("data-credit-id={item.id}", tsx_text)

    def test_local_directory_photo_import_reads_png_and_jpeg_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = Path(tmp) / "brand-shots"
            src_dir.mkdir()
            png_bytes, _ = synthesize_png(
                320, 200, lambda _x, _y: (40, 60, 80), color_type=2
            )
            (src_dir / "workshop-bench.png").write_bytes(png_bytes)
            # Also verify pure-Python JPEG SOF0 dimension parser directly
            jpeg_header = synthesize_minimal_jpeg_header(1920, 1080)
            self.assertEqual(
                design_asset.read_raster_dimensions(jpeg_header),
                (1920, 1080, "image/jpeg"),
            )

            out_dir = Path(tmp) / "public" / "visuals" / "brand"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = design.main(
                    [
                        "asset",
                        "photo",
                        "workshop",
                        "--from",
                        str(src_dir),
                        "--out",
                        str(out_dir),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["source"], "local")
            self.assertEqual(payload["photos"][0]["width"], 320)
            self.assertEqual(payload["photos"][0]["height"], 200)
            self.assertTrue((out_dir / "credits.json").is_file())
            self.assertTrue((out_dir / "Brand.tsx").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)

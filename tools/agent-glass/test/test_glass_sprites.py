"""Headless verification of Glass assets, native packing, and generation reuse."""

import hashlib
from base64 import b64decode
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_boss_sprites as build
import glass_sprites as sprites

BATTLE_HASHES = {
    "arena-bg": "4b801d6eb0c49d3078ae12b20679b42186c96f3eddb201aed9a25ef065b96173",
    "prism-hero": "54dfc5e7764d6d6f4878e95ac5ccff6d7fb7e9286cf94684d06caf9ee5e6adbb",
    "prism-slash": "0874cedaceb262250d621fa656944f6d4268d79e2ac15a73216e73d9f672c562",
    "boss-hydra": "e44a56c6f132c59dbf6b46758ca3eed36a265ee71e29622b86840624bbc6d166",
    "boss-wyrm": "11d3f757eb1630c264b4a1139e46a97b5de87c53ed3c78c79ee4a33ea24fedaa",
    "boss-golem": "1fb87e0c0ba2e937012aada85e296fd5f46f1dbe26997f4b03db49ceebb080d6",
    "boss-lich": "8931f3d2d352cc6cfbf0ade4b9f932d0f07c4b4d349c3caa363d288297ab132f",
    "boss-specter": "c63ac24d3ad8f85691a553f3ab327e1780d0563d0a6f5352fa4c76bf58b0e8d9",
}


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


class AssetTests(unittest.TestCase):
    def test_all_assets_and_battle_bytes(self):
        manifest = sprites.load_sprite_manifest()
        self.assertEqual(len(manifest["assets"]), len(build.ASSET_KEYS))
        self.assertEqual(set(manifest["assets"]), set(build.ASSET_KEYS))
        for key, asset in manifest["assets"].items():
            with self.subTest(key=key):
                path = sprites.resolve_sprite_file(asset["filename"])
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                self.assertEqual(asset["sha256"], digest)
                if key in BATTLE_HASHES:
                    self.assertEqual(BATTLE_HASHES[key], digest)
                width, height, pixels = read_rgba_png(path)
                self.assertEqual(
                    (width, height), (560, 112) if key in build.BACKDROPS else (256, 64)
                )
                self.assertEqual((asset["width"], asset["height"]), (width, height))
                self.assertEqual(
                    (asset["frame_width"], asset["frame_height"], asset["frame_count"]),
                    (560, 112, 1) if key in build.BACKDROPS else (64, 64, 4),
                )
                if key in build.BACKDROPS:
                    self.assertEqual(set(pixels[3::4]), {255})
                    continue
                self.assertEqual(set(pixels[3::4]), {0, 255})
                for i in range(0, len(pixels), 4):
                    r, g, b, a = pixels[i : i + 4]
                    self.assertFalse(r > 210 and b > 210 and g < 60 and a)
                    if a == 0:
                        self.assertEqual((r, g, b), (0, 0, 0))
                for frame in range(4):
                    points = [
                        (x, y)
                        for y in range(64)
                        for x in range(64)
                        if pixels[(y * 256 + frame * 64 + x) * 4 + 3]
                    ]
                    self.assertTrue(0.04 <= len(points) / 4096 <= 0.85)
                    self.assertFalse(set(points) & {(0, 0), (0, 63), (63, 0), (63, 63)})
                    xs, ys = zip(*points)
                    self.assertLessEqual(max(xs) - min(xs) + 1, 58)
                    self.assertLessEqual(max(ys) - min(ys) + 1, 58)
                    self.assertLessEqual(abs((min(xs) + max(xs)) / 2 - 32), 0.5)
                    if key in {"prism-slash", "mote-spark"}:
                        self.assertLessEqual(abs((min(ys) + max(ys)) / 2 - 32), 0.5)
                    else:
                        self.assertEqual(max(ys), 61)

    def test_process_resolution(self):
        expected = {
            "explain": ("discovery", "The Arcane Archive", "ILLUMINATED!"),
            "synthesize": ("discovery", "The Star Cartographer", "MAPPED!"),
            "audit": ("discovery", "The Truth Lantern", "VERIFIED!"),
            "lineage": ("discovery", "The Crystal Still", "PROVEN!"),
            "restyle": ("craft", "The Prism Atelier", "MASTERWORK!"),
            "structure": ("craft", "The Arcane Architect", "CONSTRUCTED!"),
            "model_data": ("craft", "The Clockwork Ledger", "BALANCED!"),
            "draft": ("craft", "The Rune Scribe", "INSCRIBED!"),
            "fit_line": ("battle", "Line-Wrap Hydra", "VICTORY!"),
            "cut_slop": ("battle", "Slop Wyrm", "VICTORY!"),
            "fix_layout": ("battle", "Layout Golem", "VICTORY!"),
            "fix_formula": ("battle", "Formula Lich", "VICTORY!"),
            "reconcile_drift": ("battle", "Drift Specter", "VICTORY!"),
        }
        self.assertEqual(
            set(sprites.load_sprite_manifest()["processes"]), set(expected)
        )
        for key, identity in expected.items():
            scene = sprites.scene_for_process(key)
            self.assertEqual(
                tuple(scene[k] for k in ("family", "title", "completion")), identity
            )
            self.assertEqual(
                scene["gauge_mode"], "drain" if identity[0] == "battle" else "fill"
            )
            if identity[0] != "battle":
                self.assertEqual(scene["actor"], "scene-" + key.replace("_", "-"))
                self.assertEqual(scene["mote"], "mote-spark")
                self.assertEqual(scene["prop"], "prop-" + identity[0])
                self.assertEqual(
                    scene["backdrop"],
                    "archive-bg" if identity[0] == "discovery" else "atelier-bg",
                )
            else:
                self.assertEqual(scene["actor"], "prism-hero")
                self.assertEqual(scene["mote"], "prism-slash")
                self.assertEqual(scene["backdrop"], "arena-bg")
                self.assertEqual(scene["prop"], build.BOSSES[identity[1]])
            for field in ("actor", "backdrop", "mote", "prop"):
                self.assertIsNotNone(sprites.resolve_sprite_file(scene[field] + ".png"))
        with self.assertRaises(KeyError):
            sprites.scene_for_process("unknown")
        scene["title"] = "mutated"
        self.assertNotEqual(sprites.scene_for_process(key)["title"], "mutated")

    def test_reading_resolution(self):
        expected = {
            "scriptorium": (
                "Candlelit Scriptorium",
                "READ!",
                "archive-bg",
                "read-scriptorium",
                "prop-study-stack",
            ),
            "jeweler_loupe": (
                "The Jeweler's Loupe",
                "EXAMINED!",
                "study-desk-bg",
                "read-loupe",
                "prop-specimen-stand",
            ),
            "microfiche": (
                "The Microfiche Reel",
                "INDEXED!",
                "archive-bg",
                "read-microfiche",
                "prop-chart-easel",
            ),
            "ticker_tape": (
                "Ticker-Tape Telegraph",
                "DECODED!",
                "study-desk-bg",
                "read-telegraph",
                "prop-specimen-stand",
            ),
            "light_table": (
                "Drafting Light-Table",
                "MEASURED!",
                "study-desk-bg",
                "read-lighttable",
                "prop-chart-easel",
            ),
            "apothecary_scale": (
                "Apothecary's Balance",
                "WEIGHED!",
                "darkroom-lab-bg",
                "read-apothecary",
                "prop-specimen-stand",
            ),
            "observatory": (
                "Observatory Telescope",
                "SIGHTED!",
                "observatory-bg",
                "read-telescope",
                "prop-discovery",
            ),
            "field_journal": (
                "Botanist's Field Journal",
                "CATALOGED!",
                "study-desk-bg",
                "read-botanist",
                "prop-study-stack",
            ),
            "clockmaker": (
                "Clockmaker's Escapement",
                "CALIBRATED!",
                "darkroom-lab-bg",
                "read-clockmaker",
                "prop-specimen-stand",
            ),
            "darkroom_tray": (
                "Darkroom Safelight Tray",
                "DEVELOPED!",
                "darkroom-lab-bg",
                "read-darkroom",
                "prop-chart-easel",
            ),
            "map_dividers": (
                "Cartographer's Map",
                "PLOTTED!",
                "observatory-bg",
                "read-cartographer",
                "prop-chart-easel",
            ),
            "phonograph_horn": (
                "Phonograph Listening Horn",
                "TRANSCRIBED!",
                "study-desk-bg",
                "read-phonograph",
                "prop-study-stack",
            ),
            "tablet_brush": (
                "Archaeology Brush & Tablet",
                "UNEARTHED!",
                "archive-bg",
                "read-archaeology",
                "prop-study-stack",
            ),
        }
        manifest = sprites.load_sprite_manifest()
        self.assertEqual(set(sprites.READING_SCENES), set(expected))
        self.assertEqual(manifest["reading_scenes"], sprites.READING_SCENES)
        self.assertEqual(len(manifest["processes"]), 13)
        for key, identity in expected.items():
            with self.subTest(key=key), patch.object(
                sprites, "load_sprite_manifest", return_value=manifest
            ):
                scene = sprites.scene_for_reading(key)
                self.assertEqual(
                    tuple(
                        scene[k]
                        for k in ("title", "completion", "backdrop", "actor", "prop")
                    ),
                    identity,
                )
                self.assertEqual(scene["family"], "discovery")
                self.assertEqual(scene["gauge_mode"], "fill")
                self.assertEqual(scene["mote"], "mote-spark")
                for field in ("backdrop", "actor", "mote", "prop"):
                    self.assertIsNotNone(
                        sprites.resolve_sprite_file(
                            manifest["assets"][scene[field]]["filename"]
                        )
                    )
                scene["title"] = "mutated"
                self.assertEqual(manifest["reading_scenes"][key]["title"], identity[0])
                self.assertEqual(sprites.scene_for_reading(key)["title"], identity[0])
        with self.assertRaises(KeyError):
            sprites.scene_for_reading("unknown")

    def test_reading_resolution_fails_closed(self):
        for field in ("backdrop", "actor", "mote", "prop"):
            for filename in ("../outside.png", "missing.png"):
                with self.subTest(field=field, filename=filename):
                    manifest = sprites.load_sprite_manifest()
                    asset_key = manifest["reading_scenes"]["scriptorium"][field]
                    manifest["assets"][asset_key]["filename"] = filename
                    with patch.object(
                        sprites, "load_sprite_manifest", return_value=manifest
                    ):
                        with self.assertRaisesRegex(ValueError, field):
                            sprites.scene_for_reading("scriptorium")
            manifest = sprites.load_sprite_manifest()
            del manifest["assets"][manifest["reading_scenes"]["scriptorium"][field]]
            with patch.object(sprites, "load_sprite_manifest", return_value=manifest):
                with self.assertRaises(KeyError):
                    sprites.scene_for_reading("scriptorium")

    def test_urls_and_path_boundaries(self):
        urls = sprites.sprite_data_urls()
        self.assertEqual(set(urls), set(build.ASSET_KEYS))
        for key, url in urls.items():
            self.assertEqual(
                b64decode(url.split(",", 1)[1]),
                (sprites.SPRITES_DIR / f"{key}.png").read_bytes(),
            )
        urls.clear()
        self.assertEqual(len(sprites.sprite_data_urls()), len(build.ASSET_KEYS))
        for name in (
            "../arena-bg.png",
            "sub/arena-bg.png",
            "sub\\arena-bg.png",
            "",
            "bad\0.png",
            "sprites.json",
            "missing.png",
        ):
            self.assertIsNone(sprites.resolve_sprite_file(name))


@unittest.skipUnless(sys.platform == "darwin", "Native packer requires CoreGraphics")
class BuilderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.packer = Path(cls.temp.name) / "packer"
        subprocess.run(
            [
                "swiftc",
                "-O",
                str(Path(build.__file__).with_name("sprite_packer.swift")),
                "-o",
                str(cls.packer),
            ],
            check=True,
            capture_output=True,
            timeout=240,
        )
        pixels = bytearray([255, 0, 255, 255] * 512 * 288)
        for frame in range(4):
            for y in range(90, 150):
                for x in range(16 + frame * 125, 56 + frame * 125):
                    i = (y * 512 + x) * 4
                    pixels[i : i + 4] = bytes((20, 140, 200, 255))
        cls.fixture = rgba_png(512, 288, pixels)

    def run_native(self, command, **kwargs):
        if command[0] == "swiftc":
            shutil.copy2(self.packer, command[-1])
            return subprocess.CompletedProcess(command, 0)
        return subprocess.run(command, **kwargs)

    def test_preservation_only_force_and_resume_without_model_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "sprites"
            shutil.copytree(sprites.SPRITES_DIR, output)
            calls = []

            def media(*args, **kwargs):
                calls.append(kwargs)
                return {
                    "model": "gemini-nano-banana-3",
                    "images": [{"mime_type": "image/png", "data": self.fixture}],
                }

            def forbidden(*args, **kwargs):
                self.fail("Verified assets must not spend a model call")

            original = {p.name: p.read_bytes() for p in output.glob("*.png")}
            with patch.object(build, "ROOT", root), patch.object(
                build, "SPRITES_DIR", output
            ):
                work = build.build(media_call=forbidden, run=self.run_native)
                self.assertEqual(
                    original, {p.name: p.read_bytes() for p in output.glob("*.png")}
                )
                build.build(resume=work, media_call=forbidden, run=self.run_native)
                build.build(only="scene-audit", media_call=media, run=self.run_native)
                self.assertEqual(len(calls), 1)
                for name, data in original.items():
                    if name != "scene-audit.png":
                        self.assertEqual((output / name).read_bytes(), data)
                build.build(force=True, media_call=media, run=self.run_native)
                self.assertEqual(len(calls), 1 + len(build.ASSET_KEYS))
                self.assertTrue(all(c["model"] == build.MODEL for c in calls))

    def test_corrupt_asset_blocks_before_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "sprites"
            shutil.copytree(sprites.SPRITES_DIR, output)
            (output / "boss-golem.png").write_bytes(b"corrupt")
            with patch.object(build, "ROOT", root), patch.object(
                build, "SPRITES_DIR", output
            ):
                with self.assertRaisesRegex(ValueError, "unverified"):
                    build.build(
                        media_call=lambda *a, **k: self.fail(
                            "Must fail before model call"
                        ),
                        run=self.run_native,
                    )

    def test_native_verifier_rejects_empty_or_bad_dimensions(self):
        for width, height in ((256, 64), (128, 64)):
            path = Path(self.temp.name) / "bad.png"
            path.write_bytes(rgba_png(width, height, bytes(width * height * 4)))
            result = subprocess.run(
                [str(self.packer), "verify-fighter", str(path)], capture_output=True
            )
            self.assertNotEqual(result.returncode, 0)

    def test_failed_generation_keeps_published_assets_and_resumes_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "sprites"
            shutil.copytree(sprites.SPRITES_DIR, output)
            original = {p.name: p.read_bytes() for p in output.iterdir()}
            calls = []

            def invalid(*args, **kwargs):
                calls.append(kwargs)
                return {
                    "model": "gemini-nano-banana-3",
                    "images": [{"mime_type": "image/png", "data": b"invalid png"}],
                }

            with patch.object(build, "ROOT", root), patch.object(
                build, "SPRITES_DIR", output
            ):
                with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
                    build.build(
                        only="scene-audit", media_call=invalid, run=self.run_native
                    )
                self.assertEqual(len(calls), 3)
                self.assertEqual(
                    original, {p.name: p.read_bytes() for p in output.iterdir()}
                )
                evidence = next((root / ".dev/glass-sprites").iterdir())
                with self.assertRaisesRegex(RuntimeError, "after 3 attempts"):
                    build.build(
                        resume=evidence,
                        only="scene-audit",
                        media_call=lambda *a, **k: self.fail(
                            "No new generation budget on resume"
                        ),
                        run=self.run_native,
                    )
                self.assertEqual(len(calls), 3)

    def test_missing_manifest_metadata_is_not_silently_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "sprites"
            output.mkdir()
            shutil.copy2(sprites.SPRITES_DIR / "arena-bg.png", output / "arena-bg.png")
            with patch.object(build, "ROOT", root), patch.object(
                build, "SPRITES_DIR", output
            ):
                with self.assertRaisesRegex(ValueError, "unverified"):
                    build.build(
                        media_call=lambda *a, **k: self.fail(
                            "No paid repair of unverified assets"
                        ),
                        run=self.run_native,
                    )


if __name__ == "__main__":
    unittest.main()

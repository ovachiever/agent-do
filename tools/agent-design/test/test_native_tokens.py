"""Native color/compiler, target discovery, and safe prototype promotion contracts."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from design_browser import DesignError
from design_init import (
    _plan_losing_proto_cleanup,
    build_design_md_content,
    detect_project_targets,
    load_catalog,
    run_init,
)
from design_spec import (
    compile_tokens_rn,
    compile_tokens_swiftui,
    dimension_to_points,
    duration_to_milliseconds,
    duration_to_seconds,
    load_design_md,
    oklch_to_display_p3,
    parse_design_md,
    resolve_color_targets,
)


def rn_export(source: str, name: str):
    match = re.search(rf"export const {name} = (.*?) as const;", source, re.S)
    if not match:
        raise AssertionError(f"Missing export {name}")
    return json.loads(match.group(1))


def catalog_specs():
    catalog = load_catalog()
    return [
        parse_design_md(
            build_design_md_content(
                project_name="Native test",
                project_summary="Native token verification",
                archetype=arch,
                macrostructure=catalog["macrostructures"][0],
            )
        )
        for arch in catalog["archetypes"]
    ]


def init(root: Path, **kwargs):
    output = io.StringIO()
    with patch.dict(
        os.environ, {"AGENT_DO_DESIGN_HISTORY": str(root / "history.json")}
    ):
        with contextlib.redirect_stdout(output):
            code = run_init(argparse.Namespace(dir=root, json=True, **kwargs))
    if code != 0:
        raise AssertionError(output.getvalue())
    return json.loads(output.getvalue())


class ColorTests(unittest.TestCase):
    def assert_channels(self, actual, expected, tolerance=2e-7):
        for left, right in zip(actual, expected, strict=True):
            self.assertAlmostEqual(left, right, delta=tolerance)

    def test_achromatic_black_white_gray_and_dark_surface(self):
        for lightness in (0.0, 0.12, 0.5, 1.0):
            linear = lightness**3
            encoded = (
                12.92 * linear
                if linear <= 0.0031308
                else 1.055 * linear ** (1 / 2.4) - 0.055
            )
            for hue in (0, 70, 260):
                self.assert_channels(
                    oklch_to_display_p3(lightness, 0, hue), (encoded,) * 3
                )
        self.assertEqual(resolve_color_targets("oklch(50% 0 0)")["hex"], "#636363")

    def test_css_color4_primary_reference_vectors(self):
        # CSS Color 4 D65 reference conversions; destination P3 coordinates of sRGB primaries.
        vectors = [
            (
                (0.62795536, 0.25768331, 29.23388519),
                (0.91748756, 0.20028681, 0.13856059),
            ),
            (
                (0.86643961, 0.29482724, 142.49533889),
                (0.45840159, 0.98526458, 0.29829471),
            ),
        ]
        for oklch, expected in vectors:
            self.assert_channels(oklch_to_display_p3(*oklch), expected, 1e-6)
        self.assert_channels(
            resolve_color_targets("#ff0000")["display_p3"], (*vectors[0][1], 1), 1e-7
        )

    def test_wide_gamut_survives_srgb_clipping(self):
        value = resolve_color_targets("oklch(70% 0.25 145)")
        self.assertEqual(value["srgb"][0], 0.0)
        self.assertGreater(value["display_p3"][0], 0.1)
        clipped = resolve_color_targets(value["hex"])
        self.assertGreater(abs(value["display_p3"][0] - clipped["display_p3"][0]), 0.05)
        for chroma in (0.1, 0.4, 2):
            self.assertTrue(
                all(0 <= v <= 1 for v in oklch_to_display_p3(0.6, chroma, 300))
            )
        self.assert_channels(
            resolve_color_targets("oklch(0.5 0.0000001 145)")["display_p3"][:3],
            oklch_to_display_p3(0.5, 0.0000001, 145),
            1e-12,
        )

    def test_hex_rgb_alpha_and_transparent(self):
        for literal in ("#1234", "#11223344", "rgba(17, 34, 51, 0.26666666666666666)"):
            value = resolve_color_targets(literal)
            self.assert_channels(
                value["srgb"], (17 / 255, 34 / 255, 51 / 255, 68 / 255)
            )
            self.assertTrue(value["hex"].startswith("rgba(17, 34, 51, "))
            self.assertAlmostEqual(value["display_p3"][3], 68 / 255)
        value = resolve_color_targets("rgb(100% 0% 0% / 25%)")
        self.assertEqual(value["hex"], "rgba(255, 0, 0, 0.25)")
        self.assertEqual(resolve_color_targets("oklch(50% 0 0 / 0)")["srgb"][3], 0)
        self.assertEqual(resolve_color_targets("#abc")["hex"], "#AABBCC")

    def test_invalid_colors_and_unresolved_references_fail(self):
        for value in ("{colors.missing}", "bad", "#nope", "rgb(NaN 0 0)"):
            with self.assertRaises(ValueError):
                resolve_color_targets(value)
        with self.assertRaises(ValueError):
            oklch_to_display_p3(0.5, -0.2, 10)


class CompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = catalog_specs()

    def test_dimension_duration_and_relative_type_units(self):
        for value, expected in (
            ("1.5rem", 24),
            ("12px", 12),
            (3, 3),
            ("0", 0),
            ("-.1em", -2),
        ):
            self.assertEqual(dimension_to_points(value, em_size=20), expected)
        self.assertEqual(dimension_to_points("clamp(2rem, 4vw, 5rem)"), 32)
        self.assertEqual(duration_to_milliseconds("0.2s"), 200)
        self.assertEqual(duration_to_seconds("160ms"), 0.16)
        for invalid in ("auto", "20%", "1vw", "calc(1rem + 2px)", True, math.inf):
            with self.assertRaises(DesignError):
                dimension_to_points(invalid)
        for invalid in ("quick", "-1ms", math.inf):
            with self.assertRaises(DesignError):
                duration_to_seconds(invalid)

    def test_dtcg_and_native_typography(self):
        spec = {
            "primitives": {"red": {"$value": "#f008"}},
            "colors": {"accent": "{primitives.red}"},
            "spacing": {"md": "1.25rem", "gap": "{spacing.md}"},
            "rounded": {"card": "4px"},
            "typography": {
                "body": {
                    "fontFamily": "'Example Sans', sans-serif",
                    "fontSize": "1.25rem",
                    "lineHeight": 1.5,
                    "letterSpacing": "-.025em",
                    "fontWeight": 600,
                }
            },
            "motion": {
                "state": {
                    "duration": "0.15s",
                    "delay": "20ms",
                    "timingFunction": "linear",
                }
            },
        }
        rn = compile_tokens_rn(spec)
        self.assertEqual(rn_export(rn, "spacing"), {"gap": 20, "md": 20})
        self.assertEqual(
            rn_export(rn, "typography")["body"],
            {
                "fontFamily": "Example Sans",
                "fontSize": 20,
                "lineHeight": 30,
                "letterSpacing": -0.5,
                "fontWeight": "600",
            },
        )
        self.assertEqual(
            rn_export(rn, "motion")["state"],
            {"durationMs": 150, "delayMs": 20, "easing": "linear"},
        )
        swift = compile_tokens_swiftui(spec)
        self.assertIn('Font.custom("Example Sans", size: 20).weight(.semibold)', swift)
        self.assertIn("`bodyLineSpacing`: CGFloat = 10", swift)
        self.assertIn("`stateDuration`: Double = 0.15", swift)
        with self.assertRaises(DesignError):
            compile_tokens_rn({"colors": {"accent": "{colors.nope}"}})

    def test_all_catalog_deals_are_deterministic_numeric_and_complete(self):
        for spec in self.specs:
            with self.subTest(archetype=spec["craft"]["archetype"]):
                rn, swift = compile_tokens_rn(spec), compile_tokens_swiftui(spec)
                self.assertEqual(rn, compile_tokens_rn(spec))
                self.assertEqual(swift, compile_tokens_swiftui(spec))
                self.assertIn("export type DesignTokens = typeof tokens;", rn)
                for group in ("spacing", "radii"):
                    self.assertTrue(
                        all(
                            isinstance(v, (int, float))
                            for v in rn_export(rn, group).values()
                        )
                    )
                self.assertTrue(
                    all(
                        v.startswith(("#", "rgba("))
                        for v in rn_export(rn, "colors").values()
                    )
                )
                self.assertIn("Color(.displayP3", swift)
                self.assertNotIn("clamp(", rn)
                self.assertNotIn("clamp(", swift)

    def test_proto_themes_preserve_each_candidate(self):
        protos = self.specs[:3]
        rn = compile_tokens_rn(protos[0], proto_tokens=protos)
        themes = rn_export(rn, "protoThemes")
        self.assertEqual(set(themes), {"1", "2", "3"})
        for index, spec in enumerate(protos, 1):
            self.assertEqual(
                themes[str(index)]["colors"],
                rn_export(compile_tokens_rn(spec), "colors"),
            )
        swift = compile_tokens_swiftui(protos[0], proto_tokens=protos)
        for index in range(1, 4):
            self.assertIn(f"public enum Proto{index}", swift)
        self.assertNotIn("ProtoThemes", compile_tokens_swiftui(protos[0]))

    @unittest.skipUnless(
        shutil.which("node"), "Node.js required for TypeScript execution"
    )
    def test_typescript_exports_execute_without_packages(self):
        version = subprocess.check_output(["node", "--version"], text=True)
        if int(version.lstrip("v").split(".")[0]) < 23:
            self.skipTest("Node 23+ native TypeScript support required")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tokens.ts").write_text(
                compile_tokens_rn(self.specs[0], proto_tokens=self.specs[:3])
            )
            result = subprocess.run(
                [
                    "node",
                    "--input-type=module",
                    "-e",
                    "import {tokens, protoThemes} from './tokens.ts'; "
                    "console.log(JSON.stringify({spacing: tokens.spacing, themes: Object.keys(protoThemes)}))",
                ],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["themes"], ["1", "2", "3"])
            self.assertEqual(payload["spacing"]["md"], 16)

    def test_swift_identifier_keywords_collisions_and_escaping(self):
        swift = compile_tokens_swiftui(
            {"colors": {"class": "#fff", "on-surface": "#000", "2xl": "#abc"}}
        )
        for name in ("class", "onSurface", "token2xl"):
            self.assertIn(f"`{name}`", swift)
        with self.assertRaisesRegex(DesignError, "collision"):
            compile_tokens_swiftui({"spacing": {"a-b": "1px", "a_b": "2px"}})

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("xcrun"),
        "macOS SwiftUI toolchain required",
    )
    def test_swiftui_generated_files_typecheck_with_real_sdk(self):
        probe = subprocess.run(
            ["xcrun", "--find", "swiftc"], capture_output=True, text=True
        )
        if probe.returncode:
            self.skipTest("xcrun swiftc unavailable: " + probe.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = []
            specs = self.specs + [
                {
                    "colors": {"class": "#fff", "2xl": "#abc"},
                    "typography": {"body": {"fontFamily": 'Quote"\\(literal)\b東京'}},
                }
            ]
            for index, spec in enumerate(specs):
                source = compile_tokens_swiftui(
                    spec, proto_tokens=self.specs[:3] if index == 0 else None
                )
                path = root / f"DesignTokens{index}.swift"
                path.write_text(
                    source.replace(
                        "public enum DesignTokens {",
                        f"public enum DesignTokens{index} {{",
                    )
                )
                sources.append(str(path))
            result = subprocess.run(
                ["xcrun", "swiftc", "-typecheck", *sources],
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class TopologyTests(unittest.TestCase):
    def test_web_rn_swiftui_and_hybrid_targets(self):
        cases = [
            ({}, ["web"]),
            ({"package.json": '{"dependencies":{"next":"1"}}'}, ["web"]),
            ({"package.json": '{"dependencies":{"expo":"1","react":"1"}}'}, ["rn"]),
            ({"package.json": '{"peerDependencies":{"react-native":"1"}}'}, ["rn"]),
            ({"app.json": "{}"}, ["rn"]),
            ({"app.config.ts": "export default {}"}, ["rn"]),
            ({"Package.swift": "// package"}, ["swiftui"]),
            ({"Sources/App.swift": "import SwiftUI"}, ["swiftui"]),
            ({"Example.xcodeproj/project.pbxproj": ""}, ["swiftui"]),
            ({"Example.xcworkspace/contents.xcworkspacedata": ""}, ["swiftui"]),
            ({"app.json": "{}", "src/style.css": ""}, ["web", "rn"]),
            ({"app.json": "{}", "Package.swift": ""}, ["web", "rn", "swiftui"]),
            (
                {
                    "package.json": '{"workspaces":["apps/*"]}',
                    "apps/mobile/app.json": "{}",
                    "apps/web/index.html": "",
                },
                ["web", "rn"],
            ),
        ]
        for files, expected in cases:
            with self.subTest(files=files), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name, content in files.items():
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content)
                self.assertEqual(detect_project_targets(root), expected)

    def test_generated_vendor_and_external_symlink_sources_are_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            for name in ("node_modules/expo", ".design", "Pods", ".build", "build"):
                directory = root / name
                directory.mkdir(parents=True)
                (directory / "Package.swift").write_text("")
                (directory / "tokens.css").write_text("")
            (root / "app.json").write_text("{}")
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "index.html").write_text("")
            (root / "linked").symlink_to(outside)
            self.assertEqual(detect_project_targets(root), ["rn"])


class InitTests(unittest.TestCase):
    def assert_files(self, root, result, names):
        actual = {
            Path(p).relative_to(root).as_posix() for p in result["compiled_files"]
        }
        self.assertEqual(actual, names)
        self.assertTrue(all(Path(p).is_file() for p in result["compiled_files"]))

    def test_explicit_targets_and_compile_existing(self):
        targets = {
            "web": {".design/tokens.css"},
            "rn": {".design/tokens.css", ".design/tokens.ts"},
            "swiftui": {".design/DesignTokens.swift"},
            "all": {
                ".design/tokens.css",
                ".design/tokens.ts",
                ".design/DesignTokens.swift",
            },
        }
        for target, expected in targets.items():
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                result = init(root, target=target)
                self.assert_files(root, result, expected)
                before = {p: Path(p).read_bytes() for p in result["compiled_files"]}
                repeated = init(root, target=target)
                self.assertEqual(repeated["mode"], "compile-existing")
                self.assert_files(root, repeated, expected)
                self.assertEqual(
                    before,
                    {p: Path(p).read_bytes() for p in repeated["compiled_files"]},
                )
                if target == "swiftui":
                    self.assertIsNone(result["tokens_css"])
                    self.assertFalse((root / ".design/tokens.css").exists())

    def test_auto_native_targets_and_invalid_target(self):
        for signal, expected in (("app.json", ["rn"]), ("Package.swift", ["swiftui"])):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / signal).write_text("{}")
                self.assertEqual(init(root)["targets"], expected)
                self.assertEqual(init(root)["targets"], expected)
                with self.assertRaises(DesignError):
                    init(root, target="android")

    def test_explore_recompile_branch_and_lock_promote_native_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = init(root, target="all", explore=3)
            self.assertEqual(result["count"], 3)
            expected = {
                ".design/tokens.css",
                ".design/tokens.ts",
                ".design/DesignTokens.swift",
            }
            self.assert_files(
                root,
                result,
                expected | {f".design/protos/proto-{k}.tokens.css" for k in (1, 2, 3)},
            )
            native = root / ".design/tokens.ts"
            before = native.read_bytes()
            init(root, target="all")
            self.assertEqual(before, native.read_bytes())
            branch = init(root, target="all", branch=2)
            self.assertEqual(branch["round"], 2)
            themes = rn_export(native.read_text(), "protoThemes")
            winner = themes["1"]
            for name in ("app", "app/(protos)", "src/app", "src/app/(protos)"):
                for index in (1, 2, 3, 9):
                    path = root / name / f"proto-{index}.tsx"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("export default () => null")
                (root / name / "profile.tsx").write_text("keep")
            for name in ("Protos", "Sources/Protos"):
                for index in (1, 2, 3, 9):
                    path = root / name / f"Proto{index}View.swift"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("import SwiftUI")
                (root / name / "SharedView.swift").write_text("keep")
                (root / name / "Proto2ViewModel.swift").write_text("keep")
            locked = init(root, target="all", lock=1)
            self.assert_files(root, locked, expected)
            for group, values in winner.items():
                self.assertEqual(rn_export(native.read_text(), group), values)
            self.assertEqual(
                (root / ".design/DesignTokens.swift").read_text(),
                compile_tokens_swiftui(load_design_md(root / "DESIGN.md")),
            )
            self.assertNotIn("protoThemes", native.read_text())
            self.assertFalse((root / ".design/protos").exists())
            for name in ("app", "app/(protos)", "src/app", "src/app/(protos)"):
                self.assertTrue((root / name / "proto-1.tsx").exists())
                self.assertTrue((root / name / "profile.tsx").exists())
                for index in (2, 3, 9):
                    self.assertFalse((root / name / f"proto-{index}.tsx").exists())
            for name in ("Protos", "Sources/Protos"):
                for keep in (
                    "Proto1View.swift",
                    "SharedView.swift",
                    "Proto2ViewModel.swift",
                ):
                    self.assertTrue((root / name / keep).exists())
                for index in (2, 3, 9):
                    self.assertFalse((root / name / f"Proto{index}View.swift").exists())

    def test_swift_only_exploration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = init(root, target="swiftui", explore=3)
            self.assert_files(root, result, {".design/DesignTokens.swift"})
            self.assertFalse(list(root.rglob("*.css")))
            self.assertNotIn(".css", result["instructions"][0])
            for proto in result["prototypes"]:
                self.assertIsNone(proto["tokens_css"])
                self.assertIn("swiftui", proto["native_themes"])
            init(root, target="swiftui", branch=1)
            init(root, target="swiftui", lock=1)

    def test_native_cleanup_refuses_symlink_and_preserves_state(self):
        for route in (
            "Protos/Proto2View.swift",
            "Sources/Protos/Proto2View.swift",
            "app/(protos)/proto-2.tsx",
        ):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "app"
                root.mkdir()
                outside = Path(tmp) / "precious.swift"
                outside.write_text("keep")
                init(root, target="all", explore=3)
                before = (root / "DESIGN.md").read_bytes()
                path = root / route
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(outside)
                with self.assertRaisesRegex(DesignError, "symlink"):
                    init(root, target="all", lock=1)
                self.assertEqual(outside.read_text(), "keep")
                self.assertEqual(before, (root / "DESIGN.md").read_bytes())
                self.assertTrue((root / ".design/protos").exists())

    def test_swift_parent_symlink_is_not_followed_for_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, outside = Path(tmp) / "app", Path(tmp) / "outside"
            root.mkdir()
            outside.mkdir()
            (outside / "Proto2View.swift").write_text("keep")
            (root / "Protos").symlink_to(outside)
            with self.assertRaisesRegex(DesignError, "symlink"):
                _plan_losing_proto_cleanup(root, 1, {1, 2})
            self.assertTrue((outside / "Proto2View.swift").exists())


if __name__ == "__main__":
    unittest.main()

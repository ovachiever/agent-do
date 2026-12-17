#!/usr/bin/env python3
"""Executed offline native audit checks. No Simulator, desktop app or model calls."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import design_mobile_audit as audit  # noqa: E402


def png(width, height, pixel, color_type=6, filter_type=None):
    """Independent forward PNG filter encoder for real compressed fixtures."""

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    channels = 4 if color_type == 6 else 3
    previous = bytes(width * channels)
    stream = bytearray()
    for y in range(height):
        raw = bytes(c for x in range(width) for c in pixel(x, y)[:channels])
        f = y % 5 if filter_type is None else filter_type
        stream.append(f)
        for i, value in enumerate(raw):
            left, up, corner = (
                raw[i - channels] if i >= channels else 0,
                previous[i],
                previous[i - channels] if i >= channels else 0,
            )
            predictors = [0, left, up, (left + up) // 2]
            p = left + up - corner
            predictors.append(
                min((left, up, corner), key=lambda candidate: abs(p - candidate))
            )
            stream.append((value - predictors[f]) & 255)
        previous = raw
    compressed = zlib.compress(stream)
    middle = len(compressed) // 2
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
        + chunk(b"IDAT", compressed[:middle])
        + chunk(b"IDAT", compressed[middle:])
        + chunk(b"IEND", b"")
    )


def element(
    identity="a",
    role="AXStaticText",
    label="Account",
    x=20,
    y=100,
    w=100,
    h=24,
    **extra,
):
    return {
        "id": identity,
        "role": role,
        "label": label,
        "frame": {"x": x, "y": y, "width": w, "height": h},
        "source_file": "Account.swift",
        "source_line": 12,
        "component_name": "AccountView",
        **extra,
    }


def hierarchy(*elements, width=390, height=844):
    return {
        "content_bounds": {"width": width, "height": height},
        "elements": list(elements),
    }


def rules(report, name):
    return [f for f in report["findings"] if f["rule"] == name]


class NativePhysicsTests(unittest.TestCase):
    def test_target_severity_boundaries_and_macos(self):
        for size, platform, severity in [
            (24, "ios", "P0"),
            (32, "ios", "P1"),
            (43.9, "ios", "P1"),
            (44, "ios", None),
            (23.9, "macos", "P1"),
            (24, "macos", None),
        ]:
            with self.subTest(size=size, platform=platform):
                report = audit.evaluate_native_physics(
                    hierarchy(element(role="AXButton", w=size, h=size)),
                    platform=platform,
                )
                self.assertEqual(
                    [f["severity"] for f in rules(report, "touch-target-too-small")],
                    [severity] if severity else [],
                )

    def test_all_interactive_roles_and_explicit_interactivity(self):
        for role in audit.INTERACTIVE_ROLES:
            self.assertTrue(
                rules(
                    audit.evaluate_native_physics(hierarchy(element(role=role, w=20))),
                    "touch-target-too-small",
                )
            )
        self.assertTrue(
            rules(
                audit.evaluate_native_physics(
                    hierarchy(element(role="Custom", interactive=True, w=20))
                ),
                "touch-target-too-small",
            )
        )

    def test_crowding_positive_gap_only(self):
        for gap, expected in [(0, 0), (4, 1), (7.9, 1), (8, 0), (-1, 0)]:
            with self.subTest(gap=gap):
                h = hierarchy(
                    element(role="AXButton", w=44, h=44),
                    element("b", role="AXButton", x=64 + gap, w=44, h=44),
                )
                self.assertEqual(
                    len(
                        rules(audit.evaluate_native_physics(h), "touch-target-crowding")
                    ),
                    expected,
                )
                self.assertFalse(
                    rules(
                        audit.evaluate_native_physics(h, platform="macos"),
                        "touch-target-crowding",
                    )
                )

    def test_safe_area_thresholds(self):
        for y, count in [(58, 1), (59, 0)]:
            self.assertEqual(
                len(
                    rules(
                        audit.evaluate_native_physics(hierarchy(element(y=y))),
                        "safe-area-top-collision",
                    )
                ),
                count,
            )
        self.assertTrue(
            rules(
                audit.evaluate_native_physics(hierarchy(element(y=19), height=667)),
                "safe-area-top-collision",
            )
        )
        self.assertTrue(
            rules(
                audit.evaluate_native_physics(
                    hierarchy(element(y=19), width=1024, height=1366),
                    device_name="iPad",
                ),
                "safe-area-top-collision",
            )
        )
        self.assertFalse(
            rules(
                audit.evaluate_native_physics(
                    hierarchy(element(y=20), width=1024, height=1366),
                    device_name="iPad",
                ),
                "safe-area-top-collision",
            )
        )
        for y, count in [(786, 0), (787, 1)]:
            self.assertEqual(
                len(
                    rules(
                        audit.evaluate_native_physics(hierarchy(element(y=y))),
                        "safe-area-bottom-collision",
                    )
                ),
                count,
            )
        self.assertFalse(
            rules(
                audit.evaluate_native_physics(
                    hierarchy(element(y=0)), platform="macos"
                ),
                "safe-area-top-collision",
            )
        )

    def test_truncation_severity_and_value(self):
        for role, severity in [
            ("AXButton", "P0"),
            ("AXHeading", "P0"),
            ("AXStaticText", "P1"),
        ]:
            for ending in ("…", "..."):
                report = audit.evaluate_native_physics(
                    hierarchy(
                        element(role=role, label="", value="A long name" + ending)
                    )
                )
                self.assertEqual(
                    rules(report, "truncated-native-text")[0]["severity"], severity
                )

    def test_parent_clipping_and_background_exclusion(self):
        parent = element(
            "container", role="AXGroup", label="", x=10, y=10, w=100, h=200
        )
        child = element(x=20, w=110, parent_id="container")
        report = audit.evaluate_native_physics(hierarchy(parent, child))
        self.assertEqual(len(rules(report, "truncated-native-text")), 1)
        self.assertFalse(rules(report, "sibling-element-overlap"))
        self.assertFalse(rules(report, "safe-area-top-collision"))

    def test_overlap_threshold_and_distinct_siblings(self):
        for x, count in [(105, 1), (106, 0), (20, 1)]:
            report = audit.evaluate_native_physics(
                hierarchy(element(), element("b", x=x))
            )
            self.assertEqual(len(rules(report, "sibling-element-overlap")), count)
        self.assertFalse(
            rules(
                audit.evaluate_native_physics(
                    hierarchy(element(parent_id="one"), element("b", parent_id="two"))
                ),
                "sibling-element-overlap",
            )
        )
        self.assertFalse(
            rules(
                audit.evaluate_native_physics(hierarchy(element(), element())),
                "sibling-element-overlap",
            )
        )

    def test_horizontal_clip_tolerance(self):
        for x, w, count in [(-1, 100, 0), (-1.1, 100, 1), (300, 91, 0), (300, 92, 1)]:
            self.assertEqual(
                len(
                    rules(
                        audit.evaluate_native_physics(hierarchy(element(x=x, w=w))),
                        "offscreen-horizontal-clip",
                    )
                ),
                count,
            )

    def test_hidden_empty_and_scrolled_out_nodes(self):
        report = audit.evaluate_native_physics(
            hierarchy(
                element(hidden=True, y=0),
                element("b", visible=False),
                element("c", w=0),
                element("d", y=900),
            )
        )
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["element_index"], [])

    def test_placeholder_copy(self):
        for copy in (
            "Lorem ipsum",
            "Placeholder",
            "Label",
            "Untitled",
            "Sample text",
            "https://placehold.co/80",
        ):
            self.assertTrue(
                rules(
                    audit.evaluate_native_physics(hierarchy(element(label=copy))),
                    "placeholder-native-copy",
                )
            )
        self.assertFalse(
            rules(
                audit.evaluate_native_physics(
                    hierarchy(element(label="Labels and labelling"))
                ),
                "placeholder-native-copy",
            )
        )

    def test_raw_machine_wall_requires_three(self):
        rows = [
            element(
                str(i),
                label=f"b72b740{i}-4465-404f-8d33-030d578b5312 Product name",
                y=100 + 30 * i,
            )
            for i in range(3)
        ]
        self.assertFalse(
            rules(
                audit.evaluate_native_physics(hierarchy(*rows[:2])),
                "raw-machine-id-lead",
            )
        )
        self.assertEqual(
            len(
                rules(
                    audit.evaluate_native_physics(hierarchy(*rows)),
                    "raw-machine-id-lead",
                )
            ),
            3,
        )
        for i, row in enumerate(rows):
            row["label"] = f"SKU-0000{i} Product name"
        self.assertEqual(
            len(
                rules(
                    audit.evaluate_native_physics(hierarchy(*rows)),
                    "raw-machine-id-lead",
                )
            ),
            3,
        )

    def test_schema_provenance_and_no_input_mutation(self):
        original = hierarchy(element(role="AXButton", label="Placeholder…", w=20, y=0))
        before = deepcopy(original)
        report = audit.evaluate_native_physics(original)
        self.assertEqual(report["rule_count"], 10)
        self.assertEqual(original, before)
        for f in report["findings"]:
            self.assertTrue(
                {
                    "rule",
                    "severity",
                    "message",
                    "fix_hint",
                    "box_2d",
                    "frame",
                    "source_file",
                    "source_line",
                    "element_label",
                }
                <= f.keys()
            )
            self.assertEqual(f["source_line"], 12)

    def test_invalid_dimensions_and_platform_fail(self):
        for h in [
            hierarchy(width=0),
            hierarchy(width=float("nan")),
            hierarchy(element(w=-1)),
        ]:
            with self.assertRaises(ValueError):
                audit.evaluate_native_physics(h)
        with self.assertRaises(ValueError):
            audit.evaluate_native_physics(hierarchy(), platform="android")


class PixelContrastTests(unittest.TestCase):
    def test_filters_rgb_rgba_retina_low_and_aaa_contrast(self):
        for color_type in (2, 6):
            for filter_type in range(5):
                for ink, low in [(0, False), (190, True)]:
                    with self.subTest(
                        color_type=color_type, filter_type=filter_type, ink=ink
                    ):
                        # Text is offset in points and pixels; unrelated black pixels outside
                        # the rect must not rescue the low-contrast region.
                        def pixel(x, y):
                            value = (
                                (ink if x % 4 < 2 else 255)
                                if 20 <= x < 100 and 20 <= y < 60
                                else 0
                            )
                            return value, value, value, 255

                        data = png(120, 80, pixel, color_type, filter_type)
                        h = hierarchy(
                            element(x=10, y=10, w=40, h=20), width=60, height=40
                        )
                        report = audit.evaluate_native_physics(
                            h, png_bytes=data, platform="macos"
                        )
                        self.assertEqual(
                            bool(rules(report, "native-backdrop-contrast")), low
                        )
                        self.assertEqual(report["contrast_samples"][0]["scale"], 2)
                        if not low:
                            self.assertAlmostEqual(
                                report["contrast_samples"][0]["ratio"], 21, places=5
                            )

    def test_dark_mode_and_display_threshold(self):
        data = png(
            60, 60, lambda x, y: (100, 100, 100, 255) if x % 4 < 2 else (0, 0, 0, 255)
        )
        for height, expected in [(20, True), (28, False)]:
            report = audit.evaluate_native_physics(
                hierarchy(element(x=0, y=0, w=60, h=height), width=60, height=60),
                png_bytes=data,
                platform="macos",
            )
            self.assertEqual(bool(rules(report, "native-backdrop-contrast")), expected)

    def test_empty_and_transparent_are_unmeasured_not_passes(self):
        for pixel in [lambda x, y: (255, 255, 255, 255), lambda x, y: (0, 0, 0, 0)]:
            report = audit.evaluate_native_physics(
                hierarchy(element(x=0, y=0, w=20, h=20), width=20, height=20),
                png_bytes=png(20, 20, pixel),
                platform="macos",
            )
            self.assertEqual(report["contrast_samples"][0]["status"], "unmeasurable")
            self.assertFalse(rules(report, "native-backdrop-contrast"))

    def test_malformed_png_and_mismatched_viewport_fail(self):
        with self.assertRaises(Exception):
            audit.evaluate_native_physics(hierarchy(), png_bytes=b"bad")
        data = png(10, 10, lambda x, y: (0, 0, 0, 255))
        with self.assertRaises(ValueError):
            audit.evaluate_native_physics(hierarchy(), png_bytes=data)
        broken = bytearray(data)
        broken[30] ^= 1
        with self.assertRaises(Exception):
            audit.evaluate_native_physics(hierarchy(), png_bytes=bytes(broken))


class FusionTests(unittest.TestCase):
    def setUp(self):
        self.physics = audit.evaluate_native_physics(
            hierarchy(element(identifier="account.name")), platform="macos"
        )
        self.vision = {
            "defect_class": "typography",
            "severity": "P2",
            "visual_diagnosis": "Weak hierarchy",
            "box_2d": self.physics["element_index"][0]["box_2d"],
        }

    def test_exact_source_and_identifier_are_joined(self):
        result = audit.fuse_native_vision_and_physics([self.vision], self.physics)
        self.assertEqual(len(result), 1)
        self.assertEqual(
            (
                result[0]["source_file"],
                result[0]["source_line"],
                result[0]["component_name"],
                result[0]["identifier"],
            ),
            ("Account.swift", 12, "AccountView", "account.name"),
        )

    def test_center_containment_prefers_leaf_over_container(self):
        container = {
            **self.physics["element_index"][0],
            "role": "AXGroup",
            "box_2d": [0, 0, 1000, 1000],
            "source_line": 1,
        }
        self.physics["element_index"].insert(0, container)
        self.vision["box_2d"] = [122, 60, 140, 270]
        result = audit.fuse_native_vision_and_physics([self.vision], self.physics)
        self.assertEqual(result[0]["source_line"], 12)

    def test_dedup_severity_distinct_rules_and_input_immutability(self):
        before = deepcopy(self.physics)
        result = audit.fuse_native_vision_and_physics(
            [
                self.vision,
                {**self.vision, "severity": "P0"},
                {**self.vision, "defect_class": "alignment", "severity": "P3"},
            ],
            self.physics,
        )
        self.assertEqual([f["severity"] for f in result], ["P0", "P3"])
        self.assertEqual(len(result[0]["evidence"]), 1)
        self.assertEqual(self.physics, before)

    def test_unmatched_and_invalid_boxes_are_retained(self):
        for box in ([800, 800, 900, 900], [1, 2], [0, 0, float("nan"), 2], None):
            result = audit.fuse_native_vision_and_physics(
                [{**self.vision, "box_2d": box}], self.physics
            )
            self.assertEqual(result[0]["anchor_status"], "unmatched")
            self.assertIsNone(result[0]["source_file"])

    def test_appearances_do_not_collapse(self):
        result = audit.fuse_native_vision_and_physics(
            [
                {**self.vision, "appearance": "light"},
                {**self.vision, "appearance": "dark"},
            ],
            self.physics,
        )
        self.assertEqual(len(result), 2)

    def test_prompt_uses_native_contract(self):
        prompt = audit.build_native_vision_prompt(
            "ios", "iPhone", {"colors": {"ink": "#101010"}}
        )
        for phrase in (
            "Dynamic Island",
            "Home Indicator",
            "Light/Dark",
            "box_2d",
            "#101010",
            "iPhone",
        ):
            self.assertIn(phrase, prompt)


class FastNativeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.spec = {"colors": {"ink": "#112233", "white": "#ffffff"}}

    def scan(self, source, name="Screen.tsx", **kwargs):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        return audit.audit_native_fast_files([path], spec_tokens=self.spec, **kwargs)

    def test_rn_inline_and_stylesheet(self):
        source = """const styles = StyleSheet.create({ small: { width: 24, height: 24, backgroundColor: "#998877", fontFamily: "Inter" } });
<Pressable style={styles.small}><Text>Go</Text></Pressable>
<TouchableOpacity style={{ width: 20, height: 30 }} />
<Image source={{uri: "https://placehold.co/100"}} />"""
        report = self.scan(source)
        self.assertEqual(len(rules(report, "tiny-native-hit-target")), 2)
        self.assertEqual(len(rules(report, "unapproved-native-color")), 1)
        self.assertEqual(len(rules(report, "generic-native-font")), 1)
        self.assertEqual(len(rules(report, "placeholder-native-media")), 1)
        self.assertEqual(rules(report, "tiny-native-hit-target")[0]["source_line"], 2)

    def test_swiftui_and_rgb_constructors(self):
        source = """Text("Hello").font(.custom("Roboto", size: 18))
  .foregroundStyle(Color(red: 0.7, green: 0.7, blue: 0.7))
  .frame(width: 20, height: 20).padding(1).onTapGesture { select() }
let ui = UIColor(red: 1, green: 0, blue: 0, alpha: 1)
let ns = NSColor(red: 0, green: 1, blue: 0, alpha: 1)
let media = "https://via.placeholder.com/200"
"""
        report = self.scan(source, "Screen.swift")
        self.assertEqual(len(rules(report, "unapproved-native-color")), 3)
        self.assertEqual(len(rules(report, "generic-native-font")), 1)
        self.assertEqual(len(rules(report, "tiny-native-hit-target")), 1)
        self.assertEqual(len(rules(report, "placeholder-native-media")), 1)

    def test_comments_approved_tokens_hit_slop_and_unrelated_views(self):
        rn = """// color: "#998877", fontFamily: "Arial"
/* <Pressable style={{width:24,height:24}}/> */
<Pressable hitSlop={12} style={{width:24,height:24, color:"#112233"}}/>
<Pressable style={{width:44,height:44}}><Icon width={12} height={12}/></Pressable>
const body = "Inter";
"""
        self.assertEqual(self.scan(rn)["findings"], [])
        swift = """Image("star").frame(width: 20, height: 20)
Button("Submit") { submit() }.onTapGesture { submit() }
let ink = Color(red: 1, green: 1, blue: 1)
"""
        self.assertEqual(self.scan(swift, "Screen.swift")["findings"], [])

    def test_colors_without_spec_are_not_invented(self):
        self.spec = None
        self.assertEqual(self.scan('const x = {color: "#112233"}')["findings"], [])

    def test_style_array_order_dynamic_values_and_callback_hit_slop(self):
        report = self.scan("""const s = StyleSheet.create({big:{width:44,height:44}, small:{width:24,height:24}});
<Pressable style={[{width:24,height:24}, s.big]} />
<Pressable style={[s.big, {width:24,height:24}]} />
<Pressable style={[s.small, {width:computed,height:computed}]} />
<Pressable style={{width:24,height:24}} onPress={() => hitSlop()} />
<Pressable style={{width:24*2,height:24*2}} />
""")
        self.assertEqual(
            [f["source_line"] for f in rules(report, "tiny-native-hit-target")], [3, 5]
        )

    def test_swift_outer_frame_expands_target(self):
        report = self.scan(
            'Image("star").frame(width:20,height:20).frame(width:44,height:44).onTapGesture { select() }',
            "Screen.swift",
        )
        self.assertFalse(rules(report, "tiny-native-hit-target"))

    def test_generated_tokens_skipped(self):
        for name in (".design/tokens.ts", ".design/DesignTokens.swift"):
            report = self.scan(
                'const x = "#998877"; let y = Color(red:1, green:0, blue:0)', name
            )
            self.assertEqual(report["findings"], [])
            self.assertEqual(len(report["files_skipped"]), 1)

    def test_discover_design_md_and_resolve_token_references(self):
        (self.root / "DESIGN.md").write_text(
            '---\ncolors:\n  ink: "#112233"\n  text: "{colors.ink}"\n---\n# Native\n'
        )
        self.spec = None
        report = self.scan(
            'const style = {color: "#112233", backgroundColor:"#ff0000"}',
            "src/Screen.ts",
        )
        self.assertEqual(len(rules(report, "unapproved-native-color")), 1)
        self.assertEqual(report["design_md"], str(self.root / "DESIGN.md"))

    def test_missing_file_fails(self):
        with self.assertRaises(FileNotFoundError):
            audit.audit_native_fast_files(
                [self.root / "missing.tsx"], spec_tokens=self.spec
            )

    def test_small_changed_file_batch_under_100ms(self):
        files = []
        for i in range(10):
            path = self.root / f"Screen{i}.tsx"
            path.write_text(
                "const s = StyleSheet.create({button: {width:44,height:44}});\n<Pressable style={s.button} />\n"
                * 20
            )
            files.append(path)
        started = time.perf_counter()
        report = audit.audit_native_fast_files(files, spec_tokens=self.spec)
        elapsed = (time.perf_counter() - started) * 1000
        self.assertEqual(report["findings"], [])
        self.assertLess(elapsed, 100, f"10 changed files took {elapsed:.2f}ms")


if __name__ == "__main__":
    unittest.main(verbosity=2)

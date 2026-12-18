"""Exhaustive unit suite for `agent-do design init`, DESIGN.md specification linter, OKLCH contrast math, and 50-archetype evolutionary dealing."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOL_DIR = Path(__file__).resolve().parents[1]
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

sys.path.insert(0, str(TOOL_DIR.parent / "agent-glass"))

import design
from design_init import (
    build_design_md_content,
    load_catalog,
    load_design_history,
)
from design_spec import (
    compile_tokens_css,
    contrast_ratio,
    lint_design_md,
    lint_design_spec,
    load_design_md,
    parse_color,
    parse_design_md,
    relative_luminance,
)


def _invoke_design(argv: list[str], history_file: Path) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with patch.dict(
        os.environ, {"AGENT_DO_DESIGN_HISTORY": str(history_file)}, clear=False
    ):
        with (
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            code = design.main(argv)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class ArchetypesCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = load_catalog()
        cls.archetypes = cls.catalog["archetypes"]
        cls.macrostructures = cls.catalog["macrostructures"]

    def test_50_unique_archetypes_and_required_slugs(self) -> None:
        self.assertEqual(len(self.archetypes), 50)
        slugs = [a["slug"] for a in self.archetypes]
        names = [a["name"] for a in self.archetypes]
        triples = [a["triple"] for a in self.archetypes]
        rationales = [a["rationale"] for a in self.archetypes]

        self.assertEqual(len(set(slugs)), 50)
        self.assertEqual(len(set(names)), 50)
        self.assertEqual(len(set(triples)), 50)
        self.assertEqual(len(set(rationales)), 50)

        required_20 = {
            "almanac",
            "broadside",
            "darkroom",
            "formwork",
            "blueprint",
            "hedgerow",
            "riso",
            "werkstatt",
            "terminal",
            "vellum",
            "atelier",
            "specimen",
            "console",
            "kiln",
            "newsprint",
            "wayfind",
            "terrazzo",
            "pasteup",
            "manifesto",
            "overprint",
        }
        self.assertTrue(required_20.issubset(set(slugs)))

    def test_full_coverage_across_genres_postures_and_3_axes(self) -> None:
        expected_genres = {"editorial", "modern-minimal", "atmospheric", "playful"}
        expected_postures = {"restrained", "committed", "full-palette", "drenched"}
        expected_papers = {"light", "mid", "dark"}
        expected_displays = {
            "grotesk-tight",
            "neo-grotesk",
            "humanist-sans",
            "condensed-industrial",
            "geometric-sharp",
            "editorial-serif",
            "oldstyle-book",
            "scotch-high-contrast",
            "slab-mechanical",
            "monospace-technical",
            "incised-display",
            "expressive-variable",
            "heavy-poster",
        }
        expected_accents = {
            "warm-vermilion",
            "warm-amber",
            "cool-cobalt",
            "cool-cyan",
            "chromatic-magenta",
            "forest-emerald",
            "acid-chartreuse",
            "monochrome-ink",
            "terracotta-earth",
            "ultraviolet-tech",
        }

        self.assertEqual({a["genre"] for a in self.archetypes}, expected_genres)
        self.assertEqual({a["posture"] for a in self.archetypes}, expected_postures)
        self.assertEqual({a["paper_band"] for a in self.archetypes}, expected_papers)
        self.assertEqual(
            {a["display_class"] for a in self.archetypes}, expected_displays
        )
        self.assertEqual({a["accent_band"] for a in self.archetypes}, expected_accents)

    def test_all_50_archetypes_pass_wcag_aa_under_exact_oklch_math(self) -> None:
        required_color_keys = {
            "surface",
            "surface-low",
            "surface-sheet",
            "on-surface",
            "muted",
            "rule",
            "rule-strong",
            "primary",
            "on-primary",
            "status-ok",
            "status-warn",
            "status-danger",
        }
        banned_fonts = {
            "inter",
            "roboto",
            "arial",
            "space grotesk",
            "plus jakarta sans",
            "outfit",
        }
        aaa_count = 0

        for arch in self.archetypes:
            slug = arch["slug"]
            with self.subTest(archetype=slug):
                colors = arch["colors"]
                self.assertTrue(required_color_keys.issubset(colors.keys()))
                for c_key, c_expr in colors.items():
                    self.assertTrue(
                        c_expr.startswith("oklch("), f"{slug}.{c_key} must be OKLCH"
                    )
                    parse_color(c_expr)

                cr_surface = contrast_ratio(colors["on-surface"], colors["surface"])
                cr_sheet = contrast_ratio(colors["on-surface"], colors["surface-sheet"])
                cr_low = contrast_ratio(colors["on-surface"], colors["surface-low"])
                cr_muted = contrast_ratio(colors["muted"], colors["surface"])
                cr_primary = contrast_ratio(colors["on-primary"], colors["primary"])

                self.assertGreaterEqual(
                    cr_surface, 4.5, f"{slug} on-surface/surface={cr_surface:.2f}"
                )
                self.assertGreaterEqual(
                    cr_sheet, 4.5, f"{slug} on-surface/surface-sheet={cr_sheet:.2f}"
                )
                self.assertGreaterEqual(
                    cr_low, 4.5, f"{slug} on-surface/surface-low={cr_low:.2f}"
                )
                self.assertGreaterEqual(
                    cr_muted, 4.5, f"{slug} muted/surface={cr_muted:.2f}"
                )
                self.assertGreaterEqual(
                    cr_primary, 4.5, f"{slug} on-primary/primary={cr_primary:.2f}"
                )

                if cr_surface >= 7.0:
                    aaa_count += 1

                typo = arch["typography"]
                for role in (
                    "headline-display",
                    "headline-section",
                    "body-md",
                    "ui-label",
                    "data-numeral",
                ):
                    self.assertIn(role, typo)
                    self.assertNotIn(typo[role]["fontFamily"].lower(), banned_fonts)
                self.assertIn("clamp(", typo["headline-display"]["fontSize"])
                self.assertIn("'tnum' 1", typo["data-numeral"]["fontFeature"])

        self.assertGreaterEqual(
            aaa_count, 40, "Most archetypes must achieve >= 7.0:1 AAA surface contrast"
        )

    def test_all_50_archetypes_render_zero_error_zero_warning_design_md(self) -> None:
        macro_by_id = {m["id"]: m for m in self.macrostructures}
        for arch in self.archetypes:
            with self.subTest(archetype=arch["slug"]):
                macro = macro_by_id[arch["preferred_macrostructures"][0]]
                md = build_design_md_content(
                    project_name="Harbor Freight Settlement",
                    project_summary="Maritime freight ledger for port operations teams processing daily manifest reconciliations.",
                    archetype=arch,
                    macrostructure=macro,
                    status="locked",
                )
                spec = parse_design_md(md)
                findings = lint_design_spec(spec)
                self.assertEqual(
                    findings,
                    [],
                    f"Unexpected lint findings for {arch['slug']}: {findings}",
                )

    def test_21_macrostructures_complete_and_non_slop(self) -> None:
        expected_ids = [
            "01-bento-grid",
            "02-long-document",
            "03-marquee-hero",
            "04-stat-led",
            "05-workbench",
            "06-conversational-faq",
            "07-manifesto",
            "08-photographic",
            "09-quote-led",
            "10-specimen",
            "11-catalogue",
            "12-letter",
            "13-index-first",
            "14-narrative-workflow",
            "15-split-studio",
            "16-feature-stack",
            "17-type-specimen",
            "18-portfolio-grid",
            "19-map-diagram",
            "20-ecosystem-index",
            "21-component-playground",
        ]
        self.assertEqual([m["id"] for m in self.macrostructures], expected_ids)
        for macro in self.macrostructures:
            self.assertGreaterEqual(len(macro["section_sequence"]), 4)
            self.assertIn("id", macro["nav_archetype"])
            self.assertIn("id", macro["footer_archetype"])
            self.assertTrue(macro["anti_collapse_law"])


class ColorMathTests(unittest.TestCase):
    def test_hex_rgb_hsl_oklab_oklch_and_color_mix(self) -> None:
        self.assertAlmostEqual(contrast_ratio("#000", "#ffffff"), 21.0, places=2)
        self.assertAlmostEqual(contrast_ratio("#000000ff", "#ffffffff"), 21.0, places=2)
        self.assertAlmostEqual(
            contrast_ratio("oklch(0% 0 0)", "oklch(100% 0 0)"), 21.0, places=2
        )
        self.assertAlmostEqual(
            contrast_ratio("oklab(0 0 0)", "oklab(1 0 0)"), 21.0, places=2
        )
        self.assertAlmostEqual(
            contrast_ratio("rgb(255 255 255)", "hsl(0deg 0% 0%)"), 21.0, places=2
        )

        # Known sRGB primary red #ff0000 -> relative luminance 0.2126
        red_hex = parse_color("#ff0000")
        self.assertAlmostEqual(relative_luminance(red_hex), 0.2126, places=4)
        # Round-trip #ff0000 OKLab coordinates back through oklab()
        red_oklab = parse_color(
            f"oklab({red_hex.ok_l:.6f} {red_hex.ok_a:.6f} {red_hex.ok_b:.6f})"
        )
        self.assertAlmostEqual(relative_luminance(red_oklab), 0.2126, places=3)

        # color-mix in oklch & srgb
        mixed_srgb = parse_color("color-mix(in srgb, #ffffff 50%, #000000 50%)")
        self.assertAlmostEqual(mixed_srgb.r, 0.5, places=3)
        mixed_oklch = parse_color(
            "color-mix(in oklch, oklch(90% 0.02 240) 80%, oklch(30% 0.15 240) 20%)"
        )
        self.assertAlmostEqual(mixed_oklch.ok_l, 0.78, places=2)

        # Alpha compositing reduces contrast predictably
        translucent_fg = "rgba(0, 0, 0, 0.2)"
        self.assertLess(contrast_ratio(translucent_fg, "#ffffff"), 2.0)


class DesignSpecAndCraftLinterTests(unittest.TestCase):
    def setUp(self) -> None:
        catalog = load_catalog()
        arch = next(a for a in catalog["archetypes"] if a["slug"] == "almanac")
        macro = next(m for m in catalog["macrostructures"] if m["id"] == "05-workbench")
        self.valid_md = build_design_md_content(
            project_name="Harbor Ledger",
            project_summary="Maritime freight settlement workbench for port finance teams reconciling daily manifests.",
            archetype=arch,
            macrostructure=macro,
            status="locked",
        )

    def _lint_text(self, md_text: str) -> list[dict]:
        return lint_design_spec(parse_design_md(md_text))

    def test_baseline_passes_zero_findings_and_compiles_css(self) -> None:
        spec = parse_design_md(self.valid_md)
        self.assertEqual(lint_design_spec(spec), [])
        css = compile_tokens_css(spec)
        self.assertIn(":root {", css)
        self.assertIn("--color-primary: oklch(", css)
        self.assertIn("--font-headline-display:", css)
        self.assertIn("--text-headline-display: clamp(", css)
        self.assertIn("@theme {", css)
        self.assertIn(".grid-editorial-12 {", css)
        self.assertIn(".split-70-30 {", css)
        self.assertIn(".hairline-rule {", css)
        self.assertIn(".surface-shift {", css)

    def test_rule_1_broken_ref_missing_cycle_and_max_depth(self) -> None:
        missing_md = self.valid_md.replace(
            '"{colors.primary}"', '"{colors.does_not_exist}"'
        )
        rules = {f["rule"] for f in self._lint_text(missing_md)}
        self.assertIn("broken-ref", rules)

        cycle_md = self.valid_md.replace(
            '  primary: "oklch(44% 0.185 348)"\n  on-primary: "oklch(97% 0.006 245)"',
            '  primary: "{colors.on-primary}"\n  on-primary: "{colors.primary}"',
        )
        cycle_findings = [
            f for f in self._lint_text(cycle_md) if f["rule"] == "broken-ref"
        ]
        self.assertTrue(any("Circular" in f["message"] for f in cycle_findings))

        chain_lines = (
            "\n".join(f'  c{i}: "{{colors.c{i + 1}}}"' for i in range(12))
            + '\n  c12: "#112233"'
        )
        deep_md = self.valid_md.replace("colors:\n", f"colors:\n{chain_lines}\n", 1)
        deep_findings = [
            f for f in self._lint_text(deep_md) if f["rule"] == "broken-ref"
        ]
        self.assertTrue(any("max depth 10" in f["message"] for f in deep_findings))

    def test_rule_2_missing_primary(self) -> None:
        no_prim = "\n".join(
            line
            for line in self.valid_md.splitlines()
            if not line.strip().startswith("primary:")
        )
        rules = {f["rule"] for f in self._lint_text(no_prim)}
        self.assertIn("missing-primary", rules)

    def test_rule_3_contrast_ratio(self) -> None:
        low_contrast = self.valid_md.replace(
            'on-surface: "oklch(17% 0.022 245)"',
            'on-surface: "oklch(75% 0.014 245)"',
        )
        findings = [
            f for f in self._lint_text(low_contrast) if f["rule"] == "contrast-ratio"
        ]
        self.assertGreaterEqual(len(findings), 1)

    def test_rule_4_orphaned_tokens(self) -> None:
        orphan_md = self.valid_md.replace(
            "colors:\n",
            'colors:\n  mystery-unreferenced-pink: "oklch(65% 0.2 350)"\n',
            1,
        )
        findings = [
            f for f in self._lint_text(orphan_md) if f["rule"] == "orphaned-tokens"
        ]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["path"], "colors.mystery-unreferenced-pink")

    def test_rule_5_token_summary(self) -> None:
        no_rounded = self.valid_md.replace(
            'rounded:\n  none: "0px"\n  sm: "0px"\n  md: "2px"\n  pill: "9999px"',
            "rounded: {}",
        )
        findings = [
            f for f in self._lint_text(no_rounded) if f["rule"] == "token-summary"
        ]
        self.assertTrue(any(f["path"] == "rounded" for f in findings))

    def test_interleaved_yaml_fences_and_inline_path_refs(self) -> None:
        fm_end = self.valid_md.index("\n---\n", 4)
        fm_body = self.valid_md[4:fm_end]
        markdown_rest = self.valid_md[fm_end + 5 :]
        interleaved = (
            "# Interleaved Design Spec\n\n```yaml\n"
            + fm_body
            + "\n```\n\nSee `@src/components/Button.tsx` for code connect.\n\n"
            + markdown_rest
        )
        spec = parse_design_md(interleaved)
        self.assertEqual(spec["external_refs"], ["src/components/Button.tsx"])
        self.assertEqual(lint_design_spec(spec), [])

    def test_rule_6_and_11_missing_sections_and_omitted(self) -> None:
        stripped = (
            self.valid_md.split("## Elevation & Depth")[0]
            + "## Shapes"
            + self.valid_md.split("## Shapes")[1]
        )
        self.assertIn(
            "missing-sections", {f["rule"] for f in self._lint_text(stripped)}
        )

        # Validly declaring Elevation & Depth in omitted[] clears missing-sections
        valid_omitted = stripped.replace(
            'status: "locked"\n',
            'status: "locked"\nomitted:\n  - section: "Elevation & Depth"\n    reason: "Flat chart stock uses zero z-depth layers"\n',
        )
        self.assertNotIn(
            "missing-sections", {f["rule"] for f in self._lint_text(valid_omitted)}
        )
        self.assertNotIn("omitted", {f["rule"] for f in self._lint_text(valid_omitted)})

        # Declaring omitted[] while keeping the section in Markdown triggers `omitted` error
        conflict_omitted = self.valid_md.replace(
            'status: "locked"\n',
            'status: "locked"\nomitted:\n  - section: "Shapes"\n    reason: "Claimed omitted while still present"\n',
        )
        self.assertIn("omitted", {f["rule"] for f in self._lint_text(conflict_omitted)})

    def test_rule_7_missing_typography(self) -> None:
        bad_typo = self.valid_md.replace(
            'fontFamily: "Hanken Grotesk"', 'fontFamily: ""', 1
        )
        self.assertIn(
            "missing-typography", {f["rule"] for f in self._lint_text(bad_typo)}
        )

    def test_rule_8_section_order(self) -> None:
        parts_a = self.valid_md.split("## Colors")
        colors_and_rest = parts_a[1].split("## Typography")
        typo_and_layout = colors_and_rest[1].split("## Layout")
        swapped = (
            parts_a[0]
            + "## Typography"
            + typo_and_layout[0]
            + "## Colors"
            + colors_and_rest[0]
            + "## Layout"
            + typo_and_layout[1]
        )
        self.assertIn("section-order", {f["rule"] for f in self._lint_text(swapped)})

    def test_rule_9_unknown_key_with_levenshtein_suggestion(self) -> None:
        typo_key_md = self.valid_md.replace("rounded:\n", "roudned:\n", 1)
        unknowns = [
            f for f in self._lint_text(typo_key_md) if f["rule"] == "unknown-key"
        ]
        self.assertEqual(len(unknowns), 1)
        self.assertEqual(unknowns[0].get("suggestion"), "rounded")
        self.assertIn("Did you mean 'rounded'?", unknowns[0]["message"])

        # Top-level primitives key is allowed for Glass Tier-4 Code-Connect
        with_primitives = self.valid_md.replace(
            'status: "locked"\n',
            'status: "locked"\nprimitives:\n  Button: "import { Button } from \'@/components/ui/button\'"\n',
        )
        self.assertNotIn(
            "unknown-key", {f["rule"] for f in self._lint_text(with_primitives)}
        )

    def test_rule_10_token_like_ignored(self) -> None:
        ignored_fence_md = (
            self.valid_md
            + "\n```css\n:root {\n  --color-rogue: oklch(55% 0.2 30);\n}\n```\n"
        )
        self.assertIn(
            "token-like-ignored", {f["rule"] for f in self._lint_text(ignored_fence_md)}
        )

    def test_craft_invariant_rules_cards_motion_and_copy(self) -> None:
        bad_cards = self.valid_md.replace(
            'cards_policy: "interactive-only"', 'cards_policy: "boxed-everywhere"'
        )
        self.assertIn(
            "craft-cards-policy", {f["rule"] for f in self._lint_text(bad_cards)}
        )

        waived_cards = bad_cards.replace(
            'cards_policy: "boxed-everywhere"',
            'cards_policy: "boxed-everywhere"\n  cards_waiver: "Kanban board cards represent draggable physical tickets"',
        )
        self.assertNotIn(
            "craft-cards-policy", {f["rule"] for f in self._lint_text(waived_cards)}
        )

        bad_motion = self.valid_md.replace(
            "state_ms: [150, 200]", "state_ms: [80, 420]"
        ).replace('scroll_fade_ins: "forbidden"', 'scroll_fade_ins: "allowed"')
        motion_hits = [
            f for f in self._lint_text(bad_motion) if f["rule"] == "craft-motion-budget"
        ]
        self.assertGreaterEqual(len(motion_hits), 2)

        for slop_snippet in (
            "Lorem ipsum dolor sit amet.",
            "Hero headline: [placeholder]",
            "Pricing schedule TBD.",
            "We seamlessly supercharge workflows.",
            "Not another freight tool. Just pure clarity.",
        ):
            slop_md = self.valid_md.replace(
                "## Voice & Content Strategy\n",
                f"## Voice & Content Strategy\n\n{slop_snippet}\n",
            )
            self.assertIn(
                "craft-copy-gate",
                {f["rule"] for f in self._lint_text(slop_md)},
                f"Failed to catch slop copy: {slop_snippet}",
            )


class DesignInitEvolutionaryAndCliTests(unittest.TestCase):
    def test_default_init_history_rotation_and_existing_lock_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist_file = root / "history.json"

            seen_slugs: list[str] = []
            prev_axes: tuple[str, str, str] | None = None
            for idx in range(9):
                proj_dir = root / f"proj-{idx}"
                code, out, err = _invoke_design(
                    ["init", "--dir", str(proj_dir), "--json"],
                    hist_file,
                )
                self.assertEqual(code, 0, err)
                payload = json.loads(out)
                self.assertEqual(payload["status"], "locked")
                self.assertEqual(payload["lint_errors"], 0)
                self.assertEqual(payload["lint_warnings"], 0)
                self.assertTrue((proj_dir / "DESIGN.md").is_file())
                self.assertTrue((proj_dir / ".design" / "tokens.css").is_file())

                slug = payload["archetype"]
                axes = tuple(payload["triple"].split("/"))
                # Must never repeat within window of 8 recent slugs
                self.assertNotIn(slug, seen_slugs[-8:])
                if prev_axes is not None:
                    self.assertNotEqual(axes[0], prev_axes[0])
                    self.assertNotEqual(axes[1], prev_axes[1])
                    self.assertNotEqual(axes[2], prev_axes[2])
                seen_slugs.append(slug)
                prev_axes = axes  # type: ignore[assignment]

            # Running `design init` again in proj-0 compiles tokens without clobbering locked DESIGN.md
            proj0 = root / "proj-0"
            original_archetype = load_design_md(proj0 / "DESIGN.md")["craft"][
                "archetype"
            ]
            (proj0 / ".design" / "tokens.css").unlink()
            code, out, err = _invoke_design(
                ["init", "--dir", str(proj0), "--json"], hist_file
            )
            self.assertEqual(code, 0, err)
            rerun = json.loads(out)
            self.assertEqual(rerun["mode"], "compile-existing")
            self.assertEqual(rerun["archetype"], original_archetype)
            self.assertTrue((proj0 / ".design" / "tokens.css").is_file())

    def test_explicit_archetype_and_lint_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist_file = root / "history.json"
            proj = root / "explicit-app"

            # Missing DESIGN.md -> --lint exits 1
            code, out, _ = _invoke_design(
                ["init", "--lint", "--dir", str(proj), "--json"], hist_file
            )
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["valid"])

            # Explicit --archetype darkroom
            code, out, err = _invoke_design(
                ["init", "--archetype", "darkroom", "--dir", str(proj), "--json"],
                hist_file,
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["archetype"], "darkroom")

            # Valid DESIGN.md -> --lint exits 0
            code, out, _ = _invoke_design(
                ["init", "--lint", "--dir", str(proj), "--json"], hist_file
            )
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out)["valid"])

            # Corrupt DESIGN.md with low contrast -> --lint exits 1
            md_path = proj / "DESIGN.md"
            md_path.write_text(
                md_path.read_text(encoding="utf-8").replace(
                    'on-surface: "oklch(93% 0.012 75)"',
                    'on-surface: "oklch(20% 0.012 75)"',
                ),
                encoding="utf-8",
            )
            code, out, _ = _invoke_design(
                ["init", "--lint", "--dir", str(proj), "--json"], hist_file
            )
            self.assertEqual(code, 1)
            lint_res = json.loads(out)
            self.assertGreaterEqual(lint_res["error_count"], 1)

    def test_explore_3_orthogonality_branch_narrowing_and_lock_route_cleanup(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist_file = root / "history.json"
            app_dir = root / "live-app"
            app_dir.mkdir()
            (app_dir / "package.json").write_text(
                json.dumps(
                    {
                        "name": "freight-control",
                        "description": "Port container telemetry and customs manifest workbench.",
                        "dependencies": {"next": "15.1.0", "react": "19.0.0"},
                    }
                ),
                encoding="utf-8",
            )

            # Round 1: --explore 3
            code, out, err = _invoke_design(
                ["init", "--explore", "3", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code, 0, err)
            explore_1 = json.loads(out)
            self.assertEqual(explore_1["status"], "exploring")
            protos = explore_1["prototypes"]
            self.assertEqual(len(protos), 3)

            # Mutual 3-axis orthogonality: distinct paper_band, display_class, accent_band, macrostructure
            self.assertEqual(
                {p["paper_band"] for p in protos}, {"light", "mid", "dark"}
            )
            self.assertEqual(len({p["display_class"] for p in protos}), 3)
            self.assertEqual(len({p["accent_band"] for p in protos}), 3)
            self.assertEqual(len({p["macrostructure"] for p in protos}), 3)

            # Scoped [data-proto="K"] CSS variables prevent token collision
            for idx in (1, 2, 3):
                css_file = app_dir / ".design" / "protos" / f"proto-{idx}.tokens.css"
                self.assertTrue(css_file.is_file())
                css_text = css_file.read_text(encoding="utf-8")
                self.assertIn(f'[data-proto="{idx}"] {{', css_text)
                self.assertNotIn(":root {", css_text)

            # Anti-history repetition: a second --explore 3 in another repo deals 3 completely new slugs
            app_dir_2 = root / "second-app"
            code2, out2, err2 = _invoke_design(
                ["init", "--explore", "3", "--dir", str(app_dir_2), "--json"],
                hist_file,
            )
            self.assertEqual(code2, 0, err2)
            explore_2 = json.loads(out2)
            slugs_1 = {p["archetype"] for p in protos}
            slugs_2 = {p["archetype"] for p in explore_2["prototypes"]}
            self.assertTrue(slugs_1.isdisjoint(slugs_2))
            self.assertEqual(
                {p["paper_band"] for p in explore_2["prototypes"]},
                {"light", "mid", "dark"},
            )

            # Round 2: --branch 2 preserves proto-2's winning material archetype & deals 3 structural mutations
            survivor_arch = protos[1]["archetype"]
            code_b, out_b, err_b = _invoke_design(
                ["init", "--branch", "2", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code_b, 0, err_b)
            branched = json.loads(out_b)
            self.assertEqual(branched["round"], 2)
            self.assertEqual(branched["archetype"], survivor_arch)
            b_protos = branched["prototypes"]
            self.assertEqual(len(b_protos), 3)
            self.assertEqual({p["archetype"] for p in b_protos}, {survivor_arch})
            self.assertEqual(len({p["macrostructure"] for p in b_protos}), 3)
            self.assertEqual(len({p["grid"] for p in b_protos}), 3)

            # Simulate framework prototype routes across Next.js App Router, Pages, and SvelteKit
            for k in (1, 2, 3):
                route_dir = app_dir / "app" / f"proto-{k}"
                route_dir.mkdir(parents=True)
                (route_dir / "page.tsx").write_text(
                    f"export default function Proto{k}() {{ return null; }}\n"
                )
                src_app_route = app_dir / "src" / "app" / f"proto-{k}"
                src_app_route.mkdir(parents=True)
                (src_app_route / "page.tsx").write_text(
                    "export default function P() { return null; }\n"
                )
            (app_dir / "pages").mkdir()
            (app_dir / "pages" / "proto-1.tsx").write_text(
                "export default function P1() { return null; }\n"
            )
            (app_dir / "src" / "routes" / "proto-3").mkdir(parents=True)
            (app_dir / "src" / "routes" / "proto-3" / "+page.svelte").write_text(
                "<h1>Proto 3</h1>\n"
            )

            # Lock winner: --lock 2 promotes survivor 2, cleans proto-1 & proto-3 + .design/protos/
            expected_macro = b_protos[1]["macrostructure"]
            code_l, out_l, err_l = _invoke_design(
                ["init", "--lock", "2", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code_l, 0, err_l)
            locked = json.loads(out_l)
            self.assertEqual(locked["status"], "locked")
            self.assertEqual(locked["archetype"], survivor_arch)
            self.assertEqual(locked["macrostructure"], expected_macro)
            self.assertEqual(locked["lint_errors"], 0)

            # Verify root DESIGN.md is locked & lint-clean, tokens.css uses :root
            locked_spec = load_design_md(app_dir / "DESIGN.md")
            self.assertEqual(locked_spec["status"], "locked")
            self.assertEqual(locked_spec["craft"]["archetype"], survivor_arch)
            self.assertEqual(locked_spec["craft"]["macrostructure"], expected_macro)
            self.assertEqual(lint_design_md(app_dir / "DESIGN.md"), [])
            self.assertIn(
                ":root {",
                (app_dir / ".design" / "tokens.css").read_text(encoding="utf-8"),
            )

            # Losing routes & .design/protos deleted; winning proto-2 route preserved
            self.assertFalse((app_dir / ".design" / "protos").exists())
            self.assertFalse((app_dir / "app" / "proto-1").exists())
            self.assertFalse((app_dir / "app" / "proto-3").exists())
            self.assertFalse((app_dir / "src" / "app" / "proto-1").exists())
            self.assertFalse((app_dir / "src" / "app" / "proto-3").exists())
            self.assertFalse((app_dir / "pages" / "proto-1.tsx").exists())
            self.assertFalse((app_dir / "src" / "routes" / "proto-3").exists())
            self.assertTrue((app_dir / "app" / "proto-2" / "page.tsx").is_file())
            self.assertTrue(
                (app_dir / "src" / "app" / "proto-2" / "page.tsx").is_file()
            )

            # History records locked winner at tail
            history = load_design_history(hist_file)
            self.assertEqual(history[-1]["slug"], survivor_arch)
            self.assertEqual(history[-1]["mode"], "locked")

    def test_stdlib_yaml_fallback_preserves_hex_tokens_and_rejects_malformed_yaml(
        self,
    ) -> None:
        import design_asset
        import design_audit
        import glass_web_app
        from design_browser import DesignError
        import design_spec

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            design_md = root / "DESIGN.md"
            design_md.write_text(
                """---
name: "Hex Fallback Verification"
colors:
  primary: "#1a2b3c"
  on-primary: '#f8fafc'
  surface: "#ffffff"
  on-surface: "#111827"
  accent: "{colors.primary}"
spacing:
  md: "16px"
  gap: "{spacing.md}"
typography:
  body:
    fontFamily: "Georgia"
    fontSize: "16px"
---
# Hex Verification
""",
                encoding="utf-8",
            )

            with patch.object(design_spec, "yaml", None):
                canvas_ctx = glass_web_app.load_design_context(
                    design_md, "http://127.0.0.1:3000/proto-1", cwd=root
                )
                self.assertEqual(canvas_ctx["tokens"]["--color-primary"], "#1a2b3c")
                self.assertEqual(canvas_ctx["tokens"]["--color-on-primary"], "#f8fafc")
                self.assertEqual(canvas_ctx["tokens"]["--color-accent"], "#1a2b3c")
                self.assertEqual(canvas_ctx["tokens"]["--space-gap"], "16px")

                asset_tokens = design_asset.load_design_tokens(design_md)
                self.assertEqual(asset_tokens.colors["--color-primary"][0], "#1a2b3c")
                self.assertEqual(asset_tokens.colors["--color-accent"][0], "#1a2b3c")

                audit_spec = design_audit.load_design_spec(design_md)
                self.assertIn("#1a2b3c", audit_spec["approved_hexes"])
                self.assertEqual(audit_spec["defects"], [])

            malformed_md = root / "MALFORMED.md"
            malformed_md.write_text(
                "---\ncolors:\n  primary: [unclosed\n---\n",
                encoding="utf-8",
            )
            for yaml_override in (design_spec.yaml, None):
                with patch.object(design_spec, "yaml", yaml_override):
                    with self.assertRaises(DesignError):
                        glass_web_app.load_design_context(
                            malformed_md, "http://127.0.0.1:3000", cwd=root
                        )
                    with self.assertRaises(DesignError):
                        design_asset.load_design_tokens(malformed_md)
                    with self.assertRaises(DesignError):
                        design_audit.load_design_spec(malformed_md)

    def test_lock_refuses_symlink_traversal_and_dirty_non_proto_files(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist_file = root / "history.json"
            outside_dir = root / "outside-precious"
            outside_dir.mkdir()
            outside_file = outside_dir / "keep.txt"
            outside_file.write_text("do not delete", encoding="utf-8")

            app_dir = root / "guarded-app"
            app_dir.mkdir()
            code, _out, err = _invoke_design(
                ["init", "--explore", "3", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code, 0, err)

            # 1. Symlinked /proto-1 escaping target_dir -> refused atomically (exit 2), outside_file intact, DESIGN.md still exploring
            (app_dir / "app").mkdir()
            (app_dir / "app" / "proto-1").symlink_to(outside_dir)
            code_sym, _out_sym, err_sym = _invoke_design(
                ["init", "--lock", "2", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code_sym, 2)
            self.assertIn("symlink", err_sym.lower())
            self.assertTrue(outside_file.is_file())
            self.assertEqual(load_design_md(app_dir / "DESIGN.md")["status"], "exploring")
            (app_dir / "app" / "proto-1").unlink()

            # 2. Git repo with untracked non-prototype file inside app/proto-1 -> refused atomically
            subprocess.run(["git", "init", "-q"], cwd=app_dir, check=True)
            proto1_dir = app_dir / "app" / "proto-1"
            proto1_dir.mkdir(parents=True)
            (proto1_dir / "page.tsx").write_text("export default function P1() { return null; }\n")
            (proto1_dir / "migration.sql").write_text("CREATE TABLE secrets (id INT);\n")

            code_dirty, _out_dirty, err_dirty = _invoke_design(
                ["init", "--lock", "2", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code_dirty, 2)
            self.assertIn("non-prototype file", err_dirty)
            self.assertTrue((proto1_dir / "migration.sql").is_file())
            self.assertEqual(load_design_md(app_dir / "DESIGN.md")["status"], "exploring")

            # Once non-prototype file is removed, --lock 2 succeeds cleanly
            (proto1_dir / "migration.sql").unlink()
            code_ok, out_ok, err_ok = _invoke_design(
                ["init", "--lock", "2", "--dir", str(app_dir), "--json"],
                hist_file,
            )
            self.assertEqual(code_ok, 0, err_ok)
            locked = json.loads(out_ok)
            self.assertEqual(locked["status"], "locked")
            self.assertIn("app/proto-1", locked["deleted"])

    def test_monorepo_ancestor_walk_route_stems_and_operate_mode_zero_score_fallback(
        self,
    ) -> None:
        from design_init import discover_project_context

        catalog = load_catalog()
        arch_mode_by_slug = {a["slug"]: a["mode"] for a in catalog["archetypes"]}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Case 1: Empty monorepo subpackage apps/web with ZERO root README and ZERO description
            bare_mono = root / "bare-monorepo"
            (bare_mono / ".git").mkdir(parents=True)
            bare_web = bare_mono / "apps" / "web"
            bare_web.mkdir(parents=True)
            (bare_web / "package.json").write_text(
                json.dumps(
                    {
                        "name": "@acme/web",
                        "dependencies": {"next": "15.0.0", "react": "19.0.0"},
                    }
                ),
                encoding="utf-8",
            )
            bare_ctx = discover_project_context(bare_web)
            self.assertEqual(bare_ctx["target_mode"], "operate")

            code_bare, out_bare, err_bare = _invoke_design(
                ["init", "--explore", "3", "--dir", str(bare_web), "--json"],
                root / "hist-bare.json",
            )
            self.assertEqual(code_bare, 0, err_bare)
            bare_protos = json.loads(out_bare)["prototypes"]
            bare_slugs = {p["archetype"] for p in bare_protos}
            bare_macros = {p["macrostructure"] for p in bare_protos}
            self.assertNotIn("vellum", bare_slugs)
            self.assertNotIn("overprint", bare_slugs)
            self.assertNotIn("02-long-document", bare_macros)
            self.assertNotIn("03-marquee-hero", bare_macros)
            for p in bare_protos:
                self.assertEqual(
                    arch_mode_by_slug[p["archetype"]],
                    "operate",
                    f"Expected mode=operate for {p['archetype']}, got {arch_mode_by_slug[p['archetype']]}",
                )

            # Case 2: Monorepo subpackage apps/web harvesting root README.md + package.json + route stems
            rich_mono = root / "acme-monorepo"
            (rich_mono / ".git").mkdir(parents=True)
            (rich_mono / "package.json").write_text(
                json.dumps(
                    {
                        "name": "acme-logistics-suite",
                        "workspaces": ["apps/*", "packages/*"],
                        "keywords": ["warehouse", "fulfillment"],
                    }
                ),
                encoding="utf-8",
            )
            (rich_mono / "README.md").write_text(
                "# Acme Warehouse Dispatch\n\n"
                "Operational warehouse runsheet, dock receiving, and parcel shipping workbench.\n",
                encoding="utf-8",
            )
            rich_web = rich_mono / "apps" / "web"
            for route_seg in ("runsheet", "shipping", "inventory", "orders"):
                rdir = rich_web / "src" / "app" / route_seg
                rdir.mkdir(parents=True)
                (rdir / "page.tsx").write_text(
                    "export default function View() { return null; }\n",
                    encoding="utf-8",
                )
            comp_dir = rich_web / "src" / "components"
            comp_dir.mkdir(parents=True)
            (comp_dir / "LogisticsWorkbench.tsx").write_text(
                "export function LogisticsWorkbench() { return null; }\n",
                encoding="utf-8",
            )
            (rich_web / "package.json").write_text(
                json.dumps(
                    {
                        "name": "@acme/web",
                        "dependencies": {"next": "15.0.0", "react": "19.0.0"},
                    }
                ),
                encoding="utf-8",
            )

            rich_ctx = discover_project_context(rich_web)
            self.assertEqual(rich_ctx["name"], "Acme Warehouse Dispatch")
            self.assertIn("runsheet", rich_ctx["summary"].lower())
            self.assertTrue(
                {"runsheet", "shipping", "inventory", "orders", "logistics", "workbench"}.issubset(
                    set(rich_ctx["route_tokens"])
                ),
                f"Missing route tokens: {rich_ctx['route_tokens']}",
            )
            self.assertEqual(rich_ctx["target_mode"], "operate")

            code_rich, out_rich, err_rich = _invoke_design(
                ["init", "--explore", "3", "--dir", str(rich_web), "--json"],
                root / "hist-rich.json",
            )
            self.assertEqual(code_rich, 0, err_rich)
            rich_protos = json.loads(out_rich)["prototypes"]
            rich_slugs = {p["archetype"] for p in rich_protos}
            self.assertNotIn("vellum", rich_slugs)
            self.assertNotIn("overprint", rich_slugs)
            for p in rich_protos:
                self.assertEqual(arch_mode_by_slug[p["archetype"]], "operate")

            # Case 3: Explicit --mode and --brief CLI flags anchor summary and mode
            custom_dir = root / "custom-brief-app"
            code_custom, out_custom, err_custom = _invoke_design(
                [
                    "init",
                    "--mode",
                    "read",
                    "--brief",
                    "Quarterly maritime law review and archival admiralty case monograph.",
                    "--dir",
                    str(custom_dir),
                    "--json",
                ],
                root / "hist-custom.json",
            )
            self.assertEqual(code_custom, 0, err_custom)
            custom_payload = json.loads(out_custom)
            self.assertEqual(
                arch_mode_by_slug[custom_payload["archetype"]],
                "read",
            )
            design_text = (custom_dir / "DESIGN.md").read_text(encoding="utf-8").lower()
            self.assertIn("admiralty case monograph", design_text)


if __name__ == "__main__":
    unittest.main()

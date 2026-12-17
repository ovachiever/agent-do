"""Stateless 2-tier design invariant audit engine (`agent-do design audit`).

Tier 1 (`--fast <files...>`): <100ms zero-browser DESIGN.md token/contrast validator
and static template-cliche scanner (unapproved palette literals, non-interactive card grids,
unbounded transitions, placeholder media, and generic marketing cliches).

Tier 2 (`<url|html>`): Single-session headless responsive audit across 375x812,
768x1024, 1440x900 (+ 320x812 narrow overflow walk):
  - Pass 1: Unanchored multimodal spatial vision critique (`box_2d` 0..1000)
            evaluated BEFORE Pass 2 lint hits so taste critique stays unbiased.
  - Pass 2: 63-rule rendered DOM physics, line-box math, offscreen-<canvas> backdrop
            contrast, and RGBA foreground-plate occlusion probe.
  - Pass 3: Pixel-to-source IoU + center-containment fusion against Pass 2's
            4-tier `element_index`, P0-P3 surgical deduplication, and atomic
            Stop-gate receipt at `~/.agent-do/design/receipts/<session_key>.json`.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import uuid
import tempfile
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from design_browser import Browser, DesignError, PageNotReady, settle_options
from design_native_bridge import (
    discover_native_target,
    capture_target_screenshot,
    inspect_native_hierarchy,
    NativeBridgeError,
)
from design_mobile_audit import (
    audit_native_fast_files,
    build_native_vision_prompt,
    evaluate_native_physics,
    fuse_native_vision_and_physics,
)
from design_spec import (
    MAX_REF_DEPTH,
    contrast_ratio,
    parse_css_color_rgb,
    parse_design_md,
    resolve_dtcg_tokens,
)

TOOL_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOL_DIR.parent.parent
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

import touch_ledger  # noqa: E402

PROBE_PATH = TOOL_DIR / "audit-probe.js"
PROBE_RULE_COUNT = 63
MAX_VISION_IMAGES_PER_CALL = 3
MAX_VISION_PARALLEL_ROUTES = 3

# DTCG curly token reference cycle ceiling matching DESIGN.md specification.
DTCG_REF_RESOLUTION_CEILING = MAX_REF_DEPTH

# Snippet preview width for terminal/JSON surgical diagnostics so minified bundles never bloat output.
SNIPPET_PREVIEW_CHARS = 120

# Sanity viewport width for narrow-screen horizontal-overflow and text-collision verification.
NARROW_SANITY_VIEWPORT: tuple[int, int] = (320, 812)
NARROW_SANITY_RULES = frozenset(
    {
        "horizontal-overflow",
        "clipped-overflow-container",
        "text-occlusion",
        "body-text-viewport-edge",
        "depth-stage-seam-or-crop",
        "foreground-plate-text-occlusion",
    }
)

P0_RULES = frozenset(
    {
        "horizontal-overflow",
        "clipped-overflow-container",
        "text-occlusion",
        "first-viewport-column-overflow",
        "low-contrast",
        "backdrop-contrast",
        "broken-image",
        "gray-placeholder-box",
        "content-hidden-at-rest",
        "depth-stage-seam-or-crop",
        "foreground-plate-text-occlusion",
    }
)

VISION_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "specificity_verdict",
        "specificity_score",
        "holistic_critique",
        "findings",
    ],
    "properties": {
        "specificity_verdict": {
            "type": "string",
            "enum": ["authored", "generic", "template-cliche"],
        },
        "specificity_score": {"type": "integer"},
        "holistic_critique": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "viewport",
                    "defect_class",
                    "severity",
                    "box_2d",
                    "visual_diagnosis",
                    "fix_hint",
                ],
                "properties": {
                    "viewport": {"type": "string"},
                    "defect_class": {"type": "string"},
                    "severity": {"type": "string", "enum": ["error", "warning"]},
                    "box_2d": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                    "visual_diagnosis": {"type": "string"},
                    "fix_hint": {"type": "string"},
                },
            },
        },
    },
}


# DESIGN.md offline loader (backed by design_spec)


def locate_design_md(explicit: Path | None, anchor: Path | None = None) -> Path | None:
    if explicit is not None:
        resolved = explicit.expanduser().resolve()
        return resolved if resolved.is_file() else None
    start = (anchor or Path.cwd()).resolve()
    if start.is_file():
        start = start.parent
    cur = start
    while True:
        candidate = cur / "DESIGN.md"
        if candidate.is_file():
            return candidate
        if (cur / ".git").exists() or cur.parent == cur:
            break
        cur = cur.parent
    return None


def load_design_spec(path: Path) -> dict[str, Any]:
    """Parse DESIGN.md via design_spec, validate token/contrast rules, and extract probe config."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    parsed_spec = parse_design_md(raw, source=path, strict_yaml=True)
    raw_yaml = parsed_spec["raw"]
    merged = parsed_spec["tokens"]
    defects: list[dict[str, Any]] = []

    colors_raw = merged.get("colors") if isinstance(merged.get("colors"), dict) else {}
    typo_raw = (
        merged.get("typography") if isinstance(merged.get("typography"), dict) else {}
    )
    rounded_raw = (
        merged.get("rounded") if isinstance(merged.get("rounded"), dict) else {}
    )
    comp_raw = (
        merged.get("components") if isinstance(merged.get("components"), dict) else {}
    )
    craft_raw = merged.get("craft") if isinstance(merged.get("craft"), dict) else {}

    if raw_yaml:
        if "primary" not in colors_raw and "accent" not in colors_raw:
            defects.append(
                {
                    "file": str(path),
                    "line": 1,
                    "column": 1,
                    "rule_id": "missing-primary",
                    "category": "quality",
                    "severity": "warning",
                    "snippet": "colors:",
                    "message": "DESIGN.md colors block lacks a 'primary' token.",
                    "fix_hint": "Declare colors.primary in DESIGN.md frontmatter.",
                }
            )
        if not typo_raw:
            defects.append(
                {
                    "file": str(path),
                    "line": 1,
                    "column": 1,
                    "rule_id": "missing-typography",
                    "category": "quality",
                    "severity": "warning",
                    "snippet": "typography:",
                    "message": "DESIGN.md lacks a 'typography' token scale.",
                    "fix_hint": "Declare display, body, and numeral roles under typography in DESIGN.md.",
                }
            )

    broken_paths = {b.get("path") for b in parsed_spec["broken_refs"]}
    for broken in parsed_spec["broken_refs"]:
        defects.append(
            {
                "file": str(path),
                "line": 1,
                "column": 1,
                "rule_id": "broken-ref",
                "category": "quality",
                "severity": "error",
                "snippet": str(broken.get("path", ""))[:SNIPPET_PREVIEW_CHARS],
                "message": broken["message"],
                "fix_hint": "Point curly reference {colors.*} at an existing token in DESIGN.md.",
            }
        )

    resolved_colors: dict[str, str] = {}
    resolved_rgbs: dict[str, tuple[int, int, int]] = {}
    for cname, cval in colors_raw.items():
        if f"colors.{cname}" in broken_paths:
            continue
        if isinstance(cval, str):
            resolved_colors[str(cname)] = cval
            rgb = parse_css_color_rgb(cval)
            if rgb is not None:
                resolved_rgbs[str(cname)] = rgb

    pair_checks: list[tuple[str, Any, Any]] = []
    if (
        "surface" in colors_raw
        and "on-surface" in colors_raw
        and "colors.surface" not in broken_paths
        and "colors.on-surface" not in broken_paths
    ):
        pair_checks.append(
            (
                "colors.surface/on-surface",
                colors_raw["surface"],
                colors_raw["on-surface"],
            )
        )
    for comp_name, comp_cfg in comp_raw.items():
        if (
            isinstance(comp_cfg, dict)
            and "backgroundColor" in comp_cfg
            and "textColor" in comp_cfg
            and f"components.{comp_name}.backgroundColor" not in broken_paths
            and f"components.{comp_name}.textColor" not in broken_paths
        ):
            pair_checks.append(
                (
                    f"components.{comp_name}",
                    comp_cfg["backgroundColor"],
                    comp_cfg["textColor"],
                )
            )

    for label, bg_val, fg_val in pair_checks:
        if not isinstance(bg_val, str) or not isinstance(fg_val, str):
            continue
        try:
            ratio = contrast_ratio(fg_val, bg_val)
        except ValueError:
            continue
        if ratio < 4.5:
            defects.append(
                {
                    "file": str(path),
                    "line": 1,
                    "column": 1,
                    "rule_id": "contrast-ratio",
                    "category": "quality",
                    "severity": "error",
                    "snippet": f"{label}: {ratio:.2f}:1",
                    "message": f"DESIGN.md token pair '{label}' has {ratio:.2f}:1 contrast (< 4.5:1 WCAG AA).",
                    "fix_hint": "Adjust lightness separation between background and foreground tokens in DESIGN.md.",
                }
            )

    fonts: list[str] = []
    font_sizes: list[str] = []
    for role_name, role_cfg in typo_raw.items():
        if isinstance(role_cfg, dict):
            fam = role_cfg.get("fontFamily")
            if (
                f"typography.{role_name}.fontFamily" not in broken_paths
                and isinstance(fam, str)
                and fam.strip()
            ):
                fonts.append(fam.strip())
            fsize = role_cfg.get("fontSize")
            if (
                f"typography.{role_name}.fontSize" not in broken_paths
                and isinstance(fsize, str)
                and fsize.strip()
            ):
                font_sizes.append(fsize.strip())

    radii: list[str] = []
    for r_name, rval in rounded_raw.items():
        if (
            f"rounded.{r_name}" not in broken_paths
            and isinstance(rval, (str, int, float))
            and not isinstance(rval, bool)
        ):
            radii.append(str(rval))

    design_copy = (
        parsed_spec["section_map"].get("Voice & Content Strategy")
        or parsed_spec["prose"]
    ).strip()

    summary_lines = [
        f"System: {merged.get('name', path.parent.name)} — {merged.get('description', '')}".strip(),
    ]
    if craft_raw:
        summary_lines.append(
            "Craft: "
            + ", ".join(
                f"{k}={craft_raw[k]}"
                for k in ("archetype", "mode", "macrostructure", "grid", "cards_policy")
                if k in craft_raw
            )
        )
    if resolved_colors:
        summary_lines.append(
            "Colors: "
            + ", ".join(f"{k}={v}" for k, v in list(resolved_colors.items())[:8])
        )
    if fonts:
        summary_lines.append("Fonts: " + ", ".join(dict.fromkeys(fonts)))

    return {
        "path": str(path),
        "raw": merged,
        "defects": defects,
        "approved_rgbs": list(resolved_rgbs.values()),
        "approved_hexes": {
            f"#{r:02x}{g:02x}{b:02x}" for r, g, b in resolved_rgbs.values()
        },
        "approved_fonts": {
            f.replace('"', "").replace("'", "").split(",")[0].strip().lower()
            for f in fonts
        },
        "probe_tokens": {
            "colors": list(resolved_colors.values()),
            "fonts": list(dict.fromkeys(fonts)),
            "radii": radii,
            "fontSizes": font_sizes,
        }
        if (resolved_colors or fonts or radii or font_sizes)
        else None,
        "design_copy": design_copy,
        "craft": craft_raw,
        "summary": "\n".join(line for line in summary_lines if line),
    }


# Tier 1: Sub-100ms fast static source scanner (`--fast`)

CLICHE_CREAM_HEX_RE = re.compile(r"#(?:faf8f5|fbf9f5|f9f6f0|fcfbf7)\b", re.I)
CLICHE_PURPLE_HEX_RE = re.compile(
    r"#(?:6366f1|8b5cf6|7c3aed|a855f7|4f46e5|9333ea)\b", re.I
)
CLICHE_PURPLE_TW_RE = re.compile(
    r"\b(?:bg|from|via|to|text|border|ring)-(?:indigo|violet|purple)-(?:400|500|600|700)\b"
)
TW_ARBITRARY_HEX_RE = re.compile(
    r"\b(?:bg|text|border|from|via|to)-\[\s*(#[0-9a-fA-F]{3,8})\s*\]"
)
RAW_HEX_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9_-])(#[0-9a-fA-F]{6})\b")
GRADIENT_TEXT_RE = re.compile(
    r"(?:\bbg-clip-text\b(?=[^\n]*\btext-transparent\b)|\btext-transparent\b(?=[^\n]*\bbg-clip-text\b)|-webkit-background-clip\s*:\s*text\b)"
)
TRANSITION_ALL_RE = re.compile(
    r"(?:\btransition-all\b|transition(?:-property)?\s*:\s*all\b)"
)
SLOW_DURATION_RE = re.compile(
    r"(?:\bduration-(?:300|400|500|700|1000)\b|transition(?:-duration)?\s*:[^;\n}]*?\b([3-9]\d{2}|\d{4,})ms\b)"
)
SCROLL_FADE_RE = re.compile(
    r"(?:\bwhileInView\s*=|\bdata-aos\s*=|\bdata-scroll-reveal\b|initial\s*=\s*\{\{\s*opacity\s*:\s*0\b[^\n}]*\by\s*:)"
)
PLACEHOLDER_MEDIA_RE = re.compile(
    r"(?:placehold\.co|via\.placeholder\.com|placekitten\.com|picsum\.photos|dummyimage\.com)",
    re.I,
)
ITALIC_WORD_IN_H1_RE = re.compile(
    r"<h1\b(?![^>]*data-authored-emphasis)[^>]*>(?:(?!</h1).)*?<(?:em|i|span[^>]*\bitalic\b)[^>]*>\s*([A-Za-z][A-Za-z'-]*(?:\s+[A-Za-z][A-Za-z'-]*)?)\s*</(?:em|i|span)>(?:(?!</h1).)*?</h1>",
    re.S | re.I,
)
EYEBROW_PILL_BEFORE_H1_RE = re.compile(
    r"<(?:div|span|p)\b[^>]*class(?:Name)?=['\"][^'\"]*\brounded-full\b[^'\"]*(?:\buppercase\b|\btracking-|\bborder\b|\bbg-)[^'\"]*['\"][^>]*>[^<]{2,48}</(?:div|span|p)>\s*<h1\b",
    re.S | re.I,
)
STATIC_CARD_CLASS_RE = re.compile(
    r"<(?P<tag>div|article|section|li)\b(?P<attrs>[^>]*class(?:Name)?=['\"](?P<cls>[^'\"]*)['\"][^>]*)>",
    re.S | re.I,
)
OVERUSED_FONT_SRC_RE = re.compile(
    r"(?:font-family\s*:[^;\n}]*\b(Inter|Space\s+Grotesk|Plus\s+Jakarta\s+Sans|Outfit|Roboto)\b|from\s+['\"]next/font/google['\"][^\n]*\b(Inter|Space_Grotesk|Plus_Jakarta_Sans|Outfit|Roboto)\b)",
    re.I,
)
APHORISM_COPY_RE = re.compile(
    r"\b(?:Not|No)\s+[A-Za-z][^.!?\n<\"'`]{1,36}\.\s+Just\s+[A-Za-z][^.!?\n<\"'`]{1,36}\."
)
BUZZWORD_COPY_RE = re.compile(
    r"(?:>[^{<\n]*?\b(seamlessly|reimagined|supercharge|unleash\s+the|elevate\s+your|crafted\s+for\s+modern|next-generation\s+platform)\b|['\"][^'\"\n]{0,80}\b(seamlessly|reimagined|supercharge|unleash\s+the|elevate\s+your|crafted\s+for\s+modern)\b[^'\"\n]{0,80}['\"])",
    re.I,
)


def _line_col(text: str, offset: int) -> tuple[int, int, str]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    line_end = text.find("\n", offset)
    if line_end < 0:
        line_end = len(text)
    col = offset - line_start + 1
    snippet = text[line_start:line_end].strip()[:SNIPPET_PREVIEW_CHARS]
    return line, col, snippet


def _rgb_near_approved(
    rgb: tuple[int, int, int], approved: list[tuple[int, int, int]], tol_sq: int = 300
) -> bool:
    return any(
        (rgb[0] - a[0]) ** 2 + (rgb[1] - a[1]) ** 2 + (rgb[2] - a[2]) ** 2 <= tol_sq
        for a in approved
    )


def fast_audit_files(
    paths: list[Path],
    *,
    design_path: Path | None = None,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Run <100ms offline token, contrast, and template-cliche scan on source files."""
    started = time.perf_counter()
    resolved_files = [p.expanduser().resolve() for p in paths]
    anchor = resolved_files[0] if resolved_files else (cwd or Path.cwd())
    located_design = locate_design_md(design_path, anchor=anchor)

    defects: list[dict[str, Any]] = []
    spec_info: dict[str, Any] | None = None

    if located_design is None:
        target_file = str(resolved_files[0]) if resolved_files else str(anchor)
        defects.append(
            {
                "file": target_file,
                "line": 1,
                "column": 1,
                "rule_id": "missing-design-md",
                "category": "quality",
                "severity": "warning",
                "snippet": "DESIGN.md absent",
                "message": "Repository has no root DESIGN.md locking visual archetype, CSS tokens, typography, and real copy.",
                "fix_hint": "Run 'agent-do design init' (or 'agent-do design init --explore 3' for net-new screens) before authoring UI.",
            }
        )
    else:
        spec_info = load_design_spec(located_design)
        defects.extend(spec_info["defects"])

    approved_rgbs = spec_info["approved_rgbs"] if spec_info else []
    approved_fonts = spec_info["approved_fonts"] if spec_info else set()
    design_copy = spec_info["design_copy"] if spec_info else ""

    for file_path in resolved_files:
        if not file_path.is_file():
            raise DesignError(f"file not found for --fast audit: {file_path}")
        if file_path.name == "DESIGN.md":
            if located_design is None or file_path != located_design:
                defects.extend(load_design_spec(file_path)["defects"])
            continue

        text = file_path.read_text(encoding="utf-8", errors="replace")
        suffix = file_path.suffix.lower()
        if suffix == ".swift" or (
            suffix in {".tsx", ".jsx", ".ts"}
            and re.search(r"react-native|StyleSheet\s*\.\s*create", text)
        ):
            native = audit_native_fast_files(
                [file_path], design_path=located_design, cwd=cwd
            )
            for finding in native["findings"]:
                defects.append(
                    {
                        **finding,
                        "rule_id": finding["rule"],
                        "category": "native",
                        "severity": (
                            "error"
                            if finding["severity"] in {"P0", "P1"}
                            else "warning"
                        ),
                        "file": finding["source_file"],
                        "line": finding["source_line"],
                        "snippet": text.splitlines()[finding["source_line"] - 1],
                    }
                )
            continue
        fstr = str(file_path)

        def _emit(
            offset: int,
            rule_id: str,
            category: str,
            severity: str,
            message: str,
            fix_hint: str,
        ) -> None:
            line, col, snippet = _line_col(text, offset)
            defects.append(
                {
                    "file": fstr,
                    "line": line,
                    "column": col,
                    "rule_id": rule_id,
                    "category": category,
                    "severity": severity,
                    "snippet": snippet,
                    "message": message,
                    "fix_hint": fix_hint,
                }
            )

        # 1. Unapproved default warm-cream & purple/indigo template palette literals
        # Warm cream (#FAF8F5) is close in Euclidean sRGB to pure white (#FFFFFF, distSq=174),
        # so it is only approved if DESIGN.md explicitly declared a warm cream token (R > G >= B, R-B >= 4).
        has_approved_cream = any(
            a[0] >= 244 and a[0] > a[1] and a[1] >= a[2] and (a[0] - a[2]) >= 4
            for a in approved_rgbs
        )
        for m in CLICHE_CREAM_HEX_RE.finditer(text):
            rgb = parse_css_color_rgb(m.group(0))
            if not (
                has_approved_cream
                and rgb
                and _rgb_near_approved(rgb, approved_rgbs, tol_sq=64)
            ):
                _emit(
                    m.start(),
                    "cream-palette",
                    "template-cliche",
                    "error",
                    f"Hardcoded warm cream hex '{m.group(0)}' bypasses DESIGN.md surface tokens.",
                    "Replace raw hex with var(--color-surface) locked by 'agent-do design init'.",
                )

        for m in CLICHE_PURPLE_HEX_RE.finditer(text):
            rgb = parse_css_color_rgb(m.group(0))
            if not (rgb and _rgb_near_approved(rgb, approved_rgbs)):
                _emit(
                    m.start(),
                    "ai-color-palette",
                    "template-cliche",
                    "error",
                    f"Unapproved purple/indigo hex '{m.group(0)}' is a generic SaaS template palette literal.",
                    "Bind accent colors to var(--color-primary) from DESIGN.md.",
                )

        for m in CLICHE_PURPLE_TW_RE.finditer(text):
            if not any(
                rgb_item[2] > rgb_item[1] + 40 and rgb_item[0] > 70
                for rgb_item in approved_rgbs
            ):
                _emit(
                    m.start(),
                    "ai-color-palette",
                    "template-cliche",
                    "error",
                    f"Unapproved purple/violet Tailwind class '{m.group(0)}' bypasses DESIGN.md palette tokens.",
                    "Use semantic DESIGN.md Tailwind theme tokens (bg-primary, text-primary) instead of default indigo/violet.",
                )

        # 2. Arbitrary Tailwind hex & raw hex drift when DESIGN.md exists
        if spec_info is not None:
            for m in TW_ARBITRARY_HEX_RE.finditer(text):
                rgb = parse_css_color_rgb(m.group(1))
                if not (rgb and _rgb_near_approved(rgb, approved_rgbs)):
                    _emit(
                        m.start(),
                        "design-system-color",
                        "quality",
                        "error",
                        f"Arbitrary Tailwind hex '{m.group(0)}' bypasses DESIGN.md tokens.",
                        "Replace arbitrary hex utility with a semantic DESIGN.md CSS variable or @theme token.",
                    )
            if suffix in {".tsx", ".jsx", ".vue", ".svelte", ".astro"}:
                for m in RAW_HEX_LITERAL_RE.finditer(text):
                    hx = m.group(1)
                    if CLICHE_CREAM_HEX_RE.fullmatch(
                        hx
                    ) or CLICHE_PURPLE_HEX_RE.fullmatch(hx):
                        continue
                    rgb = parse_css_color_rgb(hx)
                    if rgb and not _rgb_near_approved(rgb, approved_rgbs):
                        _emit(
                            m.start(),
                            "design-system-color",
                            "quality",
                            "warning",
                            f"Inline hex literal '{hx}' drifts outside DESIGN.md color tokens.",
                            "Reference var(--color-*) from tokens.css / DESIGN.md instead of literal hex codes.",
                        )

        # 3. Gradient text
        for m in GRADIENT_TEXT_RE.finditer(text):
            _emit(
                m.start(),
                "gradient-text",
                "template-cliche",
                "error",
                "Gradient-clipped display text is a generic landing-page cliche.",
                "Use solid high-contrast ink tokens from DESIGN.md.",
            )

        # 4. Non-interactive card grid clusters (craft.cards_policy: interactive-only)
        static_card_hits: list[int] = []
        for m in STATIC_CARD_CLASS_RE.finditer(text):
            cls = m.group("cls")
            attrs = m.group("attrs")
            has_round = bool(re.search(r"\brounded-(?:lg|xl|2xl|3xl)\b", cls))
            has_box = bool(
                re.search(
                    r"\b(?:border|shadow(?:-sm|-md|-lg|-xl)?|bg-card|bg-white|ring-1)\b",
                    cls,
                )
            )
            has_pad = bool(re.search(r"\bp[xy]?-(?:[3-9]|1[0-6])\b", cls))
            is_interactive = bool(
                re.search(
                    r"\b(?:onClick|href|draggable|role=['\"](?:button|tab|option|switch|link)['\"])\b",
                    attrs,
                )
            )
            if has_round and has_box and has_pad and not is_interactive:
                static_card_hits.append(m.start())
        # Flag either 3+ static card elements OR a .map() loop stamping out a static card box
        if len(static_card_hits) >= 3 or (
            len(static_card_hits) >= 1 and ".map(" in text
        ):
            _emit(
                static_card_hits[0],
                "static-card-grid",
                "template-cliche",
                "error",
                "Non-interactive rounded/bordered card grid violates DESIGN.md craft.cards_policy (cards are for interactive controls only).",
                "Unbox static feature blocks: use a 12-col or 70/30 grid divided by 1px var(--color-rule) hairlines and typographic hierarchy.",
            )

        # 5. Motion budget: transition-all, sluggish duration, scroll-fade wrappers
        for m in TRANSITION_ALL_RE.finditer(text):
            _emit(
                m.start(),
                "transition-all",
                "template-cliche",
                "error",
                f"'{m.group(0)}' violates DESIGN.md craft.motion_budget by animating layout geometry indiscriminately.",
                "Specify exact paint/compositor properties (e.g. transition-colors duration-150 or transition: background-color 160ms).",
            )

        for m in SLOW_DURATION_RE.finditer(text):
            _emit(
                m.start(),
                "motion-duration-bounds",
                "template-cliche",
                "error",
                f"Sluggish UI transition '{m.group(0).strip()}' exceeds DESIGN.md craft.motion_budget's 240ms ceiling.",
                "Keep UI state transitions crisp between 150ms and 220ms.",
            )

        for m in SCROLL_FADE_RE.finditer(text):
            _emit(
                m.start(),
                "scroll-fade-spam",
                "template-cliche",
                "error",
                f"Scroll-reveal fade wrapper ('{m.group(0).strip()}') violates DESIGN.md craft.motion_budget and hides content at rest.",
                "Remove scroll-triggered opacity fade-ins; render sections legible at rest.",
            )

        # 6. Placeholder media
        for m in PLACEHOLDER_MEDIA_RE.finditer(text):
            _emit(
                m.start(),
                "gray-placeholder-box",
                "quality",
                "error",
                f"Placeholder image service '{m.group(0)}' is banned in production UI.",
                "Generate real composable SVG/depth-layers/credited photography via 'agent-do design asset'.",
            )

        # 7. Single italic word inside H1 & eyebrow pill above H1
        for m in ITALIC_WORD_IN_H1_RE.finditer(text):
            phrase = " ".join(m.group(1).split())
            if f"*{phrase}*" not in design_copy:
                _emit(
                    m.start(),
                    "italic-word-in-h1",
                    "template-cliche",
                    "error",
                    f"Single italic emphasis word ('{phrase}') inside <h1> is a stock editorial heading cliche.",
                    "Set the display heading in one unified typographic voice without single-word italic ornament.",
                )

        for m in EYEBROW_PILL_BEFORE_H1_RE.finditer(text):
            _emit(
                m.start(),
                "hero-eyebrow-chip",
                "template-cliche",
                "error",
                "Uppercase rounded-full eyebrow pill directly above <h1> is a stock hero template cliche.",
                "Remove the pill wrapper above <h1>; lead directly with the display headline or a hairlined index row.",
            )

        # 8. Overused display font without DESIGN.md lock
        for m in OVERUSED_FONT_SRC_RE.finditer(text):
            raw_font = (m.group(1) or m.group(2) or "").replace("_", " ").strip()
            if raw_font.lower() not in approved_fonts:
                _emit(
                    m.start(),
                    "overused-font",
                    "template-cliche",
                    "warning",
                    f"Default font '{raw_font}' used without an explicit lock in DESIGN.md.",
                    "Use the variable display/body font pairing locked in DESIGN.md.",
                )

        # 9. Generic marketing aphorisms & buzzwords
        if suffix in {".tsx", ".jsx", ".vue", ".svelte", ".astro", ".html", ".htm"}:
            for m in APHORISM_COPY_RE.finditer(text):
                _emit(
                    m.start(),
                    "aphoristic-cadence",
                    "template-cliche",
                    "warning",
                    f"Aphoristic marketing copywriting pattern ('{m.group(0)}') detected.",
                    "Replace 'Not X. Just Y.' cadence with specific domain nouns and verifiable product facts.",
                )
            for m in BUZZWORD_COPY_RE.finditer(text):
                word = m.group(1) or m.group(2) or m.group(0)
                _emit(
                    m.start(),
                    "marketing-buzzword",
                    "template-cliche",
                    "warning",
                    f"Generic marketing buzzword ('{word}') weakens domain authenticity.",
                    "Write concrete operational copy naming the actual category, buyer, and mechanism.",
                )

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    error_count = sum(1 for d in defects if d["severity"] == "error")
    warning_count = sum(1 for d in defects if d["severity"] == "warning")
    return {
        "mode": "fast",
        "clean": error_count == 0,
        "elapsed_ms": elapsed_ms,
        "design_md": str(located_design) if located_design else None,
        "files_checked": [str(p) for p in resolved_files],
        "error_count": error_count,
        "warning_count": warning_count,
        "defects": defects,
    }


# Pass 1 & Pass 3: Unanchored multimodal spatial vision + IoU source join


def _parse_viewports(csv_value: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for raw in (csv_value or "").split(","):
        token = raw.strip().lower()
        if not token:
            continue
        m = re.fullmatch(r"(\d{3,5})x(\d{3,5})", token)
        if not m:
            raise DesignError(
                f"invalid viewport '{raw}': expected WIDTHxHEIGHT (e.g. 375x812)"
            )
        w, h = int(m.group(1)), int(m.group(2))
        if w < 240 or h < 240:
            raise DesignError(f"viewport '{raw}' must be at least 240x240")
        if (w, h) not in out:
            out.append((w, h))
    if not out:
        raise DesignError("at least one viewport is required")
    return out


def _resolve_target_urls(
    raw_target: str, routes_csv: str | None
) -> tuple[str, list[str]]:
    candidate_file = Path(raw_target).expanduser()
    if candidate_file.is_file():
        base_url = candidate_file.resolve().as_uri()
    elif re.match(r"^(?:https?|file)://", raw_target, re.I):
        base_url = raw_target
    elif raw_target.startswith("localhost") or raw_target.startswith("127.0.0.1"):
        base_url = "http://" + raw_target
    else:
        raise DesignError(
            f"target '{raw_target}' is neither an existing HTML file nor an http(s):// URL"
        )

    if not routes_csv:
        return base_url, [base_url]

    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else base_url
    urls: list[str] = []
    for raw_route in routes_csv.split(","):
        r = raw_route.strip()
        if not r:
            continue
        if re.match(r"^(?:https?|file)://", r, re.I):
            full = r
        elif parsed.scheme == "file":
            route_file = Path(parsed.path).parent / r.lstrip("/")
            full = route_file.resolve().as_uri()
        else:
            full = urljoin(origin.rstrip("/") + "/", r.lstrip("/"))
        if full not in urls:
            urls.append(full)
    return base_url, (urls or [base_url])


def _proto_vision_summary(
    located_design: Path | None,
    route_url: str,
    fallback_summary: str,
) -> str:
    """Resolve prototype-specific `.design/protos/proto-K.json` context for `/proto-K` vision calls."""
    if located_design is None:
        return fallback_summary
    m = re.search(r"/proto-(\d+)(?:$|[/?#])", route_url)
    if not m:
        return fallback_summary
    proto_json = (
        located_design.parent / ".design" / "protos" / f"proto-{m.group(1)}.json"
    )
    if not proto_json.is_file():
        return fallback_summary
    try:
        record = json.loads(proto_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback_summary
    if not isinstance(record, dict):
        return fallback_summary

    arch = (
        record.get("archetype_data")
        if isinstance(record.get("archetype_data"), dict)
        else {}
    )
    colors = arch.get("colors") if isinstance(arch.get("colors"), dict) else {}
    typo = arch.get("typography") if isinstance(arch.get("typography"), dict) else {}
    fonts = [
        str(rcfg.get("fontFamily")).strip()
        for rcfg in typo.values()
        if isinstance(rcfg, dict)
        and isinstance(rcfg.get("fontFamily"), str)
        and rcfg.get("fontFamily").strip()
    ]
    lines = [
        f"Project: {record.get('project_name', '')} — {record.get('project_summary', '')}".strip(),
        (
            f"Prototype Route: /proto-{m.group(1)} (Round {record.get('round', 1)}) — "
            f"archetype={record.get('archetype', arch.get('slug', ''))}, "
            f"triple={record.get('triple', arch.get('triple', ''))}, "
            f"mode={arch.get('mode', '')}, "
            f"macrostructure={record.get('macrostructure', '')}, "
            f"grid={record.get('grid', arch.get('grid', ''))}"
        ),
    ]
    sec_seq = record.get("section_sequence")
    if isinstance(sec_seq, list) and sec_seq:
        lines.append("Sections: " + " -> ".join(str(s) for s in sec_seq))
    if colors:
        lines.append(
            "Colors: " + ", ".join(f"{k}={v}" for k, v in list(colors.items())[:8])
        )
    if fonts:
        lines.append("Fonts: " + ", ".join(dict.fromkeys(fonts)))
    return "\n".join(line for line in lines if line)


def _run_vision_route_group(
    route_url: str,
    route_shots: list[dict[str, Any]],
    route_summary: str,
) -> dict[str, Any]:
    """Run Pass 1 vision for a single route in <=3-image chunks with 1 automatic retry on transient failure."""
    import ai_router

    chunks = [
        route_shots[i : i + MAX_VISION_IMAGES_PER_CALL]
        for i in range(0, len(route_shots), MAX_VISION_IMAGES_PER_CALL)
    ]
    if not chunks:
        return {
            "status": "skipped",
            "route": route_url,
            "reason": "no_screenshots",
            "findings": [],
        }

    verdict_rank = {"authored": 0, "generic": 1, "template-cliche": 2}
    merged_findings: list[dict[str, Any]] = []
    critiques: list[str] = []
    scores: list[int] = []
    worst_verdict = "authored"
    provider_used: str | None = None
    model_used: str | None = None

    for chunk in chunks:
        vp_labels = ", ".join(s["viewport"] for s in chunk)
        system_prompt = (
            "You are a senior human Art Director and perceptual UI physicist performing an "
            "UNANCHORED Pass-1 visual critique across responsive viewports ("
            + vp_labels
            + "). Evaluate holistic Design Specificity (authored for this domain vs interchangeable "
            "stock template cliches) and pinpoint concrete perceptual defects that only eyes see: "
            "optical crowding, text colliding with foreground cutout subjects or SVG illustrations, "
            "awkward baseline/grid misalignment, visual hierarchy inversion, or broken mobile stacking. "
            "Return strict JSON matching the schema with normalized 0..1000 box_2d: [ymin, xmin, ymax, xmax] "
            "coordinates in the named viewport screenshot."
        )
        user_prompt = (
            "DESIGN.md context:\n"
            + (
                route_summary
                or "(No DESIGN.md present; judge domain specificity and craft from first principles.)"
            )
            + "\n\nAttached screenshots in order:\n"
            + "\n".join(
                f"{idx + 1}. viewport={s['viewport']} route={s['route']}"
                for idx, s in enumerate(chunk)
            )
        )

        last_err: dict[str, Any] | None = None
        chunk_parsed: dict[str, Any] | None = None
        chunk_resp: Any = None
        for attempt in range(2):
            try:
                chunk_resp = ai_router.llm_call(
                    "vision",
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    json_schema=VISION_RESPONSE_SCHEMA,
                    images=[s["path"] for s in chunk],
                )
            except RuntimeError as exc:
                if "no configured provider credential" in str(exc):
                    return {
                        "status": "skipped",
                        "route": route_url,
                        "reason": "no_credentials",
                        "findings": [],
                    }
                last_err = {
                    "status": "error",
                    "route": route_url,
                    "reason": str(exc),
                    "attempts": attempt + 1,
                    "findings": [],
                }
                if attempt == 0:
                    continue
                return last_err
            except Exception as exc:
                last_err = {
                    "status": "error",
                    "route": route_url,
                    "reason": str(exc),
                    "attempts": attempt + 1,
                    "findings": [],
                }
                if attempt == 0:
                    continue
                return last_err

            extracted = ai_router._extract_json(chunk_resp.text)
            if isinstance(extracted, dict):
                chunk_parsed = extracted
                break
            last_err = {
                "status": "error",
                "route": route_url,
                "reason": "unparseable_vision_json",
                "model": chunk_resp.model,
                "provider": chunk_resp.provider,
                "attempts": attempt + 1,
                "findings": [],
            }
            if attempt == 0:
                continue
            return last_err

        if chunk_parsed is None or chunk_resp is None:
            return last_err or {
                "status": "error",
                "route": route_url,
                "reason": "vision_call_failed",
                "findings": [],
            }

        provider_used = chunk_resp.provider
        model_used = chunk_resp.model
        cand_verdict = str(chunk_parsed.get("specificity_verdict") or "authored")
        if verdict_rank.get(cand_verdict, 0) > verdict_rank.get(worst_verdict, 0):
            worst_verdict = cand_verdict
        sc = chunk_parsed.get("specificity_score")
        if isinstance(sc, (int, float)) and not isinstance(sc, bool):
            scores.append(int(sc))
        crit = chunk_parsed.get("holistic_critique")
        if isinstance(crit, str) and crit.strip():
            critiques.append(crit.strip())
        raw_findings = chunk_parsed.get("findings")
        if isinstance(raw_findings, list):
            for f_item in raw_findings:
                if isinstance(f_item, dict):
                    merged_findings.append({"route": route_url, **f_item})

    return {
        "status": "completed",
        "route": route_url,
        "provider": provider_used,
        "model": model_used,
        "specificity_verdict": worst_verdict,
        "specificity_score": min(scores) if scores else None,
        "holistic_critique": " ".join(critiques),
        "findings": merged_findings,
    }


def run_spatial_vision_pass(
    screenshots: list[dict[str, Any]],
    design_summary: str,
    *,
    located_design: Path | None = None,
) -> dict[str, Any]:
    """Pass 1: Per-route parallel chunked (<=3 PNGs/call) unanchored spatial vision critique."""
    import ai_router

    if not ai_router.ai_requested("AGENT_DO_DESIGN_VISION"):
        return {
            "status": "skipped",
            "reason": "no_credentials",
            "findings": [],
            "by_route": {},
        }
    if not screenshots:
        return {
            "status": "skipped",
            "reason": "no_screenshots",
            "findings": [],
            "by_route": {},
        }

    routes_in_order = list(dict.fromkeys(str(s["route"]) for s in screenshots))
    shots_by_route: dict[str, list[dict[str, Any]]] = {r: [] for r in routes_in_order}
    for shot in screenshots:
        shots_by_route[str(shot["route"])].append(shot)

    summaries_by_route = {
        r: _proto_vision_summary(located_design, r, design_summary)
        for r in routes_in_order
    }

    by_route: dict[str, dict[str, Any]] = {}
    if len(routes_in_order) == 1:
        only_route = routes_in_order[0]
        by_route[only_route] = _run_vision_route_group(
            only_route,
            shots_by_route[only_route],
            summaries_by_route[only_route],
        )
    else:
        max_workers = min(MAX_VISION_PARALLEL_ROUTES, len(routes_in_order))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                r: pool.submit(
                    _run_vision_route_group,
                    r,
                    shots_by_route[r],
                    summaries_by_route[r],
                )
                for r in routes_in_order
            }
            for r in routes_in_order:
                by_route[r] = futures[r].result()

    statuses = [by_route[r].get("status") for r in routes_in_order]
    if all(st == "skipped" for st in statuses):
        first_reason = next(
            (str(by_route[r].get("reason") or "no_credentials") for r in routes_in_order),
            "no_credentials",
        )
        return {
            "status": "skipped",
            "reason": first_reason,
            "findings": [],
            "by_route": by_route,
        }

    verdict_rank = {"authored": 0, "generic": 1, "template-cliche": 2}
    all_findings: list[dict[str, Any]] = []
    critiques: list[str] = []
    scores: list[int] = []
    errors: list[str] = []
    worst_verdict = "authored"
    provider_used: str | None = None
    model_used: str | None = None

    for r in routes_in_order:
        r_rep = by_route[r]
        if r_rep.get("provider") and not provider_used:
            provider_used = r_rep.get("provider")
        if r_rep.get("model") and not model_used:
            model_used = r_rep.get("model")
        if r_rep.get("status") == "error":
            errors.append(f"{r}: {r_rep.get('reason', 'vision_error')}")
        if r_rep.get("status") == "completed":
            v = str(r_rep.get("specificity_verdict") or "authored")
            if verdict_rank.get(v, 0) > verdict_rank.get(worst_verdict, 0):
                worst_verdict = v
            sc = r_rep.get("specificity_score")
            if isinstance(sc, int):
                scores.append(sc)
            crit = str(r_rep.get("holistic_critique") or "").strip()
            if crit:
                critiques.append(
                    f"[{r}] {crit}" if len(routes_in_order) > 1 else crit
                )
        for f_item in r_rep.get("findings") or []:
            all_findings.append(f_item)

    if errors:
        return {
            "status": "error",
            "reason": "; ".join(errors),
            "provider": provider_used,
            "model": model_used,
            "findings": all_findings,
            "by_route": by_route,
        }

    return {
        "status": "completed",
        "provider": provider_used,
        "model": model_used,
        "specificity_verdict": worst_verdict,
        "specificity_score": min(scores) if scores else None,
        "holistic_critique": " ".join(critiques),
        "findings": all_findings,
        "by_route": by_route,
    }


def fuse_vision_findings_to_elements(
    vision_findings: list[dict[str, Any]],
    element_index: list[dict[str, Any]],
    viewport_size: tuple[int, int],
) -> list[dict[str, Any]]:
    """Pass 3 join: map normalized 0..1000 [ymin, xmin, ymax, xmax] boxes to exact DOM elements & source File:Line."""
    vw, vh = viewport_size
    fused: list[dict[str, Any]] = []
    vp_area = max(1.0, float(vw * vh))

    for finding in vision_findings:
        raw_box = finding.get("box_2d")
        if not isinstance(raw_box, list) or len(raw_box) != 4:
            continue
        try:
            ymin, xmin, ymax, xmax = (float(v) for v in raw_box)
        except (TypeError, ValueError):
            continue
        ymin, ymax = sorted((max(0.0, min(1000.0, ymin)), max(0.0, min(1000.0, ymax))))
        xmin, xmax = sorted((max(0.0, min(1000.0, xmin)), max(0.0, min(1000.0, xmax))))

        px_left = (xmin / 1000.0) * vw
        px_top = (ymin / 1000.0) * vh
        px_right = (xmax / 1000.0) * vw
        px_bottom = (ymax / 1000.0) * vh
        box_w = max(1.0, px_right - px_left)
        box_h = max(1.0, px_bottom - px_top)
        box_area = box_w * box_h
        cx = (px_left + px_right) / 2.0
        cy = (px_top + px_bottom) / 2.0

        best_el: dict[str, Any] | None = None
        best_score = -1.0
        best_iou = 0.0

        candidates = [
            el for el in element_index if el.get("tag") not in {"html", "body"}
        ] or element_index

        for el in candidates:
            r = el.get("rect") or {}
            el_left = float(r.get("left", 0.0))
            el_top = float(r.get("top", 0.0))
            el_right = float(r.get("right", 0.0))
            el_bottom = float(r.get("bottom", 0.0))
            el_area = max(1.0, (el_right - el_left) * (el_bottom - el_top))

            inter_w = max(0.0, min(px_right, el_right) - max(px_left, el_left))
            inter_h = max(0.0, min(px_bottom, el_bottom) - max(px_top, el_top))
            inter_area = inter_w * inter_h
            union_area = max(1.0, box_area + el_area - inter_area)
            iou = inter_area / union_area

            contains_center = el_left <= cx <= el_right and el_top <= cy <= el_bottom
            if inter_area <= 0.0 and not contains_center:
                continue

            # Reward exact IoU overlap + center-point containment on leaf elements over giant <main> wrappers
            specificity = 1.0 - min(0.95, el_area / vp_area)
            source_bonus = 0.04 if el.get("source") else 0.0
            score = (
                iou + (0.35 * specificity if contains_center else 0.0) + source_bonus
            )
            if score > best_score:
                best_score = score
                best_iou = iou
                best_el = el

        px_rect = {
            "x": round(px_left, 2),
            "y": round(px_top, 2),
            "width": round(box_w, 2),
            "height": round(box_h, 2),
            "left": round(px_left, 2),
            "top": round(px_top, 2),
            "right": round(px_right, 2),
            "bottom": round(px_bottom, 2),
        }

        fused.append(
            {
                "rule_id": f"vision:{finding.get('defect_class', 'spatial-defect')}",
                "category": "vision",
                "severity": "error"
                if finding.get("severity") == "error"
                else "warning",
                "viewport": f"{vw}x{vh}",
                "box_2d": [ymin, xmin, ymax, xmax],
                "box_px": [
                    round(px_left, 1),
                    round(px_top, 1),
                    round(px_right, 1),
                    round(px_bottom, 1),
                ],
                "iou": round(best_iou, 3),
                "selector": best_el["selector"] if best_el else "body",
                "source": best_el.get("source") if best_el else None,
                "component": best_el.get("component") if best_el else None,
                "rect": best_el.get("rect") if best_el else px_rect,
                "computedStyles": best_el.get("computedStyles") if best_el else None,
                "measured": {
                    "box_2d": [ymin, xmin, ymax, xmax],
                    "iou": round(best_iou, 3),
                },
                "message": str(
                    finding.get("visual_diagnosis") or "Perceptual visual defect"
                ),
                "fix_hint": str(
                    finding.get("fix_hint")
                    or "Resolve visual crowding/alignment in source component."
                ),
            }
        )
    return fused


def _priority_for(defect: dict[str, Any]) -> str:
    if defect.get("severity") == "error":
        if defect.get("rule_id") in P0_RULES:
            return "P0"
        return "P1"
    if defect.get("category") == "bolder":
        return "P3"
    return "P2"


def _deduplicate_surgical_defects(
    raw_defects: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in raw_defects:
        route = str(item.get("route") or "")
        rule_id = str(item.get("rule_id") or "")
        anchor = str(item.get("source") or item.get("selector") or "body")
        key = (route, rule_id, anchor)
        vp = str(item.get("viewport") or "")
        if key not in grouped:
            entry = dict(item)
            entry["priority"] = _priority_for(item)
            entry["viewports"] = [vp] if vp else []
            grouped[key] = entry
        else:
            existing = grouped[key]
            if vp and vp not in existing["viewports"]:
                existing["viewports"].append(vp)
            if item.get("severity") == "error":
                existing["severity"] = "error"
                existing["priority"] = _priority_for(existing)
            if not existing.get("source") and item.get("source"):
                existing["source"] = item["source"]
            if not existing.get("component") and item.get("component"):
                existing["component"] = item["component"]

    priority_rank = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    return sorted(
        grouped.values(),
        key=lambda d: (
            priority_rank.get(d.get("priority", "P2"), 2),
            0 if d.get("severity") == "error" else 1,
            str(d.get("source") or d.get("selector") or ""),
            str(d.get("rule_id") or ""),
        ),
    )


def _receipt_dir() -> Path:
    home = Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do"))
    return home / "design" / "receipts"


def write_audit_receipt(
    *,
    clean: bool,
    target: str,
    routes: list[str],
    viewports: list[str],
    error_count: int,
    warning_count: int,
    cwd: Path | None = None,
    rules_checked: int = PROBE_RULE_COUNT,
) -> Path:
    payload: dict[str, Any] = {"cwd": str((cwd or Path.cwd()).resolve())}
    key, scope = touch_ledger.session_key(payload)
    directory = _receipt_dir()
    directory.mkdir(parents=True, exist_ok=True)
    receipt_path = directory / f"{key}.json"
    now = time.time()
    receipt = {
        "clean": clean,
        "audited_at": now,
        "audited_at_iso": datetime.fromtimestamp(now, tz=timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "session_key": key,
        "session_scope": scope,
        "target": target,
        "routes": routes,
        "viewports": viewports,
        "rules_checked": rules_checked,
        "error_count": error_count,
        "warning_count": warning_count,
    }
    tmp_path = receipt_path.with_name(f"{receipt_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, receipt_path)
    return receipt_path


def _safe_eval_probe(
    browser: Browser, probe_source: str, probe_config: dict[str, Any]
) -> dict[str, Any]:
    # Escape '$' and '`' as JSON unicode sequences so agent-browse bash heredoc never expands them.
    cfg_json = (
        json.dumps(probe_config, ensure_ascii=True)
        .replace("$", "\\u0024")
        .replace("`", "\\u0060")
    )
    expression = "(" + probe_source + ")(" + cfg_json + ")"
    result = browser.evaluate(expression)
    if not isinstance(result, dict):
        raise DesignError("audit-probe.js did not return a structured result object")
    return result


# Human-readable formatter & entrypoint


def _format_human_fast(report: dict[str, Any]) -> str:
    status = "CLEAN" if report["clean"] else "DEFECTS FOUND"
    lines = [
        f"agent-do design audit --fast: {status} ({report['error_count']} errors, {report['warning_count']} warnings in {report['elapsed_ms']}ms)"
    ]
    for d in report["defects"]:
        loc = f"{d['file']}:{d['line']}:{d['column']}"
        lines.append(f"  [{d['severity'].upper()}] {d['rule_id']} @ {loc}")
        lines.append(f"    {d['message']}")
        lines.append(f"    Fix: {d['fix_hint']}")
    return "\n".join(lines)


def _format_human_live(report: dict[str, Any]) -> str:
    status = "CLEAN" if report["clean"] else "DEFECTS FOUND"
    lines = [
        f"agent-do design audit: {status} — {report['rules_checked']} rules across {', '.join(report['viewports'])} (+ {NARROW_SANITY_VIEWPORT[0]}px sanity walk)",
        f"Errors: {report['error_count']} | Warnings: {report['warning_count']} | Vision: {report['vision']['status']} | Receipt: {report['receipt_path']}",
    ]
    if report.get("bolder_skeleton"):
        bs = report["bolder_skeleton"]
        verdict = "PASSED" if bs.get("passed") else "NEEDS CONVICTION"
        lines.append(f"Focal Hierarchy Check ({bs.get('selector')}): {verdict}")
        for gap in bs.get("conviction_gaps") or []:
            lines.append(f"  - {gap}")
        if bs.get("recommendation"):
            lines.append(f"  Recommendation: {bs['recommendation']}")
    for d in report["defects"]:
        where = d.get("source") or d.get("selector") or "body"
        comp = f" ({d['component']})" if d.get("component") else ""
        vps = ",".join(d.get("viewports") or [])
        lines.append(
            f"  [{d.get('priority', 'P2')}/{d['severity'].upper()}] {d['rule_id']} @ {where}{comp} [{vps}]"
        )
        lines.append(f"    {d['message']}")
        lines.append(f"    Fix: {d['fix_hint']}")
    return "\n".join(lines)


def _extract_probe_tokens_from_dict(merged: dict[str, Any]) -> dict[str, Any] | None:
    resolved_doc, broken_refs, _ = resolve_dtcg_tokens(merged)
    broken_paths = {b.get("path") for b in broken_refs}
    colors_raw = (
        resolved_doc.get("colors")
        if isinstance(resolved_doc.get("colors"), dict)
        else {}
    )
    typo_raw = (
        resolved_doc.get("typography")
        if isinstance(resolved_doc.get("typography"), dict)
        else {}
    )
    rounded_raw = (
        resolved_doc.get("rounded")
        if isinstance(resolved_doc.get("rounded"), dict)
        else {}
    )
    resolved_colors: list[str] = [
        cval
        for cname, cval in colors_raw.items()
        if f"colors.{cname}" not in broken_paths and isinstance(cval, str)
    ]
    fonts: list[str] = []
    font_sizes: list[str] = []
    for rname, role_cfg in typo_raw.items():
        if isinstance(role_cfg, dict):
            fam = role_cfg.get("fontFamily")
            if (
                f"typography.{rname}.fontFamily" not in broken_paths
                and isinstance(fam, str)
                and fam.strip()
            ):
                fonts.append(fam.strip())
            fsize = role_cfg.get("fontSize")
            if (
                f"typography.{rname}.fontSize" not in broken_paths
                and isinstance(fsize, str)
                and fsize.strip()
            ):
                font_sizes.append(fsize.strip())
    radii: list[str] = [
        str(rval)
        for rname, rval in rounded_raw.items()
        if f"rounded.{rname}" not in broken_paths
        and isinstance(rval, (str, int, float))
        and not isinstance(rval, bool)
    ]
    if not (resolved_colors or fonts or radii or font_sizes):
        return None
    return {
        "colors": resolved_colors,
        "fonts": list(dict.fromkeys(fonts)),
        "radii": radii,
        "fontSizes": font_sizes,
    }


def _probe_config_for_route(
    base_config: dict[str, Any],
    located_design: Path | None,
    route_url: str,
) -> dict[str, Any]:
    """During Gear 1 (`status: exploring`), match `/proto-K` routes to `.design/protos/proto-K.json` tokens."""
    if located_design is None:
        return base_config
    m = re.search(r"/proto-(\d+)(?:$|[/?#])", route_url)
    if not m:
        return base_config
    proto_json = (
        located_design.parent / ".design" / "protos" / f"proto-{m.group(1)}.json"
    )
    if not proto_json.is_file():
        return base_config
    try:
        record = json.loads(proto_json.read_text(encoding="utf-8"))
        arch = record.get("archetype_data") if isinstance(record, dict) else None
        if isinstance(arch, dict):
            updated = dict(base_config)
            proto_tokens = _extract_probe_tokens_from_dict(arch)
            if proto_tokens:
                updated["designTokens"] = proto_tokens
            existing_craft = (
                dict(base_config["designCraft"])
                if isinstance(base_config.get("designCraft"), dict)
                else {}
            )
            if isinstance(arch.get("mode"), str) and arch["mode"]:
                existing_craft["mode"] = arch["mode"]
            if isinstance(record.get("archetype"), str):
                existing_craft["archetype"] = record["archetype"]
            if isinstance(record.get("macrostructure"), str):
                existing_craft["macrostructure"] = record["macrostructure"]
            if existing_craft:
                updated["designCraft"] = existing_craft
            return updated
    except (OSError, json.JSONDecodeError):
        pass
    return base_config


NATIVE_VISION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "defect_class": {"type": "string"},
                    "severity": {"type": "string", "enum": ["P0", "P1", "P2", "P3"]},
                    "visual_diagnosis": {"type": "string"},
                    "fix_hint": {"type": "string"},
                    "box_2d": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                },
                "required": [
                    "defect_class",
                    "severity",
                    "visual_diagnosis",
                    "fix_hint",
                    "box_2d",
                ],
            },
        }
    },
    "required": ["findings"],
}


def run_native_audit(args: argparse.Namespace) -> int:
    ios, app = getattr(args, "ios", False), getattr(args, "app", None)
    appearances = str(getattr(args, "appearances", "current")).split(",")
    appearances = list(dict.fromkeys(a.strip() for a in appearances))
    if not appearances or any(
        a not in {"current", "light", "dark"} for a in appearances
    ):
        raise DesignError("--appearances accepts current or light,dark")
    if "current" in appearances and len(appearances) != 1:
        raise DesignError("current cannot be combined with other appearances")
    if app and appearances != ["current"]:
        raise DesignError("Appearance sweeps require --ios")
    target_label = str(app or (ios if isinstance(ios, str) else "booted Simulator"))
    receipt_args = dict(
        target=target_label,
        routes=[target_label],
        viewports=appearances,
        rules_checked=10,
    )
    # Invalidate any earlier clean receipt before target discovery or capture can fail.
    write_audit_receipt(clean=False, error_count=1, warning_count=0, **receipt_args)
    try:
        target = discover_native_target(ios=ios, app=app)
        located = locate_design_md(getattr(args, "design", None), anchor=Path.cwd())
        spec = (
            parse_design_md(located.read_text(), source=located, strict_yaml=True)[
                "tokens"
            ]
            if located
            else {}
        )
        output = Path.cwd() / ".dev/design" / ("native-audit-" + uuid.uuid4().hex)
        output.mkdir(parents=True, exist_ok=True)
        original = None
        findings, runs = [], []
        try:
            if appearances != ["current"]:
                if not target.udid:
                    raise DesignError("Appearance sweep has no Simulator device")
                original = (
                    subprocess.run(
                        ["xcrun", "simctl", "ui", target.udid, "appearance"],
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    .stdout.strip()
                    .lower()
                )
                if original not in {"light", "dark"}:
                    raise DesignError(
                        "Could not determine original Simulator appearance"
                    )
            for appearance in appearances:
                if appearance != "current":
                    subprocess.run(
                        [
                            "xcrun",
                            "simctl",
                            "ui",
                            target.udid,
                            "appearance",
                            appearance,
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                shot = output / f"{appearance}.png"
                capture = capture_target_screenshot(target, shot)
                hierarchy = inspect_native_hierarchy(
                    target, project_root=Path.cwd(), metro_url=None
                )
                if not hierarchy.get("elements") or hierarchy.get("truncated"):
                    raise DesignError("Native AX hierarchy is empty or truncated")
                png = shot.read_bytes()
                platform = "ios" if target.udid else "macos"
                device = target.name or target.owner_name
                vision = []
                if not getattr(args, "no_vision", False):
                    import ai_router

                    response = ai_router.llm_call(
                        "vision",
                        [
                            {
                                "role": "user",
                                "content": build_native_vision_prompt(
                                    platform, device, spec
                                ),
                            }
                        ],
                        images=[png],
                        json_schema=NATIVE_VISION_SCHEMA,
                        model_override="google/gemini-4-neon",
                    )
                    parsed = ai_router._extract_json(response.text)
                    if not isinstance(parsed, dict) or not isinstance(
                        parsed.get("findings"), list
                    ):
                        raise DesignError("Native vision returned no findings array")
                    vision = parsed["findings"]
                    for item in vision:
                        if not isinstance(item, dict) or not all(
                            k in item
                            for k in NATIVE_VISION_SCHEMA["properties"]["findings"][
                                "items"
                            ]["required"]
                        ):
                            raise DesignError(
                                "Native vision returned a malformed finding"
                            )
                        box = item["box_2d"]
                        if (
                            item["severity"] not in {"P0", "P1", "P2", "P3"}
                            or not isinstance(box, list)
                            or len(box) != 4
                            or not all(
                                isinstance(v, (float, int)) and 0 <= v <= 1000
                                for v in box
                            )
                            or box[0] > box[2]
                            or box[1] > box[3]
                        ):
                            raise DesignError(
                                "Native vision returned invalid severity or bounds"
                            )
                physics = evaluate_native_physics(
                    hierarchy,
                    png_bytes=png,
                    platform=platform,
                    device_name=device,
                    spec_tokens=spec,
                )
                if not physics["contrast_available"]:
                    raise DesignError("Native PNG contrast analysis is unavailable")
                fused = fuse_native_vision_and_physics(vision, physics)
                findings.extend({**f, "appearance": appearance} for f in fused)
                runs.append(
                    {
                        "appearance": appearance,
                        "capture": capture,
                        "rules_checked": physics["rule_count"],
                        "vision": (
                            "skipped"
                            if getattr(args, "no_vision", False)
                            else "complete"
                        ),
                    }
                )
        finally:
            if original in {"light", "dark"}:
                subprocess.run(
                    ["xcrun", "simctl", "ui", target.udid, "appearance", original],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
        errors = sum(f["severity"] in {"P0", "P1"} for f in findings)
        warnings = len(findings) - errors
        receipt = write_audit_receipt(
            clean=errors == 0,
            error_count=errors,
            warning_count=warnings,
            **receipt_args,
        )
        report = {
            "mode": "native",
            "clean": errors == 0,
            "target": target_label,
            "rules_checked": 10,
            "appearances": appearances,
            "runs": runs,
            "findings": findings,
            "error_count": errors,
            "warning_count": warnings,
            "receipt_path": str(receipt),
        }
        if getattr(args, "json", False):
            print(json.dumps(report, indent=2))
        else:
            print(f"Native audit: {errors} error(s), {warnings} warning(s)")
            for finding in findings:
                print(
                    f"  [{finding['severity']}] {finding['appearance']}: {finding['message']}"
                )
        return 0 if report["clean"] else 1
    except (NativeBridgeError, subprocess.SubprocessError, RuntimeError) as exc:
        raise DesignError(str(exc)) from exc


def run_audit(args: argparse.Namespace) -> int:
    native = bool(getattr(args, "ios", False) or getattr(args, "app", None))
    if native:
        if getattr(args, "url", None) or getattr(args, "fast", None):
            raise DesignError("Choose a native target, a web URL, or --fast files")
        if getattr(args, "ios", False) and getattr(args, "app", None):
            raise DesignError("Choose --ios or --app")
        return run_native_audit(args)
    if getattr(args, "appearances", "current") != "current":
        raise DesignError("--appearances requires --ios")
    if getattr(args, "fast", None):
        report = fast_audit_files(
            list(args.fast),
            design_path=getattr(args, "design", None),
            cwd=Path.cwd(),
        )
        if getattr(args, "json", False):
            print(json.dumps(report, indent=2))
        else:
            print(_format_human_fast(report))
        return 0 if report["clean"] else 1

    raw_url = getattr(args, "url", None)
    if not raw_url:
        raise DesignError("specify a live URL / HTML file path or --fast <files...>")

    primary_viewports = _parse_viewports(
        getattr(args, "viewports", "375x812,768x1024,1440x900")
    )
    base_url, route_urls = _resolve_target_urls(raw_url, getattr(args, "routes", None))

    anchor_path = (
        Path(raw_url).expanduser().resolve()
        if Path(raw_url).expanduser().exists()
        else Path.cwd()
    )
    located_design = locate_design_md(getattr(args, "design", None), anchor=anchor_path)
    spec_info = load_design_spec(located_design) if located_design else None

    if not PROBE_PATH.is_file():
        raise DesignError(f"missing DOM probe script: {PROBE_PATH}")
    probe_source = PROBE_PATH.read_text(encoding="utf-8")
    if "\t" in probe_source:
        raise DesignError(
            "audit-probe.js contains raw tab characters; space indentation is required"
        )
    probe_sha = hashlib.sha256(probe_source.encode("utf-8")).hexdigest()

    probe_config: dict[str, Any] = {}
    if spec_info and spec_info["probe_tokens"]:
        probe_config["designTokens"] = spec_info["probe_tokens"]
    if spec_info and spec_info["design_copy"]:
        probe_config["designCopy"] = spec_info["design_copy"]
    if spec_info and spec_info.get("craft"):
        probe_config["designCraft"] = spec_info["craft"]
    if getattr(args, "bolder", None):
        probe_config["bolder"] = args.bolder

    settle_cfg = settle_options({})
    browser = Browser()
    raw_defects: list[dict[str, Any]] = []
    viewport_runs: list[dict[str, Any]] = []
    bolder_result: dict[str, Any] | None = None

    with tempfile.TemporaryDirectory(prefix="agent-do-design-audit-") as shot_dir:
        try:
            # Stage captures per route: Pass 1 screenshots collected BEFORE Pass 2 probe biases anything.
            screenshots: list[dict[str, Any]] = []
            element_indices: dict[
                tuple[str, str], tuple[list[dict[str, Any]], tuple[int, int]]
            ] = {}

            for route_idx, route_url in enumerate(route_urls):
                route_probe_config = _probe_config_for_route(
                    probe_config, located_design, route_url
                )
                for vp_w, vp_h in primary_viewports:
                    vp_label = f"{vp_w}x{vp_h}"
                    browser.open(route_url, (vp_w, vp_h))
                    try:
                        settled = browser.settle(settle_cfg)
                    except PageNotReady as exc:
                        raise DesignError(
                            f"page failed to settle at {route_url} ({vp_label}): {exc}"
                        ) from exc

                    if not getattr(args, "no_vision", False):
                        shot_file = Path(shot_dir) / f"r{route_idx}-{vp_label}.png"
                        browser.call("screenshot", str(shot_file.resolve()))
                        if shot_file.is_file():
                            screenshots.append(
                                {
                                    "route": route_url,
                                    "viewport": vp_label,
                                    "size": (vp_w, vp_h),
                                    "path": shot_file,
                                }
                            )

                    probe_out = _safe_eval_probe(
                        browser, probe_source, route_probe_config
                    )
                    element_indices[(route_url, vp_label)] = (
                        probe_out.get("element_index") or [],
                        (vp_w, vp_h),
                    )
                    if probe_out.get("bolder_skeleton") and (
                        bolder_result is None or vp_w >= 1280
                    ):
                        bolder_result = probe_out["bolder_skeleton"]

                    for d in probe_out.get("defects") or []:
                        raw_defects.append(
                            {**d, "route": route_url, "viewport": vp_label}
                        )

                    viewport_runs.append(
                        {
                            "route": route_url,
                            "viewport": vp_label,
                            "clean": bool(probe_out.get("clean")),
                            "rules_checked": int(
                                probe_out.get("rules_checked", PROBE_RULE_COUNT)
                            ),
                            "summary": probe_out.get("summary") or {},
                            "settle_ms": settled.get("elapsed_ms", 0),
                        }
                    )

                # Fast 320x812 narrow-screen horizontal-overflow & collision sanity walk
                if NARROW_SANITY_VIEWPORT not in primary_viewports:
                    nw, nh = NARROW_SANITY_VIEWPORT
                    nlabel = f"{nw}x{nh}"
                    browser.open(route_url, (nw, nh))
                    browser.settle(settle_cfg)
                    narrow_cfg = {
                        k: v for k, v in route_probe_config.items() if k != "bolder"
                    }
                    narrow_out = _safe_eval_probe(browser, probe_source, narrow_cfg)
                    narrow_kept = [
                        {**d, "route": route_url, "viewport": nlabel}
                        for d in (narrow_out.get("defects") or [])
                        if d.get("rule_id") in NARROW_SANITY_RULES
                    ]
                    raw_defects.extend(narrow_kept)
                    viewport_runs.append(
                        {
                            "route": route_url,
                            "viewport": nlabel,
                            "sanity_walk": True,
                            "clean": not any(
                                d.get("severity") == "error" for d in narrow_kept
                            ),
                            "rules_checked": int(
                                narrow_out.get("rules_checked", PROBE_RULE_COUNT)
                            ),
                            "defects_kept": len(narrow_kept),
                        }
                    )

            # Pass 1: Per-route parallel chunked unanchored spatial vision (receives ONLY screenshots + DESIGN.md/proto summary, zero Pass 2 lint!)
            if getattr(args, "no_vision", False):
                vision_report: dict[str, Any] = {
                    "status": "skipped",
                    "reason": "no_vision_flag",
                    "findings": [],
                    "by_route": {},
                }
            else:
                vision_report = run_spatial_vision_pass(
                    screenshots,
                    spec_info["summary"] if spec_info else "",
                    located_design=located_design,
                )
                by_route_map = vision_report.get("by_route")
                if isinstance(by_route_map, dict) and by_route_map:
                    for v_route, v_rep in by_route_map.items():
                        if isinstance(v_rep, dict) and v_rep.get("status") == "error":
                            raw_defects.append(
                                {
                                    "rule_id": "vision-pass-failed",
                                    "category": "vision",
                                    "severity": "error",
                                    "route": v_route,
                                    "viewport": "vision",
                                    "selector": "document",
                                    "source": None,
                                    "component": None,
                                    "rect": None,
                                    "measured": {
                                        "reason": v_rep.get("reason", "vision_error")
                                    },
                                    "message": (
                                        f"Pass 1 spatial vision critique failed on {v_route} after retry: "
                                        f"{v_rep.get('reason', 'unknown error')}."
                                    ),
                                    "fix_hint": (
                                        "Re-run `agent-do design audit` once the vision provider responds, "
                                        "or pass `--no-vision` explicitly only when offline audit is intended."
                                    ),
                                }
                            )
                elif vision_report.get("status") == "error":
                    raw_defects.append(
                        {
                            "rule_id": "vision-pass-failed",
                            "category": "vision",
                            "severity": "error",
                            "route": base_url,
                            "viewport": "vision",
                            "selector": "document",
                            "source": None,
                            "component": None,
                            "rect": None,
                            "measured": {
                                "reason": vision_report.get("reason", "vision_error")
                            },
                            "message": (
                                f"Pass 1 spatial vision critique failed after retry: "
                                f"{vision_report.get('reason', 'unknown error')}."
                            ),
                            "fix_hint": (
                                "Re-run `agent-do design audit` once the vision provider responds, "
                                "or pass `--no-vision` explicitly only when offline audit is intended."
                            ),
                        }
                    )

            # Pass 3: Pixel-to-Source Fusion (box_2d -> Pass 2 element_index IoU + center containment)
            if vision_report.get("findings"):
                default_key = next(iter(element_indices.keys()), None)
                for vf in vision_report["findings"]:
                    vp_str = str(vf.get("viewport") or "")
                    vf_route = str(vf.get("route") or "")
                    matched_key = None
                    if vf_route and (vf_route, vp_str) in element_indices:
                        matched_key = (vf_route, vp_str)
                    if matched_key is None and vf_route:
                        matched_key = next(
                            (k for k in element_indices if k[0] == vf_route),
                            None,
                        )
                    if matched_key is None:
                        matched_key = next(
                            (k for k in element_indices if k[1] == vp_str),
                            default_key,
                        )
                    if matched_key is None:
                        continue
                    el_idx, vp_dims = element_indices[matched_key]
                    for fused_item in fuse_vision_findings_to_elements(
                        [vf], el_idx, vp_dims
                    ):
                        raw_defects.append({**fused_item, "route": matched_key[0]})

        finally:
            try:
                browser.close()
            except (DesignError, OSError):
                pass

    if spec_info and spec_info["defects"]:
        for sd in spec_info["defects"]:
            raw_defects.append(
                {
                    "rule_id": sd["rule_id"],
                    "category": sd["category"],
                    "severity": sd["severity"],
                    "route": base_url,
                    "viewport": "DESIGN.md",
                    "selector": "DESIGN.md",
                    "source": f"{sd['file']}:{sd['line']}",
                    "component": None,
                    "rect": None,
                    "measured": {},
                    "message": sd["message"],
                    "fix_hint": sd["fix_hint"],
                }
            )

    if bolder_result is not None and not bolder_result.get("passed"):
        raw_defects.append(
            {
                "rule_id": "bolder-skeleton-flat",
                "category": "bolder",
                "severity": "warning",
                "route": base_url,
                "viewport": "desktop",
                "selector": bolder_result.get("selector", "section"),
                "source": None,
                "component": None,
                "rect": None,
                "measured": bolder_result.get("metrics") or {},
                "message": " ".join(bolder_result.get("conviction_gaps") or []),
                "fix_hint": bolder_result.get("recommendation")
                or "Amplify focal contrast using DESIGN.md tokens.",
            }
        )

    surgical_defects = _deduplicate_surgical_defects(raw_defects)
    error_count = sum(1 for d in surgical_defects if d.get("severity") == "error")
    warning_count = sum(1 for d in surgical_defects if d.get("severity") == "warning")
    clean = error_count == 0
    vp_strings = [f"{w}x{h}" for w, h in primary_viewports]

    receipt_path = write_audit_receipt(
        clean=clean,
        target=raw_url,
        routes=route_urls,
        viewports=vp_strings,
        error_count=error_count,
        warning_count=warning_count,
        cwd=Path.cwd(),
    )

    report = {
        "mode": "live",
        "clean": clean,
        "target": raw_url,
        "resolved_base_url": base_url,
        "routes": route_urls,
        "viewports": vp_strings,
        "sanity_viewport": f"{NARROW_SANITY_VIEWPORT[0]}x{NARROW_SANITY_VIEWPORT[1]}",
        "rules_checked": PROBE_RULE_COUNT,
        "probe_sha256": probe_sha,
        "design_md": str(located_design) if located_design else None,
        "error_count": error_count,
        "warning_count": warning_count,
        "vision": vision_report,
        "viewport_runs": viewport_runs,
        "defects": surgical_defects,
        "receipt_path": str(receipt_path),
    }
    if bolder_result is not None:
        report["bolder_skeleton"] = bolder_result

    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
    else:
        print(_format_human_live(report))
    return 0 if clean else 1

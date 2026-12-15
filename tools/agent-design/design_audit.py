"""Stateless 2-tier design invariant audit engine (`agent-do design audit`).

Tier 1 (`--fast <files...>`): <100ms zero-browser DESIGN.md token/contrast validator
and source anti-slop scanner (Wave-1/2/3 visual tells, Craft Rule 1 static card-itis,
Craft Rule 3 motion violations, placeholder media, and AI copy clichés).

Tier 2 (`<url|html>`): Single-session headless responsive audit across 375x812,
768x1024, 1440x900 (+ 320x812 narrow overflow walk):
  - Pass 1: Unanchored Gemini 4 Neon spatial vision critique (`box_2d` 0..1000)
            evaluated BEFORE Pass 2 lint hits so taste critique stays unbiased.
  - Pass 2: 63-rule rendered DOM physics, line-box math, offscreen-<canvas> backdrop
            contrast, and Nano Banana RGBA foreground-plate occlusion probe.
  - Pass 3: Pixel-to-source IoU + center-containment fusion against Pass 2's
            4-tier `element_index`, P0-P3 surgical deduplication, and atomic
            Stop-gate receipt at `~/.agent-do/design/receipts/<session_key>.json`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any
from urllib.parse import urljoin, urlparse

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - bare system Python fallback
    yaml = None

from design_browser import Browser, DesignError, PageNotReady, settle_options

TOOL_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOL_DIR.parent.parent
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

import touch_ledger  # noqa: E402

PROBE_PATH = TOOL_DIR / "audit-probe.js"
PROBE_RULE_COUNT = 63

# DTCG curly token reference cycle ceiling matching @google/design.md v0.5.0 spec.
DTCG_REF_RESOLUTION_CEILING = 10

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
            "enum": ["authored", "generic", "slop"],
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


# ─── Color & DESIGN.md Offline Parser ────────────────────────────────────────


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _linear_to_srgb_byte(channel: float) -> int:
    c = _clamp01(channel)
    s = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return round(_clamp01(s) * 255)


def _oklab_to_rgb(L: float, a: float, b: float) -> tuple[int, int, int]:
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l_lin = l_ * l_ * l_
    m_lin = m_ * m_ * m_
    s_lin = s_ * s_ * s_
    r = +4.0767416621 * l_lin - 3.3077115913 * m_lin + 0.2309699292 * s_lin
    g = -1.2684380046 * l_lin + 2.6097574011 * m_lin - 0.3413193965 * s_lin
    bl = -0.0041960863 * l_lin - 0.7034186147 * m_lin + 1.7076147010 * s_lin
    return (_linear_to_srgb_byte(r), _linear_to_srgb_byte(g), _linear_to_srgb_byte(bl))


def parse_css_color_rgb(raw: str) -> tuple[int, int, int] | None:
    """Convert Hex, rgb(), hsl(), oklch(), or oklab() token strings to sRGB (0..255)."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    hex_m = re.fullmatch(r"#([0-9a-fA-F]{3,8})", text)
    if hex_m:
        h = hex_m.group(1)
        if len(h) in (3, 4):
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
        if len(h) in (6, 8):
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    rgb_m = re.fullmatch(r"rgba?\(([^)]+)\)", text, re.I)
    if rgb_m:
        parts = re.split(r"[\s,/]+", rgb_m.group(1).strip())
        if len(parts) >= 3:
            try:
                vals = [
                    round(_clamp01(float(p[:-1]) / 100.0) * 255)
                    if p.endswith("%")
                    else round(max(0.0, min(255.0, float(p))))
                    for p in parts[:3]
                ]
                return (vals[0], vals[1], vals[2])
            except ValueError:
                return None
    hsl_m = re.fullmatch(r"hsla?\(([^)]+)\)", text, re.I)
    if hsl_m:
        parts = re.split(r"[\s,/]+", hsl_m.group(1).strip())
        if len(parts) >= 3:
            try:
                hue = (
                    float(re.sub(r"[a-z%]+$", "", parts[0], flags=re.I)) % 360.0
                ) / 360.0
                sat = _clamp01(float(parts[1].rstrip("%")) / 100.0)
                lig = _clamp01(float(parts[2].rstrip("%")) / 100.0)
                if sat == 0:
                    b_val = round(lig * 255)
                    return (b_val, b_val, b_val)
                q = lig * (1 + sat) if lig < 0.5 else lig + sat - lig * sat
                p = 2 * lig - q

                def _h2rgb(t: float) -> float:
                    t = t % 1.0
                    if t < 1 / 6:
                        return p + (q - p) * 6 * t
                    if t < 1 / 2:
                        return q
                    if t < 2 / 3:
                        return p + (q - p) * (2 / 3 - t) * 6
                    return p

                return (
                    round(_h2rgb(hue + 1 / 3) * 255),
                    round(_h2rgb(hue) * 255),
                    round(_h2rgb(hue - 1 / 3) * 255),
                )
            except ValueError:
                return None
    oklch_m = re.fullmatch(r"oklch\(([^)]+)\)", text, re.I)
    if oklch_m:
        body = oklch_m.group(1).split("/")[0].strip()
        parts = body.split()
        if len(parts) >= 3:
            try:
                L = (
                    float(parts[0][:-1]) / 100.0
                    if parts[0].endswith("%")
                    else float(parts[0])
                )
                C = (
                    float(parts[1][:-1]) / 100.0 * 0.4
                    if parts[1].endswith("%")
                    else float(parts[1])
                )
                h_str = parts[2].lower()
                if h_str.endswith("rad"):
                    deg = float(h_str[:-3]) * 180.0 / math.pi
                elif h_str.endswith("turn"):
                    deg = float(h_str[:-4]) * 360.0
                elif h_str.endswith("deg"):
                    deg = float(h_str[:-3])
                else:
                    deg = float(h_str)
                rad = math.radians(deg)
                return _oklab_to_rgb(L, C * math.cos(rad), C * math.sin(rad))
            except ValueError:
                return None
    oklab_m = re.fullmatch(r"oklab\(([^)]+)\)", text, re.I)
    if oklab_m:
        body = oklab_m.group(1).split("/")[0].strip()
        parts = body.split()
        if len(parts) >= 3:
            try:
                L = (
                    float(parts[0][:-1]) / 100.0
                    if parts[0].endswith("%")
                    else float(parts[0])
                )
                a = float(parts[1])
                b = float(parts[2])
                return _oklab_to_rgb(L, a, b)
            except ValueError:
                return None
    return None


def wcag_contrast(rgb_a: tuple[int, int, int], rgb_b: tuple[int, int, int]) -> float:
    def _lum(rgb: tuple[int, int, int]) -> float:
        chans = []
        for v in rgb:
            s = _clamp01(v / 255.0)
            chans.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
        return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]

    la, lb = _lum(rgb_a), _lum(rgb_b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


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


def _resolve_dtcg_ref(val: Any, root_doc: dict[str, Any]) -> tuple[Any, bool]:
    cur = val
    for _ in range(DTCG_REF_RESOLUTION_CEILING):
        if not isinstance(cur, str):
            return cur, True
        m = re.fullmatch(r"\{([A-Za-z0-9_.-]+)\}", cur.strip())
        if not m:
            return cur, True
        node: Any = root_doc
        for part in m.group(1).split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return cur, False
        cur = node
    return cur, False


def _stdlib_parse_yaml_block(block: str) -> dict[str, Any]:
    """Minimal indentation-aware YAML mapping parser for bare system Python without PyYAML."""

    def _scalar(raw: str) -> Any:
        val = raw.strip()
        if not val or val in {"~", "null", "None"}:
            return None
        if val in {"true", "True"}:
            return True
        if val in {"false", "False"}:
            return False
        if (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            return val[1:-1]
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            return (
                [_scalar(item) for item in inner.split(",") if item.strip()]
                if inner
                else []
            )
        if val.startswith("{") and val.endswith("}"):
            inner = val[1:-1].strip()
            out: dict[str, Any] = {}
            if inner:
                for pair in inner.split(","):
                    if ":" in pair:
                        pk, pv = pair.split(":", 1)
                        out[pk.strip().strip("\"'")] = _scalar(pv)
            return out
        if re.fullmatch(r"-?\d+", val):
            return int(val)
        if re.fullmatch(r"-?\d+\.\d+", val):
            return float(val)
        return val

    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw_line in block.splitlines():
        # Strip unquoted trailing comments
        in_q: str | None = None
        clean_chars: list[str] = []
        for ch in raw_line:
            if ch in {'"', "'"}:
                if in_q == ch:
                    in_q = None
                elif in_q is None:
                    in_q = ch
            elif ch == "#" and in_q is None:
                break
            clean_chars.append(ch)
        line = "".join(clean_chars).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if ":" not in stripped or stripped.startswith("- "):
            continue
        key_part, val_part = stripped.split(":", 1)
        key = key_part.strip().strip("\"'")
        if not key:
            continue
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not val_part.strip():
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _scalar(val_part)
    return root


def load_design_spec(path: Path) -> dict[str, Any]:
    """Parse DESIGN.md frontmatter/YAML blocks, validate token/contrast rules, and extract probe config."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    merged: dict[str, Any] = {}
    defects: list[dict[str, Any]] = []

    fm_match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", raw, re.S)
    body_md = raw[fm_match.end() :] if fm_match else raw
    yaml_blocks: list[str] = []
    if fm_match:
        yaml_blocks.append(fm_match.group(1))
    yaml_blocks.extend(re.findall(r"```ya?ml\s*\n(.*?)```", body_md, re.S))

    for block in yaml_blocks:
        try:
            loaded = (
                yaml.safe_load(block)
                if yaml is not None
                else _stdlib_parse_yaml_block(block)
            )
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    if isinstance(v, dict) and isinstance(merged.get(k), dict):
                        merged[k] = {**merged[k], **v}
                    else:
                        merged[k] = v
        except Exception as exc:
            defects.append(
                {
                    "file": str(path),
                    "line": 1,
                    "column": 1,
                    "rule_id": "design-md-yaml",
                    "category": "quality",
                    "severity": "error",
                    "snippet": str(exc).splitlines()[0][:SNIPPET_PREVIEW_CHARS],
                    "message": "Invalid YAML token block in DESIGN.md.",
                    "fix_hint": "Fix YAML syntax in DESIGN.md or re-run 'agent-do design init --lint'.",
                }
            )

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

    if yaml_blocks:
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

    resolved_colors: dict[str, str] = {}
    resolved_rgbs: dict[str, tuple[int, int, int]] = {}
    for cname, cval in colors_raw.items():
        if isinstance(cval, dict) and "$value" in cval:
            cval = cval["$value"]
        final_val, ok = _resolve_dtcg_ref(cval, merged)
        if not ok:
            defects.append(
                {
                    "file": str(path),
                    "line": 1,
                    "column": 1,
                    "rule_id": "broken-ref",
                    "category": "quality",
                    "severity": "error",
                    "snippet": f"colors.{cname}: {cval}",
                    "message": f"Unresolved DTCG token reference '{cval}' in DESIGN.md.",
                    "fix_hint": "Point curly reference {colors.*} at an existing token in DESIGN.md.",
                }
            )
            continue
        if isinstance(final_val, str):
            resolved_colors[str(cname)] = final_val
            rgb = parse_css_color_rgb(final_val)
            if rgb is not None:
                resolved_rgbs[str(cname)] = rgb

    # Check surface vs on-surface & component backgroundColor vs textColor WCAG AA 4.5:1
    pair_checks: list[tuple[str, Any, Any]] = []
    if "surface" in colors_raw and "on-surface" in colors_raw:
        pair_checks.append(
            ("colors.surface/on-surface", "{colors.surface}", "{colors.on-surface}")
        )
    for comp_name, comp_cfg in comp_raw.items():
        if (
            isinstance(comp_cfg, dict)
            and "backgroundColor" in comp_cfg
            and "textColor" in comp_cfg
        ):
            pair_checks.append(
                (
                    f"components.{comp_name}",
                    comp_cfg["backgroundColor"],
                    comp_cfg["textColor"],
                )
            )

    for label, bg_ref, fg_ref in pair_checks:
        bg_val, bg_ok = _resolve_dtcg_ref(bg_ref, merged)
        fg_val, fg_ok = _resolve_dtcg_ref(fg_ref, merged)
        if not bg_ok or not fg_ok:
            defects.append(
                {
                    "file": str(path),
                    "line": 1,
                    "column": 1,
                    "rule_id": "broken-ref",
                    "category": "quality",
                    "severity": "error",
                    "snippet": f"{label}: {bg_ref} / {fg_ref}",
                    "message": f"Component '{label}' references a missing DESIGN.md token.",
                    "fix_hint": "Fix {colors.*} reference in DESIGN.md components block.",
                }
            )
            continue
        bg_rgb = parse_css_color_rgb(str(bg_val))
        fg_rgb = parse_css_color_rgb(str(fg_val))
        if bg_rgb and fg_rgb:
            ratio = wcag_contrast(bg_rgb, fg_rgb)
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
    for role_cfg in typo_raw.values():
        if isinstance(role_cfg, dict):
            fam, ok = _resolve_dtcg_ref(role_cfg.get("fontFamily"), merged)
            if ok and isinstance(fam, str) and fam.strip():
                fonts.append(fam.strip())
            fsize, ok_s = _resolve_dtcg_ref(role_cfg.get("fontSize"), merged)
            if ok_s and isinstance(fsize, str) and fsize.strip():
                font_sizes.append(fsize.strip())

    radii: list[str] = []
    for rval in rounded_raw.values():
        if isinstance(rval, dict) and "$value" in rval:
            rval = rval["$value"]
        res_r, ok = _resolve_dtcg_ref(rval, merged)
        if ok and isinstance(res_r, (str, int, float)):
            radii.append(str(res_r))

    copy_match = re.search(
        r"^##\s+(?:Voice\s*&\s*Content\s*Strategy|Copy|Approved\s*Copy)\b[^\n]*\n(.*?)(?=^##\s+|\Z)",
        body_md,
        re.M | re.S | re.I,
    )
    design_copy = copy_match.group(1).strip() if copy_match else body_md.strip()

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
        "summary": "\n".join(line for line in summary_lines if line),
    }


# ─── Tier 1: Sub-100ms Fast Static Source Scanner (`--fast`) ─────────────────

SLOP_CREAM_HEX_RE = re.compile(r"#(?:faf8f5|fbf9f5|f9f6f0|fcfbf7)\b", re.I)
SLOP_PURPLE_HEX_RE = re.compile(
    r"#(?:6366f1|8b5cf6|7c3aed|a855f7|4f46e5|9333ea)\b", re.I
)
SLOP_PURPLE_TW_RE = re.compile(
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
    """Run <100ms offline token/contrast and anti-slop scan on source files."""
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

        # 1. Cream Wave-2 hex & Purple Wave-1 hex/Tailwind
        # Warm cream (#FAF8F5) is close in Euclidean sRGB to pure white (#FFFFFF, distSq=174),
        # so it is only approved if DESIGN.md explicitly declared a warm cream token (R > G >= B, R-B >= 4).
        has_approved_cream = any(
            a[0] >= 244 and a[0] > a[1] and a[1] >= a[2] and (a[0] - a[2]) >= 4
            for a in approved_rgbs
        )
        for m in SLOP_CREAM_HEX_RE.finditer(text):
            rgb = parse_css_color_rgb(m.group(0))
            if not (
                has_approved_cream
                and rgb
                and _rgb_near_approved(rgb, approved_rgbs, tol_sq=64)
            ):
                _emit(
                    m.start(),
                    "cream-palette",
                    "slop",
                    "error",
                    f"Hardcoded warm cream hex '{m.group(0)}' is the default Wave-2 AI editorial reflex.",
                    "Replace raw hex with var(--color-surface) locked by 'agent-do design init'.",
                )

        for m in SLOP_PURPLE_HEX_RE.finditer(text):
            rgb = parse_css_color_rgb(m.group(0))
            if not (rgb and _rgb_near_approved(rgb, approved_rgbs)):
                _emit(
                    m.start(),
                    "ai-color-palette",
                    "slop",
                    "error",
                    f"Unapproved purple/indigo hex '{m.group(0)}' is a Wave-1 AI SaaS tell.",
                    "Bind accent colors to var(--color-primary) from DESIGN.md.",
                )

        for m in SLOP_PURPLE_TW_RE.finditer(text):
            if not any(
                rgb_item[2] > rgb_item[1] + 40 and rgb_item[0] > 70
                for rgb_item in approved_rgbs
            ):
                _emit(
                    m.start(),
                    "ai-color-palette",
                    "slop",
                    "error",
                    f"Unapproved purple/violet Tailwind class '{m.group(0)}' is a Wave-1 AI palette tell.",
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
                    if SLOP_CREAM_HEX_RE.fullmatch(hx) or SLOP_PURPLE_HEX_RE.fullmatch(
                        hx
                    ):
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
                "slop",
                "error",
                "Gradient-clipped text is a Wave-1 AI landing-page cliché.",
                "Use solid high-contrast ink tokens from DESIGN.md.",
            )

        # 4. Craft Rule 1: static card-itis clusters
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
                "slop",
                "error",
                "Static rounded/bordered card cluster violates Craft Rule 1 (cards are for interactive controls only).",
                "Unbox static feature blocks: use a 12-col or 70/30 grid divided by 1px var(--color-rule) hairlines and typographic hierarchy.",
            )

        # 5. Craft Rule 3: transition-all, sluggish duration, scroll-fade spam
        for m in TRANSITION_ALL_RE.finditer(text):
            _emit(
                m.start(),
                "transition-all",
                "slop",
                "error",
                f"'{m.group(0)}' violates Craft Rule 3 by animating layout geometry indiscriminately.",
                "Specify exact paint/compositor properties (e.g. transition-colors duration-150 or transition: background-color 160ms).",
            )

        for m in SLOW_DURATION_RE.finditer(text):
            _emit(
                m.start(),
                "motion-duration-bounds",
                "slop",
                "error",
                f"Sluggish UI transition '{m.group(0).strip()}' exceeds Craft Rule 3's 240ms ceiling.",
                "Keep UI state transitions crisp between 150ms and 220ms.",
            )

        for m in SCROLL_FADE_RE.finditer(text):
            _emit(
                m.start(),
                "scroll-fade-spam",
                "slop",
                "error",
                f"Scroll-reveal fade wrapper ('{m.group(0).strip()}') violates Craft Rule 3 and hides content at rest.",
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
                    "slop",
                    "error",
                    f"Single italic emphasis word ('{phrase}') inside <h1> is a Wave-2 AI editorial cliché.",
                    "Set the display heading in one unified typographic voice without single-word italic ornament.",
                )

        for m in EYEBROW_PILL_BEFORE_H1_RE.finditer(text):
            _emit(
                m.start(),
                "hero-eyebrow-chip",
                "slop",
                "error",
                "Uppercase rounded-full eyebrow pill directly above <h1> is a stock AI hero template tell.",
                "Remove the pill wrapper above <h1>; lead directly with the display headline or a hairlined index row.",
            )

        # 8. Overused display font without DESIGN.md lock
        for m in OVERUSED_FONT_SRC_RE.finditer(text):
            raw_font = (m.group(1) or m.group(2) or "").replace("_", " ").strip()
            if raw_font.lower() not in approved_fonts:
                _emit(
                    m.start(),
                    "overused-font",
                    "slop",
                    "warning",
                    f"Default font '{raw_font}' used without an explicit lock in DESIGN.md.",
                    "Use the variable display/body font pairing locked in DESIGN.md.",
                )

        # 9. AI marketing aphorisms & buzzwords
        if suffix in {".tsx", ".jsx", ".vue", ".svelte", ".astro", ".html", ".htm"}:
            for m in APHORISM_COPY_RE.finditer(text):
                _emit(
                    m.start(),
                    "aphoristic-cadence",
                    "slop",
                    "warning",
                    f"AI copywriting tic ('{m.group(0)}') detected.",
                    "Replace 'Not X. Just Y.' cadence with specific domain nouns and verifiable product facts.",
                )
            for m in BUZZWORD_COPY_RE.finditer(text):
                word = m.group(1) or m.group(2) or m.group(0)
                _emit(
                    m.start(),
                    "marketing-buzzword",
                    "slop",
                    "warning",
                    f"Generic AI marketing buzzword ('{word}') weakens domain authenticity.",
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


# ─── Pass 1 & Pass 3: Unanchored Gemini 4 Spatial Vision + IoU Source Join ───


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


def run_spatial_vision_pass(
    screenshots: list[dict[str, Any]],
    design_summary: str,
) -> dict[str, Any]:
    """Pass 1: Unanchored Gemini 4 Neon spatial vision critique BEFORE Pass 2 lint bias."""
    import ai_router

    if not ai_router.ai_requested("AGENT_DO_DESIGN_VISION"):
        return {
            "status": "skipped",
            "reason": "no_credentials",
            "findings": [],
        }

    vp_labels = ", ".join(s["viewport"] for s in screenshots)
    system_prompt = (
        "You are a senior human Art Director and perceptual UI physicist performing an "
        "UNANCHORED Pass-1 visual critique across responsive viewports ("
        + vp_labels
        + "). Evaluate holistic Design Specificity (authored for this domain vs interchangeable "
        "AI template slop) and pinpoint concrete perceptual defects that only eyes see: "
        "optical crowding, text colliding with foreground cutout subjects or SVG illustrations, "
        "awkward baseline/grid misalignment, visual hierarchy inversion, or broken mobile stacking. "
        "Return strict JSON matching the schema with normalized 0..1000 box_2d: [ymin, xmin, ymax, xmax] "
        "coordinates in the named viewport screenshot."
    )
    user_prompt = (
        "DESIGN.md context:\n"
        + (
            design_summary
            or "(No DESIGN.md present; judge domain specificity and craft from first principles.)"
        )
        + "\n\nAttached screenshots in order:\n"
        + "\n".join(
            f"{idx + 1}. viewport={s['viewport']} route={s['route']}"
            for idx, s in enumerate(screenshots)
        )
    )

    try:
        response = ai_router.llm_call(
            "vision",
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            json_schema=VISION_RESPONSE_SCHEMA,
            images=[s["path"] for s in screenshots],
        )
    except RuntimeError as exc:
        if "no configured provider credential" in str(exc):
            return {
                "status": "skipped",
                "reason": "no_credentials",
                "findings": [],
            }
        return {
            "status": "error",
            "reason": str(exc),
            "findings": [],
        }
    except Exception as exc:
        return {
            "status": "error",
            "reason": str(exc),
            "findings": [],
        }

    parsed = ai_router._extract_json(response.text)
    if not isinstance(parsed, dict):
        return {
            "status": "error",
            "reason": "unparseable_vision_json",
            "model": response.model,
            "provider": response.provider,
            "findings": [],
        }

    return {
        "status": "completed",
        "provider": response.provider,
        "model": response.model,
        "specificity_verdict": parsed.get("specificity_verdict", "authored"),
        "specificity_score": parsed.get("specificity_score"),
        "holistic_critique": parsed.get("holistic_critique", ""),
        "findings": parsed.get("findings")
        if isinstance(parsed.get("findings"), list)
        else [],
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
        "rules_checked": PROBE_RULE_COUNT,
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


# ─── Human-Readable Formatter & Entrypoint ───────────────────────────────────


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
        lines.append(f"Skeleton Test ({bs.get('selector')}): {verdict}")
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
    colors_raw = merged.get("colors") if isinstance(merged.get("colors"), dict) else {}
    typo_raw = (
        merged.get("typography") if isinstance(merged.get("typography"), dict) else {}
    )
    rounded_raw = (
        merged.get("rounded") if isinstance(merged.get("rounded"), dict) else {}
    )
    resolved_colors: list[str] = []
    for cval in colors_raw.values():
        if isinstance(cval, dict) and "$value" in cval:
            cval = cval["$value"]
        final_val, ok = _resolve_dtcg_ref(cval, merged)
        if ok and isinstance(final_val, str):
            resolved_colors.append(final_val)
    fonts: list[str] = []
    font_sizes: list[str] = []
    for role_cfg in typo_raw.values():
        if isinstance(role_cfg, dict):
            fam, ok = _resolve_dtcg_ref(role_cfg.get("fontFamily"), merged)
            if ok and isinstance(fam, str) and fam.strip():
                fonts.append(fam.strip())
            fsize, ok_s = _resolve_dtcg_ref(role_cfg.get("fontSize"), merged)
            if ok_s and isinstance(fsize, str) and fsize.strip():
                font_sizes.append(fsize.strip())
    radii: list[str] = []
    for rval in rounded_raw.values():
        if isinstance(rval, dict) and "$value" in rval:
            rval = rval["$value"]
        res_r, ok = _resolve_dtcg_ref(rval, merged)
        if ok and isinstance(res_r, (str, int, float)):
            radii.append(str(res_r))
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
            proto_tokens = _extract_probe_tokens_from_dict(arch)
            if proto_tokens:
                return {**base_config, "designTokens": proto_tokens}
    except (OSError, json.JSONDecodeError):
        pass
    return base_config


def run_audit(args: argparse.Namespace) -> int:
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

            # Pass 1: Unanchored Gemini 4 Neon Spatial Vision (receives ONLY screenshots + DESIGN.md summary, zero Pass 2 lint!)
            if getattr(args, "no_vision", False):
                vision_report: dict[str, Any] = {
                    "status": "skipped",
                    "reason": "no_vision_flag",
                    "findings": [],
                }
            else:
                vision_report = run_spatial_vision_pass(
                    screenshots,
                    spec_info["summary"] if spec_info else "",
                )

            # Pass 3: Pixel-to-Source Fusion (box_2d -> Pass 2 element_index IoU + center containment)
            if vision_report.get("status") == "completed" and vision_report.get(
                "findings"
            ):
                default_key = next(iter(element_indices.keys()), None)
                for vf in vision_report["findings"]:
                    vp_str = str(vf.get("viewport") or "")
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
            except Exception:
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

"""Composable asset foundry for `agent-do design asset` (`svg`, `layers`, `photo`).

Implements three deterministic, fail-closed asset pipelines with zero external
Python imaging dependencies:
1. `svg`    — `gemini-nano-banana-3` `SVG_LAYERING` post-processed with stdlib XML,
              XSS/script/foreignObject rejection, hybrid base64 `<image>` plate
              extraction to local `.webp`/`.png` (<4 KB inline SVG/TSX), semantic
              `<g data-layer="...">` grouping, and perceptual OKLab binding onto
              `DESIGN.md` `var(--color-*)` & `var(--font-*)` custom properties.
2. `layers` — `gemini-nano-banana-3` `LAYER_DECOMPOSITION` verified by a first-principles
              RFC 2083 stdlib PNG decoder across all 5 scanline filters (None, Sub, Up,
              Average, Paeth), enforcing 3..6 pixel-registered plates, >=99.9% opaque
              amodally inpainted Layer 0 background, true RGBA upper cutouts with tight
              normalized `focal_bbox`, and zero-JS CSS scroll/pointer parallax stage.
3. `photo`  — ToS-clean Wikimedia Commons (`CC0`, `Public domain`, `CC-BY`, `CC-BY-SA`)
              high-resolution photography (`width >= 1600`, raster-only, non-diagram)
              or local `--from <dir>` import, converted to `.webp` with sanitized
              attribution metadata (`credits.json`, `<CreditedPhoto />`, `<PhotoCredits />`).
"""

from __future__ import annotations

import argparse
from base64 import b64decode
from dataclasses import dataclass
import hashlib
import html
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import zlib

TOOL_DIR = Path(__file__).resolve().parent
ROOT_DIR = TOOL_DIR.parents[1]
LIB_DIR = ROOT_DIR / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from ai_router import media_call  # noqa: E402
from design_browser import DesignError  # noqa: E402
import quantities  # noqa: E402

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - optional under system python
    yaml = None


SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
WIKIMEDIA_USER_AGENT = (
    "agent-do-design/2.0 (https://github.com/erik/agent-do; design-asset-foundry)"
)
WIKIMEDIA_MIN_WIDTH = 1600

# Perceptual OKLab distance ceiling for binding generated vector fills/strokes
# onto declared DESIGN.md color tokens without distorting unrelated hues.
OKLAB_BIND_DISTANCE = 0.18

_ASPECT_RE = re.compile(r"^(\d+)\s*[:/]\s*(\d+)$")
_DATA_IMAGE_RE = re.compile(
    r"^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)
_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_CSS_VAR_DECL_RE = re.compile(r"(--(?:color|font)-[a-zA-Z0-9_-]+)\s*:\s*([^;}\n]+)")
_DTCG_REF_RE = re.compile(r"^\{([a-zA-Z0-9_.-]+)\}$")

_NAMED_SRGB: dict[str, tuple[float, float, float]] = {
    "black": (0.0, 0.0, 0.0),
    "white": (1.0, 1.0, 1.0),
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 0.50196, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "gray": (0.50196, 0.50196, 0.50196),
    "grey": (0.50196, 0.50196, 0.50196),
}

_NON_BOUNDABLE_PAINTS = {
    "",
    "none",
    "transparent",
    "currentcolor",
    "inherit",
    "initial",
    "unset",
}

_EXCLUDED_WIKIMEDIA_TERMS = (
    "svg",
    "icon",
    "icons",
    "diagram",
    "diagrams",
    "map",
    "maps",
    "locator map",
    "chart",
    "charts",
    "logo",
    "logos",
    "coat of arms",
    "coats of arms",
    "flag",
    "flags",
    "screenshot",
    "screenshots",
    "infographic",
    "clipart",
)

_JSX_ATTR_MAP = {
    "class": "className",
    "for": "htmlFor",
    "stroke-width": "strokeWidth",
    "stroke-linecap": "strokeLinecap",
    "stroke-linejoin": "strokeLinejoin",
    "stroke-dasharray": "strokeDasharray",
    "stroke-dashoffset": "strokeDashoffset",
    "stroke-miterlimit": "strokeMiterlimit",
    "stroke-opacity": "strokeOpacity",
    "fill-opacity": "fillOpacity",
    "fill-rule": "fillRule",
    "clip-path": "clipPath",
    "clip-rule": "clipRule",
    "font-family": "fontFamily",
    "font-size": "fontSize",
    "font-weight": "fontWeight",
    "font-style": "fontStyle",
    "letter-spacing": "letterSpacing",
    "text-anchor": "textAnchor",
    "dominant-baseline": "dominantBaseline",
    "alignment-baseline": "alignmentBaseline",
    "stop-color": "stopColor",
    "stop-opacity": "stopOpacity",
    "flood-color": "floodColor",
    "flood-opacity": "floodOpacity",
    "color-interpolation-filters": "colorInterpolationFilters",
    "preserveaspectratio": "preserveAspectRatio",
    "viewbox": "viewBox",
    "xlink:href": "href",
}


# ── Authority Ceilings ───────────────────────────────────────────────────────


def _nano_banana_limits() -> tuple[int, int, int]:
    """Read published Nano Banana 3 plate and timeout ceilings from models.yaml."""
    min_plates = int(quantities.lookup("google.nano_banana_3.min_plates")["value"])
    max_plates = int(quantities.lookup("google.nano_banana_3.max_plates")["value"])
    timeout_s = int(quantities.lookup("google.nano_banana_3.timeout_s")["value"])
    return min_plates, max_plates, timeout_s


# ── Naming & Aspect Helpers ──────────────────────────────────────────────────


def normalize_aspect(raw: str | None, default: str = "16:9") -> tuple[str, str]:
    """Return `(api_aspect, css_aspect)` such as `('16:9', '16 / 9')`."""
    candidate = (raw or default).strip()
    match = _ASPECT_RE.match(candidate)
    if not match:
        raise DesignError(
            f"invalid_aspect_ratio: expected W:H (e.g. 16:9, 4:3, 1:1), got {candidate!r}"
        )
    w_num, h_num = int(match.group(1)), int(match.group(2))
    if w_num <= 0 or h_num <= 0:
        raise DesignError(
            f"invalid_aspect_ratio: aspect dimensions must be positive, got {candidate!r}"
        )
    return f"{w_num}:{h_num}", f"{w_num} / {h_num}"


def slugify(text: str, fallback: str = "visual-asset") -> str:
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    filtered = [
        tok
        for tok in tokens
        if tok not in {"the", "and", "with", "for", "from", "into"}
    ]
    chosen = (filtered or tokens)[:4]
    slug = "-".join(chosen).strip("-")
    return slug or fallback


def _is_temp_or_generic_dir(name: str) -> bool:
    lowered = name.lower()
    if lowered in {
        "",
        ".",
        "..",
        "out",
        "output",
        "public",
        "assets",
        "visuals",
        "images",
        "img",
        "src",
    }:
        return True
    return bool(re.match(r"^tmp[a-z0-9_]{5,}$", lowered))


def derive_asset_identity(
    query: str, out_dir: Path | None, kind_suffix: str = ""
) -> tuple[Path, str, str]:
    """Resolve `(target_dir, slug, ComponentName)` deterministically."""
    query_slug = slugify(query, fallback=f"design-{kind_suffix or 'asset'}")
    if out_dir is None:
        slug = query_slug
        target_dir = Path("public") / "visuals" / slug
    else:
        target_dir = Path(out_dir)
        dir_name = target_dir.name
        if _is_temp_or_generic_dir(dir_name):
            slug = query_slug
        else:
            slug = slugify(dir_name, fallback=query_slug)
    words = [part.capitalize() for part in re.split(r"[-_]+", slug) if part]
    component = "".join(words) or "VisualAsset"
    if not component[0].isalpha():
        component = "Asset" + component
    return target_dir, slug, component


def public_src_prefix(out_dir: Path) -> str:
    """Compute browser-ready `src` prefix (`/visuals/...` under `public/`, else `.`)."""
    parts = list(out_dir.parts)
    if "public" in parts:
        idx = len(parts) - 1 - parts[::-1].index("public")
        rel = "/".join(parts[idx + 1 :])
        return f"/{rel}" if rel else ""
    return "."


# ── Color Math (sRGB / HSL / OKLab / OKLCH -> Perceptual OKLab) ──────────────


def _srgb_channel_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def srgb_to_oklab(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert normalized sRGB `[0..1]` to Björn Ottosson OKLab `(L, a, b)`."""
    rl = _srgb_channel_to_linear(r)
    gl = _srgb_channel_to_linear(g)
    bl = _srgb_channel_to_linear(b)

    l_lms = 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl
    m_lms = 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl
    s_lms = 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl

    l_c = l_lms ** (1.0 / 3.0) if l_lms > 0.0 else 0.0
    m_c = m_lms ** (1.0 / 3.0) if m_lms > 0.0 else 0.0
    s_c = s_lms ** (1.0 / 3.0) if s_lms > 0.0 else 0.0

    L = 0.2104542553 * l_c + 0.7936177850 * m_c - 0.0040720468 * s_c
    a = 1.9779984951 * l_c - 2.4285922050 * m_c + 0.4505937099 * s_c
    b_val = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.8086757660 * s_c
    return (L, a, b_val)


def _parse_hue_radians(token: str) -> float:
    raw = token.strip().lower()
    if raw.endswith("turn"):
        return float(raw[:-4]) * 2.0 * math.pi
    if raw.endswith("rad"):
        return float(raw[:-3])
    if raw.endswith("grad"):
        return float(raw[:-4]) * 0.9 * (math.pi / 180.0)
    if raw.endswith("deg"):
        return float(raw[:-3]) * (math.pi / 180.0)
    return float(raw) * (math.pi / 180.0)


def parse_color_to_oklab(value: str) -> tuple[float, float, float] | None:
    """Parse CSS `#hex`, `rgb()`, `hsl()`, `oklab()`, or `oklch()` into OKLab `(L, a, b)`."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lower = text.lower()
    if lower in _NON_BOUNDABLE_PAINTS or lower.startswith(("url(", "var(")):
        return None
    if lower in _NAMED_SRGB:
        return srgb_to_oklab(*_NAMED_SRGB[lower])

    hex_match = _HEX_COLOR_RE.match(text)
    if hex_match:
        digits = hex_match.group(1)
        if len(digits) in (3, 4):
            r = int(digits[0] * 2, 16) / 255.0
            g = int(digits[1] * 2, 16) / 255.0
            b = int(digits[2] * 2, 16) / 255.0
            if len(digits) == 4 and int(digits[3] * 2, 16) == 0:
                return None
            return srgb_to_oklab(r, g, b)
        r = int(digits[0:2], 16) / 255.0
        g = int(digits[2:4], 16) / 255.0
        b = int(digits[4:6], 16) / 255.0
        if len(digits) == 8 and int(digits[6:8], 16) == 0:
            return None
        return srgb_to_oklab(r, g, b)

    try:
        if lower.startswith(("rgb(", "rgba(")):
            inner = text[text.index("(") + 1 : text.rindex(")")].split("/")[0]
            parts = [p for p in re.split(r"[\s,]+", inner.strip()) if p][:3]
            if len(parts) != 3:
                return None
            channels = [
                (float(p[:-1]) / 100.0) if p.endswith("%") else (float(p) / 255.0)
                for p in parts
            ]
            return srgb_to_oklab(channels[0], channels[1], channels[2])

        if lower.startswith(("hsl(", "hsla(")):
            inner = text[text.index("(") + 1 : text.rindex(")")].split("/")[0]
            parts = [p for p in re.split(r"[\s,]+", inner.strip()) if p][:3]
            if len(parts) != 3:
                return None
            h_deg = (_parse_hue_radians(parts[0]) * 180.0 / math.pi) % 360.0
            s_val = max(0.0, min(1.0, float(parts[1].rstrip("%")) / 100.0))
            l_val = max(0.0, min(1.0, float(parts[2].rstrip("%")) / 100.0))
            c = (1.0 - abs(2.0 * l_val - 1.0)) * s_val
            x = c * (1.0 - abs(((h_deg / 60.0) % 2.0) - 1.0))
            m = l_val - c / 2.0
            idx = int(h_deg // 60.0) % 6
            rgb_table = [
                (c, x, 0.0),
                (x, c, 0.0),
                (0.0, c, x),
                (0.0, x, c),
                (x, 0.0, c),
                (c, 0.0, x),
            ]
            r0, g0, b0 = rgb_table[idx]
            return srgb_to_oklab(r0 + m, g0 + m, b0 + m)

        if lower.startswith("oklab("):
            inner = text[text.index("(") + 1 : text.rindex(")")].split("/")[0]
            parts = [p for p in re.split(r"[\s,]+", inner.strip()) if p]
            if len(parts) != 3:
                return None
            L = (
                float(parts[0][:-1]) / 100.0
                if parts[0].endswith("%")
                else float(parts[0])
            )
            a = (
                float(parts[1][:-1]) * 0.4 / 100.0
                if parts[1].endswith("%")
                else float(parts[1])
            )
            b_val = (
                float(parts[2][:-1]) * 0.4 / 100.0
                if parts[2].endswith("%")
                else float(parts[2])
            )
            return (L, a, b_val)

        if lower.startswith("oklch("):
            inner = text[text.index("(") + 1 : text.rindex(")")].split("/")[0]
            parts = [p for p in re.split(r"[\s,]+", inner.strip()) if p]
            if len(parts) != 3:
                return None
            L = (
                float(parts[0][:-1]) / 100.0
                if parts[0].endswith("%")
                else float(parts[0])
            )
            C = (
                float(parts[1][:-1]) * 0.4 / 100.0
                if parts[1].endswith("%")
                else float(parts[1])
            )
            H = _parse_hue_radians(parts[2])
            return (L, C * math.cos(H), C * math.sin(H))
    except (ValueError, IndexError):
        return None
    return None


def oklab_distance(
    c1: tuple[float, float, float], c2: tuple[float, float, float]
) -> float:
    return math.sqrt((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2)


# ── Self-Contained DESIGN.md Token Reader ────────────────────────────────────


@dataclass
class DesignTokens:
    colors: dict[
        str, tuple[str, tuple[float, float, float]]
    ]  # css_var -> (raw_value, oklab)
    fonts: dict[
        str, str
    ]  # role ('display'|'body'|'mono') -> css_var ('var(--font-...)')
    font_families: dict[str, str]  # role -> declared font-family string
    source_path: str | None = None


def _parse_yaml_snippet(snippet: str) -> dict[str, Any]:
    if not snippet.strip():
        return {}
    if yaml is not None:
        try:
            loaded = yaml.safe_load(snippet)
            return loaded if isinstance(loaded, dict) else {}
        except Exception:
            pass
    try:
        ruby = subprocess.run(
            [
                "ruby",
                "-ryaml",
                "-rjson",
                "-e",
                "data = YAML.safe_load(STDIN.read, permitted_classes: [Date, Time]) || {}; print JSON.generate(data)",
            ],
            input=snippet,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if ruby.returncode == 0 and ruby.stdout.strip():
            loaded = json.loads(ruby.stdout)
            return loaded if isinstance(loaded, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return _parse_minimal_yaml(snippet)


def _parse_minimal_yaml(snippet: str) -> dict[str, Any]:
    """Indentation-aware fallback reader for simple nested key: value mappings."""
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw_line in snippet.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        key, _, rest = stripped.partition(":")
        key = key.strip().strip("\"'")
        val = rest.strip()
        if " #" in val and not (val.startswith(("'", '"'))):
            val = val.split(" #", 1)[0].strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not val:
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = val.strip("\"'")
    return root


def _extract_scalar_token(node: Any) -> str | None:
    if isinstance(node, str):
        return node.strip()
    if isinstance(node, dict):
        for field in ("$value", "value", "color", "default"):
            if isinstance(node.get(field), str):
                return str(node[field]).strip()
    return None


def _flatten_color_map(node: Any, prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    if not isinstance(node, dict):
        return flat
    scalar = _extract_scalar_token(node)
    if scalar is not None and prefix:
        flat[prefix] = scalar
        return flat
    for raw_key, child in node.items():
        key = str(raw_key).strip().lstrip("$")
        if key in ("type", "description", "extensions"):
            continue
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", key).strip("-").lower()
        if not slug:
            continue
        joined = f"{prefix}-{slug}" if prefix else slug
        child_scalar = _extract_scalar_token(child)
        if child_scalar is not None:
            flat[joined] = child_scalar
        elif isinstance(child, dict):
            flat.update(_flatten_color_map(child, joined))
    return flat


def _resolve_dtcg_value(
    raw: str, lookup_tree: dict[str, Any], flat_colors: dict[str, str]
) -> str:
    current = raw.strip()
    seen: set[str] = set()
    for _ in range(10):
        match = _DTCG_REF_RE.match(current)
        if not match:
            return current
        ref_path = match.group(1)
        if ref_path in seen:
            return current
        seen.add(ref_path)
        node: Any = lookup_tree
        for seg in ref_path.split("."):
            if isinstance(node, dict) and seg in node:
                node = node[seg]
            else:
                node = None
                break
        resolved = _extract_scalar_token(node)
        if resolved is None:
            tail = re.sub(r"^colors?\.", "", ref_path).replace(".", "-").lower()
            resolved = flat_colors.get(tail)
        if not resolved:
            return current
        current = resolved
    return current


def load_design_tokens(design_arg: Path | None = None) -> DesignTokens:
    """Load color and typography tokens from `DESIGN.md` (frontmatter, YAML fences, CSS `:root`)."""
    colors: dict[str, tuple[str, tuple[float, float, float]]] = {}
    fonts: dict[str, str] = {
        "display": "var(--font-display)",
        "body": "var(--font-body)",
        "mono": "var(--font-mono)",
    }
    font_families: dict[str, str] = {}

    candidate_path = Path(design_arg) if design_arg is not None else Path("DESIGN.md")
    if design_arg is not None and not candidate_path.is_file():
        raise DesignError(f"design_file_not_found: {candidate_path}")
    if not candidate_path.is_file():
        return DesignTokens(
            colors=colors, fonts=fonts, font_families=font_families, source_path=None
        )

    text = candidate_path.read_text(encoding="utf-8")
    merged_spec: dict[str, Any] = {}

    if text.startswith("---"):
        end_idx = text.find("\n---", 3)
        if end_idx != -1:
            merged_spec.update(_parse_yaml_snippet(text[3:end_idx]))

    for fence in re.finditer(
        r"```(?:yaml|yml)\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE
    ):
        parsed = _parse_yaml_snippet(fence.group(1))
        for k, v in parsed.items():
            if isinstance(v, dict) and isinstance(merged_spec.get(k), dict):
                merged_spec[k] = {**merged_spec[k], **v}
            else:
                merged_spec[k] = v

    raw_colors = _flatten_color_map(merged_spec.get("colors") or {})
    for slug, raw_val in raw_colors.items():
        resolved = _resolve_dtcg_value(raw_val, merged_spec, raw_colors)
        oklab = parse_color_to_oklab(resolved)
        if oklab is not None:
            var_name = slug if slug.startswith("--color-") else f"--color-{slug}"
            colors[var_name] = (resolved, oklab)

    typo = merged_spec.get("typography")
    if isinstance(typo, dict):
        for key, entry in typo.items():
            key_low = str(key).lower()
            family: str | None = None
            if isinstance(entry, str):
                family = entry.strip()
            elif isinstance(entry, dict):
                for fam_field in (
                    "fontFamily",
                    "font-family",
                    "family",
                    "$value",
                    "value",
                ):
                    if isinstance(entry.get(fam_field), str):
                        family = str(entry[fam_field]).strip()
                        break
            if not family:
                continue
            if any(tok in key_low for tok in ("mono", "code", "numeral", "data")):
                font_families.setdefault("mono", family)
            elif any(
                tok in key_low
                for tok in ("display", "headline", "hero", "title", "heading")
            ):
                font_families.setdefault("display", family)
            elif any(tok in key_low for tok in ("body", "sans", "prose", "copy", "ui")):
                font_families.setdefault("body", family)

    css_sources = [text]
    sibling_tokens_css = candidate_path.parent / ".design" / "tokens.css"
    if sibling_tokens_css.is_file():
        css_sources.append(sibling_tokens_css.read_text(encoding="utf-8"))

    for css_blob in css_sources:
        for var_name, raw_val in _CSS_VAR_DECL_RE.findall(css_blob):
            cleaned = raw_val.strip()
            if var_name.startswith("--color-"):
                oklab = parse_color_to_oklab(cleaned)
                if oklab is not None and var_name not in colors:
                    colors[var_name] = (cleaned, oklab)
            elif var_name.startswith("--font-"):
                role_hint = var_name.removeprefix("--font-").lower()
                if "mono" in role_hint or "code" in role_hint:
                    fonts["mono"] = f"var({var_name})"
                    font_families.setdefault("mono", cleaned)
                elif (
                    "display" in role_hint
                    or "heading" in role_hint
                    or "serif" in role_hint
                ):
                    fonts["display"] = f"var({var_name})"
                    font_families.setdefault("display", cleaned)
                elif role_hint in ("body", "sans", "base"):
                    fonts["body"] = f"var({var_name})"
                    font_families.setdefault("body", cleaned)

    return DesignTokens(
        colors=colors,
        fonts=fonts,
        font_families=font_families,
        source_path=str(candidate_path),
    )


def match_nearest_color_token(
    raw_color: str,
    tokens: DesignTokens,
    max_distance: float = OKLAB_BIND_DISTANCE,
) -> tuple[str, str, float] | None:
    """Match a vector color to `(css_var_expr, matched_var_name, oklab_dist)` if within threshold."""
    if not tokens.colors:
        return None
    target_lab = parse_color_to_oklab(raw_color)
    if target_lab is None:
        return None
    best_var: str | None = None
    best_dist = float("inf")
    for var_name, (_raw, lab) in tokens.colors.items():
        dist = oklab_distance(target_lab, lab)
        if dist < best_dist:
            best_dist = dist
            best_var = var_name
    if best_var is None or best_dist > max_distance:
        return None
    return (f"var({best_var})", best_var, round(best_dist, 4))


# ── First-Principles Stdlib PNG Decoder & Raster Header Inspector ────────────


@dataclass
class PngInspection:
    width: int
    height: int
    bit_depth: int
    color_type: int
    opaque_pixels: int
    transparent_pixels: int
    active_pixels: int
    opaque_ratio: float
    transparent_ratio: float
    focal_bbox: list[float] | None
    filters_seen: tuple[int, ...]
    rgba_bytes: bytes


def _paeth_predictor(a: int, b: int, c: int) -> int:
    """Exact RFC 2083 Section 6.6 PaethPredictor integer arithmetic."""
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png(data: bytes) -> PngInspection:
    """Decode 8-bit RGB (type 2) or RGBA (type 6) PNG across all 5 scanline filters (0..4)."""
    if len(data) < 33 or data[:8] != PNG_SIGNATURE:
        raise DesignError(
            "png_invalid_signature: payload does not start with RFC 2083 PNG signature"
        )

    offset = 8
    ihdr_parsed = False
    iend_seen = False
    width = height = bit_depth = color_type = 0
    trns_rgb: tuple[int, int, int] | None = None
    idat_chunks: list[bytes] = []

    while offset < len(data):
        if offset + 8 > len(data):
            raise DesignError(
                "png_truncated_chunk: unexpected EOF reading chunk header"
            )
        length, chunk_type = struct.unpack(">I4s", data[offset : offset + 8])
        chunk_end = offset + 8 + length
        if chunk_end + 4 > len(data):
            raise DesignError(
                f"png_truncated_chunk: chunk {chunk_type!r} exceeds stream length"
            )
        payload = data[offset + 8 : chunk_end]
        (expected_crc,) = struct.unpack(">I", data[chunk_end : chunk_end + 4])
        actual_crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise DesignError(
                f"png_crc_mismatch: chunk {chunk_type.decode('ascii', 'replace')} failed CRC32 verification"
            )
        offset = chunk_end + 4

        if not ihdr_parsed:
            if chunk_type != b"IHDR" or length != 13:
                raise DesignError(
                    "png_missing_ihdr: first chunk must be a 13-byte IHDR"
                )
            (
                width,
                height,
                bit_depth,
                color_type,
                compression,
                filter_method,
                interlace,
            ) = struct.unpack(">IIBBBBB", payload)
            if width <= 0 or height <= 0:
                raise DesignError(f"png_invalid_dimensions: {width}x{height}")
            if bit_depth != 8:
                raise DesignError(
                    f"png_unsupported_bit_depth: expected 8-bit PNG, got {bit_depth}-bit"
                )
            if color_type not in (2, 6):
                raise DesignError(
                    f"png_unsupported_color_type: expected RGB (2) or RGBA (6), got color_type={color_type}"
                )
            if compression != 0 or filter_method != 0:
                raise DesignError(
                    "png_unsupported_encoding: invalid compression or filter method"
                )
            if interlace != 0:
                raise DesignError(
                    "png_interlaced_unsupported: Adam7 interlaced PNG plates are unsupported"
                )
            ihdr_parsed = True
        elif chunk_type == b"tRNS":
            if color_type == 2 and len(payload) >= 6:
                r16, g16, b16 = struct.unpack(">HHH", payload[:6])
                trns_rgb = (r16 & 0xFF, g16 & 0xFF, b16 & 0xFF)
        elif chunk_type == b"IDAT":
            idat_chunks.append(payload)
        elif chunk_type == b"IEND":
            iend_seen = True
            break

    if not ihdr_parsed or not iend_seen or not idat_chunks:
        raise DesignError("png_incomplete_stream: missing IHDR, IDAT, or IEND chunk")

    try:
        decompressed = zlib.decompress(b"".join(idat_chunks))
    except zlib.error as exc:
        raise DesignError(
            f"png_zlib_error: failed to decompress IDAT stream: {exc}"
        ) from exc

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    expected_bytes = height * (1 + stride)
    if len(decompressed) != expected_bytes:
        raise DesignError(
            f"png_corrupt_scanlines: expected {expected_bytes} decompressed bytes, got {len(decompressed)}"
        )

    prev_row = bytearray(stride)
    rgba_out = bytearray(width * height * 4)
    filters_seen: set[int] = set()

    opaque_pixels = 0
    transparent_pixels = 0
    active_pixels = 0
    min_x = width
    min_y = height
    max_x = -1
    max_y = -1

    pos = 0
    out_pos = 0
    for y in range(height):
        filter_type = decompressed[pos]
        pos += 1
        scan = decompressed[pos : pos + stride]
        pos += stride
        curr = bytearray(stride)
        filters_seen.add(filter_type)

        if filter_type == 0:  # None
            curr[:] = scan
        elif filter_type == 1:  # Sub
            for i in range(stride):
                left = curr[i - bpp] if i >= bpp else 0
                curr[i] = (scan[i] + left) & 0xFF
        elif filter_type == 2:  # Up
            for i in range(stride):
                curr[i] = (scan[i] + prev_row[i]) & 0xFF
        elif filter_type == 3:  # Average
            for i in range(stride):
                left = curr[i - bpp] if i >= bpp else 0
                curr[i] = (scan[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif filter_type == 4:  # Paeth
            for i in range(stride):
                left = curr[i - bpp] if i >= bpp else 0
                up = prev_row[i]
                up_left = prev_row[i - bpp] if i >= bpp else 0
                curr[i] = (scan[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise DesignError(
                f"png_invalid_filter: unknown PNG scanline filter {filter_type} at row {y}"
            )

        if color_type == 6:
            rgba_out[out_pos : out_pos + stride] = curr
            out_pos += stride
            for x in range(width):
                alpha = curr[x * 4 + 3]
                if alpha >= 250:
                    opaque_pixels += 1
                else:
                    transparent_pixels += 1
                if alpha > 24:
                    active_pixels += 1
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
                    if y < min_y:
                        min_y = y
                    if y > max_y:
                        max_y = y
        else:
            for x in range(width):
                base = x * 3
                r, g, b = curr[base], curr[base + 1], curr[base + 2]
                alpha = 0 if (trns_rgb is not None and (r, g, b) == trns_rgb) else 255
                rgba_out[out_pos] = r
                rgba_out[out_pos + 1] = g
                rgba_out[out_pos + 2] = b
                rgba_out[out_pos + 3] = alpha
                out_pos += 4
                if alpha >= 250:
                    opaque_pixels += 1
                else:
                    transparent_pixels += 1
                if alpha > 24:
                    active_pixels += 1
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
                    if y < min_y:
                        min_y = y
                    if y > max_y:
                        max_y = y

        prev_row = curr

    total_pixels = width * height
    focal_bbox: list[float] | None = None
    if active_pixels > 0:
        focal_bbox = [
            round(min_x / width, 4),
            round(min_y / height, 4),
            round((max_x + 1) / width, 4),
            round((max_y + 1) / height, 4),
        ]

    return PngInspection(
        width=width,
        height=height,
        bit_depth=bit_depth,
        color_type=color_type,
        opaque_pixels=opaque_pixels,
        transparent_pixels=transparent_pixels,
        active_pixels=active_pixels,
        opaque_ratio=opaque_pixels / total_pixels,
        transparent_ratio=transparent_pixels / total_pixels,
        focal_bbox=focal_bbox,
        filters_seen=tuple(sorted(filters_seen)),
        rgba_bytes=bytes(rgba_out),
    )


def read_raster_dimensions(data: bytes) -> tuple[int, int, str]:
    """Read `(width, height, mime_type)` from PNG, JPEG, or WebP headers using stdlib `struct`."""
    if len(data) >= 24 and data[:8] == PNG_SIGNATURE and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return w, h, "image/png"
        raise DesignError(
            "raster_invalid_dimensions: PNG header carries non-positive size"
        )

    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx = 2
        sof_markers = {
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        }
        while idx + 1 < len(data):
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < len(data) and data[idx] == 0xFF:
                idx += 1
            if idx >= len(data):
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
                continue
            if idx + 2 > len(data):
                break
            (seg_len,) = struct.unpack(">H", data[idx : idx + 2])
            if seg_len < 2 or idx + seg_len > len(data):
                break
            if marker in sof_markers and seg_len >= 7:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                if w > 0 and h > 0:
                    return w, h, "image/jpeg"
            idx += seg_len
        raise DesignError("raster_corrupt_jpeg: could not locate JPEG SOF dimensions")

    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X":
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            return w, h, "image/webp"
        if chunk == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return w, h, "image/webp"
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            raw_w, raw_h = struct.unpack("<HH", data[26:30])
            w, h = raw_w & 0x3FFF, raw_h & 0x3FFF
            if w > 0 and h > 0:
                return w, h, "image/webp"
        raise DesignError("raster_corrupt_webp: unsupported or truncated WebP header")

    raise DesignError(
        "raster_unsupported_format: expected PNG, JPEG, or WebP binary payload"
    )


# ── Local WebP / PNG Raster Persistence ──────────────────────────────────────


def _find_binary(name: str, extra_paths: tuple[str, ...] = ()) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for candidate in extra_paths:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def write_raster_asset(
    data: bytes,
    source_mime: str,
    dest_stem: Path,
    *,
    preserve_alpha: bool = False,
    prefer_png_fallback: bool = False,
) -> Path:
    """Write raster bytes as `.webp` via `cwebp` when available, else lossless `.png` or source raster."""
    dest_stem.parent.mkdir(parents=True, exist_ok=True)
    mime = source_mime.lower().split(";", 1)[0].strip()
    if mime == "image/jpg":
        mime = "image/jpeg"

    if mime == "image/webp":
        out_path = dest_stem.with_suffix(".webp")
        out_path.write_bytes(data)
        return out_path

    ext_map = {"image/png": ".png", "image/jpeg": ".jpg"}
    src_ext = ext_map.get(mime, ".png")
    cwebp = _find_binary("cwebp", ("/opt/homebrew/bin/cwebp", "/usr/local/bin/cwebp"))
    sips = _find_binary("sips", ("/usr/bin/sips",))

    if cwebp:
        out_webp = dest_stem.with_suffix(".webp")
        with tempfile.TemporaryDirectory(dir=dest_stem.parent) as tmp_dir:
            tmp_src = Path(tmp_dir) / f"source{src_ext}"
            tmp_src.write_bytes(data)
            quality_args = (
                ["-q", "90", "-alpha_q", "100"] if preserve_alpha else ["-q", "86"]
            )
            proc = subprocess.run(
                [cwebp, "-quiet", *quality_args, str(tmp_src), "-o", str(out_webp)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if (
                proc.returncode == 0
                and out_webp.is_file()
                and out_webp.stat().st_size > 0
            ):
                return out_webp
            if not preserve_alpha and sips:
                tmp_png = Path(tmp_dir) / "normalized.png"
                sips_proc = subprocess.run(
                    [sips, "-s", "format", "png", str(tmp_src), "--out", str(tmp_png)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=20,
                )
                if sips_proc.returncode == 0 and tmp_png.is_file():
                    proc2 = subprocess.run(
                        [
                            cwebp,
                            "-quiet",
                            "-q",
                            "86",
                            str(tmp_png),
                            "-o",
                            str(out_webp),
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=30,
                    )
                    if (
                        proc2.returncode == 0
                        and out_webp.is_file()
                        and out_webp.stat().st_size > 0
                    ):
                        return out_webp

    if prefer_png_fallback and src_ext != ".png" and sips:
        out_png = dest_stem.with_suffix(".png")
        with tempfile.TemporaryDirectory(dir=dest_stem.parent) as tmp_dir:
            tmp_src = Path(tmp_dir) / f"source{src_ext}"
            tmp_src.write_bytes(data)
            sips_proc = subprocess.run(
                [sips, "-s", "format", "png", str(tmp_src), "--out", str(out_png)],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
            if (
                sips_proc.returncode == 0
                and out_png.is_file()
                and out_png.stat().st_size > 0
            ):
                return out_png

    fallback_path = dest_stem.with_suffix(src_ext)
    fallback_path.write_bytes(data)
    return fallback_path


# ── Mode 1: `kind == "svg"` (`SVG_LAYERING`) ─────────────────────────────────


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    if ":" in tag:
        return tag.split(":", 1)[1]
    return tag


def _extract_svg_xml(media_result: dict[str, Any]) -> str:
    for item in media_result.get("inline_data") or []:
        mime = str(item.get("mime_type") or "").lower().split(";", 1)[0].strip()
        if mime == "image/svg+xml":
            try:
                return bytes(item["data"]).decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise DesignError(
                    f"svg_invalid_utf8: could not decode image/svg+xml payload: {exc}"
                ) from exc

    text = str(media_result.get("text") or "").strip()
    if text:
        fenced = re.search(
            r"```(?:svg|xml)?\s*(<svg[\s\S]*?</svg>)\s*```", text, re.IGNORECASE
        )
        if fenced:
            return fenced.group(1).strip()
        start = text.find("<svg")
        end = text.rfind("</svg>")
        if start != -1 and end != -1 and end > start:
            return text[start : end + len("</svg>")].strip()

    raise DesignError(
        "svg_payload_missing: model response contained neither image/svg+xml inlineData nor <svg> XML"
    )


def _classify_svg_font_role(elem: ET.Element, inherited_layer: str) -> str:
    combined_meta = (
        " ".join(
            str(elem.attrib.get(k) or "")
            for k in ("font-family", "class", "id", "data-role", "style")
        ).lower()
        + f" {inherited_layer.lower()}"
    )
    text_content = "".join(elem.itertext()).strip()

    if any(
        tok in combined_meta
        for tok in ("mono", "code", "tabular", "console", "terminal")
    ):
        return "mono"
    if text_content and re.fullmatch(r"[\d\s.,:%$€£+\-/|()]+", text_content):
        return "mono"

    size_match = re.search(
        r"font-size\s*:\s*([0-9.]+)", str(elem.attrib.get("style") or ""), re.I
    )
    raw_size = elem.attrib.get("font-size") or (
        size_match.group(1) if size_match else ""
    )
    size_num = 0.0
    if raw_size:
        num_m = re.match(r"([0-9.]+)", str(raw_size).strip())
        if num_m:
            size_num = float(num_m.group(1))

    weight_raw = str(elem.attrib.get("font-weight") or "").strip().lower()
    is_heavy = weight_raw in {"bold", "bolder", "600", "700", "800", "900"}
    if (
        size_num >= 24.0
        or is_heavy
        or any(tok in combined_meta for tok in ("display", "headline", "hero", "title"))
    ):
        return "display"
    return "body"


def _rewrite_inline_style(
    style_text: str,
    elem: ET.Element,
    tokens: DesignTokens,
    inherited_layer: str,
    bindings: list[dict[str, Any]],
) -> str:
    declarations: list[str] = []
    is_text = _local_name(elem.tag).lower() in {"text", "tspan"}
    for chunk in style_text.split(";"):
        if ":" not in chunk:
            continue
        prop, _, val = chunk.partition(":")
        p_clean = prop.strip()
        v_clean = val.strip()
        p_low = p_clean.lower()
        if p_low in ("fill", "stroke"):
            matched = match_nearest_color_token(v_clean, tokens)
            if matched is not None:
                var_expr, var_name, dist = matched
                bindings.append(
                    {
                        "property": p_low,
                        "from": v_clean,
                        "to": var_expr,
                        "token": var_name,
                        "oklab_delta": dist,
                    }
                )
                v_clean = var_expr
        elif p_low == "font-family" and is_text:
            role = _classify_svg_font_role(elem, inherited_layer)
            v_clean = tokens.fonts[role]
        declarations.append(f"{p_clean}: {v_clean}")
    return "; ".join(declarations)


def _ensure_semantic_svg_layers(root: ET.Element) -> list[str]:
    """Ensure drawable children live inside semantic `<g data-layer="...">` groups."""
    non_Grouping = {
        "defs",
        "style",
        "title",
        "desc",
        "metadata",
        "clippath",
        "mask",
        "lineargradient",
        "radialgradient",
        "filter",
        "pattern",
        "symbol",
    }
    children = list(root)
    has_direct_drawables = any(
        _local_name(child.tag).lower() not in non_Grouping
        and _local_name(child.tag).lower() != "g"
        for child in children
    )
    if has_direct_drawables:
        ns_prefix = f"{{{SVG_NS}}}" if root.tag.startswith("{") else ""
        grouped_children: list[ET.Element] = []
        current_kind: str | None = None
        current_group: ET.Element | None = None
        group_counts: dict[str, int] = {}

        for child in children:
            lname = _local_name(child.tag).lower()
            if lname in non_Grouping or lname == "g":
                current_kind = None
                current_group = None
                grouped_children.append(child)
                continue
            bucket = (
                "typography"
                if lname in {"text", "tspan"}
                else ("raster-plate" if lname == "image" else "artwork")
            )
            if bucket != current_kind or current_group is None:
                count = group_counts.get(bucket, 0) + 1
                group_counts[bucket] = count
                layer_name = bucket if count == 1 else f"{bucket}-{count}"
                current_group = ET.Element(
                    f"{ns_prefix}g",
                    {"id": f"{layer_name}-layer", "data-layer": layer_name},
                )
                grouped_children.append(current_group)
                current_kind = bucket
            current_group.append(child)

        root[:] = grouped_children

    layer_names: list[str] = []
    g_index = 0
    for elem in root.iter():
        if _local_name(elem.tag).lower() == "g":
            g_index += 1
            existing = (
                elem.attrib.get("data-layer") or elem.attrib.get("id") or ""
            ).strip()
            layer_slug = (
                slugify(existing, fallback=f"layer-{g_index}")
                if existing
                else f"layer-{g_index}"
            )
            elem.set("data-layer", layer_slug)
            if layer_slug not in layer_names:
                layer_names.append(layer_slug)
    return layer_names


def _css_prop_to_camel(prop: str) -> str:
    prop = prop.strip()
    if prop.startswith("--"):
        return prop
    parts = prop.lower().split("-")
    return parts[0] + "".join(p.capitalize() for p in parts[1:])


def _element_to_jsx(elem: ET.Element, web_prefix: str, indent: int = 4) -> str:
    pad = " " * indent
    tag = _local_name(elem.tag)
    attrs: list[str] = []

    for raw_k, raw_v in elem.attrib.items():
        if raw_k.startswith("{"):
            ns_uri, local_k = raw_k[1:].split("}", 1)
            if ns_uri == XLINK_NS and local_k == "href":
                k_name = "href"
            elif "xmlns" in local_k:
                continue
            else:
                k_name = local_k
        else:
            k_name = raw_k

        if k_name == "xmlns" or k_name.startswith("xmlns:"):
            continue

        jsx_key = _JSX_ATTR_MAP.get(k_name, _JSX_ATTR_MAP.get(k_name.lower(), k_name))
        val = raw_v
        if (
            tag.lower() == "image"
            and jsx_key == "href"
            and val.startswith("./")
            and web_prefix != "."
        ):
            val = f"{web_prefix}/{val[2:]}"

        if jsx_key == "style":
            style_entries: list[str] = []
            for item in val.split(";"):
                if ":" not in item:
                    continue
                sp, _, sv = item.partition(":")
                camel = _css_prop_to_camel(sp)
                style_entries.append(f"{json.dumps(camel)}: {json.dumps(sv.strip())}")
            attrs.append(
                "style={{ " + ", ".join(style_entries) + " } as React.CSSProperties}"
            )
        else:
            attrs.append(f"{jsx_key}={json.dumps(val)}")

    if indent == 4 and tag.lower() == "svg":
        attrs.append("{...props}")

    attr_str = (" " + " ".join(attrs)) if attrs else ""
    children = list(elem)
    text = elem.text or ""

    if not children and not text.strip():
        return f"{pad}<{tag}{attr_str} />"

    if not children:
        escaped_text = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("{", "&#123;")
            .replace("}", "&#125;")
        )
        return f"{pad}<{tag}{attr_str}>{escaped_text}</{tag}>"

    lines = [f"{pad}<{tag}{attr_str}>"]
    if text.strip():
        lines.append(f"{pad}  {json.dumps(text.strip())}")
    for child in children:
        lines.append(_element_to_jsx(child, web_prefix=web_prefix, indent=indent + 2))
        if child.tail and child.tail.strip():
            lines.append(f"{pad}  {json.dumps(child.tail.strip())}")
    lines.append(f"{pad}</{tag}>")
    return "\n".join(lines)


def _build_svg_prompt(query: str, tokens: DesignTokens, pure_vector: bool) -> str:
    palette_hint = ""
    if tokens.colors:
        preview = ", ".join(f"{k}: {v[0]}" for k, v in list(tokens.colors.items())[:8])
        palette_hint = f" Match these exact design palette colors for vector fills and strokes: {preview}."
    if pure_vector:
        return (
            f"{query}.{palette_hint} Emit pure geometric vector primitives (<path>, <rect>, <circle>, <line>) "
            'organized into named semantic <g id="..."> layers with live <text> nodes if labeled, and ZERO embedded raster <image> elements.'
        )
    return (
        f'{query}.{palette_hint} Organize artwork into named semantic <g id="..."> layers '
        "(background-layer, artwork-layer, typography-layer) with zero baked raster lettering; "
        'render any copy strictly as live editable <text> elements inside <g id="typography-layer">.'
    )


def process_svg_xml(
    svg_xml: str,
    *,
    out_dir: Path,
    slug: str,
    component_name: str,
    tokens: DesignTokens,
    pure_vector: bool,
    receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate, sanitize, extract hybrid base64 plates, bind tokens, and write SVG/TSX/asset.json."""
    upper_head = svg_xml[:4096].upper()
    if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
        raise DesignError(
            "svg_unsafe_xml: DOCTYPE and ENTITY declarations are forbidden in SVG assets"
        )

    try:
        root = ET.fromstring(svg_xml)
    except ET.ParseError as exc:
        raise DesignError(
            f"svg_malformed_xml: invalid SVG XML document: {exc}"
        ) from exc

    if _local_name(root.tag).lower() != "svg":
        raise DesignError(
            f"svg_invalid_root: expected <svg> root element, got <{_local_name(root.tag)}>"
        )

    # Pass 1: Fail-closed security and pure-vector invariant walk BEFORE any disk write.
    pending_images: list[tuple[ET.Element, str, bytes]] = []
    for elem in root.iter():
        lname = _local_name(elem.tag).lower()
        if lname == "script":
            raise DesignError("svg_unsafe_element: <script> elements are forbidden")
        if lname == "foreignobject":
            raise DesignError(
                "svg_unsafe_element: <foreignObject> elements are forbidden"
            )

        for attr_key, attr_val in list(elem.attrib.items()):
            local_attr = _local_name(attr_key).lower()
            if local_attr.startswith("on"):
                raise DesignError(
                    f"svg_unsafe_attribute: event handler attribute {local_attr!r} is forbidden"
                )
            val_trim = str(attr_val or "").strip().lower()
            if local_attr in {"href", "src"} and val_trim.startswith(
                ("javascript:", "vbscript:", "data:text/html")
            ):
                raise DesignError(
                    f"svg_unsafe_uri: forbidden URI scheme in {local_attr!r}"
                )
            if "javascript:" in val_trim or "expression(" in val_trim:
                raise DesignError(
                    f"svg_unsafe_style: forbidden script expression in {local_attr!r}"
                )

        if lname == "image":
            if pure_vector:
                raise DesignError(
                    "svg_pure_vector_violation: embedded <image> element rejected under --pure-vector"
                )
            href_val = (
                elem.attrib.get("href")
                or elem.attrib.get(f"{{{XLINK_NS}}}href")
                or elem.attrib.get("xlink:href")
                or ""
            ).strip()
            data_match = _DATA_IMAGE_RE.match(href_val)
            if data_match:
                mime = data_match.group(1).lower()
                try:
                    raw_bytes = b64decode(
                        re.sub(r"\s+", "", data_match.group(2)), validate=True
                    )
                except Exception as exc:
                    raise DesignError(
                        f"svg_corrupt_embedded_image: invalid base64 payload: {exc}"
                    ) from exc
                read_raster_dimensions(raw_bytes)
                pending_images.append((elem, mime, raw_bytes))
            elif href_val.lower().startswith(("http://", "https://", "//")):
                raise DesignError(
                    f"svg_external_hotlink_forbidden: external <image href={href_val!r}> is forbidden"
                )

    if not root.attrib.get("viewBox"):
        w_raw = re.match(r"^([0-9.]+)", str(root.attrib.get("width") or "").strip())
        h_raw = re.match(r"^([0-9.]+)", str(root.attrib.get("height") or "").strip())
        if w_raw and h_raw and float(w_raw.group(1)) > 0 and float(h_raw.group(1)) > 0:
            root.set("viewBox", f"0 0 {w_raw.group(1)} {h_raw.group(1)}")
        else:
            raise DesignError("svg_missing_viewbox: <svg> must declare a valid viewBox")

    out_dir.mkdir(parents=True, exist_ok=True)

    # Pass 2: Extract embedded base64 raster sub-plates to local WebP/PNG files.
    extracted_plates: list[dict[str, Any]] = []
    for idx, (img_elem, mime, raw_bytes) in enumerate(pending_images):
        w, h, verified_mime = read_raster_dimensions(raw_bytes)
        plate_stem = out_dir / f"{slug}-plate-{idx}"
        written_plate = write_raster_asset(
            raw_bytes,
            verified_mime or mime,
            plate_stem,
            preserve_alpha=(verified_mime == "image/png"),
            prefer_png_fallback=True,
        )
        for stale_attr in (f"{{{XLINK_NS}}}href", "xlink:href"):
            img_elem.attrib.pop(stale_attr, None)
        rel_href = f"./{written_plate.name}"
        img_elem.set("href", rel_href)
        extracted_plates.append(
            {
                "index": idx,
                "file": written_plate.name,
                "href": rel_href,
                "width": w,
                "height": h,
                "bytes": written_plate.stat().st_size,
            }
        )

    # Pass 3: Semantic <g data-layer="..."> grouping + perceptual token binding.
    layers = _ensure_semantic_svg_layers(root)
    root.set("data-asset-kind", "svg-layered")

    token_bindings: list[dict[str, Any]] = []
    live_text: list[str] = []

    def _walk_bind(node: ET.Element, active_layer: str) -> None:
        lname = _local_name(node.tag).lower()
        layer_here = node.attrib.get("data-layer", active_layer)
        for paint_attr in ("fill", "stroke"):
            if paint_attr in node.attrib:
                raw_paint = node.attrib[paint_attr]
                matched = match_nearest_color_token(raw_paint, tokens)
                if matched is not None:
                    var_expr, var_name, dist = matched
                    node.set(paint_attr, var_expr)
                    token_bindings.append(
                        {
                            "element": lname,
                            "property": paint_attr,
                            "from": raw_paint,
                            "to": var_expr,
                            "token": var_name,
                            "oklab_delta": dist,
                        }
                    )
        if lname in {"text", "tspan"}:
            role = _classify_svg_font_role(node, layer_here)
            if lname == "text" or "font-family" in node.attrib:
                node.set("font-family", tokens.fonts[role])
            if lname == "text":
                full_copy = " ".join("".join(node.itertext()).split())
                if full_copy:
                    live_text.append(full_copy)

        if "style" in node.attrib:
            node.set(
                "style",
                _rewrite_inline_style(
                    node.attrib["style"], node, tokens, layer_here, token_bindings
                ),
            )

        for child in node:
            _walk_bind(child, layer_here)

    _walk_bind(root, "root")

    if not root.tag.startswith("{") and "xmlns" not in root.attrib:
        root.set("xmlns", SVG_NS)

    serialized_svg = ET.tostring(root, encoding="unicode")
    if not serialized_svg.endswith("\n"):
        serialized_svg += "\n"

    svg_path = out_dir / f"{slug}.svg"
    svg_path.write_text(serialized_svg, encoding="utf-8")

    web_prefix = public_src_prefix(out_dir)
    jsx_svg = _element_to_jsx(root, web_prefix=web_prefix, indent=4)
    tsx_content = (
        'import type React from "react";\n\n'
        f"export function {component_name}(props: React.SVGProps<SVGSVGElement>) {{\n"
        "  return (\n"
        f"{jsx_svg}\n"
        "  );\n"
        "}\n\n"
        f"export default {component_name};\n"
    )
    tsx_path = out_dir / f"{component_name}.tsx"
    tsx_path.write_text(tsx_content, encoding="utf-8")

    inline_bytes = len(serialized_svg.encode("utf-8"))
    manifest: dict[str, Any] = {
        "kind": "svg-layered",
        "slug": slug,
        "component": component_name,
        "pure_vector": bool(pure_vector),
        "viewBox": root.attrib.get("viewBox"),
        "svg_file": svg_path.name,
        "tsx_file": tsx_path.name,
        "inline_svg_bytes": inline_bytes,
        "layers": layers,
        "live_text": live_text,
        "extracted_plates": extracted_plates,
        "token_bindings": token_bindings,
        "design_source": tokens.source_path,
    }
    if receipt:
        manifest["model_receipt"] = receipt

    manifest_path = out_dir / "asset.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def run_svg_asset(args: argparse.Namespace) -> dict[str, Any]:
    _min_p, _max_p, timeout_s = _nano_banana_limits()
    api_aspect, _css_aspect = normalize_aspect(args.aspect, default="16:9")
    tokens = load_design_tokens(args.design)
    out_dir, slug, component_name = derive_asset_identity(
        args.query, args.out, kind_suffix="svg"
    )

    prompt = _build_svg_prompt(args.query, tokens, pure_vector=bool(args.pure_vector))
    response = media_call(
        "media",
        prompt=prompt,
        image_config={
            "task": "SVG_LAYERING",
            "aspectRatio": api_aspect,
            "imageSize": "2K",
        },
        response_modalities=["TEXT", "IMAGE"],
        timeout=timeout_s,
    )
    svg_xml = _extract_svg_xml(response)
    receipt = {
        "model": response.get("model"),
        "provider": response.get("provider"),
        "elapsed_ms": response.get("elapsed_ms"),
        "usage": response.get("usage") or {},
    }
    manifest = process_svg_xml(
        svg_xml,
        out_dir=out_dir,
        slug=slug,
        component_name=component_name,
        tokens=tokens,
        pure_vector=bool(args.pure_vector),
        receipt=receipt,
    )
    return {
        "success": True,
        "verb": "asset",
        "pipeline": "svg",
        "out_dir": str(out_dir),
        **manifest,
    }


# ── Mode 2: `kind == "layers"` (`LAYER_DECOMPOSITION`) ───────────────────────


DEPTH_STAGE_CSS = """.nb-depth-stage {
  position: relative;
  overflow: clip;
  aspect-ratio: var(--stage-aspect, 16 / 9);
  --bleed: calc(var(--max-shift, 22px) * 1.3);
}
.nb-plate {
  position: absolute;
  inset: calc(-1 * var(--bleed));
  width: calc(100% + 2 * var(--bleed));
  height: calc(100% + 2 * var(--bleed));
  object-fit: cover;
  pointer-events: none;
}
@media (prefers-reduced-motion: no-preference) {
  .nb-plate {
    translate: calc((var(--mx, 0.5) - 0.5) * var(--depth, 0) * var(--max-shift, 22px) * -1)
               calc((var(--my, 0.5) - 0.5) * var(--depth, 0) * var(--max-shift, 22px) * -0.6);
    transition: translate 140ms cubic-bezier(0.25, 1, 0.5, 1);
    animation: nb-scroll-depth linear both;
    animation-timeline: view();
  }
  @keyframes nb-scroll-depth {
    from { transform: translateY(calc(var(--depth, 0) * var(--max-shift, 22px) * -1)); }
    to   { transform: translateY(calc(var(--depth, 0) * var(--max-shift, 22px))); }
  }
}
"""


def _plate_role_and_stem(index: int, total: int) -> tuple[str, str]:
    if index == 0:
        return "bg", "plate-0-bg"
    if index == total - 1:
        return "fg", f"plate-{index}-fg"
    return "mid", f"plate-{index}-mid"


def _depth_weights(count: int) -> list[float]:
    if count <= 1:
        return [0.15]
    return [round(0.15 + (0.85 * idx / (count - 1)), 3) for idx in range(count)]


def process_layer_plates(
    png_plates: list[bytes],
    *,
    out_dir: Path,
    slug: str,
    component_name: str,
    api_aspect: str,
    css_aspect: str,
    min_plates: int = 3,
    max_plates: int = 6,
    receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify 3..6 RGBA plates (registration, >=99.9% opaque Layer 0, upper cutouts) and write stage files."""
    plate_count = len(png_plates)
    if plate_count < min_plates or plate_count > max_plates:
        raise DesignError(
            f"invalid_plate_count: expected between {min_plates} and {max_plates} RGBA plates, got {plate_count}"
        )

    inspections: list[PngInspection] = [decode_png(raw) for raw in png_plates]
    ref_w, ref_h = inspections[0].width, inspections[0].height

    for idx, info in enumerate(inspections[1:], start=1):
        if (info.width, info.height) != (ref_w, ref_h):
            raise DesignError(
                f"plate_registration_mismatch: plate 0 is {ref_w}x{ref_h}, "
                f"but plate {idx} is {info.width}x{info.height}"
            )

    bg_info = inspections[0]
    if bg_info.opaque_ratio < 0.999:
        raise DesignError(
            f"layer0_inpainting_incomplete: plate-0-bg opaque_ratio={bg_info.opaque_ratio:.5f} (< 0.999); "
            "background contains punch-out alpha holes instead of amodal inpainting"
        )

    for idx, info in enumerate(inspections[1:], start=1):
        if info.color_type != 6:
            raise DesignError(
                f"upper_plate_missing_alpha: plate {idx} has PNG color_type={info.color_type}; expected RGBA (6)"
            )
        if not (0.005 <= info.transparent_ratio <= 0.995) or info.focal_bbox is None:
            raise DesignError(
                f"upper_plate_invalid_transparency: plate {idx} has transparent_ratio={info.transparent_ratio:.5f} "
                "(expected 0.005 <= transparent_ratio <= 0.995 with non-empty focal subject)"
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    web_prefix = public_src_prefix(out_dir)
    weights = _depth_weights(plate_count)
    max_shift_px = 22
    bleed_factor = 1.3
    bleed_px = round(max_shift_px * bleed_factor, 2)

    plates_meta: list[dict[str, Any]] = []
    img_lines: list[str] = []

    for idx, (raw_png, info, depth) in enumerate(zip(png_plates, inspections, weights)):
        role, stem = _plate_role_and_stem(idx, plate_count)
        written = write_raster_asset(
            raw_png, "image/png", out_dir / stem, preserve_alpha=True
        )
        src_url = (
            f"{web_prefix}/{written.name}" if web_prefix != "." else f"./{written.name}"
        )
        bbox = info.focal_bbox or [0.0, 0.0, 1.0, 1.0]
        plates_meta.append(
            {
                "index": idx,
                "role": role,
                "file": written.name,
                "src": src_url,
                "depth": depth,
                "width": info.width,
                "height": info.height,
                "opaque_ratio": round(info.opaque_ratio, 6),
                "transparent_ratio": round(info.transparent_ratio, 6),
                "focal_bbox": bbox,
                "filters_seen": list(info.filters_seen),
            }
        )
        bbox_attr = (
            f" data-focal-bbox={json.dumps(json.dumps(bbox))}" if idx > 0 else ""
        )
        img_lines.append(
            f'      <img src={json.dumps(src_url)} alt="" className="nb-plate" '
            f'data-plate-index="{idx}" data-plate-role="{role}"{bbox_attr} '
            f'style={{{{ "--depth": {depth} }} as React.CSSProperties}} />'
        )

    css_path = out_dir / "depth-stage.css"
    css_path.write_text(DEPTH_STAGE_CSS, encoding="utf-8")

    tsx_content = (
        'import type React from "react";\n'
        'import "./depth-stage.css";\n\n'
        f"export interface {component_name}Props {{\n"
        "  interactive?: boolean;\n"
        "  className?: string;\n"
        "}\n\n"
        f"export function {component_name}({{ interactive = true, className }}: {component_name}Props) {{\n"
        "  return (\n"
        "    <div\n"
        '      className={className ? `nb-depth-stage ${className}` : "nb-depth-stage"}\n'
        '      data-asset-kind="depth-stage"\n'
        f'      data-max-shift="{max_shift_px}"\n'
        f'      style={{{{ "--stage-aspect": {json.dumps(css_aspect)}, "--max-shift": "{max_shift_px}px", "--mx": 0.5, "--my": 0.5 }} as React.CSSProperties}}\n'
        "      onPointerMove={!interactive ? undefined : (e) => {\n"
        "        const r = e.currentTarget.getBoundingClientRect();\n"
        "        if (r.width <= 0 || r.height <= 0) return;\n"
        '        e.currentTarget.style.setProperty("--mx", ((e.clientX - r.left) / r.width).toFixed(3));\n'
        '        e.currentTarget.style.setProperty("--my", ((e.clientY - r.top) / r.height).toFixed(3));\n'
        "      }}\n"
        "    >\n" + "\n".join(img_lines) + "\n    </div>\n"
        "  );\n"
        "}\n\n"
        f"export default {component_name};\n"
    )
    tsx_path = out_dir / f"{component_name}.tsx"
    tsx_path.write_text(tsx_content, encoding="utf-8")

    layers_manifest: dict[str, Any] = {
        "kind": "depth-stage",
        "slug": slug,
        "component": component_name,
        "aspect_ratio": api_aspect,
        "stage_aspect_css": css_aspect,
        "width": ref_w,
        "height": ref_h,
        "plate_count": plate_count,
        "max_shift_px": max_shift_px,
        "bleed_factor": bleed_factor,
        "bleed_px": bleed_px,
        "css_file": css_path.name,
        "tsx_file": tsx_path.name,
        "plates": plates_meta,
    }
    if receipt:
        layers_manifest["model_receipt"] = receipt

    layers_json_path = out_dir / "layers.json"
    layers_json_path.write_text(
        json.dumps(layers_manifest, indent=2) + "\n", encoding="utf-8"
    )
    return layers_manifest


def run_layers_asset(args: argparse.Namespace) -> dict[str, Any]:
    min_plates, max_plates, timeout_s = _nano_banana_limits()
    requested_plates = int(args.plates) if args.plates is not None else 4
    if requested_plates < min_plates or requested_plates > max_plates:
        raise DesignError(
            f"invalid_plate_count: --plates must be between {min_plates} and {max_plates}, got {requested_plates}"
        )

    api_aspect, css_aspect = normalize_aspect(args.aspect, default="16:9")
    tokens = load_design_tokens(args.design)
    source_path = Path(args.query)
    input_images: list[Path] | None = None
    if source_path.is_file() and source_path.suffix.lower() in {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
    }:
        input_images = [source_path]
        out_dir, slug, component_name = derive_asset_identity(
            source_path.stem, args.out, kind_suffix="stage"
        )
        scene_desc = f"Decompose the provided source image into {requested_plates} pixel-registered depth layers."
    else:
        out_dir, slug, component_name = derive_asset_identity(
            args.query, args.out, kind_suffix="stage"
        )
        palette_note = ""
        if tokens.colors:
            sample = ", ".join(
                f"{k}={v[0]}" for k, v in list(tokens.colors.items())[:6]
            )
            palette_note = f" Honor material palette cues ({sample})."
        scene_desc = (
            f"Generate and decompose scene '{args.query}' into exactly {requested_plates} pixel-registered "
            f"back-to-front depth plates.{palette_note}"
        )

    prompt = (
        f"{scene_desc} Layer 0 must be a complete full-canvas amodally inpainted opaque background plate "
        f"(zero alpha holes behind foreground subjects). Layers 1..{requested_plates - 1} must be full-canvas "
        "4-channel RGBA PNG cutouts at exact registered canvas coordinates with zero baked typography."
    )

    response = media_call(
        "media",
        prompt=prompt,
        images=input_images,
        image_config={
            "task": "LAYER_DECOMPOSITION",
            "aspectRatio": api_aspect,
            "imageSize": "2K",
            "background": "TRANSPARENT",
        },
        response_modalities=["TEXT", "IMAGE"],
        thinking_level="HIGH",
        timeout=timeout_s,
    )

    png_plates = [
        bytes(item["data"])
        for item in (response.get("inline_data") or [])
        if str(item.get("mime_type") or "").lower().split(";", 1)[0].strip()
        == "image/png"
    ]
    receipt = {
        "model": response.get("model"),
        "provider": response.get("provider"),
        "elapsed_ms": response.get("elapsed_ms"),
        "usage": response.get("usage") or {},
    }
    manifest = process_layer_plates(
        png_plates,
        out_dir=out_dir,
        slug=slug,
        component_name=component_name,
        api_aspect=api_aspect,
        css_aspect=css_aspect,
        min_plates=min_plates,
        max_plates=max_plates,
        receipt=receipt,
    )
    return {
        "success": True,
        "verb": "asset",
        "pipeline": "layers",
        "out_dir": str(out_dir),
        **manifest,
    }


# ── Mode 3: `kind == "photo"` (Wikimedia Commons Open Licenses & `--from`) ───


class _HtmlTextStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t_low = tag.lower()
        if t_low in {"script", "style"}:
            self._skip_depth += 1
        elif t_low in {"br", "p", "div", "li"}:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        joined = "".join(self._parts)
        unescaped = html.unescape(joined)
        cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", unescaped)
        return re.sub(r"\s+", " ", cleaned).strip()


def sanitize_attribution_text(raw: Any, fallback: str = "") -> str:
    """Strip all HTML tags, script blocks, entities, and control characters from Wikimedia metadata."""
    if raw is None:
        return fallback
    if isinstance(raw, dict):
        raw = raw.get("value", "")
    text = str(raw or "").strip()
    if not text:
        return fallback
    stripper = _HtmlTextStripper()
    stripper.feed(text)
    stripper.close()
    result = stripper.get_text()
    return result or fallback


def sanitize_http_url(raw: Any) -> str:
    if isinstance(raw, dict):
        raw = raw.get("value", "")
    url = str(raw or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    if url.lower().startswith(("https://", "http://")):
        return url
    return ""


def normalize_open_license(extmetadata: dict[str, Any]) -> tuple[str, str] | None:
    """Verify machine-readable open license (`CC0`, `Public domain`, `CC-BY`, `CC-BY-SA`), rejecting NC/ND."""
    short_raw = sanitize_attribution_text(extmetadata.get("LicenseShortName"))
    usage_raw = sanitize_attribution_text(extmetadata.get("UsageTerms"))
    code_raw = sanitize_attribution_text(extmetadata.get("License"))
    license_url = sanitize_http_url(extmetadata.get("LicenseUrl"))
    copyrighted = sanitize_attribution_text(extmetadata.get("Copyrighted")).lower()

    combined = f"{short_raw} | {usage_raw} | {code_raw} | {license_url}".lower()

    # Explicitly ban NonCommercial (NC) and NoDerivatives (ND) licenses.
    if re.search(
        r"\b(?:by-nc|by-nd|by-nc-sa|by-nc-nd|noncommercial|non-commercial|noderiv|no-deriv)",
        combined,
    ):
        return None

    if re.search(r"\bcc0\b|\bcc-zero\b|publicdomain/zero", combined):
        return (
            "CC0 1.0",
            license_url or "https://creativecommons.org/publicdomain/zero/1.0/",
        )

    if (
        "public domain" in combined
        or re.search(r"\bpd(?:-[a-z0-9]+)?\b", combined)
        or "publicdomain/mark" in combined
        or copyrighted == "false"
    ):
        return ("Public domain", license_url)

    sa_match = re.search(r"\bcc[\s-]+by[\s-]+sa(?:\s+([0-9.]+))?", combined)
    if sa_match or "licenses/by-sa/" in combined:
        ver = sa_match.group(1) if (sa_match and sa_match.group(1)) else ""
        label = (
            f"CC BY-SA {ver}".strip()
            if ver
            else (short_raw if "cc" in short_raw.lower() else "CC BY-SA")
        )
        return (label.replace("CC-BY-SA", "CC BY-SA"), license_url)

    by_match = re.search(r"\bcc[\s-]+by(?:\s+([0-9.]+))?", combined)
    if by_match or "licenses/by/" in combined:
        ver = by_match.group(1) if (by_match and by_match.group(1)) else ""
        label = (
            f"CC BY {ver}".strip()
            if ver
            else (short_raw if "cc" in short_raw.lower() else "CC BY")
        )
        return (label.replace("CC-BY", "CC BY"), license_url)

    return None


def _has_excluded_wikimedia_category(title: str, categories_text: str) -> bool:
    haystack = f"{title} | {categories_text}".lower()
    if title.lower().endswith(
        (".svg", ".gif", ".tif", ".tiff", ".pdf", ".djvu", ".webm", ".ogv")
    ):
        return True
    for term in _EXCLUDED_WIKIMEDIA_TERMS:
        if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", haystack):
            return True
    return False


def filter_wikimedia_candidates(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Filter Wikimedia `action=query` JSON down to verified >=1600px raster open-licensed photographs."""
    pages = (payload.get("query") or {}).get("pages") or []
    if isinstance(pages, dict):
        page_list = list(pages.values())
    elif isinstance(pages, list):
        page_list = pages
    else:
        page_list = []

    allowed_mimes = {"image/jpeg", "image/png", "image/webp"}
    accepted: list[tuple[int, dict[str, Any]]] = []

    for page in page_list:
        if not isinstance(page, dict):
            continue
        title = str(page.get("title") or "").strip()
        infos = page.get("imageinfo") or []
        if not infos or not isinstance(infos[0], dict):
            continue
        info = infos[0]
        mime = str(info.get("mime") or "").lower().strip()
        if mime not in allowed_mimes:
            continue

        orig_w = int(info.get("width") or 0)
        orig_h = int(info.get("height") or 0)
        if orig_w < WIKIMEDIA_MIN_WIDTH or orig_h <= 0:
            continue

        ext = (
            info.get("extmetadata") if isinstance(info.get("extmetadata"), dict) else {}
        )
        cat_items = page.get("categories") or []
        cat_titles = " | ".join(
            str(c.get("title") or "") for c in cat_items if isinstance(c, dict)
        )
        ext_cats = sanitize_attribution_text(ext.get("Categories"))
        if _has_excluded_wikimedia_category(title, f"{cat_titles} | {ext_cats}"):
            continue

        verified_license = normalize_open_license(ext)
        if verified_license is None:
            continue
        license_label, license_url = verified_license

        thumb_url = sanitize_http_url(info.get("thumburl"))
        thumb_w = int(info.get("thumbwidth") or 0)
        thumb_h = int(info.get("thumbheight") or 0)
        orig_url = sanitize_http_url(info.get("url"))
        if thumb_url and thumb_w >= WIKIMEDIA_MIN_WIDTH and thumb_h > 0:
            download_url, dl_w, dl_h = thumb_url, thumb_w, thumb_h
        elif orig_url:
            download_url, dl_w, dl_h = orig_url, orig_w, orig_h
        else:
            continue

        source_url = sanitize_http_url(info.get("descriptionurl")) or orig_url
        artist = sanitize_attribution_text(
            ext.get("Artist"), fallback="Wikimedia Commons contributor"
        )
        credit = sanitize_attribution_text(
            ext.get("Credit"), fallback="Wikimedia Commons"
        )
        clean_title = (
            re.sub(r"^File:", "", title, flags=re.IGNORECASE)
            .rsplit(".", 1)[0]
            .replace("_", " ")
            .strip()
        )
        description = sanitize_attribution_text(
            ext.get("ImageDescription"), fallback=clean_title
        )
        alt_text = (
            (description[:157] + "...")
            if len(description) > 160
            else (description or clean_title)
        )

        digest = hashlib.sha256(f"{title}|{source_url}".encode("utf-8")).hexdigest()[:8]
        credit_id = f"wm-{slugify(clean_title, fallback='photo')}-{digest}"
        attribution_line = f"Photo: {artist} / Wikimedia Commons ({license_label})"

        idx_order = int(page.get("index") or 9999)
        accepted.append(
            (
                idx_order,
                {
                    "id": credit_id,
                    "title": clean_title or title,
                    "artist": artist,
                    "credit": credit,
                    "license": license_label,
                    "license_url": license_url,
                    "source": "wikimedia-commons",
                    "source_url": source_url,
                    "download_url": download_url,
                    "mime": mime,
                    "width": dl_w,
                    "height": dl_h,
                    "original_width": orig_w,
                    "original_height": orig_h,
                    "alt": alt_text,
                    "attribution_line": attribution_line,
                },
            )
        )

    accepted.sort(key=lambda pair: pair[0])
    return [item for _, item in accepted]


def _http_get_bytes(url: str, *, accept: str = "*/*", timeout: int = 30) -> bytes:
    req = Request(
        url,
        headers={
            "User-Agent": WIKIMEDIA_USER_AGENT,
            "Accept": accept,
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except HTTPError as exc:
        raise DesignError(
            f"wikimedia_http_error: GET {url} returned HTTP {exc.code}"
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise DesignError(f"wikimedia_network_error: GET {url} failed: {exc}") from exc


def _write_credited_photo_tsx(
    out_dir: Path, component_name: str, credits: list[dict[str, Any]]
) -> Path:
    primary = credits[0]
    credits_literal = json.dumps(credits, indent=2)
    tsx_content = (
        'import type React from "react";\n\n'
        "export interface PhotoCreditRecord {\n"
        "  id: string;\n"
        "  title: string;\n"
        "  artist: string;\n"
        "  credit: string;\n"
        "  license: string;\n"
        "  license_url: string;\n"
        "  source: string;\n"
        "  source_url: string;\n"
        "  file: string;\n"
        "  src: string;\n"
        "  width: number;\n"
        "  height: number;\n"
        "  alt: string;\n"
        "  attribution_line: string;\n"
        "}\n\n"
        f"export const PHOTO_CREDITS: readonly PhotoCreditRecord[] = {credits_literal} as const;\n\n"
        'export interface CreditedPhotoProps extends Omit<React.ImgHTMLAttributes<HTMLImageElement>, "src"> {\n'
        "  creditId?: string;\n"
        "}\n\n"
        f"export function CreditedPhoto({{ creditId = {json.dumps(primary['id'])}, alt, ...props }}: CreditedPhotoProps) {{\n"
        "  const item = PHOTO_CREDITS.find((entry) => entry.id === creditId) ?? PHOTO_CREDITS[0];\n"
        "  return (\n"
        "    <img\n"
        "      src={item.src}\n"
        "      alt={alt ?? item.alt}\n"
        "      width={item.width}\n"
        "      height={item.height}\n"
        '      loading="lazy"\n'
        '      decoding="async"\n'
        '      data-asset-kind="credited-photo"\n'
        "      data-credit-id={item.id}\n"
        "      {...props}\n"
        "    />\n"
        "  );\n"
        "}\n\n"
        "export function PhotoCredits({ className }: { className?: string }) {\n"
        "  return (\n"
        '    <footer className={className} data-asset-credits="photo-credits">\n'
        "      {PHOTO_CREDITS.map((item, idx) => (\n"
        "        <span key={item.id}>\n"
        '          {idx > 0 ? " · " : ""}\n'
        "          {item.source_url ? (\n"
        '            <a href={item.source_url} target="_blank" rel="noopener noreferrer">\n'
        "              {item.title}\n"
        "            </a>\n"
        "          ) : (\n"
        "            item.title\n"
        "          )}\n"
        '          {" by "}\n'
        "          {item.artist}\n"
        '          {" ("}\n'
        "          {item.license_url ? (\n"
        '            <a href={item.license_url} target="_blank" rel="noopener noreferrer">\n'
        "              {item.license}\n"
        "            </a>\n"
        "          ) : (\n"
        "            item.license\n"
        "          )}\n"
        '          {")"}\n'
        "        </span>\n"
        "      ))}\n"
        "    </footer>\n"
        "  );\n"
        "}\n\n"
        f"export const {component_name} = CreditedPhoto;\n"
        "export default CreditedPhoto;\n"
    )
    tsx_path = out_dir / f"{component_name}.tsx"
    tsx_path.write_text(tsx_content, encoding="utf-8")
    return tsx_path


def _import_local_photos(
    from_dir: Path,
    query: str,
    out_dir: Path,
    slug: str,
    component_name: str,
) -> dict[str, Any]:
    if not from_dir.exists() or not from_dir.is_dir():
        raise DesignError(f"photo_source_dir_not_found: {from_dir}")

    allowed_exts = {".jpg", ".jpeg", ".png", ".webp"}
    candidates = sorted(
        p
        for p in from_dir.iterdir()
        if p.is_file() and p.suffix.lower() in allowed_exts
    )
    if not candidates:
        raise DesignError(
            f"photo_no_local_rasters: no .jpg/.jpeg/.png/.webp files found in {from_dir}"
        )

    q_tokens = [tok for tok in re.findall(r"[a-z0-9]+", query.lower()) if tok]
    if q_tokens and query.strip() != "*":
        scored = sorted(
            candidates,
            key=lambda p: (
                -sum(1 for tok in q_tokens if tok in p.stem.lower()),
                p.name,
            ),
        )
        matched = [p for p in scored if any(tok in p.stem.lower() for tok in q_tokens)]
        selected_files = matched if matched else scored
    else:
        selected_files = candidates

    out_dir.mkdir(parents=True, exist_ok=True)
    web_prefix = public_src_prefix(out_dir)
    credits: list[dict[str, Any]] = []

    for idx, src_file in enumerate(selected_files):
        raw_bytes = src_file.read_bytes()
        w, h, mime = read_raster_dimensions(raw_bytes)
        file_slug = slugify(src_file.stem, fallback=f"{slug}-{idx}")
        written = write_raster_asset(
            raw_bytes, mime, out_dir / file_slug, preserve_alpha=(mime == "image/png")
        )
        w_out, h_out, _ = read_raster_dimensions(written.read_bytes())
        src_url = (
            f"{web_prefix}/{written.name}" if web_prefix != "." else f"./{written.name}"
        )
        digest = hashlib.sha256(raw_bytes).hexdigest()[:8]
        credit_id = f"local-{file_slug}-{digest}"
        title = src_file.stem.replace("-", " ").replace("_", " ").strip() or file_slug
        credits.append(
            {
                "id": credit_id,
                "title": title,
                "artist": "Local repository asset",
                "credit": "First-party brand media",
                "license": "First-Party / Local Asset",
                "license_url": "",
                "source": "local",
                "source_url": "",
                "file": written.name,
                "src": src_url,
                "width": w_out or w,
                "height": h_out or h,
                "alt": title,
                "attribution_line": f"Photo: {title} (First-Party / Local Asset)",
            }
        )

    tsx_path = _write_credited_photo_tsx(out_dir, component_name, credits)
    manifest = {
        "kind": "credited-photo",
        "slug": slug,
        "component": component_name,
        "source": "local",
        "tsx_file": tsx_path.name,
        "credits_file": "credits.json",
        "photos": credits,
    }
    (out_dir / "credits.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def run_photo_asset(args: argparse.Namespace) -> dict[str, Any]:
    out_dir, slug, component_name = derive_asset_identity(
        args.query, args.out, kind_suffix="photo"
    )
    if args.from_dir is not None:
        manifest = _import_local_photos(
            Path(args.from_dir), args.query, out_dir, slug, component_name
        )
        return {
            "success": True,
            "verb": "asset",
            "pipeline": "photo",
            "out_dir": str(out_dir),
            **manifest,
        }

    query_text = (args.query or "").strip()
    if not query_text:
        raise DesignError("photo_empty_query: search query cannot be empty")

    params = {
        "action": "query",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": f"filetype:bitmap {query_text}",
        "gsrlimit": "20",
        "prop": "imageinfo|categories",
        "cllimit": "max",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "2560",
        "format": "json",
        "formatversion": "2",
    }
    api_bytes = _http_get_bytes(
        f"{WIKIMEDIA_API_URL}?{urlencode(params)}", accept="application/json"
    )
    try:
        payload = json.loads(api_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DesignError(
            f"wikimedia_invalid_json: could not parse API response: {exc}"
        ) from exc

    verified = filter_wikimedia_candidates(payload)
    if not verified:
        raise DesignError(
            f"wikimedia_no_verified_photo: no >=1600px CC0/PD/CC-BY/CC-BY-SA raster photograph matched {query_text!r}"
        )

    chosen = verified[0]
    img_bytes = _http_get_bytes(
        chosen["download_url"], accept="image/webp,image/jpeg,image/png,*/*"
    )
    w_actual, h_actual, actual_mime = read_raster_dimensions(img_bytes)
    if w_actual < WIKIMEDIA_MIN_WIDTH:
        raise DesignError(
            f"wikimedia_undersized_download: expected width >= {WIKIMEDIA_MIN_WIDTH}px, downloaded {w_actual}px"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    written = write_raster_asset(
        img_bytes, actual_mime, out_dir / slug, preserve_alpha=False
    )
    w_final, h_final, _ = read_raster_dimensions(written.read_bytes())
    web_prefix = public_src_prefix(out_dir)
    src_url = (
        f"{web_prefix}/{written.name}" if web_prefix != "." else f"./{written.name}"
    )

    credit_record = {
        "id": chosen["id"],
        "title": chosen["title"],
        "artist": chosen["artist"],
        "credit": chosen["credit"],
        "license": chosen["license"],
        "license_url": chosen["license_url"],
        "source": "wikimedia-commons",
        "source_url": chosen["source_url"],
        "file": written.name,
        "src": src_url,
        "width": w_final or w_actual,
        "height": h_final or h_actual,
        "alt": chosen["alt"],
        "attribution_line": chosen["attribution_line"],
    }
    credits = [credit_record]
    tsx_path = _write_credited_photo_tsx(out_dir, component_name, credits)

    manifest = {
        "kind": "credited-photo",
        "slug": slug,
        "component": component_name,
        "source": "wikimedia-commons",
        "tsx_file": tsx_path.name,
        "credits_file": "credits.json",
        "photos": credits,
    }
    (out_dir / "credits.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "success": True,
        "verb": "asset",
        "pipeline": "photo",
        "out_dir": str(out_dir),
        **manifest,
    }


# ── CLI Entrypoint ───────────────────────────────────────────────────────────


def _emit_result(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
        return
    pipeline = payload.get("pipeline")
    out_dir = payload.get("out_dir")
    component = payload.get("component")
    if pipeline == "svg":
        plates = len(payload.get("extracted_plates") or [])
        bindings = len(payload.get("token_bindings") or [])
        print(
            f"design asset svg -> {out_dir}/{payload.get('svg_file')} + {component}.tsx "
            f"({payload.get('inline_svg_bytes')}B inline, {plates} extracted plates, {bindings} token bindings)"
        )
    elif pipeline == "layers":
        print(
            f"design asset layers -> {out_dir}/layers.json + {component}.tsx "
            f"({payload.get('plate_count')} registered {payload.get('width')}x{payload.get('height')} plates)"
        )
    else:
        photos = payload.get("photos") or []
        lead = photos[0]["attribution_line"] if photos else "0 photos"
        print(
            f"design asset photo -> {out_dir}/credits.json + {component}.tsx ({len(photos)} photo(s); {lead})"
        )


def run_asset(args: argparse.Namespace) -> int:
    dispatch = {
        "svg": run_svg_asset,
        "layers": run_layers_asset,
        "photo": run_photo_asset,
    }
    handler = dispatch.get(args.kind)
    if handler is None:
        raise DesignError(f"unknown_asset_kind: {args.kind!r}")
    result = handler(args)
    _emit_result(result, bool(getattr(args, "json", False)))
    return 0

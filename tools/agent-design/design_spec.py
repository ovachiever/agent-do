"""Canonical DESIGN.md specification parser, CSS Color 4 OKLCH/OKLab/WCAG engine, 14-rule contract linter, and CSS/Tailwind v4 token compiler."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Any

from design_browser import DesignError

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - fallback for bare system python
    yaml = None


CORE_SCHEMA_KEYS: tuple[str, ...] = (
    "version",
    "name",
    "description",
    "omitted",
    "colors",
    "typography",
    "rounded",
    "spacing",
    "motion",
    "components",
)

ALLOWED_SCHEMA_KEYS: tuple[str, ...] = CORE_SCHEMA_KEYS + (
    "craft",
    "status",
    "primitives",
)

TYPOGRAPHY_PROP_KEYS: frozenset[str] = frozenset(
    {
        "fontFamily",
        "fontSize",
        "fontWeight",
        "lineHeight",
        "letterSpacing",
        "fontFeature",
        "fontVariation",
        "fontStyle",
        "textTransform",
    }
)

MOTION_PROP_KEYS: frozenset[str] = frozenset({"duration", "delay", "timingFunction"})

COMPONENT_PROP_KEYS: frozenset[str] = frozenset(
    {
        "backgroundColor",
        "textColor",
        "borderColor",
        "typography",
        "rounded",
        "padding",
        "gap",
        "size",
        "height",
        "width",
    }
)

CANONICAL_SECTIONS: tuple[str, ...] = (
    "Overview",
    "Colors",
    "Typography",
    "Layout",
    "Elevation & Depth",
    "Shapes",
    "Motion & Micro-interaction",
    "Voice & Content Strategy",
    "Components",
    "Do's and Don'ts",
)

SECTION_ALIASES: dict[str, str] = {
    "overview": "Overview",
    "brand & style": "Overview",
    "brand and style": "Overview",
    "overview & brand": "Overview",
    "colors": "Colors",
    "color": "Colors",
    "color palette": "Colors",
    "colors & palette": "Colors",
    "palette": "Colors",
    "typography": "Typography",
    "type": "Typography",
    "type scale": "Typography",
    "fonts & typography": "Typography",
    "layout": "Layout",
    "layout & spacing": "Layout",
    "layout and spacing": "Layout",
    "spacing & layout": "Layout",
    "grid & layout": "Layout",
    "elevation & depth": "Elevation & Depth",
    "elevation and depth": "Elevation & Depth",
    "elevation": "Elevation & Depth",
    "depth & elevation": "Elevation & Depth",
    "surfaces & elevation": "Elevation & Depth",
    "shapes": "Shapes",
    "shape": "Shapes",
    "shapes & borders": "Shapes",
    "border radius & shapes": "Shapes",
    "corners & shapes": "Shapes",
    "motion & micro-interaction": "Motion & Micro-interaction",
    "motion & micro-interactions": "Motion & Micro-interaction",
    "motion and micro-interaction": "Motion & Micro-interaction",
    "motion and micro-interactions": "Motion & Micro-interaction",
    "motion": "Motion & Micro-interaction",
    "animation & motion": "Motion & Micro-interaction",
    "voice & content strategy": "Voice & Content Strategy",
    "voice and content strategy": "Voice & Content Strategy",
    "voice & tone": "Voice & Content Strategy",
    "content strategy": "Voice & Content Strategy",
    "copy & voice": "Voice & Content Strategy",
    "components": "Components",
    "component tokens": "Components",
    "ui components": "Components",
    "do's and don'ts": "Do's and Don'ts",
    "dos and don'ts": "Do's and Don'ts",
    "do's & don'ts": "Do's and Don'ts",
    "dos & don'ts": "Do's and Don'ts",
    "dos and donts": "Do's and Don'ts",
    "guardrails": "Do's and Don'ts",
}

SECTION_TO_TOKEN_KEY: dict[str, str] = {
    "Colors": "colors",
    "Typography": "typography",
    "Layout": "spacing",
    "Shapes": "rounded",
    "Motion & Micro-interaction": "motion",
    "Components": "components",
}

TOKEN_CATEGORIES: tuple[str, ...] = (
    "colors",
    "typography",
    "rounded",
    "spacing",
    "motion",
)

MAX_REF_DEPTH = 10

_DTCG_REF_RE = re.compile(r"\{([A-Za-z0-9_.-]+)\}")
_INLINE_PATH_REF_RE = re.compile(r"`@([A-Za-z0-9_./-]+)`")

_COPY_PLACEHOLDER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"lorem\s+ipsum", re.IGNORECASE), "Lorem ipsum placeholder"),
    (re.compile(r"dolor\s+sit\s+amet", re.IGNORECASE), "Latin placeholder copy"),
    (re.compile(r"\[\s*placeholder[^\]]*\]", re.IGNORECASE), "[placeholder] marker"),
    (re.compile(r"<\s*placeholder[^>]*>", re.IGNORECASE), "<placeholder> marker"),
    (re.compile(r"\[\s*tbd\s*\]|\btbd\b", re.IGNORECASE), "TBD marker"),
    (re.compile(r"\[\s*todo\s*\]|\btodo:\b", re.IGNORECASE), "TODO marker"),
    (re.compile(r"\[\s*insert\s+[^\]]+\]", re.IGNORECASE), "[insert ...] marker"),
)

_COPY_BUZZWORD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bseamlessly\b", re.IGNORECASE), "marketing buzzword 'seamlessly'"),
    (
        re.compile(r"\belevate\s+your\b", re.IGNORECASE),
        "marketing buzzword 'elevate your'",
    ),
    (
        re.compile(r"\bunlock\s+the\s+power\b", re.IGNORECASE),
        "marketing buzzword 'unlock the power'",
    ),
    (re.compile(r"\bsupercharge\b", re.IGNORECASE), "marketing buzzword 'supercharge'"),
    (
        re.compile(r"\bgame-changer\b", re.IGNORECASE),
        "marketing buzzword 'game-changer'",
    ),
    (
        re.compile(r"\bnext-generation\b", re.IGNORECASE),
        "marketing buzzword 'next-generation'",
    ),
    (
        re.compile(r"\brevolutionize\b", re.IGNORECASE),
        "marketing buzzword 'revolutionize'",
    ),
    (
        re.compile(r"\bcutting-edge\b", re.IGNORECASE),
        "marketing buzzword 'cutting-edge'",
    ),
    (re.compile(r"\breimagining\b", re.IGNORECASE), "marketing buzzword 'reimagining'"),
    (
        re.compile(r"\bempower\s+your\b", re.IGNORECASE),
        "marketing buzzword 'empower your'",
    ),
    (re.compile(r"\bdelve\s+into\b", re.IGNORECASE), "synthetic phrase 'delve into'"),
    (
        re.compile(r"\bin\s+today's\s+fast-paced\b", re.IGNORECASE),
        "synthetic phrase 'in today's fast-paced'",
    ),
    (
        re.compile(r"\bNot\s+[^.!?\n]{2,50}\.\s+Just\s+[^.!?\n]{2,50}\."),
        "aphoristic marketing cadence ('Not X. Just Y.')",
    ),
    (
        re.compile(r"\bWhere\s+[A-Za-z-]+\s+meets\s+[A-Za-z-]+\b", re.IGNORECASE),
        "marketing aphorism ('Where X meets Y')",
    ),
)

_TOKEN_LIKE_FENCE_RE = re.compile(
    r"(?:--(?:color|font|space|radius|text|duration)-[a-z0-9-]+\s*:|"
    r"^\s*\"?(?:colors|typography|rounded|spacing|motion|components)\"?\s*:\s*[\{\n]|"
    r"\boklch\(\s*\d)",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class ParsedColor:
    """Normalized CSS Color 4 representation carrying both sRGB [0..1] and OKLab."""

    r: float
    g: float
    b: float
    a: float
    ok_l: float
    ok_a: float
    ok_b: float
    achromatic: bool = False


def _clamp01(val: float) -> float:
    if val <= 0.0:
        return 0.0
    if val >= 1.0:
        return 1.0
    return val


def _srgb_to_linear_channel(channel: float) -> float:
    c = _clamp01(channel)
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb_channel(linear: float) -> float:
    u = _clamp01(linear)
    if u <= 0.0031308:
        return 12.92 * u
    return 1.055 * (u ** (1.0 / 2.4)) - 0.055


def _cbrt_signed(val: float) -> float:
    if val >= 0.0:
        return val ** (1.0 / 3.0)
    return -((-val) ** (1.0 / 3.0))


def _linear_srgb_to_oklab(
    r_lin: float, g_lin: float, b_lin: float
) -> tuple[float, float, float]:
    l_lms = 0.4122214708 * r_lin + 0.5363325363 * g_lin + 0.0514459929 * b_lin
    m_lms = 0.2119034982 * r_lin + 0.6806995451 * g_lin + 0.1073969566 * b_lin
    s_lms = 0.0883024619 * r_lin + 0.2817188376 * g_lin + 0.6299787005 * b_lin

    l_root = _cbrt_signed(l_lms)
    m_root = _cbrt_signed(m_lms)
    s_root = _cbrt_signed(s_lms)

    ok_l = 0.2104542553 * l_root + 0.7936177850 * m_root - 0.0040720468 * s_root
    ok_a = 1.9779984951 * l_root - 2.4285922050 * m_root + 0.4505937099 * s_root
    ok_b = 0.0259040371 * l_root + 0.7827717662 * m_root - 0.8086757660 * s_root
    return ok_l, ok_a, ok_b


def _oklab_to_linear_srgb_raw(
    ok_l: float, ok_a: float, ok_b: float
) -> tuple[float, float, float]:
    l_root = ok_l + 0.3963377774 * ok_a + 0.2158037573 * ok_b
    m_root = ok_l - 0.1055613458 * ok_a - 0.0638541728 * ok_b
    s_root = ok_l - 0.0894841775 * ok_a - 1.2914855480 * ok_b

    l_lms = l_root * l_root * l_root
    m_lms = m_root * m_root * m_root
    s_lms = s_root * s_root * s_root

    r_lin = +4.0767416621 * l_lms - 3.3077115913 * m_lms + 0.2309699292 * s_lms
    g_lin = -1.2684380046 * l_lms + 2.6097574011 * m_lms - 0.3413193965 * s_lms
    b_lin = -0.0041960863 * l_lms - 0.7034186147 * m_lms + 1.7076147010 * s_lms
    return r_lin, g_lin, b_lin


def _oklab_to_srgb_gamut_mapped(
    ok_l: float, ok_a: float, ok_b: float
) -> tuple[float, float, float]:
    """Convert OKLab -> sRGB [0..1] with CSS Color 4 constant-lightness chroma gamut reduction."""
    if ok_l <= 0.0:
        return 0.0, 0.0, 0.0
    if ok_l >= 1.0:
        return 1.0, 1.0, 1.0

    r_lin, g_lin, b_lin = _oklab_to_linear_srgb_raw(ok_l, ok_a, ok_b)
    if (
        -1e-6 <= r_lin <= 1.000001
        and -1e-6 <= g_lin <= 1.000001
        and -1e-6 <= b_lin <= 1.000001
    ):
        return (
            _linear_to_srgb_channel(r_lin),
            _linear_to_srgb_channel(g_lin),
            _linear_to_srgb_channel(b_lin),
        )

    low, high = 0.0, 1.0
    for _ in range(18):
        mid = 0.5 * (low + high)
        mr, mg, mb = _oklab_to_linear_srgb_raw(ok_l, ok_a * mid, ok_b * mid)
        if (
            mr >= -1e-5
            and mg >= -1e-5
            and mb >= -1e-5
            and mr <= 1.00001
            and mg <= 1.00001
            and mb <= 1.00001
        ):
            low = mid
        else:
            high = mid

    gr, gg, gb = _oklab_to_linear_srgb_raw(ok_l, ok_a * low, ok_b * low)
    return (
        _linear_to_srgb_channel(gr),
        _linear_to_srgb_channel(gg),
        _linear_to_srgb_channel(gb),
    )


def _from_srgb(r: float, g: float, b: float, a: float = 1.0) -> ParsedColor:
    rc, gc, bc, ac = _clamp01(r), _clamp01(g), _clamp01(b), _clamp01(a)
    ok_l, ok_a, ok_b = _linear_srgb_to_oklab(
        _srgb_to_linear_channel(rc),
        _srgb_to_linear_channel(gc),
        _srgb_to_linear_channel(bc),
    )
    chroma = math.hypot(ok_a, ok_b)
    return ParsedColor(rc, gc, bc, ac, ok_l, ok_a, ok_b, achromatic=(chroma < 1e-5))


def _from_oklab(ok_l: float, ok_a: float, ok_b: float, a: float = 1.0) -> ParsedColor:
    lc = _clamp01(ok_l)
    r, g, b = _oklab_to_srgb_gamut_mapped(lc, ok_a, ok_b)
    chroma = math.hypot(ok_a, ok_b)
    return ParsedColor(r, g, b, _clamp01(a), lc, ok_a, ok_b, achromatic=(chroma < 1e-5))


def _parse_alpha(token: str) -> float:
    raw = token.strip()
    if raw.lower() == "none":
        return 0.0
    if raw.endswith("%"):
        return _clamp01(float(raw[:-1]) / 100.0)
    val = float(raw)
    if val < 0.0 or val > 1.0:
        raise ValueError(f"alpha '{raw}' out of [0, 1] range")
    return val


def _parse_angle_deg(token: str) -> float:
    raw = token.strip().lower()
    if raw == "none":
        return 0.0
    if raw.endswith("deg"):
        return float(raw[:-3]) % 360.0
    if raw.endswith("grad"):
        return (float(raw[:-4]) * 0.9) % 360.0
    if raw.endswith("rad"):
        return math.degrees(float(raw[:-3])) % 360.0
    if raw.endswith("turn"):
        return (float(raw[:-4]) * 360.0) % 360.0
    return float(raw) % 360.0


def _split_top_level(expr: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ValueError(f"unbalanced parentheses in '{expr}'")
        elif ch == sep and depth == 0:
            parts.append(expr[start:idx].strip())
            start = idx + 1
    if depth != 0:
        raise ValueError(f"unbalanced parentheses in '{expr}'")
    parts.append(expr[start:].strip())
    return parts


def _split_func_channels_and_alpha(inner: str) -> tuple[list[str], float]:
    """Parse CSS Color 4 space/slash or legacy comma channel syntax."""
    if "/" in inner and "(" not in inner:
        left, right = inner.split("/", 1)
        alpha = _parse_alpha(right)
        channels = [tok for tok in re.split(r"[\s,]+", left.strip()) if tok]
        return channels, alpha

    if "," in inner:
        parts = _split_top_level(inner, ",")
        if len(parts) == 4:
            return parts[:3], _parse_alpha(parts[3])
        if len(parts) == 3:
            return parts, 1.0
        raise ValueError(f"expected 3 or 4 channels, got {len(parts)} in '{inner}'")

    slash_parts = _split_top_level(inner, "/")
    if len(slash_parts) > 2:
        raise ValueError(f"multiple '/' separators in '{inner}'")
    alpha = _parse_alpha(slash_parts[1]) if len(slash_parts) == 2 else 1.0
    channels = [tok for tok in slash_parts[0].split() if tok]
    if len(channels) != 3:
        raise ValueError(f"expected 3 channels in '{inner}', got {len(channels)}")
    return channels, alpha


def _interpolate_hue_deg(h1: float, h2: float, weight2: float, mode: str) -> float:
    diff = (h2 - h1) % 360.0
    if mode == "shorter":
        if diff > 180.0:
            diff -= 360.0
    elif mode == "longer":
        if 0.0 < diff < 180.0:
            diff -= 360.0
        elif diff == 0.0:
            diff = 360.0
    elif mode == "increasing":
        pass
    elif mode == "decreasing":
        if diff > 0.0:
            diff -= 360.0
    else:
        raise ValueError(f"unsupported hue interpolation mode '{mode}'")
    return (h1 + diff * weight2) % 360.0


def _parse_color_mix(inner: str) -> ParsedColor:
    args = _split_top_level(inner, ",")
    if len(args) != 3:
        raise ValueError(
            f"color-mix() expects 3 comma-separated arguments, got {len(args)}"
        )

    space_spec = args[0].strip().lower()
    if not space_spec.startswith("in "):
        raise ValueError(
            f"color-mix() must start with 'in <colorspace>', got '{args[0]}'"
        )
    space_tokens = space_spec[3:].split()
    if not space_tokens:
        raise ValueError("missing colorspace in color-mix()")
    colorspace = space_tokens[0]
    hue_mode = "shorter"
    if len(space_tokens) > 1:
        if len(space_tokens) == 3 and space_tokens[2] == "hue":
            hue_mode = space_tokens[1]
        else:
            raise ValueError(f"invalid hue interpolation syntax '{args[0]}'")

    def _extract_color_pct(arg: str) -> tuple[ParsedColor, float | None]:
        raw = arg.strip()
        pct_match = re.search(r"\s+([+-]?(?:\d+\.?\d*|\.\d+))%\s*$", raw)
        if pct_match:
            pct = float(pct_match.group(1))
            if pct < 0.0 or pct > 100.0:
                raise ValueError(f"color-mix percentage {pct}% out of [0%, 100%]")
            color_expr = raw[: pct_match.start()].strip()
            return parse_color(color_expr), pct
        return parse_color(raw), None

    c1, p1 = _extract_color_pct(args[1])
    c2, p2 = _extract_color_pct(args[2])

    if p1 is None and p2 is None:
        p1, p2 = 50.0, 50.0
    elif p1 is None and p2 is not None:
        p1 = 100.0 - p2
    elif p2 is None and p1 is not None:
        p2 = 100.0 - p1
    assert p1 is not None and p2 is not None

    total = p1 + p2
    if total <= 0.0:
        raise ValueError("color-mix percentages cannot sum to 0%")
    alpha_mult = min(1.0, total / 100.0)
    w1 = p1 / total
    w2 = p2 / total

    out_alpha = (c1.a * w1 + c2.a * w2) * alpha_mult
    denom = c1.a * w1 + c2.a * w2
    pw1 = (c1.a * w1 / denom) if denom > 1e-9 else w1
    pw2 = 1.0 - pw1

    if colorspace == "srgb":
        return _from_srgb(
            c1.r * pw1 + c2.r * pw2,
            c1.g * pw1 + c2.g * pw2,
            c1.b * pw1 + c2.b * pw2,
            out_alpha,
        )
    if colorspace == "srgb-linear":
        r_lin = (
            _srgb_to_linear_channel(c1.r) * pw1 + _srgb_to_linear_channel(c2.r) * pw2
        )
        g_lin = (
            _srgb_to_linear_channel(c1.g) * pw1 + _srgb_to_linear_channel(c2.g) * pw2
        )
        b_lin = (
            _srgb_to_linear_channel(c1.b) * pw1 + _srgb_to_linear_channel(c2.b) * pw2
        )
        return _from_srgb(
            _linear_to_srgb_channel(r_lin),
            _linear_to_srgb_channel(g_lin),
            _linear_to_srgb_channel(b_lin),
            out_alpha,
        )
    if colorspace == "oklab":
        return _from_oklab(
            c1.ok_l * pw1 + c2.ok_l * pw2,
            c1.ok_a * pw1 + c2.ok_a * pw2,
            c1.ok_b * pw1 + c2.ok_b * pw2,
            out_alpha,
        )
    if colorspace == "oklch":
        ch1 = math.hypot(c1.ok_a, c1.ok_b)
        ch2 = math.hypot(c2.ok_a, c2.ok_b)
        h1 = math.degrees(math.atan2(c1.ok_b, c1.ok_a)) % 360.0
        h2 = math.degrees(math.atan2(c2.ok_b, c2.ok_a)) % 360.0
        if c1.achromatic and c2.achromatic:
            hue = 0.0
        elif c1.achromatic:
            hue = h2
        elif c2.achromatic:
            hue = h1
        else:
            hue = _interpolate_hue_deg(h1, h2, pw2, hue_mode)
        ok_l = c1.ok_l * pw1 + c2.ok_l * pw2
        chroma = ch1 * pw1 + ch2 * pw2
        rad = math.radians(hue)
        return _from_oklab(
            ok_l, chroma * math.cos(rad), chroma * math.sin(rad), out_alpha
        )

    raise ValueError(f"unsupported color-mix colorspace '{colorspace}'")


_NAMED_SRGB: dict[str, tuple[float, float, float]] = {
    "black": (0.0, 0.0, 0.0),
    "white": (1.0, 1.0, 1.0),
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 128.0 / 255.0, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "gray": (128.0 / 255.0, 128.0 / 255.0, 128.0 / 255.0),
    "grey": (128.0 / 255.0, 128.0 / 255.0, 128.0 / 255.0),
    "silver": (192.0 / 255.0, 192.0 / 255.0, 192.0 / 255.0),
    "maroon": (128.0 / 255.0, 0.0, 0.0),
    "olive": (128.0 / 255.0, 128.0 / 255.0, 0.0),
    "lime": (0.0, 1.0, 0.0),
    "aqua": (0.0, 1.0, 1.0),
    "cyan": (0.0, 1.0, 1.0),
    "teal": (0.0, 128.0 / 255.0, 128.0 / 255.0),
    "navy": (0.0, 0.0, 128.0 / 255.0),
    "fuchsia": (1.0, 0.0, 1.0),
    "magenta": (1.0, 0.0, 1.0),
    "purple": (128.0 / 255.0, 0.0, 128.0 / 255.0),
    "yellow": (1.0, 1.0, 0.0),
    "orange": (1.0, 165.0 / 255.0, 0.0),
}

_NON_BOUNDABLE_PAINTS: frozenset[str] = frozenset(
    {
        "",
        "none",
        "transparent",
        "currentcolor",
        "inherit",
        "initial",
        "unset",
    }
)


def parse_color(value: str) -> ParsedColor:
    """Parse #hex (3/4/6/8), named CSS colors, rgb/rgba, hsl/hsla, oklab, oklch, and color-mix() from first principles."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("color value must be a non-empty string")
    raw = value.strip()
    lowered = raw.lower()
    if lowered in _NAMED_SRGB:
        r_n, g_n, b_n = _NAMED_SRGB[lowered]
        return _from_srgb(r_n, g_n, b_n, 1.0)

    if raw.startswith("#"):
        hex_digits = raw[1:]
        if not re.fullmatch(r"[0-9a-fA-F]+", hex_digits):
            raise ValueError(f"invalid hex color '{raw}'")
        if len(hex_digits) == 3:
            r = int(hex_digits[0] * 2, 16) / 255.0
            g = int(hex_digits[1] * 2, 16) / 255.0
            b = int(hex_digits[2] * 2, 16) / 255.0
            return _from_srgb(r, g, b, 1.0)
        if len(hex_digits) == 4:
            r = int(hex_digits[0] * 2, 16) / 255.0
            g = int(hex_digits[1] * 2, 16) / 255.0
            b = int(hex_digits[2] * 2, 16) / 255.0
            a = int(hex_digits[3] * 2, 16) / 255.0
            return _from_srgb(r, g, b, a)
        if len(hex_digits) == 6:
            r = int(hex_digits[0:2], 16) / 255.0
            g = int(hex_digits[2:4], 16) / 255.0
            b = int(hex_digits[4:6], 16) / 255.0
            return _from_srgb(r, g, b, 1.0)
        if len(hex_digits) == 8:
            r = int(hex_digits[0:2], 16) / 255.0
            g = int(hex_digits[2:4], 16) / 255.0
            b = int(hex_digits[4:6], 16) / 255.0
            a = int(hex_digits[6:8], 16) / 255.0
            return _from_srgb(r, g, b, a)
        raise ValueError(f"invalid hex color length in '{raw}'")

    open_idx = raw.find("(")
    if open_idx <= 0 or not raw.endswith(")"):
        raise ValueError(f"unsupported color format '{raw}'")
    fn_name = raw[:open_idx].strip().lower()
    inner = raw[open_idx + 1 : -1].strip()

    if fn_name == "color-mix":
        return _parse_color_mix(inner)

    if fn_name in ("rgb", "rgba"):
        channels, alpha = _split_func_channels_and_alpha(inner)
        rgb_vals: list[float] = []
        for ch in channels:
            if ch.lower() == "none":
                rgb_vals.append(0.0)
            elif ch.endswith("%"):
                rgb_vals.append(_clamp01(float(ch[:-1]) / 100.0))
            else:
                rgb_vals.append(_clamp01(float(ch) / 255.0))
        return _from_srgb(rgb_vals[0], rgb_vals[1], rgb_vals[2], alpha)

    if fn_name in ("hsl", "hsla"):
        channels, alpha = _split_func_channels_and_alpha(inner)
        hue = _parse_angle_deg(channels[0])
        if not channels[1].endswith("%") or not channels[2].endswith("%"):
            raise ValueError(
                f"hsl() saturation and lightness must be percentages in '{raw}'"
            )
        sat = _clamp01(float(channels[1][:-1]) / 100.0)
        light = _clamp01(float(channels[2][:-1]) / 100.0)
        chroma = (1.0 - abs(2.0 * light - 1.0)) * sat
        x_val = chroma * (1.0 - abs(((hue / 60.0) % 2.0) - 1.0))
        m_val = light - chroma / 2.0
        sector = int(hue // 60.0) % 6
        if sector == 0:
            r1, g1, b1 = chroma, x_val, 0.0
        elif sector == 1:
            r1, g1, b1 = x_val, chroma, 0.0
        elif sector == 2:
            r1, g1, b1 = 0.0, chroma, x_val
        elif sector == 3:
            r1, g1, b1 = 0.0, x_val, chroma
        elif sector == 4:
            r1, g1, b1 = x_val, 0.0, chroma
        else:
            r1, g1, b1 = chroma, 0.0, x_val
        return _from_srgb(r1 + m_val, g1 + m_val, b1 + m_val, alpha)

    if fn_name == "oklab":
        channels, alpha = _split_func_channels_and_alpha(inner)
        l_tok, a_tok, b_tok = channels
        ok_l = (
            0.0
            if l_tok.lower() == "none"
            else (float(l_tok[:-1]) / 100.0 if l_tok.endswith("%") else float(l_tok))
        )
        if ok_l < 0.0 or ok_l > 1.0:
            raise ValueError(f"oklab() lightness '{l_tok}' out of [0, 1] / [0%, 100%]")
        ok_a = (
            0.0
            if a_tok.lower() == "none"
            else (
                (float(a_tok[:-1]) / 100.0) * 0.4
                if a_tok.endswith("%")
                else float(a_tok)
            )
        )
        ok_b = (
            0.0
            if b_tok.lower() == "none"
            else (
                (float(b_tok[:-1]) / 100.0) * 0.4
                if b_tok.endswith("%")
                else float(b_tok)
            )
        )
        return _from_oklab(ok_l, ok_a, ok_b, alpha)

    if fn_name == "oklch":
        channels, alpha = _split_func_channels_and_alpha(inner)
        l_tok, c_tok, h_tok = channels
        ok_l = (
            0.0
            if l_tok.lower() == "none"
            else (float(l_tok[:-1]) / 100.0 if l_tok.endswith("%") else float(l_tok))
        )
        if ok_l < 0.0 or ok_l > 1.0:
            raise ValueError(f"oklch() lightness '{l_tok}' out of [0, 1] / [0%, 100%]")
        chroma = (
            0.0
            if c_tok.lower() == "none"
            else (
                (float(c_tok[:-1]) / 100.0) * 0.4
                if c_tok.endswith("%")
                else float(c_tok)
            )
        )
        if chroma < 0.0:
            raise ValueError(f"oklch() chroma '{c_tok}' cannot be negative")
        achromatic = chroma == 0.0 or h_tok.strip().lower() == "none"
        hue_deg = 0.0 if achromatic else _parse_angle_deg(h_tok)
        rad = math.radians(hue_deg)
        ok_a = 0.0 if achromatic else chroma * math.cos(rad)
        ok_b = 0.0 if achromatic else chroma * math.sin(rad)
        parsed = _from_oklab(ok_l, ok_a, ok_b, alpha)
        return ParsedColor(
            parsed.r, parsed.g, parsed.b, parsed.a, parsed.ok_l, ok_a, ok_b, achromatic
        )

    raise ValueError(f"unsupported color function '{fn_name}()' in '{raw}'")


def relative_luminance(color: str | ParsedColor) -> float:
    """Compute WCAG 2.1 relative luminance Y in [0.0, 1.0]."""
    parsed = parse_color(color) if isinstance(color, str) else color
    r_lin = _srgb_to_linear_channel(parsed.r)
    g_lin = _srgb_to_linear_channel(parsed.g)
    b_lin = _srgb_to_linear_channel(parsed.b)
    return 0.2126 * r_lin + 0.7152 * g_lin + 0.0722 * b_lin


def contrast_ratio(
    foreground: str | ParsedColor, background: str | ParsedColor
) -> float:
    """Compute WCAG 2.1 contrast ratio (L1 + 0.05) / (L2 + 0.05) with alpha compositing."""
    fg = parse_color(foreground) if isinstance(foreground, str) else foreground
    bg = parse_color(background) if isinstance(background, str) else background
    if fg.a < 1.0:
        fg = _from_srgb(
            fg.r * fg.a + bg.r * (1.0 - fg.a),
            fg.g * fg.a + bg.g * (1.0 - fg.a),
            fg.b * fg.a + bg.b * (1.0 - fg.a),
            1.0,
        )
    y_fg = relative_luminance(fg)
    y_bg = relative_luminance(bg)
    lighter = max(y_fg, y_bg)
    darker = min(y_fg, y_bg)
    return (lighter + 0.05) / (darker + 0.05)


def parse_color_to_oklab(value: str) -> tuple[float, float, float] | None:
    """Parse a CSS color expression into perceptual OKLab (L, a, b), ignoring transparent/non-paint values."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lower = text.lower()
    if lower in _NON_BOUNDABLE_PAINTS or lower.startswith(("url(", "var(")):
        return None
    try:
        parsed = parse_color(text)
    except ValueError:
        return None
    if parsed.a <= 0.0:
        return None
    return (parsed.ok_l, parsed.ok_a, parsed.ok_b)


def oklab_distance(
    c1: ParsedColor | tuple[float, float, float],
    c2: ParsedColor | tuple[float, float, float],
) -> float:
    """Compute Euclidean perceptual distance between two OKLab colors."""
    l1, a1, b1 = (c1.ok_l, c1.ok_a, c1.ok_b) if isinstance(c1, ParsedColor) else c1
    l2, a2, b2 = (c2.ok_l, c2.ok_a, c2.ok_b) if isinstance(c2, ParsedColor) else c2
    return math.sqrt((l1 - l2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)


def parse_css_color_rgb(value: str) -> tuple[int, int, int] | None:
    """Parse a CSS color expression into sRGB byte triple (0..255), returning None if invalid."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = parse_color(value)
    except ValueError:
        return None
    return (round(parsed.r * 255), round(parsed.g * 255), round(parsed.b * 255))


# CSS Color 4 sample conversion matrices, D65 throughout:
# https://www.w3.org/TR/css-color-4/#color-conversion-code
_SRGB_TO_XYZ = (
    (506752 / 1228815, 87881 / 245763, 12673 / 70218),
    (87098 / 409605, 175762 / 245763, 12673 / 175545),
    (7918 / 409605, 87881 / 737289, 1001167 / 1053270),
)
_XYZ_TO_SRGB = (
    (12831 / 3959, -329 / 214, -1974 / 3959),
    (-851781 / 878810, 1648619 / 878810, 36519 / 878810),
    (705 / 12673, -2585 / 12673, 705 / 667),
)
_XYZ_TO_P3 = (
    (446124 / 178915, -333277 / 357830, -72051 / 178915),
    (-14852 / 17905, 63121 / 35810, 423 / 17905),
    (11844 / 330415, -50337 / 660830, 316169 / 330415),
)


def _matrix_rgb(matrix: Any, vector: Any) -> tuple[float, float, float]:
    x, y, z = (sum(a * b for a, b in zip(row, vector)) for row in matrix)
    return x, y, z


def _oklab_to_xyz(lightness: float, a: float, b: float) -> tuple[float, float, float]:
    lms = _matrix_rgb(
        (
            (1.0, 0.3963377773761749, 0.2158037573099136),
            (1.0, -0.1055613458156586, -0.0638541728258133),
            (1.0, -0.0894841775298119, -1.2914855480194092),
        ),
        (lightness, a, b),
    )
    return _matrix_rgb(
        (
            (1.2268798758459243, -0.5578149944602171, 0.2813910456659647),
            (-0.0405757452148008, 1.1122868032803170, -0.0717110580655164),
            (-0.0763729366746601, -0.4214933324022432, 1.5869240198367816),
        ),
        tuple(v**3 for v in lms),
    )


def _xyz_to_encoded_rgb(xyz: Any, matrix: Any) -> tuple[float, float, float]:
    # Clamp only in the destination gamut, never in an intermediate sRGB space.
    r, g, b = (_linear_to_srgb_channel(v) for v in _matrix_rgb(matrix, xyz))
    return r, g, b


def oklch_to_display_p3(l: float, c: float, h_deg: float) -> tuple[float, float, float]:  # noqa: E741 - public color-coordinate API
    """Convert normalized OKLCH to encoded Display-P3, clipping destination channels."""
    if not all(math.isfinite(v) for v in (l, c, h_deg)) or c < 0:
        raise ValueError("OKLCH requires finite coordinates and nonnegative chroma")
    angle = math.radians(h_deg)
    xyz = _oklab_to_xyz(_clamp01(l), c * math.cos(angle), c * math.sin(angle))
    return _xyz_to_encoded_rgb(xyz, _XYZ_TO_P3)


def resolve_color_targets(value: str) -> dict[str, Any]:
    """Resolve a literal after DTCG expansion into native sRGB and Display-P3."""
    parsed = parse_color(value)
    if not all(math.isfinite(v) for v in vars(parsed).values()):
        raise ValueError(f"Non-finite color: {value!r}")
    if value.strip().lower().startswith(("oklch(", "oklab(")):
        xyz = _oklab_to_xyz(parsed.ok_l, parsed.ok_a, parsed.ok_b)
        srgb = _xyz_to_encoded_rgb(xyz, _XYZ_TO_SRGB)
    else:
        srgb = (parsed.r, parsed.g, parsed.b)
        xyz = _matrix_rgb(_SRGB_TO_XYZ, tuple(_srgb_to_linear_channel(v) for v in srgb))
    p3 = _xyz_to_encoded_rgb(xyz, _XYZ_TO_P3)
    r, g, b = (int(math.floor(v * 255 + 0.5)) for v in srgb)
    native = (
        f"rgba({r}, {g}, {b}, {parsed.a:.9g})"
        if parsed.a < 1.0
        else f"#{r:02X}{g:02X}{b:02X}"
    )
    return {"hex": native, "srgb": (*srgb, parsed.a), "display_p3": (*p3, parsed.a)}


def _stdlib_yaml_load(text: str) -> Any:
    """Quote-aware indentation-based YAML subset loader when PyYAML is absent on bare Python."""

    def _split_flow_items(expr: str, sep: str = ",") -> list[str]:
        parts: list[str] = []
        depth_paren = 0
        depth_bracket = 0
        depth_brace = 0
        in_s = False
        in_d = False
        start = 0
        for idx, ch in enumerate(expr):
            if ch == "'" and not in_d:
                in_s = not in_s
            elif ch == '"' and not in_s and (idx == 0 or expr[idx - 1] != "\\"):
                in_d = not in_d
            elif not in_s and not in_d:
                if ch == "(":
                    depth_paren += 1
                elif ch == ")":
                    depth_paren -= 1
                elif ch == "[":
                    depth_bracket += 1
                elif ch == "]":
                    depth_bracket -= 1
                elif ch == "{":
                    depth_brace += 1
                elif ch == "}":
                    depth_brace -= 1
                elif (
                    ch == sep
                    and depth_paren == 0
                    and depth_bracket == 0
                    and depth_brace == 0
                ):
                    parts.append(expr[start:idx].strip())
                    start = idx + 1
                if depth_paren < 0 or depth_bracket < 0 or depth_brace < 0:
                    raise ValueError(f"unbalanced delimiter in '{expr}'")
        if in_s or in_d or depth_paren != 0 or depth_bracket != 0 or depth_brace != 0:
            raise ValueError(f"unclosed quote or bracket in '{expr}'")
        parts.append(expr[start:].strip())
        return parts

    def _parse_scalar(raw: str) -> Any:
        val = raw.strip()
        if not val or val in ("null", "Null", "NULL", "~"):
            return None
        if val in ("true", "True", "TRUE"):
            return True
        if val in ("false", "False", "FALSE"):
            return False
        if val[0] in ('"', "'"):
            quote = val[0]
            if (
                len(val) < 2
                or not val.endswith(quote)
                or (
                    quote == '"'
                    and len(val) >= 2
                    and val[-2] == "\\"
                    and not val.endswith('\\\\"')
                )
            ):
                raise ValueError(f"unclosed quoted scalar '{val}'")
            inner = val[1:-1]
            if quote == '"':
                return inner.replace('\\"', '"').replace("\\\\", "\\")
            return inner.replace("''", "'")
        if val.startswith("["):
            if not val.endswith("]"):
                raise ValueError(f"unclosed flow sequence '{val}'")
            inner = val[1:-1].strip()
            if not inner:
                return []
            return [
                _parse_scalar(part)
                for part in _split_flow_items(inner, ",")
                if part != ""
            ]
        if val.startswith("{"):
            if not val.endswith("}"):
                raise ValueError(f"unclosed flow mapping '{val}'")
            inner = val[1:-1].strip()
            if not inner:
                return {}
            out: dict[str, Any] = {}
            for entry in _split_flow_items(inner, ","):
                if not entry:
                    continue
                if ":" not in entry:
                    raise ValueError(f"invalid inline mapping entry '{entry}'")
                k, v = entry.split(":", 1)
                key_parsed = _parse_scalar(k)
                out[str(key_parsed)] = _parse_scalar(v)
            return out
        if val.endswith(("]", "}")):
            raise ValueError(f"unexpected closing bracket in '{val}'")
        if re.fullmatch(r"[+-]?\d+", val):
            return int(val)
        if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)", val):
            return float(val)
        return val

    def _strip_comment(line: str) -> str:
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise ValueError("YAML indentation cannot use tab characters")
        in_single = False
        in_double = False
        for idx, ch in enumerate(line):
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single and (idx == 0 or line[idx - 1] != "\\"):
                in_double = not in_double
            elif ch == "#" and not in_single and not in_double:
                if idx == 0 or line[idx - 1].isspace():
                    return line[:idx].rstrip()
        if in_single or in_double:
            raise ValueError(f"unclosed quote in YAML line: {line.strip()}")
        return line.rstrip()

    cleaned: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        stripped = _strip_comment(raw_line)
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        cleaned.append((indent, stripped.strip()))

    if not cleaned:
        return None

    def _parse_block(pos: int, base_indent: int) -> tuple[Any, int]:
        if pos >= len(cleaned):
            return None, pos
        indent, content = cleaned[pos]
        if content.startswith("- ") or content == "-":
            items: list[Any] = []
            while pos < len(cleaned):
                cur_indent, cur = cleaned[pos]
                if cur_indent < base_indent or not (cur.startswith("- ") or cur == "-"):
                    break
                if cur_indent > base_indent:
                    raise ValueError(f"unexpected list indentation at '{cur}'")
                rest = cur[1:].strip()
                pos += 1
                if not rest:
                    val, pos = _parse_block(pos, base_indent + 2)
                    items.append(val)
                elif ":" in rest and not rest.startswith(('"', "'", "{", "[")):
                    k_part, v_part = rest.split(":", 1)
                    item_dict: dict[str, Any] = {}
                    k_str = str(_parse_scalar(k_part))
                    if v_part.strip():
                        item_dict[k_str] = _parse_scalar(v_part)
                    else:
                        sub_val, pos = _parse_block(pos, base_indent + 2)
                        item_dict[k_str] = sub_val
                    while pos < len(cleaned) and cleaned[pos][0] > base_indent:
                        sub_indent, sub_line = cleaned[pos]
                        if ":" not in sub_line:
                            break
                        sk, sv = sub_line.split(":", 1)
                        sk_str = str(_parse_scalar(sk))
                        pos += 1
                        if sv.strip():
                            item_dict[sk_str] = _parse_scalar(sv)
                        else:
                            sub_v, pos = _parse_block(pos, sub_indent + 2)
                            item_dict[sk_str] = sub_v
                    items.append(item_dict)
                else:
                    items.append(_parse_scalar(rest))
            return items, pos

        mapping: dict[str, Any] = {}
        while pos < len(cleaned):
            cur_indent, cur = cleaned[pos]
            if cur_indent < base_indent:
                break
            if cur_indent > base_indent:
                raise ValueError(f"unexpected mapping indentation at '{cur}'")
            if cur.startswith("- ") or cur == "-":
                raise ValueError(f"unexpected sequence entry inside mapping at '{cur}'")
            if ":" not in cur:
                raise ValueError(f"expected key: value at '{cur}'")
            # Split first unquoted colon
            colon_idx = -1
            in_s = False
            in_d = False
            for idx, ch in enumerate(cur):
                if ch == "'" and not in_d:
                    in_s = not in_s
                elif ch == '"' and not in_s and (idx == 0 or cur[idx - 1] != "\\"):
                    in_d = not in_d
                elif ch == ":" and not in_s and not in_d:
                    if idx + 1 == len(cur) or cur[idx + 1].isspace():
                        colon_idx = idx
                        break
            if colon_idx < 0:
                raise ValueError(f"expected key: value at '{cur}'")
            key = str(_parse_scalar(cur[:colon_idx]))
            val_part = cur[colon_idx + 1 :].strip()
            pos += 1
            if val_part:
                mapping[key] = _parse_scalar(val_part)
            else:
                if pos < len(cleaned) and cleaned[pos][0] > cur_indent:
                    sub_val, pos = _parse_block(pos, cleaned[pos][0])
                    mapping[key] = sub_val
                else:
                    mapping[key] = None
        return mapping, pos

    parsed, end_pos = _parse_block(0, cleaned[0][0])
    if end_pos < len(cleaned):
        raise ValueError(f"unexpected YAML syntax at '{cleaned[end_pos][1]}'")
    return parsed


def load_yaml_block(block_text: str) -> Any:
    """Parse a YAML block via PyYAML when available or the quote-aware stdlib YAML loader."""
    if yaml is not None:
        return yaml.safe_load(block_text)
    return _stdlib_yaml_load(block_text)


_load_yaml_block = load_yaml_block


def levenshtein_distance(a: str, b: str) -> int:
    """Exact dynamic-programming Levenshtein edit distance."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def suggest_closest_key(
    unknown: str, allowed: tuple[str, ...] | frozenset[str], max_dist: int = 3
) -> str | None:
    best_key: str | None = None
    best_dist = max_dist + 1
    lowered = unknown.lower()
    for candidate in sorted(allowed):
        dist = levenshtein_distance(lowered, candidate.lower())
        if dist < best_dist:
            best_dist = dist
            best_key = candidate
    return best_key


def canonicalize_section_name(heading: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", heading.strip()).lower()
    cleaned = cleaned.replace("\u2019", "'").replace("\u2018", "'")
    return SECTION_ALIASES.get(cleaned)


def _merge_yaml_dict(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key, val in src.items():
        if (
            key in dst
            and isinstance(dst[key], dict)
            and isinstance(val, dict)
            and key
            in (
                "colors",
                "color",
                "typography",
                "rounded",
                "radius",
                "radii",
                "spacing",
                "space",
                "motion",
                "components",
                "craft",
                "primitives",
                "tokens",
            )
        ):
            dst[key] = {**dst[key], **val}
        else:
            dst[key] = val


_DTCG_META_KEYS: frozenset[str] = frozenset(
    {
        "value",
        "type",
        "$type",
        "description",
        "$description",
        "extensions",
        "$extensions",
    }
)


def _unwrap_dtcg_value(node: Any) -> Any:
    if isinstance(node, dict):
        if "$value" in node:
            return node["$value"]
        if "value" in node and set(node.keys()) <= _DTCG_META_KEYS:
            return node["value"]
    return node


def _lookup_token_path(raw_tokens: dict[str, Any], path: str) -> tuple[bool, Any]:
    parts = path.split(".")
    curr: Any = raw_tokens
    for part in parts:
        curr = _unwrap_dtcg_value(curr)
        if not isinstance(curr, dict) or part not in curr:
            return False, None
        curr = curr[part]
    return True, _unwrap_dtcg_value(curr)


def resolve_dtcg_tokens(
    raw_tokens: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], set[str]]:
    """Resolve W3C DTCG {token.path} cross-references with cycle detection and max depth 10."""
    broken_refs: list[dict[str, Any]] = []
    referenced_paths: set[str] = set()
    seen_errors: set[tuple[str, str]] = set()

    def _record_error(origin: str, message: str) -> None:
        sig = (origin, message)
        if sig not in seen_errors:
            seen_errors.add(sig)
            broken_refs.append(
                {
                    "rule": "broken-ref",
                    "severity": "error",
                    "path": origin,
                    "message": message,
                }
            )

    def _resolve_value(
        val: Any, origin: str, chain: tuple[str, ...], depth: int
    ) -> Any:
        val = _unwrap_dtcg_value(val)
        if isinstance(val, dict):
            return {
                str(k): _resolve_value(
                    v, f"{origin}.{k}" if origin else str(k), chain, depth
                )
                for k, v in val.items()
            }
        if isinstance(val, list):
            return [
                _resolve_value(item, f"{origin}[{idx}]", chain, depth)
                for idx, item in enumerate(val)
            ]
        if not isinstance(val, str) or "{" not in val:
            return val

        exact = _DTCG_REF_RE.fullmatch(val.strip())
        if exact:
            target = exact.group(1)
            referenced_paths.add(target)
            if depth >= MAX_REF_DEPTH:
                _record_error(
                    origin,
                    f"Token reference '{val}' exceeded max depth {MAX_REF_DEPTH} at '{origin}'",
                )
                return val
            if target in chain:
                cycle_str = " -> ".join((*chain, target))
                _record_error(origin, f"Circular token reference detected: {cycle_str}")
                return val
            found, target_val = _lookup_token_path(raw_tokens, target)
            if not found:
                _record_error(
                    origin, f"Unresolved token reference '{{{target}}}' at '{origin}'"
                )
                return val
            return _resolve_value(target_val, origin, (*chain, target), depth + 1)

        def _replace_match(match: re.Match[str]) -> str:
            target = match.group(1)
            referenced_paths.add(target)
            if depth >= MAX_REF_DEPTH:
                _record_error(
                    origin,
                    f"Embedded token reference '{{{target}}}' exceeded max depth {MAX_REF_DEPTH} at '{origin}'",
                )
                return match.group(0)
            if target in chain:
                cycle_str = " -> ".join((*chain, target))
                _record_error(origin, f"Circular token reference detected: {cycle_str}")
                return match.group(0)
            found, target_val = _lookup_token_path(raw_tokens, target)
            if not found:
                _record_error(
                    origin, f"Unresolved token reference '{{{target}}}' at '{origin}'"
                )
                return match.group(0)
            resolved = _resolve_value(target_val, origin, (*chain, target), depth + 1)
            if isinstance(resolved, (dict, list)):
                _record_error(
                    origin,
                    f"Cannot interpolate composite token '{{{target}}}' inside string at '{origin}'",
                )
                return match.group(0)
            return str(resolved)

        return _DTCG_REF_RE.sub(_replace_match, val)

    resolved: dict[str, Any] = {}
    for top_key, top_val in raw_tokens.items():
        if top_key in (
            "colors",
            "color",
            "typography",
            "rounded",
            "radius",
            "radii",
            "spacing",
            "space",
            "motion",
            "components",
            "tokens",
        ):
            init_chain: tuple[str, ...] = ()
            if isinstance(top_val, dict):
                resolved_sub: dict[str, Any] = {}
                for sub_k, sub_v in top_val.items():
                    path_id = f"{top_key}.{sub_k}"
                    resolved_sub[str(sub_k)] = _resolve_value(
                        sub_v, path_id, (path_id,), 0
                    )
                resolved[top_key] = resolved_sub
            else:
                resolved[top_key] = _resolve_value(top_val, top_key, init_chain, 0)
        else:
            resolved[top_key] = top_val

    return resolved, broken_refs, referenced_paths


def parse_design_md(
    text: str,
    source: Path | None = None,
    *,
    strict_yaml: bool = False,
) -> dict[str, Any]:
    """Parse DESIGN.md frontmatter, YAML blocks, DTCG token references, and Markdown sections."""
    lines = text.splitlines()
    raw_yaml: dict[str, Any] = {}
    yaml_errors: list[str] = []
    non_yaml_fences: list[dict[str, Any]] = []

    idx = 0
    if lines and lines[0].strip() == "---":
        end_idx = None
        for scan in range(1, len(lines)):
            if lines[scan].strip() == "---":
                end_idx = scan
                break
        if end_idx is not None:
            fm_text = "\n".join(lines[1:end_idx])
            try:
                loaded = _load_yaml_block(fm_text)
                if isinstance(loaded, dict):
                    _merge_yaml_dict(raw_yaml, {str(k): v for k, v in loaded.items()})
                elif loaded is not None:
                    yaml_errors.append(
                        "YAML frontmatter must decode to a key/value mapping"
                    )
            except Exception as exc:  # noqa: BLE001
                yaml_errors.append(f"Invalid YAML frontmatter: {exc}")
            idx = end_idx + 1
        else:
            yaml_errors.append("Unclosed YAML frontmatter '---' delimiter")

    sections: list[dict[str, Any]] = []
    current_section: dict[str, Any] | None = None
    prose_lines_outside_yaml: list[str] = []

    in_fence = False
    fence_marker = ""
    fence_lang = ""
    fence_start_line = 0
    fence_buf: list[str] = []

    for line_no in range(idx, len(lines)):
        line = lines[line_no]
        stripped = line.strip()

        if not in_fence:
            fence_match = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_-]*)\s*$", stripped)
            if fence_match:
                in_fence = True
                fence_marker = fence_match.group(1)
                fence_lang = fence_match.group(2).lower()
                fence_start_line = line_no + 1
                fence_buf = []
                continue

            heading_match = re.match(r"^##\s+(.+?)\s*$", line)
            if heading_match:
                heading_title = heading_match.group(1).strip()
                canonical = canonicalize_section_name(heading_title)
                current_section = {
                    "heading": heading_title,
                    "canonical": canonical,
                    "line": line_no + 1,
                    "body_lines": [],
                }
                sections.append(current_section)
                continue

            if current_section is not None:
                current_section["body_lines"].append(line)
            prose_lines_outside_yaml.append(line)
        else:
            if stripped.startswith(fence_marker) and stripped == fence_marker:
                block_content = "\n".join(fence_buf)
                if fence_lang in ("yaml", "yml"):
                    try:
                        loaded = _load_yaml_block(block_content)
                        if isinstance(loaded, dict):
                            _merge_yaml_dict(
                                raw_yaml, {str(k): v for k, v in loaded.items()}
                            )
                        elif loaded is not None:
                            yaml_errors.append(
                                f"YAML block at line {fence_start_line} must be a mapping"
                            )
                    except Exception as exc:  # noqa: BLE001
                        yaml_errors.append(
                            f"Invalid YAML block at line {fence_start_line}: {exc}"
                        )
                else:
                    non_yaml_fences.append(
                        {
                            "lang": fence_lang,
                            "line": fence_start_line,
                            "content": block_content,
                        }
                    )
                    if current_section is not None:
                        current_section["body_lines"].append(block_content)
                in_fence = False
                fence_marker = ""
                fence_lang = ""
                fence_buf = []
            else:
                fence_buf.append(line)

    if in_fence:
        yaml_errors.append(
            f"Unclosed fenced code block starting at line {fence_start_line}"
        )

    if strict_yaml and yaml_errors:
        loc = f" in {source}" if source is not None else ""
        raise DesignError(f"Malformed DESIGN.md YAML{loc}: {yaml_errors[0]}")

    section_map: dict[str, str] = {}
    for sec in sections:
        body = "\n".join(sec["body_lines"]).strip()
        sec["body"] = body
        del sec["body_lines"]
        if sec["canonical"] and sec["canonical"] not in section_map:
            section_map[sec["canonical"]] = body

    prose_full = "\n".join(prose_lines_outside_yaml)
    external_refs = sorted(set(_INLINE_PATH_REF_RE.findall(prose_full)))

    resolved_tokens, broken_refs, referenced_paths = resolve_dtcg_tokens(raw_yaml)

    token_counts = {
        cat: len(resolved_tokens.get(cat, {}))
        if isinstance(resolved_tokens.get(cat), dict)
        else 0
        for cat in (*TOKEN_CATEGORIES, "components")
    }

    return {
        "source": str(source) if source is not None else None,
        "raw": raw_yaml,
        "tokens": resolved_tokens,
        "version": resolved_tokens.get("version"),
        "name": resolved_tokens.get("name"),
        "description": resolved_tokens.get("description"),
        "status": resolved_tokens.get("status", "locked"),
        "craft": resolved_tokens.get("craft")
        if isinstance(resolved_tokens.get("craft"), dict)
        else {},
        "colors": resolved_tokens.get("colors")
        if isinstance(resolved_tokens.get("colors"), dict)
        else {},
        "typography": resolved_tokens.get("typography")
        if isinstance(resolved_tokens.get("typography"), dict)
        else {},
        "rounded": resolved_tokens.get("rounded")
        if isinstance(resolved_tokens.get("rounded"), dict)
        else {},
        "spacing": resolved_tokens.get("spacing")
        if isinstance(resolved_tokens.get("spacing"), dict)
        else {},
        "motion": resolved_tokens.get("motion")
        if isinstance(resolved_tokens.get("motion"), dict)
        else {},
        "components": resolved_tokens.get("components")
        if isinstance(resolved_tokens.get("components"), dict)
        else {},
        "primitives": resolved_tokens.get("primitives")
        if isinstance(resolved_tokens.get("primitives"), dict)
        else {},
        "omitted": resolved_tokens.get("omitted"),
        "sections": sections,
        "section_map": section_map,
        "prose": prose_full,
        "external_refs": external_refs,
        "non_yaml_fences": non_yaml_fences,
        "yaml_errors": yaml_errors,
        "broken_refs": broken_refs,
        "referenced_paths": sorted(referenced_paths),
        "token_summary": {
            "counts": token_counts,
            "total": sum(token_counts.values()),
        },
    }


def load_design_md(path: Path, *, strict_yaml: bool = False) -> dict[str, Any]:
    """Load and parse a DESIGN.md file, raising DesignError if absent or (when strict_yaml) malformed."""
    target = Path(path)
    if not target.is_file():
        raise DesignError(f"DESIGN.md not found at {target}")
    text = target.read_text(encoding="utf-8")
    return parse_design_md(text, source=target, strict_yaml=strict_yaml)


def _parse_duration_ms(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    if cleaned.endswith("ms"):
        try:
            return float(cleaned[:-2])
        except ValueError:
            return None
    if cleaned.endswith("s"):
        try:
            return float(cleaned[:-1]) * 1000.0
        except ValueError:
            return None
    return None


def lint_design_spec(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Run all 14 DESIGN.md contract lint rules (schema, DTCG references, WCAG AA contrast, section structure, and craft invariants)."""
    findings: list[dict[str, Any]] = []
    raw_yaml = spec.get("raw", {})
    tokens = spec.get("tokens", {})
    sections: list[dict[str, Any]] = spec.get("sections", [])
    prose: str = spec.get("prose", "")

    for err in spec.get("yaml_errors", []):
        findings.append(
            {
                "rule": "unknown-key",
                "severity": "error",
                "path": "frontmatter",
                "message": err,
            }
        )

    # Rule 9: unknown-key (top-level + sub-dicts with Levenshtein typo suggestions)
    for top_key in raw_yaml:
        if top_key not in ALLOWED_SCHEMA_KEYS:
            suggestion = suggest_closest_key(top_key, ALLOWED_SCHEMA_KEYS)
            hint = f" Did you mean '{suggestion}'?" if suggestion else ""
            findings.append(
                {
                    "rule": "unknown-key",
                    "severity": "error",
                    "path": top_key,
                    "message": f"Unknown top-level key '{top_key}'.{hint}",
                    **({"suggestion": suggestion} if suggestion else {}),
                }
            )

    raw_typo = raw_yaml.get("typography")
    if isinstance(raw_typo, dict):
        for role, role_val in raw_typo.items():
            raw_role = _unwrap_dtcg_value(role_val)
            if isinstance(raw_role, dict):
                for prop in raw_role:
                    if prop not in TYPOGRAPHY_PROP_KEYS:
                        sug = suggest_closest_key(str(prop), TYPOGRAPHY_PROP_KEYS)
                        hint = f" Did you mean '{sug}'?" if sug else ""
                        findings.append(
                            {
                                "rule": "unknown-key",
                                "severity": "error",
                                "path": f"typography.{role}.{prop}",
                                "message": f"Unknown typography property '{prop}' on '{role}'.{hint}",
                                **({"suggestion": sug} if sug else {}),
                            }
                        )

    raw_motion = raw_yaml.get("motion")
    if isinstance(raw_motion, dict):
        for m_name, m_val in raw_motion.items():
            raw_m = _unwrap_dtcg_value(m_val)
            if isinstance(raw_m, dict):
                for prop in raw_m:
                    if prop not in MOTION_PROP_KEYS:
                        sug = suggest_closest_key(str(prop), MOTION_PROP_KEYS)
                        hint = f" Did you mean '{sug}'?" if sug else ""
                        findings.append(
                            {
                                "rule": "unknown-key",
                                "severity": "error",
                                "path": f"motion.{m_name}.{prop}",
                                "message": f"Unknown motion property '{prop}' on '{m_name}'.{hint}",
                                **({"suggestion": sug} if sug else {}),
                            }
                        )

    raw_components = raw_yaml.get("components")
    if isinstance(raw_components, dict):
        for c_name, c_val in raw_components.items():
            raw_c = _unwrap_dtcg_value(c_val)
            if isinstance(raw_c, dict):
                for prop in raw_c:
                    if prop not in COMPONENT_PROP_KEYS:
                        sug = suggest_closest_key(str(prop), COMPONENT_PROP_KEYS)
                        hint = f" Did you mean '{sug}'?" if sug else ""
                        findings.append(
                            {
                                "rule": "unknown-key",
                                "severity": "error",
                                "path": f"components.{c_name}.{prop}",
                                "message": f"Unknown component property '{prop}' on '{c_name}'.{hint}",
                                **({"suggestion": sug} if sug else {}),
                            }
                        )

    # Rule 1: broken-ref
    findings.extend(spec.get("broken_refs", []))
    broken_paths = {f.get("path") for f in spec.get("broken_refs", [])}

    # Rule 11: omitted
    present_canonical = [s["canonical"] for s in sections if s.get("canonical")]
    present_set = set(present_canonical)
    valid_omitted: set[str] = set()
    raw_omitted = raw_yaml.get("omitted")
    if raw_omitted is not None:
        if not isinstance(raw_omitted, list):
            findings.append(
                {
                    "rule": "omitted",
                    "severity": "error",
                    "path": "omitted",
                    "message": "'omitted' must be a list of {section, reason} mappings.",
                }
            )
        else:
            for idx, entry in enumerate(raw_omitted):
                if not isinstance(entry, dict):
                    findings.append(
                        {
                            "rule": "omitted",
                            "severity": "error",
                            "path": f"omitted[{idx}]",
                            "message": f"omitted[{idx}] must be an object with 'section' and 'reason'.",
                        }
                    )
                    continue
                sec_raw = entry.get("section")
                reason_raw = entry.get("reason")
                canon = (
                    canonicalize_section_name(sec_raw)
                    if isinstance(sec_raw, str)
                    else None
                )
                if canon is None:
                    findings.append(
                        {
                            "rule": "omitted",
                            "severity": "error",
                            "path": f"omitted[{idx}].section",
                            "message": f"Unknown canonical section '{sec_raw}' in omitted[{idx}].",
                        }
                    )
                    continue
                if not isinstance(reason_raw, str) or len(reason_raw.strip()) < 4:
                    findings.append(
                        {
                            "rule": "omitted",
                            "severity": "error",
                            "path": f"omitted[{idx}].reason",
                            "message": f"Omitted section '{canon}' requires a non-empty rationale reason.",
                        }
                    )
                    continue
                if canon in present_set:
                    findings.append(
                        {
                            "rule": "omitted",
                            "severity": "error",
                            "path": f"omitted[{idx}]",
                            "message": f"Section '{canon}' is listed in omitted[] but also present in Markdown.",
                        }
                    )
                    continue
                valid_omitted.add(canon)

    # Rule 6: missing-sections
    for required_sec in CANONICAL_SECTIONS:
        if required_sec not in present_set and required_sec not in valid_omitted:
            findings.append(
                {
                    "rule": "missing-sections",
                    "severity": "error",
                    "path": f"sections.{required_sec}",
                    "message": f"Missing required DESIGN.md section '## {required_sec}' (and not declared in omitted[]).",
                }
            )

    # Rule 8: section-order
    canonical_index = {name: idx for idx, name in enumerate(CANONICAL_SECTIONS)}
    highest_idx = -1
    highest_name = ""
    seen_canonical: set[str] = set()
    for sec in sections:
        canon = sec.get("canonical")
        if not canon:
            continue
        if canon in seen_canonical:
            findings.append(
                {
                    "rule": "section-order",
                    "severity": "warning",
                    "path": f"sections.{canon}",
                    "message": f"Duplicate canonical section '## {sec['heading']}' at line {sec['line']}.",
                }
            )
            continue
        seen_canonical.add(canon)
        cur_idx = canonical_index[canon]
        if cur_idx < highest_idx:
            findings.append(
                {
                    "rule": "section-order",
                    "severity": "warning",
                    "path": f"sections.{canon}",
                    "message": (
                        f"Section '## {sec['heading']}' (canonical '{canon}') appears after "
                        f"'{highest_name}', breaking canonical DESIGN.md section order."
                    ),
                }
            )
        else:
            highest_idx = cur_idx
            highest_name = canon

    # Rule 2: missing-primary
    colors = tokens.get("colors")
    if "Colors" not in valid_omitted:
        if not isinstance(colors, dict) or not str(colors.get("primary", "")).strip():
            findings.append(
                {
                    "rule": "missing-primary",
                    "severity": "error",
                    "path": "colors.primary",
                    "message": "Required token 'colors.primary' is missing or empty.",
                }
            )

    # Rule 7: missing-typography
    typography = tokens.get("typography")
    if "Typography" not in valid_omitted:
        if not isinstance(typography, dict) or len(typography) == 0:
            findings.append(
                {
                    "rule": "missing-typography",
                    "severity": "error",
                    "path": "typography",
                    "message": "Required 'typography' token definitions are missing or empty.",
                }
            )
        else:
            for role, role_spec in typography.items():
                if not isinstance(role_spec, dict):
                    findings.append(
                        {
                            "rule": "missing-typography",
                            "severity": "error",
                            "path": f"typography.{role}",
                            "message": f"Typography token '{role}' must be an object with fontFamily and fontSize.",
                        }
                    )
                    continue
                if not str(role_spec.get("fontFamily", "")).strip():
                    findings.append(
                        {
                            "rule": "missing-typography",
                            "severity": "error",
                            "path": f"typography.{role}.fontFamily",
                            "message": f"Typography token '{role}' is missing required 'fontFamily'.",
                        }
                    )
                if not str(role_spec.get("fontSize", "")).strip():
                    findings.append(
                        {
                            "rule": "missing-typography",
                            "severity": "error",
                            "path": f"typography.{role}.fontSize",
                            "message": f"Typography token '{role}' is missing required 'fontSize'.",
                        }
                    )

    # Rule 3: contrast-ratio (WCAG AA >= 4.5:1 across surface/text & component bg/text pairs)
    parsed_colors: dict[str, ParsedColor] = {}
    if isinstance(colors, dict):
        for c_key, c_val in colors.items():
            path_id = f"colors.{c_key}"
            if path_id in broken_paths:
                continue
            if not isinstance(c_val, str):
                findings.append(
                    {
                        "rule": "contrast-ratio",
                        "severity": "error",
                        "path": path_id,
                        "message": f"Color token '{path_id}' must resolve to a CSS color string.",
                    }
                )
                continue
            try:
                parsed_colors[c_key] = parse_color(c_val)
            except ValueError as exc:
                findings.append(
                    {
                        "rule": "contrast-ratio",
                        "severity": "error",
                        "path": path_id,
                        "message": f"Invalid CSS color '{c_val}' at '{path_id}': {exc}",
                    }
                )

    semantic_pairs = (
        ("on-surface", "surface"),
        ("on-surface", "surface-sheet"),
        ("on-surface", "surface-low"),
        ("on-primary", "primary"),
    )
    for fg_key, bg_key in semantic_pairs:
        if fg_key in parsed_colors and bg_key in parsed_colors:
            ratio = contrast_ratio(parsed_colors[fg_key], parsed_colors[bg_key])
            if ratio < 4.5:
                findings.append(
                    {
                        "rule": "contrast-ratio",
                        "severity": "error",
                        "path": f"colors.{fg_key}",
                        "message": (
                            f"WCAG AA contrast failure: 'colors.{fg_key}' on 'colors.{bg_key}' "
                            f"is {ratio:.2f}:1 (minimum 4.50:1)."
                        ),
                    }
                )

    components = tokens.get("components")
    if isinstance(components, dict):
        for comp_name, comp_spec in components.items():
            if not isinstance(comp_spec, dict):
                continue
            bg_raw = comp_spec.get("backgroundColor")
            fg_raw = comp_spec.get("textColor")
            bg_path = f"components.{comp_name}.backgroundColor"
            fg_path = f"components.{comp_name}.textColor"
            if bg_raw is None or fg_raw is None:
                continue
            if bg_path in broken_paths or fg_path in broken_paths:
                continue
            try:
                bg_c = parse_color(str(bg_raw))
                fg_c = parse_color(str(fg_raw))
            except ValueError as exc:
                findings.append(
                    {
                        "rule": "contrast-ratio",
                        "severity": "error",
                        "path": f"components.{comp_name}",
                        "message": f"Invalid color in component '{comp_name}': {exc}",
                    }
                )
                continue
            ratio = contrast_ratio(fg_c, bg_c)
            if ratio < 4.5:
                findings.append(
                    {
                        "rule": "contrast-ratio",
                        "severity": "error",
                        "path": f"components.{comp_name}",
                        "message": (
                            f"WCAG AA contrast failure on component '{comp_name}': "
                            f"textColor vs backgroundColor is {ratio:.2f}:1 (minimum 4.50:1)."
                        ),
                    }
                )

    # Rule 5: token-summary
    total_tokens = spec.get("token_summary", {}).get("total", 0)
    if total_tokens == 0:
        findings.append(
            {
                "rule": "token-summary",
                "severity": "error",
                "path": "tokens",
                "message": "DESIGN.md declares 0 design tokens across all token categories.",
            }
        )
    else:
        for sec_name in (
            "Layout",
            "Shapes",
            "Motion & Micro-interaction",
            "Components",
        ):
            tok_key = SECTION_TO_TOKEN_KEY[sec_name]
            if sec_name in present_set and sec_name not in valid_omitted:
                cat_map = tokens.get(tok_key)
                if not isinstance(cat_map, dict) or len(cat_map) == 0:
                    findings.append(
                        {
                            "rule": "token-summary",
                            "severity": "warning",
                            "path": tok_key,
                            "message": (
                                f"Section '## {sec_name}' is present in Markdown, "
                                f"but 0 '{tok_key}' tokens are defined in YAML."
                            ),
                        }
                    )

    # Rule 4: orphaned-tokens
    referenced_set = set(spec.get("referenced_paths", []))
    for cat in TOKEN_CATEGORIES:
        cat_dict = tokens.get(cat)
        if not isinstance(cat_dict, dict):
            continue
        for tok_name in cat_dict:
            full_path = f"{cat}.{tok_name}"
            if full_path in referenced_set:
                continue
            # Check if documented in Markdown prose (by token name or compiled CSS variable)
            mention_re = re.compile(
                rf"(?<![A-Za-z0-9_-]){re.escape(str(tok_name))}(?![A-Za-z0-9_-])",
                re.IGNORECASE,
            )
            if mention_re.search(prose):
                continue
            findings.append(
                {
                    "rule": "orphaned-tokens",
                    "severity": "warning",
                    "path": full_path,
                    "message": (
                        f"Token '{full_path}' is neither referenced via '{{{full_path}}}' "
                        f"nor documented in Markdown rationale sections."
                    ),
                }
            )

    # Rule 10: token-like-ignored
    for fence in spec.get("non_yaml_fences", []):
        content = fence.get("content", "")
        if _TOKEN_LIKE_FENCE_RE.search(content):
            lang_label = fence["lang"] or "untagged"
            findings.append(
                {
                    "rule": "token-like-ignored",
                    "severity": "warning",
                    "path": f"line:{fence['line']}",
                    "message": (
                        f"Token-like definitions inside '{lang_label}' code fence at line {fence['line']} "
                        f"are ignored by the DESIGN.md YAML parser; use YAML frontmatter or ```yaml."
                    ),
                }
            )

    # Rule 12: craft-cards-policy
    craft = tokens.get("craft") if isinstance(tokens.get("craft"), dict) else {}
    cards_policy = craft.get("cards_policy")
    waivers = craft.get("waivers") if isinstance(craft.get("waivers"), dict) else {}
    cards_waiver = craft.get("cards_waiver") or waivers.get("cards_policy")
    has_explicit_waiver = (
        isinstance(cards_waiver, str) and len(cards_waiver.strip()) >= 8
    )
    if cards_policy != "interactive-only" and not has_explicit_waiver:
        findings.append(
            {
                "rule": "craft-cards-policy",
                "severity": "error",
                "path": "craft.cards_policy",
                "message": (
                    "DESIGN.md craft contract requires 'craft.cards_policy: interactive-only' "
                    "(or an explicit 'craft.waivers.cards_policy' rationale)."
                ),
            }
        )

    # Rule 13: craft-motion-budget
    motion_budget = craft.get("motion_budget")
    if not isinstance(motion_budget, dict):
        findings.append(
            {
                "rule": "craft-motion-budget",
                "severity": "error",
                "path": "craft.motion_budget",
                "message": (
                    "DESIGN.md craft contract requires 'craft.motion_budget' with state_ms in [120, 240], "
                    "scroll_fade_ins: forbidden, and springs: gesture-only."
                ),
            }
        )
    else:
        state_ms = motion_budget.get("state_ms")
        valid_state_ms = (
            isinstance(state_ms, list)
            and len(state_ms) == 2
            and all(
                isinstance(x, (int, float)) and not isinstance(x, bool)
                for x in state_ms
            )
            and 120 <= state_ms[0] <= state_ms[1] <= 240
        )
        if not valid_state_ms:
            findings.append(
                {
                    "rule": "craft-motion-budget",
                    "severity": "error",
                    "path": "craft.motion_budget.state_ms",
                    "message": (
                        f"craft.motion_budget.state_ms must be [min, max] within [120, 240] ms "
                        f"(got {state_ms!r})."
                    ),
                }
            )
        if motion_budget.get("scroll_fade_ins") != "forbidden":
            findings.append(
                {
                    "rule": "craft-motion-budget",
                    "severity": "error",
                    "path": "craft.motion_budget.scroll_fade_ins",
                    "message": "craft.motion_budget.scroll_fade_ins must be 'forbidden'.",
                }
            )
        if motion_budget.get("springs") != "gesture-only":
            findings.append(
                {
                    "rule": "craft-motion-budget",
                    "severity": "error",
                    "path": "craft.motion_budget.springs",
                    "message": "craft.motion_budget.springs must be 'gesture-only'.",
                }
            )

    motion_tokens = tokens.get("motion")
    if isinstance(motion_tokens, dict):
        for m_key, m_val in motion_tokens.items():
            if not isinstance(m_val, dict):
                continue
            if "state" in str(m_key).lower():
                dur_ms = _parse_duration_ms(m_val.get("duration"))
                if dur_ms is None or not (120.0 <= dur_ms <= 240.0):
                    findings.append(
                        {
                            "rule": "craft-motion-budget",
                            "severity": "error",
                            "path": f"motion.{m_key}.duration",
                            "message": (
                                f"State transition token 'motion.{m_key}.duration' ({m_val.get('duration')!r}) "
                                f"must be within [120ms, 240ms]."
                            ),
                        }
                    )

    # Rule 14: craft-copy-gate
    if (
        "Voice & Content Strategy" not in valid_omitted
        and "Voice & Content Strategy" in present_set
    ):
        voice_body = (
            spec.get("section_map", {}).get("Voice & Content Strategy", "").strip()
        )
        if len(voice_body) < 20:
            findings.append(
                {
                    "rule": "craft-copy-gate",
                    "severity": "error",
                    "path": "sections.Voice & Content Strategy",
                    "message": "Section '## Voice & Content Strategy' must define concrete domain copy and buyer facts.",
                }
            )
        else:
            for pattern, label in _COPY_PLACEHOLDER_PATTERNS:
                if pattern.search(voice_body):
                    findings.append(
                        {
                            "rule": "craft-copy-gate",
                            "severity": "error",
                            "path": "sections.Voice & Content Strategy",
                            "message": f"Voice & Content Strategy contains forbidden {label}.",
                        }
                    )
            for pattern, label in _COPY_BUZZWORD_PATTERNS:
                if pattern.search(voice_body):
                    findings.append(
                        {
                            "rule": "craft-copy-gate",
                            "severity": "error",
                            "path": "sections.Voice & Content Strategy",
                            "message": f"Voice & Content Strategy contains forbidden {label}.",
                        }
                    )

    return findings


def lint_design_md(path: Path) -> list[dict[str, Any]]:
    """Lint a DESIGN.md file on disk and return structured findings."""
    target = Path(path)
    if not target.is_file():
        return [
            {
                "rule": "missing-file",
                "severity": "error",
                "path": str(target),
                "message": f"DESIGN.md not found at {target}",
            }
        ]
    spec = parse_design_md(target.read_text(encoding="utf-8"), source=target)
    return lint_design_spec(spec)


def _slugify_css_key(key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", str(key).strip()).strip("-")
    return cleaned.lower()


def _format_font_stack(family: str) -> str:
    raw = family.strip()
    if "," in raw:
        return raw
    quoted = f'"{raw}"' if " " in raw and not raw.startswith(('"', "'")) else raw
    lowered = raw.lower()
    if (
        "mono" in lowered
        or "code" in lowered
        or "consol" in lowered
        or "courier" in lowered
    ):
        return f"{quoted}, ui-monospace, SFMono-Regular, Menlo, monospace"
    if any(
        w in lowered
        for w in (
            "serif",
            "garamond",
            "caslon",
            "bodoni",
            "newsreader",
            "literata",
            "prata",
            "crimson",
            "spectral",
            "cardo",
            "cormorant",
            "bitter",
            "zilla",
            "besley",
        )
    ):
        return f"{quoted}, ui-serif, Georgia, Cambria, serif"
    return f"{quoted}, system-ui, -apple-system, sans-serif"


def compile_tokens_css(
    spec: dict[str, Any],
    *,
    scope: str = ":root",
    include_theme: bool = True,
    include_helpers: bool = True,
) -> str:
    """Deterministically compile parsed DESIGN.md spec into CSS custom properties + Tailwind v4 @theme + structural craft helpers."""
    tokens = spec.get("tokens", spec)
    colors = tokens.get("colors", {}) if isinstance(tokens.get("colors"), dict) else {}
    typography = (
        tokens.get("typography", {})
        if isinstance(tokens.get("typography"), dict)
        else {}
    )
    rounded = (
        tokens.get("rounded", {}) if isinstance(tokens.get("rounded"), dict) else {}
    )
    spacing = (
        tokens.get("spacing", {}) if isinstance(tokens.get("spacing"), dict) else {}
    )
    motion = tokens.get("motion", {}) if isinstance(tokens.get("motion"), dict) else {}
    craft = tokens.get("craft", {}) if isinstance(tokens.get("craft"), dict) else {}

    title = spec.get("name") or tokens.get("name") or "DESIGN.md"
    archetype = craft.get("archetype", "custom")

    var_lines: list[str] = []
    theme_lines: list[str] = []

    for c_key, c_val in colors.items():
        slug = _slugify_css_key(c_key)
        var_lines.append(f"  --color-{slug}: {c_val};")
        theme_lines.append(f"  --color-{slug}: var(--color-{slug});")

    display_stack: str | None = None
    section_stack: str | None = None
    body_stack: str | None = None
    ui_stack: str | None = None
    mono_stack: str | None = None

    for role, t_val in typography.items():
        if not isinstance(t_val, dict):
            continue
        slug = _slugify_css_key(role)
        fam = str(t_val.get("fontFamily", "")).strip()
        if fam:
            stack = _format_font_stack(fam)
            var_lines.append(f"  --font-{slug}: {stack};")
            theme_lines.append(f"  --font-{slug}: var(--font-{slug});")
            if slug in ("headline-display", "display") or display_stack is None:
                if slug == "headline-display" or display_stack is None:
                    display_stack = f"var(--font-{slug})"
            if slug in ("headline-section", "heading"):
                section_stack = f"var(--font-{slug})"
            if slug in ("body-md", "body"):
                body_stack = f"var(--font-{slug})"
            if slug in ("ui-label", "label", "ui"):
                ui_stack = f"var(--font-{slug})"
            if slug in ("data-numeral", "mono", "code"):
                mono_stack = f"var(--font-{slug})"

        if t_val.get("fontSize") is not None:
            var_lines.append(f"  --text-{slug}: {t_val['fontSize']};")
            theme_lines.append(f"  --text-{slug}: var(--text-{slug});")
        if t_val.get("fontWeight") is not None:
            var_lines.append(f"  --weight-{slug}: {t_val['fontWeight']};")
        if t_val.get("lineHeight") is not None:
            var_lines.append(f"  --leading-{slug}: {t_val['lineHeight']};")
            theme_lines.append(f"  --leading-{slug}: var(--leading-{slug});")
        if t_val.get("letterSpacing") is not None:
            var_lines.append(f"  --tracking-{slug}: {t_val['letterSpacing']};")
            theme_lines.append(f"  --tracking-{slug}: var(--tracking-{slug});")
        if t_val.get("fontFeature") is not None:
            var_lines.append(f"  --font-feature-{slug}: {t_val['fontFeature']};")
        if t_val.get("fontVariation") is not None:
            var_lines.append(f"  --font-variation-{slug}: {t_val['fontVariation']};")

    if display_stack:
        var_lines.append(f"  --font-display: {display_stack};")
        theme_lines.append("  --font-display: var(--font-display);")
    if section_stack or display_stack:
        var_lines.append(f"  --font-heading: {section_stack or display_stack};")
    if body_stack or display_stack:
        var_lines.append(f"  --font-body: {body_stack or display_stack};")
        theme_lines.append("  --font-sans: var(--font-body);")
    if ui_stack or body_stack:
        var_lines.append(f"  --font-ui: {ui_stack or body_stack};")
    if mono_stack:
        var_lines.append(f"  --font-mono: {mono_stack};")
        theme_lines.append("  --font-mono: var(--font-mono);")

    for r_key, r_val in rounded.items():
        slug = _slugify_css_key(r_key)
        var_lines.append(f"  --radius-{slug}: {r_val};")
        theme_lines.append(f"  --radius-{slug}: var(--radius-{slug});")

    for s_key, s_val in spacing.items():
        slug = _slugify_css_key(s_key)
        var_lines.append(f"  --space-{slug}: {s_val};")
        theme_lines.append(f"  --spacing-{slug}: var(--space-{slug});")

    for m_key, m_val in motion.items():
        slug = _slugify_css_key(m_key)
        if isinstance(m_val, dict):
            if m_val.get("duration") is not None:
                var_lines.append(f"  --duration-{slug}: {m_val['duration']};")
                theme_lines.append(f"  --duration-{slug}: var(--duration-{slug});")
            if m_val.get("timingFunction") is not None:
                var_lines.append(f"  --ease-{slug}: {m_val['timingFunction']};")
                theme_lines.append(f"  --ease-{slug}: var(--ease-{slug});")
            if m_val.get("delay") is not None:
                var_lines.append(f"  --delay-{slug}: {m_val['delay']};")
        else:
            var_lines.append(f"  --motion-{slug}: {m_val};")

    blocks: list[str] = [
        f"/* Generated by agent-do design init from DESIGN.md ({title} / archetype: {archetype}) — do not edit raw hexes */",
        f"{scope} {{\n" + "\n".join(var_lines) + "\n}",
    ]

    if include_theme and scope == ":root":
        blocks.append("@theme {\n" + "\n".join(theme_lines) + "\n}")

    if include_helpers:
        blocks.append(
            """/* Structural Craft Helpers (non-interactive card restraint, bounded transitions) */
.grid-editorial-12 {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: var(--space-lg, 32px);
  width: 100%;
  max-width: 1920px;
  margin-inline: auto;
}

.split-70-30 {
  display: grid;
  grid-template-columns: minmax(0, 7fr) minmax(0, 3fr);
  gap: var(--space-lg, 32px);
  align-items: start;
}

@media (max-width: 767px) {
  .grid-editorial-12,
  .split-70-30 {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--space-md, 16px);
  }
}

.hairline-rule {
  border: 0;
  border-top: 1px solid var(--color-rule);
}

.surface-shift {
  background-color: var(--color-surface-low);
  color: var(--color-on-surface);
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}"""
        )

    return "\n\n".join(blocks) + "\n"


def dimension_to_points(value: Any, *, em_size: float = 16.0) -> float:
    """Convert CSS lengths to points; fluid clamp sizes use the mobile-first minimum."""
    raw = str(value).strip()
    if raw.startswith("clamp(") and raw.endswith(")"):
        parts = _split_top_level(raw[6:-1])
        if len(parts) != 3:
            raise DesignError(f"Invalid native clamp dimension: {value!r}")
        minimum = dimension_to_points(parts[0], em_size=em_size)
        maximum = dimension_to_points(parts[2], em_size=em_size)
        if minimum > maximum or not re.fullmatch(
            r"[\d.]+(?:vw|vh|rem|px|pt|em)", parts[1].strip()
        ):
            raise DesignError(f"Unsupported native clamp dimension: {value!r}")
        return minimum
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(rem|px|pt|em)?", raw)
    if isinstance(value, bool) or not match:
        raise DesignError(f"Native tokens require a numeric length, got {value!r}")
    number = float(match.group(1))
    scale = {"rem": 16.0, "em": em_size}.get(match.group(2), 1.0)
    result = number * scale
    if not math.isfinite(result):
        raise DesignError(f"Non-finite native dimension: {value!r}")
    return result


def duration_to_milliseconds(value: Any) -> float:
    result = _parse_duration_ms(value)
    if result is None or not math.isfinite(result) or result < 0:
        raise DesignError(
            f"Native tokens require a nonnegative duration, got {value!r}"
        )
    return result


def duration_to_seconds(value: Any) -> float:
    return duration_to_milliseconds(value) / 1000.0


def _native_token_values(spec: dict[str, Any]) -> dict[str, Any]:
    tokens, errors, _ = resolve_dtcg_tokens(spec.get("tokens", spec))
    if spec.get("broken_refs") or errors:
        raise DesignError(
            "Cannot compile native tokens with unresolved DTCG references"
        )
    result: dict[str, Any] = {}
    try:
        result["colors"] = {
            key: resolve_color_targets(value)
            for key, value in sorted(tokens.get("colors", {}).items())
        }
    except (ValueError, TypeError) as exc:
        raise DesignError(f"Invalid native color: {exc}") from exc
    for source, dest in (("spacing", "spacing"), ("rounded", "radii")):
        result[dest] = {
            key: dimension_to_points(value)
            for key, value in sorted(tokens.get(source, {}).items())
        }
    typography = {}
    for key, value in sorted(tokens.get("typography", {}).items()):
        size = dimension_to_points(value.get("fontSize", "16px"))
        leading = value.get("lineHeight", 1.0)
        if re.fullmatch(r"[\d.]+", str(leading)):
            line_height = float(leading) * size
        elif str(leading).endswith("%"):
            line_height = float(str(leading)[:-1]) * size / 100.0
        else:
            line_height = dimension_to_points(leading, em_size=size)
        weight = str(value.get("fontWeight", "400"))
        weight = {"normal": "400", "bold": "700"}.get(weight, weight)
        if weight not in {str(i) for i in range(100, 1000, 100)}:
            raise DesignError(f"Unsupported native font weight: {weight!r}")
        if size <= 0 or not math.isfinite(line_height) or line_height < 0:
            raise DesignError(f"Invalid native typography dimensions for {key!r}")
        typography[key] = {
            "fontFamily": str(value.get("fontFamily", "System"))
            .split(",")[0]
            .strip()
            .strip("\"'"),
            "fontSize": size,
            "lineHeight": line_height,
            "fontWeight": weight,
            "letterSpacing": dimension_to_points(
                value.get("letterSpacing", 0), em_size=size
            ),
        }
    result["typography"] = typography
    result["motion"] = {
        key: {
            "durationMs": duration_to_milliseconds(
                value.get("duration", 0) if isinstance(value, dict) else value
            ),
            "delayMs": duration_to_milliseconds(
                value.get("delay", 0) if isinstance(value, dict) else 0
            ),
            "easing": str(
                value.get("timingFunction", "ease-in-out")
                if isinstance(value, dict)
                else "ease-in-out"
            ),
        }
        for key, value in sorted(tokens.get("motion", {}).items())
    }
    return result


def _rn_token_values(spec: dict[str, Any]) -> dict[str, Any]:
    values = _native_token_values(spec)
    values["colors"] = {key: value["hex"] for key, value in values["colors"].items()}
    return values


def compile_tokens_rn(
    spec: dict[str, Any], *, proto_tokens: list[dict[str, Any]] | None = None
) -> str:
    """Emit dependency-free TypeScript tokens, with numeric native lengths and durations."""
    values = _rn_token_values(spec)
    blocks = [
        "// Generated from DESIGN.md. Lengths are points; durations are milliseconds.\n"
        "// Fluid clamp sizes use their minimum; 1rem = 16pt."
    ]
    for key, value in values.items():
        blocks.append(
            f"export const {key} = {json.dumps(value, indent=2, ensure_ascii=False)} as const;"
        )
    names = list(values)
    if proto_tokens is not None:
        themes = {i: _rn_token_values(proto) for i, proto in enumerate(proto_tokens, 1)}
        blocks.append(
            f"export const protoThemes = {json.dumps(themes, indent=2, ensure_ascii=False)} as const;"
        )
        names.append("protoThemes")
    blocks.append("export const tokens = { " + ", ".join(names) + " } as const;")
    blocks.append("export type DesignTokens = typeof tokens;")
    return "\n\n".join(blocks) + "\n"


def _swift_identifier(raw: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", raw)
    name = words[0][:1].lower() + words[0][1:] if words else "token"
    name += "".join(word[:1].upper() + word[1:] for word in words[1:])
    if name[0].isdigit():
        name = "token" + name[:1].upper() + name[1:]
    # Declarations backtick identifiers so Swift keywords remain valid token names.
    return name


def _swift_string(value: str) -> str:
    # Escape one scalar at a time so literal backslashes cannot become interpolation.
    escapes = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return (
        '"'
        + "".join(
            escapes.get(c, f"\\u{{{ord(c):x}}}" if ord(c) < 32 else c) for c in value
        )
        + '"'
    )


def _swift_enum(name: str, declarations: list[tuple[str, str]]) -> list[str]:
    seen: set[str] = set()
    lines = [f"public enum {name} {{"]
    for raw_name, declaration in declarations:
        identifier = _swift_identifier(raw_name)
        if identifier in seen:
            raise DesignError(
                f"Swift token identifier collision in {name}: {raw_name!r}"
            )
        seen.add(identifier)
        lines.append(f"    public static let `{identifier}`{declaration}")
    return lines + ["}"]


def _swift_token_members(spec: dict[str, Any]) -> list[str]:
    values = _native_token_values(spec)
    groups: list[list[str]] = []
    colors = []
    for key, value in values["colors"].items():
        r, g, b, a = value["display_p3"]
        colors.append(
            (
                key,
                f" = Color(.displayP3, red: {r:.12g}, green: {g:.12g}, blue: {b:.12g}, opacity: {a:.12g})",
            )
        )
    groups.append(_swift_enum("Colors", colors))
    for source, enum in (("spacing", "Spacing"), ("radii", "Radius")):
        groups.append(
            _swift_enum(
                enum, [(k, f": CGFloat = {v:.12g}") for k, v in values[source].items()]
            )
        )
    typography = []
    weights = dict(
        zip(
            range(100, 1000, 100),
            (
                "ultraLight",
                "thin",
                "light",
                "regular",
                "medium",
                "semibold",
                "bold",
                "heavy",
                "black",
            ),
        )
    )
    for key, value in values["typography"].items():
        size = value["fontSize"]
        family = value["fontFamily"]
        weight = weights[int(value["fontWeight"])]
        font = (
            f"Font.system(size: {size:.12g}, weight: .{weight})"
            if family in {"System", "system-ui", "sans-serif", "-apple-system"}
            else f"Font.custom({_swift_string(family)}, size: {size:.12g}).weight(.{weight})"
        )
        typography.extend(
            [
                (key, f": Font = {font}"),
                (key + "-size", f": CGFloat = {size:.12g}"),
                (
                    key + "-line-spacing",
                    f": CGFloat = {max(0.0, value['lineHeight'] - size):.12g}",
                ),
                (key + "-letter-spacing", f": CGFloat = {value['letterSpacing']:.12g}"),
            ]
        )
    groups.append(_swift_enum("Typography", typography))
    motion = []
    for key, value in values["motion"].items():
        seconds = value["durationMs"] / 1000.0
        delay = value["delayMs"] / 1000.0
        motion.extend(
            [
                (key + "-duration", f": Double = {seconds:.12g}"),
                (key + "-delay", f": Double = {delay:.12g}"),
                (
                    key,
                    f": Animation = Animation.easeInOut(duration: {seconds:.12g}).delay({delay:.12g})",
                ),
            ]
        )
    groups.append(_swift_enum("Motion", motion))
    return [line for group in groups for line in group]


def compile_tokens_swiftui(
    spec: dict[str, Any], *, proto_tokens: list[dict[str, Any]] | None = None
) -> str:
    """Emit SwiftUI tokens with Display-P3 colors, point lengths and second durations."""
    lines = [
        "// Generated from DESIGN.md. Lengths are points; durations are seconds.",
        "// Fluid clamp sizes use their minimum; 1rem = 16pt.",
        "import SwiftUI",
        "",
        "public enum DesignTokens {",
    ]
    lines += ["    " + line for line in _swift_token_members(spec)]
    if proto_tokens is not None:
        lines.append("    public enum ProtoThemes {")
        for index, proto in enumerate(proto_tokens, 1):
            lines.append(f"        public enum Proto{index} {{")
            lines += ["            " + line for line in _swift_token_members(proto)]
            lines.append("        }")
        lines.append("    }")
    return "\n".join(lines + ["}", ""])

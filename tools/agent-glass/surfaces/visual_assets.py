"""Standalone vector/raster surface. Importing this module performs no I/O.

Raster generation is an explicit integration seam: RASTER_EDIT_RUNNER receives
(source_bytes, operation) and returns encoded image bytes. It never receives the
live path. The caller validates its output before the journal publishes it.
"""

from __future__ import annotations

import copy
import hashlib
from html import escape
import math
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib

from glass_core import ArtifactSnapshotUnit, CitationPill, GlassError, TextPatchUnit
from surfaces import GlassSurfaceAdapter, lint_prose_delta

RASTER_EDIT_RUNNER = None
SVG_NS = "http://www.w3.org/2000/svg"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_PIXELS = 40_000_000
MIMES = {
    "svg": "image/svg+xml",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
DRAWABLE = {
    "g",
    "rect",
    "circle",
    "ellipse",
    "path",
    "line",
    "polyline",
    "polygon",
    "text",
    "tspan",
    "foreignObject",
    "image",
    "use",
}
SAFE_TAGS = DRAWABLE | {
    "svg",
    "defs",
    "title",
    "desc",
    "linearGradient",
    "radialGradient",
    "stop",
    "marker",
    "clipPath",
    "mask",
    "pattern",
    "symbol",
}
NUMBER = r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?"
PRESENTATION = {
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-opacity",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "stroke-dasharray",
    "stroke-dashoffset",
    "opacity",
    "color",
    "stop-color",
    "stop-opacity",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "text-anchor",
    "dominant-baseline",
    "alignment-baseline",
    "letter-spacing",
    "word-spacing",
    "text-decoration",
    "visibility",
    "display",
    "clip-path",
    "clip-rule",
    "mask",
    "marker-start",
    "marker-mid",
    "marker-end",
    "paint-order",
    "vector-effect",
    "shape-rendering",
    "text-rendering",
}


def _number(value):
    if isinstance(value, bool):
        raise GlassError("Expected a finite number")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise GlassError("Expected a finite number") from exc
    if not math.isfinite(result):
        raise GlassError("Expected a finite number")
    return result


def _rect(values):
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        raise GlassError("Region requires x,y,width,height")
    x, y, w, h = map(_number, values)
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise GlassError("Region origin must be nonnegative and size positive")
    return [x, y, w, h]


def parse_anchor(spec):
    if spec.startswith(("node:", "#")):
        value = spec[5:] if spec.startswith("node:") else spec[1:]
        if not value:
            raise GlassError("Node ID is empty")
        return {"element_id": value}
    if re.fullmatch(r"svg:\d+", spec):
        return {"svg_index": int(spec[4:])}
    if spec.startswith("region:"):
        return {"rect": _rect(spec[7:].split(","))}
    if spec.startswith("text:"):
        value = spec[5:].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            return {"quote": value}
    raise GlassError(
        "Use node:<id>, #<id>, svg:<index>, region:x,y,w,h, or text:'quote'"
    )


def extract_citation(label, token):
    token = token.strip().removeprefix("[").removesuffix("]")
    match = re.fullmatch(r"(?:SVG|Node) #(.+)", token, re.I)
    if match:
        return CitationPill(label, "visual_region", {"element_id": match[1]})
    if token.lower().startswith("region "):
        try:
            return CitationPill(label, "visual_region", _region_locator(token[7:]))
        except GlassError:
            return None
    return None


def _region_locator(value):
    return {"rect": _rect(value.split(","))}


def _tag(node):
    return node.tag.rsplit("}", 1)[-1]


def _length(value, default=0):
    if value is None:
        return default
    match = re.fullmatch(f"({NUMBER})(px|pt|in|cm|mm)?", str(value).strip())
    if not match:
        raise GlassError(f"Unsupported SVG length: {value}")
    return _number(
        _number(match[1])
        * {None: 1, "px": 1, "pt": 96 / 72, "in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4}[
            match[2]
        ]
    )


def _style(node):
    result = dict(node.attrib)
    for declaration in node.get("style", "").split(";"):
        if ":" in declaration:
            key, value = declaration.split(":", 1)
            result[key.strip()] = value.strip()
    return result


def parse_svg(content):
    try:
        content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GlassError("SVG source must use UTF-8 encoding") from exc
    # ElementTree does not fetch external entities; reject DTDs as well so input
    # size cannot expand and the studio receives only an inert SVG vocabulary.
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", content, re.I):
        raise GlassError("SVG DTDs and entities are not supported")
    try:
        root = ET.fromstring(content)
    except (ET.ParseError, ValueError) as exc:
        raise GlassError("Malformed SVG XML") from exc
    if root.tag not in {"svg", "{" + SVG_NS + "}svg"}:
        raise GlassError("SVG root must be <svg>")
    ids = set()
    for node in root.iter():
        tag = _tag(node)
        if tag not in SAFE_TAGS or (
            node.tag.startswith("{") and not node.tag.startswith("{" + SVG_NS + "}")
        ):
            raise GlassError(f"Unsupported or active SVG element: {tag}")
        if node.get("id"):
            if node.get("id") in ids:
                raise GlassError("SVG IDs must be unique")
            ids.add(node.get("id"))
        for key, value in node.attrib.items():
            local = key.rsplit("}", 1)[-1].lower()
            if key.startswith("{") and key not in {
                "{http://www.w3.org/1999/xlink}href",
                "{http://www.w3.org/XML/1998/namespace}space",
            }:
                raise GlassError("Unsupported SVG namespaced attribute")
            if local.startswith("on") or local in {"src", "srcdoc"}:
                raise GlassError("SVG event handlers and active content are forbidden")
            if local == "href" and not value.startswith("#"):
                raise GlassError("SVG references must be local fragments")
            # Do not permit CSS escapes/comments to disguise active references.
            if (local == "style" or local in PRESENTATION) and any(
                c in value for c in ("\\", "/*", "@", "<", ">")
            ):
                raise GlassError("Unsupported SVG inline style")
            if local == "style":
                for declaration in value.split(";"):
                    if declaration.strip() and (
                        ":" not in declaration
                        or declaration.split(":", 1)[0].strip() not in PRESENTATION
                    ):
                        raise GlassError("SVG styles must be presentation properties")
            if re.search(
                r"(?:https?:|file:|javascript:|data:|@import|expression\s*\()",
                value,
                re.I,
            ):
                raise GlassError("External or active SVG resources are forbidden")
            for url in re.findall(r"url\s*\((.*?)\)", value, re.I):
                if not re.fullmatch(r"['\"]?#[\w.:-]+['\"]?", url.strip()):
                    raise GlassError("SVG URLs must be local fragments")
    box = root.get("viewBox")
    if box is not None:
        try:
            values = [_number(v) for v in re.split(r"[\s,]+", box.strip())]
        except GlassError:
            raise GlassError("Invalid SVG viewBox") from None
        if len(values) != 4 or values[2] <= 0 or values[3] <= 0:
            raise GlassError("SVG viewBox must have positive width and height")
    else:
        values = [0, 0, _length(root.get("width")), _length(root.get("height"))]
        if min(values[2:]) <= 0:
            raise GlassError("SVG requires a positive viewBox or dimensions")
    return root, values


def _path_bounds(value):
    """Control-hull estimate for paths; elliptical arcs remain unmeasured.

    An arc needs its actual sweep geometry, so do not invent a box from its
    numeric parameters. Straight, cubic and quadratic paths share this parser.
    """
    tokens = re.findall(f"[A-Za-z]|{NUMBER}", value)
    if re.sub(f"[A-Za-z]|{NUMBER}|[\\s,]+", "", value):
        raise GlassError("Invalid SVG path syntax")
    sizes = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}
    current, start, control, prior = (0, 0), (0, 0), None, ""
    points, command, index = [], None, 0
    while index < len(tokens):
        if tokens[index].isalpha():
            command = tokens[index]
            index += 1
        if command is None:
            raise GlassError("SVG path must start with a command")
        name = command.upper()
        if name == "Z":
            points.append(start)
            current, control, prior, command = start, None, name, None
            continue
        count = sizes.get(name)
        if count is None or index + count > len(tokens):
            raise GlassError("Invalid SVG path command")
        numbers = [_number(v) for v in tokens[index : index + count]]
        index += count
        if name == "A":
            return None
        x, y = current
        relative = command.islower()
        if name == "H":
            pair = [(numbers[0] + (x if relative else 0), y)]
        elif name == "V":
            pair = [(x, numbers[0] + (y if relative else 0))]
        else:
            pair = [
                (
                    numbers[i] + (x if relative else 0),
                    numbers[i + 1] + (y if relative else 0),
                )
                for i in range(0, count, 2)
            ]
        if name in {"S", "T"}:
            allowed = {"C", "S"} if name == "S" else {"Q", "T"}
            reflection = (
                (2 * x - control[0], 2 * y - control[1])
                if control is not None and prior in allowed
                else current
            )
            points.append(reflection)
        points.extend(pair)
        control = (
            pair[-2] if name in {"C", "S", "Q"} else reflection if name == "T" else None
        )
        current, prior = pair[-1], name
        if name == "M":
            start = current
            command = "l" if relative else "L"
    if not points:
        return None
    xs, ys = zip(*points)
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def _bounds(node, inherited):
    """Conservative local geometry. Text is an estimate, never font shaping."""
    a = {**inherited, **_style(node)}

    def n(key, default=0):
        return _length(a.get(key), default)

    tag = _tag(node)
    try:
        if tag in {"rect", "image", "foreignObject", "svg"}:
            return [n("x"), n("y"), n("width"), n("height")]
        if tag in {"circle", "ellipse"}:
            rx, ry = (n("r"), n("r")) if tag == "circle" else (n("rx"), n("ry"))
            return [n("cx") - rx, n("cy") - ry, 2 * rx, 2 * ry]
        if tag == "line":
            x1, y1, x2, y2 = (n(k) for k in ("x1", "y1", "x2", "y2"))
            return [min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1)]
        if tag == "path":
            return _path_bounds(a.get("d", ""))
        if tag in {"polyline", "polygon"}:
            numbers = [
                _number(v)
                for v in re.split(r"[\s,]+", a.get("points", "").strip())
                if v
            ]
            if len(numbers) < 4 or len(numbers) % 2:
                return None
            xs, ys = numbers[::2], numbers[1::2]
            return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]
        if tag in {"text", "tspan"}:
            text = "".join(node.itertext())
            size = n("font-size", 16)
            width = len(text) * size * 0.65
            shift = {"middle": 0.5, "end": 1}.get(a.get("text-anchor"), 0)
            return [
                n("x") + n("dx") - width * shift,
                n("y") + n("dy") - size * 0.8,
                width,
                size,
            ]
    except GlassError:
        return None
    return None


IDENTITY = (1, 0, 0, 1, 0, 0)


def _multiply(a, b):
    return (
        a[0] * b[0] + a[2] * b[1],
        a[1] * b[0] + a[3] * b[1],
        a[0] * b[2] + a[2] * b[3],
        a[1] * b[2] + a[3] * b[3],
        a[0] * b[4] + a[2] * b[5] + a[4],
        a[1] * b[4] + a[3] * b[5] + a[5],
    )


def _transform(value):
    matrix, pos = IDENTITY, 0
    for match in re.finditer(r"([A-Za-z]+)\s*\(([^)]*)\)", value):
        if value[pos : match.start()].strip(" ,\t\r\n"):
            raise GlassError("Invalid SVG transform")
        pos = match.end()
        args = [_number(v) for v in re.split(r"[\s,]+", match[2].strip()) if v]
        name = match[1]
        if name == "matrix" and len(args) == 6:
            part = tuple(args)
        elif name == "translate" and len(args) in (1, 2):
            part = (1, 0, 0, 1, args[0], args[1] if len(args) == 2 else 0)
        elif name == "scale" and len(args) in (1, 2):
            part = (args[0], 0, 0, args[-1], 0, 0)
        elif name == "rotate" and len(args) in (1, 3):
            radians = math.radians(args[0])
            c, s = math.cos(radians), math.sin(radians)
            part = (c, s, -s, c, 0, 0)
            if len(args) == 3:
                x, y = args[1:]
                part = _multiply(
                    _multiply((1, 0, 0, 1, x, y), part), (1, 0, 0, 1, -x, -y)
                )
        elif name in {"skewX", "skewY"} and len(args) == 1:
            skew = math.tan(math.radians(args[0]))
            part = (1, 0, skew, 1, 0, 0) if name == "skewX" else (1, skew, 0, 1, 0, 0)
        else:
            raise GlassError("Unsupported SVG transform")
        matrix = _multiply(matrix, part)
        if not all(math.isfinite(v) for v in matrix):
            raise GlassError("Nonfinite SVG transform")
    if value[pos:].strip(" ,\t\r\n"):
        raise GlassError("Invalid SVG transform")
    return matrix


def _transformed_box(box, matrix):
    if box is None:
        return None
    x, y, w, h = box
    points = [
        (
            matrix[0] * a + matrix[2] * b + matrix[4],
            matrix[1] * a + matrix[3] * b + matrix[5],
        )
        for a, b in ((x, y), (x + w, y), (x, y + h), (x + w, y + h))
    ]
    xs, ys = zip(*points)
    if not all(math.isfinite(value) for point in points for value in point):
        raise GlassError("SVG geometry exceeds finite coordinates")
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def inspect_svg(content):
    root, viewbox = parse_svg(content)
    elements, colors, fonts, definitions, unknown = [], set(), set(), [], []

    def walk(node, inherited, matrix=IDENTITY, in_defs=False):
        tag, index = _tag(node), len(elements)
        attrs = _style(node)
        style = {
            **inherited,
            **{
                k: v
                for k, v in attrs.items()
                if k in {"font-size", "font-family", "text-anchor", "fill", "stroke"}
            },
        }
        matrix = _multiply(matrix, _transform(node.get("transform", "")))
        box = (
            viewbox if node is root else _transformed_box(_bounds(node, style), matrix)
        )
        row = {
            "svg_index": index,
            "element_id": node.get("id", f"svg:{index}"),
            "tag": tag,
            "attrs": dict(node.attrib),
            "text": "".join(node.itertext())
            if tag in {"text", "tspan"}
            else (node.text or ""),
            "bbox": box,
            "bbox_space": "viewBox",
            "in_defs": in_defs
            or tag in {"defs", "symbol", "marker", "clipPath", "mask", "pattern"},
        }
        elements.append(row)
        if tag in DRAWABLE - {"g"} and box is None:
            unknown.append(row["element_id"])
        for value in attrs.values():
            colors.update(
                re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([\d\s.,%/]+\)", value)
            )
        if style.get("font-family"):
            fonts.add(style["font-family"])
        if tag in {"linearGradient", "radialGradient", "marker"}:
            definitions.append(
                {"id": node.get("id"), "tag": tag, "attrs": dict(node.attrib)}
            )
        for child in node:
            walk(child, style, matrix, row["in_defs"])
        if tag == "g":
            boxes = [
                e["bbox"]
                for e in elements[index + 1 :]
                if e["bbox"] and e["in_defs"] == row["in_defs"]
            ]
            if boxes:
                left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
                row["bbox"] = [
                    left,
                    top,
                    max(b[0] + b[2] for b in boxes) - left,
                    max(b[1] + b[3] for b in boxes) - top,
                ]

    walk(root, {})
    labels = [
        e
        for e in elements
        if e["tag"] == "text"
        and e["bbox"]
        and e["bbox_space"] == "viewBox"
        and not e["in_defs"]
    ]
    collisions, outside, overflow = [], [], []
    for i, a in enumerate(labels):
        x, y, w, h = a["bbox"]
        for b in labels[i + 1 :]:
            X, Y, W, H = b["bbox"]
            if min(x + w, X + W) > max(x, X) and min(y + h, Y + H) > max(y, Y):
                collisions.append([a["element_id"], b["element_id"]])
        containers = [
            e
            for e in elements
            if e["tag"] == "rect"
            and e["bbox"]
            and not e["in_defs"]
            and e["bbox"][0] <= x < e["bbox"][0] + e["bbox"][2]
            and e["bbox"][1] <= y < e["bbox"][1] + e["bbox"][3]
        ]
        if containers:
            container = min(containers, key=lambda e: e["bbox"][2] * e["bbox"][3])
            X, Y, W, H = container["bbox"]
            if x + w > X + W or y + h > Y + H:
                overflow.append([a["element_id"], container["element_id"]])
    vx, vy, vw, vh = viewbox
    for e in elements:
        if e["bbox"] and e["bbox_space"] == "viewBox" and not e["in_defs"]:
            x, y, w, h = e["bbox"]
            if x < vx or y < vy or x + w > vx + vw or y + h > vy + vh:
                outside.append(e["element_id"])
    return {
        "format": "svg",
        "viewBox": viewbox,
        "width": root.get("width"),
        "height": root.get("height"),
        "palette": sorted(colors),
        "font_families": sorted(fonts),
        "defs": definitions,
        "elements": elements,
        "mechanics": {
            "text_collisions": collisions,
            "text_box_overflow": overflow,
            "out_of_viewbox": outside,
            "unmeasured_elements": unknown,
            "metrics": "Estimated text boxes (0.65 em per character), affine transforms applied; paths and complex typography require visual review.",
        },
    }


def _dimensions(fmt, w, h, mode, depth, alpha, size):
    if w <= 0 or h <= 0 or w * h > MAX_PIXELS:
        raise GlassError("Image dimensions are invalid or exceed 40 million pixels")
    return {
        "format": fmt,
        "width": w,
        "height": h,
        "color_mode": mode,
        "bit_depth": depth,
        "alpha": alpha,
        "aspect_ratio": w / h,
        "file_size": size,
    }


def _png_chunks(data):
    if not data.startswith(PNG_MAGIC):
        raise GlassError("Invalid PNG signature")
    chunks, pos = [], 8
    while pos + 12 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise GlassError("Truncated PNG chunk")
        value = data[pos + 8 : pos + 8 + length]
        crc = struct.unpack_from(">I", data, pos + 8 + length)[0]
        if zlib.crc32(kind + value) & 0xFFFFFFFF != crc:
            raise GlassError("Invalid PNG checksum")
        chunks.append((kind, value))
        pos = end
        if kind == b"IEND":
            if value or pos != len(data):
                raise GlassError("Invalid PNG end")
            break
    if (
        not chunks
        or chunks[0][0] != b"IHDR"
        or len(chunks[0][1]) != 13
        or chunks[-1][0] != b"IEND"
        or not any(k == b"IDAT" and v for k, v in chunks)
    ):
        raise GlassError("Incomplete PNG")
    return chunks


def inspect_raster(data):
    size = len(data)
    if data.startswith(PNG_MAGIC):
        chunks = _png_chunks(data)
        w, h, depth, color, compression, filt, interlace = struct.unpack(
            ">IIBBBBB", chunks[0][1]
        )
        modes = {
            0: ("L", (1, 2, 4, 8, 16)),
            2: ("RGB", (8, 16)),
            3: ("P", (1, 2, 4, 8)),
            4: ("LA", (8, 16)),
            6: ("RGBA", (8, 16)),
        }
        if (
            color not in modes
            or depth not in modes[color][1]
            or compression
            or filt
            or interlace not in (0, 1)
        ):
            raise GlassError("Invalid PNG IHDR")
        return _dimensions(
            "png",
            w,
            h,
            modes[color][0],
            depth,
            color in (4, 6) or any(k == b"tRNS" for k, _ in chunks),
            size,
        )
    if data.startswith(b"\xff\xd8"):
        pos, frame, scan = 2, None, False
        while pos < size:
            if data[pos] != 255:
                raise GlassError("Malformed JPEG marker")
            while pos < size and data[pos] == 255:
                pos += 1
            if pos >= size:
                break
            marker = data[pos]
            pos += 1
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                continue
            if pos + 2 > size:
                break
            length = int.from_bytes(data[pos : pos + 2], "big")
            if length < 2 or pos + length > size:
                raise GlassError("Truncated JPEG segment")
            payload = data[pos + 2 : pos + length]
            if marker in {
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
            }:
                if len(payload) < 6 or len(payload) != 6 + 3 * payload[5]:
                    raise GlassError("Invalid JPEG frame")
                depth, h, w, channels = struct.unpack_from(">BHHB", payload)
                if channels not in (1, 3, 4):
                    raise GlassError("Unsupported JPEG color components")
                frame = _dimensions(
                    "jpeg",
                    w,
                    h,
                    {1: "L", 3: "YCbCr/RGB", 4: "CMYK"}[channels],
                    depth,
                    False,
                    size,
                )
            if marker == 0xDA:
                scan = pos + length < size - 2
                break
            pos += length
        if frame and scan and data.endswith(b"\xff\xd9"):
            return frame
        raise GlassError("Incomplete JPEG image")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if size < 20 or int.from_bytes(data[4:8], "little") + 8 != size:
            raise GlassError("Invalid WebP RIFF size")
        pos, frame, extended = 12, None, None
        while pos + 8 <= size:
            tag = data[pos : pos + 4]
            length = int.from_bytes(data[pos + 4 : pos + 8], "little")
            payload = data[pos + 8 : pos + 8 + length]
            pos += 8 + length + (length % 2)
            if len(payload) != length or pos > size:
                raise GlassError("Truncated WebP chunk")
            if tag == b"VP8X":
                if length != 10:
                    raise GlassError("Invalid WebP extended header")
                extended = (
                    1 + int.from_bytes(payload[4:7], "little"),
                    1 + int.from_bytes(payload[7:10], "little"),
                    bool(payload[0] & 16),
                )
                if payload[0] & 2:
                    raise GlassError("Animated WebP requires an animation surface")
            elif tag == b"VP8 ":
                if length <= 10 or payload[3:6] != b"\x9d\x01\x2a" or payload[0] & 1:
                    raise GlassError("Invalid WebP VP8 frame")
                w, h = struct.unpack_from("<HH", payload, 6)
                frame = (w & 0x3FFF, h & 0x3FFF, False)
            elif tag == b"VP8L":
                if length <= 5 or payload[0] != 0x2F:
                    raise GlassError("Invalid WebP lossless frame")
                bits = int.from_bytes(payload[1:5], "little")
                if bits >> 29:
                    raise GlassError("Invalid WebP lossless version")
                frame = (
                    (bits & 0x3FFF) + 1,
                    ((bits >> 14) & 0x3FFF) + 1,
                    bool(bits & (1 << 28)),
                )
        if pos != size or frame is None:
            raise GlassError("Incomplete WebP image")
        if extended and extended[:2] != frame[:2]:
            raise GlassError("WebP canvas/frame dimensions disagree")
        w, h, alpha = extended or frame
        return _dimensions("webp", w, h, "RGBA" if alpha else "RGB", 8, alpha, size)
    raise GlassError("Expected a valid PNG, JPEG, or WebP image")


def _png_decode(data):
    info = inspect_raster(data)
    chunks = _png_chunks(data)
    header = chunks[0][1]
    color, interlace = header[9], header[12]
    if info["bit_depth"] != 8 or color not in (0, 2, 4, 6) or interlace:
        raise GlassError(
            "Portable PNG editing requires non-interlaced 8-bit L/RGB/LA/RGBA"
        )
    if any(k == b"acTL" for k, _ in chunks):
        raise GlassError("Animated PNG editing is not supported")
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[color]
    stride, height = info["width"] * channels, info["height"]
    expected = (stride + 1) * height
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(
            b"".join(v for k, v in chunks if k == b"IDAT"), expected + 1
        )
    except zlib.error as exc:
        raise GlassError("Invalid PNG compressed pixels") from exc
    if len(raw) != expected or not decoder.eof or decoder.unused_data:
        raise GlassError("PNG pixel data length disagrees with dimensions")
    rows, previous = [], bytearray(stride)
    for y in range(height):
        mode, row = (
            raw[y * (stride + 1)],
            bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)]),
        )
        if mode > 4:
            raise GlassError("Invalid PNG row filter")
        for x in range(stride):
            a, b, c = (
                row[x - channels] if x >= channels else 0,
                previous[x],
                previous[x - channels] if x >= channels else 0,
            )
            if mode == 4:
                p = a + b - c
                distances = [abs(p - a), abs(p - b), abs(p - c)]
                predictor = (a, b, c)[distances.index(min(distances))]
            else:
                predictor = (0, a, b, (a + b) // 2)[mode]
            row[x] = (row[x] + predictor) & 255
        rows.append(bytes(row))
        previous = row
    return info, channels, rows, chunks


def _png_chunk(kind, value):
    return (
        struct.pack(">I", len(value))
        + kind
        + value
        + struct.pack(">I", zlib.crc32(kind + value) & 0xFFFFFFFF)
    )


def _png_encode(w, h, channels, rows, chunks=()):
    header = struct.pack(
        ">IIBBBBB", w, h, 8, {1: 0, 3: 2, 2: 4, 4: 6}[channels], 0, 0, 0
    )
    # Preserve color interpretation/transparency, not stale dimensions or EXIF.
    metadata = b"".join(
        _png_chunk(k, v)
        for k, v in chunks
        if k in {b"iCCP", b"sRGB", b"gAMA", b"cHRM", b"tRNS"}
    )
    return (
        PNG_MAGIC
        + _png_chunk(b"IHDR", header)
        + metadata
        + _png_chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in rows)))
        + _png_chunk(b"IEND", b"")
    )


def _pixel_rect(operation, info):
    values = _rect([operation.get(k) for k in ("x", "y", "width", "height")])
    if all(v <= 1 for v in values):
        values = [
            v * info[k] for v, k in zip(values, ("width", "height", "width", "height"))
        ]
    x, y = math.floor(values[0]), math.floor(values[1])
    right, bottom = math.ceil(values[0] + values[2]), math.ceil(values[1] + values[3])
    if right > info["width"] or bottom > info["height"]:
        raise GlassError("Crop exceeds image dimensions")
    return x, y, right - x, bottom - y


def _size(op):
    w, h = (_number(op.get(k)) for k in ("width", "height"))
    if not w.is_integer() or not h.is_integer():
        raise GlassError("Resize dimensions must be integers")
    _dimensions("png", w, h, "", 8, False, 0)
    return int(w), int(h)


def mutate_raster(data, operation):
    info, op = inspect_raster(data), operation.get("op")
    if op in {"annotate_svg_overlay", "generate_edit"}:
        if (
            not isinstance(operation.get("prompt"), str)
            or not operation["prompt"].strip()
        ):
            raise GlassError("Image generation requires a prompt")
        if operation.get("region") is not None:
            _rect(operation["region"])
        if RASTER_EDIT_RUNNER is None:
            raise GlassError(
                "No raster generation provider configured (RASTER_EDIT_RUNNER)"
            )
        result = RASTER_EDIT_RUNNER(data, copy.deepcopy(operation))
        if not isinstance(result, bytes):
            raise GlassError("Raster runner must return encoded image bytes")
    elif op in {"crop_region", "resize_image"}:
        dims = _pixel_rect(operation, info) if op == "crop_region" else _size(operation)
        portable = (
            info["format"] == "png"
            and info["bit_depth"] == 8
            and info["color_mode"] in {"L", "LA", "RGB", "RGBA"}
            and data[28] == 0
        )
        if portable:
            info, channels, rows, chunks = _png_decode(data)
            if op == "crop_region":
                x, y, w, h = dims
                rows = [
                    row[x * channels : (x + w) * channels] for row in rows[y : y + h]
                ]
            else:
                w, h = dims
                rows = [
                    b"".join(
                        rows[min(info["height"] - 1, y * info["height"] // h)][
                            (x * info["width"] // w) * channels : (
                                x * info["width"] // w + 1
                            )
                            * channels
                        ]
                        for x in range(w)
                    )
                    for y in range(h)
                ]
            result = _png_encode(w, h, channels, rows, chunks)
        else:
            webp = info["format"] == "webp"
            sips = Path("/usr/bin/sips")
            if not webp and not sips.is_file():
                raise GlassError("This raster encoding requires macOS /usr/bin/sips")
            with tempfile.TemporaryDirectory(prefix="glass-raster-") as directory:
                source = Path(directory) / ("source." + info["format"])
                output = Path(directory) / ("candidate." + info["format"])
                source.write_bytes(data)
                if op == "crop_region":
                    x, y, w, h = dims
                    args = [
                        "--cropToHeightWidth",
                        str(h),
                        str(w),
                        "--cropOffset",
                        str(y),
                        str(x),
                    ]
                else:
                    w, h = dims
                    args = ["-z", str(h), str(w)]
                if webp:
                    # sips decodes WebP but cannot encode it. The image tool owns
                    # codec selection; do not attempt and retry another backend.
                    tool = Path(__file__).resolve().parents[3] / "agent-do"
                    verb = "crop" if op == "crop_region" else "resize"
                    geometry = f"{w}x{h}+{x}+{y}" if verb == "crop" else f"{w}x{h}!"
                    command = [
                        str(tool),
                        "image",
                        verb,
                        str(source),
                        geometry,
                        "--output",
                        str(output),
                    ]
                else:
                    command = [str(sips), *args, str(source), "--out", str(output)]
                try:
                    run = subprocess.run(command, capture_output=True, timeout=30)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise GlassError("Raster transform backend is unavailable") from exc
                if run.returncode or not output.is_file():
                    raise GlassError(
                        "Raster codec could not produce the requested format"
                    )
                result = output.read_bytes()
            actual = inspect_raster(result)
            if (actual["width"], actual["height"]) != (w, h):
                raise GlassError("Raster transform produced incorrect dimensions")
    else:
        raise GlassError(f"Unknown raster operation: {op}")
    after = inspect_raster(result)
    if after["format"] != info["format"]:
        raise GlassError("Raster edit must preserve the source file format")
    if (
        after["format"] == "png"
        and after["bit_depth"] == 8
        and after["color_mode"] in {"L", "LA", "RGB", "RGBA"}
        and result[28] == 0
    ):
        # Validate complete pixel streams in the portable supported subset.
        _png_decode(result)
    return result


def _node(root, operation):
    nodes = list(root.iter())
    if operation.get("element_id") is not None:
        key = operation["element_id"]
        found = [n for i, n in enumerate(nodes) if n.get("id", f"svg:{i}") == key]
    elif operation.get("svg_index") is not None:
        index = operation["svg_index"]
        if type(index) is not int or not 0 <= index < len(nodes):
            raise GlassError("SVG index is out of range")
        found = [nodes[index]]
    elif operation.get("quote") is not None:
        found = [
            n
            for n in nodes
            if _tag(n) == "text" and "".join(n.itertext()) == operation["quote"]
        ]
    else:
        raise GlassError("SVG operation requires a node locator")
    if len(found) != 1:
        raise GlassError("SVG locator must resolve to exactly one node")
    return found[0]


def _svg_text(root):
    return "\n".join("".join(n.itertext()) for n in root.iter() if _tag(n) == "text")


def mutate_svg(data, operations):
    root, _ = parse_svg(data)
    baseline = inspect_svg(data)
    before_text = _svg_text(root)
    for operation in operations:
        op = operation.get("op")
        if op == "replace_svg":
            if not isinstance(operation.get("svg_xml"), str):
                raise GlassError("replace_svg requires svg_xml")
            root, _ = parse_svg(operation["svg_xml"].encode())
        elif op == "set_svg_text":
            node = _node(root, operation)
            if _tag(node) not in {"text", "tspan"} or not isinstance(
                operation.get("text"), str
            ):
                raise GlassError("set_svg_text requires text on a text/tspan node")
            for child in list(node):
                node.remove(child)
            node.text = operation["text"]
        elif op == "set_svg_attrs":
            node, attrs = _node(root, operation), operation.get("attrs")
            if not isinstance(attrs, dict) or not attrs:
                raise GlassError("set_svg_attrs requires attribute updates")
            for key, value in attrs.items():
                if (
                    not isinstance(key, str)
                    or not re.fullmatch(r"[A-Za-z_][\w.-]*", key)
                    or not isinstance(value, (str, int, float))
                    or isinstance(value, bool)
                ):
                    raise GlassError("Invalid SVG attribute update")
                if isinstance(value, (int, float)):
                    _number(value)
                if value == "":
                    node.attrib.pop(key, None)
                else:
                    node.set(key, str(value))
        elif op == "recolor_palette":
            mapping = operation.get("mapping")
            if (
                not isinstance(mapping, dict)
                or not mapping
                or not all(
                    isinstance(k, str) and isinstance(v, str)
                    for k, v in mapping.items()
                )
            ):
                raise GlassError("recolor_palette requires a color mapping")
            for node in root.iter():
                for key in ("fill", "stroke", "stop-color"):
                    if node.get(key) in mapping:
                        node.set(key, mapping[node.get(key)])
                if "style" in node.attrib:
                    parts = []
                    for declaration in node.get("style").split(";"):
                        if ":" in declaration:
                            key, value = declaration.split(":", 1)
                            if key.strip() in {"fill", "stroke", "stop-color"}:
                                value = mapping.get(value.strip(), value)
                            declaration = key + ":" + value
                        parts.append(declaration)
                    node.set("style", ";".join(parts))
        else:
            raise GlassError(f"Unknown SVG operation: {op}")
    if root.tag == "svg":
        root.set("xmlns", SVG_NS)
    result = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    after = inspect_svg(result)
    lint = lint_prose_delta(before_text, _svg_text(root), filename="visual-labels.md")
    if not lint["ok"]:
        raise GlassError(
            "SVG text introduces prose lint regressions: " + str(lint["regressions"])
        )
    for key in ("text_collisions", "text_box_overflow", "out_of_viewbox"):
        before = {str(v) for v in baseline["mechanics"][key]}
        if any(str(v) not in before for v in after["mechanics"][key]):
            raise GlassError(
                f"SVG introduces estimated {key}; adjust layout before publishing"
            )
    before_nodes = {e["element_id"]: e for e in baseline["elements"]}
    for element in after["elements"]:
        if (
            element["tag"] in {"text", "tspan"}
            and element["bbox"] is None
            and element != before_nodes.get(element["element_id"])
        ):
            raise GlassError("Changed SVG text geometry cannot be measured")
    return result, {
        "svg_xml": True,
        "prose_delta": lint,
        "mechanics": after["mechanics"],
    }


def build_context(
    session, anchor, question="", *, images=False, editing=False, lossless=False
):
    data = session.path.read_bytes()
    svg = session.path.suffix.lower() == ".svg"
    info = inspect_svg(data) if svg else inspect_raster(data)
    context = {
        **info,
        "artifact_sha256": hashlib.sha256(data).hexdigest(),
        "selection": anchor.locator,
    }
    if svg:
        context["svg_xml"] = data.decode("utf-8")
        if any(k in anchor.locator for k in ("element_id", "svg_index", "quote")):
            root, _ = parse_svg(data)
            selected = _node(root, anchor.locator)
            context["selected_node"] = ET.tostring(selected, encoding="unicode")
    elif "rect" in anchor.locator:
        context["selected_pixels"] = list(
            _pixel_rect(
                dict(zip(("x", "y", "width", "height"), anchor.locator["rect"])), info
            )
        )
    if not svg and Path("/usr/bin/sips").is_file():
        # Enrichment is advisory; the portable header remains dimension authority.
        try:
            metadata = subprocess.run(
                [
                    "/usr/bin/sips",
                    "-g",
                    "space",
                    "-g",
                    "profile",
                    "-g",
                    "orientation",
                    str(session.path),
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if metadata.returncode == 0:
                context["metadata"] = {
                    key.strip(): value.strip()
                    for line in metadata.stdout.splitlines()[1:]
                    if ":" in line
                    for key, value in [line.split(":", 1)]
                    if key.strip() in {"space", "profile", "orientation"}
                }
        except (OSError, subprocess.TimeoutExpired):
            context["metadata"] = {"status": "unavailable"}
    return context, [data] if images and not svg else []


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    before = session.path.read_bytes()
    if session.path.suffix.lower() == ".svg":
        after, evidence = mutate_svg(before, plan["edits"])
        # TextPatchUnit uses UTF-8, preserving the exact original bytes for Undo.
        try:
            before_text, after_text = before.decode("utf-8"), after.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GlassError("SVG editing requires UTF-8 source encoding") from exc
        unit = TextPatchUnit(str(session.path), before_text, after_text)
    else:
        after = before
        for operation in plan["edits"]:
            after = mutate_raster(after, operation)
        a, b = session.journal.store_blob(before), session.journal.store_blob(after)
        unit = ArtifactSnapshotUnit(
            str(session.path),
            a,
            b,
            str(session.journal.blob_dir / a),
            str(session.journal.blob_dir / b),
        )
        evidence = {"raster_header": inspect_raster(after), "byte_snapshot": True}
    if before == after:
        raise GlassError("Edit did not change the visual asset")
    return {"units": [unit], "verifications": evidence}


STUDIO_SCRIPT = """(() => {
  if(window.glassVisualZoomInstalled)return;
  window.glassVisualZoomInstalled=true;
  document.addEventListener('input',event=>{
    if(event.target.id!=='visualZoom')return;
    const stage=document.getElementById('visualCanvas');
    if(stage)stage.style.width=(Number(stage.dataset.width)*Number(event.target.value)/100)+'px';
  });
})();"""


def studio_state(session):
    data = session.path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    svg = session.path.suffix.lower() == ".svg"
    info = inspect_svg(data) if svg else inspect_raster(data)
    nodes, palette = "", ""
    if svg:
        root, box = parse_svg(data)
        w, h = box[2:]
        # Build fresh, namespace-free SVG with only validated attributes. IDs are
        # scoped to the asset to prevent collisions with studio controls.
        id_map = {
            n.get("id"): "visual-" + str(i)
            for i, n in enumerate(root.iter())
            if n.get("id")
        }
        for i, node in enumerate(root.iter()):
            tag = _tag(node)
            node.tag = tag
            original_id = node.get("id")
            for key, value in list(node.attrib.items()):
                if key.startswith("data-") or key in {"class", "tabindex", "autofocus"}:
                    node.attrib.pop(key)
                    continue
                if key.rsplit("}", 1)[-1] == "href":
                    node.attrib.pop(key)
                    node.set("href", "#" + id_map.get(value[1:], "missing"))
                else:
                    node.set(
                        key,
                        re.sub(
                            r"url\(['\"]?#([^)'\"]+)['\"]?\)",
                            lambda m: "url(#" + id_map.get(m[1], "missing") + ")",
                            value,
                        ),
                    )
            if original_id:
                node.set("id", id_map[original_id])
            if tag in DRAWABLE:
                select = "node:" + original_id if original_id else f"svg:{i}"
                label = ("".join(node.itertext()) or original_id or tag)[:120]
                node.set("data-glass-select", select)
                node.set("data-glass-label", label)
                nodes += f'<button data-glass-select="{escape(select, quote=True)}" data-glass-label="{escape(label, quote=True)}">{escape(tag + ": " + label)}</button>'
        root.set("xmlns", SVG_NS)
        root.set("viewBox", " ".join(map(str, box)))
        root.set("width", "100%")
        root.set("height", "100%")
        media = ET.tostring(root, encoding="unicode")
        palette = " ".join(
            f'<span title="{escape(c, quote=True)}" style="display:inline-block;width:24px;height:24px;background:{escape(c, quote=True)}"></span>'
            for c in info["palette"]
        )
        subtitle = f"SVG · {w:g} × {h:g} · {len(info['elements'])} nodes"
    else:
        w, h = info["width"], info["height"]
        media = f'<img src="/api/media?t={digest}" alt="{escape(session.path.name, quote=True)}" draggable="false" style="display:block;width:100%;height:100%">'
        subtitle = f"{info['format'].upper()} · {w} × {h} px · {info['color_mode']} · {info['aspect_ratio']:.3f}:1"
    html = f'<div><label>Zoom <input id="visualZoom" type="range" min="10" max="400" value="100"></label><div>{palette}</div><div style="overflow:auto;max-height:75vh;background:#171b23;padding:24px"><div id="visualCanvas" data-width="{w}" data-glass-marquee data-glass-label="Visual region" style="position:relative;width:{w}px;aspect-ratio:{w}/{h};background:repeating-conic-gradient(#ddd 0% 25%,#fff 0% 50%) 0/20px 20px">{media}</div></div><nav aria-label="Visual nodes">{nodes}</nav></div>'
    return {
        "title": session.path.name,
        "subtitle": subtitle,
        "health": "Ready",
        "view_html": html,
        "script": STUDIO_SCRIPT,
        "mechanics": info.get("mechanics", {}),
    }


def studio_media(session, query):
    data = session.path.read_bytes()
    if session.path.suffix.lower() == ".svg":
        parse_svg(data)
        fmt = "svg"
    else:
        fmt = inspect_raster(data)["format"]
    return data, MIMES[fmt], {"Cache-Control": "no-store"}


EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op"],
    "properties": {
        "op": {
            "type": "string",
            "enum": [
                "set_svg_text",
                "set_svg_attrs",
                "recolor_palette",
                "replace_svg",
                "crop_region",
                "resize_image",
                "annotate_svg_overlay",
                "generate_edit",
            ],
        },
        "element_id": {"type": "string"},
        "svg_index": {"type": "integer", "minimum": 0},
        "quote": {"type": "string"},
        "text": {"type": "string"},
        "attrs": {"type": "object", "additionalProperties": {"type": "string"}},
        "mapping": {"type": "object", "additionalProperties": {"type": "string"}},
        "svg_xml": {"type": "string"},
        "prompt": {"type": "string"},
        **{k: {"type": "number"} for k in ("x", "y", "width", "height")},
        "region": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 4,
            "maxItems": 4,
        },
    },
}

SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="visual_asset",
    anchor_kind="visual_region",
    suffixes=(".svg", ".png", ".jpg", ".jpeg", ".webp"),
    requires_local_file=True,
    whole_label="Whole visual",
    target_hint="Whole visual · Select a node or drag a region",
    subject_singular="selected visual region",
    subject_plural="visual elements",
    edit_schemas={"visual_asset": EDIT_SCHEMA},
    default_schema_key="visual_asset",
    grammar="Use op set_svg_text (element_id/svg_index/quote,text), set_svg_attrs (element_id/svg_index,attrs), recolor_palette (mapping), or replace_svg (svg_xml) for a full vector redesign. Preserve facts unless asked to change copy. SVG must be inert, standalone, positive-sized, with labels fitting without overlap. Raster: crop_region (x,y,width,height; all <=1 means normalized), resize_image (integer pixel width,height), or generate_edit/annotate_svg_overlay (prompt, optional region) only when an image provider is configured. Cite [SVG #id], [Node #id], or [Region x,y,w,h]. Geometry estimates are not rendered font measurements.",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    needs_visual_evidence=lambda session,
    anchor,
    question,
    editing: session.path.suffix.lower() != ".svg",
    build_context=build_context,
    apply_edits=apply_edits,
    target_briefing=lambda session: {
        "surface": "visual_asset",
        "raster_generation_available": RASTER_EDIT_RUNNER is not None,
    },
    studio_state=studio_state,
    studio_media=studio_media,
)

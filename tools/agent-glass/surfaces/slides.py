"""Slide decks: lossless package edits, native companions, and a loopback stage.

OOXML is the editing authority for PowerPoint. Keynote's binary IWA format is
never rewritten here: its application edits a staged, single-file document.
Importing this module performs no application, filesystem, or model operations.
"""

from __future__ import annotations

import copy
import difflib
from datetime import datetime, timezone
import hashlib
from html import escape
import io
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sys
import tempfile
import textwrap
import threading
import time
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import zipfile

from glass_core import (
    ArtifactSnapshotUnit,
    CitationPill,
    GlassConflictError,
    GlassError,
)
from glass_desktop_app import (
    NativeTarget,
    find_mac_app,
    launch_mac_app,
    list_cg_windows,
    run_osascript,
)
from surfaces import GlassSurfaceAdapter, lint_prose_delta

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}
EMU = 12700
MAX_PACKAGE = 256 * 1024 * 1024
REL = NS["r"] + "/"
_XML_LOCK = threading.RLock()


def q(name):
    prefix, local = name.split(":")
    return "{" + NS[prefix] + "}" + local


def sub(parent, tag, **attrs):
    return ET.SubElement(parent, q(tag), {k: str(v) for k, v in attrs.items()})


def xml(data):
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise GlassError("Deck XML cannot contain entity declarations")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise GlassError(f"Invalid deck XML: {exc}") from exc


def dump(root, namespaces=()):
    # ElementTree drops unused declarations, but OOXML compatibility attributes
    # contain prefix names as values (mc:Ignorable, Choice Requires, etc.). Keep
    # those declarations even when no expanded tag currently uses the namespace.
    with _XML_LOCK:
        mappings = dict(NS)
        for prefix, uri in namespaces:
            if prefix in mappings and mappings[prefix] != uri:
                raise GlassError(
                    "Deck redefines a namespace prefix; cannot serialize losslessly"
                )
            mappings[prefix] = uri
        for prefix, uri in mappings.items():
            if not re.fullmatch(r"ns\d+", prefix):
                ET.register_namespace(prefix, uri)
        result = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        end = result.index(b">", result.index(b"\n") + 1)
        start_tag = result[:end]
        additions = []
        for prefix, uri in namespaces:
            name = "xmlns:" + prefix if prefix else "xmlns"
            pattern = rb"\s" + re.escape(name.encode()) + rb'="([^"]*)"'
            present = re.search(pattern, start_tag)
            if present and present[1].decode() != escape(uri, quote=True):
                raise GlassError("Namespace prefix changed while writing deck XML")
            if not present:
                additions.append(f' {name}="{escape(uri, quote=True)}"'.encode())
        if additions:
            # Insert before the slash of a self-closing root when applicable.
            position = end - 1 if result[end - 1 : end] == b"/" else end
            result = result[:position] + b"".join(additions) + result[position:]
        return result


def integer(value, name, minimum=1):
    if type(value) is not int or value < minimum:
        raise GlassError(f"{name} must be an integer >= {minimum}")
    return value


def number(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise GlassError(f"{name} must be a finite number")
    if not math.isfinite(value) or value < minimum:
        raise GlassError(f"{name} must be a finite number >= {minimum}")
    return float(value)


def text(value):
    if not isinstance(value, str) or any(
        ord(c) < 32 and c not in "\n\t\r" for c in value
    ):
        raise GlassError("Slide text must be a string without XML control characters")
    return value


def parse_anchor(spec):
    match = re.fullmatch(r"(?:s|slide:)([1-9]\d*)(?::(.*))?", spec or "")
    if not match:
        raise GlassError("Use s3, s3:#2, s3:shape:Title 1, s3:notes, or s3:'quote'")
    loc = {"slide": int(match[1])}
    tail = match[2]
    if tail is None:
        return loc
    if tail == "notes":
        loc["notes"] = True
    elif tail.startswith("shape:") and tail[6:].strip():
        loc["shape"] = tail[6:]
    elif re.fullmatch(r"#[1-9]\d*", tail):
        loc["shape_id"] = int(tail[1:])
    elif len(tail) > 2 and tail[0] == tail[-1] == "'" and tail[1:-1].strip():
        loc["quote"] = tail[1:-1]
    else:
        raise GlassError("Malformed slide shape selector")
    return loc


def extract_citation(label, token):
    token = token.strip().removeprefix("[").removesuffix("]")
    match = re.fullmatch(
        r"(?:Slides?\s+|s)([1-9]\d*)(?:-([1-9]\d*))?(?:(: Notes)|\s*·\s*(.+))?",
        token,
        re.I,
    )
    if not match:
        return None
    first = int(match[1])
    loc = {"slide": first, "spec": f"s{first}"}
    if match[2]:
        last = int(match[2])
        if last < first or match[3] or match[4]:
            return None
        loc["slides"] = list(range(first, last + 1)) if last - first < 10000 else []
        if not loc["slides"]:
            return None
    if match[3]:
        loc.update(notes=True, spec=f"s{first}:notes")
    if match[4]:
        loc.update(shape=match[4], spec=f"s{first}:shape:{match[4]}")
    return CitationPill(label, "slide_shape", loc)


def rel_path(part):
    directory, name = posixpath.split(part)
    return posixpath.join(directory, "_rels", name + ".rels")


def resolve_part(source, target):
    target = unquote(target)
    result = posixpath.normpath(
        target.lstrip("/")
        if target.startswith("/")
        else posixpath.join(posixpath.dirname(source), target)
    )
    if result.startswith("../") or ":" in result or "\\" in result:
        raise GlassError("Invalid package relationship target")
    return result


def image_mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class Package:
    def __init__(self, data):
        self.original = data
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                self.infos = archive.infolist()
                if (
                    len(self.infos) > 20000
                    or sum(i.file_size for i in self.infos) > MAX_PACKAGE
                ):
                    raise GlassError("Deck package exceeds safe inspection bounds")
                if len({i.filename for i in self.infos}) != len(self.infos):
                    raise GlassError("Duplicate package members")
                self.members = {i.filename: archive.read(i) for i in self.infos}
                self.comment = archive.comment
        except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
            raise GlassError(f"Cannot read deck package: {exc}") from exc
        self.original_members = dict(self.members)

    def root(self, part):
        if part not in self.members:
            raise GlassError(f"Missing deck part: {part}")
        return xml(self.members[part])

    def put(self, part, root):
        original = self.members.get(part)
        namespaces = (
            list(
                dict.fromkeys(
                    pair
                    for _, pair in ET.iterparse(
                        io.BytesIO(original), events=("start-ns",)
                    )
                )
            )
            if original
            else []
        )
        self.members[part] = dump(root, namespaces)

    def relations(self, part):
        data = self.members.get(rel_path(part))
        return xml(data) if data is not None else ET.Element(q("rel:Relationships"))

    def related(self, part, kind):
        return [
            resolve_part(part, r.attrib["Target"])
            for r in self.relations(part)
            if r.get("Type") == REL + kind and r.get("TargetMode") != "External"
        ]

    def relate(self, part, target, kind):
        root = self.relations(part)
        used = {r.get("Id") for r in root}
        n = 1
        while f"rId{n}" in used:
            n += 1
        rid = f"rId{n}"
        sub(
            root,
            "rel:Relationship",
            Id=rid,
            Type=REL + kind,
            Target=posixpath.relpath(target, posixpath.dirname(part)),
        )
        self.put(rel_path(part), root)
        return rid

    def content_type(self, part, kind):
        root = self.root("[Content_Types].xml")
        if not any(n.get("PartName") == "/" + part for n in root):
            sub(
                root,
                "ct:Override",
                PartName="/" + part,
                ContentType="application/vnd.openxmlformats-officedocument.presentationml."
                + kind
                + "+xml",
            )
            self.put("[Content_Types].xml", root)

    def bytes(self):
        if self.members == self.original_members:
            return self.original
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.comment = self.comment
            old = {i.filename: i for i in self.infos}
            for name, value in self.members.items():
                archive.writestr(old.get(name, name), value)
        return out.getvalue()


def body_text(body):
    if body is None:
        return ""
    return "\n".join(
        "".join(
            "\n" if n.tag == q("a:br") else (n.text or "") if n.tag == q("a:t") else ""
            for n in p.iter()
        )
        for p in body.findall("a:p", NS)
    )


def paragraphs(body):
    result = []
    if body is None:
        return result
    for p in body.findall("a:p", NS):
        prop = p.find("a:pPr", NS)
        runs = []
        for r in p:
            if r.tag not in (q("a:r"), q("a:fld"), q("a:br")):
                continue
            rp = r.find("a:rPr", NS)
            color = rp.find("a:solidFill/a:srgbClr", NS) if rp is not None else None
            runs.append(
                {
                    "text": "\n" if r.tag == q("a:br") else "".join(r.itertext()),
                    "bold": rp.get("b") == "1" if rp is not None else False,
                    "font_size_pt": int(rp.get("sz")) / 100
                    if rp is not None and rp.get("sz")
                    else None,
                    "color_hex": color.get("val") if color is not None else None,
                }
            )
        result.append(
            {
                "level": int(prop.get("lvl", "0")) if prop is not None else 0,
                "runs": runs,
                "text": "".join(r["text"] for r in runs),
            }
        )
    return result


def shape_nodes(tree):
    for node in tree:
        if node.tag in {q("p:sp"), q("p:pic"), q("p:graphicFrame"), q("p:grpSp")}:
            yield node
            if node.tag == q("p:grpSp"):
                yield from shape_nodes(node)


def identity(node):
    nv = next((x for x in list(node) if x.tag.split("}")[-1].startswith("nv")), None)
    prop = nv.find("p:cNvPr", NS) if nv is not None else None
    if prop is None:
        raise GlassError("Shape is missing its nonvisual identity")
    return int(prop.get("id", "0")), prop.get("name", "")


def shape_box(node):
    xfrm = node.find("p:spPr/a:xfrm", NS)
    if xfrm is None:
        xfrm = node.find("p:xfrm", NS)
    if xfrm is None:
        xfrm = node.find("p:grpSpPr/a:xfrm", NS)
    if xfrm is None:
        return None
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    return {
        "x_pt": int(off.get("x", "0")) / EMU,
        "y_pt": int(off.get("y", "0")) / EMU,
        "width_pt": int(ext.get("cx", "0")) / EMU,
        "height_pt": int(ext.get("cy", "0")) / EMU,
    }


def slide_geometry(tree):
    """Resolve group child coordinates into slide points, including rotations."""

    def multiply(a, b):
        return (
            a[0] * b[0] + a[2] * b[1],
            a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3],
            a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4],
            a[1] * b[4] + a[3] * b[5] + a[5],
        )

    def rotation(xf, box):
        angle = math.radians(int(xf.get("rot", "0")) / 60000) if xf is not None else 0
        c, v = math.cos(angle), math.sin(angle)
        fx = -1 if xf is not None and xf.get("flipH") in ("1", "true") else 1
        fy = -1 if xf is not None and xf.get("flipV") in ("1", "true") else 1
        cx, cy = box["x_pt"] + box["width_pt"] / 2, box["y_pt"] + box["height_pt"] / 2
        return (
            c * fx,
            v * fx,
            -v * fy,
            c * fy,
            cx - c * fx * cx + v * fy * cy,
            cy - v * fx * cx - c * fy * cy,
        )

    result = {}

    def walk(parent, matrix):
        for node in parent:
            if node.tag not in {
                q("p:sp"),
                q("p:pic"),
                q("p:graphicFrame"),
                q("p:grpSp"),
            }:
                continue
            box = shape_box(node)
            if not box:
                continue
            xf = next(
                (n for n in node.iter() if n.tag in (q("a:xfrm"), q("p:xfrm"))), None
            )
            transform = multiply(matrix, rotation(xf, box))
            points = [
                (
                    transform[0] * x + transform[2] * y + transform[4],
                    transform[1] * x + transform[3] * y + transform[5],
                )
                for x in (box["x_pt"], box["x_pt"] + box["width_pt"])
                for y in (box["y_pt"], box["y_pt"] + box["height_pt"])
            ]
            xs, ys = zip(*points)
            result[identity(node)[0]] = {
                "x_pt": min(xs),
                "y_pt": min(ys),
                "width_pt": max(xs) - min(xs),
                "height_pt": max(ys) - min(ys),
            }
            if node.tag == q("p:grpSp"):
                off = xf.find("a:chOff", NS) if xf is not None else None
                ext = xf.find("a:chExt", NS) if xf is not None else None
                if (
                    off is None
                    or ext is None
                    or min(int(ext.get("cx", "0")), int(ext.get("cy", "0"))) <= 0
                ):
                    raise GlassError("Group has no valid child coordinate transform")
                sx, sy = (
                    box["width_pt"] / (int(ext.get("cx")) / EMU),
                    box["height_pt"] / (int(ext.get("cy")) / EMU),
                )
                local = (
                    sx,
                    0,
                    0,
                    sy,
                    box["x_pt"] - int(off.get("x", "0")) / EMU * sx,
                    box["y_pt"] - int(off.get("y", "0")) / EMU * sy,
                )
                walk(node, multiply(transform, local))

    walk(tree, (1, 0, 0, 1, 0, 0))
    return result


class PptxDeck:
    def __init__(self, data):
        self.package = Package(data)
        self.refresh()

    def refresh(self):
        self.presentation = self.package.root("ppt/presentation.xml")
        size = self.presentation.find("p:sldSz", NS)
        if size is None:
            raise GlassError("Presentation has no slide dimensions")
        self.width = int(size.attrib["cx"]) / EMU
        self.height = int(size.attrib["cy"]) / EMU
        if min(self.width, self.height) <= 0:
            raise GlassError("Invalid slide dimensions")
        self.slide_ids = self.presentation.find("p:sldIdLst", NS)
        if self.slide_ids is None:
            raise GlassError("Presentation has no slide list")
        relationships = {
            r.get("Id"): r for r in self.package.relations("ppt/presentation.xml")
        }
        self.parts = []
        for item in self.slide_ids:
            rel = relationships.get(item.get(q("r:id")))
            if (
                rel is None
                or rel.get("TargetMode") == "External"
                or rel.get("Type") != REL + "slide"
            ):
                raise GlassError("Slide relationship is missing or external")
            self.parts.append(
                resolve_part("ppt/presentation.xml", rel.attrib["Target"])
            )
        if len(set(self.parts)) != len(self.parts):
            raise GlassError("Duplicate slide references")
        self.slides = [
            self.read_slide(i + 1, part) for i, part in enumerate(self.parts)
        ]

    def read_slide(self, index, part):
        root = self.package.root(part)
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is None:
            raise GlassError("Slide has no shape tree")
        geometry = slide_geometry(tree)
        shapes, seen = [], set()
        for node in shape_nodes(tree):
            sid, name = identity(node)
            if sid in seen:
                raise GlassError("Duplicate shape ids in slide")
            seen.add(sid)
            ph = node.find(".//p:ph", NS)
            body = node.find("p:txBody", NS)
            rows = [
                [body_text(c.find("a:txBody", NS)) for c in row.findall("a:tc", NS)]
                for row in node.findall("a:graphic/a:graphicData/a:tbl/a:tr", NS)
            ]
            box = shape_box(node)
            inherited = self.package.related(part, "slideLayout")
            for layout in list(inherited):
                inherited.extend(self.package.related(layout, "slideMaster"))
            if box is None and ph is not None:
                # Placeholder geometry belongs to its layout, then its master.
                for parent in inherited:
                    for candidate in self.package.root(parent).findall(".//p:sp", NS):
                        cph = candidate.find(".//p:ph", NS)
                        if cph is not None and cph.get("idx", "0") == ph.get(
                            "idx", "0"
                        ):
                            box = shape_box(candidate)
                            if box:
                                break
                    if box:
                        break
            fill = node.find("p:spPr/a:solidFill/a:srgbClr", NS)
            media_part = None
            blip = node.find("p:blipFill/a:blip", NS)
            if blip is not None:
                rel = next(
                    (
                        r
                        for r in self.package.relations(part)
                        if r.get("Id") == blip.get(q("r:embed"))
                        and r.get("Type") == REL + "image"
                        and r.get("TargetMode") != "External"
                    ),
                    None,
                )
                if rel is not None:
                    candidate = resolve_part(part, rel.get("Target"))
                    if image_mime(self.package.members.get(candidate, b"")):
                        media_part = candidate
            style_nodes = [body] if body is not None else []
            for parent in inherited:
                parent_root = self.package.root(parent)
                if ph is not None:
                    style_nodes.extend(
                        candidate.find("p:txBody", NS)
                        for candidate in parent_root.findall(".//p:sp", NS)
                        if (cph := candidate.find(".//p:ph", NS)) is not None
                        and cph.get("idx", "0") == ph.get("idx", "0")
                    )
                style_kind = (
                    "titleStyle"
                    if ph is not None and ph.get("type") in ("title", "ctrTitle")
                    else "bodyStyle"
                    if ph is not None
                    else "otherStyle"
                )
                style_nodes.append(parent_root.find("p:txStyles/p:" + style_kind, NS))
            style_nodes.append(self.presentation.find("p:defaultTextStyle", NS))
            font_sizes = [
                int(n.get("sz")) / 100
                for root in style_nodes
                if root is not None
                for n in root.iter()
                if n.get("sz")
            ]
            shapes.append(
                {
                    "shape_id": sid,
                    "name": name,
                    "kind": node.tag.split("}")[-1],
                    "placeholder": ph.get("type", "body") if ph is not None else None,
                    "box": geometry.get(sid, box),
                    "local_box": box,
                    "media_part": media_part,
                    "fit_font_size_pt": max(font_sizes) if font_sizes else None,
                    "text": body_text(body),
                    "paragraphs": paragraphs(body),
                    "rows": rows,
                    "cols": max(map(len, rows), default=0),
                    "fill_hex": fill.get("val") if fill is not None else None,
                }
            )
        notes_parts = self.package.related(part, "notesSlide")
        notes = []
        for note in notes_parts:
            for node in self.package.root(note).findall(".//p:sp", NS):
                ph = node.find(".//p:ph", NS)
                if ph is not None and ph.get("type") == "body":
                    notes.append(body_text(node.find("p:txBody", NS)))
        title = next(
            (s["text"] for s in shapes if s["placeholder"] in ("title", "ctrTitle")), ""
        )
        if not title:
            title = next((s["text"] for s in shapes if s["text"]), "")
        bg = root.find("p:cSld/p:bg/p:bgPr/a:solidFill/a:srgbClr", NS)
        return {
            "slide": index,
            "part": part,
            "title": title,
            "shapes": shapes,
            "notes": "\n".join(notes),
            "skipped": root.get("show") == "0",
            "background_hex": bg.get("val") if bg is not None else "FFFFFF",
        }

    def slide(self, value):
        index = integer(value, "slide")
        if index > len(self.slides):
            raise GlassError("Slide is outside the deck")
        return self.slides[index - 1]

    def select_shape(self, slide, op):
        selectors = [
            k for k in ("shape_id", "shape_name", "quote") if op.get(k) is not None
        ]
        if len(selectors) != 1:
            raise GlassError("Specify exactly one shape_id, shape_name, or quote")
        key = selectors[0]
        if key == "quote" and not text(op[key]).strip():
            raise GlassError("Shape quote cannot be empty")
        matches = [
            s
            for s in slide["shapes"]
            if (
                s["shape_id"] == op[key]
                if key == "shape_id"
                else s["name"] == op[key]
                if key == "shape_name"
                else op[key] in s["text"]
            )
        ]
        if len(matches) != 1:
            raise GlassError("Shape selector must match exactly one shape")
        root = self.package.root(slide["part"])
        tree = root.find("p:cSld/p:spTree", NS)
        node = next(
            n for n in shape_nodes(tree) if identity(n)[0] == matches[0]["shape_id"]
        )
        return root, node, matches[0]

    def prose(self):
        return "\n".join(
            [
                value
                for s in self.slides
                for value in [
                    *(
                        v
                        for shape in s["shapes"]
                        for v in [
                            shape["text"],
                            *(cell for row in shape["rows"] for cell in row),
                        ]
                    ),
                    s["notes"],
                ]
            ]
        )

    def mutate(self, op):
        if not isinstance(op, dict):
            raise GlassError("Slide edit must be an object")
        kind = op.get("op")
        if kind == "add_slide":
            self.add_slide(op)
        elif kind in ("delete_slides", "reorder_slides"):
            values = op.get("slides" if kind == "delete_slides" else "order")
            if (
                not isinstance(values, list)
                or not values
                or any(type(v) is not int for v in values)
                or len(set(values)) != len(values)
            ):
                raise GlassError("Slide list must contain unique integers")
            if kind == "reorder_slides" and set(values) != set(
                range(1, len(self.parts) + 1)
            ):
                raise GlassError("Slide order must be a permutation of 1..N")
            for value in values:
                self.slide(value)
            children = list(self.slide_ids)
            if kind == "delete_slides":
                if len(values) == len(children):
                    raise GlassError("Cannot delete every slide")
                removed = {children[v - 1].get(q("r:id")) for v in values}
                for child in children:
                    if child.get(q("r:id")) in removed:
                        self.slide_ids.remove(child)
                # Custom shows must not retain deleted slide references.
                for parent in self.presentation.iter():
                    for child in list(parent):
                        if child.tag == q("p:sld") and child.get(q("r:id")) in removed:
                            parent.remove(child)
            else:
                self.slide_ids[:] = [children[v - 1] for v in values]
            self.package.put("ppt/presentation.xml", self.presentation)
        else:
            slide = self.slide(op.get("slide"))
            if kind == "replace_shape_text":
                root, node, model = self.select_shape(slide, op)
                body = node.find("p:txBody", NS)
                if body is None:
                    raise GlassError("Selected shape has no editable text body")
                check_fit(
                    text(op.get("text")),
                    model["local_box"],
                    body,
                    inherited_size=model["fit_font_size_pt"],
                )
                replace_text(body, op["text"])
                self.package.put(slide["part"], root)
            elif kind == "set_table_cell":
                root, node, model = self.select_shape(slide, op)
                row, col = integer(op.get("row"), "row"), integer(op.get("col"), "col")
                table = node.find("a:graphic/a:graphicData/a:tbl", NS)
                if table is None:
                    raise GlassError("Selected shape is not a table")
                rows = table.findall("a:tr", NS)
                if row > len(rows) or col > len(rows[row - 1].findall("a:tc", NS)):
                    raise GlassError(
                        "Table cell is outside the grid (row/col are 1-based)"
                    )
                cell = rows[row - 1].findall("a:tc", NS)[col - 1]
                body = cell.find("a:txBody", NS)
                widths = table.findall("a:tblGrid/a:gridCol", NS)
                box = {
                    "width_pt": int(widths[col - 1].get("w")) / EMU,
                    "height_pt": int(rows[row - 1].get("h")) / EMU,
                }
                check_fit(
                    text(op.get("text")),
                    box,
                    body,
                    inherited_size=model["fit_font_size_pt"],
                )
                replace_text(body, op["text"])
                self.package.put(slide["part"], root)
            elif kind == "set_speaker_notes":
                self.set_notes(slide, text(op.get("text")))
            elif kind == "set_skipped":
                if type(op.get("skipped")) is not bool:
                    raise GlassError("skipped must be boolean")
                root = self.package.root(slide["part"])
                root.set("show", "0" if op["skipped"] else "1")
                self.package.put(slide["part"], root)
            elif kind == "redesign_slide":
                self.redesign(slide["part"], op)
            else:
                raise GlassError(f"Unsupported slide operation: {kind}")
        self.refresh()

    def set_notes(self, slide, value):
        parts = self.package.related(slide["part"], "notesSlide")
        if parts:
            part = parts[0]
            root = self.package.root(part)
        else:
            n = 1
            while f"ppt/notesSlides/notesSlide{n}.xml" in self.package.members:
                n += 1
            part = f"ppt/notesSlides/notesSlide{n}.xml"
            root = ET.Element(q("p:notes"))
            empty_tree(sub(root, "p:cSld"))
            clr = sub(root, "p:clrMapOvr")
            sub(clr, "a:masterClrMapping")
            self.package.relate(slide["part"], part, "notesSlide")
            self.package.relate(part, slide["part"], "slide")
            masters = self.package.related("ppt/presentation.xml", "notesMaster")
            if masters:
                self.package.relate(part, masters[0], "notesMaster")
            self.package.content_type(part, "notesSlide")
        tree = root.find("p:cSld/p:spTree", NS)
        bodies = [
            n
            for n in tree.findall("p:sp", NS)
            if (ph := n.find(".//p:ph", NS)) is not None and ph.get("type") == "body"
        ]
        if len(bodies) > 1:
            raise GlassError("Ambiguous speaker notes body")
        if bodies:
            replace_text(bodies[0].find("p:txBody", NS), value)
        else:
            sid = (
                max(
                    (int(n.get("id", "0")) for n in tree.findall(".//p:cNvPr", NS)),
                    default=1,
                )
                + 1
            )
            node = new_shape(
                tree,
                sid,
                {
                    "role": "Notes",
                    "text": value,
                    "x_pt": 0,
                    "y_pt": 0,
                    "width_pt": 500,
                    "height_pt": 700,
                },
                notes=True,
            )
            sub(node.find("p:nvSpPr/p:nvPr", NS), "p:ph", type="body", idx="1")
        self.package.put(part, root)

    def add_slide(self, op):
        at = integer(op.get("at", len(self.parts) + 1), "at")
        if at > len(self.parts) + 1:
            raise GlassError("New slide position is outside the deck")
        n = 1
        while f"ppt/slides/slide{n}.xml" in self.package.members:
            n += 1
        part = f"ppt/slides/slide{n}.xml"
        root = ET.Element(q("p:sld"))
        empty_tree(sub(root, "p:cSld"))
        sub(sub(root, "p:clrMapOvr"), "a:masterClrMapping")
        self.package.put(part, root)
        layouts = (
            self.package.related(self.parts[0], "slideLayout") if self.parts else []
        )
        if not layouts:
            raise GlassError("A new slide requires an existing slide layout")
        self.package.relate(part, layouts[0], "slideLayout")
        rid = self.package.relate("ppt/presentation.xml", part, "slide")
        child = ET.Element(
            q("p:sldId"),
            {
                "id": str(max([255, *(int(n.get("id")) for n in self.slide_ids)]) + 1),
                q("r:id"): rid,
            },
        )
        self.slide_ids.insert(at - 1, child)
        self.package.put("ppt/presentation.xml", self.presentation)
        self.package.content_type(part, "slide")
        boxes = op.get("layout_boxes")
        if boxes is None:
            bullets = op.get("bullets", [])
            if not isinstance(bullets, list) or any(
                not isinstance(b, str) for b in bullets
            ):
                raise GlassError("bullets must be a list of strings")
            boxes = [
                {
                    "role": "title",
                    "x_pt": 36,
                    "y_pt": 24,
                    "width_pt": self.width - 72,
                    "height_pt": 70,
                    "text": text(op.get("title", "")),
                    "font_size_pt": 28,
                    "bold": True,
                },
                {
                    "role": "body",
                    "x_pt": 36,
                    "y_pt": 108,
                    "width_pt": self.width - 72,
                    "height_pt": self.height - 144,
                    "text": "\n".join("• " + b for b in bullets),
                    "font_size_pt": 20,
                },
            ]
        self.redesign(part, {"elements": boxes, "background_hex": "FFFFFF"})

    def redesign(self, part, op):
        background = color(op.get("background_hex", "FFFFFF"))
        elements = op.get("elements")
        if not isinstance(elements, list) or not elements or len(elements) > 500:
            raise GlassError("Redesign requires 1..500 positioned elements")
        boxes = []
        for element in elements:
            if not isinstance(element, dict):
                raise GlassError("Slide elements must be objects")
            box = {
                k: number(element.get(k), k, 1 if k in ("width_pt", "height_pt") else 0)
                for k in ("x_pt", "y_pt", "width_pt", "height_pt")
            }
            if (
                box["x_pt"] + box["width_pt"] > self.width
                or box["y_pt"] + box["height_pt"] > self.height
            ):
                raise GlassError("Element extends outside slide bounds")
            value = text(element.get("text", ""))
            if (
                value
                and contrast(
                    color(element.get("text_hex", "172B4D")),
                    color(element.get("fill_hex", background)),
                )
                < 3.0
            ):
                raise GlassError("Text contrast must be at least 3.0")
            if value:
                for other in boxes:
                    if max(box["x_pt"], other["x_pt"]) < min(
                        box["x_pt"] + box["width_pt"], other["x_pt"] + other["width_pt"]
                    ) and max(box["y_pt"], other["y_pt"]) < min(
                        box["y_pt"] + box["height_pt"],
                        other["y_pt"] + other["height_pt"],
                    ):
                        raise GlassError("Text element bounds overlap")
                boxes.append(box)
        root = self.package.root(part)
        cs = root.find("p:cSld", NS)
        for child in list(cs):
            if child.tag in (q("p:bg"), q("p:spTree")):
                cs.remove(child)
        bg = ET.Element(q("p:bg"))
        sub(sub(sub(bg, "p:bgPr"), "a:solidFill"), "a:srgbClr", val=background)
        cs.insert(0, bg)
        tree = empty_tree(cs)
        cs.remove(tree)
        cs.insert(1, tree)
        for i, element in enumerate(elements, 2):
            new_shape(tree, i, element)
        # Old animation targets refer to removed shapes and must not survive.
        for child in list(root):
            if child.tag == q("p:timing"):
                root.remove(child)
        self.package.put(part, root)


def color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        raise GlassError("Colors must be six-digit hex RGB")
    return value.lstrip("#").upper()


def contrast(a, b):
    def luminance(value):
        channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        channels = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return sum(c * w for c, w in zip(channels, (0.2126, 0.7152, 0.0722)))

    lo, hi = sorted((luminance(a), luminance(b)))
    return (hi + 0.05) / (lo + 0.05)


def check_fit(value, box, body, *, inherited_size=None):
    """Conservative character capacity, not a claim of font-rendered measurement."""
    if not box or body is None:
        raise GlassError("Cannot verify text fit without shape geometry and text body")
    sizes = [int(n.get("sz")) / 100 for n in body.iter() if n.get("sz")]
    if inherited_size is not None:
        sizes.append(number(inherited_size, "font size", 1))
    if not sizes:
        raise GlassError(
            "Cannot verify text fit without a resolved font size; redesign with an explicit size"
        )
    font = max(sizes)
    props = body.find("a:bodyPr", NS)

    def inset(name, default):
        return (
            int(props.get(name, default)) / EMU
            if props is not None
            else int(default) / EMU
        )

    width = box["width_pt"] - inset("lIns", 91440) - inset("rIns", 91440)
    height = box["height_pt"] - inset("tIns", 45720) - inset("bIns", 45720)
    chars = int(width / max(font * 0.65, 1))
    lines = sum(
        max(1, math.ceil(len(line.replace("**", "")) / max(chars, 1)))
        for line in value.split("\n")
    )
    if chars < 1 or lines * font * 1.25 > height:
        raise GlassError(
            "Replacement exceeds conservative text-fit capacity; shorten text or redesign the shape"
        )


def replace_text(body, value):
    if body is None:
        raise GlassError("Missing text body")
    value = text(value)
    old = body.findall("a:p", NS)
    for p in old:
        body.remove(p)
    for i, line in enumerate(value.split("\n")):
        template = old[min(i, len(old) - 1)] if old else None
        p = sub(body, "a:p")
        if template is not None and template.find("a:pPr", NS) is not None:
            p.append(copy.deepcopy(template.find("a:pPr", NS)))
        old_runs = template.findall("a:r", NS) if template is not None else []
        old_value = "".join(r.findtext("a:t", "", NS) for r in old_runs)
        styles = []
        for r in old_runs:
            styles.extend([r.find("a:rPr", NS)] * len(r.findtext("a:t", "", NS)))
        default = next(
            (r.find("a:rPr", NS) for r in old_runs if r.find("a:rPr", NS) is not None),
            None,
        )
        segments = [
            (v[2:-2], True) if v.startswith("**") and v.endswith("**") else (v, False)
            for v in re.split(r"(\*\*.*?\*\*)", line)
            if v
        ]
        plain = "".join(v for v, _ in segments)
        mapped = [default] * len(plain)
        # Keep styling on unchanged character spans. Insertions inherit the
        # preceding run, so a word change cannot flatten unrelated rich runs.
        for opcode, a, b, c, d in difflib.SequenceMatcher(
            None, old_value, plain, autojunk=False
        ).get_opcodes():
            if opcode == "equal":
                mapped[c:d] = styles[a:b]
            else:
                inherited = styles[min(a, len(styles) - 1)] if styles else default
                mapped[c:d] = [inherited] * (d - c)
        offset = 0
        for segment, bold in segments:
            if not segment:
                continue
            end = offset + len(segment)
            start = offset
            while start < end:
                stop = start + 1
                while stop < end and mapped[stop] is mapped[start]:
                    stop += 1
                run = sub(p, "a:r")
                rp = (
                    copy.deepcopy(mapped[start])
                    if mapped[start] is not None
                    else ET.Element(q("a:rPr"))
                )
                if bold:
                    rp.set("b", "1")
                run.append(rp)
                sub(run, "a:t").text = plain[start:stop]
                start = stop
            offset = end
        if template is not None and template.find("a:endParaRPr", NS) is not None:
            p.append(copy.deepcopy(template.find("a:endParaRPr", NS)))


def empty_tree(parent):
    tree = sub(parent, "p:spTree")
    nv = sub(tree, "p:nvGrpSpPr")
    sub(nv, "p:cNvPr", id=1, name="")
    sub(nv, "p:cNvGrpSpPr")
    sub(nv, "p:nvPr")
    sub(tree, "p:grpSpPr")
    return tree


def new_shape(tree, sid, element, *, notes=False):
    shape = sub(tree, "p:sp")
    role = text(element.get("role", "Text"))
    nv = sub(shape, "p:nvSpPr")
    sub(nv, "p:cNvPr", id=sid, name=role)
    sub(nv, "p:cNvSpPr", txBox="1")
    nvp = sub(nv, "p:nvPr")
    if role in ("title", "body") and not notes:
        sub(nvp, "p:ph", type=role, idx=0 if role == "title" else 1)
    sp = sub(shape, "p:spPr")
    xf = sub(sp, "a:xfrm")
    sub(
        xf,
        "a:off",
        x=round(number(element.get("x_pt"), "x_pt") * EMU),
        y=round(number(element.get("y_pt"), "y_pt") * EMU),
    )
    sub(
        xf,
        "a:ext",
        cx=round(number(element.get("width_pt"), "width_pt", 1) * EMU),
        cy=round(number(element.get("height_pt"), "height_pt", 1) * EMU),
    )
    sub(
        sub(sp, "a:prstGeom", prst="roundRect" if role == "card" else "rect"), "a:avLst"
    )
    if element.get("fill_hex"):
        sub(sub(sp, "a:solidFill"), "a:srgbClr", val=color(element["fill_hex"]))
    else:
        sub(sp, "a:noFill")
    line = sub(sp, "a:ln")
    if element.get("border_hex"):
        sub(sub(line, "a:solidFill"), "a:srgbClr", val=color(element["border_hex"]))
    else:
        sub(line, "a:noFill")
    body = sub(shape, "p:txBody")
    sub(body, "a:bodyPr", wrap="square")
    sub(body, "a:lstStyle")
    paragraph = sub(body, "a:p")
    align = element.get("align", "left")
    if align not in ("left", "center", "right"):
        raise GlassError("Alignment must be left, center, or right")
    sub(paragraph, "a:pPr", algn={"left": "l", "center": "ctr", "right": "r"}[align])
    rp = sub(
        sub(paragraph, "a:r"),
        "a:rPr",
        sz=round(number(element.get("font_size_pt", 18), "font_size_pt", 1) * 100),
        b="1" if element.get("bold") else "0",
    )
    sub(
        sub(rp, "a:solidFill"),
        "a:srgbClr",
        val=color(element.get("text_hex", "172B4D")),
    )
    value = text(element.get("text", ""))
    if not notes:
        check_fit(value, shape_box(shape), body)
    replace_text(body, value)
    return shape


# A static JXA program travels through the shared AppleScript runner. Document
# paths and all user text remain argv data, never executable source interpolation.
def jxa_script(source):
    escaped = source.replace("\\", "\\\\").replace('"', '\\"')
    return (
        'on run argv\nset end of argv to ((POSIX file (item 1 of argv)) as text)\nreturn run script "'
        + escaped
        + '" in "JavaScript" with parameters argv\nend run'
    )


KEYNOTE_PROGRAM = r"""
ObjC.import('Foundation');
function run(argv) {
 const app=Application('com.apple.iWork.Keynote');
 const path=argv[0], action=argv[1], payload=JSON.parse(argv[2]||'{}');
 function filePath(d){return ObjC.unwrap($.NSURL.URLWithString(String(d.file())).path);}
 function find(){const docs=app.documents();return docs.find(d=>filePath(d)===path);}
 let doc=find();
 if(action==='probe')return JSON.stringify({open:!!doc});
 let opened=false;
 if(!doc){if(!['inspect','mutate','open'].includes(action))throw Error('Target document is not open');app.open(Path(path));doc=find();opened=true;}
 if(!doc)throw Error('Cannot resolve exact Keynote document');
 function shape(item,id,name,placeholder){
   const pos=item.position();
   return {shape_id:id,name:name,placeholder:placeholder,kind:'sp',text:String(item.objectText()),
    box:{x_pt:pos[0],y_pt:pos[1],width_pt:item.width(),height_pt:item.height()},font_size_pt:item.objectText.size(),paragraphs:[],rows:[],cols:0};
 }
 function inspect(){return {width:doc.width(),height:doc.height(),slides:doc.slides().map((s,i)=>{
   const shapes=[];
   if(s.titleShowing())shapes.push(shape(s.defaultTitleItem,1,'Title','title'));
   if(s.bodyShowing())shapes.push(shape(s.defaultBodyItem,2,'Body','body'));
   s.textItems().forEach((v,j)=>shapes.push(shape(v,j+3,'Text '+(j+1),null)));
   return {slide:i+1,title:shapes.filter(v=>v.placeholder==='title').map(v=>v.text).join(''),
    shapes:shapes,notes:String(s.presenterNotes()),skipped:s.skipped(),background_hex:'FFFFFF'};
 })};}
 if(action==='inspect'){
   if(doc.modified())throw Error('Save unsaved Keynote changes before inspecting the deck');
   try {return JSON.stringify(inspect());} finally {if(opened)app.close(doc,{saving:'no'});}
 }
 if(action==='mutate'){
   try {
    payload.edits.forEach(op=>{
     if(!Number.isInteger(op.slide)||op.slide<1||op.slide>doc.slides.length)throw Error('Invalid slide');
     const s=doc.slides[op.slide-1];
     if(op.op==='set_speaker_notes')s.presenterNotes=op.text;
     else if(op.op==='set_skipped')s.skipped=op.skipped;
     else if(op.op==='replace_shape_text'){
      const id=op.shape_id;
      if(id===1)s.defaultTitleItem.objectText=op.text;
      else if(id===2)s.defaultBodyItem.objectText=op.text;
      else s.textItems[id-3].objectText=op.text;
     } else throw Error('Unsupported Keynote operation');
    });
    app.save(doc);
    return JSON.stringify(inspect());
   } finally {if(opened)app.close(doc,{saving:'no'});}
 }
 if(action==='flush'){app.save(doc);return JSON.stringify({saved:true});}
 if(action==='selection'){
   const s=doc.currentSlide();const result={slide:s.slideNumber()};
   const selected=doc.selection();
   if(selected.length===1){
    const candidates=[];
    if(s.titleShowing())candidates.push({id:1,item:s.defaultTitleItem});
    if(s.bodyShowing())candidates.push({id:2,item:s.defaultBodyItem});
    s.textItems().forEach((v,i)=>candidates.push({id:i+3,item:v}));
    function signature(v){try{return JSON.stringify([v.position(),v.width(),v.height(),String(v.objectText())]);}catch(e){return null;}}
    // iWork items expose no stable ID in the scripting dictionary. Resolve
    // only a unique supported text item; ambiguous selections stay slide-wide.
    const signatureOfSelection=signature(selected[0]);
    const matches=signatureOfSelection===null?[]:candidates.filter(v=>signature(v.item)===signatureOfSelection);
    if(matches.length===1)result.shape_id=matches[0].id;
   }
   return JSON.stringify(result);
 }
 if(action==='navigate'){doc.currentSlide=doc.slides[payload.slide-1];return JSON.stringify({selected:true});}
 if(action==='reload'){
   const slide=doc.currentSlide().slideNumber();
   const window=app.windows().find(w=>w.document.id()===doc.id());
   if(!window)throw Error('No exact Keynote window');
   const bounds=window.bounds();app.close(doc,{saving:'no'});app.open(Path(path));doc=find();
   doc.currentSlide=doc.slides[Math.min(slide,doc.slides.length)-1];
   const newWindow=app.windows().find(w=>w.document.id()===doc.id());newWindow.bounds=bounds;
 }
 return JSON.stringify({open:true,name:doc.name()});
}
"""

POWERPOINT_PROGRAM = r"""
ObjC.import('Foundation');
function run(argv){
 const app=Application('com.microsoft.Powerpoint'),path=argv[0],action=argv[1],payload=JSON.parse(argv[2]||'{}');
 function find(){return app.presentations().find(p=>[path,argv[3]].includes(String(p.fullName())));}
 let doc=find();
 if(action==='probe')return JSON.stringify({open:!!doc});
 if(!doc)throw Error('Exact PowerPoint presentation is not open');
 let win=doc.documentWindows[0];
 if(action==='flush'){const changed=!doc.saved();if(changed)app.save(doc);return JSON.stringify({saved:changed});}
 if(action==='selection'){
   const sel=win.selection();const result={slide:win.view.slide.slideIndex()};
   if(String(sel.selectionType()).match(/shapes|text/i)){
     const selected=sel.shapeRange.shapes();if(selected.length===1)result.shape=selected[0].name();
   }
   return JSON.stringify(result);
 }
 if(action==='navigate'){app.goToSlide(win.view,{number:payload.slide});return JSON.stringify({selected:true});}
 if(action==='reload'){
   const slide=win.view.slide.slideIndex(),bounds=win.bounds();
   app.close(doc,{saving:'no'});app.open(Path(path));doc=find();
   if(!doc)throw Error('PowerPoint failed to reopen exact presentation');
   win=doc.documentWindows[0];win.bounds=bounds;
   app.goToSlide(win.view,{number:Math.min(slide,doc.slides.length)});
 }
 return JSON.stringify({open:true,name:doc.name()});
}
"""


class KeynoteDeck:
    def __init__(self, path, *, runner=None, app_finder=None):
        self.path = Path(path)
        self.runner = runner
        self.offline = False
        self.preview = None
        self.metadata = []
        finder = app_finder or (lambda: find_mac_app("Keynote"))
        if runner is not None or (sys.platform == "darwin" and finder()):
            self.runner = runner or run_osascript
            model = self.call("inspect")
            self.width = number(model.get("width"), "width", 1)
            self.height = number(model.get("height"), "height", 1)
            self.slides = model.get("slides")
            if not isinstance(self.slides, list) or not self.slides:
                raise GlassError("Keynote returned no slide records")
        else:
            self.offline = True
            self.width, self.height, self.slides = 720, 405, []
            if self.path.is_dir():

                def read(name):
                    p = self.path / name
                    if (
                        p.is_symlink()
                        or not p.resolve().is_relative_to(self.path.resolve())
                        or not p.is_file()
                        or p.stat().st_size > MAX_PACKAGE
                    ):
                        return None
                    return p.read_bytes()
            else:
                package = Package(self.path.read_bytes())
                read = package.members.get
            for name in (
                "preview.jpg",
                "QuickLook/Thumbnail.jpg",
                "QuickLook/Preview.pdf",
            ):
                data = read(name)
                if data:
                    self.preview = (
                        data,
                        "application/pdf" if name.endswith("pdf") else "image/jpeg",
                    )
                    break
            data = read("Index/Document.iwa")
            if data:
                # IWA frames can be compressed. These are explicitly partial
                # metadata fragments, never fabricated slide records or counts.
                self.metadata = [
                    m.decode("utf-8", errors="replace")
                    for m in re.findall(rb"[ -~]{8,}", data)
                ][:200]
            if self.preview is None and not self.metadata:
                raise GlassError(
                    "Offline Keynote inspection needs a readable preview or metadata; open with Keynote"
                )

    def call(self, action, payload=None, *, path=None):
        try:
            result = json.loads(
                self.runner(
                    jxa_script(KEYNOTE_PROGRAM),
                    [str(path or self.path), action, json.dumps(payload or {})],
                )
            )
        except (ValueError, TypeError) as exc:
            raise GlassError("Invalid Keynote AppleEvent response") from exc
        if not isinstance(result, dict):
            raise GlassError("Keynote response must be an object")
        return result

    def prose(self):
        return "\n".join(
            [
                v
                for s in self.slides
                for v in [*(p["text"] for p in s["shapes"]), s["notes"]]
            ]
        )


def load_deck(session):
    if session.path.suffix.lower() == ".pptx":
        return PptxDeck(session.path.read_bytes())
    return KeynoteDeck(
        session.path,
        runner=session.option("slides_appleevent_runner"),
        app_finder=session.option("slides_app_finder"),
    )


def build_context(session, anchor, question="", **kwargs):
    deck = load_deck(session)
    loc = anchor.locator
    selected = loc.get("slides", [loc["slide"]] if loc.get("slide") else [])
    if selected and any(
        type(n) is not int or not 1 <= n <= len(deck.slides) for n in selected
    ):
        raise GlassError("Slide selector is outside the deck")
    outline = [
        {
            "slide": s["slide"],
            "title": s["title"],
            "word_count": len(
                " ".join(
                    [p["text"] for p in s["shapes"]]
                    + [c for p in s["shapes"] for row in p["rows"] for c in row]
                ).split()
            ),
            "shape_count": len(s["shapes"]),
            "has_notes": bool(s["notes"]),
        }
        for s in deck.slides
    ]
    if not selected:
        terms = set(re.findall(r"\w+", question.lower()))
        ranked = sorted(
            deck.slides,
            key=lambda s: (
                -len(
                    terms
                    & set(
                        (
                            s["title"]
                            + " "
                            + s["notes"]
                            + " "
                            + " ".join(p["text"] for p in s["shapes"])
                        )
                        .lower()
                        .split()
                    )
                ),
                s["slide"],
            ),
        )
        selected = (
            [s["slide"] for s in ranked[:12]]
            if terms and not kwargs.get("lossless")
            else list(range(1, len(deck.slides) + 1))
        )
    details = [s for s in deck.slides if s["slide"] in selected]
    if loc.get("shape_id") or loc.get("shape") or loc.get("quote"):
        matches = [
            p
            for s in details
            for p in s["shapes"]
            if (
                p["shape_id"] == loc["shape_id"]
                if loc.get("shape_id")
                else p["name"] == loc["shape"]
                if loc.get("shape")
                else loc["quote"] in p["text"]
            )
        ]
        if len(matches) != 1:
            raise GlassError("Selected shape must match exactly once")
    result = {
        "slide_count": None if getattr(deck, "offline", False) else len(deck.slides),
        "dimensions_pt": {"width": deck.width, "height": deck.height},
        "outline": outline,
        "slides": details,
        "selection": loc,
        "mechanics_guidance": "Put shape geometry, table structure, fit estimates, and slide-to-slide metric comparisons in mechanics. Keep answer short and plain. Cite [Slide N], [Slide N: Notes], or [Slide N · Shape name]. Text fit is a conservative capacity estimate, not native font rendering.",
    }
    if session.path.is_file():
        content = (
            deck.package.original
            if isinstance(deck, PptxDeck)
            else session.path.read_bytes()
        )
        result["artifact_sha256"] = hashlib.sha256(content).hexdigest()
    if getattr(deck, "offline", False):
        result.update(
            offline=True,
            metadata_fragments=deck.metadata,
            preview_available=deck.preview is not None,
            limitation="Partial package metadata only. Full slide content and IWA writes require Keynote.",
        )
    return result, []


def snapshot_unit(session, before, after):
    a, b = session.journal.store_blob(before), session.journal.store_blob(after)
    return ArtifactSnapshotUnit(
        str(session.path),
        a,
        b,
        str(session.journal.blob_dir / a),
        str(session.journal.blob_dir / b),
    )


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    if session.path.is_dir():
        raise GlassError(
            "Directory-package Keynote edits are read-only. Save in Keynote as a single-file package before editing with Glass."
        )
    before = session.path.read_bytes()
    if hashlib.sha256(before).hexdigest() != context.get("artifact_sha256"):
        raise GlassConflictError("Deck changed while the edit was planned")
    deck = load_deck(session)
    prose = deck.prose()
    if isinstance(deck, PptxDeck):
        for operation in plan["edits"]:
            deck.mutate(operation)
        after = deck.package.bytes()
        verified = PptxDeck(after)
    else:
        if deck.offline:
            raise GlassError(
                "Offline binary IWA writes are unsupported; Keynote is required"
            )
        edits = copy.deepcopy(plan["edits"])
        for op in edits:
            if op.get("op") not in (
                "replace_shape_text",
                "set_speaker_notes",
                "set_skipped",
            ):
                raise GlassError(
                    "Keynote supports shape text, presenter notes, and skipped state; use .pptx for structural redesign"
                )
            index = integer(op.get("slide"), "slide")
            if index > len(deck.slides):
                raise GlassError("Slide is outside the Keynote deck")
            if op["op"] == "set_skipped":
                if type(op.get("skipped")) is not bool:
                    raise GlassError("skipped must be boolean")
            else:
                text(op.get("text"))
            if op["op"] == "replace_shape_text":
                selectors = [
                    k
                    for k in ("shape_id", "shape_name", "quote")
                    if op.get(k) is not None
                ]
                if len(selectors) != 1:
                    raise GlassError("Specify exactly one Keynote shape selector")
                shapes = [
                    s
                    for s in deck.slides[index - 1]["shapes"]
                    if (
                        s["shape_id"] == op["shape_id"]
                        if selectors[0] == "shape_id"
                        else s["name"] == op["shape_name"]
                        if selectors[0] == "shape_name"
                        else bool(op["quote"]) and op["quote"] in s["text"]
                    )
                ]
                if len(shapes) != 1:
                    raise GlassError("Keynote shape selector must match exactly once")
                op["shape_id"] = shapes[0]["shape_id"]
                if "**" in op["text"]:
                    raise GlassError(
                        "Keynote rich-run edits require native styling; use plain text or .pptx"
                    )
                check_fit(
                    op["text"],
                    shapes[0]["box"],
                    ET.Element(q("p:txBody")),
                    inherited_size=shapes[0].get("font_size_pt"),
                )
        session.target.sidecar_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="glass-keynote-", dir=session.target.sidecar_path.parent
        ) as directory:
            candidate = Path(directory) / session.path.name
            candidate.write_bytes(before)
            deck.call("mutate", {"edits": edits}, path=candidate)
            if not candidate.is_file():
                raise GlassError(
                    "Keynote changed the staged file into a directory package; original is unchanged"
                )
            after = candidate.read_bytes()
            verified = KeynoteDeck(candidate, runner=deck.runner)
            verified_fields = set()
            for op in reversed(edits):
                key = (op["slide"], op["op"], op.get("shape_id"))
                if key in verified_fields:
                    continue
                verified_fields.add(key)
                slide = verified.slides[op["slide"] - 1]
                if op["op"] == "replace_shape_text":
                    actual = next(
                        (
                            p["text"]
                            for p in slide["shapes"]
                            if p["shape_id"] == op["shape_id"]
                        ),
                        None,
                    )
                    expected = op["text"]
                elif op["op"] == "set_speaker_notes":
                    actual, expected = slide["notes"], op["text"]
                else:
                    actual, expected = slide["skipped"], op["skipped"]
                if actual != expected:
                    raise GlassError(
                        "Keynote staged edit failed read-back verification"
                    )
    lint = lint_prose_delta(
        prose, verified.prose(), register="auto", filename="slides.md"
    )
    if not lint["ok"]:
        raise GlassError(
            "Slide prose gate rejected newly introduced tells: "
            + ", ".join(sorted({r["rule"] for r in lint["regressions"]}))
        )
    if after == before:
        raise GlassError("Slide edit made no changes")
    return {
        "units": [snapshot_unit(session, before, after)],
        "verifications": {
            "ok": True,
            "slide_count": len(verified.slides),
            "prose_gate": True,
            "format": "pptx" if isinstance(deck, PptxDeck) else "key",
            "fit_method": "conservative character capacity",
        },
    }


def merge_slide_part(current, base, desired):
    """Merge distinct shapes on one slide, refusing edits to the same shape."""
    if any(value is None for value in (current, base, desired)):
        raise GlassConflictError("Slide creation/deletion overlaps later edits")
    roots = [xml(value) for value in (current, base, desired)]
    if any(root.tag not in (q("p:sld"), q("p:notes")) for root in roots):
        raise GlassConflictError("Structural package edits overlap")
    trees = [root.find("p:cSld/p:spTree", NS) for root in roots]
    if any(tree is None for tree in trees):
        raise GlassConflictError("Slide structure cannot be merged")
    maps = []
    orders = []
    positions = []
    for tree in trees:
        nodes = [
            n
            for n in tree
            if n.tag in (q("p:sp"), q("p:pic"), q("p:graphicFrame"), q("p:grpSp"))
        ]
        maps.append({identity(n)[0]: n for n in nodes})
        orders.append([identity(n)[0] for n in nodes])
        positions.append(list(tree).index(nodes[0]) if nodes else len(tree))
        for node in nodes:
            tree.remove(node)
    # Reordering/removal/addition changes z-order and layout ownership. Refuse
    # it here; the snapshot path still supports exact chronological Undo.
    if not (orders[0] == orders[1] == orders[2]):
        raise GlassConflictError("Slide shape structure overlaps later edits")

    def serialized(node):
        return ET.tostring(node)

    skeletons = [serialized(root) for root in roots]
    if skeletons[2] != skeletons[1]:
        if skeletons[0] != skeletons[1]:
            raise GlassConflictError("Slide background or metadata edits overlap")
        result, tree, position = roots[2], trees[2], positions[2]
    else:
        result, tree, position = roots[0], trees[0], positions[0]
    for sid in orders[0]:
        now, prior, later = (m[sid] for m in maps)
        if serialized(later) != serialized(prior):
            if serialized(now) != serialized(prior):
                raise GlassConflictError(f"Later edits overlap shape {sid}")
            tree.insert(position, later)
        else:
            tree.insert(position, now)
        position += 1
    return result


def undo(session, tx_id=None):
    """Rebase non-overlapping package-member deltas through the existing journal.

    The latest undo restores exact bytes. Selective undo refuses overlapping
    shapes, preserving later edits instead of treating a binary deck as text.
    Rebased later snapshots retain their own inverse and checkpoint semantics.
    """
    journal = session.journal
    active = [t for t in journal.list_transactions() if t["status"] == "active"]
    if not active:
        raise GlassError("No active transaction to undo")
    tx_id = tx_id or active[-1]["tx_id"]
    if tx_id == active[-1]["tx_id"] or session.path.suffix.lower() != ".pptx":
        return {"transaction": journal.undo(tx_id)}
    with journal.locked() as data:
        active = [t for t in data.get("transactions", []) if t["status"] == "active"]
        selected = next((t for t in active if t["tx_id"] == tx_id), None)
        if selected is None:
            raise GlassError("Unknown active transaction")
        if any(
            len(t["units"]) != 1 or t["units"][0]["kind"] != "binary_artifact"
            for t in active
        ):
            raise GlassConflictError("Selective slide undo requires deck snapshots")
        later = active[active.index(selected) + 1 :]
        unit = selected["units"][0]
        old = Package(journal._blob(unit["before_sha256"], unit["before_blob_path"]))
        current = session.path.read_bytes()
        if (
            hashlib.sha256(current).hexdigest()
            != active[-1]["units"][0]["after_sha256"]
        ):
            raise GlassConflictError("Deck changed outside the journal")
        candidate = old.original
        for tx in later:
            u = tx["units"][0]
            a = Package(journal._blob(u["before_sha256"], u["before_blob_path"]))
            b = Package(journal._blob(u["after_sha256"], u["after_blob_path"]))
            delta = {
                k
                for k in a.members.keys() | b.members.keys()
                if a.members.get(k) != b.members.get(k)
            }
            rebuilt = Package(candidate)
            for key in delta:
                if rebuilt.members.get(key) != a.members.get(key):
                    try:
                        merged = merge_slide_part(
                            rebuilt.members.get(key),
                            a.members.get(key),
                            b.members.get(key),
                        )
                    except GlassConflictError as exc:
                        raise GlassConflictError(str(exc), [tx["tx_id"]]) from exc
                    rebuilt.put(key, merged)
                    continue
                if key in b.members:
                    rebuilt.members[key] = b.members[key]
                else:
                    rebuilt.members.pop(key, None)
            after = rebuilt.bytes()
            for prefix, value in (("before", candidate), ("after", after)):
                digest = journal.store_blob(value)
                u[prefix + "_sha256"] = digest
                u[prefix + "_blob_path"] = str(journal.blob_dir / digest)
            candidate = after
        PptxDeck(candidate)
        selected["status"] = "undone"
        selected["undone_at"] = datetime.now(timezone.utc).isoformat()
        data["current_baseline"] = None
        with tempfile.TemporaryDirectory(
            prefix="glass-slide-undo-", dir=journal.path.parent
        ) as directory:
            staged = Path(directory) / "deck.pptx"
            staged.write_bytes(candidate)
            journal._publish({str(session.path): staged}, data, {session.path: current})
        return {"transaction": copy.deepcopy(selected)}


class _SlidesDesktopAdapter:
    target_hint = "Whole deck · Click a slide or shape to target"
    quick_start = [
        ["Target", "Select a slide or text box in the deck."],
        ["Ask", "Ask about the story, evidence, or speaker notes."],
        ["Edit live", "Change text or redesign a slide. Undo in History."],
    ]
    citation_error = "Use a slide reference such as [Slide 3]"
    refresh_failed_error = "Deck refresh failed; reopen Glass before further edits"

    def __init__(
        self,
        *,
        app_finder=None,
        osascript_runner=None,
        window_lister=None,
        app_launcher=None,
        open_timeout=60,
    ):
        self.app_finder = app_finder or (lambda: find_mac_app(self.app_name))
        self.run = osascript_runner or run_osascript
        self.windows = window_lister or list_cg_windows
        self.launch_app = app_launcher or launch_mac_app
        self.open_timeout = open_timeout

    def is_available(self):
        return sys.platform == "darwin" and bool(self.app_finder())

    def call(self, path, action, payload=None):
        try:
            result = json.loads(
                self.run(
                    jxa_script(self.program),
                    [str(Path(path).resolve()), action, json.dumps(payload or {})],
                )
            )
        except (ValueError, TypeError) as exc:
            raise GlassError("Invalid slide companion AppleEvent response") from exc
        if not isinstance(result, dict):
            raise GlassError("Invalid slide companion response")
        return result

    def target(self, path, description, previous=None):
        titles = {path.name, path.stem, description.get("name")}
        windows = [
            w
            for w in self.windows()
            if w.get("owner_name") in self.owner_names and w.get("title") in titles
        ]
        if previous:
            known = [w for w in windows if w.get("window_id") == previous.window_id]
            if known:
                windows = known
        if len(windows) != 1:
            raise GlassError(
                "Cannot uniquely identify the deck window; close duplicate-named windows"
            )
        return NativeTarget(
            **{
                k: windows[0][k]
                for k in (
                    "window_id",
                    "pid",
                    "owner_name",
                    "title",
                    "bounds",
                    "screen_bounds",
                )
                if k in windows[0]
            }
        )

    def open_and_target(self, path, *, sheet=None):
        if not self.is_available():
            raise GlassError(f"Native slide companion requires {self.app_name}.app")
        path = Path(path).resolve()
        if not self.call(path, "probe").get("open"):
            self.launch_app(Path(self.app_finder()), path)
            deadline = time.monotonic() + self.open_timeout
            while not self.call(path, "probe").get("open"):
                if time.monotonic() >= deadline:
                    raise GlassError("Timed out opening the exact slide deck")
                time.sleep(0.1)
        return self.target(path, self.call(path, "open"))

    def flush_unsaved_changes(self, target, path):
        result = self.call(path, "flush")
        if type(result.get("saved")) is not bool:
            raise GlassError("Slide companion did not acknowledge save")
        return result["saved"]

    def read_selection(self, target, path):
        result = self.call(path, "selection")
        slide = integer(result.get("slide"), "selected slide")
        loc = {"slide": slide}
        label = f"Slide {slide}"
        if result.get("shape_id"):
            loc["shape_id"] = integer(result["shape_id"], "shape_id")
            label += f" · Shape {loc['shape_id']}"
        elif result.get("shape"):
            loc["shape"] = text(result["shape"])
            label += " · " + loc["shape"]
        return {"label": label, "locator": loc}

    def selection_anchor(self, session, locator, selected):
        loc = locator or (selected or {}).get("locator", {})
        if not loc.get("slide"):
            return session.anchor()
        spec = f"s{integer(loc['slide'], 'slide')}"
        if loc.get("shape_id"):
            spec += f":#{integer(loc['shape_id'], 'shape_id')}"
        elif loc.get("shape"):
            spec += ":shape:" + loc["shape"]
        return session.anchor(spec)

    def whole_anchor(self, session, **kwargs):
        return session.anchor()

    def navigate_citation(self, target, path, citation):
        pill = extract_citation(citation, citation)
        if pill is None:
            return False
        return (
            self.call(path, "navigate", {"slide": pill.locator["slide"]}).get(
                "selected"
            )
            is True
        )

    def reload_from_disk(self, target, path):
        return self.target(Path(path).resolve(), self.call(path, "reload"), target)


class PowerPointDesktopAdapter(_SlidesDesktopAdapter):
    app_name = "Microsoft PowerPoint"
    bundle_id = "com.microsoft.Powerpoint"
    owner_names = {"Microsoft PowerPoint", "PowerPoint"}
    program = POWERPOINT_PROGRAM


class KeynoteDesktopAdapter(_SlidesDesktopAdapter):
    app_name = "Keynote"
    bundle_id = "com.apple.iWork.Keynote"
    owner_names = {"Keynote"}
    program = KEYNOTE_PROGRAM


def desktop_adapter_factory(session, args):
    if (
        os.environ.get(
            "AGENT_DO_GLASS_SLIDES_BACKEND",
            os.environ.get("AGENT_DO_GLASS_BACKEND", "auto"),
        )
        == "web"
    ):
        return None
    choice = os.environ.get("AGENT_DO_GLASS_SLIDES_APP", "auto").lower()
    if choice not in ("auto", "keynote", "powerpoint"):
        raise GlassError("Slides app must be auto, keynote, or powerpoint")
    if session.path.suffix.lower() == ".key" or choice == "keynote":
        adapter = KeynoteDesktopAdapter()
        return adapter if adapter.is_available() else None
    for cls in (PowerPointDesktopAdapter, KeynoteDesktopAdapter):
        adapter = cls()
        if adapter.is_available():
            return adapter
    return None


def svg_slide(slide, width, height, *, thumbnail=False):
    n = slide["slide"]
    attrs = f'data-glass-select="s{n}" data-glass-label="Slide {n}"'
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:g} {height:g}" role="img" aria-label="{escape(slide["title"], quote=True)}" {attrs} data-glass-marquee style="display:block;width:100%;background:#{color(slide.get("background_hex", "FFFFFF"))}">'
    ]
    for shape in slide["shapes"]:
        box = shape["box"]
        if not box or shape["kind"] == "grpSp":
            continue
        x, y, w, h = (box[k] for k in ("x_pt", "y_pt", "width_pt", "height_pt"))
        if min(w, h) <= 0:
            continue
        spec = f"s{n}:#{shape['shape_id']}"
        label = escape(f"Slide {n} · {shape['name']}", quote=True)
        attrs = (
            ""
            if thumbnail
            else f'data-glass-select="{spec}" data-glass-label="{label}" data-shape-name="{escape(shape["name"], quote=True)}" tabindex="0" role="button"'
        )
        out.append(
            f'<g {attrs}><rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="#{color(shape["fill_hex"])}"/>'
            if shape.get("fill_hex")
            else f'<g {attrs}><rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="transparent"/>'
        )
        rows = shape["rows"]
        if rows:
            rh, cw = h / len(rows), w / max(map(len, rows))
            for ri, row in enumerate(rows):
                for ci, cell in enumerate(row):
                    out.append(
                        f'<rect x="{x + ci * cw:g}" y="{y + ri * rh:g}" width="{cw:g}" height="{rh:g}" fill="none" stroke="#8795A6"/>'
                    )
                    out.append(
                        f'<text x="{x + ci * cw + 5:g}" y="{y + ri * rh + 16:g}" font-size="12" fill="#172B4D">{escape(cell)}</text>'
                    )
        else:
            runs = [r for p in shape["paragraphs"] for r in p["runs"]]
            font = next((r["font_size_pt"] for r in runs if r.get("font_size_pt")), 18)
            ink = color(
                next((r["color_hex"] for r in runs if r.get("color_hex")), "172B4D")
            )
            lines = [
                wrapped
                for line in shape["text"].split("\n")
                for wrapped in (
                    textwrap.wrap(line, max(1, int((w - 14) / (font * 0.65)))) or [""]
                )
            ]
            for i, line in enumerate(lines):
                if (i + 1) * font * 1.25 > h:
                    break
                out.append(
                    f'<text x="{x + 7:g}" y="{y + font + 4 + i * font * 1.25:g}" font-family="Arial,sans-serif" font-size="{font:g}" fill="#{ink}">{escape(line)}</text>'
                )
            if shape["kind"] == "pic":
                if shape.get("media_part"):
                    out.append(
                        f'<image x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" preserveAspectRatio="none" href="/api/media?slide={n}&amp;shape={shape["shape_id"]}"/>'
                    )
                else:
                    out.append(
                        f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="#E4EAF1"/><text x="{x + 7:g}" y="{y + 18:g}" font-size="12">{escape(shape["name"])} (preview unavailable)</text>'
                    )
        out.append("</g>")
    out.append("</svg>")
    return "".join(out)


STUDIO_SCRIPT = """
if(!window.glassSlidesBound){
 window.glassSlidesBound=true;
 const show=(n)=>{document.querySelectorAll('[data-slide-page]').forEach(e=>e.hidden=e.dataset.slidePage!==String(n));};
 document.addEventListener('click',e=>{const t=e.target.closest('[data-slide-thumb]');if(t)show(t.dataset.slideThumb);});
 document.addEventListener('keydown',e=>{if((e.key==='Enter'||e.key===' ')&&e.target.matches('[data-glass-select]')){e.preventDefault();e.target.dispatchEvent(new MouseEvent('click',{bubbles:true}));}});
 window.addEventListener('glass:navigate-citation',e=>{
  const loc=e.detail.locator||{};if(!loc.slide)return;
  const page=[...document.querySelectorAll('[data-slide-page]')].find(p=>p.dataset.slidePage===String(loc.slide));
  if(!page)return;show(loc.slide);
  const elements=[...page.querySelectorAll('[data-glass-select]')];
  const element=loc.shape ? elements.find(v=>v.dataset.shapeName===loc.shape) : elements.find(v=>v.dataset.glassSelect===(loc.spec||'s'+loc.slide));
  if(element){e.preventDefault();GlassStudio.setSelection(element.dataset.glassSelect,e.detail.label||element.dataset.glassLabel,loc);element.scrollIntoView({block:'nearest'});}
 });
}
"""


def studio_state(session):
    deck = load_deck(session)
    if getattr(deck, "offline", False):
        preview = (
            '<img alt="Keynote package preview" style="max-width:100%" src="/api/media">'
            if deck.preview and deck.preview[1] == "image/jpeg"
            else '<a href="/api/media">Open package preview</a>'
            if deck.preview
            else ""
        )
        return {
            "title": session.path.name,
            "subtitle": "Keynote preview",
            "health": "Read-only preview",
            "view_html": preview
            + "<p>Open with Keynote for slide text and editing.</p><pre>"
            + escape("\n".join(deck.metadata))
            + "</pre>",
        }
    rail, pages = [], []
    for s in deck.slides:
        n = s["slide"]
        rail.append(
            f'<button type="button" data-slide-thumb="{n}" data-glass-select="s{n}" data-glass-label="Slide {n}" style="display:block;width:100%;padding:6px;margin-bottom:12px;text-align:left">{svg_slide(s, deck.width, deck.height, thumbnail=True)}<span>{n}. {escape(s["title"][:60])}</span></button>'
        )
        pages.append(
            f'<section data-slide-page="{n}" {"hidden" if n != 1 else ""}>{svg_slide(s, deck.width, deck.height)}<div tabindex="0" role="button" data-glass-select="s{n}:notes" data-glass-label="Slide {n}: Notes" style="padding:18px 0;white-space:pre-wrap"><strong>Speaker notes</strong><p>{escape(s["notes"]) or "No speaker notes."}</p></div></section>'
        )
    return {
        "title": session.path.name,
        "subtitle": f"{len(deck.slides)} slides",
        "health": "Ready",
        "view_html": '<div style="display:grid;grid-template-columns:minmax(110px,18%) minmax(0,1fr);gap:24px;align-items:start"><nav aria-label="Slides">'
        + "".join(rail)
        + '</nav><main style="min-width:0">'
        + "".join(pages)
        + "</main></div>",
        "script": STUDIO_SCRIPT,
    }


def studio_media(session, query):
    if session.path.suffix.lower() == ".pptx":
        deck = PptxDeck(session.path.read_bytes())
        try:
            slide = deck.slide(int(query.get("slide", "0")))
            shape = next(
                (
                    p
                    for p in slide["shapes"]
                    if p["shape_id"] == int(query.get("shape", "0"))
                ),
                None,
            )
        except (ValueError, TypeError):
            raise GlassError("Invalid slide media selector") from None
        if shape is None or not shape.get("media_part"):
            return None
        data = deck.package.members[shape["media_part"]]
        return data, image_mime(data), {}
    deck = KeynoteDeck(session.path, app_finder=lambda: None)
    return (*deck.preview, {}) if deck.preview else None


_ELEMENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["role", "x_pt", "y_pt", "width_pt", "height_pt", "text"],
    "properties": {
        **{
            k: {"type": "number"}
            for k in ("x_pt", "y_pt", "width_pt", "height_pt", "font_size_pt")
        },
        **{
            k: {"type": "string"}
            for k in ("role", "text", "fill_hex", "border_hex", "text_hex", "align")
        },
        "bold": {"type": "boolean"},
    },
}
EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op"],
    "properties": {
        "op": {
            "type": "string",
            "enum": [
                "replace_shape_text",
                "set_table_cell",
                "set_speaker_notes",
                "add_slide",
                "delete_slides",
                "reorder_slides",
                "redesign_slide",
                "set_skipped",
            ],
        },
        **{
            k: {"type": ["integer", "null"]}
            for k in ("slide", "shape_id", "row", "col", "at")
        },
        **{
            k: {"type": ["string", "null"]}
            for k in ("shape_name", "quote", "text", "title", "background_hex")
        },
        "skipped": {"type": ["boolean", "null"]},
        "bullets": {"type": ["array", "null"], "items": {"type": "string"}},
        **{
            k: {"type": ["array", "null"], "items": {"type": "integer"}}
            for k in ("slides", "order")
        },
        **{
            k: {"type": ["array", "null"], "items": _ELEMENT_SCHEMA}
            for k in ("elements", "layout_boxes")
        },
    },
}

SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="slides",
    anchor_kind="slide_shape",
    suffixes=(".pptx", ".key"),
    requires_local_file=True,
    allows_package_dir=True,
    whole_label="Whole deck",
    target_hint=_SlidesDesktopAdapter.target_hint,
    quick_start=_SlidesDesktopAdapter.quick_start,
    subject_singular="selected slide",
    subject_plural="slides",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    edit_schemas={"slides": EDIT_SCHEMA},
    default_schema_key="slides",
    grammar="Slides and table row/col indices are 1-based. Select exactly one shape by shape_id, shape_name, or quote. Text accepts newlines and **bold** in PPTX. Redesign coordinates are points; text boxes must fit, not overlap, and have contrast >=3.0. Keynote edits support plain shape text, speaker notes and skipped state only. Package-directory Keynote targets are read-only.",
    build_context=build_context,
    apply_edits=apply_edits,
    undo=undo,
    desktop_adapter_factory=desktop_adapter_factory,
    studio_state=studio_state,
    studio_media=studio_media,
)

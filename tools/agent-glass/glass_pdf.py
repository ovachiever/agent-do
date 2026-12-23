"""PDFKit adapter and two-gear PDF editing engine.

No model calls or GUI launches occur on import or in headless operations. Reflow
uses the existing agent-browse headless print path; Markdown uses system pandoc.
Mutations return Core's text_file/binary_artifact descriptors, never a second
journal. Cover-and-redraw is editorial replacement, not security redaction.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import hashlib
import importlib.util
from functools import lru_cache
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile
from typing import Any, Callable, Sequence
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urljoin, urlsplit

from glass_core import _atomic_bytes, _repo_for, glass_home

TOOL = Path(__file__).resolve().parent
REPO = TOOL.parents[1]


class PdfError(RuntimeError):
    """An unmet prerequisite or failed verification; no success is implied."""


_PDF_SPACE = b"\x00\t\n\x0c\r "
_PDF_DELIMITERS = b"()<>[]{}/%"


@dataclass
class _PdfValue:
    kind: str
    start: int
    end: int
    value: Any


class _PdfSyntax:
    """ISO 32000-1 lexical spans, retaining all bytes outside rewritten integers.

    Stream payloads are consumed separately by their declared Length, never
    tokenized. This intentionally accepts standalone classic-xref pdfunite
    output, not arbitrary incremental, encrypted or object-stream PDFs.
    """

    def __init__(self, data: bytes, pos: int = 0):
        self.data, self.pos = data, pos
        self.refs: list[tuple[_PdfValue, _PdfValue, tuple[int, int]]] = []

    def token(self) -> _PdfValue:
        data, n = self.data, len(self.data)
        p = self.pos
        while p < n:
            if data[p] in _PDF_SPACE:
                p += 1
            elif data[p] == ord("%"):
                while p < n and data[p] not in b"\r\n":
                    p += 1
            else:
                break
        start = p
        kind = "word"
        if p == n:
            kind = "eof"
        elif data[p] == ord("("):
            kind, depth = "string", 1
            p += 1
            while p < n and depth:
                c = data[p]
                p += 1
                if c == ord("\\"):
                    # Escaped delimiters and line continuations are opaque.
                    if p < n:
                        p += 1
                elif c == ord("("):
                    depth += 1
                elif c == ord(")"):
                    depth -= 1
            if depth:
                raise PdfError("Unterminated PDF literal string")
        elif data[p : p + 2] in (b"<<", b">>"):
            kind, p = "delimiter", p + 2
        elif data[p] == ord("<"):
            kind, p = "string", p + 1
            while p < n and data[p] != ord(">"):
                if data[p] not in _PDF_SPACE + b"0123456789abcdefABCDEF":
                    raise PdfError("Invalid PDF hex string")
                p += 1
            if p == n:
                raise PdfError("Unterminated PDF hex string")
            p += 1
        elif data[p] == ord("/"):
            kind, p = "name", p + 1
            while p < n and data[p] not in _PDF_SPACE + _PDF_DELIMITERS:
                p += 1
        elif data[p] in _PDF_DELIMITERS:
            kind, p = "delimiter", p + 1
        else:
            while p < n and data[p] not in _PDF_SPACE + _PDF_DELIMITERS:
                p += 1
        raw = data[start:p]
        value: Any = raw
        if kind == "name":
            decoded = bytearray()
            i = 1
            while i < len(raw):
                if raw[i] == ord("#"):
                    digits = raw[i + 1 : i + 3]
                    if len(digits) != 2 or any(
                        c not in b"0123456789abcdefABCDEF" for c in digits
                    ):
                        raise PdfError("Invalid PDF name escape")
                    decoded.append(int(digits, 16))
                    i += 3
                else:
                    decoded.append(raw[i])
                    i += 1
            value = bytes(decoded)
        elif kind == "word":
            number = raw[1:] if raw[:1] in (b"+", b"-") else raw
            if number and number.isdigit():
                kind, value = "int", int(raw)
            elif number.count(b".") == 1 and number.replace(b".", b"").isdigit():
                kind = "real"
        self.pos = p
        return _PdfValue(kind, start, p, value)

    def expect(self, value: bytes) -> _PdfValue:
        token = self.token()
        if token.kind != "word" or token.value != value:
            raise PdfError(f"Expected PDF keyword {value!r}")
        return token

    def integer(self) -> int:
        token = self.token()
        if token.kind != "int" or token.value < 0:
            raise PdfError("Expected nonnegative PDF integer")
        return token.value

    def value(self, depth: int = 0) -> _PdfValue:
        if depth > 128:
            raise PdfError("PDF container nesting exceeds compaction limit")
        token = self.token()
        if token.kind == "int" and token.value >= 0:
            saved = self.pos
            gen = self.token()
            if gen.kind == "int" and gen.value >= 0:
                marker = self.token()
                if marker.kind == "word" and marker.value == b"R":
                    key = (token.value, gen.value)
                    self.refs.append((token, gen, key))
                    return _PdfValue("ref", token.start, marker.end, key)
            self.pos = saved
        if token.kind == "delimiter" and token.value in (b"<<", b"["):
            dictionary = token.value == b"<<"
            closing = b">>" if dictionary else b"]"
            entries: dict[bytes, _PdfValue] = {}
            while True:
                saved = self.pos
                child = self.token()
                if child.kind == "delimiter" and child.value == closing:
                    return _PdfValue(
                        "dict" if dictionary else "array",
                        token.start,
                        child.end,
                        entries if dictionary else None,
                    )
                if dictionary:
                    if child.kind != "name" or child.value in entries:
                        raise PdfError("Invalid or duplicate PDF dictionary key")
                    entries[child.value] = self.value(depth + 1)
                else:
                    self.pos = saved
                    self.value(depth + 1)
        if token.kind in {"int", "real", "name", "string"} or (
            token.kind == "word" and token.value in (b"true", b"false", b"null")
        ):
            return token
        raise PdfError("Invalid PDF object value")


def compact_pdfunite_output(data: bytes) -> bytes:
    """Densify a standalone pdfunite xref and share byte-identical value leaves.

    Parse and validate the complete input before emitting anything. All live
    objects come from xref offsets; neither object boundaries nor references
    are inferred by searching strings or compressed stream bytes.
    """
    if (
        not data.startswith(b"%PDF-1.")
        or len(data) < 9
        or data[7] not in b"01234567"
        or data[8:9] not in (b"\r", b"\n")
    ):
        raise PdfError("Expected PDF 1.x header from pdfunite")
    end = data.rstrip(_PDF_SPACE)
    if not end.endswith(b"%%EOF"):
        raise PdfError("Missing PDF EOF marker")
    tail = data.rfind(b"startxref", 0, len(end) - 5)
    if tail < 0:
        raise PdfError("Missing PDF startxref")
    syntax = _PdfSyntax(data, tail)
    syntax.expect(b"startxref")
    xref = syntax.integer()
    if data[syntax.pos :].strip(_PDF_SPACE) != b"%%EOF" or xref >= tail:
        raise PdfError("Invalid PDF startxref offset or suffix")
    syntax = _PdfSyntax(data, xref)
    if syntax.expect(b"xref").start != xref:
        raise PdfError("PDF xref offset does not address xref")
    live: dict[tuple[int, int], int] = {}
    seen: set[int] = set()
    while True:
        saved = syntax.pos
        token = syntax.token()
        if token.kind == "word" and token.value == b"trailer":
            break
        syntax.pos = saved
        first, count = syntax.integer(), syntax.integer()
        if count > (tail - syntax.pos) // 5:
            raise PdfError("Truncated PDF xref subsection")
        for number in range(first, first + count):
            offset, generation = syntax.integer(), syntax.integer()
            state = syntax.token()
            if (
                number in seen
                or generation > 65535
                or (state.kind != "word" or state.value not in (b"n", b"f"))
            ):
                raise PdfError("Invalid or overlapping PDF xref entries")
            seen.add(number)
            if state.value == b"n":
                if number == 0 or not 0 < offset < xref:
                    raise PdfError("Invalid live PDF object offset")
                live[(number, generation)] = offset
    trailer = syntax.value()
    if trailer.kind != "dict" or not live:
        raise PdfError("Missing PDF trailer dictionary or live objects")
    if any(key in trailer.value for key in (b"Prev", b"XRefStm", b"Encrypt")):
        raise PdfError("Compaction requires standalone unencrypted classic xref")
    size = trailer.value.get(b"Size")
    # pdfunite can report the live count here even with sparse object numbers.
    # The authoritative subsection ranges, not this stale Size, own the input.
    if size is None or size.kind != "int" or size.value < 1:
        raise PdfError("Invalid PDF trailer Size")
    syntax.expect(b"startxref")
    if syntax.integer() != xref or data[syntax.pos :].strip(_PDF_SPACE) != b"%%EOF":
        raise PdfError("Invalid PDF trailer suffix")
    trailer_refs = syntax.refs
    ordered = sorted(live, key=live.__getitem__)
    offsets = [live[key] for key in ordered] + [xref]
    if len(set(offsets)) != len(offsets):
        raise PdfError("PDF objects share an xref offset")
    header = data[: offsets[0]]
    if _PdfSyntax(header).token().kind != "eof":
        raise PdfError("Unexpected bytes before first PDF object")
    slices = {key: data[offsets[i] : offsets[i + 1]] for i, key in enumerate(ordered)}

    def object_start(key: tuple[int, int]) -> _PdfSyntax:
        if key not in slices:
            raise PdfError(f"Missing PDF indirect object {key}")
        scan = _PdfSyntax(slices[key])
        if scan.data[0] not in b"0123456789":
            raise PdfError("PDF object offset does not address its header")
        if (scan.integer(), scan.integer()) != key:
            raise PdfError("PDF object header disagrees with xref")
        scan.expect(b"obj")
        return scan

    def stream_length(value: _PdfValue | None) -> int:
        if value is not None and value.kind == "ref":
            scan = object_start(value.value)
            length = scan.integer()
            scan.expect(b"endobj")
            if scan.token().kind != "eof":
                raise PdfError("Invalid indirect PDF stream Length")
            return length
        if value is None or value.kind != "int" or value.value < 0:
            raise PdfError("Invalid PDF stream Length")
        return value.value

    # Store validated token spans once, then use the complete map for emission.
    objects = []
    remap: dict[tuple[int, int], int] = {}
    leaves: dict[bytes, list[tuple[bytes, int]]] = {}
    for key in ordered:
        scan = object_start(key)
        body_start = scan.pos
        value = scan.value()
        token = scan.token()
        if token.kind == "word" and token.value == b"stream":
            if value.kind != "dict":
                raise PdfError("PDF stream has no dictionary")
            p = scan.pos
            if scan.data[p : p + 2] == b"\r\n":
                p += 2
            elif scan.data[p : p + 1] == b"\n":
                p += 1
            else:
                raise PdfError("PDF stream requires an EOL")
            p += stream_length(value.value.get(b"Length"))
            if scan.data[p : p + 2] == b"\r\n":
                p += 2
            elif scan.data[p : p + 1] in (b"\r", b"\n"):
                p += 1
            scan.pos = p
            if p >= len(scan.data) or scan.expect(b"endstream").start != p:
                raise PdfError("PDF stream Length does not align with endstream")
            token = scan.token()
        if token.kind != "word" or token.value != b"endobj":
            raise PdfError("PDF object does not end with endobj")
        if scan.token().kind != "eof":
            raise PdfError("Unexpected bytes after PDF endobj")
        body_end = token.start
        body = scan.data[body_start:body_end].strip(_PDF_SPACE)
        digest = hashlib.sha256(body).digest() if not scan.refs else None
        if digest is not None:
            duplicate = next(
                (number for other, number in leaves.get(digest, []) if other == body),
                None,
            )
            if duplicate is not None:
                remap[key] = duplicate
                continue
        number = len(objects) + 1
        remap[key] = number
        objects.append((scan.data, body_start, body_end, scan.refs))
        if digest is not None:
            leaves.setdefault(digest, []).append((body, number))

    def rewrite(source, start, stop, refs, changes=()):
        edits = list(changes)
        for obj, gen, key in refs:
            if key not in remap:
                raise PdfError(f"Dangling PDF indirect reference {key}")
            edits.extend(
                (
                    (obj.start, obj.end, str(remap[key]).encode()),
                    (gen.start, gen.end, b"0"),
                )
            )
        chunks = []
        for left, right, replacement in sorted(edits):
            chunks.extend((source[start:left], replacement))
            start = right
        chunks.append(source[start:stop])
        return b"".join(chunks)

    output = bytearray(header)
    new_offsets = []
    for number, (source, start, stop, refs) in enumerate(objects, 1):
        new_offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(rewrite(source, start, stop, refs).strip(_PDF_SPACE))
        output.extend(b"\nendobj\n")
    new_xref = len(output)
    if new_xref > 9_999_999_999:
        raise PdfError("PDF exceeds classic xref offset range")
    count = len(objects) + 1
    output.extend(f"xref\n0 {count}\n0000000000 65535 f \n".encode())
    for offset in new_offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(b"trailer\n")
    output.extend(
        rewrite(
            data,
            trailer.start,
            trailer.end,
            trailer_refs,
            [(size.start, size.end, str(count).encode())],
        )
    )
    output.extend(f"\nstartxref\n{new_xref}\n%%EOF\n".encode())
    return bytes(output)


def _run(args: list[str], *, timeout: float = 300, input: str | None = None) -> str:
    try:
        result = subprocess.run(
            args,
            input=input,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        try:
            output = json.loads(getattr(exc, "stdout", "") or "{}")
            if isinstance(output, dict) and output.get("error"):
                detail = output["error"]
        except (ValueError, TypeError):
            pass
        raise PdfError(f"{args[0]} failed: {detail}") from exc


def ensure_pdf_glass_binary() -> Path:
    source = (TOOL / "pdf_glass.swift").resolve()
    # Swift #filePath anchors sibling assets to this exact checkout.
    digest = hashlib.sha256(
        str(source).encode("utf-8") + b"\0" + source.read_bytes()
    ).hexdigest()[:12]
    cache = Path.home() / ".agent-do/cache/glass"
    cache.mkdir(parents=True, exist_ok=True)
    binary = cache / f"pdf-glass-{digest}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    fd, name = tempfile.mkstemp(prefix=".pdf-glass-", dir=cache)
    os.close(fd)
    temporary = Path(name)
    try:
        if sys.stderr.isatty():
            print("Compiling native Glass companion...", file=sys.stderr, flush=True)
        _run(["xcrun", "swiftc", "-O", str(source), "-o", str(temporary)], timeout=240)
        temporary.chmod(0o755)
        temporary.replace(binary)
    finally:
        temporary.unlink(missing_ok=True)
    return binary


def _native(*args: str) -> dict[str, Any]:
    try:
        value = json.loads(_run([str(ensure_pdf_glass_binary()), *map(str, args)]))
    except json.JSONDecodeError as exc:
        raise PdfError("Native adapter returned invalid JSON") from exc
    if value.get("ok") is False:
        raise PdfError(value.get("error", "Native operation failed"))
    return value


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[\w$%]+", value.casefold())) - {
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
    }


def _normal(value: str) -> str:
    return " ".join(
        re.findall(
            r"[\w$%.,]+", html.unescape(re.sub(r"<[^>]*>", " ", value)).casefold()
        )
    )


def _union_rect(lines: Sequence[dict[str, Any]]) -> dict[str, float]:
    left = min(float(r["x"]) for r in lines)
    top = min(float(r["y"]) for r in lines)
    return dict(
        x=left,
        y=top,
        width=max(float(r["x"]) + float(r["width"]) for r in lines) - left,
        height=max(float(r["y"]) + float(r["height"]) for r in lines) - top,
    )


def _intersects(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["width"]
        and b["x"] < a["x"] + a["width"]
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


def _prefix_kind(text: str) -> str:
    token = text.split(maxsplit=1)[0] if text.strip() else ""
    if token in {"•", "-", "–", "*", "◦", "▪"}:
        return "bullet"
    if re.fullmatch(
        r"(?:\d{1,3}[.)]|0\d{1,2}|\([a-zA-Z0-9]{1,3}\)|[a-zA-Z][.)])", token
    ):
        return "step"
    return ""


@dataclass
class PdfBlock:
    block_id: str
    page: int
    column_id: str
    text: str
    styled_text: str
    rect_pt: dict[str, float]
    erase_rect_pt: dict[str, float]
    layout_rect_pt: dict[str, float]
    first_line_indent_pt: float
    hanging_indent_pt: float
    line_step_pt: float
    column_free_bottom_pt: float
    style: dict[str, Any]
    lines: list[dict[str, Any]] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k != "lines"}


def _layout_blocks(page: "PdfPage") -> list[PdfBlock]:
    """Recursive whitespace cuts, then paragraph segmentation within each leaf.

    Full-width whitespace bands separate layouts before gutter cuts, so a
    metadata strip cannot constrain the body columns below it. Paragraph gaps
    inside an already isolated column never split its flow track.
    """
    lines = [r for r in page.lines if str(r.get("text", "")).strip()]
    if not lines:
        return []
    line_height = median(float(r.get("font_size") or r["height"]) for r in lines)
    leaves = []

    def gaps(rows, axis, extent):
        intervals = sorted(
            (float(r[axis]), float(r[axis]) + float(r[extent])) for r in rows
        )
        end = intervals[0][1]
        result = []
        for start, stop in intervals[1:]:
            if start > end:
                result.append((start - end, end, start))
            end = max(end, stop)
        return result

    def column_starts(rows):
        return [min(float(r["x"]) for r in rows)] + [
            hi
            for gap, _, hi in gaps(rows, "x", "width")
            if gap >= max(10, line_height * 0.8)
        ]

    def cut(rows, right, bottom, column=False):
        vertical = []
        for gap in gaps(rows, "x", "width"):
            if gap[0] < max(10, line_height * 0.8):
                continue
            left = [r for r in rows if float(r["x"]) < gap[2]]
            rest = [r for r in rows if float(r["x"]) >= gap[2]]
            a, b = _union_rect(left), _union_rect(rest)
            if a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]:
                vertical.append(gap)
        horizontal = []
        if not column:
            for gap in gaps(rows, "y", "height"):
                if gap[0] < max(18, line_height * 1.6):
                    continue
                above = [r for r in rows if float(r["y"]) < gap[2]]
                below = [r for r in rows if float(r["y"]) >= gap[2]]
                a, b = column_starts(above), column_starts(below)
                # A shared paragraph gap is not a new band when both sides
                # continue the same column tracks. Metadata/header/footer
                # transitions change those tracks and must cut first.
                if (
                    not vertical
                    or len(a) != len(b)
                    or any(abs(x - y) > line_height for x, y in zip(a, b))
                ):
                    horizontal.append(gap)
        if horizontal:
            _, _, hi = max(horizontal)
            cut([r for r in rows if float(r["y"]) < hi], right, hi - 4)
            cut([r for r in rows if float(r["y"]) >= hi], right, bottom)
            return
        if vertical:
            _, _, hi = max(vertical)
            cut([r for r in rows if float(r["x"]) < hi], hi - 6, bottom, True)
            cut([r for r in rows if float(r["x"]) >= hi], right, bottom, True)
            return
        leaves.append(
            (sorted(rows, key=lambda r: (float(r["y"]), float(r["x"]))), right, bottom)
        )

    left_margin = min(float(r["x"]) for r in lines)
    observed_right = max(float(r["x"]) + float(r["width"]) for r in lines)
    symmetric_right = page.width_pt - max(18.0, left_margin)
    page_right = min(page.width_pt - 18.0, max(observed_right, symmetric_right))
    observed_bottom = max(float(r["y"]) + float(r["height"]) for r in lines)
    cut(lines, page_right, max(observed_bottom, page.height_pt - 36))
    blocks = []
    for col, (rows, right, bottom) in enumerate(leaves, 1):
        steps = [
            float(b["y"]) - float(a["y"])
            for a, b in zip(rows, rows[1:])
            if 0 < float(b["y"]) - float(a["y"]) <= 2 * line_height
        ]
        step = (
            median(sorted(steps)[: max(1, (len(steps) + 1) // 2)])
            if steps
            else line_height * 1.2
        )
        groups = []
        for line in rows:
            previous = groups[-1][-1] if groups else None
            new = previous is None
            if previous is not None:
                new = (
                    bool(_prefix_kind(line["text"]))
                    or bool(line.get("prefix_text"))
                    or float(line["y"]) - float(previous["y"]) > 1.35 * step
                    or abs(
                        float(line.get("font_size", 0))
                        - float(previous.get("font_size", 0))
                    )
                    > 1
                    or any(
                        bool(line.get(k)) != bool(previous.get(k))
                        for k in ("italic", "whole_line_bold")
                    )
                    or bool(line.get("editorial_block"))
                    or bool(previous.get("editorial_block"))
                )
            if new:
                groups.append([])
            groups[-1].append(line)
        column_blocks = []
        for group in groups:
            rect = _union_rect(group)
            first = group[0]
            # Weight body styles by actual visible copy, not the first glyph.
            weights = {}
            for line in group:
                for run in line.get("runs", [line]):
                    if (
                        _prefix_kind(run["text"].strip())
                        and len(run["text"].split()) == 1
                    ):
                        continue
                    key = tuple(
                        run.get(k)
                        for k in ("font_family", "font_size", "color", "italic", "bold")
                    )
                    weights[key] = weights.get(key, 0) + len(
                        "".join(run["text"].split())
                    )
            if not weights:
                weights[
                    tuple(
                        first.get(k)
                        for k in ("font_family", "font_size", "color", "italic", "bold")
                    )
                ] = 1
            chosen = max(weights, key=weights.get)
            style = dict(
                zip(("font_family", "font_size", "color", "italic", "bold"), chosen)
            )
            style = {k: v for k, v in style.items() if v is not None}
            if first.get("style"):
                style = dict(first["style"])
            if first.get("prefix_text"):
                style["prefix"] = dict(
                    text=first["prefix_text"],
                    font_family=first.get("prefix_font"),
                    font_size=first.get("prefix_size"),
                    color=first.get("prefix_color"),
                    advance_pt=first.get("prefix_advance_pt", 0),
                )
            styled_lines = []
            for line in group:
                if line.get("runs") and not style.get("bold"):
                    parts = []
                    for run in line["runs"]:
                        text = run["text"]
                        if (
                            run.get("bold")
                            and text.strip()
                            and not _prefix_kind(text.strip())
                        ):
                            style["inline_bold"] = dict(
                                font_family=run["font_family"], color=run["color"]
                            )
                            text = text.replace(
                                text.strip(), "**" + text.strip() + "**", 1
                            )
                        parts.append(text)
                    styled_lines.append("".join(parts).strip())
                else:
                    styled_lines.append(line.get("styled_text", line["text"]))
            indent = (
                median(max(0, float(r["x"]) - rect["x"]) for r in group[1:])
                if len(group) > 1
                else 0
            )
            measured_step = (
                median(float(b["y"]) - float(a["y"]) for a, b in zip(group, group[1:]))
                if len(group) > 1
                else step
            )
            layout = dict(
                rect,
                width=max(rect["width"], right - rect["x"]),
                height=max(
                    rect["height"],
                    (len(group) - 1) * measured_step
                    + max(float(r["height"]) for r in group),
                ),
            )
            block = PdfBlock(
                f"p{page.page}:b{len(blocks) + len(column_blocks) + 1}",
                page.page,
                f"p{page.page}:c{col}",
                "\n".join(r["text"] for r in group),
                "\n".join(styled_lines),
                rect,
                dict(rect),
                layout,
                max(0, float(first["x"]) - rect["x"]),
                float(first.get("hanging_indent_pt", indent)),
                float(first.get("line_step_pt", measured_step)),
                bottom,
                style,
                group,
            )
            column_blocks.append(block)
        for index, block in enumerate(column_blocks):
            if index + 1 < len(column_blocks):
                # The original box already ends at next_y - original_gap.
                # Leading belongs between baselines, never below the last line.
                block.layout_rect_pt["height"] = block.rect_pt["height"]
            kind = _prefix_kind(block.text)
            if kind and len(block.lines) == 1 and not block.hanging_indent_pt:
                siblings = [
                    b
                    for b in column_blocks
                    if _prefix_kind(b.text) == kind and b.hanging_indent_pt > 0
                ]
                block.hanging_indent_pt = (
                    median(b.hanging_indent_pt for b in siblings)
                    if siblings
                    else float(block.lines[0].get("prefix_advance_pt", 0))
                )
                if siblings:
                    block.line_step_pt = median(b.line_step_pt for b in siblings)
            blocks.append(block)
    return blocks


@dataclass
class PdfPage:
    page: int
    text: str
    width_pt: float
    height_pt: float
    lines: list[dict[str, Any]] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)
    rotation: int = 0
    replacements: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[PdfBlock] = field(default_factory=list)

    def __post_init__(self):
        self.blocks = _layout_blocks(self)
        if self.blocks:
            self.text = "\n\n".join(b.text for b in self.blocks)

    def block(self, block_id: str) -> PdfBlock:
        for block in self.blocks:
            if block.block_id == block_id:
                return block
        raise PdfError(f"Unknown block_id {block_id!r} on page {self.page}")

    @property
    def word_count(self) -> int:
        return len(self.text.split())

    @property
    def density(self) -> float:
        return self.word_count / (self.width_pt * self.height_pt / 5184)

    @property
    def stub(self) -> bool:
        return self.word_count < 30


@dataclass
class PdfIndex:
    path: Path
    pages: list[PdfPage]
    metadata: dict[str, Any]
    sha256: str

    @property
    def page_count(self) -> int:
        return int(self.metadata.get("page_count", len(self.pages)))

    @property
    def toc(self) -> list[dict[str, Any]]:
        return [
            {
                "page": p.page,
                "headings": p.headings,
                "word_count": p.word_count,
                "stub": p.stub,
                "words_per_square_inch": p.density,
            }
            for p in self.pages
        ]

    def page(self, number: int) -> PdfPage:
        if not 1 <= number <= self.page_count:
            raise PdfError(f"Page out of range: {number}")
        for row in self.pages:
            if row.page == number:
                return row
        raise PdfError(f"Page was not indexed: {number}")

    def retrieve(
        self, query: str, *, page: int | None = None, limit: int = 5
    ) -> list[PdfPage]:
        terms = _tokens(query)
        explicit = {
            int(n) for n in re.findall(r"\b(?:p\.?|page)\s*(\d+)\b", query, re.I)
        }
        scored = []
        for row in self.pages:
            if row.page == page:
                continue
            score = len(terms & _tokens(row.text)) + 3 * len(
                terms & _tokens(" ".join(row.headings))
            )
            if row.page in explicit:
                score += 100
            if score:
                scored.append((score, row.page, row))
        return [r for _, _, r in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]

    def selection_rect(self, page: int, quote: str) -> dict[str, float]:
        target = _normal(quote)
        if not target:
            raise PdfError("A nonempty quote, block_id or rect_pt is required")
        row = self.page(page)
        exact = [
            b
            for b in row.blocks
            if " ".join(b.text.casefold().split()) == " ".join(quote.casefold().split())
        ]
        if len(exact) == 1:
            return dict(exact[0].rect_pt)
        matches = []
        for block in row.blocks:
            spans = []
            for start in range(len(block.lines)):
                for end in range(start + 1, len(block.lines) + 1):
                    if target in _normal(
                        " ".join(r["text"] for r in block.lines[start:end])
                    ):
                        spans.append((start, end))
                        break
            minimal = [
                (a, b)
                for a, b in spans
                if not any(c >= a and d <= b and (c, d) != (a, b) for c, d in spans)
            ]
            matches.extend(_union_rect(block.lines[a:b]) for a, b in minimal)
        if len(matches) != 1:
            raise PdfError(
                "Quote is absent or ambiguous; supply block_id or an explicit rect_pt"
            )
        return matches[0]

    def context(
        self,
        page: int,
        query: str,
        *,
        crop: dict[str, float] | None = None,
        output_dir: Path | None = None,
    ) -> dict[str, Any]:
        _assert_unchanged(self.path, self.sha256)
        selected = self.page(page)
        directory = output_dir or self.path.parent / ".dev/glass/context"
        directory.mkdir(parents=True, exist_ok=True)
        png = directory / f"page-{page}-{uuid.uuid4().hex[:8]}.png"
        render_pdf_page(self.path, page, png, crop=crop)
        return {
            "page": page,
            "image_path": str(png),
            "text": selected.text,
            "toc": self.toc,
            "cross_references": [
                {"page": p.page, "text": p.text, "headings": p.headings}
                for p in self.retrieve(query + " " + selected.text, page=page)
            ],
        }


def _poppler_inspect(path: Path) -> dict[str, Any]:
    # Only used on hosts without the macOS toolchain, never to mask a broken native path.
    xml = _run(["pdftotext", "-bbox-layout", str(path), "-"])
    root = ET.fromstring(xml)
    ns = {"x": "http://www.w3.org/1999/xhtml"}
    rows = []
    for number, page in enumerate(root.findall(".//x:page", ns), 1):
        w, h = float(page.attrib["width"]), float(page.attrib["height"])
        lines = []
        for line in page.findall(".//x:line", ns):
            x, y, xmax, ymax = (
                float(line.attrib[k]) for k in ("xMin", "yMin", "xMax", "yMax")
            )
            lines.append(
                {
                    "text": " ".join(
                        "".join(word.itertext()) for word in line.findall("x:word", ns)
                    ),
                    "x": x,
                    "y": y,
                    "width": xmax - x,
                    "height": ymax - y,
                    "box_2d": [
                        y / h * 1000,
                        x / w * 1000,
                        ymax / h * 1000,
                        xmax / w * 1000,
                    ],
                }
            )
        rows.append(
            {
                "page": number,
                "width_pt": w,
                "height_pt": h,
                "text": "\n".join(r["text"] for r in lines),
                "lines": lines,
            }
        )
    if not rows:
        raise PdfError("Poppler found no PDF pages")
    return {"page_count": len(rows), "pages": rows, "backend": "pdftotext"}


def index_pdf_document(
    pdf_path: Path, *, pages: Sequence[int] | None = None
) -> PdfIndex:
    path = Path(pdf_path).resolve()
    digest = _sha(path)
    selected = list(pages) if pages is not None else None
    if selected is not None and (
        not selected or any(type(p) is not int or p < 1 for p in selected)
    ):
        raise PdfError("pages must be a nonempty sequence of 1-based page numbers")
    args = ["--inspect", str(path)]
    if selected is not None:
        args += ["--pages", ",".join(str(p) for p in selected)]
    data = _native(*args) if shutil.which("xcrun") else _poppler_inspect(path)
    if selected is not None and any(p > data["page_count"] for p in selected):
        raise PdfError("Page out of range")
    indexed_pages = []
    for row in data["pages"]:
        if selected is not None and row["page"] not in selected:
            continue
        lines = row.get("lines", [])
        # The first short lines are section candidates; keep the full page text separately.
        headings = [
            r["text"].strip() for r in lines[:6] if 0 < len(r["text"].split()) <= 14
        ][:3]
        indexed_pages.append(
            PdfPage(
                page=row["page"],
                text=row["text"],
                width_pt=row["width_pt"],
                height_pt=row["height_pt"],
                lines=lines,
                headings=headings,
                rotation=row.get("rotation", 0),
                replacements=row.get("replacements", []),
            )
        )
    _assert_unchanged(path, digest)
    return PdfIndex(
        path, indexed_pages, {k: v for k, v in data.items() if k != "pages"}, digest
    )


def render_pdf_page(
    path: Path,
    page: int,
    out: Path,
    *,
    scale: float = 2,
    crop: dict[str, float] | None = None,
) -> Path:
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    args = [
        "--render",
        str(path),
        "--page",
        str(page),
        "--out",
        str(out),
        "--scale",
        str(scale),
    ]
    if crop:
        args += [
            "--crop",
            ",".join(str(crop[k]) for k in ("x", "y", "width", "height")),
        ]
    _native(*args)
    if out.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
        raise PdfError("Render did not produce a PNG")
    return out


@dataclass(frozen=True)
class SourceMatch:
    path: Path
    page: int
    line_start: int
    line_end: int
    quote: str


@dataclass
class PdfSources:
    paths: list[Path]
    page_sources: dict[int, Path]
    stylesheets: list[Path] = field(default_factory=list)
    manifest: Path | None = None

    def locate(self, index: PdfIndex, page: int, quote: str = "") -> SourceMatch:
        source = self.page_sources.get(page)
        if source is None:
            raise PdfError(f"Page {page} has no unambiguous backing source")
        lines = source.read_text().splitlines()
        targets = [quote] if quote else index.page(page).headings
        matches = set()
        for target in targets:
            target = _normal(target)
            if not target:
                continue
            for start in range(len(lines)):
                for end in range(start, min(len(lines), start + 20)):
                    joined = _normal(" ".join(lines[start : end + 1]))
                    if target in joined:
                        matches.add((start + 1, end + 1))
                        break
        # Prefer the narrowest exact span. Duplicate quotes remain ambiguous.
        if matches:
            width = min(b - a for a, b in matches)
            matches = {(a, b) for a, b in matches if b - a == width}
        if len(matches) != 1:
            raise PdfError(
                "Selection has no unique source line range; provide a longer quote"
            )
        a, b = next(iter(matches))
        return SourceMatch(source, page, a, b, quote)


def discover_pdf_sources(
    pdf_path: Path,
    source: Path | str | None = None,
    *,
    index: PdfIndex | None = None,
    vault_manifest: Path | None = None,
) -> PdfSources:
    path = Path(pdf_path).resolve()
    index = index or index_pdf_document(path)
    manifests = [
        path.with_suffix(".glass-sources.json"),
        path.parent / ".glass-sources.json",
    ]
    manifest = (
        next((p for p in manifests if p.is_file() and p.stat().st_size), None)
        if source is None
        else None
    )
    if (
        source is None
        and manifest is None
        and vault_manifest is not None
        and not any(p.exists() for p in manifests)
    ):
        if vault_manifest.is_file():
            manifest = vault_manifest
    candidates: list[Path] = []
    styles: list[Path] = []
    ranges: dict[int, Path] = {}
    explicit = source is not None or manifest is not None
    if manifest:
        data = json.loads(manifest.read_text())
        for entry in data.get("sources", []):
            item = {"path": entry} if isinstance(entry, str) else entry
            p = (manifest.parent / item["path"]).resolve()
            if not p.is_file() or p.suffix.lower() not in {".md", ".html", ".htm"}:
                raise PdfError(f"Invalid manifest source: {p}")
            candidates.append(p)
            for n in item.get("pages", []):
                index.page(n)
                if n in ranges:
                    raise PdfError(f"Duplicate manifest page mapping: {n}")
                ranges[n] = p
        if len(candidates) == 1 and not ranges:
            ranges = {n: candidates[0] for n in range(1, index.page_count + 1)}
        styles = [(manifest.parent / p).resolve() for p in data.get("stylesheets", [])]
        if any(not p.is_file() for p in styles):
            raise PdfError("Manifest stylesheet is missing")
    else:
        roots = [Path(source).resolve()] if source else [path.parent]
        if not source and os.environ.get("AGENT_OBSIDIAN_VAULT_PATH"):
            roots.append(Path(os.environ["AGENT_OBSIDIAN_VAULT_PATH"]).expanduser())
        for root in roots:
            if not root.exists():
                raise PdfError(f"Source location missing: {root}")
            files = []
            if root.is_file():
                files = [root]
            else:
                for directory, dirs, names in os.walk(root):
                    dirs[:] = sorted(
                        d
                        for d in dirs
                        if not d.startswith(".") and not Path(directory, d).is_symlink()
                    )
                    files.extend(Path(directory, name) for name in sorted(names))
            binder_range = re.search(r"\((\d{2})[-–](\d{2})\)", path.stem)
            raw_stem_terms = {
                t for t in _tokens(path.stem) if not t.isdigit() and len(t) >= 3
            }
            stem_terms = (
                raw_stem_terms
                - {
                    "complete",
                    "binder",
                    "final",
                    "draft",
                    "document",
                    "pdf",
                    "report",
                }
            ) or raw_stem_terms
            for p in files:
                if any(
                    part.startswith(".")
                    for part in p.relative_to(
                        root if root.is_dir() else root.parent
                    ).parts
                ):
                    continue
                if p.suffix.lower() in {".md", ".html", ".htm"} and p.is_file():
                    numbered = re.match(r"(\d{2})[ ._-]", p.stem)
                    p_terms = _tokens(p.stem)
                    same_stem = p.stem.casefold() == path.stem.casefold()
                    member = (
                        binder_range
                        and numbered
                        and int(binder_range[1])
                        <= int(numbered[1])
                        <= int(binder_range[2])
                        and (not stem_terms or bool(p_terms & stem_terms))
                    )
                    local = root == path.parent
                    if (
                        explicit
                        or local
                        or same_stem
                        or member
                        or (stem_terms and len(p_terms & stem_terms) >= 2)
                    ):
                        candidates.append(p.resolve())
                if explicit and p.suffix.lower() == ".css" and p.is_file():
                    styles.append(p.resolve())
    candidates = list(dict.fromkeys(candidates))
    texts = {p: _normal(p.read_text()) for p in candidates}
    cand_nums = {
        p: int(m[1]) for p in candidates if (m := re.match(r"(\d{2})[ ._-]", p.stem))
    }
    raw_stem_terms = {t for t in _tokens(path.stem) if not t.isdigit() and len(t) >= 3}
    for page in index.pages:
        if page.page in ranges:
            continue
        scored = []
        phrases = [r["text"] for r in page.lines if len(_normal(r["text"])) >= 12]
        collapsed_page = re.sub(
            r"(?<=\b[a-z0-9])\s+(?=[a-z0-9]\b)", "", page.text.casefold()
        )
        section_nums = {
            int(m[1])
            for m in re.finditer(
                r"\b(?:brief|section|part|chapter|doc|tab|module|appendix)\s+0*(\d{1,2})\b",
                collapsed_page,
            )
        }
        for p, text in texts.items():
            exact = sum(len(_normal(t).split()) for t in phrases if _normal(t) in text)
            heading = sum(
                8 for h in page.headings if len(_normal(h)) >= 8 and _normal(h) in text
            )
            lexical = len(_tokens(page.text) & _tokens(text)) / max(
                1, len(_tokens(page.text))
            )
            same_name = p.stem.casefold() == path.stem.casefold()
            sec_bonus = (
                20
                if (
                    p in cand_nums
                    and cand_nums[p] in section_nums
                    and (
                        explicit
                        or not raw_stem_terms
                        or bool(_tokens(p.stem) & raw_stem_terms)
                    )
                )
                else 0
            )
            if (
                exact >= 3
                or sec_bonus > 0
                or (explicit and len(candidates) == 1)
                or (same_name and lexical > 0.5)
            ):
                scored.append((exact + heading + lexical + sec_bonus, p))
        scored.sort(key=lambda x: (-x[0], str(x[1])))
        if scored and (len(scored) == 1 or scored[0][0] > scored[1][0] + 1):
            ranges[page.page] = scored[0][1]
    # Reflow only the positively matched binder members, in their original order.
    ordered = list(dict.fromkeys(ranges[n] for n in sorted(ranges)))
    return PdfSources(ordered, ranges, styles, manifest)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_unchanged(path: Path, digest: str) -> None:
    if _sha(path) != digest:
        raise PdfError(f"File changed since indexing: {path}")


def _artifact_unit(
    path: Path, before: bytes, after: bytes, store: Path
) -> dict[str, Any]:
    store.mkdir(parents=True, exist_ok=True)
    hashes = [hashlib.sha256(b).hexdigest() for b in (before, after)]
    blobs = [store / f"{h}.pdf" for h in hashes]
    for p, data in zip(blobs, (before, after)):
        _atomic_bytes(p, data)
    return {
        "kind": "binary_artifact",
        "path": str(path),
        "before_sha256": hashes[0],
        "after_sha256": hashes[1],
        "before_blob_path": str(blobs[0]),
        "after_blob_path": str(blobs[1]),
    }


def _print_css(directory: Path) -> str:
    tokens: dict[str, str] = {}
    design = next(
        (
            p / "DESIGN.md"
            for p in (directory, *directory.parents)
            if (p / "DESIGN.md").is_file()
        ),
        None,
    )
    if design:
        tokens = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;\n`]+)", design.read_text()))
        tokens = {
            k: v for k, v in tokens.items() if re.fullmatch(r"[\w #.,%()'\"/-]+", v)
        }
    root = ";".join(f"{k}:{v}" for k, v in tokens.items())
    return f"""/* DESIGN.md tokens: {design.name if design else "no local token file"} */
:root {{{root}}}
@page {{ size: letter; margin: 0.7in; }}
body {{ font-family: var(--font-body, Georgia), serif; color: var(--color-text, #202830); line-height: 1.45; font-size: 11pt; }}
h1,h2,h3 {{ font-family: var(--font-heading, Helvetica), sans-serif; break-after: avoid; }}
table {{ border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }}
th,td {{ border-bottom: 1px solid #b9c2c9; padding: 6pt; text-align: left; }}
tr,img {{ break-inside: avoid; }} img {{ max-width: 100%; }}
.glass-section + .glass-section {{ break-before: page; }}
"""


def _to_html(path: Path, text: str) -> str:
    if path.suffix.lower() == ".md":
        if not shutil.which("pandoc"):
            raise PdfError("Markdown reflow requires installed pandoc")
        return _run(["pandoc", "--from", "markdown", "--to", "html5"], input=text)
    return text


def print_html_document(
    client, preview: Path, output: Path, *, scale: float | None = None
) -> None:
    client.request({"action": "navigate", "url": preview.as_uri(), "waitUntil": "load"})
    client.request(
        {
            "action": "evaluate",
            "script": """document.fonts.ready.then(() => {
                if ([...document.images].some(i => !i.complete || !i.naturalWidth)) {
                    throw new Error('Print asset failed to load');
                }
                const root = document.documentElement;
                if (getComputedStyle(root).getPropertyValue('--glass-print-fit').trim()) {
                    const transparent = color => color === 'transparent' || color === 'rgba(0, 0, 0, 0)';
                    const page = document.querySelector('.page');
                    if (page && transparent(getComputedStyle(root).backgroundColor)
                            && transparent(getComputedStyle(document.body).backgroundColor)) {
                        root.style.backgroundColor = getComputedStyle(page).backgroundColor;
                    }
                }
                return true;
            })""",
        }
    )
    client.request(
        {
            "action": "pdf",
            "path": str(output),
            "printBackground": True,
            "preferCSSPageSize": True,
            **({"scale": scale} if scale is not None else {}),
        }
    )


def _compile_sources(
    sources: list[tuple[Path, str]],
    css: str,
    output: Path,
    workspace: Path,
    *,
    stylesheets: dict[Path, str] | None = None,
    print_html: Callable[[Path, Path], None] | None = None,
    offline: bool = False,
) -> list[int]:
    if not sources:
        raise PdfError("No source members to compile")
    if len(sources) > 1:
        members = []
        counts = []
        for i, member in enumerate(sources):
            directory = workspace / f"member-{i}"
            directory.mkdir()
            target = directory / "member.pdf"
            counts.extend(
                _compile_sources(
                    [member],
                    css,
                    target,
                    directory,
                    stylesheets=stylesheets,
                    print_html=print_html,
                    offline=offline,
                )
            )
            members.append(target)
        _merge_pdfs(members, output)
        return counts
    style_urls = {}
    for i, (sheet, text) in enumerate((stylesheets or {}).items()):
        staged = workspace / f"stylesheet-{i}.css"
        base = sheet.parent.as_uri() + "/"
        text = re.sub(
            r"url\(\s*(['\"]?)(.*?)\1\s*\)",
            lambda m: 'url("' + urljoin(base, m[2]) + '")',
            text,
        )
        text = re.sub(
            r"(@import\s+)(['\"])(.*?)\2",
            lambda m: m[1] + m[2] + urljoin(base, m[3]) + m[2],
            text,
        )
        staged.write_text(text)
        style_urls[sheet.as_uri()] = staged.as_uri()
    bodies = []
    for source, text in sources:
        body = _to_html(source, text)

        # Each member keeps its own relative asset base when merged into a binder.
        def absolute(match: re.Match) -> str:
            attr, quote, value = match.groups()
            if value.startswith("#"):
                return match.group(0)
            resolved = urljoin(source.parent.as_uri() + "/", html.unescape(value))
            return f"{attr}={quote}{html.escape(style_urls.get(resolved, resolved), quote=True)}{quote}"

        body = re.sub(r"""\b(src|href)=(["'])(.*?)\2""", absolute, body)
        bodies.append(body)
    body = bodies[0]
    head = '<meta charset="utf-8"><style>' + css + "</style>"
    if offline:
        # The browser enforces this even for CSS escapes or nested data assets.
        head = (
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            "img-src file: data:; font-src file: data:; style-src 'unsafe-inline'; "
            "base-uri file:; form-action 'none'\">" + head
        )
    if not re.search(r"<base\b", body, re.I):
        head = (
            '<base href="'
            + html.escape(source.parent.as_uri() + "/", quote=True)
            + '">'
            + head
        )
    if re.search(r"<head\b[^>]*>", body, re.I):
        document = re.sub(
            r"(<head\b[^>]*>)", lambda m: m[0] + head, body, count=1, flags=re.I
        )
    elif re.search(r"<html\b[^>]*>", body, re.I):
        document = re.sub(
            r"(<html\b[^>]*>)",
            lambda m: m[0] + "<head>" + head + "</head>",
            body,
            count=1,
            flags=re.I,
        )
    else:
        document = (
            "<!doctype html><html><head>"
            + head
            + "</head><body>"
            + body
            + "</body></html>"
        )
    preview = workspace / "print.html"
    preview.write_text(document)
    if print_html is not None:
        print_html(preview, output)
    else:
        from glass_web_app import BrowseDaemonClient

        client = BrowseDaemonClient("glass-pdf-" + uuid.uuid4().hex[:12])
        try:
            client.ensure_started(headed=False, cdp_port=None)
            print_html_document(client, preview, output)
        finally:
            if client.ping():
                client.request({"action": "close"})
    if not output.is_file() or not output.read_bytes().startswith(b"%PDF-"):
        raise PdfError("Headless print produced no PDF")
    return [index_pdf_document(output, pages=[1]).page_count]


def _merge_pdfs(members: list[Path], output: Path) -> None:
    # Native writer carries editorial metadata through merges as well as vectors.
    if shutil.which("xcrun"):
        _native("--merge-pdfs", str(output), *map(str, members))
    elif shutil.which("pdfunite"):
        _run(["pdfunite", *map(str, members), str(output)])
    else:
        raise PdfError("Lossless PDF merge requires CoreGraphics or pdfunite")


def _slice_pdf(source: Path, pages: list[int], output: Path) -> None:
    if not pages:
        raise PdfError("Cannot preserve an empty member page range")
    if shutil.which("xcrun"):
        _native(
            "--slice-pdf",
            str(source),
            "--pages",
            ",".join(map(str, pages)),
            "--out",
            str(output),
        )
    elif shutil.which("pdfseparate") and shutil.which("pdfunite"):
        members = []
        for page in pages:
            target = output.with_name(f"{output.stem}-{page}.pdf")
            _run(
                [
                    "pdfseparate",
                    "-f",
                    str(page),
                    "-l",
                    str(page),
                    str(source),
                    str(target),
                ]
            )
            members.append(target)
        _merge_pdfs(members, output)
    else:
        raise PdfError("Lossless PDF slicing requires CoreGraphics or Poppler")


class _VisibleProse(HTMLParser):
    """Extract prose blocks without feeding markup, CSS or scripts to deai."""

    blocks = {
        "p",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "td",
        "th",
        "blockquote",
        "figcaption",
    }
    excluded = {"style", "script", "svg", "template", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, bool]] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        hidden = (
            tag in self.excluded
            or "hidden" in values
            or values.get("aria-hidden") == "true"
            or bool(
                re.search(
                    r"(?:display\s*:\s*none|visibility\s*:\s*hidden)",
                    values.get("style", ""),
                    re.I,
                )
            )
        )
        hidden = hidden or any(row[1] for row in self.stack)
        if tag in self.blocks and not hidden:
            self.parts.append("\n\n")
        if tag not in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }:
            self.stack.append((tag, hidden, tag in self.blocks))
        elif tag == "br" and not hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if self.stack[i][2] and not self.stack[i][1]:
                    self.parts.append("\n\n")
                del self.stack[i:]
                break

    def handle_data(self, data):
        if any(row[2] for row in self.stack) and not any(row[1] for row in self.stack):
            self.parts.append(data)


def _lint_prose(path: Path, text: str) -> str:
    if path.suffix.lower() == ".md":
        return text
    parser = _VisibleProse()
    parser.feed(text)
    parser.close()
    return (
        "\n\n".join(
            " ".join(p.split())
            for p in "".join(parser.parts).split("\n\n")
            if p.strip()
        )
        + "\n"
    )


def _staging_root(path: Path) -> Path:
    repo = _repo_for(path)
    root = repo / ".dev/glass" if repo is not None else glass_home() / "staging"
    root.mkdir(parents=True, exist_ok=True)
    return root


@lru_cache(maxsize=1)
def _deai_module():
    spec = importlib.util.spec_from_file_location(
        "glass_deai", REPO / "tools/agent-deai/deai.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("deai module is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=1)
def _deai_rules():
    return _deai_module().load()


def _lint(path: Path) -> dict[str, Any]:
    try:
        module = _deai_module()
    except (ImportError, OSError):
        module = None
    if module is not None:
        try:
            catalog, packs = _deai_rules()
            files, _ = module.lint_paths([str(path)], "auto", catalog, packs)
            return {
                "schema": "deai-result-v1",
                "tool": "deai",
                "command": "lint",
                "success": True,
                "register": "auto",
                "files": files,
                "clean": all(f["clean"] for f in files),
                "total_files": len(files),
                "total_findings": sum(len(f["findings"]) for f in files),
                "provenance": {
                    f["path"]: packs[f["resolved_register"]]["provenance"]
                    for f in files
                },
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PdfError(f"deai verification failed: {exc}") from exc
    cli = str(REPO / "agent-do") if (REPO / "agent-do").is_file() else "agent-do"
    try:
        result = subprocess.run(
            [cli, "deai", "lint", str(path), "--register", "auto", "--json"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise PdfError(f"deai verification unavailable: {exc}") from exc
    if result.returncode not in (0, 1) or not data.get("success"):
        raise PdfError("deai verification failed")
    return data


def _deai_regressions(
    before_lint: dict[str, Any], after_lint: dict[str, Any]
) -> list[dict[str, Any]]:
    before_findings = (before_lint.get("files") or [{}])[0].get("findings") or []
    after_findings = (after_lint.get("files") or [{}])[0].get("findings") or []
    before_counts = {
        str(item.get("rule")): int(item.get("count", 0)) for item in before_findings
    }
    before_cuts = {
        str(item.get("rule")): int(item.get("cuts_needed", 0))
        for item in before_findings
    }
    regressions: list[dict[str, Any]] = []
    for item in after_findings:
        rule = str(item.get("rule"))
        if item.get("tier") == 3 and "cuts_needed" in item:
            if int(item.get("cuts_needed", 0)) > before_cuts.get(rule, 0):
                regressions.append(item)
        elif int(item.get("count", 0)) > before_counts.get(rule, 0):
            regressions.append(item)
    return regressions


def _delta_lint_report(
    before_lint: dict[str, Any], after_lint: dict[str, Any]
) -> dict[str, Any]:
    regressions = _deai_regressions(before_lint, after_lint)
    return {
        **after_lint,
        "clean": not regressions,
        "regressions": regressions,
    }


def _deai_prose_delta(
    before: str, candidate: str, source: Path, work: Path, rewrite=None
):
    before_file, after_file = work / "before-prose.md", work / "after-prose.md"
    before_file.write_text(before)
    baseline = _lint(before_file)
    after_file.write_text(_lint_prose(source, candidate))
    report = _delta_lint_report(baseline, _lint(after_file))
    if not report["clean"] and rewrite is not None:
        candidate = rewrite(candidate, report)
        if not isinstance(candidate, str) or not candidate.strip():
            raise PdfError("Prose rewrite must return nonempty source text")
        after_file.write_text(_lint_prose(source, candidate))
        report = _delta_lint_report(baseline, _lint(after_file))
    if not report["clean"]:
        raise PdfError(
            "Edited prose failed deai after the rewrite pass"
            if rewrite
            else "Edited prose failed deai; supply one whole-sentence rewrite pass"
        )
    return candidate, report


def apply_source_backed_pdf_edit(
    pdf_path: Path,
    edits: list[dict[str, str]],
    *,
    source: Path | str | None = None,
    index: PdfIndex | None = None,
    sources: PdfSources | None = None,
    rewrite: Callable[[str, dict[str, Any]], str] | None = None,
    summary: str = "Reflow backing sources",
    prepare_only: bool = False,
    print_html: Callable[[Path, Path], None] | None = None,
) -> dict[str, Any]:
    """Prepare or apply edits after lint and independent member compilation.

    Each edit has path, search, replacement. A supplied rewrite callback gets one
    whole-document pass on Tier-1 findings; it belongs to the caller's authorized
    model turn. Absent that callback, dirty prose fails closed before any write.
    """
    path = Path(pdf_path).resolve()
    index = index or index_pdf_document(path)
    _assert_unchanged(path, index.sha256)
    sources = sources or discover_pdf_sources(path, source, index=index)
    if set(sources.page_sources) != set(range(1, index.page_count + 1)):
        raise PdfError(
            "Cannot reflow a partially mapped binder; supply complete source manifest"
        )
    allowed = set(sources.paths + sources.stylesheets)
    before = {p: p.read_bytes() for p in allowed}
    candidates = {p: data.decode() for p, data in before.items()}
    manifest_data = None
    vault_redesign = False
    if sources.manifest:
        before[sources.manifest] = sources.manifest.read_bytes()
        manifest_data = json.loads(before[sources.manifest])
        vault_redesign = manifest_data.get("method") == "vault_print_redesign"
        # Incremental splice requires each member to own one ordered contiguous range.
        expected_page = 1
        entries = manifest_data.get("sources", [])
        if len(entries) != len(sources.paths):
            raise PdfError("Manifest members changed since discovery")
        single_document = len(entries) == 1 and (
            isinstance(entries[0], str) or "pages" not in entries[0]
        )
        if single_document:
            item = entries[0]
            entries = [
                {
                    "path": item if isinstance(item, str) else item["path"],
                    "pages": list(range(1, index.page_count + 1)),
                }
            ]
        for p, entry in zip(sources.paths, entries):
            if (
                not isinstance(entry, dict)
                or (sources.manifest.parent / entry["path"]).resolve() != p
            ):
                raise PdfError(
                    "Incremental reflow requires explicit manifest member ranges"
                )
            pages = entry.get("pages", [])
            if (
                not pages
                or pages != list(range(expected_page, expected_page + len(pages)))
                or any(sources.page_sources.get(n) != p for n in pages)
            ):
                raise PdfError("Manifest members must own dense ordered page ranges")
            expected_page += len(pages)
        if expected_page != index.page_count + 1 or len(set(sources.paths)) != len(
            sources.paths
        ):
            raise PdfError("Manifest must map each page and member exactly once")
        if single_document:
            # A single source owns the whole document, including sparse pages.
            # Keep its range implicit as subsequent edits change pagination.
            manifest_data = None
    if not edits:
        raise PdfError("No source edits supplied")
    for edit in edits:
        p = Path(edit["path"]).resolve()
        search = edit["search"]
        if p not in allowed or not search or candidates[p].count(search) != 1:
            raise PdfError(
                f"Source edit must match exactly once in a discovered source: {p}"
            )
        candidates[p] = candidates[p].replace(search, edit["replacement"], 1)
    css_path = path.with_suffix(".glass-print.css")
    if not sources.stylesheets:
        before[css_path] = css_path.read_bytes() if css_path.exists() else b""
        candidates[css_path] = before[css_path].decode() or _print_css(path.parent)
    workroot = _staging_root(path)
    verifications: dict[str, Any] = {"deai": {}, "complete_binder": True}
    with tempfile.TemporaryDirectory(prefix="reflow-", dir=workroot) as name:
        work = Path(name)
        for i, p in enumerate(sources.paths):
            if candidates[p].encode() == before[p]:
                continue
            candidates[p], lint = _deai_prose_delta(
                _lint_prose(p, before[p].decode()), candidates[p], p, work, rewrite
            )
            verifications["deai"][str(p)] = lint
        css = (
            "\n".join(candidates[p] for p in sources.stylesheets)
            if sources.stylesheets
            else candidates[css_path]
        )
        rebuilt = work / "rebuilt.pdf"
        styles_changed = any(
            candidates[p].encode() != before[p] for p in sources.stylesheets
        )
        stylesheet_candidates = {p: candidates[p] for p in sources.stylesheets}
        if vault_redesign:
            for p in sources.paths:
                _validate_redesign_assets(candidates[p], css)
        updated_index = None
        updated_sources = None
        if manifest_data is None:
            _compile_sources(
                [(p, candidates[p]) for p in sources.paths],
                css,
                rebuilt,
                work,
                stylesheets=stylesheet_candidates,
                print_html=print_html,
                offline=vault_redesign,
            )
            compiled = index_pdf_document(rebuilt)
            updated_index = (
                replace(compiled, path=path) if len(sources.paths) == 1 else None
            )
            updated_sources = (
                PdfSources(
                    list(sources.paths),
                    {n: sources.paths[0] for n in range(1, compiled.page_count + 1)},
                    list(sources.stylesheets),
                    sources.manifest,
                )
                if len(sources.paths) == 1
                else None
            )
        else:
            lossless = (
                not styles_changed
                and shutil.which("pdfseparate")
                and shutil.which("pdfunite")
            )
            if lossless:
                _run(["pdfseparate", str(path), str(work / "orig-%d.pdf")])
            members = []
            next_page = 1
            retained_pages = []
            changed_pages = []
            verifications["compiled_members"] = []
            verifications["preserved_members"] = []
            for i, (p, entry) in enumerate(
                zip(sources.paths, manifest_data["sources"])
            ):
                directory = work / f"member-{i}"
                directory.mkdir()
                target = directory / "member.pdf"
                if styles_changed or candidates[p].encode() != before[p]:
                    _compile_sources(
                        [(p, candidates[p])],
                        css,
                        target,
                        directory,
                        stylesheets=stylesheet_candidates,
                        print_html=print_html,
                    )
                    count = index_pdf_document(target, pages=[1]).page_count
                    changed_pages.extend(range(next_page, next_page + count))
                    members.append(target)
                    verifications["compiled_members"].append(str(p))
                else:
                    if lossless:
                        members.extend(work / f"orig-{n}.pdf" for n in entry["pages"])
                    else:
                        _slice_pdf(path, entry["pages"], target)
                        members.append(target)
                    count = len(entry["pages"])
                    retained_pages.extend(
                        replace(index.page(n), page=next_page + offset)
                        for offset, n in enumerate(entry["pages"])
                    )
                    verifications["preserved_members"].append(str(p))
                entry["pages"] = list(range(next_page, next_page + count))
                next_page += count
            if lossless:
                _run(["pdfunite", *map(str, members), str(rebuilt)])
                rebuilt.write_bytes(compact_pdfunite_output(rebuilt.read_bytes()))
            else:
                _merge_pdfs(members, rebuilt)
            counted = index_pdf_document(rebuilt, pages=[1])
            if counted.page_count != next_page - 1:
                raise PdfError("Merged page count differs from manifest ranges")
            changed = (
                index_pdf_document(rebuilt, pages=changed_pages).pages
                if changed_pages
                else []
            )
            updated_index = PdfIndex(
                path,
                sorted(retained_pages + changed, key=lambda p: p.page),
                counted.metadata,
                counted.sha256,
            )
            updated_sources = PdfSources(
                list(sources.paths),
                {
                    n: p
                    for p, entry in zip(sources.paths, manifest_data["sources"])
                    for n in entry["pages"]
                },
                list(sources.stylesheets),
                sources.manifest,
            )
            if manifest_data != json.loads(before[sources.manifest]):
                candidates[sources.manifest] = (
                    json.dumps(manifest_data, indent=2, ensure_ascii=False) + "\n"
                )
        after_pdf = rebuilt.read_bytes()
        units = [
            {
                "kind": "text_file",
                "path": str(p),
                "before_text": before[p].decode(),
                "after_text": text,
                "before_exists": p.exists(),
            }
            for p, text in candidates.items()
            if text.encode() != before[p] and (not prepare_only or p.exists())
        ]
        units.append(
            _artifact_unit(path, path.read_bytes(), after_pdf, workroot / "blobs")
        )
        _assert_unchanged(path, index.sha256)
        for p, data in before.items():
            if (p.read_bytes() if p.exists() else b"") != data:
                raise PdfError(f"Source changed during rebuild: {p}")
        if prepare_only:
            verifications["pdf_sha256"] = hashlib.sha256(after_pdf).hexdigest()
            return {
                "summary": summary,
                "verifications": verifications,
                "units": units,
                "index": updated_index,
                "sources": updated_sources,
            }
        applied: list[Path] = []
        try:
            for p, text in candidates.items():
                if text.encode() != before[p]:
                    _atomic_bytes(p, text.encode())
                    applied.append(p)
            _atomic_bytes(path, after_pdf)
        except Exception:
            for p in reversed(applied):
                _atomic_bytes(p, before[p])
            raise
    verifications["pdf_sha256"] = _sha(path)
    return {
        "summary": summary,
        "verifications": verifications,
        "units": units,
        "index": updated_index,
        "sources": updated_sources,
    }


def extract_pdf_embedded_images(
    pdf_path: Path, assets_dir: Path, *, pages: set[int] | None = None
) -> list[dict[str, Any]]:
    """Extract original raster artwork with deterministic page-local names."""
    if not shutil.which("pdftohtml") or pages == set():
        return []
    result = []
    with tempfile.TemporaryDirectory(
        prefix="images-", dir=_staging_root(pdf_path)
    ) as name:
        work = Path(name)
        xml = work / "images.xml"
        limits = ["-f", str(min(pages)), "-l", str(max(pages))] if pages else []
        _run(
            [
                "pdftohtml",
                "-xml",
                "-hidden",
                "-zoom",
                "1",
                *limits,
                str(pdf_path),
                str(xml),
            ]
        )
        for page in ET.parse(xml).getroot().findall("page"):
            number = int(page.attrib["number"])
            if pages is not None and number not in pages:
                continue
            for k, item in enumerate(page.findall("image"), 1):
                extracted = (work / item.attrib["src"]).resolve()
                if not extracted.is_relative_to(work) or not extracted.is_file():
                    raise PdfError("Embedded image extraction produced an invalid path")
                filename = f"page-{number}-image-{k}{extracted.suffix.lower()}"
                _atomic_bytes(assets_dir / filename, extracted.read_bytes())
                result.append(
                    {
                        "page": number,
                        "src": f"assets/{filename}",
                        "width": float(item.attrib["width"]),
                        "height": float(item.attrib["height"]),
                    }
                )
    return result


def _validate_redesign_assets(markup: str, css: str) -> None:
    """Accept offline print content, with CSP as the browser enforcement layer."""

    def asset(value):
        value = unquote(html.unescape(value)).strip()
        parts = urlsplit(value)
        if value.startswith("data:image/") or value.startswith("#"):
            return
        if (
            parts.scheme
            or parts.netloc
            or "\\" in value
            or not value.startswith("assets/")
        ):
            raise PdfError(
                "Redesign assets must use local assets/... URLs; external loads are not allowed"
            )
        if ".." in Path(parts.path).parts:
            raise PdfError("Redesign asset escapes the assets directory")

    def stylesheet(text):
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        text = re.sub(
            r"\\([0-9a-fA-F]{1,6})\s?|\\([^\n\r])",
            lambda m: chr(int(m[1], 16) or 0xFFFD) if m[1] else m[2],
            text,
        )
        if re.search(r"@import\b", text, re.I):
            raise PdfError(
                "Redesign CSS must be self-contained; @import is not allowed"
            )
        for match in re.finditer(r"url\(\s*(['\"]?)(.*?)\1\s*\)", text, re.I | re.S):
            asset(match[2])

    class Assets(HTMLParser):
        in_style = False

        def handle_starttag(self, tag, attrs):
            if tag in {"script", "iframe", "object", "embed", "base", "link"}:
                raise PdfError(
                    f"Redesign HTML must be self-contained; <{tag}> is not allowed"
                )
            attributes = dict(attrs)
            if tag == "meta" and attributes.get("http-equiv", "").lower() == "refresh":
                raise PdfError("Redesign HTML cannot navigate during printing")
            self.in_style = tag == "style" or self.in_style
            for key, value in attrs:
                if key.startswith("on") or key in {"srcset", "srcdoc"}:
                    raise PdfError(f"Unsupported active redesign attribute: {key}")
                if key in {"src", "poster", "xlink:href"} or (
                    tag != "a" and key == "href"
                ):
                    asset(value or "")
                if key == "style":
                    stylesheet(value or "")

        def handle_endtag(self, tag):
            if tag == "style":
                self.in_style = False

        def handle_data(self, text):
            if self.in_style:
                stylesheet(text)

    parser = Assets()
    parser.feed(markup)
    parser.close()
    stylesheet(css)
    if re.search(r"</style\b", css, re.I):
        raise PdfError("Print CSS cannot contain HTML markup")


def apply_orphan_pdf_redesign(
    pdf_path: Path,
    operation: dict[str, Any],
    *,
    index: PdfIndex | None = None,
    anchor_page: int | None = None,
    vault_twin_dir: Path | None = None,
    summary: str = "Redesign PDF pages",
    prepare_only: bool = False,
    print_html: Callable[[Path, Path], None] | None = None,
    rewrite=None,
) -> dict[str, Any]:
    path = Path(pdf_path).resolve()
    index = index or index_pdf_document(path)
    _assert_unchanged(path, index.sha256)
    markup, css = operation.get("html"), operation.get("css")
    if not isinstance(markup, str) or not markup.strip():
        raise PdfError("redesign_pages requires nonempty HTML")
    css = "" if css is None else css
    if not isinstance(css, str):
        raise PdfError("redesign_pages CSS must be a string")
    all_pages = list(range(1, index.page_count + 1))
    pages = operation.get("pages")
    if pages is None:
        pages = (
            [anchor_page]
            if anchor_page is not None and index.page_count > 1
            else all_pages
        )
    if (
        not isinstance(pages, list)
        or not pages
        or any(type(p) is not int for p in pages)
        or pages != list(range(pages[0], pages[-1] + 1))
        or pages[0] < 1
        or pages[-1] > index.page_count
    ):
        raise PdfError("Redesign pages must be a sorted, unique contiguous page range")
    budget = operation.get("expected_page_count")
    if budget is not None and (type(budget) is not int or budget < 1):
        raise PdfError("expected_page_count must be a positive integer")
    budget = budget or len(pages)
    first = index.page(pages[0])
    page_size = (
        ""
        if re.search(r"@page\b[^{}]*\{[^}]*\bsize\s*:", css, re.I)
        else (f"@page {{ size: {first.width_pt}pt {first.height_pt}pt; margin: 0; }}\n")
    )
    baseline = (
        page_size + "*, *::before, *::after { box-sizing: border-box; "
        "-webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }\n"
        "html, body { margin: 0; padding: 0; }\nhtml { min-height: 100%; }\n"
    )
    root = _staging_root(path)
    with tempfile.TemporaryDirectory(prefix="redesign-", dir=root) as name:
        work = Path(name)
        twin = vault_twin_dir or work
        doc_html, print_css, manifest = (
            twin / n for n in ("document.html", "print.css", "glass-sources.json")
        )
        markup, lint = _deai_prose_delta(
            "\n".join(index.page(p).text for p in pages),
            markup,
            doc_html,
            work,
            rewrite,
        )
        _validate_redesign_assets(markup, css)
        candidate = work / "candidate.pdf"
        attempts = []
        for zoom in (1.0, 0.94, 0.88, 0.82, 0.75):
            effective_css = baseline + css
            if zoom != 1:
                # Zoom the content, not the page canvas. Chromium propagates the
                # body's background to the canvas, keeping full-bleed edges filled.
                effective_css += f"\nhtml {{ zoom: {zoom}; --glass-print-fit: 1; }}\n"
            _compile_sources(
                [(doc_html, markup)],
                effective_css,
                candidate,
                work,
                print_html=print_html,
                offline=True,
            )
            compiled = index_pdf_document(candidate)
            attempts.append({"zoom": zoom, "page_count": compiled.page_count})
            if compiled.page_count <= budget:
                break
        if compiled.page_count > budget:
            raise PdfError(
                f"Redesign page-budget overflow: {compiled.page_count} pages exceed {budget} after 4 fit passes"
            )
        if sum(p.word_count for p in compiled.pages) <= 0:
            raise PdfError("Redesigned PDF contains no extractable text")
        full_document = pages == all_pages
        out = candidate
        if not full_document:
            members = []
            if pages[0] > 1:
                before_pdf = work / "before.pdf"
                _slice_pdf(path, list(range(1, pages[0])), before_pdf)
                members.append(before_pdf)
            members.append(candidate)
            if pages[-1] < index.page_count:
                after_pdf = work / "after.pdf"
                _slice_pdf(
                    path, list(range(pages[-1] + 1, index.page_count + 1)), after_pdf
                )
                members.append(after_pdf)
            out = work / "out.pdf"
            _merge_pdfs(members, out)
        updated = replace(index_pdf_document(out), path=path)
        units = []
        sources = PdfSources([], {})
        method = "partial_print_redesign"
        if full_document and vault_twin_dir is not None:
            method = "vault_print_redesign"
            manifest_text = (
                json.dumps(
                    {
                        "sources": ["document.html"],
                        "stylesheets": ["print.css"],
                        "method": method,
                    },
                    indent=2,
                )
                + "\n"
            )
            for p, text in (
                (doc_html, markup),
                (print_css, effective_css),
                (manifest, manifest_text),
            ):
                units.append(
                    {
                        "kind": "text_file",
                        "path": str(p),
                        "before_exists": p.exists(),
                        "before_text": p.read_text() if p.exists() else "",
                        "after_exists": True,
                        "after_text": text,
                    }
                )
            # The journal has not published these files yet. Describe the exact
            # single-source binding without exposing a half-published twin.
            sources = PdfSources(
                [doc_html],
                {n: doc_html for n in range(1, updated.page_count + 1)},
                [print_css],
                manifest,
            )
        units.append(
            _artifact_unit(path, path.read_bytes(), out.read_bytes(), root / "blobs")
        )
        _assert_unchanged(path, index.sha256)
        verifications = {
            "method": method,
            "page_count": updated.page_count,
            "pdf_sha256": updated.sha256,
            "fit_attempts": attempts,
            "deai": lint,
            "source_paths": list(map(str, sources.paths)),
            "stylesheets": list(map(str, sources.stylesheets)),
        }
        if not prepare_only:
            originals = {
                Path(u["path"]): (
                    Path(u["path"]).read_bytes() if Path(u["path"]).exists() else None
                )
                for u in units
            }
            written = []
            try:
                for unit in units:
                    destination = Path(unit["path"])
                    value = (
                        unit["after_text"].encode()
                        if unit["kind"] == "text_file"
                        else out.read_bytes()
                    )
                    _atomic_bytes(destination, value)
                    written.append(destination)
            except Exception:
                for destination in reversed(written):
                    if originals[destination] is None:
                        destination.unlink(missing_ok=True)
                    else:
                        _atomic_bytes(destination, originals[destination])
                raise
        return {
            "summary": summary,
            "units": units,
            "index": updated,
            "sources": sources,
            "verifications": verifications,
        }


def apply_orphan_pdf_edit(
    pdf_path: Path,
    operations: list[dict[str, Any]],
    *,
    index: PdfIndex | None = None,
    summary: str = "Edit PDF region",
    prepare_only: bool = False,
    anchor_page: int | None = None,
    vault_twin_dir: Path | None = None,
    print_html: Callable[[Path, Path], None] | None = None,
    rewrite=None,
) -> dict[str, Any]:
    path = Path(pdf_path).resolve()
    index = index or index_pdf_document(path)
    _assert_unchanged(path, index.sha256)
    if not operations:
        raise PdfError("No PDF operations supplied")
    if any(op.get("type") == "redesign_pages" for op in operations):
        if len(operations) != 1:
            raise PdfError("redesign_pages must be the only PDF operation in a plan")
        return apply_orphan_pdf_redesign(
            path,
            operations[0],
            index=index,
            anchor_page=anchor_page,
            vault_twin_dir=vault_twin_dir,
            summary=summary,
            prepare_only=prepare_only,
            print_html=print_html,
            rewrite=rewrite,
        )
    ops = []
    # Resolve selections against their original page even when preceding
    # structural operations have changed that page's current number.
    page_rows = [index.page(p) for p in range(1, index.page_count + 1)]
    for operation in operations:
        op = dict(operation)
        kind = op.get("type")
        if kind in {"delete_pages", "reorder_pages"}:
            numbers = op.get("pages")
            if (
                not isinstance(numbers, list)
                or not numbers
                or any(type(p) is not int for p in numbers)
            ):
                raise PdfError("pages required")
            if kind == "delete_pages":
                if len(set(numbers)) >= len(page_rows):
                    raise PdfError("Cannot delete every page")
                if any(not 1 <= p <= len(page_rows) for p in numbers):
                    raise PdfError("Page out of range")
                page_rows = [
                    row for p, row in enumerate(page_rows, 1) if p not in numbers
                ]
            else:
                if sorted(numbers) != list(range(1, len(page_rows) + 1)):
                    raise PdfError("Reorder must be a complete page permutation")
                page_rows = [page_rows[p - 1] for p in numbers]
            ops.append(op)
            continue
        if kind not in {"replace_rect_text", "add_highlight", "add_callout"}:
            raise PdfError("Unsupported mutation")
        number = op.get("page")
        if type(number) is not int or not 1 <= number <= len(page_rows):
            raise PdfError(f"Page out of range: {number}")
        row = page_rows[number - 1]
        block = row.block(op["block_id"]) if op.get("block_id") else None
        if block:
            op.update(
                {
                    k: v
                    for k, v in block.payload().items()
                    if k not in {"page", "text", "styled_text", "block_id"}
                }
            )
            op["rect_pt"] = dict(
                block.layout_rect_pt if kind == "replace_rect_text" else block.rect_pt
            )
            if kind == "replace_rect_text":
                op["column_blocks"] = [
                    b.payload() for b in row.blocks if b.column_id == block.column_id
                ]
            ops.append(op)
            continue
        has_explicit_rect = "rect_pt" in op or "x" in op
        if not has_explicit_rect:
            op["rect_pt"] = index.selection_rect(row.page, op.get("quote", ""))
        if op.get("type") == "replace_rect_text" and (
            not has_explicit_rect or bool(op.get("quote"))
        ):
            # PDF glyph boxes omit line leading and trailing same-line room.
            # Keep erase_rect_pt tight on the old glyphs while allocating layout
            # leading and same-line horizontal whitespace up to neighboring ink.
            base_rect = (
                dict(op["rect_pt"])
                if isinstance(op.get("rect_pt"), dict)
                else {k: float(op[k]) for k in ("x", "y", "width", "height")}
            )
            left, top = float(base_rect["x"]), float(base_rect["y"])
            width, height = float(base_rect["width"]), float(base_rect["height"])
            right, bottom = left + width, top + height
            op["erase_rect_pt"] = {
                "x": left,
                "y": top,
                "width": width,
                "height": height,
            }
            pad = max(2.0, height * 0.28)
            new_top, new_bottom = (
                max(0.0, top - pad),
                min(row.height_pt, bottom + pad),
            )
            overlapping_lines = [
                line
                for line in row.lines
                if float(line["y"]) < bottom
                and float(line["y"]) + float(line["height"]) > top
                and float(line["x"]) < right
                and float(line["x"]) + float(line["width"]) > left
            ]
            single_line_selection = len(overlapping_lines) <= 1 and height <= 32.0
            new_right = (
                min(
                    row.width_pt - min(36.0, left),
                    max(right + 2.0, row.width_pt - max(36.0, left)),
                )
                if single_line_selection
                else min(row.width_pt, right + 2.0)
            )
            for line in row.lines:
                x, y, w, h = (float(line[k]) for k in ("x", "y", "width", "height"))
                if x < new_right and x + w > left:
                    if y + h <= top + 0.5:
                        new_top = max(new_top, y + h)
                    elif y >= bottom - 0.5:
                        new_bottom = min(new_bottom, y)
                if y < bottom and y + h > top and x >= right - 1.0:
                    new_right = min(new_right, max(right, x - 4.0))
            expanded = {
                "x": left,
                "y": new_top,
                "width": max(width, new_right - left),
                "height": max(height, new_bottom - new_top),
            }
            op["rect_pt"] = expanded
            for k, v in expanded.items():
                op[k] = v
        ops.append(op)
    root = _staging_root(path)
    with tempfile.TemporaryDirectory(prefix="surgery-", dir=root) as name:
        work = Path(name)
        spec = work / "ops.json"
        out = work / "result.pdf"
        current_rows = list(index.pages)
        if (
            index.page_count > 1
            # Legacy Glass records need one native transaction to migrate from
            # document Keywords to page carriers before pages can be separated.
            and not index.metadata.get("legacy_editorial_metadata")
            and shutil.which("pdfseparate")
            and shutil.which("pdfunite")
        ):
            _run(["pdfseparate", str(path), str(work / "orig-%d.pdf")])
            page_files = [
                work / f"orig-{p}.pdf" for p in range(1, index.page_count + 1)
            ]
            native_results = []
            step = 0
            while step < len(ops):
                op = ops[step]
                if op["type"] == "delete_pages":
                    page_files = [
                        p for n, p in enumerate(page_files, 1) if n not in op["pages"]
                    ]
                    current_rows = [
                        row
                        for n, row in enumerate(current_rows, 1)
                        if n not in op["pages"]
                    ]
                    step += 1
                elif op["type"] == "reorder_pages":
                    page_files = [page_files[n - 1] for n in op["pages"]]
                    current_rows = [current_rows[n - 1] for n in op["pages"]]
                    step += 1
                else:
                    # Region edits on different pages commute until the next
                    # structural operation. Keep each page's edit order intact.
                    grouped: dict[int, list[dict[str, Any]]] = {}
                    while step < len(ops) and ops[step]["type"] not in {
                        "delete_pages",
                        "reorder_pages",
                    }:
                        region = ops[step]
                        grouped.setdefault(region["page"], []).append(
                            {**region, "page": 1}
                        )
                        step += 1
                    for number, regions in grouped.items():
                        spec = work / f"ops-{step}-{number}.json"
                        target = work / f"mutated-{step}-{number}.pdf"
                        spec.write_text(json.dumps(regions))
                        native_results.append(
                            _native(
                                "--mutate",
                                str(page_files[number - 1]),
                                "--ops-json",
                                str(spec),
                                "--out",
                                str(target),
                            )
                        )
                        inspected = _verify_pdf_replacements(target, regions)
                        current_rows[number - 1] = (
                            inspected or index_pdf_document(target)
                        ).page(1)
                        page_files[number - 1] = target
            if len(page_files) == 1:
                shutil.copyfile(page_files[0], out)
            else:
                _run(["pdfunite", *map(str, page_files), str(out)])
                out.write_bytes(compact_pdfunite_output(out.read_bytes()))
            final_page_count = len(page_files)
            result = {
                "ok": True,
                "page_count": final_page_count,
                "mutations": native_results,
            }
        else:
            spec.write_text(json.dumps(ops))
            result = _native(
                "--mutate", str(path), "--ops-json", str(spec), "--out", str(out)
            )
            shifted = any(op["type"] in {"delete_pages", "reorder_pages"} for op in ops)
            inspected = _verify_pdf_replacements(out, ops, shifted=shifted)
            if inspected is not None:
                if shifted:
                    current_rows = inspected.pages
                else:
                    inspected_rows = {row.page: row for row in inspected.pages}
                    current_rows = [
                        inspected_rows.get(row.page, row) for row in index.pages
                    ]
            else:
                current_rows = page_rows
            final_page_count = result["page_count"]
        _assert_unchanged(path, index.sha256)
        unit = _artifact_unit(path, path.read_bytes(), out.read_bytes(), root / "blobs")
        result_sha = _sha(out)
        updated_index = PdfIndex(
            path,
            [replace(row, page=n) for n, row in enumerate(current_rows, 1)],
            {"page_count": final_page_count},
            result_sha,
        )
        if not prepare_only:
            _atomic_bytes(path, out.read_bytes())
    return {
        "summary": summary,
        "units": [unit],
        "index": updated_index,
        "verifications": {
            "native": result,
            "security_redaction": False,
            "method": "cover_and_redraw",
            "page_count": final_page_count,
            "pdf_sha256": result_sha,
        },
    }


def _verify_pdf_replacements(
    path: Path, operations: list[dict[str, Any]], *, shifted: bool = False
) -> PdfIndex | None:
    replacements = [op for op in operations if op["type"] == "replace_rect_text"]
    if not replacements:
        return None
    inspected = index_pdf_document(
        path, pages=None if shifted else sorted({op["page"] for op in replacements})
    )
    for op in replacements:
        rows = inspected.pages if shifted else [inspected.page(op["page"])]
        plain = re.sub(r"\*\*(.+?)\*\*", r"\1", op["text"], flags=re.S)
        if not any(_normal(plain) in _normal(row.text) for row in rows):
            raise PdfError("Replacement text is not extractable from result")
    return inspected


def lift_orphan_pdf_to_html(
    pdf_path: Path, *, index: PdfIndex | None = None, css: str | None = None
) -> dict[str, Any]:
    """Create an editable semantic source twin with extracted embedded images.

    Reading order follows PDFKit blocks. Layout reconstruction is deliberately
    explicit in metadata; complex tables require editorial review of the twin.
    """
    path = Path(pdf_path).resolve()
    index = index or index_pdf_document(path)
    _assert_unchanged(path, index.sha256)
    root = path.parent / ".dev/glass/lifted" / (path.stem + "-" + uuid.uuid4().hex[:8])
    root.mkdir(parents=True, exist_ok=False)
    images: dict[int, list[Path]] = {}
    if not shutil.which("pdftohtml"):
        raise PdfError(
            "HTML lift requires installed pdftohtml for embedded image extraction"
        )
    _run(["pdftohtml", "-xml", "-hidden", str(path), str(root / "extracted.xml")])
    xml = ET.parse(root / "extracted.xml")
    for page in xml.findall(".//page"):
        for image in page.findall("image"):
            image_path = Path(image.attrib["src"])
            if not image_path.is_absolute():
                image_path = root / image_path
            if image_path.is_file():
                images.setdefault(int(page.attrib["number"]), []).append(image_path)
    source_paths = []
    for p in index.pages:
        source = root / f"{p.page:03d}-page.html"
        blocks = []
        for i, line in enumerate(p.lines):
            tag = "h1" if i == 0 else "p"
            blocks.append(f"<{tag}>{html.escape(line['text'])}</{tag}>")
        for image in images.get(p.page, []):
            blocks.append(
                f'<figure><img src="{html.escape(image.name)}" alt="Image extracted from page {p.page}"></figure>'
            )
        source.write_text("\n".join(blocks))
        source_paths.append(source)
    style = root / "print.css"
    style.write_text(css or _print_css(path.parent))
    rebuilt = root / "lifted.pdf"
    counts = _compile_sources(
        [(p, p.read_text()) for p in source_paths], style.read_text(), rebuilt, root
    )
    members = []
    next_page = 1
    for p, count in zip(source_paths, counts):
        members.append(
            {"path": str(p), "pages": list(range(next_page, next_page + count))}
        )
        next_page += count
    manifest = path.with_suffix(".glass-sources.json")
    before_manifest = manifest.read_text() if manifest.exists() else ""
    after_manifest = (
        json.dumps(
            {
                "sources": members,
                "stylesheets": [str(style)],
                "method": "semantic_lift",
            },
            indent=2,
        )
        + "\n"
    )
    _assert_unchanged(path, index.sha256)
    unit = _artifact_unit(
        path, path.read_bytes(), rebuilt.read_bytes(), root.parent.parent / "blobs"
    )
    _atomic_bytes(manifest, after_manifest.encode())
    try:
        _atomic_bytes(path, rebuilt.read_bytes())
    except Exception:
        _atomic_bytes(manifest, before_manifest.encode())
        raise
    return {
        "summary": "Lift orphan PDF to editable HTML",
        "units": [
            unit,
            {
                "kind": "text_file",
                "path": str(manifest),
                "before_text": before_manifest,
                "after_text": after_manifest,
            },
        ],
        "verifications": {
            "method": "semantic_lift",
            "layout_reconstructed": True,
            "source_paths": [str(p) for p in source_paths],
            "manifest": str(manifest),
            "images_extracted": sum(map(len, images.values())),
            "pdf_sha256": _sha(path),
        },
    }

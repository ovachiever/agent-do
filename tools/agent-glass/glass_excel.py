#!/usr/bin/env python3
"""Stdlib spreadsheet adapter for Glass (Python 3.11+).

Untouched package parts are retained byte-for-byte. Unsupported formula syntax
is reported, never evaluated as Python or replaced with guessed results. The
mutation gate rejects new or changed errors, touched errors, and all cycles.
Structural edits refuse features whose references cannot yet be safely rewritten.
Wave-2 owns the shared Glass journal, model routing and CLI; this module exposes cell diffs and
an injected ask_handler(question, context) for that integration.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import math
import os
import posixpath
import re
import secrets
import stat
import tempfile
from collections import deque
import threading
import time
import zipfile
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from collections.abc import Set
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, DecimalException, ROUND_HALF_UP, ROUND_DOWN, ROUND_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlparse
from xml.etree import ElementTree as ET

from glass_sprites import resolve_sprite_file

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
MAX_RANGE = 100_000
ADDRESS = r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]*"
REF = re.compile(
    rf"(?:(?P<sheet>'(?:[^']|'')+'|[A-Za-z_][\w.]*)!)?"
    rf"(?:(?P<columns>\$?[A-Za-z]{{1,3}}:\$?[A-Za-z]{{1,3}})|"
    rf"(?P<rows>\$?[1-9][0-9]*:\$?[1-9][0-9]*)|"
    rf"(?P<start>{ADDRESS})(?::(?P<end>{ADDRESS}))?)(?![\w.(])"
)
TOKEN = re.compile(
    rf'\s*(?:(?P<string>"(?:[^"]|"")*")|'
    rf"(?P<ref>{REF.pattern})|(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)|"
    r"(?P<error>\#(?:REF!|DIV/0!|VALUE!|NAME\?|CYCLE!|N/A|NUM!|NULL!))|"
    r"(?P<name>[A-Za-z_][\w.]*)|(?P<op><=|>=|<>|[+*/^=<>(),:%&-]))"
)


def q(name: str) -> str:
    return f"{{{NS}}}{name}"


def address(cell: str) -> tuple[int, int]:
    match = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)", cell)
    if not match:
        raise ValueError(f"Invalid cell: {cell}")
    col = 0
    for char in match[1].upper():
        col = col * 26 + ord(char) - 64
    row = int(match[2])
    if col > 16384 or row > 1048576:
        raise ValueError(f"Cell outside Excel bounds: {cell}")
    return row, col


def coordinate(row: int, col: int) -> str:
    if not 1 <= row <= 1048576 or not 1 <= col <= 16384:
        raise ValueError("Cell outside Excel bounds")
    result = ""
    while col:
        col, rem = divmod(col - 1, 26)
        result = chr(65 + rem) + result
    return f"{result}{row}"


def cells_in_range(value: str) -> list[str]:
    ends = value.split(":")
    if len(ends) > 2:
        raise ValueError("Expected a cell or rectangular range")
    r1, c1 = address(ends[0])
    r2, c2 = address(ends[-1])
    if r2 < r1 or c2 < c1 or (r2 - r1 + 1) * (c2 - c1 + 1) > MAX_RANGE:
        raise ValueError("Reversed or oversized range")
    return [coordinate(r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]


def unquote_sheet(name: str) -> str:
    return name[1:-1].replace("''", "'") if name.startswith("'") else name


def sheet_prefix(name: str) -> str:
    return "'" + name.replace("'", "''") + "'!"


def split_reference(value: str, default_sheet: str) -> tuple[str, str]:
    match = REF.fullmatch(value)
    if not match:
        raise ValueError(f"Invalid reference: {value}")
    sheet = unquote_sheet(match["sheet"]) if match["sheet"] else default_sheet
    region = reference_region(match)
    return sheet, region.replace("$", "").upper()


def reference_region(match):
    return (
        match["columns"]
        or match["rows"]
        or (match["start"] + (":" + match["end"] if match["end"] else ""))
    )


def bounds_in_sheet_range(sheet, region):
    ends = region.replace("$", "").upper().split(":")
    if len(ends) == 2 and all(e.isalpha() for e in ends):
        r1, c1 = address(ends[0] + "1")
        r2, c2 = max(1, sheet.max_row), address(ends[1] + "1")[1]
    elif len(ends) == 2 and all(e.isdigit() for e in ends):
        r1, c1 = address("A" + ends[0])
        r2, c2 = address("A" + ends[1])[0], max(1, sheet.max_column)
    elif len(ends) <= 2:
        r1, c1 = address(ends[0])
        r2, c2 = address(ends[-1])
    else:
        raise ValueError("Invalid range")
    if r2 < r1 or c2 < c1 or (r2 - r1 + 1) * (c2 - c1 + 1) > MAX_RANGE:
        raise ValueError("Reversed or oversized range")
    return r1, c1, r2, c2


def cells_in_sheet_range(sheet, region):
    r1, c1, r2, c2 = bounds_in_sheet_range(sheet, region)
    return [coordinate(r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]


class FormulaError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class IntegrityError(ValueError):
    def __init__(self, diagnostics: list[dict]):
        self.diagnostics = diagnostics
        super().__init__("Workbook mutation rejected: " + json.dumps(diagnostics))


@dataclass
class Cell:
    value: Any = None
    formula: str | None = None
    style: int = 0
    number_format: str = "General"
    format_hint: str = "general"
    kind: str = "n"
    element: ET.Element | None = field(default=None, repr=False)
    raw_text: str | None = field(default=None, repr=False)
    dirty: bool = field(default=False, repr=False)
    cached_value: Any = None


@dataclass
class Sheet:
    name: str
    cells: dict[str, Cell] = field(default_factory=dict)
    merged_ranges: list[str] = field(default_factory=list)
    max_row: int = 0
    max_column: int = 0
    part: str = ""
    root: ET.Element | None = field(default=None, repr=False)

    def bounds(self) -> None:
        points = [address(c) for c in self.cells]
        points += [address(r.split(":")[-1]) for r in self.merged_ranges]
        self.max_row = max((r for r, _ in points), default=0)
        self.max_column = max((c for _, c in points), default=0)


@dataclass
class WorkbookModel:
    path: Path
    sheets: dict[str, Sheet]
    entries: dict[str, bytes] = field(default_factory=dict, repr=False)
    infos: list[zipfile.ZipInfo] = field(default_factory=list, repr=False)
    styles: list[str] = field(default_factory=lambda: ["General"])
    source_digest: str = ""
    date1904: bool = False
    csv_delimiter: str = ","
    zip_comment: bytes = b""
    csv_bom: bool = False
    csv_newline: str = "\r\n"

    @property
    def sheet_names(self) -> list[str]:
        return list(self.sheets)

    def resolve_sheet(self, name: str) -> str:
        return next((s for s in self.sheets if s.casefold() == name.casefold()), name)


BUILTIN_FORMATS = {
    0: "General",
    1: "0",
    2: "0.00",
    3: "#,##0",
    4: "#,##0.00",
    9: "0%",
    10: "0.00%",
    14: "mm-dd-yy",
    15: "d-mmm-yy",
    16: "d-mmm",
    17: "mmm-yy",
    18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM",
    20: "h:mm",
    21: "h:mm:ss",
    22: "m/d/yy h:mm",
    37: "#,##0 ;(#,##0)",
    38: "#,##0 ;[Red](#,##0)",
    45: "mm:ss",
    46: "[h]:mm:ss",
    47: "mmss.0",
    49: "@",
}
for _id in (5, 6, 7, 8, 41, 42, 43, 44):
    BUILTIN_FORMATS[_id] = "$#,##0.00"


def format_hint(fmt: str) -> str:
    if "%" in fmt:
        return "percent"
    if any(symbol in fmt for symbol in ("$", "€", "£", "¥")):
        return "currency"
    stripped = re.sub(r'"[^"]*"|\\.', "", fmt).lower()
    if re.search(r"[ymdhis]", stripped) and fmt != "General":
        return "date"
    return "integer" if fmt in ("0", "#,##0") else "general"


def scalar(text: str | None) -> Any:
    if text is None or text == "":
        return None
    try:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("Non-finite spreadsheet number")
        return int(value) if value.is_integer() else value
    except ValueError:
        return text


def xml_bytes(root: ET.Element, original: bytes = b"") -> bytes:
    # Keep extension prefixes, including those referenced only by mc:Ignorable.
    namespaces = {}
    if original:
        for _, pair in ET.iterparse(io.BytesIO(original), events=("start-ns",)):
            namespaces[pair[0]] = pair[1]
    for prefix, uri in namespaces.items():
        if not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)
    ET.register_namespace("", NS)
    ET.register_namespace("r", REL)
    result = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    # ElementTree omits unused declarations, which can break mc:Ignorable.
    for prefix, uri in namespaces.items():
        marker = ("xmlns:" + prefix if prefix else "xmlns") + "="
        if marker.encode() not in result:
            from xml.sax.saxutils import quoteattr

            offset = result.index(b">", result.index(b"?>") + 2)
            result = (
                result[:offset]
                + f" {marker}{quoteattr(uri)}".encode()
                + result[offset:]
            )
    return result


def load_workbook_model(path: Path) -> WorkbookModel:
    path = Path(path)
    data = path.read_bytes()
    model = WorkbookModel(path, {}, source_digest=hashlib.sha256(data).hexdigest())
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        model.csv_delimiter = "\t" if suffix == ".tsv" else ","
        model.csv_bom = data.startswith(b"\xef\xbb\xbf")
        model.csv_newline = "\r\n" if b"\r\n" in data else "\n"
        sheet = Sheet(path.stem)
        for row, values in enumerate(
            csv.reader(
                io.StringIO(data.decode("utf-8-sig")), delimiter=model.csv_delimiter
            ),
            1,
        ):
            for col, value in enumerate(values, 1):
                cell = Cell(value=value, kind="inlineStr", raw_text=value)
                if value.startswith("="):
                    cell.formula, cell.value = value, None
                elif re.fullmatch(
                    r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[Ee][+-]?\d+)?", value
                ):
                    cell.value, cell.kind = scalar(value), "n"
                sheet.cells[coordinate(row, col)] = cell
        sheet.bounds()
        model.sheets[sheet.name] = sheet
        return model
    if suffix != ".xlsx":
        raise ValueError("Only .xlsx, .csv and .tsv are supported")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        model.infos = archive.infolist()
        if len({i.filename for i in model.infos}) != len(model.infos):
            raise ValueError("Duplicate ZIP entries")
        if sum(i.file_size for i in model.infos) > 256 * 1024 * 1024:
            raise ValueError("Workbook exceeds 256 MiB uncompressed limit")
        model.entries = {i.filename: archive.read(i) for i in model.infos}
        model.zip_comment = archive.comment
    for required in (
        "[Content_Types].xml",
        "xl/workbook.xml",
        "xl/_rels/workbook.xml.rels",
    ):
        ET.fromstring(model.entries[required])
    workbook = ET.fromstring(model.entries["xl/workbook.xml"])
    if workbook.tag != q("workbook"):
        raise ValueError("Unsupported OpenXML namespace")
    props = workbook.find(q("workbookPr"))
    model.date1904 = props is not None and props.get("date1904") in ("1", "true")
    rels = ET.fromstring(model.entries["xl/_rels/workbook.xml.rels"])
    targets = {}
    for rel in rels:
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target", "")
        targets[rel.get("Id")] = posixpath.normpath(
            target.lstrip("/") if target.startswith("/") else "xl/" + target
        )
    strings = []
    if "xl/sharedStrings.xml" in model.entries:
        for si in ET.fromstring(model.entries["xl/sharedStrings.xml"]):
            strings.append("".join(t.text or "" for t in si.iter(q("t"))))
    if "xl/styles.xml" in model.entries:
        styles = ET.fromstring(model.entries["xl/styles.xml"])
        formats = dict(BUILTIN_FORMATS)
        for node in styles.findall(f"{q('numFmts')}/{q('numFmt')}"):
            formats[int(node.get("numFmtId"))] = node.get("formatCode", "General")
        model.styles = [
            formats.get(int(x.get("numFmtId", "0")), "General")
            for x in styles.findall(f"{q('cellXfs')}/{q('xf')}")
        ] or ["General"]
    for node in workbook.find(q("sheets")):
        name = node.get("name")
        if name in model.sheets:
            raise ValueError("Duplicate sheet names")
        part = targets[node.get(f"{{{REL}}}id")]
        root = ET.fromstring(model.entries[part])
        if root.tag != q("worksheet"):
            raise ValueError("Only worksheets are supported for inspection")
        sheet = Sheet(name, part=part, root=root)
        shared = {}
        for element in root.findall(f"{q('sheetData')}/{q('row')}/{q('c')}"):
            coord = element.get("r").upper()
            address(coord)
            kind, style = element.get("t", "n"), int(element.get("s", "0"))
            fmt = model.styles[style] if style < len(model.styles) else "General"
            value = element.findtext(q("v"))
            if kind == "s":
                value = strings[int(value)]
            elif kind == "inlineStr":
                value = "".join(
                    t.text or "" for t in element.findall(f"{q('is')}//{q('t')}")
                )
            elif kind == "b":
                value = value == "1"
            elif kind not in ("str", "e", "d"):
                value = scalar(value)
            f = element.find(q("f"))
            formula = "=" + (f.text or "") if f is not None else None
            if f is not None and f.get("t") == "shared" and f.text:
                shared[f.get("si")] = (coord, formula)
            sheet.cells[coord] = Cell(
                value,
                formula,
                style,
                fmt,
                format_hint(fmt),
                kind,
                element,
                cached_value=value,
            )
        for coord, cell in sheet.cells.items():
            f = cell.element.find(q("f"))
            if f is not None and f.get("t") == "shared" and not f.text:
                base, formula = shared[f.get("si")]
                dr, dc = (
                    address(coord)[0] - address(base)[0],
                    address(coord)[1] - address(base)[1],
                )
                cell.formula = translate_formula(formula, dr, dc)
        sheet.merged_ranges = [
            m.get("ref") for m in root.findall(f"{q('mergeCells')}/{q('mergeCell')}")
        ]
        sheet.bounds()
        model.sheets[name] = sheet
    return model


def formula_tokens(formula: str) -> list[tuple[str, str]]:
    source = formula.removeprefix("=").strip()
    result, pos = [], 0
    while pos < len(source):
        match = TOKEN.match(source, pos)
        if not match:
            raise FormulaError("#NAME?")
        # Nested named groups in the reference expression make lastgroup unsafe.
        kind = next(
            k
            for k in ("string", "ref", "number", "error", "name", "op")
            if match[k] is not None
        )
        result.append((kind, match[kind]))
        pos = match.end()
    return result


def rewrite_refs(formula: str, transform: Callable) -> str:
    # Preserve spacing and string literals; never rewrite an A1 inside "A1".
    parts = re.split(r'("(?:[^"]|"")*")', formula)
    for index in range(0, len(parts), 2):
        parts[index] = re.sub(rf"(?<![\w.]){REF.pattern}", transform, parts[index])
    return "".join(parts)


def translate_formula(formula: str, dr: int, dc: int) -> str:
    def translate(match):
        coords = []
        if match["columns"] or match["rows"]:
            columns = bool(match["columns"])
            for end in reference_region(match).split(":"):
                fixed = end.startswith("$")
                try:
                    if columns:
                        col = address(end + "1")[1] + (0 if fixed else dc)
                        value = coordinate(1, col)[:-1]
                    else:
                        row = int(end.lstrip("$")) + (0 if fixed else dr)
                        value = coordinate(row, 1)[1:]
                except ValueError:
                    return "#REF!"
                coords.append(("$" if fixed else "") + value)
            return (match["sheet"] + "!" if match["sheet"] else "") + ":".join(coords)
        for key in ("start", "end"):
            if not match[key]:
                continue
            cell = match[key]
            row, col = address(cell)
            col_fixed = cell.startswith("$")
            row_fixed = "$" in cell.lstrip("$")
            try:
                new = coordinate(
                    row if row_fixed else row + dr, col if col_fixed else col + dc
                )
            except ValueError:
                return "#REF!"
            letters, digits = re.fullmatch(r"([A-Z]+)(\d+)", new).groups()
            coords.append(
                ("$" if col_fixed else "")
                + letters
                + ("$" if row_fixed else "")
                + digits
            )
        return (match["sheet"] + "!" if match["sheet"] else "") + ":".join(coords)

    return rewrite_refs(formula, translate)


def formula_template(formula: str, origin: str, axis: str) -> str:
    """Normalize copy-relative references, preserving absolute refs and literals."""
    row, col = address(origin)

    def relative(value, base, name):
        offset = value - base
        return "{" + name + (f"{offset:+d}" if offset else "") + "}"

    def transform(match):
        region = reference_region(match)
        parts = []
        for end in region.split(":"):
            if match["columns"]:
                value = (
                    end
                    if axis != "column" or end.startswith("$")
                    else relative(address(end + "1")[1], col, "column")
                )
            elif match["rows"]:
                value = (
                    end
                    if axis != "row" or end.startswith("$")
                    else relative(int(end), row, "row")
                )
            else:
                letters, digits = re.fullmatch(r"(\$?[A-Za-z]+)(\$?\d+)", end).groups()
                if axis == "row" and not digits.startswith("$"):
                    digits = relative(int(digits), row, "row")
                elif axis == "column" and not letters.startswith("$"):
                    letters = relative(address(end)[1], col, "column")
                value = letters + digits
            parts.append(value)
        return (match["sheet"] + "!" if match["sheet"] else "") + ":".join(parts)

    return rewrite_refs(formula, transform)


class Parser:
    """Small Excel expression parser. AST allows lazy IF and IFERROR."""

    def __init__(self, formula: str):
        self.tokens = formula_tokens(formula)
        self.index = 0

    def peek(self) -> str:
        return self.tokens[self.index][1] if self.index < len(self.tokens) else ""

    def take(self) -> tuple[str, str]:
        if self.index >= len(self.tokens):
            raise FormulaError("#VALUE!")
        token = self.tokens[self.index]
        self.index += 1
        return token

    def expect(self, value: str):
        if self.take()[1] != value:
            raise FormulaError("#VALUE!")

    def parse(self):
        result = self.expression()
        if self.index != len(self.tokens):
            raise FormulaError("#VALUE!")
        return result

    def expression(self, minimum=0):
        kind, value = self.take()
        if value in ("+", "-") and kind == "op":
            left = ("unary", value, self.expression(6))
        elif value == "(":
            left = self.expression()
            self.expect(")")
        elif kind == "number":
            left = ("literal", scalar(value))
        elif kind == "string":
            left = ("literal", value[1:-1].replace('""', '"'))
        elif kind in ("ref", "error"):
            left = (kind, value)
        elif kind == "name":
            if value.upper() in ("TRUE", "FALSE") and self.peek() != "(":
                left = ("literal", value.upper() == "TRUE")
            else:
                self.expect("(")
                args = []
                if self.peek() != ")":
                    args.append(self.expression())
                    while self.peek() == ",":
                        self.take()
                        args.append(self.expression())
                self.expect(")")
                left = ("call", value.upper(), args)
        else:
            raise FormulaError("#VALUE!")
        levels = {
            "=": 1,
            "<>": 1,
            "<": 1,
            ">": 1,
            "<=": 1,
            ">=": 1,
            "&": 2,
            "+": 3,
            "-": 3,
            "*": 4,
            "/": 4,
            "^": 5,
            "%": 6,
        }
        while self.peek() in levels and levels[self.peek()] >= minimum:
            op = self.take()[1]
            if op == "%":
                left = ("binary", "/", left, ("literal", 100))
            else:
                left = ("binary", op, left, self.expression(levels[op] + 1))
        return left


@dataclass
class Matrix:
    rows: list[list[Any]]
    _flat: list | None = field(default=None, init=False, repr=False)
    _index: dict | None = field(default=None, init=False, repr=False)
    _matches: dict = field(default_factory=dict, init=False, repr=False)
    _numbers: list | None = field(default=None, init=False, repr=False)

    def flat(self):
        if self._flat is None:
            self._flat = [value for row in self.rows for value in row]
        return self._flat

    def matching(self, criterion):
        op, operand, wildcard = criterion_parts(criterion)
        key = op, operand, wildcard
        if key not in self._matches:
            if op == "=" and not wildcard:
                if self._index is None:
                    self._index = {}
                    for i, value in enumerate(self.flat()):
                        self._index.setdefault(criteria_value(value), set()).add(i)
                found = self._index.get(criteria_value(operand), set())
            else:
                match = criteria_matcher(op, operand, wildcard)
                found = {i for i, v in enumerate(self.flat()) if match(v)}
            self._matches[key] = frozenset(found)
        return self._matches[key]

    def sorted_numbers(self):
        if self._numbers is None:
            self._numbers = sorted(
                v
                for v in self.flat()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            )
        return self._numbers


def criteria_value(value):
    if value is None:
        return ("text", "")
    if isinstance(value, bool):
        return ("bool", value)
    try:
        return ("number", float(value))
    except (ValueError, TypeError):
        return ("text", str(value).casefold())


def criterion_parts(value):
    if not isinstance(value, str):
        return "=", value, False
    match = re.match(r"^(<=|>=|<>|=|<|>)(.*)$", value, re.S)
    op, operand = match.groups() if match else ("=", value)
    return op, operand, any(c in operand for c in "*?~")


def criteria_matcher(op, operand, wildcard):
    if wildcard and op in ("=", "<>"):
        parts, i = [], 0
        while i < len(operand):
            char = operand[i]
            if char == "~" and i + 1 < len(operand) and operand[i + 1] in "*?~":
                i += 1
                parts.append(re.escape(operand[i]))
            else:
                parts.append(
                    ".*" if char == "*" else "." if char == "?" else re.escape(char)
                )
            i += 1
        pattern = re.compile("".join(parts), re.I | re.S)
        return lambda v: (isinstance(v, str) and pattern.fullmatch(v) is not None) == (
            op == "="
        )
    target = criteria_value(operand)

    def match(value):
        candidate = criteria_value(value)
        if op == "=":
            return candidate == target
        if op == "<>":
            return candidate != target
        if candidate[0] != target[0]:
            return False
        a, b = candidate[1], target[1]
        return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]

    return match


class Dependencies(Set):
    """A union of immutable, shared ranges, expanded only for inspection."""

    def __init__(self, parts=()):
        self.parts = tuple(parts)

    @classmethod
    def _from_iterable(cls, values):
        return cls((frozenset(values),))

    def __contains__(self, key):
        return any(key in part for part in self.parts)

    def __iter__(self):
        seen = set()
        for part in self.parts:
            for key in part:
                if key not in seen:
                    seen.add(key)
                    yield key

    def __len__(self):
        return sum(1 for _ in self)


def number(value: Any) -> float:
    if isinstance(value, Matrix):
        raise FormulaError("#VALUE!")
    if value is None or value == "":
        return 0
    try:
        result = float(value)
        if not math.isfinite(result):
            raise FormulaError("#NUM!")
        return result
    except (ValueError, TypeError):
        raise FormulaError("#VALUE!") from None


def logical(value):
    if isinstance(value, str):
        if value.upper() not in ("TRUE", "FALSE"):
            raise FormulaError("#VALUE!")
        return value.upper() == "TRUE"
    return bool(number(value))


class FormulaGraph:
    def __init__(self, model: WorkbookModel):
        self.model = model
        self.edges: dict[tuple[str, str], Dependencies] = {}
        self._reverse = None
        self.ast, self.parse_errors, self.cache = {}, {}, {}
        self.range_cache = {}
        self._range_edges = {}
        self._range_users = {}
        points = {
            n: [(c, *address(c)) for c in sh.cells] for n, sh in model.sheets.items()
        }
        for name, sheet in model.sheets.items():
            for coord, cell in sheet.cells.items():
                key, parts = (name, coord), []
                if cell.formula:
                    try:
                        self.ast[key] = Parser(cell.formula).parse()
                        for kind, token in formula_tokens(cell.formula):
                            if kind != "ref":
                                continue
                            target, region = split_reference(token, name)
                            target = model.resolve_sheet(target)
                            if target not in model.sheets:
                                raise FormulaError("#REF!")
                            range_key = target, region
                            if range_key not in self._range_edges:
                                r1, c1, r2, c2 = bounds_in_sheet_range(
                                    model.sheets[target], region
                                )
                                coords = (
                                    [
                                        c
                                        for c, r, col in points[target]
                                        if r1 <= r <= r2 and c1 <= col <= c2
                                    ]
                                    if (r2 - r1 + 1) * (c2 - c1 + 1) > 512
                                    else cells_in_sheet_range(
                                        model.sheets[target], region
                                    )
                                )
                                self._range_edges[range_key] = frozenset(
                                    (target, c) for c in coords
                                )
                            parts.append(self._range_edges[range_key])
                            self._range_users.setdefault(range_key, set()).add(key)
                    except (FormulaError, ValueError) as error:
                        self.parse_errors[key] = (
                            error.code if isinstance(error, FormulaError) else "#REF!"
                        )
                self.edges[key] = Dependencies(parts)

    @property
    def reverse(self):
        if self._reverse is None:
            parts = {}
            for region, users in self._range_users.items():
                users = frozenset(users)
                for key in self._range_edges[region]:
                    parts.setdefault(key, []).append(users)
            self._reverse = {key: Dependencies(groups) for key, groups in parts.items()}
        return self._reverse

    def evaluate(self, sheet: str, cell: str, active=None) -> Any:
        sheet = self.model.resolve_sheet(sheet)
        key = sheet, cell.replace("$", "").upper()
        if key in self.cache:
            value = self.cache[key]
            if isinstance(value, FormulaError):
                raise value
            return value
        active = set() if active is None else active
        if key in active:
            raise FormulaError("#CYCLE!")
        if sheet not in self.model.sheets:
            raise FormulaError("#REF!")
        value = self.model.sheets[sheet].cells.get(key[1], Cell())
        active.add(key)
        try:
            if key in self.parse_errors:
                raise FormulaError(self.parse_errors[key])
            if value.formula:
                result = self._eval(self.ast[key], sheet, active)
                if isinstance(result, Matrix):
                    raise FormulaError("#VALUE!")
                if result is None:
                    result = 0
            elif value.kind == "e":
                raise FormulaError(str(value.value))
            else:
                result = value.value
            if isinstance(result, (float, complex)) and (
                isinstance(result, complex) or not math.isfinite(result)
            ):
                raise FormulaError("#NUM!")
            self.cache[key] = result
            return result
        except (
            ZeroDivisionError,
            OverflowError,
            ValueError,
            TypeError,
            IndexError,
            DecimalException,
        ) as error:
            failure = FormulaError(
                "#DIV/0!" if isinstance(error, ZeroDivisionError) else "#VALUE!"
            )
            self.cache[key] = failure
            raise failure from None
        except FormulaError as error:
            self.cache[key] = error
            raise
        finally:
            active.remove(key)

    def value(self, sheet: str, cell: str) -> Any:
        try:
            return self.evaluate(sheet, cell)
        except FormulaError as error:
            return error.code
        except RecursionError:
            return "#VALUE!"

    def _eval(self, node, sheet, active):
        kind = node[0]
        if kind == "literal":
            return node[1]
        if kind == "error":
            raise FormulaError(node[1])
        if kind == "ref":
            name, region = split_reference(node[1], sheet)
            name = self.model.resolve_sheet(name)
            if name not in self.model.sheets:
                raise FormulaError("#REF!")
            if ":" not in region:
                return self.evaluate(name, region, active)
            cache_key = name, region
            if cache_key not in self.range_cache:
                target = self.model.sheets[name]
                r1, c1, r2, c2 = bounds_in_sheet_range(target, region)
                rows = []
                for r in range(r1, r2 + 1):
                    row = []
                    for c in range(c1, c2 + 1):
                        coord = coordinate(r, c)
                        row.append(
                            self.evaluate(name, coord, active)
                            if coord in target.cells
                            else None
                        )
                    rows.append(row)
                self.range_cache[cache_key] = Matrix(rows)
            return self.range_cache[cache_key]
        if kind == "unary":
            value = number(self._eval(node[2], sheet, active))
            return value if node[1] == "+" else -value
        if kind == "binary":
            left, right = (
                self._eval(node[2], sheet, active),
                self._eval(node[3], sheet, active),
            )
            op = node[1]
            if op == "&":
                return str(left if left is not None else "") + str(
                    right if right is not None else ""
                )
            if op in ("=", "<>", "<", ">", "<=", ">="):
                left, right = (
                    (0 if left is None else left),
                    (0 if right is None else right),
                )
                if isinstance(left, str) and isinstance(right, str):
                    left, right = left.casefold(), right.casefold()

                # Excel orders numbers before text before logical values.
                def comparable(v):
                    return (
                        2 if isinstance(v, bool) else 1 if isinstance(v, str) else 0,
                        v,
                    )

                a, b = comparable(left), comparable(right)
                return {
                    "=": a == b,
                    "<>": a != b,
                    "<": a < b,
                    ">": a > b,
                    "<=": a <= b,
                    ">=": a >= b,
                }[op]
            a, b = number(left), number(right)
            return {
                "+": lambda: a + b,
                "-": lambda: a - b,
                "*": lambda: a * b,
                "/": lambda: a / b,
                "^": lambda: a**b,
            }[op]()
        name, args = node[1:]
        while name.startswith(("_XLFN.", "_XLWS.")):
            name = name.split(".", 1)[1]
        if name == "IF":
            if len(args) not in (2, 3):
                raise FormulaError("#VALUE!")
            condition = logical(self._eval(args[0], sheet, active))
            return (
                self._eval(args[1], sheet, active)
                if condition
                else self._eval(args[2], sheet, active) if len(args) == 3 else False
            )
        if name in ("IFERROR", "IFNA"):
            if len(args) != 2:
                raise FormulaError("#VALUE!")
            try:
                return self._eval(args[0], sheet, active)
            except (
                FormulaError,
                ZeroDivisionError,
                ValueError,
                TypeError,
                OverflowError,
            ) as error:
                if name == "IFNA" and not (
                    isinstance(error, FormulaError) and error.code == "#N/A"
                ):
                    raise
                return self._eval(args[1], sheet, active)
        if name == "IFS":
            if not args or len(args) % 2:
                raise FormulaError("#VALUE!")
            for condition, value in zip(args[::2], args[1::2]):
                if logical(self._eval(condition, sheet, active)):
                    return self._eval(value, sheet, active)
            raise FormulaError("#N/A")
        if name in ("ISERROR", "ISNA", "ISBLANK", "ISNUMBER", "ISTEXT"):
            if len(args) != 1:
                raise FormulaError("#VALUE!")
            try:
                value = self._eval(args[0], sheet, active)
            except (FormulaError, ZeroDivisionError) as error:
                return name == "ISERROR" or (
                    name == "ISNA"
                    and isinstance(error, FormulaError)
                    and error.code == "#N/A"
                )
            return {
                "ISERROR": False,
                "ISNA": False,
                "ISBLANK": value is None,
                "ISNUMBER": isinstance(value, (int, float))
                and not isinstance(value, bool),
                "ISTEXT": isinstance(value, str),
            }[name]
        values = [self._eval(arg, sheet, active) for arg in args]
        if name in (
            "COUNTIF",
            "COUNTIFS",
            "SUMIF",
            "SUMIFS",
            "AVERAGEIF",
            "AVERAGEIFS",
        ):
            single = name.endswith("IF")
            counting = name.startswith("COUNT")
            range_indices = (
                ([0] if counting else [0, 2])
                if single
                else (
                    range(0, len(values), 2)
                    if counting
                    else [0, *range(1, len(values), 2)]
                )
            )
            for i in range_indices:
                if (
                    i < len(values)
                    and args[i][0] == "ref"
                    and not isinstance(values[i], Matrix)
                ):
                    values[i] = Matrix([[values[i]]])
            if single:
                if len(values) not in ((2,) if counting else (2, 3)):
                    raise FormulaError("#VALUE!")
                pairs = values[:2]
                amounts = values[2] if len(values) == 3 else values[0]
            else:
                pairs = values if counting else values[1:]
                amounts = None if counting else (values[0] if values else None)
                if not pairs or len(pairs) % 2:
                    raise FormulaError("#VALUE!")
            ranges = pairs[::2]
            if any(not isinstance(r, Matrix) for r in ranges):
                raise FormulaError("#VALUE!")

            def shape(m):
                return len(m.rows), len(m.rows[0])

            if any(shape(r) != shape(ranges[0]) for r in ranges):
                raise FormulaError("#VALUE!")
            matches = sorted(
                (r.matching(c) for r, c in zip(ranges, pairs[1::2])), key=len
            )
            found = matches[0]
            for match in matches[1:]:
                found = found & match
            if counting:
                return len(found)
            if not isinstance(amounts, Matrix) or shape(amounts) != shape(ranges[0]):
                raise FormulaError("#VALUE!")
            data = amounts.flat()
            nums = [
                data[i]
                for i in found
                if isinstance(data[i], (int, float)) and not isinstance(data[i], bool)
            ]
            return sum(nums) / len(nums) if name.startswith("AVERAGE") else sum(nums)
        if name == "DATE" and len(values) == 3:
            year, month, day = (int(number(v)) for v in values)
            if 0 <= year < 1900:
                year += 1900
            year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
            value = date(year, month, 1)
            epoch = date(1904, 1, 1) if self.model.date1904 else date(1899, 12, 31)
            serial = (value - epoch).days
            return (
                serial
                + (not self.model.date1904 and value >= date(1900, 3, 1))
                + day
                - 1
            )
        if name in ("YEAR", "MONTH", "DAY") and len(values) == 1:
            serial = math.floor(number(values[0]))
            if not self.model.date1904 and serial == 60:
                return {"YEAR": 1900, "MONTH": 2, "DAY": 29}[name]
            epoch = date(1904, 1, 1) if self.model.date1904 else date(1899, 12, 31)
            value = epoch + timedelta(
                days=serial - (not self.model.date1904 and serial > 60)
            )
            return {"YEAR": value.year, "MONTH": value.month, "DAY": value.day}[name]
        if name in ("ROUNDDOWN", "ROUNDUP") and len(values) == 2:
            rounding = ROUND_DOWN if name == "ROUNDDOWN" else ROUND_UP
            return float(
                Decimal(str(number(values[0]))).quantize(
                    Decimal(1).scaleb(-int(number(values[1]))), rounding=rounding
                )
            )
        if name == "INT" and len(values) == 1:
            return math.floor(number(values[0]))
        if name == "MOD" and len(values) == 2:
            return number(values[0]) % number(values[1])
        if name in ("RANK", "RANK.EQ") and len(values) in (2, 3):
            value = number(values[0])
            matrix = (
                values[1] if isinstance(values[1], Matrix) else Matrix([[values[1]]])
            )
            nums = matrix.sorted_numbers()
            index = bisect_left(nums, value)
            if index == len(nums) or nums[index] != value:
                raise FormulaError("#N/A")
            ascending = len(values) == 3 and number(values[2]) != 0
            return 1 + (index if ascending else len(nums) - bisect_right(nums, value))
        if name == "HYPERLINK" and len(values) in (1, 2):
            return values[-1]
        if name == "NOT" and len(values) == 1:
            return not logical(values[0])
        if name in ("LEN", "TRIM", "LOWER", "UPPER", "LEFT", "RIGHT", "MID"):
            valid = len(values) in (
                (1, 2) if name in ("LEFT", "RIGHT") else (3,) if name == "MID" else (1,)
            )
            if not valid:
                raise FormulaError("#VALUE!")
            value = values[0]
            text = "" if value is None else str(value)
            if name == "LEN":
                return len(text)
            if name == "TRIM":
                return " ".join(part for part in text.split(" ") if part)
            if name == "LOWER":
                return text.lower()
            if name == "UPPER":
                return text.upper()
            count = int(number(values[-1])) if len(values) > 1 else 1
            if count < 0:
                raise FormulaError("#VALUE!")
            if name == "LEFT":
                return text[:count]
            if name == "RIGHT":
                return text[-count:] if count else ""
            start = int(number(values[1]))
            if start < 1:
                raise FormulaError("#VALUE!")
            return text[start - 1 : start - 1 + count]
        flat = [
            v
            for item in values
            for v in (item.flat() if isinstance(item, Matrix) else [item])
        ]
        if name in ("AND", "OR"):
            booleans = []
            for arg, value in zip(args, values):
                if isinstance(value, Matrix):
                    booleans.extend(
                        logical(v)
                        for v in value.flat()
                        if isinstance(v, (int, float, bool))
                    )
                elif arg[0] != "ref" or (
                    value is not None and not isinstance(value, str)
                ):
                    booleans.append(logical(value))
            if not booleans:
                raise FormulaError("#VALUE!")
            return all(booleans) if name == "AND" else any(booleans)
        nums = []
        for index, value in enumerate(
            values
            if name in ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA")
            else []
        ):
            if isinstance(value, Matrix):
                nums.extend(
                    v
                    for v in value.flat()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                )
            elif value is not None:
                if args[index][0] == "ref" and (isinstance(value, (str, bool))):
                    continue
                try:
                    nums.append(number(value))
                except FormulaError:
                    if name not in ("COUNT", "COUNTA"):
                        raise
        if name in ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA"):
            if not values:
                raise FormulaError("#VALUE!")
            if name == "SUM":
                return sum(nums)
            if name == "AVERAGE":
                return sum(nums) / len(nums)
            if name == "MIN":
                return min(nums, default=0)
            if name == "MAX":
                return max(nums, default=0)
            return len(nums) if name == "COUNT" else sum(v is not None for v in flat)
        if name == "ABS" and len(values) == 1:
            return abs(number(values[0]))
        if name == "ROUND" and len(values) == 2:
            digits = int(number(values[1]))
            if abs(digits) > 300:
                raise FormulaError("#NUM!")
            return float(
                Decimal(str(number(values[0]))).quantize(
                    Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP
                )
            )
        if name == "SUMPRODUCT" and values:
            matrices = [v.rows if isinstance(v, Matrix) else [[v]] for v in values]
            shape = [(len(m), [len(r) for r in m]) for m in matrices]
            if any(s != shape[0] for s in shape):
                raise FormulaError("#VALUE!")
            arrays = [
                [
                    v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
                    for r in m
                    for v in r
                ]
                for m in matrices
            ]
            return sum(math.prod(group) for group in zip(*arrays))
        if name == "NPV" and len(values) >= 2:
            rate = number(values[0])
            cash = [
                v
                for item in values[1:]
                for v in (item.flat() if isinstance(item, Matrix) else [item])
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            ]
            return sum(v / (1 + rate) ** i for i, v in enumerate(cash, 1))
        if name == "INDEX" and len(values) in (2, 3) and isinstance(values[0], Matrix):
            rows = values[0].rows
            row = int(number(values[1]))
            col = int(number(values[2])) if len(values) == 3 else 1
            if len(rows) == 1 and len(values) == 2:
                col, row = row, 1
            if row < 1 or col < 1 or row > len(rows) or col > len(rows[0]):
                raise FormulaError("#REF!")
            return rows[row - 1][col - 1]
        if name == "MATCH" and len(values) in (2, 3) and isinstance(values[1], Matrix):
            matrix = values[1]
            if len(matrix.rows) > 1 and len(matrix.rows[0]) > 1:
                raise FormulaError("#N/A")
            target, candidates = values[0], matrix.flat()
            mode = int(number(values[2])) if len(values) == 3 else 1
            if mode not in (-1, 0, 1):
                raise FormulaError("#VALUE!")

            def normalize(v):
                return v.casefold() if isinstance(v, str) else v

            target = normalize(target)
            found = None
            for i, v in enumerate(candidates, 1):
                v = normalize(v)
                if mode == 0 and v == target:
                    return i
                same_type = type(v) is type(target) or (
                    type(v) in (int, float) and type(target) in (int, float)
                )
                if mode and same_type and (v <= target if mode == 1 else v >= target):
                    found = i
            if found is not None:
                return found
            raise FormulaError("#N/A")
        if name in (
            "SUMPRODUCT",
            "NPV",
            "INDEX",
            "MATCH",
            "ABS",
            "ROUND",
            "DATE",
            "YEAR",
            "MONTH",
            "DAY",
            "ROUNDDOWN",
            "ROUNDUP",
            "INT",
            "MOD",
            "RANK",
            "RANK.EQ",
            "HYPERLINK",
            "NOT",
        ):
            raise FormulaError("#VALUE!")
        raise FormulaError("#NAME?")

    def describe(self, key):
        sheet, coord = key
        cell = (
            self.model.sheets[sheet].cells.get(coord, Cell())
            if sheet in self.model.sheets
            else Cell()
        )
        label = (
            self.model.sheets[sheet].cells.get(f"A{address(coord)[0]}", Cell()).value
            if sheet in self.model.sheets
            else None
        )
        description = {
            "sheet": sheet,
            "cell": coord,
            "label": label,
            "formula": cell.formula,
            "value": self.value(sheet, coord),
        }
        # Presentation only: evaluation and mutation integrity remain authoritative.
        if (
            cell.formula
            and description["value"] == "#NAME?"
            and cell.cached_value not in (None, "")
            and cell.kind != "e"
            and not (
                isinstance(cell.cached_value, str)
                and re.fullmatch(
                    r"#(?:REF!|DIV/0!|VALUE!|NAME\?|CYCLE!|N/A|NUM!|NULL!|SPILL!|CALC!|GETTING_DATA|BUSY!|FIELD!|BLOCKED!|UNKNOWN!|CONNECT!)",
                    cell.cached_value,
                )
            )
        ):
            description["value"] = cell.cached_value
            description["evaluator_note"] = "#NAME?"
        return description

    def trace_keys(self, selection, table, transitive=False, sheet=None):
        name, region = split_reference(selection, sheet or self.model.sheet_names[0])
        name = self.model.resolve_sheet(name)
        roots = {
            (name, c) for c in cells_in_sheet_range(self.model.sheets[name], region)
        }
        found, pending, visited_parts = set(), list(roots), set()
        while pending:
            key = pending.pop()
            dependencies = table.get(key, ())
            parts = (
                dependencies.parts
                if isinstance(dependencies, Dependencies)
                else (dependencies,)
            )
            for part in parts:
                if id(part) in visited_parts:
                    continue
                visited_parts.add(id(part))
                for target in part:
                    if target not in found and target not in roots:
                        found.add(target)
                        if transitive:
                            pending.append(target)
        return found

    def _trace(self, selection: str, table: dict, transitive: bool, sheet: str | None):
        return [
            self.describe(key)
            for key in sorted(self.trace_keys(selection, table, transitive, sheet))
        ]

    def precedents(self, selection: str, transitive=False, sheet=None):
        return self._trace(selection, self.edges, transitive, sheet)

    def dependents(self, selection: str, transitive=False, sheet=None):
        return self._trace(selection, self.reverse, transitive, sheet)

    def cycles(self):
        # Iterative DFS keeps graph cycle detection independent of Python's stack.
        colors, cycles = {}, set()
        formula_keys = set(self.ast) | set(self.parse_errors)
        formula_ranges = {
            id(part): part & formula_keys for part in self._range_edges.values()
        }
        adjacency = {
            key: set().union(
                *(formula_ranges[id(part)] for part in self.edges[key].parts)
            )
            for key in formula_keys
        }
        for root in adjacency:
            if colors.get(root):
                continue
            path, positions = [root], {root: 0}
            stack = [(root, iter(sorted(adjacency.get(root, set()))))]
            colors[root] = 1
            while stack:
                node, children = stack[-1]
                child = next(children, None)
                if child is None:
                    colors[node] = 2
                    stack.pop()
                    positions.pop(node)
                    path.pop()
                elif colors.get(child) == 1:
                    cycles.update(path[positions[child] :])
                elif not colors.get(child):
                    colors[child] = 1
                    positions[child] = len(path)
                    path.append(child)
                    stack.append((child, iter(sorted(adjacency.get(child, set())))))
        return sorted(cycles)


def verify_workbook_integrity(model: WorkbookModel | Path, *, graph=None) -> dict:
    model = load_workbook_model(model) if isinstance(model, (Path, str)) else model
    graph = graph or FormulaGraph(model)
    errors = {(sheet, cell): "#CYCLE!" for sheet, cell in graph.cycles()}
    for name, sheet in model.sheets.items():
        for coord, cell in sheet.cells.items():
            if cell.formula or cell.kind == "e":
                try:
                    graph.evaluate(name, coord)
                except FormulaError as error:
                    errors.setdefault((name, coord), error.code)
                except RecursionError:
                    errors.setdefault((name, coord), "#VALUE!")
    diagnostics = [
        {"sheet": s, "cell": c, "error": e} for (s, c), e in sorted(errors.items())
    ]
    return {"ok": not diagnostics, "errors": diagnostics}


def verify_workbook_delta(model, baseline_errors, mutated=()):
    """Audit truth stays full; admission permits only untouched, unchanged errors."""
    integrity = verify_workbook_integrity(model)
    baseline = {(e["sheet"], e["cell"]): e["error"] for e in baseline_errors}
    mutated = set(mutated)
    errors = [
        e
        for e in integrity["errors"]
        if e["error"] == "#CYCLE!"
        or (e["sheet"], e["cell"]) in mutated
        or baseline.get((e["sheet"], e["cell"])) != e["error"]
    ]
    return {"ok": not errors, "errors": errors, "audit": integrity}


def _sheet_name(model, name, *, existing=False):
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 31
        or re.search(r"[\\/*?:\[\]]", name)
        or name.startswith("'")
        or name.endswith("'")
    ):
        raise ValueError("Invalid sheet name")
    if existing:
        if name not in model.sheets:
            raise ValueError(f"Unknown sheet: {name}")
    elif name.casefold() in {n.casefold() for n in model.sheets}:
        raise ValueError("Sheet name already exists")


def _set_cell(model, op):
    name, coord = op["sheet"], op["cell"].upper().replace("$", "")
    _sheet_name(model, name, existing=True)
    address(coord)
    sheet = model.sheets[name]
    for merged in sheet.merged_ranges:
        if coord in cells_in_range(merged) and coord != merged.split(":")[0]:
            raise ValueError("Only the top-left cell of a merged range is editable")
    if "value" not in op and "formula" not in op and "number_format" not in op:
        raise ValueError("set_cell requires value, formula or number_format")
    old = sheet.cells.get(coord, Cell())
    if old.element is not None:
        f = old.element.find(q("f"))
        if f is not None and f.get("t") not in (None, "normal", "shared"):
            raise ValueError("Array and data-table formula edits are unsupported")
    cell = copy.deepcopy(old)
    cell.dirty = True
    if "value" in op or "formula" in op:
        formula = op.get("formula")
        if formula is not None:
            if not isinstance(formula, str) or not formula.strip().startswith("="):
                raise ValueError("Formula must begin with =")
            cell.formula, cell.value, cell.kind = formula, None, "n"
        else:
            value = op.get("value")
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise ValueError("Cell value must be a scalar")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Non-finite cell value")
            cell.value, cell.formula = value, None
            cell.kind = (
                "b"
                if isinstance(value, bool)
                else "inlineStr" if isinstance(value, str) else "n"
            )
            if not model.entries and isinstance(value, (str, bool)):
                if isinstance(value, bool):
                    raise ValueError(
                        "CSV/TSV cannot preserve boolean types; use text or numbers"
                    )
                if value.startswith("=") or re.fullmatch(
                    r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[Ee][+-]?\d+)?", value
                ):
                    raise ValueError(
                        "CSV/TSV cannot distinguish this text from a formula or number"
                    )
        cell.raw_text = None
    if "number_format" in op:
        fmt = op["number_format"]
        if not isinstance(fmt, str) or not fmt or len(fmt) > 255:
            raise ValueError("Invalid number format")
        if not model.entries:
            raise ValueError("CSV/TSV cannot store number formats")
        cell.number_format, cell.format_hint = fmt, format_hint(fmt)
    sheet.cells[coord] = cell


def _structural_guard(model):
    # Preserve these parts losslessly, but do not silently leave stale references.
    unsupported = (
        "xl/charts/",
        "xl/tables/",
        "xl/pivot",
        "xl/externalLinks/",
        "xl/drawings/",
        "xl/calcChain",
    )
    if any(p.startswith(unsupported) for p in model.entries):
        raise ValueError(
            "Structural edits with charts, tables, pivots, drawings, external links or a calculation chain are unsupported"
        )
    for sheet in model.sheets.values():
        if sheet.root is not None:
            for tag in (
                "conditionalFormatting",
                "dataValidations",
                "hyperlinks",
                "extLst",
            ):
                if sheet.root.find(q(tag)) is not None:
                    raise ValueError(f"Structural edits with {tag} are unsupported")
            for f in sheet.root.iter(q("f")):
                if f.get("t") not in (None, "normal", "shared"):
                    raise ValueError(
                        "Structural edits with array or data-table formulas are unsupported"
                    )


def _transform_rows(region, start, count, delete):
    ends = region.split(":")
    if all(end.lstrip("$").isalpha() for end in ends):
        return region
    whole_rows = all(end.lstrip("$").isdigit() for end in ends)
    if whole_rows:
        shifted = _transform_rows(
            ":".join("A" + end for end in ends), start, count, delete
        )
        return shifted.replace("A", "") if shifted != "#REF!" else shifted
    transformed = []
    if len(ends) == 2 and delete:
        first, last = address(ends[0])[0], address(ends[1])[0]
        survivors = (
            first if first < start or first >= start + count else start + count,
            last if last < start or last >= start + count else start - 1,
        )
        if survivors[0] > survivors[1]:
            return "#REF!"
        ends = [re.sub(r"\d+$", str(row), end) for end, row in zip(ends, survivors)]
    for end in ends:
        row, _ = address(end)
        if delete and start <= row < start + count:
            return "#REF!"
        shifted = (
            row - count
            if delete and row >= start + count
            else row + count if not delete and row >= start else row
        )
        if shifted > 1048576:
            raise ValueError("Row insertion exceeds Excel bounds")
        transformed.append(re.sub(r"\d+$", str(shifted), end))
    return ":".join(transformed)


def _structural(model, op):
    _structural_guard(model)
    kind, name = op["op"], op["sheet"]
    if not model.entries and kind in ("add_sheet", "delete_sheet", "rename_sheet"):
        raise ValueError("CSV/TSV contains exactly one sheet")
    wb = ET.fromstring(model.entries["xl/workbook.xml"]) if model.entries else None
    sheets_node = wb.find(q("sheets")) if wb is not None else None
    if kind == "add_sheet":
        _sheet_name(model, name)
        used = {s.part for s in model.sheets.values()} | set(model.entries)
        index = 1
        while f"xl/worksheets/sheet{index}.xml" in used:
            index += 1
        part = f"xl/worksheets/sheet{index}.xml"
        root = ET.Element(q("worksheet"))
        ET.SubElement(root, q("sheetData"))
        model.sheets[name] = Sheet(name, part=part, root=root)
        rels = ET.fromstring(model.entries["xl/_rels/workbook.xml.rels"])
        rid = "rIdGlass1"
        while rid in {r.get("Id") for r in rels}:
            rid += "x"
        ET.SubElement(
            rels,
            f"{{{PKG}}}Relationship",
            Id=rid,
            Type=REL + "/worksheet",
            Target=part[3:],
        )
        sheet_id = max((int(s.get("sheetId")) for s in sheets_node), default=0) + 1
        ET.SubElement(
            sheets_node,
            q("sheet"),
            {"name": name, "sheetId": str(sheet_id), f"{{{REL}}}id": rid},
        )
        types = ET.fromstring(model.entries["[Content_Types].xml"])
        ET.SubElement(
            types,
            f"{{{CT}}}Override",
            PartName="/" + part,
            ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
        )
        model.entries["xl/_rels/workbook.xml.rels"] = xml_bytes(
            rels, model.entries["xl/_rels/workbook.xml.rels"]
        )
        model.entries["[Content_Types].xml"] = xml_bytes(
            types, model.entries["[Content_Types].xml"]
        )
    else:
        _sheet_name(model, name, existing=True)
        if kind == "rename_sheet":
            new = op["new_name"]
            _sheet_name(model, new)
            model.sheets = {new if n == name else n: s for n, s in model.sheets.items()}
            model.sheets[new].name = new
            for node in sheets_node:
                if node.get("name") == name:
                    node.set("name", new)
        elif kind == "delete_sheet":
            if len(model.sheets) == 1:
                raise ValueError("Cannot delete the last sheet")
            index = model.sheet_names.index(name)
            node = list(sheets_node)[index]
            rid = node.get(f"{{{REL}}}id")
            sheets_node.remove(node)
            part = model.sheets.pop(name).part
            model.entries.pop(part, None)
            rels = ET.fromstring(model.entries["xl/_rels/workbook.xml.rels"])
            for rel in list(rels):
                if rel.get("Id") == rid:
                    rels.remove(rel)
            types = ET.fromstring(model.entries["[Content_Types].xml"])
            for t in list(types):
                if t.get("PartName") == "/" + part:
                    types.remove(t)
            model.entries["xl/_rels/workbook.xml.rels"] = xml_bytes(
                rels, model.entries["xl/_rels/workbook.xml.rels"]
            )
            model.entries["[Content_Types].xml"] = xml_bytes(
                types, model.entries["[Content_Types].xml"]
            )
            defined = wb.find(q("definedNames"))
            if defined is not None:
                for d in list(defined):
                    scope = d.get("localSheetId")
                    if scope is not None and int(scope) == index:
                        defined.remove(d)
                    elif scope is not None and int(scope) > index:
                        d.set("localSheetId", str(int(scope) - 1))
            for view in wb.findall(f"{q('bookViews')}/{q('workbookView')}"):
                for attr in ("activeTab", "firstSheet"):
                    if view.get(attr) is not None:
                        old = int(view.get(attr))
                        view.set(
                            attr,
                            str(
                                max(0, min(old - (old > index), len(model.sheets) - 1))
                            ),
                        )
        else:
            start, count = op.get("start", op.get("row")), op.get("count", 1)
            if (
                type(start) is not int
                or type(count) is not int
                or start < 1
                or count < 1
                or start + count - 1 > 1048576
            ):
                raise ValueError(
                    "Rows require a positive start and count within Excel bounds"
                )
            delete = kind == "delete_rows"
            sheet = model.sheets[name]
            shifted = {}
            for coord, cell in sheet.cells.items():
                new = _transform_rows(coord, start, count, delete)
                if new != "#REF!":
                    shifted[new] = cell
            sheet.cells = shifted
            sheet.merged_ranges = [
                new
                for r in sheet.merged_ranges
                if (new := _transform_rows(r, start, count, delete)) != "#REF!"
            ]
            if sheet.root is not None:
                for row in list(sheet.root.find(q("sheetData"))):
                    new = _transform_rows("A" + row.get("r"), start, count, delete)
                    if new == "#REF!":
                        sheet.root.find(q("sheetData")).remove(row)
                    else:
                        row.set("r", str(address(new)[0]))
                for node in sheet.root.iter():
                    if node.tag in (q("autoFilter"),):
                        new = _transform_rows(node.get("ref"), start, count, delete)
                        if new == "#REF!":
                            raise ValueError(
                                "Deleting an entire auto-filter range is unsupported"
                            )
                        node.set("ref", new)
                    for attr in ("topLeftCell", "activeCell", "sqref"):
                        if node.get(attr):
                            updated = [
                                _transform_rows(r, start, count, delete)
                                for r in node.get(attr).split()
                            ]
                            node.set(
                                attr,
                                " ".join(r if r != "#REF!" else "A1" for r in updated),
                            )

        def rewrite(formula, owner):
            def transform(match):
                target = unquote_sheet(match["sheet"]) if match["sheet"] else owner
                if target.casefold() != name.casefold():
                    return match[0]
                region = reference_region(match)
                if kind == "rename_sheet":
                    return (
                        sheet_prefix(op["new_name"]) + region
                        if match["sheet"]
                        else region
                    )
                if kind == "delete_sheet":
                    return "#REF!"
                new = _transform_rows(region, start, count, delete)
                return (
                    match["sheet"] + "!" if match["sheet"] and new != "#REF!" else ""
                ) + new

            return rewrite_refs(formula, transform)

        for owner, sheet in model.sheets.items():
            for cell in sheet.cells.values():
                if cell.formula:
                    rewritten = rewrite(cell.formula, owner)
                    cell.dirty = cell.dirty or rewritten != cell.formula
                    cell.formula = rewritten
        if wb is not None:
            for defined in wb.findall(f"{q('definedNames')}/{q('definedName')}"):
                owner = model.sheet_names[int(defined.get("localSheetId", "0"))]
                defined.text = rewrite(defined.text or "", owner)
                if "#REF!" in defined.text:
                    raise ValueError("Structural edit would invalidate a defined name")
    if wb is not None:
        model.entries["xl/workbook.xml"] = xml_bytes(
            wb, model.entries["xl/workbook.xml"]
        )


def _apply_ops(model, ops):
    if not isinstance(ops, list) or len(ops) > 10000:
        raise ValueError("ops must be a list of at most 10000 operations")
    for sheet in model.sheets.values():
        if sheet.root is not None:
            for f in sheet.root.iter(q("f")):
                if f.get("t") not in (None, "normal", "shared"):
                    raise ValueError(
                        "Mutations with array or data-table formulas are unsupported"
                    )
    for op in ops:
        if not isinstance(op, dict):
            raise ValueError("Each operation must be an object")
        kind = op.get("op")
        if kind == "set_cell":
            _set_cell(model, op)
        elif kind == "set_range":
            coords = cells_in_range(op["range"])
            values = op["values_2d"]
            first, last = address(coords[0]), address(coords[-1])
            height, width = last[0] - first[0] + 1, last[1] - first[1] + 1
            if (
                not isinstance(values, list)
                or len(values) != height
                or any(not isinstance(r, list) or len(r) != width for r in values)
            ):
                raise ValueError("values_2d must exactly match the range dimensions")
            for coord, value in zip(coords, [v for row in values for v in row]):
                _set_cell(
                    model,
                    {
                        "sheet": op["sheet"],
                        "cell": coord,
                        (
                            "formula"
                            if isinstance(value, str) and value.startswith("=")
                            else "value"
                        ): value,
                    },
                )
        elif kind in (
            "add_sheet",
            "rename_sheet",
            "delete_sheet",
            "insert_rows",
            "delete_rows",
        ):
            _structural(model, op)
        else:
            raise ValueError(f"Unknown operation: {kind}")
    for sheet in model.sheets.values():
        sheet.bounds()


def _ensure_style(model, cell):
    if (
        cell.style < len(model.styles)
        and model.styles[cell.style] == cell.number_format
    ):
        return
    if "xl/styles.xml" not in model.entries:
        raise ValueError(
            "Adding styles to a workbook without a styles part is unsupported"
        )
    original = model.entries["xl/styles.xml"]
    root = ET.fromstring(original)
    xfs = root.find(q("cellXfs"))
    if xfs is None:
        raise ValueError("Workbook has no cellXfs")
    formats = root.find(q("numFmts"))
    if formats is None:
        formats = ET.Element(q("numFmts"))
        root.insert(0, formats)
    fmt_id = next(
        (
            int(n.get("numFmtId"))
            for n in formats
            if n.get("formatCode") == cell.number_format
        ),
        None,
    )
    if fmt_id is None:
        fmt_id = max([163] + [int(n.get("numFmtId")) for n in formats]) + 1
        ET.SubElement(
            formats, q("numFmt"), numFmtId=str(fmt_id), formatCode=cell.number_format
        )
        formats.set("count", str(len(formats)))
    xf = copy.deepcopy(list(xfs)[cell.style])
    xf.set("numFmtId", str(fmt_id))
    xf.set("applyNumberFormat", "1")
    xfs.append(xf)
    cell.style = len(xfs) - 1
    xfs.set("count", str(len(xfs)))
    model.styles.append(cell.number_format)
    model.entries["xl/styles.xml"] = xml_bytes(root, original)


def _cell_element(coord, cell):
    node = (
        copy.deepcopy(cell.element) if cell.element is not None else ET.Element(q("c"))
    )
    node.set("r", coord)
    if not cell.dirty and cell.element is not None:
        return node
    if cell.style:
        node.set("s", str(cell.style))
    for child in list(node):
        if child.tag in (q("v"), q("f"), q("is")):
            node.remove(child)
    node.attrib.pop("t", None)
    value = cell.value
    children = []
    if cell.formula:
        f = ET.Element(q("f"))
        f.text = cell.formula.removeprefix("=")
        children.append(f)
    if isinstance(value, str):
        if cell.formula or cell.kind == "e":
            node.set("t", "e" if cell.kind == "e" else "str")
            v = ET.Element(q("v"))
            v.text = value
            children.append(v)
        else:
            node.set("t", "inlineStr")
            inline = ET.Element(q("is"))
            ET.SubElement(
                inline,
                q("t"),
                {"{http://www.w3.org/XML/1998/namespace}space": "preserve"},
            ).text = value
            children.append(inline)
    elif value is not None:
        v = ET.Element(q("v"))
        if isinstance(value, bool):
            node.set("t", "b")
            v.text = "1" if value else "0"
        else:
            v.text = str(value)
        children.append(v)
    for i, child in enumerate(children):
        node.insert(i, child)
    return node


def _render(model, before):
    graph = FormulaGraph(model)
    for name, sheet in model.sheets.items():
        for coord, cell in sheet.cells.items():
            if cell.formula:
                try:
                    calculated = graph.evaluate(name, coord)
                except FormulaError:
                    # The delta gate already admitted this unchanged legacy error.
                    # Preserve its original cached value and XML representation.
                    continue
                cell.dirty = cell.dirty or calculated != cell.value
                cell.value = calculated
                cell.kind = (
                    "b"
                    if isinstance(cell.value, bool)
                    else "str" if isinstance(cell.value, str) else "n"
                )
    if not model.entries:
        stream = io.StringIO(newline="")
        sheet = next(iter(model.sheets.values()))
        if sheet.max_row * sheet.max_column > MAX_RANGE:
            raise ValueError("CSV export exceeds cell limit")
        writer = csv.writer(
            stream, delimiter=model.csv_delimiter, lineterminator=model.csv_newline
        )
        for row in range(1, sheet.max_row + 1):
            values = []
            for col in range(1, sheet.max_column + 1):
                cell = sheet.cells.get(coordinate(row, col), Cell())
                values.append(
                    cell.raw_text
                    if cell.raw_text is not None
                    else (
                        cell.formula
                        if cell.formula is not None
                        else cell.value if cell.value is not None else ""
                    )
                )
            writer.writerow(values)
        return (b"\xef\xbb\xbf" if model.csv_bom else b"") + stream.getvalue().encode(
            "utf-8"
        )
    # A changed dependency graph invalidates Excel's optional calculation chain.
    if "xl/calcChain.xml" in model.entries:
        model.entries.pop("xl/calcChain.xml")
        for part, attr, value in (
            ("xl/_rels/workbook.xml.rels", "Type", REL + "/calcChain"),
            ("[Content_Types].xml", "PartName", "/xl/calcChain.xml"),
        ):
            root = ET.fromstring(model.entries[part])
            for node in list(root):
                if node.get(attr) == value:
                    root.remove(node)
            model.entries[part] = xml_bytes(root, model.entries[part])
    for name, sheet in model.sheets.items():
        previous = next(
            (s for s in before.sheets.values() if s.part == sheet.part), None
        )
        if (
            previous
            and set(sheet.cells) == set(previous.cells)
            and all(_same_cell(c, previous.cells[k]) for k, c in sheet.cells.items())
            and ET.tostring(sheet.root) == ET.tostring(previous.root)
            and sheet.merged_ranges == previous.merged_ranges
        ):
            continue
        root = sheet.root
        data = root.find(q("sheetData"))
        rows = {int(r.get("r")): r for r in data}
        for row in list(data):
            for c in list(row):
                if c.tag == q("c"):
                    row.remove(c)
            row.attrib.pop("spans", None)
        for coord, cell in sorted(
            sheet.cells.items(), key=lambda pair: address(pair[0])
        ):
            row, _ = address(coord)
            if row not in rows:
                rows[row] = ET.Element(q("row"), r=str(row))
            _ensure_style(model, cell)
            old = previous.cells.get(coord) if previous else None
            if old is not None and _same_cell(cell, old) and cell.element is not None:
                node = copy.deepcopy(cell.element)
            else:
                node = _cell_element(coord, cell)
            # Shared formulas must be expanded together if any member changes.
            f = node.find(q("f"))
            if f is not None and f.get("t") == "shared":
                f.attrib.clear()
                f.text = cell.formula.removeprefix("=")
            rows[row].append(node)
        data[:] = [rows[r] for r in sorted(rows)]
        dimension = root.find(q("dimension"))
        if dimension is not None:
            dimension.set(
                "ref",
                "A1:" + coordinate(max(1, sheet.max_row), max(1, sheet.max_column)),
            )
        merges = root.find(q("mergeCells"))
        if merges is not None:
            merges[:] = [ET.Element(q("mergeCell"), ref=r) for r in sheet.merged_ranges]
            merges.set("count", str(len(merges)))
        model.entries[sheet.part] = xml_bytes(root, before.entries.get(sheet.part, b""))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.comment = model.zip_comment
        existing = {i.filename: i for i in model.infos}
        for name, content in model.entries.items():
            archive.writestr(existing.get(name, name), content)
    return output.getvalue()


def _cell_state(cell):
    return (
        (cell.value, cell.formula, cell.number_format, cell.kind)
        if cell
        else (None, None, "General", "n")
    )


def _same_cell(a, b):
    return (
        _cell_state(a) == _cell_state(b)
        and a.style == b.style
        and (ET.tostring(a.element) if a.element is not None else None)
        == (ET.tostring(b.element) if b.element is not None else None)
    )


def cell_snapshot(cell):
    if cell is None:
        return None
    return {
        "value": cell.value,
        "formula": cell.formula,
        "style": cell.style,
        "number_format": cell.number_format,
        "format_hint": cell.format_hint,
        "kind": cell.kind,
        "raw_text": cell.raw_text,
        "xml": (
            ET.tostring(cell.element, encoding="unicode")
            if cell.element is not None
            else None
        ),
    }


def _diff(before, after):
    result = []
    for name in sorted(set(before.sheets) | set(after.sheets)):
        old = before.sheets[name].cells if name in before.sheets else {}
        new = after.sheets[name].cells if name in after.sheets else {}
        for coord in sorted(set(old) | set(new), key=address):
            a, b = old.get(coord), new.get(coord)
            if _cell_state(a) != _cell_state(b):
                result.append(
                    {
                        "sheet": name,
                        "cell": coord,
                        "before_value": a.value if a else None,
                        "before_formula": a.formula if a else None,
                        "after_value": b.value if b else None,
                        "after_formula": b.formula if b else None,
                    }
                )
    return result


_WRITE_LOCK = threading.RLock()


def _commit_model(before, model, mutated=()):
    baseline_errors = verify_workbook_integrity(before)["errors"]
    mutated = set(mutated) | {(d["sheet"], d["cell"]) for d in _diff(before, model)}
    integrity = verify_workbook_delta(model, baseline_errors, mutated)
    if not integrity["ok"]:
        raise IntegrityError(integrity["errors"])
    content = _render(model, before)
    path = model.path
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, temporary = tempfile.mkstemp(
        prefix=".glass-", suffix=path.suffix, dir=path.parent
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Validate the actual serialized candidate, not only its in-memory form.
        saved = load_workbook_model(Path(temporary))
        if not model.entries:
            saved.sheets = {model.sheet_names[0]: next(iter(saved.sheets.values()))}
        check = verify_workbook_delta(saved, baseline_errors, mutated)
        if not check["ok"]:
            raise IntegrityError(check["errors"])
        if hashlib.sha256(path.read_bytes()).hexdigest() != before.source_digest:
            raise ValueError("Workbook changed on disk; reload before editing")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    diffs = _diff(before, model)
    return {
        "ok": True,
        "diffs": diffs,
        "integrity": integrity,
        "patch_unit": {
            "kind": "sheet_cells",
            "workbook_path": str(path.resolve()),
            "cells": diffs,
            "structure_snapshot_b64": None,
        },
    }


def write_workbook_mutations(path: Path, ops: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate a complete batch, recalculate and replace once, or leave bytes intact.

    Structural batches include a pre-edit package snapshot for the core journal.
    Callers must not race external editors; the digest check refuses observed drift.
    """
    with _WRITE_LOCK:
        before = load_workbook_model(Path(path))
        if not ops:
            return {
                "ok": True,
                "diffs": [],
                "integrity": verify_workbook_integrity(before),
                "patch_unit": {
                    "kind": "sheet_cells",
                    "workbook_path": str(Path(path).resolve()),
                    "cells": [],
                    "structure_snapshot_b64": None,
                },
            }
        model = copy.deepcopy(before)
        _apply_ops(model, ops)
        structural = any(
            op["op"] not in ("set_cell", "set_range") or "number_format" in op
            for op in ops
        )
        snapshot = Path(path).read_bytes() if structural else None
        result = _commit_model(before, model, mutation_cells(before, ops))
        if snapshot is not None:
            import base64

            result["patch_unit"]["structure_snapshot_b64"] = base64.b64encode(
                snapshot
            ).decode("ascii")
        return result


def mutation_cells(model, ops):
    result = set()
    for op in ops:
        if op["op"] in ("set_cell", "set_range"):
            name = model.resolve_sheet(op["sheet"])
            coords = (
                [op["cell"].replace("$", "").upper()]
                if op["op"] == "set_cell"
                else cells_in_range(op["range"])
            )
            result.update((name, c) for c in coords)
    return result


def inspect_range(model: WorkbookModel, sheet: str, region: str) -> dict:
    _sheet_name(model, sheet, existing=True)
    coords = cells_in_range(region)
    graph = FormulaGraph(model)
    cells = [graph.describe((sheet, c)) for c in coords]
    numbers = [
        c["value"]
        for c in cells
        if isinstance(c["value"], (int, float)) and not isinstance(c["value"], bool)
    ]
    selection = sheet_prefix(sheet) + region
    return {
        "sheet": sheet,
        "range": region,
        "cells": cells,
        "precedents": graph.precedents(selection),
        "dependents": graph.dependents(selection),
        "transitive_precedents": graph.precedents(selection, True),
        "transitive_dependents": graph.dependents(selection, True),
        "stats": {
            "sum": sum(numbers),
            "avg": sum(numbers) / len(numbers) if numbers else None,
            "min": min(numbers, default=None),
            "max": max(numbers, default=None),
            "count": len(numbers),
        },
    }


def excel_select(body, path):
    model = load_workbook_model(path)
    return sheet_prefix(body.get("sheet", model.sheet_names[0])) + body.get(
        "range", "A1"
    )


class ExcelGlassServer:
    """Loopback-only studio. start()/close() never launch a browser or desktop app.

    ask_handler(question, context, model_choice='neon') returns
    {answer, citations, contradictions, suggested_edit}. nl_apply_handler with
    the same signature returns {summary, ops}. Without injected handlers, the
    shared Glass model router handles questions and edit plans. The shared
    journal owns persistent cell-wise undo. Conflicting later edits fail closed.
    """

    def __init__(
        self, path: Path, *, ask_handler=None, nl_apply_handler=None, glass_session=None
    ):
        self.path = Path(path).resolve()
        load_workbook_model(self.path)
        self.ask_handler, self.nl_apply_handler = ask_handler, nl_apply_handler
        self.token = secrets.token_urlsafe(32)
        from glass_core import classify_target
        from glass_session import GlassSession

        self.glass = glass_session or GlassSession(classify_target(str(self.path)))
        self.lock = threading.RLock()
        # Progress reads must never wait on the workbook/model operation lock.
        self.progress_lock = threading.RLock()
        self._recent_readings = deque(maxlen=4)
        self._progress = None
        self._progress_request_id = None
        self._last_progress = {
            "active": False,
            "elapsed_ms": 0,
            "boss_mode": False,
            "boss_name": "",
            "boss_hp": 0.0,
            "thought": "",
            "steps": [],
        }
        self.server = self.worker = None

    def progress(self):
        from glass_session import compute_progress_state

        with self.progress_lock:
            if self._progress is None:
                return copy.deepcopy(self._last_progress)
            snapshot = compute_progress_state(**self._progress)
            snapshot["request_id"] = self._progress_request_id
            # An encounter stays open even if a later stage changes its timing.
            snapshot["boss_mode"] |= self._last_progress["boss_mode"]
            self._last_progress = snapshot
            return copy.deepcopy(snapshot)

    def _update_progress(self, event):
        from glass_session import PROCESS_CATALOG, steps_for_process

        with self.progress_lock:
            if self._progress is None:
                return
            action = event.get("action", self._progress_action)
            process = event.get("process", self._progress["process"])
            if action is not None and (
                not isinstance(action, str) or action not in {"answer", "edit"}
            ):
                raise ValueError("Unknown progress action")
            if "process" in event:
                if not isinstance(process, str) or process not in PROCESS_CATALOG:
                    raise ValueError("Unknown progress process")
                scene_action = PROCESS_CATALOG[process]["action"]
                if action is not None and action != scene_action:
                    raise ValueError("Inconsistent progress action/process")
                action = scene_action
            elif action != self._progress_action:
                process = "explain" if action == "answer" else "draft"
            if process is not None:
                self._progress["steps"] = steps_for_process(
                    process,
                    target_kind="excel",
                    model_title=self.glass.router.model.title(),
                    localized=self._progress["localized"],
                )
            self._progress_action = action
            self._progress["process"] = process
            phase = event.get("phase", "think")
            phase = "think" if phase in {"thinking", "tool"} else phase
            if phase in {step["id"] for step in self._progress["steps"]}:
                self._progress["active_step_id"] = phase
            self._progress["thought"] = event.get("thought", self._progress["thought"])

    @contextmanager
    def _progress_turn(self, prompt, anchor, request_id=None, *, mode="interact"):
        from glass_session import select_reading_scene

        with self.progress_lock:
            reading_key = select_reading_scene(
                prompt + " excel",
                target_kind="excel",
                recent_keys=self._recent_readings,
            )
            self._recent_readings.append(reading_key)
            self._progress_request_id = request_id
            self._progress_action = None
            self._progress = {
                "steps": [
                    {"id": "locate", "label": "Inspecting selection"},
                    {"id": "think", "label": "Analyzing request"},
                ],
                "process": None,
                "active_step_id": "locate",
                "thought": "",
                "started_monotonic": time.monotonic(),
                "effort": self.glass.router.effective_effort(prompt, anchor),
                "localized": self.glass.router.localized_request(prompt, anchor),
                "seed": prompt + " excel",
                "reading_key": reading_key,
            }
            self._last_progress = {"boss_mode": False}
            if mode == "ask" or self.glass.option("passive", False):
                self._update_progress(
                    {"phase": "locate", "action": "answer", "process": "explain"}
                )
            elif mode == "apply":
                self._update_progress(
                    {
                        "phase": "locate",
                        "action": "edit",
                        "process": (
                            "fix_layout" if self._progress["localized"] else "draft"
                        ),
                    }
                )
        failed = True
        try:
            yield self._update_progress
            failed = False
        finally:
            with self.progress_lock:
                if not failed:
                    self._progress["active_step_id"] = None
                self._progress["thought"] = (
                    "Stopped before completion" if failed else ""
                )
                snapshot = self.progress()
                snapshot.update(active=False, failed=failed)
                if failed:
                    for step in snapshot["steps"]:
                        if step["state"] == "active":
                            step["state"] = "failed"
                self._last_progress = snapshot
                self._progress = None

    @property
    def url(self):
        if self.server is None:
            raise RuntimeError("Server is not started")
        return f"http://127.0.0.1:{self.server.server_port}"

    def workbook(self):
        from glass_core import extract_citations

        model = load_workbook_model(self.path)
        graph = FormulaGraph(model)
        blade = self.glass.blade_state()
        return {
            **blade,
            "name": self.path.name,
            "date1904": model.date1904,
            "model_controls": {
                "harness": self.glass.router._requested_harness,
                "model": self.glass.router.model,
                "effort": self.glass.router.effort,
                "effort_explicit": self.glass.router._requested_effort is not None,
            },
            "sheets": [
                {
                    "name": name,
                    "max_row": sheet.max_row,
                    "max_column": sheet.max_column,
                    "merged_ranges": sheet.merged_ranges,
                    "cells": {
                        coord: {
                            "value": graph.describe((name, coord))["value"],
                            "raw_value": cell.value,
                            "formula": cell.formula,
                            "number_format": cell.number_format,
                            "format_hint": cell.format_hint,
                        }
                        for coord, cell in sheet.cells.items()
                    },
                }
                for name, sheet in model.sheets.items()
            ],
            "transactions": [
                {
                    **t,
                    "id": t["tx_id"],
                    "undone_cells": [],
                    "diffs": [c for u in t["units"] for c in u.get("cells", [])],
                }
                for t in self.glass.journal.list_transactions()
                if t["status"] == "active"
            ],
            "threads": [
                {
                    **t,
                    "id": t["thread_id"],
                    **t["anchor"]["locator"],
                    **t["turns"][-1],
                    "citations": [
                        {"label": c["label"], **c["locator"]}
                        for c in extract_citations(
                            t["turns"][-1]["answer"], t["turns"][-1]["citations"]
                        )
                        if c["kind"] == "sheet_range"
                    ],
                }
                for t in self.glass.store.list_threads(status="open")
            ],
            "capabilities": {
                **blade["capabilities"],
                "ask": True,
                "natural_language_edit": not blade["capabilities"]["passive"],
            },
            "integrity": verify_workbook_integrity(model),
        }

    def interact(self, body):
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("A prompt is required")
        scope = body.get("scope", "selection")
        if scope not in {"selection", "workbook"}:
            raise ValueError("Scope must be selection or workbook")
        self.glass.router = self.glass.model_router(body)
        anchor = self.glass.anchor(
            excel_select({} if scope == "workbook" else body, self.path)
        )
        if scope == "workbook":
            self._context({"scope": "workbook"})  # Enforce the workbook context bound.
            anchor.label = "Whole workbook"
            anchor.locator["scope"] = "workbook"
        with self._progress_turn(
            prompt, anchor, body.get("progress_id")
        ) as on_progress:
            result = self.glass.interact(
                prompt,
                anchor=anchor,
                thread_id=body.get("thread_id"),
                on_progress=on_progress,
            )
        # Contradictions belong to the persisted turn, so refresh and replies
        # retain the evidence returned by the shared question router.
        if result.get("thread") and result.get("contradictions"):
            with self.glass.store.locked() as data:
                thread = next(
                    t
                    for t in data["threads"]
                    if t["thread_id"] == result["thread"]["thread_id"]
                )
                thread["turns"][-1]["contradictions"] = result["contradictions"]
                self.glass.store.save(data)
        return {**result, "blade_state": self.workbook()}

    def version_action(self, action, body):
        if action == "new_chat":
            result = self.glass.new_chat()
        elif action == "save_checkpoint":
            result = self.glass.save_checkpoint(body.get("label"))
        elif action == "revert_to":
            result = self.glass.revert_to(body["target_id"])
        elif action == "export":
            result = self.glass.export_copy(
                body["path"], source_id=body.get("source_id", "current")
            )
        else:
            raise ValueError("Unknown version action")
        # workbook() reloads from disk, including after a snapshot restoration.
        state = self.workbook()
        if action == "revert_to" and not state["integrity"]["ok"]:
            raise IntegrityError(state["integrity"]["errors"])
        return {**result, "blade_state": state}

    def export_download(self, source_id):
        # Export through the journal to a fresh inode outside the history vault.
        # The response contains only document bytes, never Glass identity xattrs.
        with tempfile.TemporaryDirectory(
            prefix=".glass-download-", dir=self.path.parent
        ) as directory:
            path = Path(directory) / self.path.name
            self.glass.export_copy(path, source_id=source_id)
            integrity = verify_workbook_integrity(path)
            if not integrity["ok"]:
                raise IntegrityError(integrity["errors"])
            return path.read_bytes()

    def _context(self, body):
        model = load_workbook_model(self.path)
        context = inspect_range(
            model, body.get("sheet", model.sheet_names[0]), body.get("range", "A1")
        )
        if body.get("scope") == "workbook":
            if sum(len(sheet.cells) for sheet in model.sheets.values()) > MAX_RANGE:
                raise ValueError(
                    "Workbook context exceeds 100000 cells; select a range instead"
                )
            graph = FormulaGraph(model)
            context["workbook"] = {
                name: [graph.describe((name, cell)) for cell in sheet.cells]
                for name, sheet in model.sheets.items()
            }
        return context

    def ask(self, body):
        select = excel_select(body, self.path)
        self.glass.router = self.glass.model_router(body)
        question = body.get("question", "")
        with self._progress_turn(
            question, self.glass.anchor(select), body.get("progress_id"), mode="ask"
        ) as on_progress:
            if self.ask_handler is not None:
                context = self._context(body)
                on_progress({"phase": "think", "thought": ""})
                response = self.ask_handler(
                    question, context, model_choice=self.glass.router.model
                )
                on_progress({"phase": "publish", "thought": ""})
                result = self.glass._record_answer(
                    question,
                    self.glass.anchor(select),
                    body.get("thread_id"),
                    response,
                )
                return {"id": result["thread"]["thread_id"], **result}
            result = self.glass.ask(
                question,
                select,
                thread_id=body.get("thread_id"),
                on_progress=on_progress,
            )
        return {"id": result["thread"]["thread_id"], **result}

    def apply(self, body):
        self.glass.router = self.glass.model_router(body)
        if self.glass.option("passive", False):
            raise ValueError("Passive mode does not permit edits")
        ops, summary = body.get("ops"), body.get("summary", "Edited cells")
        instruction = body.get("instruction", "")
        select = excel_select(body, self.path)
        with self._progress_turn(
            instruction or summary,
            self.glass.anchor(select),
            body.get("progress_id"),
            mode="apply",
        ) as on_progress:
            if ops is None and self.nl_apply_handler is not None:
                on_progress({"phase": "think", "thought": ""})
                proposed = self.nl_apply_handler(
                    instruction,
                    self._context(body),
                    model_choice=self.glass.router.model,
                )
                ops, summary = proposed["ops"], proposed["summary"]
            if ops is not None:
                on_progress({"phase": "verify", "thought": ""})
                tx = self.glass.apply_workbook(ops, summary, on_progress=on_progress)
            else:
                tx = self.glass.apply(
                    instruction,
                    select,
                    from_thread=body.get("thread_id"),
                    on_progress=on_progress,
                )["transaction"]
        return {
            "ok": True,
            "transaction_id": tx["tx_id"],
            "diffs": [c for u in tx["units"] for c in u.get("cells", [])],
        }

    def undo(self, body):
        if self.glass.option("passive", False):
            raise ValueError("Passive mode does not permit edits")
        cells = {(body["sheet"], body["cell"])} if "cell" in body else None
        tx = self.glass.journal.undo(body.get("transaction_id"), cells=cells)
        return {
            "ok": True,
            "transaction": tx,
            "integrity": verify_workbook_integrity(self.path),
        }

    def lifecycle(self, action, body):
        if action in {
            "revert_all",
            "start_over",
            "lock_baseline",
        } and self.glass.option("passive", False):
            raise ValueError("Passive mode does not permit edits or baseline changes")
        if action == "delete_thread":
            self.glass.store.delete_thread(body["thread_id"])
        elif action == "clear_threads":
            self.glass.store.clear_threads()
        elif action == "revert_all":
            self.glass.journal.revert_all()
        elif action == "start_over":
            # A revert conflict must preserve the discussion and undo history.
            self.glass.journal.revert_all()
            self.glass.store.clear_threads()
            self.glass.journal.lock_baseline()
        elif action == "lock_baseline":
            self.glass.journal.lock_baseline()
        else:
            raise ValueError("Unknown lifecycle action")
        return {"ok": True, "action": action}

    def start(self):
        if self.server is not None:
            return self
        studio = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(
                self, code, payload, content_type="application/json", headers=None
            ):
                content = (
                    json.dumps(payload, allow_nan=False).encode()
                    if content_type == "application/json"
                    else payload
                )
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                for name, value in {
                    "Cache-Control": "no-store",
                    **(headers or {}),
                }.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                )
                self.end_headers()
                self.wfile.write(content)

            def handle_request(self, post=False):
                # Host + Origin defend DNS rebinding and cross-site writes.
                if self.headers.get("Host") != urlparse(studio.url).netloc:
                    return self.reply(403, {"error": "Invalid Host"})
                origin = self.headers.get("Origin")
                if origin is not None and origin != studio.url:
                    return self.reply(403, {"error": "Invalid Origin"})
                parsed = urlparse(self.path)
                if post:
                    if self.headers.get("X-Glass-Token") != studio.token:
                        return self.reply(403, {"error": "Invalid session token"})
                    if (
                        self.headers.get("Content-Type", "").split(";")[0]
                        != "application/json"
                    ):
                        return self.reply(415, {"error": "JSON required"})
                try:
                    if post:
                        length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < length <= 1024 * 1024:
                            return self.reply(
                                413, {"error": "Request must be 1 byte to 1 MiB"}
                            )
                        body = json.loads(self.rfile.read(length))
                        if not isinstance(body, dict):
                            raise ValueError("Request must be an object")
                    else:
                        body = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                    if parsed.path == "/api/progress" and not post:
                        return self.reply(200, studio.progress())
                    if parsed.path.startswith("/assets/sprites/") and not post:
                        sprite = resolve_sprite_file(
                            unquote(parsed.path.removeprefix("/assets/sprites/"))
                        )
                        if sprite is None:
                            return self.reply(404, {"error": "Unknown sprite"})
                        return self.reply(
                            200,
                            sprite.read_bytes(),
                            "image/png",
                            {"Cache-Control": "public, max-age=3600"},
                        )
                    with studio.lock:
                        if parsed.path == "/" and not post:
                            html = (
                                Path(__file__)
                                .with_name("excel_glass_ui.html")
                                .read_text()
                            )
                            return self.reply(
                                200,
                                html.replace("__GLASS_TOKEN__", studio.token).encode(),
                                "text/html",
                            )
                        if parsed.path == "/api/workbook" and not post:
                            result = studio.workbook()
                        elif parsed.path == "/api/inspect-range":
                            result = studio._context(body)
                        elif parsed.path == "/api/ask" and post:
                            result = studio.ask(body)
                        elif parsed.path == "/api/interact" and post:
                            result = studio.interact(body)
                        elif post and parsed.path in {
                            "/api/new_chat",
                            "/api/save_checkpoint",
                            "/api/revert_to",
                            "/api/export",
                        }:
                            result = studio.version_action(
                                parsed.path.rsplit("/", 1)[1], body
                            )
                        elif parsed.path == "/api/export_download":
                            content = studio.export_download(
                                body.get("source_id", "current")
                            )
                            suffix = studio.path.suffix.lower()
                            mime = {
                                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                ".csv": "text/csv; charset=utf-8",
                                ".tsv": "text/tab-separated-values; charset=utf-8",
                            }.get(suffix, "application/octet-stream")
                            filename = studio.path.stem + "-copy" + suffix
                            safe_name = re.sub(r"[^A-Za-z0-9 ._()-]", "_", filename)
                            return self.reply(
                                200,
                                content,
                                mime,
                                {
                                    "Content-Disposition": f"attachment; filename=\"{safe_name}\"; filename*=UTF-8''{quote(filename)}"
                                },
                            )
                        elif parsed.path == "/api/apply" and post:
                            result = studio.apply(body)
                        elif parsed.path == "/api/undo" and post:
                            result = studio.undo(body)
                        elif post and parsed.path in {
                            "/api/delete_thread",
                            "/api/clear_threads",
                            "/api/revert_all",
                            "/api/start_over",
                            "/api/lock_baseline",
                        }:
                            result = studio.lifecycle(
                                parsed.path.rsplit("/", 1)[1], body
                            )
                        else:
                            return self.reply(404, {"error": "Unknown endpoint"})
                        if post and parsed.path in {
                            "/api/interact",
                            "/api/ask",
                            "/api/apply",
                        }:
                            result = {**result, "progress": studio.progress()}
                        self.reply(200, result)
                except IntegrityError as error:
                    self.reply(
                        422, {"error": str(error), "diagnostics": error.diagnostics}
                    )
                except NotImplementedError as error:
                    self.reply(503, {"error": str(error)})
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    OSError,
                    ET.ParseError,
                    zipfile.BadZipFile,
                ) as error:
                    self.reply(400, {"error": str(error)})
                except Exception:
                    self.reply(500, {"error": "Workbook operation failed"})

            def do_GET(self):
                self.handle_request()

            def do_POST(self):
                self.handle_request(True)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.worker.join(timeout=5)
            self.server = self.worker = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()

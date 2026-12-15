"""Zero-dependency prose extraction for deai: text, Markdown, HTML, RTF, PDF, DOCX, PPTX, ODT.

Every extractor returns a `Document` whose `text` is linted exactly like a
Markdown file, plus one location label per text line (`anchors`) so findings
point back into the original artifact: `page 4:line 12` for PDF, `slide 3:line 2`
for PPTX, `p14` for DOCX/ODT paragraphs, and `line N` for HTML source lines.
Plain-text formats carry no line anchors; their occurrence anchor is `line:column`.

Only the Python standard library is used. PDF text comes from the `pdftotext`
binary (Poppler); RTF uses macOS `textutil` when present and a control-word
stripper otherwise.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

TEXT_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".text", ""})
HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
RICH_SUFFIXES = frozenset({".pdf", ".docx", ".pptx", ".rtf", ".odt"})
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | HTML_SUFFIXES | RICH_SUFFIXES

# Upper bound on one external conversion; a PDF that takes longer is not a prose draft.
CONVERTER_TIMEOUT_SECONDS = 60
# Archive members larger than this are refused rather than inflated into memory.
MAX_XML_MEMBER_BYTES = 64 * 1024 * 1024

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"


@dataclass
class Document:
    name: str
    text: str
    format: str
    sha256: str
    anchors: list[str] | None = field(default=None)

    def anchor_for(self, line: int, column: int) -> str:
        if self.anchors and 1 <= line <= len(self.anchors):
            return self.anchors[line - 1]
        return f"{line}:{column}"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _zip_xml(archive: zipfile.ZipFile, member: str) -> ET.Element:
    info = archive.getinfo(member)
    if info.file_size > MAX_XML_MEMBER_BYTES:
        raise ValueError(f"{member} is too large to extract ({info.file_size} bytes)")
    try:
        return ET.fromstring(archive.read(member))
    except ET.ParseError as exc:
        raise ValueError(f"{member} is not well-formed XML: {exc}") from exc


def _open_zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"{path} is not a valid Office/OpenDocument archive") from exc


def _join_lines(lines: list[str]) -> str:
    return "\n".join(lines) + ("\n" if lines else "")


def extract_docx(path: Path) -> tuple[str, list[str]]:
    """`word/document.xml` paragraphs in body order; anchors count every paragraph (`pN`)."""
    with _open_zip(path) as archive:
        try:
            root = _zip_xml(archive, "word/document.xml")
        except KeyError as exc:
            raise ValueError(f"{path} has no word/document.xml") from exc
    lines: list[str] = []
    anchors: list[str] = []
    for index, para in enumerate(root.iter(f"{{{W_NS}}}p"), start=1):
        pieces: list[str] = []
        for node in para.iter():
            if node.tag == f"{{{W_NS}}}t" and node.text:
                pieces.append(node.text)
            elif node.tag == f"{{{W_NS}}}tab":
                pieces.append("\t")
            elif node.tag in (f"{{{W_NS}}}br", f"{{{W_NS}}}cr"):
                pieces.append(" ")
        text = "".join(pieces).strip()
        if text:
            lines.append(text)
            anchors.append(f"p{index}")
    return _join_lines(lines), anchors


def _slide_number(member: str) -> int:
    match = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", member)
    return int(match.group(1)) if match else -1


def extract_pptx(path: Path) -> tuple[str, list[str]]:
    """Slides in numeric order (`slide2` before `slide10`); anchors are `slide N:line M`."""
    with _open_zip(path) as archive:
        members = sorted((m for m in archive.namelist() if _slide_number(m) > 0), key=_slide_number)
        if not members:
            raise ValueError(f"{path} contains no ppt/slides/slideN.xml parts")
        lines: list[str] = []
        anchors: list[str] = []
        for member in members:
            number = _slide_number(member)
            root = _zip_xml(archive, member)
            line_in_slide = 0
            for para in root.iter(f"{{{A_NS}}}p"):
                text = "".join(node.text or "" for node in para.iter(f"{{{A_NS}}}t")).strip()
                if text:
                    line_in_slide += 1
                    lines.append(text)
                    anchors.append(f"slide {number}:line {line_in_slide}")
    return _join_lines(lines), anchors


def _odt_text(node: ET.Element) -> str:
    pieces: list[str] = [node.text or ""]
    for child in node:
        if child.tag == f"{{{TEXT_NS}}}s":
            pieces.append(" " * int(child.get(f"{{{TEXT_NS}}}c", "1")))
        elif child.tag in (f"{{{TEXT_NS}}}tab", f"{{{TEXT_NS}}}line-break"):
            pieces.append(" ")
        elif child.tag not in (f"{{{TEXT_NS}}}note", f"{{{TEXT_NS}}}annotation"):
            pieces.append(_odt_text(child))
        pieces.append(child.tail or "")
    return "".join(pieces)


def extract_odt(path: Path) -> tuple[str, list[str]]:
    """`content.xml` headings and paragraphs in document order; anchors are `pN`."""
    with _open_zip(path) as archive:
        try:
            root = _zip_xml(archive, "content.xml")
        except KeyError as exc:
            raise ValueError(f"{path} has no content.xml") from exc
    blocks = {f"{{{TEXT_NS}}}p", f"{{{TEXT_NS}}}h"}
    lines: list[str] = []
    anchors: list[str] = []
    index = 0
    for node in root.iter():
        if node.tag in blocks:
            index += 1
            text = _odt_text(node).strip()
            if text:
                lines.append(text)
                anchors.append(f"p{index}")
    return _join_lines(lines), anchors


def extract_pdf(path: Path) -> tuple[str, list[str]]:
    """`pdftotext` output split on form feeds; anchors are `page P:line L` (raw line within the page)."""
    binary = shutil.which("pdftotext")
    if binary is None:
        raise ValueError("pdftotext is required to lint PDF files (install Poppler: brew install poppler / apt install poppler-utils)")
    try:
        proc = subprocess.run([binary, "-enc", "UTF-8", str(path), "-"], capture_output=True,
                              timeout=CONVERTER_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"pdftotext could not read {path}: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"pdftotext could not read {path}: {detail or 'exit ' + str(proc.returncode)}")
    pages = proc.stdout.decode("utf-8", errors="replace").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    lines: list[str] = []
    anchors: list[str] = []
    for page_number, page in enumerate(pages, start=1):
        for line_number, line in enumerate(page.split("\n"), start=1):
            lines.append(line.rstrip())
            anchors.append(f"page {page_number}:line {line_number}")
    return _join_lines(lines), anchors


class _HTMLText(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "svg", "template", "head"})
    BLOCK = frozenset({"p", "div", "section", "article", "header", "footer", "main", "aside", "nav",
                       "li", "ul", "ol", "dl", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6",
                       "blockquote", "pre", "table", "tr", "td", "th", "figcaption", "br", "hr",
                       "title", "body", "html"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.lines: list[str] = []
        self.anchors: list[str] = []
        self._buffer: list[str] = []
        self._start_line: int | None = None

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
        if text:
            self.lines.append(text)
            self.anchors.append(f"line {self._start_line or 1}")
        self._buffer = []
        self._start_line = None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip_depth += 1
        elif tag in self.BLOCK:
            self._flush()

    def handle_startendtag(self, tag, attrs):
        if tag in self.BLOCK:
            self._flush()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
        elif tag in self.BLOCK:
            self._flush()

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self._start_line is None and data.strip():
            self._start_line = self.getpos()[0]
        self._buffer.append(data)

    def close(self):
        super().close()
        self._flush()


def extract_html(raw_text: str) -> tuple[str, list[str]]:
    parser = _HTMLText()
    parser.feed(raw_text)
    parser.close()
    return _join_lines(parser.lines), parser.anchors


_RTF_DESTINATIONS = frozenset({"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer",
                               "headerl", "headerr", "footerl", "footerr", "listtable", "listoverridetable",
                               "rsidtbl", "generator", "xmlnstbl", "themedata", "colorschememapping",
                               "datastore", "latentstyles", "filetbl", "revtbl", "object", "fldinst"})


def strip_rtf(raw: str) -> str:
    """Pure-stdlib RTF to text: drops control groups/destinations, keeps paragraph breaks and escapes."""
    out: list[str] = []
    stack: list[bool] = []
    skip = False
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch == "{":
            stack.append(skip)
            i += 1
            if raw.startswith("\\*", i):
                skip = True
        elif ch == "}":
            skip = stack.pop() if stack else False
            i += 1
        elif ch == "\\":
            i += 1
            if i >= n:
                break
            nxt = raw[i]
            if nxt in "\\{}":
                if not skip:
                    out.append(nxt)
                i += 1
            elif nxt == "'":
                hex_code = raw[i + 1:i + 3]
                if not skip and re.fullmatch(r"[0-9a-fA-F]{2}", hex_code):
                    out.append(bytes([int(hex_code, 16)]).decode("cp1252", errors="replace"))
                i += 3
            elif nxt in "\n\r":
                if not skip:
                    out.append("\n")
                i += 1
            elif nxt == "~":
                if not skip:
                    out.append(" ")
                i += 1
            elif nxt in "-_":
                i += 1
            else:
                match = re.match(r"([a-zA-Z]+)(-?\d+)? ?", raw[i:])
                if not match:
                    i += 1
                    continue
                word, arg = match.group(1), match.group(2)
                i += match.end()
                if word in _RTF_DESTINATIONS:
                    skip = True
                elif skip:
                    continue
                elif word in ("par", "line", "sect", "page", "row"):
                    out.append("\n")
                elif word in ("tab", "cell"):
                    out.append("\t")
                elif word == "u" and arg is not None:
                    code = int(arg)
                    out.append(chr(code + 65536 if code < 0 else code))
                    if i < n and raw[i] == "?":
                        i += 1
                elif word in ("emdash",):
                    out.append("\u2014")
                elif word in ("endash",):
                    out.append("\u2013")
                elif word in ("lquote", "rquote"):
                    out.append("'")
                elif word in ("ldblquote", "rdblquote"):
                    out.append('"')
                elif word == "bullet":
                    out.append("\u2022")
        elif ch in "\r\n":
            i += 1
        else:
            if not skip:
                out.append(ch)
            i += 1
    text = "".join(out)
    return "\n".join(line.rstrip() for line in text.split("\n")).strip("\n") + "\n"


def extract_rtf(path: Path, raw: bytes) -> str:
    textutil = Path("/usr/bin/textutil")
    if sys.platform == "darwin" and textutil.is_file():
        try:
            proc = subprocess.run([str(textutil), "-convert", "txt", "-stdout", str(path)],
                                  capture_output=True, timeout=CONVERTER_TIMEOUT_SECONDS, check=False)
            if proc.returncode == 0:
                return proc.stdout.decode("utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):
            pass
    return strip_rtf(raw.decode("latin-1"))


def load_document(name: str, *, stdin_text: str | None = None) -> Document:
    """Read one lint input (`-` for stdin) into lintable text plus per-line anchors."""
    if name == "-":
        text = stdin_text if stdin_text is not None else sys.stdin.read()
        return Document(name, text, "text", _sha(text.encode("utf-8")))
    path = Path(name)
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    digest = _sha(raw)
    if suffix == ".docx":
        text, anchors = extract_docx(path)
        return Document(name, text, "docx", digest, anchors)
    if suffix == ".pptx":
        text, anchors = extract_pptx(path)
        return Document(name, text, "pptx", digest, anchors)
    if suffix == ".odt":
        text, anchors = extract_odt(path)
        return Document(name, text, "odt", digest, anchors)
    if suffix == ".pdf":
        text, anchors = extract_pdf(path)
        return Document(name, text, "pdf", digest, anchors)
    if suffix == ".rtf":
        return Document(name, extract_rtf(path, raw), "rtf", digest)
    if suffix in HTML_SUFFIXES:
        text, anchors = extract_html(raw.decode("utf-8", errors="replace"))
        return Document(name, text, "html", digest, anchors)
    if b"\0" in raw[:8192]:
        raise ValueError(f"{name} looks binary; supported formats: {', '.join(sorted(s for s in SUPPORTED_SUFFIXES if s))}")
    return Document(name, raw.decode("utf-8"), "text", digest)

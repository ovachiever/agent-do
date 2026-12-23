"""Stdlib notebook inspection, static Python lineage, and journaled cell edits."""

from __future__ import annotations

import ast
import base64
import binascii
import copy
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import symtable
import tempfile
import uuid
import xml.etree.ElementTree as ET

from glass_core import CitationPill, GlassError, TextPatchUnit
from surfaces import GlassSurfaceAdapter, lint_prose_delta

MAX_BYTES = 32 * 1024 * 1024
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


def parse_anchor(spec):
    spec = spec.strip()
    match = re.fullmatch(r"(?:cell:|c)([1-9]\d*)(?::(output|out))?", spec)
    if match:
        return {"cell": int(match[1]), **({"output": True} if match[2] else {})}
    match = re.fullmatch(r"cells:([1-9]\d*)-([1-9]\d*)", spec)
    if match and int(match[2]) >= int(match[1]):
        return {"cell": int(match[1]), "end_cell": int(match[2])}
    match = re.fullmatch(r"(?:exec:([1-9]\d*)|In\[([1-9]\d*)\])", spec)
    if match:
        return {"execution_count": int(match[1] or match[2])}
    match = re.fullmatch(r"id:([A-Za-z0-9_-]{1,64})", spec)
    if match:
        return {"cell_id": match[1]}
    raise GlassError("Use cell:5, c5:out, id:<id>, In[12], or cells:2-6")


def extract_citation(label, token):
    value = token.strip("[] ")
    match = re.fullmatch(r"Cell ([1-9]\d*)( Output)?", value, re.I)
    if match:
        loc = {"cell": int(match[1]), **({"output": True} if match[2] else {})}
    else:
        match = re.fullmatch(r"Cells ([1-9]\d*)-([1-9]\d*)", value, re.I)
        if match and int(match[2]) >= int(match[1]):
            loc = {"cell": int(match[1]), "end_cell": int(match[2])}
        else:
            match = re.fullmatch(r"(In|Out) ([1-9]\d*)", value, re.I)
            if not match:
                return None
            loc = {"execution_count": int(match[2])}
            if match[1].lower() == "out":
                loc["output"] = True
    return CitationPill(label, "notebook_cell", loc)


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(s, str) for s in value):
        return "".join(value)
    raise GlassError("Notebook text must be a string or a list of strings")


def read_text(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise GlassError("Notebook exceeds the 32 MiB limit")
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise GlassError("Notebook must use UTF-8") from exc


def parse_notebook(text):
    try:
        data = json.loads(
            text, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x))
        )
    except (ValueError, RecursionError) as exc:
        raise GlassError("Invalid notebook JSON") from exc
    if (
        not isinstance(data, dict)
        or type(data.get("nbformat")) is not int
        or data["nbformat"] != 4
        or type(data.get("nbformat_minor")) is not int
        or data["nbformat_minor"] < 0
        or not isinstance(data.get("metadata"), dict)
        or not isinstance(data.get("cells"), list)
    ):
        raise GlassError("Expected a valid nbformat v4 notebook")
    for key in ("kernelspec", "language_info"):
        metadata = data["metadata"].get(key, {})
        if not isinstance(metadata, dict) or any(
            name in metadata and not isinstance(metadata[name], str)
            for name in ("name", "language", "display_name")
        ):
            raise GlassError("Invalid kernel or language metadata")
    ids = set()
    for cell in data["cells"]:
        if (
            not isinstance(cell, dict)
            or cell.get("cell_type") not in ("code", "markdown", "raw")
            or not isinstance(cell.get("metadata"), dict)
        ):
            raise GlassError("Invalid notebook cell")
        _text(cell.get("source"))
        key = cell.get("id")
        if key is not None or data["nbformat_minor"] >= 5:
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)
                or key in ids
            ):
                raise GlassError("Notebook cell ids must be valid and unique")
            ids.add(key)
        if cell["cell_type"] == "code":
            count = cell.get("execution_count", "missing")
            if count is not None and (type(count) is not int or count < 0):
                raise GlassError("Invalid execution count")
            if not isinstance(cell.get("outputs"), list):
                raise GlassError("Code cell outputs must be a list")
            for output in cell["outputs"]:
                normalize_output(output)
        elif "outputs" in cell or "execution_count" in cell:
            raise GlassError("Only code cells may have outputs or execution counts")
    return data


def normalize_output(output):
    if not isinstance(output, dict):
        raise GlassError("Invalid cell output")
    kind = output.get("output_type")
    if kind == "stream":
        if output.get("name") not in ("stdout", "stderr"):
            raise GlassError("Invalid stream name")
        return {
            "output_type": kind,
            "name": output["name"],
            "text": ANSI.sub("", _text(output.get("text"))),
        }
    if kind == "error":
        if not all(isinstance(output.get(k), str) for k in ("ename", "evalue")):
            raise GlassError("Invalid error output")
        trace = output.get("traceback")
        if not isinstance(trace, list) or not all(isinstance(s, str) for s in trace):
            raise GlassError("Invalid traceback")
        return {
            "output_type": kind,
            "ename": output["ename"],
            "evalue": output["evalue"],
            "traceback": ANSI.sub("", "\n".join(trace)),
        }
    if kind in ("execute_result", "display_data"):
        if not isinstance(output.get("data"), dict) or not isinstance(
            output.get("metadata"), dict
        ):
            raise GlassError("Invalid display output")
        if kind == "execute_result" and (
            type(output.get("execution_count")) is not int
            or output["execution_count"] < 0
        ):
            raise GlassError("Invalid result execution count")
        return {
            "output_type": kind,
            "data": {
                k: _text(v)
                for k, v in output["data"].items()
                if k
                in {
                    "text/plain",
                    "text/html",
                    "image/png",
                    "image/jpeg",
                    "image/svg+xml",
                }
            },
        }
    raise GlassError("Unknown notebook output type")


def python_source(source):
    """Mask IPython commands, keeping line numbers; never mask Python strings."""
    import io
    import tokenize

    protected = set()
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.STRING:
                protected.update(range(token.start[0], token.end[0] + 1))
    except (tokenize.TokenError, IndentationError):
        pass  # ast.parse below remains the syntax gate.
    lines = source.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if index + 1 in protected:
            continue
        stripped = line.lstrip()
        if stripped.startswith("%%"):
            # Foreign-language cell magics are opaque to Python static analysis.
            if stripped.split()[0] not in {"%%time", "%%timeit", "%%capture", "%%prun"}:
                return "\n" * len(lines)
        if stripped.startswith(("%", "!", "?")):
            indent = line[: len(line) - len(stripped)]
            lines[index] = indent + "pass\n"
    return "".join(lines)


def _is_python(data):
    metadata = data["metadata"]
    language = metadata.get("language_info", {}).get("name") or metadata.get(
        "kernelspec", {}
    ).get("language", "")
    return language.lower() in {"python", "python3"}


def _names(source):
    tree = ast.parse(source)
    defines, uses = set(), set()
    # Analyze in statement order so x = x + 1 retains its upstream dependency.
    for statement in tree.body:
        table = symtable.symtable(ast.unparse(statement), "<cell>", "exec")
        symbols = list(table.get_symbols())
        reads = {
            s.get_name()
            for s in symbols
            if s.is_referenced() and not getattr(s, "is_comp_iter", lambda: False)()
        }
        # Python 3.12+ inlines comprehensions in the enclosing symbol table.
        for node in ast.walk(statement):
            if isinstance(
                node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
            ):
                reads.update(
                    n.id
                    for n in ast.walk(node.generators[0].iter)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                )

        def globals_in(scope):
            result = {
                s.get_name()
                for s in scope.get_symbols()
                if s.is_global() and s.is_referenced()
            }
            for child in scope.get_children():
                result.update(globals_in(child))
            return result

        for child in table.get_children():
            reads.update(globals_in(child))
        uses.update(reads - defines)
        defines.update(
            s.get_name()
            for s in symbols
            if (s.is_assigned() or s.is_imported() or s.is_namespace())
            and not getattr(s, "is_comp_iter", lambda: False)()
        )

        def immediate_nodes(node):
            yield node
            if isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                return
            for child in ast.iter_child_nodes(node):
                yield from immediate_nodes(child)

        for node in immediate_nodes(statement):
            if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
                node.ctx, ast.Store
            ):
                root = node.value
                while isinstance(root, (ast.Attribute, ast.Subscript)):
                    root = root.value
                if isinstance(root, ast.Name):
                    defines.add(root.id)
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                uses.add(node.target.id)
    return sorted(defines), sorted(uses)


def inspect_notebook(data):
    cells, latest, drift, errors = [], {}, [], []
    previous = None
    python = _is_python(data)
    for index, cell in enumerate(data["cells"], 1):
        row = {
            "index": index,
            "id": cell.get("id"),
            "cell_type": cell["cell_type"],
            "execution_count": cell.get("execution_count"),
            "source": _text(cell["source"]),
            "outputs": [normalize_output(o) for o in cell.get("outputs", [])],
            "defines": [],
            "uses": [],
            "precedents": [],
            "dependents": [],
        }
        if python and cell["cell_type"] == "code":
            try:
                row["defines"], row["uses"] = _names(python_source(row["source"]))
            except (SyntaxError, ValueError) as exc:
                row["syntax_error"] = str(exc)
            row["precedents"] = sorted({latest[n] for n in row["uses"] if n in latest})
            for parent in row["precedents"]:
                cells[parent - 1]["dependents"].append(index)
            for name in row["defines"]:
                latest[name] = index
        count = row["execution_count"]
        if count is not None:
            if previous is not None and count <= previous:
                drift.append(
                    {"cell": index, "reason": "Execution count does not increase"}
                )
            previous = count
            for parent in row["precedents"]:
                parent_count = cells[parent - 1]["execution_count"]
                if parent_count is None or parent_count >= count:
                    drift.append(
                        {
                            "cell": index,
                            "precedent": parent,
                            "reason": "Upstream definition is unexecuted or newer",
                        }
                    )
        for output in row["outputs"]:
            if output["output_type"] == "error":
                errors.append({"cell": index, **output})
        cells.append(row)
    return {
        "cells": cells,
        "execution_drift": drift,
        "errors": errors,
        "kernelspec": data["metadata"].get("kernelspec", {}),
        "language_info": data["metadata"].get("language_info", {}),
        "lineage_mode": "Static Python dependencies; dynamic execution and side effects are not inferred"
        if python
        else "No Python lineage for this kernel",
    }


def _selected(data, loc):
    cells = data["cells"]
    selectors = set(loc) & {"cell", "cell_id", "execution_count"}
    if len(selectors) > 1 or set(loc) - {
        "cell",
        "cell_id",
        "execution_count",
        "end_cell",
        "output",
    }:
        raise GlassError("Ambiguous notebook selection")
    if "cell" in loc:
        start, end = loc["cell"], loc.get("end_cell", loc["cell"])
        if (
            type(start) is not int
            or type(end) is not int
            or not 1 <= start <= end <= len(cells)
        ):
            raise GlassError("Cell selection exceeds notebook")
        return list(range(start, end + 1))
    if "end_cell" in loc:
        raise GlassError("Cell range needs a starting cell")
    if "output" in loc and type(loc["output"]) is not bool:
        raise GlassError("Output selection must be boolean")
    if "cell_id" in loc and (not isinstance(loc["cell_id"], str) or not loc["cell_id"]):
        raise GlassError("Cell id must be a nonempty string")
    if "execution_count" in loc and (
        type(loc["execution_count"]) is not int or loc["execution_count"] < 1
    ):
        raise GlassError("Execution selection must be a positive integer")
    if selectors:
        key = "id" if "cell_id" in loc else "execution_count"
        value = loc[next(iter(selectors))]
        matches = [i for i, c in enumerate(cells, 1) if c.get(key) == value]
        if len(matches) != 1:
            raise GlassError("Selection must identify exactly one cell")
        return matches
    return list(range(1, len(cells) + 1))


def _decode(value):
    try:
        return base64.b64decode("".join(value.split()), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise GlassError("Invalid embedded image encoding") from exc


def build_context(session, anchor, question="", *, images=False, **kwargs):
    text = read_text(session.path)
    data = parse_notebook(text)
    model = inspect_notebook(data)
    selected = _selected(data, anchor.locator)
    upstream = set(selected)
    pending = list(selected)
    while pending:
        for parent in model["cells"][pending.pop() - 1]["precedents"]:
            if parent not in upstream:
                upstream.add(parent)
                pending.append(parent)
    pictures = []
    for row in model["cells"]:
        for output in row["outputs"]:
            mime = output.get("data", {})
            if images and row["index"] in selected and "image/png" in mime:
                pictures.append(_decode(mime["image/png"]))
            for key in tuple(mime):
                if key.startswith("image/"):
                    mime[key] = "Embedded plot available through notebook media"
    return {
        **model,
        "cells": [c for c in model["cells"] if c["index"] in upstream],
        "selection": selected,
        "cell_count": len(data["cells"]),
        "artifact_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "path": str(session.path),
    }, pictures


def needs_visual_evidence(session, anchor, prompt, editing):
    data = parse_notebook(read_text(session.path))
    return any(
        "image/png" in o.get("data", {})
        for i in _selected(data, anchor.locator)
        for o in data["cells"][i - 1].get("outputs", [])
    )


def _schema(op, fields, required):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {"op": {"const": op}, **fields},
        "required": ["op", *required],
    }


STRING = {"type": "string"}
INDEX = {"type": "integer", "minimum": 1}
SELECTOR = {"cell": INDEX, "cell_id": STRING}
CELL_TYPE = {"enum": ["code", "markdown"]}
EDIT_SCHEMA = {
    "anyOf": [
        _schema(
            "replace_cell",
            {
                **SELECTOR,
                "source": STRING,
                "cell_type": CELL_TYPE,
                "clear_outputs": {"type": "boolean"},
            },
            ["source"],
        ),
        _schema(
            "insert_cell",
            {"at": INDEX, "cell_type": CELL_TYPE, "source": STRING},
            ["at", "cell_type", "source"],
        ),
        _schema("delete_cell", SELECTOR, []),
        _schema("clear_outputs", {"cells": {"type": "array", "items": INDEX}}, []),
    ]
}


def _validate_edits(edits):
    variants = {v["properties"]["op"]["const"]: v for v in EDIT_SCHEMA["anyOf"]}
    if not isinstance(edits, list) or not edits:
        raise GlassError("Nonempty notebook edit list required")
    for edit in edits:
        if (
            not isinstance(edit, dict)
            or not isinstance(edit.get("op"), str)
            or edit["op"] not in variants
        ):
            raise GlassError("Unknown notebook edit operation")
        schema = variants[edit["op"]]
        if (
            set(schema["required"]) - edit.keys()
            or edit.keys() - schema["properties"].keys()
        ):
            raise GlassError("Missing or unsupported notebook edit fields")
        for key, value in edit.items():
            rule = schema["properties"][key]
            expected = rule.get("type")
            if (
                (expected == "string" and not isinstance(value, str))
                or (expected == "integer" and (type(value) is not int or value < 1))
                or (expected == "boolean" and type(value) is not bool)
                or (
                    expected == "array"
                    and (
                        not isinstance(value, list)
                        or any(type(i) is not int or i < 1 for i in value)
                    )
                )
                or ("enum" in rule and value not in rule["enum"])
            ):
                raise GlassError(f"Invalid notebook edit field: {key}")
        if (
            edit["op"] in {"replace_cell", "delete_cell"}
            and len(set(edit) & SELECTOR.keys()) != 1
        ):
            raise GlassError("Provide exactly one cell or cell_id")


def mutate_notebook(original, edits):
    _validate_edits(edits)
    data = copy.deepcopy(original)
    verified, lint_reports = [], []
    for edit in edits:
        op = edit["op"]
        if op == "clear_outputs":
            indices = edit.get("cells", list(range(1, len(data["cells"]) + 1)))
            for index in indices:
                _selected(data, {"cell": index})
                cell = data["cells"][index - 1]
                if cell["cell_type"] == "code":
                    cell.update(outputs=[], execution_count=None)
            continue
        if op == "insert_cell":
            at = edit["at"]
            if at > len(data["cells"]) + 1:
                raise GlassError("Insertion exceeds notebook")
            cell = {
                "id": uuid.uuid4().hex,
                "cell_type": edit["cell_type"],
                "source": [],
                "metadata": {},
            }
            data["cells"].insert(at - 1, cell)
            before_source, before_type = "", None
        else:
            at = _selected(data, {k: edit[k] for k in SELECTOR if k in edit})[0]
            cell = data["cells"][at - 1]
            if op == "delete_cell":
                del data["cells"][at - 1]
                continue
            before_source, before_type = _text(cell["source"]), cell["cell_type"]
        source = edit["source"]
        kind = edit.get("cell_type", cell["cell_type"])
        if kind == "code" and _is_python(data):
            try:
                ast.parse(python_source(source))
            except (SyntaxError, ValueError) as exc:
                raise GlassError(f"Python syntax error in Cell {at}: {exc}") from exc
            verified.append(at)
        if kind == "markdown":
            lint = lint_prose_delta(
                before_source if before_type == "markdown" else "",
                source,
                register="auto",
                filename="notebook.md",
            )
            if not lint["ok"]:
                raise GlassError(
                    "deai rejected notebook markdown: "
                    + json.dumps(lint["regressions"])
                )
            lint_reports.append(lint)
        changed = source != before_source or kind != before_type
        if kind == "code":
            if changed and edit.get("clear_outputs") is False and cell.get("outputs"):
                raise GlassError("Changed code must clear stale outputs")
            if changed or edit.get("clear_outputs", True):
                cell.update(outputs=[], execution_count=None)
        else:
            cell.pop("outputs", None)
            cell.pop("execution_count", None)
        if kind == "code":
            cell.pop("attachments", None)
        cell.update(cell_type=kind, source=source.splitlines(keepends=True))
    return data, {"python_syntax_checked_cells": verified, "deai": lint_reports}


def _serialize(data, original):
    match = re.search(r'\n([ \t]+)"', original)
    indent = match[1] if match else None
    result = json.dumps(data, ensure_ascii=False, indent=indent, allow_nan=False)
    if "\r\n" in original:
        result = result.replace("\n", "\r\n")
    return result + (
        "\r\n" if original.endswith("\r\n") else "\n" if original.endswith("\n") else ""
    )


def _execution_check(path, candidate):
    if os.environ.get("AGENT_DO_GLASS_EXECUTE_NOTEBOOK") != "1":
        return {"executed": False}
    if not shutil.which("jupyter"):
        raise GlassError("Notebook execution opted in, but jupyter is unavailable")
    runner = Path(__file__).resolve().parents[3] / "agent-do"
    with tempfile.NamedTemporaryFile(
        prefix=".glass-notebook-", suffix=".ipynb", dir=path.parent
    ) as temporary:
        check = Path(temporary.name)
        check.write_text(candidate, encoding="utf-8")
        try:
            result = subprocess.run(
                [str(runner), "jupyter", "run", str(check), "--inplace"],
                cwd=path.parent,
                capture_output=True,
                text=True,
                timeout=180,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GlassError("Notebook execution check failed") from exc
        if result.returncode:
            raise GlassError(
                "Notebook execution check failed; source was not published"
            )
        executed_data = parse_notebook(read_text(check))
        executed = inspect_notebook(executed_data)
        if executed["errors"]:
            raise GlassError("Notebook execution produced error outputs")
        expected = parse_notebook(candidate)
        if len(executed_data["cells"]) != len(expected["cells"]) or any(
            actual["cell_type"] != wanted["cell_type"]
            or _text(actual["source"]) != _text(wanted["source"])
            for actual, wanted in zip(executed_data["cells"], expected["cells"])
        ):
            raise GlassError("Execution changed notebook source")
        if any(
            c["cell_type"] == "code"
            and _text(c["source"]).strip()
            and c["execution_count"] is None
            for c in executed_data["cells"]
        ):
            raise GlassError("Execution did not run every nonempty code cell")
    return {
        "executed": True,
        "runner": "agent-do jupyter run",
        "outputs_published": False,
    }


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    before = read_text(session.path)
    if hashlib.sha256(before.encode()).hexdigest() != context.get("artifact_sha256"):
        raise GlassError("Notebook changed while edits were planned")
    candidate, evidence = mutate_notebook(parse_notebook(before), plan["edits"])
    after = _serialize(candidate, before)
    parse_notebook(after)
    evidence["execution"] = _execution_check(session.path, after)

    def verify(prepared):
        actual = read_text(prepared[str(session.path)])
        if actual != after:
            raise GlassError("Staged notebook differs from verified candidate")
        parse_notebook(actual)
        return {"ok": True, "nbformat_v4": True}

    return {
        "units": [TextPatchUnit(str(session.path), before, after)],
        "verifications": evidence,
        "verifier": verify,
    }


def undo(session, tx_id=None):
    active = [t for t in session.journal.list_transactions() if t["status"] == "active"]
    if not active:
        raise GlassError("No active notebook transaction to undo")

    def verify(prepared):
        for staged in prepared.values():
            parse_notebook(read_text(staged))
        return {"ok": True, "nbformat_v4": True}

    return {
        "transaction": session.journal.undo(
            tx_id or active[-1]["tx_id"], verifier=verify
        )
    }


class _SafeHTML(HTMLParser):
    """Render table/text structure only, never document-supplied attributes."""

    tags = {
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "p",
        "pre",
        "code",
        "strong",
        "em",
        "b",
        "i",
        "br",
        "ul",
        "ol",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.tags:
            self.parts.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if tag in self.tags and tag != "br":
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(html.escape(data))


def _safe_html(value):
    parser = _SafeHTML()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts)


def _markdown_html(source):
    """Notebook headings, paragraphs and fenced code, with all source escaped."""
    result, paragraph, fence = [], [], False

    def flush():
        if paragraph:
            result.append("<p>" + "<br>".join(paragraph) + "</p>")
            paragraph.clear()

    for line in source.splitlines():
        if line.startswith("```"):
            flush()
            result.append("</code></pre>" if fence else "<pre><code>")
            fence = not fence
        elif fence:
            result.append(html.escape(line) + "\n")
        elif not line.strip():
            flush()
        else:
            heading = re.fullmatch(r"(#{1,6})\s+(.+)", line)
            if heading:
                flush()
                level = len(heading[1])
                result.append(f"<h{level}>" + html.escape(heading[2]) + f"</h{level}>")
            else:
                paragraph.append(html.escape(line))
    flush()
    if fence:
        result.append("</code></pre>")
    return "".join(result)


def _safe_svg(value):
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", value, re.I):
        raise GlassError("SVG declarations are not supported")
    try:
        root = ET.fromstring(value)
    except ET.ParseError as exc:
        raise GlassError("Invalid SVG output") from exc
    tags = {
        "svg",
        "g",
        "path",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "text",
        "tspan",
        "defs",
        "clipPath",
        "use",
        "title",
        "desc",
    }
    attrs = {
        "id",
        "x",
        "y",
        "x1",
        "x2",
        "y1",
        "y2",
        "width",
        "height",
        "viewBox",
        "d",
        "points",
        "cx",
        "cy",
        "r",
        "rx",
        "ry",
        "fill",
        "stroke",
        "stroke-width",
        "stroke-dasharray",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-opacity",
        "fill-opacity",
        "fill-rule",
        "opacity",
        "transform",
        "font-size",
        "font-family",
        "text-anchor",
        "clip-path",
        "href",
    }

    def clean(node):
        # Matplotlib writes presentation as inline CSS. Keep only presentation
        # attributes with inert values; external resources and CSS escapes fail closed.
        for declaration in node.attrib.pop("style", "").split(";"):
            name, separator, value = declaration.partition(":")
            name, value = name.strip(), value.strip()
            if (
                separator
                and name in attrs - {"id", "href"}
                and (
                    re.fullmatch(r"[A-Za-z0-9_#.,% +\-]+", value)
                    or re.fullmatch(r"url\(#[\w-]+\)", value)
                )
            ):
                node.set(name, value)
        for child in list(node):
            if child.tag.split("}")[-1] not in tags:
                node.remove(child)
            else:
                clean(child)
        for key, value in list(node.attrib.items()):
            local = key.split("}")[-1]
            if (
                "\\" in value
                or local not in attrs
                or (local == "href" and not value.startswith("#"))
                or (
                    "url(" in value.lower()
                    and not re.fullmatch(r"url\(#[\w-]+\)", value)
                )
            ):
                del node.attrib[key]

    if root.tag not in {"svg", "{http://www.w3.org/2000/svg}svg"}:
        raise GlassError("SVG output must have an svg root")
    clean(root)
    return ET.tostring(root, encoding="utf-8")


def studio_media(session, query):
    try:
        index, output_index = int(query["cell"]), int(query["out"])
    except (KeyError, TypeError, ValueError) as exc:
        raise GlassError("Media needs cell and output indices") from exc
    data = parse_notebook(read_text(session.path))
    _selected(data, {"cell": index})
    outputs = data["cells"][index - 1].get("outputs", [])
    if not 0 <= output_index < len(outputs):
        raise GlassError("Output index exceeds cell")
    mime = normalize_output(outputs[output_index]).get("data", {})
    for kind in ("image/png", "image/jpeg", "image/svg+xml"):
        if kind in mime:
            payload = (
                _safe_svg(mime[kind])
                if kind.endswith("svg+xml")
                else _decode(mime[kind])
            )
            return (
                payload,
                kind,
                {"Content-Security-Policy": "default-src 'none'; sandbox"},
            )
    return None


STYLE = """<style>
.notebook {max-width:1000px;margin:auto;color:#192b39;background:#fff}
.notebook .cell {display:grid;grid-template-columns:90px minmax(0,1fr);gap:12px;margin:0 0 24px}
.notebook .counter {align-self:start;color:#195fb5;font:12px Menlo,monospace;background:none;border:0;padding:12px 0}
.notebook .cell-body {min-width:0}.notebook pre {white-space:pre-wrap;overflow-wrap:anywhere;margin:0;padding:12px;font:13px/1.6 Menlo,Consolas,monospace}
.notebook .code {background:#f3f6f8;border-left:3px solid #d6dfe5}
.notebook .markdown {font:16px/1.65 Georgia,serif;padding:12px}
.notebook .output {overflow:auto;margin:10px 0}.notebook .output img {max-width:100%;height:auto}
.notebook .traceback {color:#a32626;background:#fff1f1;border-left:3px solid #a32626}
.notebook table {border-collapse:collapse;font-size:13px}.notebook td,.notebook th {padding:5px 10px;border-bottom:1px solid #d6dfe5;text-align:right}
.notebook .lineage {display:flex;gap:6px;align-items:center;flex-wrap:wrap;color:#566875;font-size:12px;margin-top:8px}
.notebook .lineage button {padding:2px 6px;font-size:12px}.notebook :focus-visible {outline:2px solid #195fb5}
@media(max-width:600px){.notebook .cell{grid-template-columns:1fr;gap:0}.notebook .counter{text-align:left}}
</style>"""


def studio_state(session):
    model = inspect_notebook(parse_notebook(read_text(session.path)))
    rows = []
    for cell in model["cells"]:
        index, count = cell["index"], cell["execution_count"]
        label = f"Cell {index} · In [{count if count is not None else ' '}]"
        select = f'data-glass-select="cell:{index}" data-glass-label="{label}"'
        rows.append(
            f'<section class="cell"><button class="counter" {select}>{html.escape(label)}</button><div class="cell-body">'
        )
        source = html.escape(cell["source"])
        if cell["cell_type"] == "markdown":
            rows.append(
                f'<div class="markdown" tabindex="0" role="button" {select}>{_markdown_html(cell["source"])}</div>'
            )
        else:
            rows.append(
                f'<pre class="code" tabindex="0" role="button" {select}><code>{source}</code></pre>'
            )
        for output_index, output in enumerate(cell["outputs"]):
            target = f'data-glass-select="cell:{index}:output" data-glass-label="Cell {index} Output"'
            rows.append(f'<div class="output" tabindex="0" role="button" {target}>')
            if output["output_type"] == "error":
                rows.append(
                    '<pre class="traceback">'
                    + html.escape(
                        output["ename"]
                        + ": "
                        + output["evalue"]
                        + "\n"
                        + output["traceback"]
                    )
                    + "</pre>"
                )
            elif output["output_type"] == "stream":
                rows.append("<pre>" + html.escape(output["text"]) + "</pre>")
            else:
                mime = output["data"]
                if any(k.startswith("image/") for k in mime):
                    rows.append(
                        f'<img src="/api/media?cell={index}&amp;out={output_index}" alt="Plot output from Cell {index}">'
                    )
                elif "text/html" in mime:
                    rows.append(_safe_html(mime["text/html"]))
                elif "text/plain" in mime:
                    rows.append("<pre>" + html.escape(mime["text/plain"]) + "</pre>")
            rows.append("</div>")
        for name, title in (("precedents", "Uses"), ("dependents", "Used by")):
            if cell[name]:
                rows.append(
                    f'<nav class="lineage" aria-label="{title}">{title} '
                    + "".join(
                        f'<button data-glass-select="cell:{n}" data-glass-label="Cell {n}">Cell {n}</button>'
                        for n in cell[name]
                    )
                    + "</nav>"
                )
        rows.append("</div></section>")
    health = "Out-of-order execution" if model["execution_drift"] else "In-order"
    if model["errors"]:
        health += " · " + ", ".join(
            f"Traceback in Cell {n}"
            for n in sorted({e["cell"] for e in model["errors"]})
        )
    return {
        "title": session.path.name,
        "subtitle": f"{len(model['cells'])} cells",
        "health": health,
        "view_html": STYLE
        + '<article class="notebook">'
        + "".join(rows)
        + "</article>",
        "script": """document.getElementById('surfaceStage').addEventListener('keydown', event => {
            const target = event.target.closest('.notebook [role="button"][data-glass-select]');
            if (target && (event.key === 'Enter' || event.key === ' ')) {
                event.preventDefault(); target.click();
            }
        });""",
    }


SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="notebook",
    anchor_kind="notebook_cell",
    suffixes=(".ipynb",),
    requires_local_file=True,
    whole_label="Whole notebook",
    target_hint="Whole notebook · Select a cell or output",
    subject_singular="cell",
    subject_plural="notebook cells",
    edit_schemas={"notebook": EDIT_SCHEMA},
    default_schema_key="notebook",
    grammar="Edit notebook cells using replace_cell, insert_cell, delete_cell, clear_outputs. Cell positions and insert at are 1-indexed; each operation sees prior operations. Changed code clears outputs. Cite [Cell 5], [Cells 2-6], [In 12], [Out 12]. Explain static upstream lineage and execution drift, never claim static analysis ran the notebook.",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    build_context=build_context,
    needs_visual_evidence=needs_visual_evidence,
    apply_edits=apply_edits,
    undo=undo,
    studio_state=studio_state,
    studio_media=studio_media,
)

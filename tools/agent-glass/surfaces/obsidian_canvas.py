"""JSON Canvas 1.0 and vault notes on the Glass surface and journal contracts.

No filesystem mutation, desktop work, or model call occurs at import time.
Canvas geometry and note source are authoritative; previews are bounded views.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qs, quote, unquote

from glass_core import CitationPill, GlassError, GlassTarget, TextPatchUnit
from glass_desktop_app import (
    NativeTarget,
    find_mac_app,
    launch_mac_app,
    list_cg_windows,
    run_osascript,
)
from surfaces import GlassSurfaceAdapter, lint_prose_delta

MAX_BYTES = 4 * 1024 * 1024
MAX_NODES = 1000
MAX_SCAN = 500
MAX_SNIPPET = 1600
MAX_CONTEXT = 48000
WIKI = re.compile(r"(!?)\[\[([^\]\n]+)\]\]")
COLORS = {
    "1": "#c85468",
    "2": "#c67a36",
    "3": "#a58a27",
    "4": "#45845d",
    "5": "#307e99",
    "6": "#8963ba",
}


def read_text(path, limit=MAX_BYTES):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise GlassError(f"Document exceeds {limit} byte reading limit")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GlassError("Obsidian documents must be UTF-8") from exc


def vault_root(path):
    path = Path(path).expanduser().resolve()
    return next((p for p in path.parents if (p / ".obsidian").is_dir()), None)


def _inside(root, relative):
    path = (root / relative).expanduser().resolve()
    if not path.is_relative_to(root.resolve()):
        raise GlassError("Note reference escapes the vault")
    return path


def _vaults():
    result = {}
    configured = os.environ.get("AGENT_OBSIDIAN_VAULT_PATH")
    if configured:
        path = Path(configured).expanduser().resolve()
        result[str(path)] = path
        result[path.name] = path
    for config in (
        Path.home() / ".config/obsidian/obsidian.json",
        Path.home() / "Library/Application Support/obsidian/obsidian.json",
    ):
        if not config.is_file():
            continue
        try:
            data = json.loads(read_text(config))
            for key, value in data.get("vaults", {}).items():
                path = Path(value["path"]).expanduser().resolve()
                result[key] = path
                # An explicit environment vault wins name collisions.
                result.setdefault(path.name, path)
                result[str(path)] = path
        except (ValueError, KeyError, TypeError) as exc:
            raise GlassError("Invalid local Obsidian vault configuration") from exc
    return result


def match_target(raw, parsed):
    if parsed.scheme.lower() == "obsidian":
        params = parse_qs(parsed.query)
        if any(len(v) != 1 for v in params.values()):
            raise GlassError("Ambiguous Obsidian URI parameter")
        if parsed.netloc == "open" and params.get("path"):
            path = Path(params["path"][0]).expanduser().resolve()
            if not vault_root(path):
                raise GlassError("Obsidian path must belong to an existing vault")
        else:
            name = params.get("vault", [unquote(parsed.netloc)])[0]
            reference = params.get("file", [unquote(parsed.path).lstrip("/")])[0]
            vaults = _vaults()
            if name == "open":
                unique = set(vaults.values())
                if len(unique) != 1:
                    raise GlassError("Obsidian URI needs an unambiguous vault")
                root = unique.pop()
            elif name in vaults:
                root = vaults[name]
            else:
                raise GlassError(f"Unknown Obsidian vault: {name}")
            if not reference:
                raise GlassError("Obsidian URI must name a note or canvas")
            reference = reference.split("#", 1)[0]
            path = _inside(root, reference)
            if not path.suffix:
                path = path.with_suffix(".md")
        if path.suffix.lower() not in {".md", ".canvas"}:
            raise GlassError("Obsidian URI must address a note or canvas")
        return GlassTarget("obsidian", str(path), path=str(path))
    if not parsed.scheme and Path(raw).suffix.lower() == ".md":
        path = Path(raw).expanduser().resolve()
        if vault_root(path):
            return GlassTarget("obsidian", str(path), path=str(path))
    return None


def parse_anchor(spec):
    if not spec:
        return {}
    for prefix, field in (
        ("node:", "node_id"),
        ("edge:", "edge_id"),
        ("group:", "node_id"),
        ("sec:", "heading"),
        ("#", "heading"),
        ("wiki:", "note"),
    ):
        if spec.startswith(prefix) and spec[len(prefix) :].strip():
            value = spec[len(prefix) :].strip()
            result = {field: value}
            if prefix == "group:":
                result["group"] = True
            if field == "note":
                result = _wiki_locator(value)
            return result
    match = re.fullmatch(r"lines:([1-9]\d*)-([1-9]\d*)", spec)
    if match and int(match[1]) <= int(match[2]):
        return {"line_start": int(match[1]), "line_end": int(match[2])}
    raise GlassError(f"Invalid Obsidian anchor: {spec}")


def _wiki_locator(value):
    target = value.split("|", 1)[0].strip()
    note, separator, heading = target.partition("#")
    result = {}
    if note:
        result["note"] = note
    if separator and heading:
        result["heading"] = heading
    if not result:
        raise GlassError("Empty WikiLink")
    return result


def extract_citation(label, token):
    value = token.strip()
    if value.startswith("[[") and value.endswith("]]"):
        value = value[2:-2]
        locator = _wiki_locator(value)
    elif label.startswith("[[") and label.endswith("]]"):
        locator = _wiki_locator(label[2:-2])
    elif value.startswith("[") and value.endswith("]"):
        # The core passes a single remaining bracket pair for explicit locators.
        locator = _wiki_locator(value[1:-1])
    else:
        match = re.fullmatch(
            r"(Node\s+(?![#\s])|Card:\s*|Note:\s*|Wiki:\s*|#)(.+)", value
        )
        if not match:
            return None
        prefix, name = match.groups()
        if prefix.startswith(("Note:", "Wiki:")):
            locator = _wiki_locator(name)
        else:
            locator = {
                (
                    "node_id"
                    if prefix.startswith("Node")
                    else "card_title"
                    if prefix.startswith("Card")
                    else "heading"
                ): name
            }
    return CitationPill(label, "obsidian_node", locator)


def _string(value, name, *, nonempty=False):
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise GlassError(f"{name} must be {'a nonempty' if nonempty else 'a'} string")


def _color(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-6]|#[0-9a-fA-F]{6}", value):
        raise GlassError("Invalid JSON Canvas color")


def validate_canvas(data):
    if not isinstance(data, dict):
        raise GlassError("Canvas must be an object")
    nodes, edges = data.get("nodes", []), data.get("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise GlassError("Canvas nodes and edges must be arrays")
    if len(nodes) > MAX_NODES or len(edges) > MAX_NODES * 4:
        raise GlassError("Canvas exceeds the supported graph size")
    ids, edge_ids = set(), set()
    common = {"id", "type", "x", "y", "width", "height", "color"}
    fields = {
        "text": {"text"},
        "file": {"file", "subpath"},
        "link": {"url"},
        "group": {"label", "background", "backgroundStyle"},
    }
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") not in fields:
            raise GlassError("Invalid JSON Canvas node type")
        _string(node.get("id"), "Node id", nonempty=True)
        if node["id"] in ids:
            raise GlassError("Duplicate node id")
        ids.add(node["id"])
        if set(node) - common - fields[node["type"]]:
            raise GlassError("Invalid JSON Canvas node fields")
        for key in ("x", "y", "width", "height"):
            if type(node.get(key)) is not int or (
                key in {"width", "height"} and node[key] <= 0
            ):
                raise GlassError(
                    "Canvas coordinates must be integers and dimensions positive"
                )
            if abs(node[key]) > 100_000_000:
                raise GlassError("Canvas geometry exceeds supported coordinates")
        required = {"text": "text", "file": "file", "link": "url"}.get(node["type"])
        if required:
            _string(node.get(required), required, nonempty=required != "text")
        for key in fields[node["type"]] & node.keys():
            _string(node[key], key)
        if "subpath" in node and not node["subpath"].startswith("#"):
            raise GlassError("File subpath must start with #")
        if "backgroundStyle" in node and node["backgroundStyle"] not in {
            "cover",
            "ratio",
            "repeat",
        }:
            raise GlassError("Invalid backgroundStyle")
        if "color" in node:
            _color(node["color"])
    edge_fields = {
        "id",
        "fromNode",
        "toNode",
        "fromSide",
        "toSide",
        "fromEnd",
        "toEnd",
        "color",
        "label",
    }
    for edge in edges:
        if not isinstance(edge, dict) or set(edge) - edge_fields:
            raise GlassError("Invalid JSON Canvas edge fields")
        _string(edge.get("id"), "Edge id", nonempty=True)
        if edge["id"] in edge_ids:
            raise GlassError("Duplicate edge id")
        edge_ids.add(edge["id"])
        for key in ("fromNode", "toNode"):
            _string(edge.get(key), key, nonempty=True)
            if edge[key] not in ids:
                raise GlassError("Dangling edge endpoint")
        for key, choices in (
            ("fromSide", {"top", "right", "bottom", "left"}),
            ("toSide", {"top", "right", "bottom", "left"}),
            ("fromEnd", {"none", "arrow"}),
            ("toEnd", {"none", "arrow"}),
        ):
            if key in edge and edge[key] not in choices:
                raise GlassError(f"Invalid {key}")
        if "color" in edge:
            _color(edge["color"])
        if "label" in edge:
            _string(edge["label"], "Edge label")
    return data


def parse_canvas(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise GlassError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result

    try:
        return validate_canvas(json.loads(text, object_pairs_hook=unique))
    except (ValueError, TypeError) as exc:
        raise GlassError(f"Invalid canvas: {exc}") from exc


def _contains(a, b):
    return (
        a["x"] <= b["x"]
        and a["y"] <= b["y"]
        and a["x"] + a["width"] >= b["x"] + b["width"]
        and a["y"] + a["height"] >= b["y"] + b["height"]
    )


def _overlaps(a, b):
    return max(a["x"], b["x"]) < min(a["x"] + a["width"], b["x"] + b["width"]) and max(
        a["y"], b["y"]
    ) < min(a["y"] + a["height"], b["y"] + b["height"])


def topology(data):
    nodes = data.get("nodes", [])
    incoming = {n["id"]: [] for n in nodes}
    outgoing = {n["id"]: [] for n in nodes}
    adjacent = {n["id"]: set() for n in nodes}
    for edge in data.get("edges", []):
        a, b = edge["fromNode"], edge["toNode"]
        outgoing[a].append(edge["id"])
        incoming[b].append(edge["id"])
        adjacent[a].add(b)
        adjacent[b].add(a)
    components, unseen = [], set(adjacent)
    while unseen:
        pending, component = [min(unseen)], []
        while pending:
            node = pending.pop()
            if node not in unseen:
                continue
            unseen.remove(node)
            component.append(node)
            pending.extend(sorted(adjacent[node] & unseen, reverse=True))
        components.append(sorted(component))
    cards = [n for n in nodes if n["type"] != "group"]
    overlaps = [
        sorted((a["id"], b["id"]))
        for i, a in enumerate(cards)
        for b in cards[i + 1 :]
        if _overlaps(a, b)
    ]
    groups = {
        g["id"]: [n["id"] for n in nodes if n is not g and _contains(g, n)]
        for g in nodes
        if g["type"] == "group"
    }
    return {
        "components": components,
        "inbound": incoming,
        "outbound": outgoing,
        "groups": groups,
        "overlaps": overlaps,
    }


def _vault_files(root):
    """Bound both traversal and note count; never follow directory symlinks."""
    files, visited, truncated = [], 0, False
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            visited += 1
            if visited > MAX_SCAN:
                return files, True
            path = Path(directory) / name
            if name.endswith(".md") and path.resolve().is_relative_to(root):
                files.append(path)
        visited += len(dirs)
        if visited > MAX_SCAN:
            truncated = True
            break
    return files, truncated


def resolve_note(path, reference, files=None):
    root = vault_root(path) or path.parent
    reference = reference.split("|", 1)[0].split("#", 1)[0]
    if not reference:
        return path
    relative = Path(reference)
    if not relative.suffix:
        relative = relative.with_suffix(".md")
    for base in (root, path.parent):
        candidate = _inside(
            root,
            (
                str((base / relative).relative_to(root))
                if not relative.is_absolute()
                else str(relative)
            ),
        )
        if candidate.is_file():
            return candidate
    if "/" not in reference and files is not None:
        matches = [p for p in files if p.name == relative.name]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise GlassError(f"Ambiguous note reference: {reference}")
    return None


def _yaml_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise GlassError("Duplicate frontmatter keys")
        data[key] = value
    return data


def _stdlib_yaml_value(source):
    """Read single-line YAML scalars/lists and JSON flow mappings.

    This is a bounded frontmatter subset, not a general YAML implementation.
    Unsupported YAML syntax fails closed instead of becoming a different value.
    """
    source = source.strip()
    if not source or source.startswith("#"):
        return None
    if source.startswith(('"', "'")):
        if source[0] == '"':
            value, end = json.JSONDecoder().raw_decode(source)
        else:
            match = re.match(r"'((?:[^']|'')*)'", source)
            if not match:
                raise GlassError("Invalid quoted frontmatter value")
            value, end = match[1].replace("''", "'"), match.end()
        tail = source[end:]
        if tail.strip() and not (tail[0].isspace() and tail.lstrip().startswith("#")):
            raise GlassError("Invalid trailing frontmatter content")
        return value
    if source.startswith(("[", "{")):
        # Scan flow boundaries without splitting commas inside quoted strings
        # or nested lists. JSON maps are also what the stdlib writer emits.
        stack, quote_char, parts, start, i = [], None, [], 1, 0
        while i < len(source):
            char = source[i]
            if quote_char:
                if char == "\\" and quote_char == '"':
                    i += 2
                    continue
                if char == quote_char:
                    if char == "'" and source[i : i + 2] == "''":
                        i += 2
                        continue
                    quote_char = None
            elif char in "\"'" and source[:i].rstrip().endswith(("[", "{", ",", ":")):
                quote_char = char
            elif char in "[{":
                stack.append(char)
            elif char == "#" and source[i - 1].isspace():
                raise GlassError("Unsupported multiline frontmatter flow collection")
            elif char in "]}":
                if not stack or stack.pop() != {"]": "[", "}": "{"}[char]:
                    raise GlassError("Invalid frontmatter flow collection")
                if not stack:
                    tail = source[i + 1 :]
                    if tail.strip() and not (
                        tail[0].isspace() and tail.lstrip().startswith("#")
                    ):
                        raise GlassError("Invalid trailing frontmatter content")
                    if source[0] == "{":
                        return json.loads(
                            source[: i + 1], object_pairs_hook=_yaml_pairs
                        )
                    if source[start:i].strip():
                        parts.append(source[start:i])
                    return [_stdlib_yaml_value(part) for part in parts]
            elif char == "," and len(stack) == 1:
                if not source[start:i].strip():
                    raise GlassError("Empty frontmatter list item")
                parts.append(source[start:i])
                start = i + 1
            i += 1
        raise GlassError("Unterminated frontmatter flow collection")
    value = re.split(r"\s+#", source, maxsplit=1)[0].rstrip()
    lowered = value.lower()
    if lowered in {"null", "~"}:
        return None
    if lowered in {"true", "yes", "on", "false", "no", "off"}:
        return lowered in {"true", "yes", "on"}
    if re.fullmatch(r"[-+]?\d+", value):
        return int(value, 8 if re.fullmatch(r"[-+]?0[0-7]+", value) else 10)
    if re.fullmatch(
        r"[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?|[-+]?\d+[eE][-+]?\d+", value
    ):
        number = float(value)
        if math.isfinite(number):
            return number
        raise GlassError("Nonfinite frontmatter number")
    if (
        value[0] in "&*!|>@`%{}[],"
        or re.search(r":(?:\s|$)", value)
        or re.match(r"[-?](?:\s|$)", value)
        or value in {"-", "?", ".nan", ".inf", "-.inf", "+.inf"}
    ):
        raise GlassError("Unsupported YAML frontmatter syntax without PyYAML")
    return value


def _stdlib_frontmatter(source):
    """Parse block mappings/lists and retain exact top-level edit ranges."""
    lines, position = [], 0
    for line in source.splitlines(keepends=True):
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        if stripped.startswith("\t"):
            raise GlassError("Invalid YAML frontmatter indentation")
        if stripped.strip() and not stripped.startswith("#"):
            lines.append(
                (indent, stripped.rstrip("\r\n"), position, position + len(line))
            )
        position += len(line)
    spans = {}

    def block(index, indent):
        is_list = bool(re.match(r"-(?:\s|$)", lines[index][1]))
        data = [] if is_list else {}
        while index < len(lines) and lines[index][0] == indent:
            _, content, start, end = lines[index]
            if is_list:
                match = re.fullmatch(r"-(?:\s+(.*))?", content)
                if not match:
                    raise GlassError("Invalid YAML frontmatter list")
                raw = match[1] or ""
            else:
                match = re.fullmatch(
                    r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s:][^:]*):(?:\s+(.*))?""",
                    content,
                )
                if not match or re.match(r"[-?](?:\s|$)", match[1]):
                    raise GlassError("Frontmatter must be a YAML mapping")
                key = _stdlib_yaml_value(match[1])
                if not isinstance(key, str) or not key or key == "<<":
                    raise GlassError(
                        "Frontmatter keys must be strings without YAML merges"
                    )
                if key in data:
                    raise GlassError("Duplicate frontmatter keys")
                raw = match[2] or ""
            index += 1
            if index < len(lines) and lines[index][0] > indent:
                if raw.strip() and not raw.lstrip().startswith("#"):
                    raise GlassError("Unsupported multiline YAML frontmatter value")
                value, index = block(index, lines[index][0])
                end = lines[index - 1][3]
            else:
                value = _stdlib_yaml_value(raw)
            if is_list:
                data.append(value)
            else:
                data[key] = value
                if indent == 0:
                    spans[key] = (start, end)
        return data, index

    if not lines:
        return {}, spans
    if lines[0][0] != 0:
        raise GlassError("Frontmatter must be a top-level YAML mapping")
    data, consumed = block(0, 0)
    if not isinstance(data, dict) or consumed != len(lines):
        raise GlassError(
            "Frontmatter must be a YAML mapping with consistent indentation"
        )
    return data, spans


def _frontmatter(text):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return {}, None, 0
    closing = next(
        (
            i
            for i, line in enumerate(lines[1:], 1)
            if line.rstrip("\r\n") in {"---", "..."}
        ),
        None,
    )
    if closing is None:
        raise GlassError("Unterminated YAML frontmatter")
    start, end = len(lines[0]), sum(map(len, lines[:closing]))
    source = text[start:end]
    try:
        import yaml
    except ImportError:
        try:
            data, spans = _stdlib_frontmatter(source)
            json.dumps(data, allow_nan=False)
        except (ValueError, TypeError, RecursionError) as exc:
            raise GlassError("Invalid or unsupported YAML frontmatter") from exc
        return data, (start, end, spans), end + len(lines[closing])
    try:
        data = yaml.safe_load(source) or {}
        tree = yaml.compose(source)
    except yaml.YAMLError as exc:
        raise GlassError("Invalid YAML frontmatter") from exc
    if not isinstance(data, dict) or (tree and not isinstance(tree, yaml.MappingNode)):
        raise GlassError("Frontmatter must be a YAML mapping")
    if tree:
        keys = [key.value for key, _ in tree.value]
        if len(keys) != len(set(keys)):
            raise GlassError("Duplicate frontmatter keys")
    try:
        json.dumps(data, default=str)
    except (ValueError, TypeError, RecursionError) as exc:
        raise GlassError("Frontmatter contains cyclic or unsupported values") from exc
    spans = {}
    for key_node, value_node in tree.value if tree else ():
        a, b = key_node.start_mark.index, value_node.end_mark.index
        if source[b - 1 : b] != "\n":
            line_end = source.find("\n", b)
            b = line_end + 1 if line_end >= 0 else len(source)
        spans[key_node.value] = (a, b)
    return data, (start, end, spans), end + len(lines[closing])


def parse_note(text):
    frontmatter, _, offset = _frontmatter(text)
    headings, fence, position = [], None, offset
    body = text[offset:]
    for line in body.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
        elif not fence:
            match = re.match(r"^ {0,3}(#{1,6})\s+(.+?)(?:\s+#+)?\s*$", line)
            if match:
                headings.append(
                    {
                        "heading": match[2],
                        "level": len(match[1]),
                        "start": position,
                        "body_start": position + len(line),
                    }
                )
        position += len(line)
    for i, item in enumerate(headings):
        item["end"] = next(
            (h["start"] for h in headings[i + 1 :] if h["level"] <= item["level"]),
            len(text),
        )
    links = [
        {**_wiki_locator(m[2]), "target": m[2], "embed": bool(m[1])}
        for m in WIKI.finditer(body)
    ]
    tags = sorted(set(re.findall(r"(?<![\w#])#([\w/-]+)", body)))
    return {
        "frontmatter": json.loads(json.dumps(frontmatter, default=str)),
        "headings": headings,
        "outgoing": links,
        "tags": tags,
        "body_offset": offset,
        "body": body,
    }


def backlinks(path):
    root = vault_root(path)
    if not root:
        return {"items": [], "scanned": 0, "truncated": False}
    files, truncated = _vault_files(root)
    result, scanned, budget = [], 0, 1024 * 1024
    for candidate in files:
        if candidate.resolve() == path.resolve():
            continue
        if budget <= 0 or len(result) >= 20:
            truncated = True
            break
        with candidate.open("rb") as stream:
            raw = stream.read(min(65536, budget) + 1)
        capped = len(raw) > min(65536, budget)
        raw = raw[: min(65536, budget)]
        truncated |= capped
        budget -= len(raw)
        scanned += 1
        text = raw.decode("utf-8", errors="replace")
        for link in WIKI.finditer(text):
            try:
                resolved = resolve_note(candidate, link[2], files)
            except GlassError:
                continue
            if resolved and resolved.resolve() == path.resolve():
                result.append(
                    {
                        "note": str(candidate.relative_to(root)),
                        "snippet": text[max(0, link.start() - 140) : link.end() + 200],
                    }
                )
                break
    return {"items": result, "scanned": scanned, "truncated": truncated}


def _section(model, heading):
    matches = [h for h in model["headings"] if h["heading"] == heading]
    if len(matches) != 1:
        raise GlassError("Heading must identify exactly one section")
    return matches[0]


def _bounded_context(result):
    """Account for every field, including topology, properties and backlinks."""
    budget, truncated = MAX_CONTEXT - 1024, False

    def compact(value):
        nonlocal budget, truncated
        if isinstance(value, str):
            maximum = max(0, min(MAX_SNIPPET, budget // 6))
            clipped = value[:maximum]
            truncated |= len(value) > maximum
            budget -= len(json.dumps(clipped))
            return clipped
        if isinstance(value, list):
            output = []
            budget -= 2
            for index, item in enumerate(value):
                if budget < 256:
                    truncated |= index < len(value)
                    break
                output.append(compact(item))
                budget -= 1
            return output
        if isinstance(value, dict):
            output = {}
            budget -= 2
            for key, item in value.items():
                cost = len(json.dumps(key)) + 2
                if budget < cost + 256:
                    truncated = True
                    break
                budget -= cost
                output[key] = compact(item)
            return output
        budget -= len(json.dumps(value))
        return value

    # Hash and selector are needed for verification; only document data is
    # summarized. Source is reread and compared before journal publication.
    identity = {k: result[k] for k in ("artifact_sha256", "selection", "path")}
    budget -= len(json.dumps(identity))
    content = compact({k: v for k, v in result.items() if k not in identity})
    return {
        **identity,
        **content,
        "truncated": result.get("truncated", False) or truncated,
    }


def build_context(session, anchor, question="", **kwargs):
    path, loc = session.path, anchor.locator
    text = read_text(path)
    result = {
        "artifact_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "selection": loc,
        "path": str(path),
    }
    if path.suffix.lower() == ".canvas":
        data = parse_canvas(text)
        graph = topology(data)
        selected = data.get("nodes", [])
        if loc.get("node_id"):
            selected = [n for n in selected if n["id"] == loc["node_id"]]
            if not selected:
                raise GlassError("Unknown canvas node")
        elif loc.get("card_title"):
            selected = [
                n
                for n in selected
                if n.get("label", n.get("text", "").split("\n")[0]) == loc["card_title"]
            ]
            if len(selected) != 1:
                raise GlassError("Card title must identify exactly one node")
        selected_edges = data.get("edges", [])
        if loc.get("edge_id"):
            selected_edges = [e for e in selected_edges if e["id"] == loc["edge_id"]]
            if not selected_edges:
                raise GlassError("Unknown canvas edge")
        rows, budget, truncated = [], MAX_CONTEXT, False
        for node in selected:
            row = copy.deepcopy(node)
            if "text" in row:
                row["text"] = row["text"][:MAX_SNIPPET]
                truncated |= len(node["text"]) > MAX_SNIPPET
            if node["type"] == "file":
                try:
                    linked = resolve_note(path, node["file"])
                    if linked and linked.suffix == ".md":
                        preview = read_text(linked)
                        if node.get("subpath"):
                            section = _section(parse_note(preview), node["subpath"][1:])
                            preview = preview[section["start"] : section["end"]]
                        row["linked_note"] = {
                            "path": str(linked),
                            "snippet": preview[:MAX_SNIPPET],
                        }
                except (GlassError, OSError) as exc:
                    row["linked_note_error"] = str(exc)
            size = len(json.dumps(row))
            if size > budget:
                truncated = True
                break
            budget -= size
            rows.append(row)
        result.update(
            nodes=rows,
            edges=selected_edges,
            mechanics=graph,
            truncated=truncated,
            node_count=len(data.get("nodes", [])),
        )
    else:
        model = parse_note(text)
        selected = text[model["body_offset"] :]
        if loc.get("heading") and not loc.get("note"):
            section = _section(model, loc["heading"])
            selected = text[section["start"] : section["end"]]
        elif loc.get("line_start"):
            lines = text.splitlines(keepends=True)
            if loc["line_end"] > len(lines):
                raise GlassError("Line selection exceeds note")
            selected = "".join(lines[loc["line_start"] - 1 : loc["line_end"]])
        result.update({k: v for k, v in model.items() if k != "body"})
        result.update(
            text=selected[:MAX_CONTEXT],
            truncated=len(selected) > MAX_CONTEXT,
            backlinks=backlinks(path),
        )
    if loc.get("note"):
        files, _ = _vault_files(vault_root(path) or path.parent)
        linked = resolve_note(path, loc["note"], files)
        if linked is None or linked.suffix != ".md":
            raise GlassError("Referenced note is unavailable")
        linked_text = read_text(linked)
        if loc.get("heading"):
            section = _section(parse_note(linked_text), loc["heading"])
            linked_text = linked_text[section["start"] : section["end"]]
        result = {
            "linked_note": {"path": str(linked), "snippet": linked_text[:MAX_SNIPPET]},
            **result,
        }
    return _bounded_context(result), []


def auto_layout(data, mode="grid", gap_px=48):
    if mode not in {"grid", "hierarchy", "clusters"}:
        raise GlassError("Layout mode must be grid, hierarchy, or clusters")
    if type(gap_px) is not int or not 0 <= gap_px <= 10000:
        raise GlassError("gap_px must be an integer from 0 to 10000")
    graph = topology(data)
    cards = {n["id"]: n for n in data.get("nodes", []) if n["type"] != "group"}
    if not cards:
        return
    memberships = graph["groups"]
    ordered = sorted(cards)
    columns = max(1, math.ceil(math.sqrt(len(cards))))
    bands = [ordered[i : i + columns] for i in range(0, len(ordered), columns)]
    if mode == "clusters":
        bands = [[key for key in c if key in cards] for c in graph["components"]]
    elif mode == "hierarchy":
        # Kahn layers; cycles form a final deterministic row, without recursion.
        remaining, bands = set(cards), []
        while remaining:
            layer = sorted(
                key
                for key in remaining
                if not any(
                    e["toNode"] == key and e["fromNode"] in remaining
                    for e in data.get("edges", [])
                )
            )
            if not layer:
                layer = sorted(remaining)
            bands.append(layer)
            remaining.difference_update(layer)
    y = 0
    for band in bands:
        x, height = 0, 0
        for key in band:
            node = cards[key]
            node["x"], node["y"] = x, y
            x += node["width"] + gap_px
            height = max(height, node["height"])
        if band:
            y += height + gap_px
    # Use original containment, then inner frames before outer frames.
    groups = sorted(
        (n for n in data.get("nodes", []) if n["type"] == "group"),
        key=lambda n: (n["width"] * n["height"], n["id"]),
    )
    indexed = {n["id"]: n for n in data.get("nodes", [])}
    resized = set(cards)
    for group in groups:
        children = [indexed[key] for key in memberships[group["id"]] if key in resized]
        if children:
            pad = max(24, gap_px // 2)
            group["x"] = min(n["x"] for n in children) - pad
            group["y"] = min(n["y"] for n in children) - pad - 24
            group["width"] = (
                max(n["x"] + n["width"] for n in children) - group["x"] + pad
            )
            group["height"] = (
                max(n["y"] + n["height"] for n in children) - group["y"] + pad
            )
        resized.add(group["id"])


def _set_frontmatter(text, key, value):
    _string(key, "Frontmatter key", nonempty=True)
    old, span, _ = _frontmatter(text)
    # A single-key serialization replaces only that entry. Other YAML source,
    # comments, styles, ordering, and the note body remain byte-for-byte intact.
    newline = "\r\n" if "\r\n" in text else "\n"
    try:
        import yaml
    except ImportError:
        try:

            def encode(item, plain=False):
                if isinstance(item, dict):
                    if any(not isinstance(k, str) for k in item):
                        raise TypeError("Frontmatter mapping keys must be strings")
                    return (
                        "{"
                        + ", ".join(
                            encode(k) + ": " + encode(v) for k, v in item.items()
                        )
                        + "}"
                    )
                if isinstance(item, list):
                    return "[" + ", ".join(encode(v) for v in item) + "]"
                if isinstance(item, float) and math.isfinite(item):
                    # PyYAML's YAML 1.1 resolver requires a decimal point in
                    # scientific notation, including inside flow collections.
                    mantissa, exponent, power = repr(item).partition("e")
                    if exponent and "." not in mantissa:
                        mantissa += ".0"
                    return mantissa + exponent + power
                if (
                    plain
                    and isinstance(item, str)
                    and re.fullmatch(r"[A-Za-z_][\w -]*", item)
                    and _stdlib_yaml_value(item) == item
                ):
                    return item
                return json.dumps(item, ensure_ascii=False, allow_nan=False)

            encoded = (
                encode(key, plain=True) + ": " + encode(value, plain=True) + newline
            )
        except (ValueError, TypeError, RecursionError) as exc:
            raise GlassError(
                "Frontmatter value must be JSON serializable without PyYAML"
            ) from exc
    else:
        try:
            encoded = yaml.safe_dump(
                {key: value}, allow_unicode=True, sort_keys=False
            ).replace("\n", newline)
        except yaml.YAMLError as exc:
            raise GlassError("Frontmatter value must be YAML serializable") from exc
    if span is None:
        updated = "---" + newline + encoded + "---" + newline + text
    else:
        start, end, spans = span
        if key not in old:
            updated = text[:end] + encoded + text[end:]
        else:
            if key not in spans:
                raise GlassError("Frontmatter key is not independently editable")
            a, b = spans[key]
            updated = text[: start + a] + encoded + text[start + b :]
    actual, _, _ = _frontmatter(updated)
    if actual != {**old, key: value}:
        raise GlassError(
            "Frontmatter edit would alter another key (YAML aliases or merges)"
        )
    return updated


def mutate_note(text, edits):
    for op in edits:
        action = op.get("op")
        if action == "set_frontmatter":
            text = _set_frontmatter(text, op.get("key"), op.get("value"))
        elif action == "replace_section":
            replacement = op.get("replacement")
            _string(replacement, "replacement")
            model = parse_note(text)
            if op.get("heading"):
                section = _section(model, op["heading"])
                start, end = section["body_start"], section["end"]
            else:
                search = op.get("search")
                _string(search, "search", nonempty=True)
                body = text[model["body_offset"] :]
                if body.count(search) != 1:
                    raise GlassError(
                        "Section search must match exactly once in note body"
                    )
                start = model["body_offset"] + body.index(search)
                end = start + len(search)
            text = text[:start] + replacement + text[end:]
        elif action == "append_section":
            _string(op.get("heading"), "heading", nonempty=True)
            _string(op.get("text"), "text")
            if "\n" in op["heading"] or "\r" in op["heading"]:
                raise GlassError("Section heading must be one line")
            newline = "\r\n" if "\r\n" in text else "\n"
            text += (
                ""
                if not text or text.endswith(newline * 2)
                else newline
                if text.endswith(newline)
                else newline * 2
            )
            text += "## " + op["heading"] + newline + op["text"] + newline
        else:
            raise GlassError(f"Unsupported note operation: {action}")
        parse_note(text)
    return text


def mutate_canvas(data, edits):
    data = copy.deepcopy(data)
    nodes, edges = data.setdefault("nodes", []), data.setdefault("edges", [])
    changed, nudges = set(), []
    baseline = {tuple(pair) for pair in topology(data)["overlaps"]}
    for op in edits:
        action = op.get("op")
        if action == "add_node":
            node = {
                key: value
                for key, value in op.items()
                if key not in {"op", "node_type", "auto_nudge", "gap_px"}
            }
            node["type"] = op.get("node_type")
            nodes.append(node)
            changed.add(node.get("id"))
        elif action == "update_node":
            matches = [n for n in nodes if n["id"] == op.get("id")]
            if not matches:
                raise GlassError("Unknown node id")
            allowed = {
                "op",
                "id",
                "text",
                "label",
                "x",
                "y",
                "width",
                "height",
                "color",
                "auto_nudge",
                "gap_px",
            }
            if set(op) - allowed:
                raise GlassError("Unsupported node update field")
            matches[0].update(
                {k: v for k, v in op.items() if k not in {"op", "auto_nudge", "gap_px"}}
            )
            if set(op) & {"x", "y", "width", "height"}:
                changed.add(op["id"])
        elif action == "remove_node":
            if not any(n["id"] == op.get("id") for n in nodes):
                raise GlassError("Unknown node id")
            nodes[:] = [n for n in nodes if n["id"] != op["id"]]
            edges[:] = [
                e for e in edges if op["id"] not in {e["fromNode"], e["toNode"]}
            ]
        elif action == "add_edge":
            edges.append({k: v for k, v in op.items() if k != "op"})
        elif action == "remove_edge":
            if not any(e["id"] == op.get("id") for e in edges):
                raise GlassError("Unknown edge id")
            edges[:] = [e for e in edges if e["id"] != op["id"]]
        elif action == "auto_layout":
            auto_layout(data, op.get("mode", "grid"), op.get("gap_px", 48))
            changed.update(n["id"] for n in nodes)
        else:
            raise GlassError(f"Unsupported canvas operation: {action}")
        validate_canvas(data)
        if op.get("auto_nudge"):
            if type(op["auto_nudge"]) is not bool:
                raise GlassError("auto_nudge must be boolean")
            gap = op.get("gap_px", 48)
            if type(gap) is not int or not 0 <= gap <= 10000:
                raise GlassError("Invalid nudge gap")
            for node in nodes:
                if node["id"] != op.get("id") or node["type"] == "group":
                    continue
                before = {k: node[k] for k in ("x", "y")}
                others = [n for n in nodes if n is not node and n["type"] != "group"]
                for _ in range(len(others) + 1):
                    conflicts = [n for n in others if _overlaps(n, node)]
                    if not conflicts:
                        break
                    node["x"] = max(n["x"] + n["width"] for n in conflicts) + gap
                if before != {k: node[k] for k in ("x", "y")}:
                    nudges.append(
                        {
                            "id": node["id"],
                            "before": before,
                            "after": {k: node[k] for k in ("x", "y")},
                        }
                    )
    validate_canvas(data)
    graph = topology(data)
    if any(
        tuple(pair) not in baseline or changed.intersection(pair)
        for pair in graph["overlaps"]
    ):
        raise GlassError(
            "Canvas edit creates or moves overlapping cards; use auto_layout or auto_nudge"
        )
    return data, nudges


def _prose(data):
    return (
        "\n\n".join(n.get("text", n.get("label", "")) for n in data.get("nodes", []))
        + "\n"
        + "\n".join(e.get("label", "") for e in data.get("edges", []))
    )


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    before = read_text(session.path)
    edits = plan["edits"]
    validate_edits(edits)
    if anchor.locator.get("note"):
        files, _ = _vault_files(vault_root(session.path) or session.path.parent)
        selected = resolve_note(session.path, anchor.locator["note"], files)
        if selected != session.path:
            raise GlassError("Open the referenced note as the target before editing it")
    if session.path.suffix.lower() == ".canvas":
        original = parse_canvas(before)
        candidate, nudges = mutate_canvas(original, edits)
        after = json.dumps(candidate, ensure_ascii=False, indent=2) + "\n"
        old_prose, new_prose = _prose(original), _prose(candidate)
        evidence = {
            "json_canvas_1_0": True,
            "mechanics": topology(candidate),
            "nudges": nudges,
        }
    else:
        after = mutate_note(before, edits)
        old_prose, new_prose = before, after
        evidence = {"frontmatter_preserved": True, "note_parsed": True}
    lint = lint_prose_delta(
        old_prose, new_prose, register="auto", filename="obsidian.md"
    )
    if not lint["ok"]:
        raise GlassError("deai rejected new prose: " + json.dumps(lint["regressions"]))
    evidence["deai"] = lint

    def verify(prepared):
        actual = read_text(prepared[str(session.path)])
        if actual != after:
            raise GlassError("Staged Obsidian source differs from verified candidate")
        if session.path.suffix.lower() == ".canvas":
            parse_canvas(actual)
        else:
            parse_note(actual)
        return {"ok": True, "staged_source_verified": True}

    return {
        "units": [TextPatchUnit(str(session.path), before, after)],
        "verifications": evidence,
        "verifier": verify,
    }


def validate_edits(edits):
    """Enforce the public edit contract even for fixture or untyped callers."""
    if not isinstance(edits, list) or not edits:
        raise GlassError("A nonempty edit list is required")
    variants = {
        schema["properties"]["op"]["const"]: schema for schema in EDIT_SCHEMA["anyOf"]
    }
    for op in edits:
        if (
            not isinstance(op, dict)
            or not isinstance(op.get("op"), str)
            or op["op"] not in variants
        ):
            raise GlassError("Unknown Obsidian edit operation")
        schema = variants[op["op"]]
        if (
            set(schema["required"]) - op.keys()
            or op.keys() - schema["properties"].keys()
        ):
            raise GlassError("Missing or unsupported Obsidian edit fields")
        for key, value in op.items():
            rule = schema["properties"][key]
            expected = rule.get("type")
            valid = (
                expected is None
                or (expected == "integer" and type(value) is int)
                or (expected == "boolean" and type(value) is bool)
                or (expected == "string" and isinstance(value, str))
            )
            if not valid or ("enum" in rule and value not in rule["enum"]):
                raise GlassError(f"Invalid Obsidian edit field: {key}")
        if op["op"] == "replace_section" and bool(op.get("heading")) == bool(
            op.get("search")
        ):
            raise GlassError("replace_section needs exactly one heading or search")


def undo(session, tx_id=None):
    active = [
        tx for tx in session.journal.list_transactions() if tx["status"] == "active"
    ]
    if not active:
        raise GlassError("No active transaction to undo")
    tx_id = tx_id or active[-1]["tx_id"]
    transaction = next((tx for tx in active if tx["tx_id"] == tx_id), None)
    if transaction is None:
        raise GlassError("Unknown active transaction")

    def verify(prepared):
        for source, staged in prepared.items():
            candidate = read_text(staged)
            if Path(source).suffix.lower() == ".canvas":
                model = parse_canvas(candidate)
                allowed = {
                    tuple(pair)
                    for pair in topology(parse_canvas(read_text(source)))["overlaps"]
                }
                for unit in transaction["units"]:
                    if unit.get("path") == source:
                        allowed.update(
                            tuple(pair)
                            for pair in topology(parse_canvas(unit["before_text"]))[
                                "overlaps"
                            ]
                        )
                if any(
                    tuple(pair) not in allowed for pair in topology(model)["overlaps"]
                ):
                    raise GlassError("Undo would overlap cards changed by later edits")
            else:
                parse_note(candidate)
        return {"ok": True, "obsidian_undo_validated": True}

    return {"transaction": session.journal.undo(tx_id, verifier=verify)}


class ObsidianDesktopAdapter:
    """LaunchServices URI navigation; fail closed on ambiguous native windows."""

    bundle_id = "md.obsidian"
    target_hint = "Whole note or canvas · Select a citation to navigate"
    quick_start = [
        ["Ask", "Explore this note and its connections."],
        ["Edit", "Describe a change, then undo it in History."],
    ]

    def __init__(
        self,
        *,
        path=None,
        app_finder=None,
        app_launcher=None,
        window_lister=None,
        osascript_runner=None,
        open_timeout=10,
    ):
        self.path = path
        self.app_finder = app_finder or (lambda: find_mac_app("Obsidian"))
        self.launch_app = app_launcher or launch_mac_app
        self.windows = window_lister or list_cg_windows
        self.run = osascript_runner or run_osascript
        self.open_timeout = open_timeout

    def is_available(self):
        return (
            sys.platform == "darwin"
            and self.app_finder() is not None
            and (self.path is None or vault_root(self.path) is not None)
        )

    def _target(self, path):
        deadline = time.monotonic() + self.open_timeout
        while True:
            windows = [
                w
                for w in self.windows()
                if w.get("owner_name", "").lower() == "obsidian"
            ]
            root = vault_root(path)
            titles = {path.stem, path.name}
            if root:
                titles.update(
                    {
                        f"{path.stem} - {root.name}",
                        f"{path.stem} - {root.name} - Obsidian",
                    }
                )
            matches = [w for w in windows if w.get("title", "") in titles]
            if len(matches) == 1:
                window = matches[0]
                return NativeTarget(
                    **{
                        key: window[key]
                        for key in (
                            "window_id",
                            "pid",
                            "owner_name",
                            "title",
                            "bounds",
                            "screen_bounds",
                        )
                        if key in window
                    }
                )
            if time.monotonic() >= deadline:
                raise GlassError(f"No unambiguous Obsidian window for {path.name}")
            time.sleep(0.1)

    def _open(self, path, heading=None):
        app = self.app_finder()
        if app is None:
            raise GlassError("Obsidian.app is unavailable")
        reference = str(path.resolve()) + ("#" + heading if heading else "")
        self.launch_app(app, "obsidian://open?path=" + quote(reference, safe=""))

    def open_and_target(self, path, *, sheet=None):
        if path is None or not self.is_available():
            raise GlassError(
                "Native Obsidian requires an existing target and Obsidian.app"
            )
        self._open(path)
        return self._target(path)

    def flush_unsaved_changes(self, target, path):
        current = self._target(path)
        if current.window_id != target.window_id:
            raise GlassError("Obsidian target window changed")
        before = path.read_bytes()
        # Obsidian saves continuously. The save command is directed only at the
        # verified foreground window; no clipboard or document text is scripted.
        self.run(
            """on run argv
tell application id "md.obsidian" to activate
tell application "System Events"
    tell process "Obsidian"
        if name of front window is not item 1 of argv then error "Obsidian window changed"
        keystroke "s" using command down
    end tell
end tell
return "saved"
end run""",
            [current.title],
        )
        deadline, previous, stable = time.monotonic() + self.open_timeout, None, 0
        while True:
            content = path.read_bytes()
            stable = stable + 1 if content == previous else 0
            if stable >= 3:
                return content != before
            if time.monotonic() >= deadline:
                raise GlassError("Obsidian save did not settle")
            previous = content
            time.sleep(0.1)

    def read_selection(self, target, path):
        # Obsidian has no supported scripting selection API. Whole-document
        # scope is explicit instead of inventing a node from screen geometry.
        return None

    def navigate_citation(self, target, path, citation):
        label = citation.strip()
        token = (
            label
            if label.startswith("[[")
            else label.removeprefix("[").removesuffix("]")
        )
        pill = extract_citation(label, token)
        if pill is None:
            return False
        loc = pill.locator
        if "node_id" in loc or "card_title" in loc:
            # Standard Obsidian URIs have no node-focus operation.
            return False
        files, _ = _vault_files(vault_root(path) or path.parent)
        destination = resolve_note(path, loc.get("note", ""), files)
        if destination is None:
            return False
        self._open(destination, loc.get("heading"))
        return True

    def reload_from_disk(self, target, path):
        # Obsidian's file watcher reloads source. Reopening the same URI selects
        # the target again, rather than closing a potentially dirty window.
        self._open(path)
        return self._target(path)


STYLE = """<style>
.obsidian-surface{--card:#fff;--board:#edf1f6;--ink:#24354b;--line:#75849c;--accent:#69519c;color:var(--ink);font:15px/1.5 'Avenir Next',system-ui,sans-serif}
@media(prefers-color-scheme:dark){.obsidian-surface{--card:#263449;--board:#172235;--ink:#e2eaf5;--line:#a6b1c5;--accent:#c1a4f1}}
.obsidian-surface .canvas-tools{display:flex;gap:12px;align-items:center;padding:10px 14px;background:var(--card)}
.obsidian-surface .canvas-tools span{font-size:13px}.obsidian-board{display:block;width:100%;height:75vh;min-height:320px;background:var(--board);touch-action:none}
.obsidian-surface .canvas-card{box-sizing:border-box;width:100%;height:100%;overflow:auto;background:var(--card);border:2px solid var(--node-color,var(--line));border-radius:8px;padding:14px;color:var(--ink);white-space:pre-wrap;overflow-wrap:anywhere}
.obsidian-surface .canvas-card small{display:block;color:var(--accent);margin-bottom:8px}.obsidian-surface [data-glass-select]:focus{outline:3px solid var(--accent);outline-offset:3px}
.obsidian-surface .group-frame{fill:none;stroke:var(--node-color,var(--line));stroke-width:2;stroke-dasharray:8 5}.obsidian-surface .edge{fill:none;stroke:var(--line);stroke-width:2}
.obsidian-surface text{fill:var(--ink);font:14px 'Avenir Next',system-ui,sans-serif}.obsidian-surface .note{max-width:74ch;margin:0 auto;padding:32px 24px;background:var(--card)}
.obsidian-surface .note-body{white-space:pre-wrap;overflow-wrap:anywhere;font:17px/1.65 Charter,Georgia,serif}.obsidian-surface .note-section{border:0;border-left:3px solid var(--line);padding:8px 14px;margin:20px 0 8px;text-align:left;background:transparent;font-size:20px}
.obsidian-surface .wiki{font:inherit;color:var(--accent);border:1px solid var(--accent);border-radius:12px;padding:0 7px;background:transparent;white-space:normal}
.obsidian-surface .properties{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:24px}.obsidian-surface .property{border:1px solid var(--line);padding:3px 8px;border-radius:5px;font-size:13px}
.obsidian-surface .backlinks{border-top:1px solid var(--line);margin-top:28px;padding-top:16px}.obsidian-surface .backlinks p{margin:8px 0 16px;font-size:13px}
</style>"""

STUDIO_SCRIPT = """(() => {
function bind(){
 const svg=document.querySelector('.obsidian-board');if(!svg||svg.dataset.bound)return;svg.dataset.bound='1';
 const original=svg.getAttribute('viewBox').split(' ').map(Number);let drag=null;
 const view=()=>svg.getAttribute('viewBox').split(' ').map(Number);
 const put=v=>svg.setAttribute('viewBox',v.join(' '));
 const point=e=>new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
 const zoom=(factor,p)=>{const v=view(),w=Math.max(original[2]/20,Math.min(original[2]*20,v[2]*factor)),r=w/v[2];put([p.x-(p.x-v[0])*r,p.y-(p.y-v[1])*r,w,v[3]*r]);};
 svg.addEventListener('wheel',e=>{e.preventDefault();zoom(e.deltaY>0?1.12:1/1.12,point(e));},{passive:false});
 svg.addEventListener('pointerdown',e=>{if(e.button!==1&&(e.button!==0||e.target.closest('[data-glass-select]')))return;e.preventDefault();drag={id:e.pointerId,p:point(e),v:view()};svg.setPointerCapture(e.pointerId);});
 svg.addEventListener('pointermove',e=>{if(!drag||drag.id!==e.pointerId)return;const p=point(e),v=view();put([v[0]+drag.p.x-p.x,v[1]+drag.p.y-p.y,v[2],v[3]]);});
 const release=e=>{if(drag&&drag.id===e.pointerId){if(svg.hasPointerCapture(e.pointerId))svg.releasePointerCapture(e.pointerId);drag=null;}};
 svg.addEventListener('pointerup',release);svg.addEventListener('pointercancel',release);
 svg.addEventListener('keydown',e=>{const card=e.target.closest('[data-glass-select]');if(card&&(e.key==='Enter'||e.key===' ')){e.preventDefault();card.dispatchEvent(new MouseEvent('click',{bubbles:true}));return;}const v=view(),p={x:v[0]+v[2]/2,y:v[1]+v[3]/2};if(e.key==='+'||e.key==='='){e.preventDefault();zoom(1/1.2,p);}else if(e.key==='-'){e.preventDefault();zoom(1.2,p);}else if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();const d=v[2]/10;put([v[0]+(e.key==='ArrowLeft'?-d:e.key==='ArrowRight'?d:0),v[1]+(e.key==='ArrowUp'?-d:e.key==='ArrowDown'?d:0),v[2],v[3]]);}});
 document.querySelector('[data-canvas-fit]').addEventListener('click',()=>put(original));
}
window.addEventListener('glass:surface-render',bind);bind();
})();"""


def _esc(value):
    return html.escape(str(value), quote=True)


def _wiki_html(text):
    parts, offset = [], 0
    for match in WIKI.finditer(text):
        parts.append(_esc(text[offset : match.start()]))
        target = match[2]
        label = target.split("|", 1)[-1]
        parts.append(
            f'<button class="wiki" data-glass-select="wiki:{_esc(target)}" data-glass-label="Note · {_esc(label)}">{_esc(label)}</button>'
        )
        offset = match.end()
    parts.append(_esc(text[offset:]))
    return "".join(parts)


def _endpoint(node, side):
    x, y, w, h = (node[k] for k in ("x", "y", "width", "height"))
    return {
        "top": (x + w / 2, y),
        "bottom": (x + w / 2, y + h),
        "left": (x, y + h / 2),
        "right": (x + w, y + h / 2),
    }[side]


def _canvas_html(data):
    nodes = data.get("nodes", [])
    x = min((n["x"] for n in nodes), default=0) - 48
    y = min((n["y"] for n in nodes), default=0) - 48
    width = max((n["x"] + n["width"] for n in nodes), default=600) - x + 48
    height = max((n["y"] + n["height"] for n in nodes), default=400) - y + 48
    parts = [
        '<div class="canvas-tools"><button data-canvas-fit>Fit board</button><span>Drag the background to pan. Scroll or use + / − to zoom.</span></div>',
        f'<svg class="obsidian-board" tabindex="0" aria-label="Spatial canvas" viewBox="{x} {y} {width} {height}">',
        '<defs><marker id="obs-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10" fill="context-stroke"/></marker></defs>',
    ]
    indexed = {n["id"]: n for n in nodes}
    for edge in data.get("edges", []):
        a, b = indexed[edge["fromNode"]], indexed[edge["toNode"]]
        start, end = (
            _endpoint(a, edge.get("fromSide", "right")),
            _endpoint(b, edge.get("toSide", "left")),
        )
        distance = max(48, abs(end[0] - start[0]) / 2, abs(end[1] - start[1]) / 2)

        def control(point, side):
            dx, dy = {
                "top": (0, -1),
                "bottom": (0, 1),
                "left": (-1, 0),
                "right": (1, 0),
            }[side]
            return point[0] + dx * distance, point[1] + dy * distance

        c1, c2 = (
            control(start, edge.get("fromSide", "right")),
            control(end, edge.get("toSide", "left")),
        )
        d = f"M{start[0]} {start[1]} C{c1[0]} {c1[1]} {c2[0]} {c2[1]} {end[0]} {end[1]}"
        color = COLORS.get(edge.get("color"), edge.get("color", "var(--line)"))
        markers = (
            ' marker-start="url(#obs-arrow)"' if edge.get("fromEnd") == "arrow" else ""
        ) + (
            ' marker-end="url(#obs-arrow)"'
            if edge.get("toEnd", "arrow") == "arrow"
            else ""
        )
        parts.append(
            f'<g role="button" tabindex="0" data-glass-select="edge:{_esc(edge["id"])}" data-glass-label="Edge · {_esc(edge.get("label", edge["id"]))}"><path class="edge" style="stroke:{color}" d="{d}"{markers}/><text x="{(start[0] + end[0]) / 2}" y="{(start[1] + end[1]) / 2 - 8}">{_esc(edge.get("label", ""))}</text></g>'
        )
    for node in nodes:
        label = node.get(
            "text", node.get("label", node.get("file", node.get("url", node["id"])))
        )
        preview = label[:160]
        color = COLORS.get(node.get("color"), node.get("color", "var(--line)"))
        attrs = f'role="button" tabindex="0" data-glass-select="node:{_esc(node["id"])}" data-glass-label="Card · {_esc(preview)}" style="--node-color:{color}"'
        x, y, w, h = (node[k] for k in ("x", "y", "width", "height"))
        if node["type"] == "group":
            parts.append(
                f'<g {attrs}><rect class="group-frame" x="{x}" y="{y}" width="{w}" height="{h}"/><text x="{x + 12}" y="{y + 22}">{_esc(label)}</text></g>'
            )
        else:
            parts.append(
                f'<foreignObject x="{x}" y="{y}" width="{w}" height="{h}"><div xmlns="http://www.w3.org/1999/xhtml" class="canvas-card" {attrs}><small>{_esc(node["type"].capitalize())}</small>{_wiki_html(label)}</div></foreignObject>'
            )
    if not nodes:
        parts.append(
            '<text x="24" y="40">This board is empty. Describe the cards you want to add.</text>'
        )
    return "".join(parts) + "</svg>"


def studio_state(session):
    text = read_text(session.path)
    if session.path.suffix.lower() == ".canvas":
        data = parse_canvas(text)
        graph = topology(data)
        body = _canvas_html(data)
        subtitle = f"{len(data.get('nodes', []))} cards · {len(data.get('edges', []))} connections"
        health = (
            f"{len(graph['overlaps'])} overlapping pairs"
            if graph["overlaps"]
            else "No overlapping cards"
        )
    else:
        model = parse_note(text)
        chips = "".join(
            f'<span class="property">{_esc(k)}: {_esc(json.dumps(v, ensure_ascii=False))}</span>'
            for k, v in model["frontmatter"].items()
        )
        body = (
            '<article class="note"><div class="properties">'
            + chips
            + '</div><div class="note-body">'
        )
        offset = model["body_offset"]
        for section in model["headings"]:
            body += _wiki_html(text[offset : section["start"]])
            heading = _esc(section["heading"])
            body += f'<button class="note-section" data-glass-select="sec:{heading}" data-glass-label="Section · {heading}">{heading}</button>\n'
            offset = section["body_start"]
        body += (
            _wiki_html(text[offset:])
            + '</div><div class="backlinks"><strong>Linked from</strong>'
        )
        links = backlinks(session.path)
        for item in links["items"]:
            body += f'<p><button class="wiki" data-glass-select="wiki:{_esc(item["note"])}">{_esc(item["note"])}</button><br>{_esc(item["snippet"])}</p>'
        if not links["items"]:
            body += "<p>No backlinks found in the scanned notes.</p>"
        if links["truncated"]:
            body += "<p>Backlink scan reached its limit. More references may exist.</p>"
        body += "</div></article>"
        subtitle = f"{len(model['headings'])} sections · {len(model['outgoing'])} links"
        health = "Vault note"
    return {
        "title": session.path.name,
        "subtitle": subtitle,
        "health": health,
        "view_html": STYLE + '<div class="obsidian-surface">' + body + "</div>",
        "script": STUDIO_SCRIPT,
    }


def _schema(op, properties, required):
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["op", *required],
        "properties": {"op": {"const": op}, **properties},
    }


S = {"type": "string"}
INTEGER = {"type": "integer"}
GEOMETRY = {k: INTEGER for k in ("x", "y", "width", "height")}
NUDGE = {"auto_nudge": {"type": "boolean"}, "gap_px": {"type": "integer", "minimum": 0}}
EDIT_SCHEMA = {
    "anyOf": [
        _schema(
            "add_node",
            {
                "id": S,
                "node_type": {"enum": ["text", "file", "link", "group"]},
                **GEOMETRY,
                **NUDGE,
                **{
                    k: S
                    for k in (
                        "text",
                        "file",
                        "url",
                        "label",
                        "color",
                        "subpath",
                        "background",
                        "backgroundStyle",
                    )
                },
            },
            ["id", "node_type", *GEOMETRY],
        ),
        _schema(
            "update_node",
            {
                "id": S,
                **GEOMETRY,
                **NUDGE,
                **{k: S for k in ("text", "label", "color")},
            },
            ["id"],
        ),
        _schema("remove_node", {"id": S}, ["id"]),
        _schema(
            "add_edge",
            {
                k: S
                for k in (
                    "id",
                    "fromNode",
                    "toNode",
                    "fromSide",
                    "toSide",
                    "fromEnd",
                    "toEnd",
                    "label",
                    "color",
                )
            },
            ["id", "fromNode", "toNode"],
        ),
        _schema("remove_edge", {"id": S}, ["id"]),
        _schema(
            "auto_layout",
            {"mode": {"enum": ["grid", "hierarchy", "clusters"]}, "gap_px": INTEGER},
            [],
        ),
        _schema(
            "replace_section",
            {k: S for k in ("heading", "search", "replacement")},
            ["replacement"],
        ),
        _schema("append_section", {"heading": S, "text": S}, ["heading", "text"]),
        _schema("set_frontmatter", {"key": S, "value": {}}, ["key", "value"]),
    ]
}

SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="obsidian",
    anchor_kind="obsidian_node",
    suffixes=(".canvas",),
    schemes=("obsidian",),
    match_target=match_target,
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    whole_label="Whole note or canvas",
    target_hint="Select a card, section, or note link",
    subject_singular="card or section",
    subject_plural="cards and notes",
    edit_schemas={"obsidian": EDIT_SCHEMA},
    default_schema_key="obsidian",
    grammar="Use obsidian operations. Canvas: add_node, update_node, remove_node, add_edge, remove_edge, auto_layout (grid/hierarchy/clusters). Note: replace_section replaces the body under one unique heading (including its subsections), or one unique search in the body; append_section; set_frontmatter changes only one key. Preserve other content. Node coordinates are integers, dimensions positive. New or moved cards must not overlap. Use auto_nudge:true or auto_layout when needed. Cite [Node id], [Card: title], [Note: name], [#heading], or [[Note#Heading]]. File previews and backlinks are bounded; report truncation rather than claiming exhaustive coverage.",
    build_context=build_context,
    apply_edits=apply_edits,
    undo=undo,
    studio_state=studio_state,
    target_briefing=lambda session: {
        "format": (
            "JSON Canvas 1.0"
            if session.path.suffix.lower() == ".canvas"
            else "Obsidian Markdown"
        )
    },
    desktop_adapter_factory=lambda session, args: ObsidianDesktopAdapter(
        path=session.path
    ),
)

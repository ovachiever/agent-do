"""Offline, snapshot-based documentation parity. No source is imported or executed.

Surfaces are dictionaries carrying entity_id, path, line, surface_kind,
summary_text and subcommands. Parser completeness is explicit: a partial parser
must never be compared as a complete command catalog. All findings use rules'
public schema; the graph and branch evaluator accept immutable tree readers.

This module owns deterministic doc_rot checks. hygiene.py selects the snapshot,
including a turn manifest's baseline_head; first_principles_review.py owns the
separate optional architectural review. Model calls do not enter this graph.
"""

from __future__ import annotations

import ast
import copy
from functools import lru_cache
from collections import Counter, defaultdict
import fnmatch
import json
from pathlib import PurePosixPath
import re

EXCLUDED = frozenset(
    """.git node_modules .venv venv vendor third_party dist build
    target out .next .turbo .cache __pycache__ .dev .handoff .manna .zpc test tests
    __tests__ fixtures testdata examples archive .archive""".split()
)
UNITS = frozenset(("packages", "apps", "crates", "services", "tools"))
MODULE_DIRS = frozenset(
    ("surfaces", "plugins", "adapters", "providers", "drivers", "commands", "routes")
)
SOURCE_EXT = frozenset(
    (".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".rs", ".go", ".swift")
)
NUMBERS = dict(
    zip(
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(),
        range(1, 21),
    )
)
NUMBER = r"(?:\d+|" + "|".join(NUMBERS) + r")"
NOUNS = (
    "surfaces scenes verbs subcommands commands endpoints routes packages crates plugins adapters providers runtimes roles tools rules passes archetypes layers tiers hooks sprites assets suites"
).split()
SINGULAR = {n: n[:-1] for n in NOUNS}
SINGULAR["passes"] = "pass"
NOUN = (
    "(?:"
    + "|".join(sorted(set(NOUNS) | set(SINGULAR.values()), key=len, reverse=True))
    + ")"
)
COUNT = re.compile(
    r"(?<![\w.\-])(?P<number>"
    + NUMBER
    + r")(?:\s+|\s*-\s*)(?P<qualifier>(?:[a-zA-Z][\w-]*\s+){0,5}?)(?P<noun>"
    + NOUN
    + r")\b",
    re.I,
)
PARTITION = re.compile(
    r"\b("
    + NUMBER
    + r")\s+([a-z]+)\s*(?:\+|and)\s*("
    + NUMBER
    + r")\s+([a-z]+)\s+("
    + NOUN
    + r")\b",
    re.I,
)
HAS_NUMBER = re.compile(r"\b(?:\d+|" + "|".join(NUMBERS) + r")\b")

MODIFIERS = frozenset(
    "live bundled registered supported built-in canonical native interactive total cli top-level available public".split()
)


def eligible(path):
    parts = path.split("/")
    return not any(p.lower() in EXCLUDED for p in parts[:-1])


def public_module(path):
    p = PurePosixPath(path)
    return (
        eligible(path)
        and p.suffix in SOURCE_EXT
        and not p.name.startswith(("_", ".", "test_"))
        and not re.search(r"(?:_test|\.test|\.spec)\.", p.name)
        and p.stem not in ("mod", "index")
    )


def changelog_unreleased_slice(text):
    """Return active text padded with newlines to retain original line numbers."""
    lines = text.splitlines(keepends=True)
    fence, start, stop = None, None, len(lines)
    for index, line in enumerate(lines):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence:
            continue
        if start is None:
            if re.match(r"^##\s+\[?Unreleased\b\]?", line, re.I):
                start = index
        elif re.match(r"^#{1,2}\s+\S", line):
            stop = index
            break
    return "\n" * start + "".join(lines[start:stop]) if start is not None else ""


def active_text(path, text):
    from rules import evergreen_doc

    if PurePosixPath(path).name.lower() == "changelog.md":
        return changelog_unreleased_slice(text)
    return text if evergreen_doc(path) else ""


def entity_for(path):
    parts = path.split("/")
    for i, part in enumerate(parts[:-1]):
        if part in UNITS and i + 1 < len(parts):
            slug = parts[i + 1]
            return slug.removeprefix("agent-"), "/".join(parts[: i + 2])
    if parts[0] == "bin" and len(parts) > 1:
        return PurePosixPath(parts[-1]).stem.removeprefix("agent-"), path
    return "@repo", ""


def surface(entity, path, line, kind, summary="", commands=(), complete=False, **extra):
    return dict(
        entity_id=entity,
        path=path,
        line=line,
        surface_kind=kind,
        summary_text=summary,
        subcommands=sorted(set(commands)),
        commands_complete=complete,
        **extra,
    )


def _literal(node, constants):
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.Tuple, ast.List)):
        values = [_literal(x, constants) for x in node.elts]
        return values if all(isinstance(x, str) for x in values) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left, constants), _literal(node.right, constants)
        if isinstance(left, str) and isinstance(right, str):
            return left + right
    return None


def _statements(node, source_lines=None):
    """Visit declaration/control-flow statements, not every expression operand."""
    if source_lines is not None and isinstance(
        node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    ):
        start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
        block = "".join(source_lines[start : node.end_lineno])
        if not any(
            marker in block
            for marker in (
                "ArgumentParser",
                "add_parser",
                "add_subparsers",
                "@click.",
                "@app.command",
            )
        ):
            return
    yield node
    value = getattr(node, "value", None)
    if isinstance(value, ast.Call):
        yield value
    for field in ("body", "orelse", "finalbody", "handlers"):
        children = getattr(node, field, ())
        if isinstance(children, list):
            for child in children:
                yield from _statements(child, source_lines)


@lru_cache(maxsize=128)
def _python(path, text, entity):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    constants = {"__doc__": ast.get_docstring(tree, clean=False)}
    locations = {"__doc__": tree.body[0].lineno if constants["__doc__"] else 1}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = _literal(node.value, constants)
                    locations[target.id] = (
                        node.value.lineno if node.value else node.lineno
                    )
    out, commands, unresolved = [], set(), False
    parser_names, groups, child_parsers = set(), set(), set()
    parser_count = 0
    calls = list(_statements(tree, text.splitlines(keepends=True)))
    # Track parser object ownership so nested add_parser calls do not become roots.
    for node in calls:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            name = getattr(call.func, "attr", getattr(call.func, "id", ""))
            targets = [x.id for x in node.targets if isinstance(x, ast.Name)]
            if name == "ArgumentParser":
                parser_count += 1
                parser_names.update(targets)
            elif name == "add_parser":
                child_parsers.update(targets)
    for node in calls:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            if getattr(call.func, "attr", "") == "add_subparsers":
                owner = getattr(call.func.value, "id", "")
                if owner in parser_names and owner not in child_parsers:
                    groups.update(x.id for x in node.targets if isinstance(x, ast.Name))
    loop_values = {}
    conditional_calls = set()
    for parent in calls:
        if isinstance(parent, (ast.If, ast.Try, ast.While)):
            conditional_calls.update(
                id(child)
                for child in ast.walk(parent)
                if isinstance(child, ast.Call)
                and getattr(child.func, "attr", "") == "add_parser"
            )
    for node in calls:
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            values = _literal(node.iter, constants)
            if isinstance(values, list):
                for child in ast.walk(node):
                    if isinstance(child, ast.Call):
                        loop_values[id(child)] = {node.target.id: values}
    command_line = 1
    for node in calls:
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name == "ArgumentParser":
                kw = {x.arg: x.value for x in node.keywords}
                desc = _literal(kw.get("description"), constants)
                if isinstance(desc, str):
                    source = kw["description"]
                    line = (
                        locations.get(source.id, source.lineno)
                        if isinstance(source, ast.Name)
                        else source.lineno
                    )
                    prog = _literal(kw.get("prog"), constants)
                    out.append(
                        surface(
                            entity,
                            path,
                            line,
                            "cli",
                            desc,
                            name=prog if isinstance(prog, str) else entity,
                        )
                    )
            elif name == "add_parser" and getattr(node.func.value, "id", "") in groups:
                command_line = node.lineno
                unresolved |= id(node) in conditional_calls
                value = _literal(node.args[0], constants) if node.args else None
                if isinstance(value, str):
                    commands.add(value)
                elif (
                    node.args
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in loop_values.get(id(node), {})
                ):
                    commands.update(loop_values[id(node)][node.args[0].id])
                else:
                    unresolved = True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                call = dec if isinstance(dec, ast.Call) else None
                func = call.func if call else dec
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "command"
                    and getattr(func.value, "id", "") in ("app", "click")
                ):
                    value = (
                        _literal(call.args[0], constants)
                        if call and call.args
                        else node.name.replace("_", "-")
                    )
                    if isinstance(value, str):
                        commands.add(value)
                    doc = ast.get_docstring(node, clean=False)
                    if doc:
                        out.append(
                            surface(
                                entity, path, node.body[0].lineno, "cli_command", doc
                            )
                        )
    if constants["__doc__"] and not any(
        s["summary_text"] == constants["__doc__"] for s in out
    ):
        out.insert(
            0, surface(entity, path, locations["__doc__"], "cli", constants["__doc__"])
        )
    if commands or groups:
        out.append(
            surface(
                entity,
                path,
                command_line,
                "cli_commands",
                commands=commands,
                complete=bool(groups) and not unresolved and parser_count == 1,
            )
        )
    return out


def _unquote(text):
    text = text.strip()
    if text[:1] in ('"', "'") and text[-1:] == text[:1]:
        try:
            return ast.literal_eval(text)
        except (SyntaxError, ValueError):
            return text[1:-1]
    return text


@lru_cache(maxsize=16)
def _catalog(path, text):
    """Read just the catalog's scalar summary/list/map fields, including YAML folds.

    Registry YAML permits indentless sequences and folded plain scalars beyond
    the policy YAML subset. This reader never interprets tags, anchors or code.
    """
    out, entity, section, current = [], None, None, None
    in_tools = False
    commands = []
    entry_line = 1

    def finish():
        if entity and section is not None:
            out.append(
                surface(
                    entity,
                    path,
                    entry_line,
                    "manifest_commands",
                    commands=commands,
                    complete=True,
                )
            )

    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line == "tools:":
            in_tools = True
            continue
        if not in_tools:
            continue
        if not line.startswith(" "):
            finish()
            break
        entry = re.match(r"^  ([\w-]+):\s*$", line)
        if entry:
            finish()
            entity, entry_line = entry[1], number
            section, current, commands = None, None, []
            continue
        field = re.match(r"^    (\w+):\s*(.*)$", line)
        if field:
            section, value = field.groups()
            current = None
            if section == "description":
                current = surface(entity, path, number, "manifest", _unquote(value))
                out.append(current)
            continue
        if section == "commands":
            command = re.match(r"^      ([\w -]+):", line)
            if command:
                commands.append(command[1].split()[0])
        elif section == "capabilities":
            bullet = re.match(r"^    - (.*)", line)
            if bullet:
                current = surface(entity, path, number, "manifest", _unquote(bullet[1]))
                out.append(current)
            elif current and line.startswith("      "):
                current["summary_text"] += " " + line.strip()
        elif section == "description" and current and line.startswith("      "):
            current["summary_text"] += " " + line.strip()
    else:
        finish()
    return out


def _toml_fields(text):
    """Extract literal manifest scalars/arrays on Python 3.9, without dependencies."""
    section, result = "", {}
    rows = text.splitlines()
    i = 0
    while i < len(rows):
        line = rows[i].strip()
        i += 1
        if line.startswith("["):
            section = line.strip("[]")
            continue
        match = re.match(r"([\w-]+)\s*=\s*(.+)", line)
        if not match:
            continue
        key, value = match.groups()
        number = i
        if value.startswith("["):
            while "]" not in value and i < len(rows):
                value += rows[i].split("#")[0]
                i += 1
        try:
            parsed = ast.literal_eval(value)
        except (SyntaxError, ValueError):
            continue
        result[section + "." + key] = (parsed, number)
    return result


@lru_cache(maxsize=64)
def _rust(path, text, entity):
    out = []
    for m in re.finditer(r"#\[command\((.*?)\)\]", text, re.S):
        about = re.search(r'\babout\s*=\s*"((?:\\.|[^"\\])*)"', m[1])
        if about:
            out.append(
                surface(
                    entity,
                    path,
                    text.count("\n", 0, m.start(1) + about.start(1)) + 1,
                    "cli",
                    about[1],
                )
            )
    for m in re.finditer(
        r"((?:[ \t]*///[^\n]*\n)+)\s*#\[derive\([^]]*\bParser\b[^]]*\)\]", text
    ):
        out.append(
            surface(
                entity,
                path,
                text.count("\n", 0, m.start()) + 1,
                "cli",
                re.sub(r"(?m)^\s*/// ?", "", m[1]),
            )
        )
    # Mask lexical comments and strings before delimiting enums. Commas/braces
    # inside help text or variant field attributes cannot delimit variants.
    lexical = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.S)
    masked = lexical.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    root_types = set()
    for m in re.finditer(
        r"#\[derive\([^]]*\bParser\b[^]]*\)\].*?struct\s+\w+\s*\{([^}]+)\}",
        masked,
        re.S,
    ):
        root_types.update(
            re.findall(r"#\[command\(subcommand\)\]\s*\w+\s*:\s*(\w+)", m[1])
        )
    for m in re.finditer(
        r"#\[derive\([^]]*\bSubcommand\b[^]]*\)\]\s*(?:pub\s+)?enum\s+(\w+)\s*\{",
        masked,
    ):
        depth, start, spans = 0, m.end(), []
        for pos in range(start, len(masked)):
            ch = masked[pos]
            if ch == "}" and depth == 0:
                spans.append((start, pos))
                break
            if ch in "({[":
                depth += 1
            elif ch in ")}]":
                depth -= 1
            if ch == "," and depth == 0:
                spans.append((start, pos))
                start = pos + 1
        commands = []
        for start, end in spans:
            chunk = re.sub(r"#\[[^]]*\]", "", masked[start:end]).strip()
            variant = re.match(r"(\w+)", chunk)
            if variant:
                renamed = re.search(
                    r'#\[command\(name\s*=\s*"([^"]+)"\)\]', text[start:end]
                )
                commands.append(
                    renamed[1]
                    if renamed
                    else re.sub(r"(?<!^)(?=[A-Z])", "-", variant[1]).lower()
                )
        complete = m[1] in root_types and "#[cfg" not in text[m.end() : pos]
        out.append(
            surface(
                entity,
                path,
                text.count("\n", 0, m.start()) + 1,
                "cli_commands",
                commands=commands,
                complete=complete,
            )
        )
    return out


def cli_manifest_source(path):
    """Files whose text participates in static CLI or manifest extraction."""
    p = PurePosixPath(path)
    return eligible(path) and (
        p.name in ("package.json", "Cargo.toml", "pyproject.toml", "registry.yaml")
        or p.suffix in SOURCE_EXT | {".sh", ".bash", ".cjs"}
        or (path.startswith(("bin/", "tools/")) and not p.suffix)
    )


def extract_cli_and_manifest_surfaces(paths, read_text):
    """Statically extract summaries and provable command sets from a tree."""
    out = []
    for path in sorted(paths):
        if not cli_manifest_source(path):
            continue
        p = PurePosixPath(path)
        entity, _ = entity_for(path)
        if (
            entity == "@repo"
            and p.suffix in SOURCE_EXT
            and "/" in path
            and p.parts[0] not in ("src",)
        ):
            entity = path.rsplit(".", 1)[0]
        text = read_text(path) or ""
        if not text:
            continue
        if path == "registry.yaml":
            out.extend(copy.deepcopy(_catalog(path, text)))
        elif p.name == "package.json":
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            name = data.get("name", entity)
            if not isinstance(name, str):
                name = entity
            match = re.search(r'"description"\s*:', text)
            workspaces = data.get("workspaces", [])
            if isinstance(workspaces, dict):
                workspaces = workspaces.get("packages", [])
            out.append(
                surface(
                    entity,
                    path,
                    text.count("\n", 0, match.start()) + 1 if match else 1,
                    "manifest",
                    data.get("description", "") or "",
                    name=name,
                    workspaces=workspaces,
                    bins=data.get("bin", {}),
                )
            )
        elif p.name in ("Cargo.toml", "pyproject.toml"):
            fields = _toml_fields(text)
            prefix = "package" if p.name == "Cargo.toml" else "project"
            desc, line = fields.get(prefix + ".description", ("", 1))
            name = fields.get(prefix + ".name", (entity, 1))[0]
            out.append(
                surface(
                    entity,
                    path,
                    line,
                    "manifest",
                    desc,
                    name=name,
                    workspaces=fields.get("workspace.members", ([], 1))[0],
                )
            )
        elif p.suffix == ".py" and (
            any(
                token in text
                for token in (
                    "ArgumentParser",
                    "@click.",
                    "@app.command",
                    "typer.Typer",
                )
            )
            or p.stem in (entity, "main", "cli")
        ):
            # Cached analysis is content-addressed; callers own all returned data.
            out.extend(copy.deepcopy(_python(path, text, entity)))
        elif p.suffix in (".js", ".ts", ".mjs", ".cjs") and (
            "commander" in text or "Command" in text
        ):
            cli_name = re.search(r"\.name\(\s*([\"'])(.*?)\1\s*\)", text)
            commands = [
                m[1].split()[0]
                for m in re.finditer(r'\.command\(\s*[\'"]([^\'"]+)[\'"]', text)
            ]
            for m in re.finditer(r'\.description\(\s*([\'"])(.*?)\1\s*\)', text, re.S):
                out.append(
                    surface(
                        entity,
                        path,
                        text.count("\n", 0, m.start()) + 1,
                        "cli",
                        m[2],
                        name=cli_name[2] if cli_name else entity,
                    )
                )
            if commands:
                dynamic = re.search(r'\.command\(\s*[^\s\'"]', text)
                out.append(
                    surface(
                        entity,
                        path,
                        1,
                        "cli_commands",
                        commands=commands,
                        complete=not dynamic,
                    )
                )
        elif p.suffix == ".rs" and ("Parser" in text or "Subcommand" in text):
            out.extend(copy.deepcopy(_rust(path, text, entity)))
        elif p.suffix == ".go" and "cobra.Command" in text:
            for m in re.finditer(r"&cobra\.Command\s*\{([^}]+)\}", text, re.S):
                use = re.search(r"\bUse:\s*([\"`])(.*?)\1", m[1])
                for desc in re.finditer(
                    r'\b(?:Short|Long):\s*(["`])(.*?)\1', m[1], re.S
                ):
                    out.append(
                        surface(
                            entity,
                            path,
                            text.count("\n", 0, m.start(1) + desc.start(2)) + 1,
                            "cli",
                            desc[2],
                            name=use[2].split()[0]
                            if use and use[2].split()
                            else entity,
                        )
                    )
        elif p.suffix in (".sh", ".bash") or text.startswith(
            ("#!/bin/bash", "#!/usr/bin/env bash", "#!/bin/sh")
        ):
            for m in re.finditer(
                r"^#\s*(?:Description|Usage):\s*(.+)$", text[:4096], re.M | re.I
            ):
                out.append(
                    surface(
                        entity, path, text.count("\n", 0, m.start()) + 1, "cli", m[1]
                    )
                )
            usage = re.search(
                r'^[ \t]*(?:function\s+)?usage\s*\(\s*\)\s*\{.*?<<-?\s*[\'"]?(\w+)[\'"]?[^\n]*\n(.*?)\n[ \t]*\1\b',
                text,
                re.S | re.M,
            )
            if usage:
                out.append(
                    surface(
                        entity,
                        path,
                        text.count("\n", 0, usage.start(2)) + 1,
                        "cli",
                        usage[2],
                    )
                )
    # Manifests can define workspace units outside conventional packages/ paths.
    manifest_dirs = {}
    for item in out:
        if item["surface_kind"] == "manifest" and PurePosixPath(item["path"]).name in (
            "package.json",
            "Cargo.toml",
            "pyproject.toml",
        ):
            directory = str(PurePosixPath(item["path"]).parent)
            directory = "" if directory == "." else directory
            owner = item["entity_id"]
            if owner == "@repo" and directory:
                owner = item.get("name") or directory.rsplit("/", 1)[-1]
            manifest_dirs[directory] = owner
    for item in out:
        for directory in sorted(manifest_dirs, key=len, reverse=True):
            if directory and item["path"].startswith(directory + "/"):
                item["entity_id"] = manifest_dirs[directory]
                break
    owners = defaultdict(set)
    for item in out:
        if item["surface_kind"] == "cli_commands":
            owners[item["entity_id"]].add(item["path"])
    for item in out:
        if (
            item["surface_kind"] == "cli_commands"
            and len(owners[item["entity_id"]]) > 1
        ):
            item["commands_complete"] = False
    return out


def _number(value):
    return int(value) if value.isdigit() else NUMBERS[value.lower()]


def _prose(text, inline=True):
    from rules import _mask_markdown

    text = _mask_markdown(text, mask_inline_code=inline, mask_blockquotes=True)
    text = re.sub(r"https?://\S+|\bmn-[\da-f]+\b|#(?:L)?\d+\b", "", text)
    text = re.sub(
        r"\b(?:v?\d+\.\d+(?:\.\d+)*|\d{4}-\d\d-\d\d|\d+(?:ms|s|KB|MB|GB|%|x|\s*-bit))\b",
        "",
        text,
        flags=re.I,
    )
    return text.replace("**", "").replace("__", "")


def inventory_count_context(before, after, *, singular=False):
    """Reject bounds, subsets and attributive nouns rather than invent totals."""
    if re.search(
        r"\b(?:at least|at most|up to|first|top|last|next|more than|less than|over|under|about|roughly|approximately|as)\s*$",
        before,
        re.I,
    ) or re.search(r"(?:\d\s*(?:-|\.\.|to|of)\s*|\b(?:and|or)\s+)$", before, re.I):
        return False
    if re.match(
        r"\s+(?:of|per|each|that|which|were|was|asked|use|uses|measure|measures)\b",
        after,
        re.I,
    ):
        return False
    # A singular inventory noun must be the head of the quantified phrase.
    # In "one runtime selector", selector is the head, not runtime.
    return not singular or bool(
        re.match(
            r"\s*(?:$|[.,;:!?|)]|(?:and|but|with|for|in|across)\b)",
            after,
            re.I,
        )
    )


def count_claims(text, entity=""):
    """Yield semantic metrics, excluding examples, bounds, ranges and subsets."""
    if not HAS_NUMBER.search(text.lower()):
        return []
    clean = _prose(text)
    if re.search(
        r"\b(?:for example|e\.g\.|example:|step\s+\d|per[- ](?:step|request|page))\b",
        clean,
        re.I,
    ):
        return []
    claims, covered = [], []
    partitions = (
        PARTITION.finditer(clean) if "+" in clean or " and " in clean.lower() else ()
    )
    for m in partitions:
        a, qa, b, qb, noun = m.groups()
        noun = SINGULAR.get(noun.lower(), noun.lower())
        if qa.lower() in MODIFIERS or qb.lower() in MODIFIERS:
            continue
        claims.extend(
            [
                (qa.lower(), noun, _number(a), m.start()),
                (qb.lower(), noun, _number(b), m.start()),
                ("", noun, _number(a) + _number(b), m.start()),
            ]
        )
        covered.append(m.span())
    for m in COUNT.finditer(clean):
        if any(start <= m.start() < end for start, end in covered):
            continue
        before, after = clean[: m.start()], clean[m.end() :]
        noun = m["noun"].lower()
        singular = noun not in SINGULAR and "-" not in m[0]
        if not inventory_count_context(before, after, singular=singular):
            continue
        qualifier = m["qualifier"].lower().split()
        if any(
            x
            in (
                "of",
                "to",
                "or",
                "and",
                "for",
                "with",
                "has",
                "are",
                "is",
                "the",
                "a",
                "an",
                "from",
                "more",
                "other",
                "additional",
            )
            for x in qualifier
        ):
            continue
        qualifier = [x for x in qualifier if x not in MODIFIERS and x != entity.lower()]
        noun = m["noun"].lower()
        if "-" in m[0] and not qualifier:
            # A compound metric can carry its partition after the head noun:
            # '14-rule contract linter' differs from a '63-rule DOM gate'.
            partition = re.match(
                r"\s+([A-Za-z][A-Za-z +/-]*?)\s+(?:gate|linter|engine|system)\b", after
            )
            if partition:
                qualifier = partition[1].lower().split()
        if noun not in SINGULAR and "-" not in m[0] and _number(m["number"]) != 1:
            continue
        claims.append(
            (
                " ".join(qualifier),
                SINGULAR.get(noun, noun),
                _number(m["number"]),
                m.start(),
            )
        )
    return claims


def _entities(paths, surfaces):
    entities = {}
    for path in sorted(paths):
        if not eligible(path):
            continue
        entity, directory = entity_for(path)
        if entity != "@repo":
            entities.setdefault(
                entity,
                dict(
                    directory=directory, aliases={entity, "agent-" + entity, directory}
                ),
            )
    entities.setdefault("@repo", dict(directory="", aliases=set()))
    for s in surfaces:
        entity = s["entity_id"]
        e = entities.setdefault(
            entity, dict(directory="", aliases={entity, "agent-" + entity})
        )
        name = s.get("name")
        if PurePosixPath(s["path"]).name in (
            "package.json",
            "Cargo.toml",
            "pyproject.toml",
        ):
            directory = str(PurePosixPath(s["path"]).parent)
            e["directory"] = "" if directory == "." else directory
        if isinstance(name, str) and name != "@repo":
            e["aliases"].add(name)
    return entities


def _owner(path, entities):
    candidates = [
        (data["directory"], entity)
        for entity, data in entities.items()
        if data["directory"] and path.startswith(data["directory"] + "/")
    ]
    if candidates:
        directory, entity = max(candidates, key=lambda row: len(row[0]))
        return entity, directory
    return entity_for(path)


def _alias_index(entities):
    aliases = defaultdict(set)
    for entity, data in entities.items():
        for alias in data["aliases"]:
            if alias:
                aliases[alias.lower()].add(entity)
    return aliases


REFERENCE = re.compile(
    r"`[^`]+`|\bagent-do\s+[\w-]+|\bagent-[\w-]+|(?:tools|packages|apps|crates|services)/[\w-]+|@[\w-]+/[\w-]+|\*\*[^*]+\*\*"
)


def _named(text, aliases):
    """Only explicit identifiers own a summary, never words inside prose."""
    if not any(token in text for token in ("`", "agent-", "/", "**")):
        return set()
    result = set()
    for match in REFERENCE.finditer(text):
        candidate = match[0].strip("`*").rstrip("/.").lower()
        command = re.match(r"^agent-do\s+([\w-]+)(?:\s|$)", candidate)
        alias = command[1] if command else candidate
        result.update(aliases.get(alias, ()))
    return result


def doc_units(path, text, entities, index=None, include_qualitative=True):
    """Attribute sentence/row units, carrying only unambiguous heading/bullet scope."""
    index = index or _alias_index(entities)
    owner, _ = _owner(path, entities)
    primary = owner if owner != "@repo" else None
    heading_scopes, bullet_scope = [], None
    from rules import _mask_markdown

    clean = _mask_markdown(active_text(path, text), mask_blockquotes=True)
    for number, line in enumerate(clean.splitlines(), 1):
        stripped = line.lstrip()
        if not stripped:
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", line) if line.startswith("#") else None
        if heading:
            level = len(heading[1])
            heading_scopes = [
                (depth, e) for depth, e in heading_scopes if depth < level
            ]
            named = _named(heading[2], index)
            heading_scopes.append(
                (level, next(iter(named)) if len(named) == 1 else None)
            )
            bullet_scope = None
        bullet = re.match(r"^(\s*)[-*+]\s+", line) if stripped[0] in "-*+" else None
        if bullet and bullet_scope and len(bullet[1]) <= bullet_scope[0]:
            bullet_scope = None
        counted = bool(HAS_NUMBER.search(line.lower()))
        if not include_qualitative and not counted and not heading and not bullet:
            continue
        # A sentence containing two named entities is intentionally ambiguous.
        for unit in re.split(r"(?<=[.!?;])\s+(?=[A-Z`])", line):
            named = _named(unit, index)
            if len(named) > 1:
                continue
            inherited = (
                bullet_scope[1]
                if bullet_scope
                else next((e for _, e in reversed(heading_scopes) if e), None)
            )
            entity = next(iter(named)) if named else inherited or primary
            if entity is None:
                entity = "@repo"
            if bullet and len(named) == 1:
                bullet_scope = (len(bullet[1]), entity)
            if not include_qualitative and not counted:
                continue
            yield dict(
                entity_id=entity,
                path=path,
                line=number,
                summary_text=unit,
                surface_kind="doc",
                explicit=bool(named),
            )


def _path_glob(path, pattern):
    """Segment-aware globs: '*' never silently traverses a directory boundary."""
    parts, patterns = path.split("/"), pattern.split("/")

    def match(i, j):
        if j == len(patterns):
            return i == len(parts)
        if patterns[j] == "**":
            return match(i, j + 1) or (i < len(parts) and match(i + 1, j))
        return (
            i < len(parts)
            and fnmatch.fnmatchcase(parts[i], patterns[j])
            and match(i + 1, j + 1)
        )

    return match(0, 0)


def structural_inventories(paths, surfaces, profile, read_text, entities=None):
    from profile import minimal_yaml, validate_config

    validate_config(profile)
    result = []
    entities = entities or _entities(paths, surfaces)
    groups = defaultdict(list)
    units = defaultdict(set)
    for path in sorted(paths):
        if not eligible(path):
            continue
        parts = path.split("/")
        for i, part in enumerate(parts[:-1]):
            if part in UNITS and i + 1 < len(parts):
                units["/".join(parts[: i + 1])].add(parts[i + 1].removeprefix("agent-"))
        if public_module(path) and PurePosixPath(path).parent.name in MODULE_DIRS:
            p = PurePosixPath(path)
            groups[(str(p.parent), p.suffix)].append(p.stem)
    for (directory, suffix), members in sorted(groups.items()):
        if len(members) < 2:
            continue
        entity, entity_dir = _owner(directory + "/member" + suffix, entities)
        noun = directory.split("/")[-1]
        # Core adapters outside a plugin directory mean its count is not a total.
        siblings = [
            p
            for p in paths
            if public_module(p)
            and p.startswith(entity_dir + "/")
            and not p.startswith(directory + "/")
        ]
        cli_paths = {s["path"] for s in surfaces if s["surface_kind"].startswith("cli")}
        open_set = noun in (
            "surfaces",
            "plugins",
            "adapters",
            "providers",
            "drivers",
        ) and any(p not in cli_paths for p in siblings)
        nouns = (
            [noun + " modules", "plugin modules"]
            if open_set
            else [noun, noun + " modules"]
        )
        result.append(
            dict(
                name=directory,
                entity=entity,
                source=directory,
                nouns=nouns,
                members=sorted(members),
                count=len(members),
                require_members=False,
                open_set=open_set,
            )
        )
    for directory, members in sorted(units.items()):
        if directory == "tools" and "registry.yaml" in paths:
            continue  # The explicit registry owns the registered tool total.
        entity, _ = entity_for(directory)
        result.append(
            dict(
                name=directory,
                entity=entity,
                source=directory,
                nouns=[directory.split("/")[-1]],
                members=sorted(members),
                count=len(members),
                require_members=False,
            )
        )
    for s in surfaces:
        if s["surface_kind"] == "cli_commands" and s["commands_complete"]:
            result.append(
                dict(
                    name=s["path"] + ":commands",
                    entity=s["entity_id"],
                    source=s["path"],
                    nouns=["verbs", "subcommands"],
                    members=s["subcommands"],
                    count=len(s["subcommands"]),
                    require_members=False,
                )
            )
    ancestors = {
        "/".join(path.split("/")[:i])
        for path in paths
        if eligible(path)
        for i in range(1, len(path.split("/")))
    }
    for item in surfaces:
        workspaces = item.get("workspaces", [])
        if not isinstance(workspaces, list) or not workspaces:
            continue
        parent = str(PurePosixPath(item["path"]).parent)
        prefix = "" if parent == "." else parent + "/"
        members = sorted(
            directory
            for directory in ancestors
            if any(
                isinstance(pattern, str) and _path_glob(directory, prefix + pattern)
                for pattern in workspaces
            )
        )
        nouns = (
            ["crates", "workspace crates"]
            if item["path"].endswith("Cargo.toml")
            else ["packages", "workspace packages"]
        )
        result.append(
            dict(
                name=item["path"] + ":workspaces",
                entity=item["entity_id"],
                source=item["path"],
                nouns=nouns,
                members=members,
                count=len(members),
                require_members=False,
            )
        )
    for spec in profile.get("inventories", []):
        if spec["kind"] == "glob":
            members = sorted(
                PurePosixPath(p).stem
                for p in paths
                if _path_glob(p, spec["source"])
                and PurePosixPath(p).name != "__init__.py"
                and not any(_path_glob(p, x) for x in spec.get("exclude", []))
            )
        else:
            text = read_text(spec["source"])
            data = (
                json.loads(text) if spec["kind"] == "json_keys" else minimal_yaml(text)
            )
            for key in spec.get("key", "").split(".") if spec.get("key") else []:
                if not isinstance(data, dict) or key not in data:
                    raise ValueError(
                        "Inventory " + spec["name"] + " has no mapping key " + key
                    )
                data = data[key]
            if not isinstance(data, dict):
                raise ValueError(
                    "Inventory " + spec["name"] + " source must select a mapping"
                )
            members = sorted(str(x) for x in data)
        result.append(
            dict(
                spec,
                entity=spec.get("entity", "@repo"),
                members=members,
                count=len(members),
            )
        )
    return result


def _hit(rule, unit, message):
    from rules import finding

    return finding(
        "doc_rot",
        rule,
        unit["path"],
        unit["line"],
        message=message,
        excerpt=unit.get("summary_text", "").strip()[:240],
    )


def _rank(claim, entities):
    entity = entities[claim["entity_id"]]
    primary = entity["directory"] + "/README.md"
    if claim["path"] == primary:
        return 0
    if claim["surface_kind"] == "manifest":
        return 1
    if claim["path"] == "README.md":
        return 2
    return 3


def _contradictions(claims, entities):
    groups = defaultdict(list)
    for c in claims:
        groups[(c["entity_id"], c["qualifier"], c["noun"])].append(c)
    findings, authority = [], {}
    for key, group in sorted(groups.items()):
        docs = [c for c in group if c["surface_kind"] in ("doc", "manifest")]
        if not docs:
            continue
        # Count independent files, not repeated declarations within one source.
        votes = Counter(
            c["value"] for c in {(c["path"], c["value"]): c for c in docs}.values()
        )
        primary_votes = Counter(
            c["value"]
            for c in {
                (c["path"], c["value"]): c for c in docs if _rank(c, entities) < 3
            }.values()
        )
        ranked = sorted(
            docs,
            key=lambda c: (
                -(primary_votes[c["value"]] >= 2),
                -votes[c["value"]],
                _rank(c, entities),
                c["path"],
                c["line"],
            ),
        )
        peer = ranked[0]
        authority[key] = peer
        seen = set()
        for c in group:
            if (
                c["value"] == peer["value"]
                or (c["path"], c["line"], c["value"]) in seen
            ):
                continue
            seen.add((c["path"], c["line"], c["value"]))
            rule = (
                "cli-help-doc-drift"
                if c["surface_kind"].startswith("cli")
                else "cross-doc-contradiction"
            )
            findings.append(
                _hit(
                    rule,
                    c,
                    f"{key[0]} declares {c['value']} {' '.join(key[1:]).strip()}, contradicting {peer['path']}:{peer['line']} ({peer['value']})",
                )
            )
    return findings, authority


def _implied_partitions(units, claims):
    """Recover an elided head noun only when another claim resolves it uniquely."""
    by_entity = defaultdict(list)
    for claim in claims:
        by_entity[claim["entity_id"]].append(claim)
    pattern = re.compile(
        r"\b(" + NUMBER + r")\s+([a-z]+)\s*(?:\+|and)\s*(" + NUMBER + r")\s+([a-z]+)\b",
        re.I,
    )
    result = []
    for unit in units:
        raw = unit["summary_text"]
        if "+" not in raw and " and " not in raw:
            continue
        if not HAS_NUMBER.search(raw.lower()):
            continue
        text = _prose(raw)
        for match in pattern.finditer(text):
            if PARTITION.match(text, match.start()):
                continue
            a, qa, b, qb = match.groups()
            values = {_number(a), _number(b)}
            nouns = {
                c["noun"]
                for c in by_entity[unit["entity_id"]]
                if c["qualifier"] in (qa.lower(), qb.lower())
            }
            if not nouns:
                nouns = {
                    c["noun"]
                    for c in by_entity[unit["entity_id"]]
                    if not c["qualifier"] and c["value"] in values
                }
            if len(nouns) != 1:
                continue
            noun = nouns.pop()
            for qualifier, value in (
                (qa.lower(), _number(a)),
                (qb.lower(), _number(b)),
                ("", _number(a) + _number(b)),
            ):
                result.append(
                    dict(
                        unit,
                        qualifier=qualifier,
                        noun=noun,
                        value=value,
                        column=match.start() + 1,
                        line=unit["line"] + text.count("\n", 0, match.start()),
                    )
                )
    return result


def build_inventory(paths, read_text, profile=None, *, include_qualitative=False):
    """Build one graph per immutable tree. Each candidate file is read once."""
    from rules import canonical_doc
    from profile import parse_config

    paths = set(paths)
    texts = {}

    def read(path):
        if path not in texts:
            texts[path] = read_text(path) or ""
        return texts[path]

    if profile is None:
        profile = (
            parse_config(read(".hygiene.yaml")) if ".hygiene.yaml" in paths else {}
        )
    include_qualitative |= any(
        spec.get("require_members") for spec in profile.get("inventories", [])
    )
    surfaces = extract_cli_and_manifest_surfaces(paths, read)
    entities = _entities(paths, surfaces)
    index = _alias_index(entities)
    units = []
    for path in sorted(paths):
        if canonical_doc(path):
            units.extend(
                doc_units(path, read(path), entities, index, include_qualitative)
            )
    units.extend(s for s in surfaces if s["summary_text"])
    claims = []
    for unit in units:
        if unit["surface_kind"] == "cli_command":
            continue
        for offset, line in enumerate(unit["summary_text"].splitlines()):
            if not COUNT.search(line):
                continue
            for qualifier, noun, value, column in count_claims(line, unit["entity_id"]):
                claims.append(
                    dict(
                        unit,
                        line=unit["line"] + offset,
                        qualifier=qualifier,
                        noun=noun,
                        value=value,
                        column=column + 1,
                    )
                )
    claims.extend(_implied_partitions(units, claims))
    findings, authority = _contradictions(claims, entities)
    structural = structural_inventories(paths, surfaces, profile, read, entities)
    # Compare only metrics explicitly supported by structural nouns. An open
    # plugin inventory cannot contradict a total that includes core adapters.
    member_text = defaultdict(list)
    for unit in units:
        if unit["surface_kind"] == "doc":
            member_text[(unit["entity_id"], unit["path"])].append(unit["summary_text"])
    member_text = {key: "\n".join(parts) for key, parts in member_text.items()}
    structural_by_entity = defaultdict(list)
    for inv in structural:
        structural_by_entity[inv["entity"]].append(inv)
    for unit in units:
        if unit["surface_kind"] != "doc":
            continue
        for inv in structural_by_entity[unit["entity_id"]]:
            if not HAS_NUMBER.search(unit["summary_text"].lower()) and not inv.get(
                "require_members"
            ):
                continue
            clean = _prose(unit["summary_text"])
            for noun in inv["nouns"]:
                pattern = re.compile(
                    r"\b("
                    + NUMBER
                    + r")\s+(?:(?:"
                    + "|".join(
                        re.escape(alias)
                        for alias in sorted(
                            MODIFIERS | entities[unit["entity_id"]]["aliases"],
                            key=len,
                            reverse=True,
                        )
                    )
                    + r")\s+)*"
                    + "("
                    + "|".join(
                        re.escape(form)
                        for form in sorted(
                            {noun, SINGULAR.get(noun, noun)}, key=len, reverse=True
                        )
                    )
                    + r")\b",
                    re.I,
                )
                for match in pattern.finditer(clean):
                    if match[2] != noun and _number(match[1]) != 1:
                        continue
                    if _number(match[1]) != inv["count"] and inventory_count_context(
                        clean[: match.start()],
                        clean[match.end() :],
                        singular=match[2] != noun,
                    ):
                        findings.append(
                            _hit(
                                "stale-doc-inventory",
                                unit,
                                f"{inv['name']} states {_number(match[1])} {noun}, contradicting {inv['source']} ({inv['count']})",
                            )
                        )
                if inv.get("require_members") and re.search(
                    r"\b" + re.escape(noun) + r"\b", clean, re.I
                ):
                    missing = [
                        m
                        for m in inv["members"]
                        if not re.search(
                            r"(?<![\w-])" + re.escape(m) + r"(?![\w-])",
                            member_text[(unit["entity_id"], unit["path"])],
                        )
                    ]
                    if missing:
                        findings.append(
                            _hit(
                                "stale-doc-inventory",
                                unit,
                                f"{inv['name']} omits members from {inv['source']}: {', '.join(missing)}",
                            )
                        )
    # Exhaustive parser sets also ground count claims in the help itself,
    # even when the repository has no separate document repeating that count.
    for source in surfaces:
        if source["surface_kind"] != "cli_commands" or not source["commands_complete"]:
            continue
        for claim in claims:
            if (
                claim["entity_id"] == source["entity_id"]
                and claim["noun"] in ("verb", "subcommand", "command")
                and not claim["qualifier"]
                and claim["value"] != len(source["subcommands"])
            ):
                rule = (
                    "cli-help-doc-drift"
                    if claim["surface_kind"].startswith("cli")
                    else "stale-doc-inventory"
                )
                if not any(
                    h["rule"] == rule
                    and h["path"] == claim["path"]
                    and h["line"] == claim["line"]
                    for h in findings
                ):
                    findings.append(
                        _hit(
                            rule,
                            claim,
                            f"{claim['value']} {claim['noun']} count contradicts {source['path']}:{source['line']} ({len(source['subcommands'])})",
                        )
                    )
    manifests = {
        s["entity_id"]: s for s in surfaces if s["surface_kind"] == "manifest_commands"
    }
    for s in surfaces:
        peer = manifests.get(s["entity_id"])
        if (
            s["surface_kind"] != "cli_commands"
            or not s["commands_complete"]
            or peer is None
        ):
            continue
        actual, expected = set(s["subcommands"]), set(peer["subcommands"])
        if expected - actual:
            findings.append(
                _hit(
                    "cli-help-doc-drift",
                    s,
                    f"CLI subcommands differ from {peer['path']}:{peer['line']}; missing {sorted(expected - actual)}, extra {sorted(actual - expected)}",
                )
            )
    by_path = defaultdict(list)
    cli = []
    for hit in sorted(
        findings, key=lambda h: (h["path"], h["line"], h["rule"], h["message"])
    ):
        if hit["rule"] == "cli-help-doc-drift":
            cli.append(hit)
        else:
            by_path[hit["path"]].append(hit)
    # Legacy callers visit docs only. Attach each CLI finding once to its owner's
    # primary README, retaining the actual source location in the finding.
    cli_by_doc = defaultdict(list)
    for hit in cli:
        entity = next(
            (s["entity_id"] for s in surfaces if s["path"] == hit["path"]), "@repo"
        )
        primary = entities[entity]["directory"] + "/README.md"
        destination = primary if primary in paths else "README.md"
        cli_by_doc[destination].append(hit)
    return dict(
        entities=entities,
        surfaces=surfaces,
        claims=claims,
        units=units,
        structural=structural,
        authority=authority,
        parity_by_path=dict(by_path),
        cli_findings=cli,
        cli_by_doc=dict(cli_by_doc),
        texts=texts,
    )


def scan_cli_parity(inventory):
    """Return source-located CLI findings, independently of document traversal."""
    return list(inventory.get("cli_findings", []))


def scan_doc_parity(path, inventory, *, include_cli=True):
    return list(inventory.get("parity_by_path", {}).get(path, [])) + list(
        inventory.get("cli_by_doc", {}).get(path, []) if include_cli else []
    )


def scan_branch_coupling(
    paths,
    read_text,
    changed_paths,
    base_paths,
    base_read_text,
    *,
    profile=None,
    base_profile=None,
    raw=False,
):
    """Evaluate public surface deltas, not ordinary implementation edits."""
    from rules import apply_waivers

    current = build_inventory(paths, read_text, profile, include_qualitative=True)
    base = build_inventory(
        base_paths, base_read_text, base_profile, include_qualitative=True
    )
    changed_paths = set(changed_paths)
    expanded = set()
    for path in set(paths) ^ set(base_paths):
        if path not in changed_paths or not public_module(path):
            continue
        parts = path.split("/")
        entity, directory = entity_for(path)
        new_unit = directory and not any(
            p.startswith(directory + "/") for p in base_paths
        )
        removed_unit = directory and not any(
            p.startswith(directory + "/") for p in paths
        )
        if any(p in MODULE_DIRS for p in parts[:-1]) or new_unit or removed_unit:
            expanded.add(entity)

    def signatures(graph):
        result = defaultdict(set)
        for surface in graph["surfaces"]:
            if surface["surface_kind"] == "manifest":
                result[surface["entity_id"]].add(
                    (
                        "manifest",
                        " ".join(surface["summary_text"].split()),
                        json.dumps(
                            {
                                key: surface[key]
                                for key in ("name", "bins", "workspaces")
                                if key in surface
                            },
                            sort_keys=True,
                        ),
                    )
                )
            if surface["surface_kind"] in ("cli_commands", "manifest_commands"):
                result[surface["entity_id"]].add(
                    ("commands", tuple(surface["subcommands"]))
                )
        for claim in graph["claims"]:
            if claim["surface_kind"] != "doc":
                result[claim["entity_id"]].add(
                    (claim["qualifier"], claim["noun"], claim["value"])
                )
        return result

    before, after = signatures(base), signatures(current)
    for entity in set(before) | set(after):
        if before[entity] != after[entity]:
            # Documentation repairs cannot manufacture a public source delta.
            # Both snapshots participate so removed CLI/manifest surfaces count.
            if any(
                surface["entity_id"] == entity and surface["path"] in changed_paths
                for surface in current["surfaces"] + base["surfaces"]
            ):
                expanded.add(entity)
    findings, seen = [], set()
    for unit in current["units"]:
        entity, path = unit["entity_id"], unit["path"]
        if entity not in expanded or path in changed_paths:
            continue
        if entity == "@repo" and not unit.get("explicit"):
            continue
        if unit["surface_kind"] not in ("doc", "cli"):
            continue
        if unit["surface_kind"] == "doc" and not unit.get("explicit"):
            # Dedicated heading sections inherit scope, including qualitative prose.
            if entity_for(path)[0] != entity and not unit["summary_text"].strip():
                continue
        key = (entity, path)
        if key in seen or PurePosixPath(path).name.lower() == "changelog.md":
            continue
        seen.add(key)
        findings.append(
            _hit(
                "stale-coupled-doc",
                unit,
                f"Public surface of {entity} changed; its summary in this untouched surface needs review",
            )
        )
    if expanded and "CHANGELOG.md" in set(paths):
        now = changelog_unreleased_slice(current["texts"].get("CHANGELOG.md", ""))
        old = changelog_unreleased_slice(base["texts"].get("CHANGELOG.md", ""))
        heading = re.search(r"^##\s+\[?Unreleased\b", now, re.I | re.M)
        if heading and (
            "CHANGELOG.md" not in changed_paths or now.lstrip("\n") == old.lstrip("\n")
        ):
            unit = dict(
                path="CHANGELOG.md",
                line=now.count("\n", 0, heading.start()) + 1,
                summary_text=heading[0],
            )
            findings.append(
                _hit(
                    "stale-coupled-doc",
                    unit,
                    "Unreleased is unchanged after public surface changes to "
                    + ", ".join(sorted(expanded)),
                )
            )
    result = []
    for hit in findings:
        if raw:
            result.append(hit)
            continue
        remaining, _ = apply_waivers(
            [hit], current["texts"].get(hit["path"], ""), profile or {}
        )
        result.extend(remaining)
    return sorted(result, key=lambda h: (h["path"], h["line"], h["message"]))

"""Source-first LaTeX/Typst binder with staged verification and journal publication.

The index is deliberately lexical: user macros are never executed to inspect a
manuscript. Structural verification is not a claim that a compiler was run.
"""

from __future__ import annotations

from collections import Counter
import gzip
import hashlib
from html import escape
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile

from glass_core import (
    ArtifactSnapshotUnit,
    CitationPill,
    GlassConflictError,
    GlassError,
    TextPatchUnit,
)
from surfaces import GlassSurfaceAdapter, lint_prose_delta

# Same call contract as subprocess.run; injected runners must write the staged PDF.
COMPILER_RUNNER = None
SOURCE_SUFFIXES = {".tex", ".ltx", ".typ", ".bib"}
MATH_ENVS = {
    "equation",
    "align",
    "alignat",
    "gather",
    "multline",
    "displaymath",
    "math",
    "eqnarray",
}


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise GlassError("A manuscript-relative path is required")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or ":" in value:
        raise GlassError(f"Path escapes manuscript root: {value}")
    return path.as_posix()


def _confined(root, value):
    path = root / _relative(value)
    if not path.resolve().is_relative_to(root.resolve()):
        raise GlassError(f"Path escapes manuscript root: {value}")
    return path.resolve()


def parse_anchor(spec):
    value = spec.strip()
    for prefix, key in (("sec:", "section"), ("eq:", "equation")):
        if value.startswith(prefix) and value[len(prefix) :].strip():
            return {key: value[len(prefix) :]}
    match = re.fullmatch(r"env:([\w*-]+):([1-9]\d*)", value)
    if match:
        return {"environment": match[1], "index": int(match[2])}
    match = re.fullmatch(r"pdf:([1-9]\d*)", value)
    if match:
        return {"pdf_page": int(match[1])}
    match = re.fullmatch(r"(.+):([1-9]\d*)-([1-9]\d*)", value)
    if match and int(match[2]) <= int(match[3]):
        result = {"line_start": int(match[2]), "line_end": int(match[3])}
        if match[1] != "lines":
            result["path"] = _relative(match[1])
        return result
    raise GlassError(f"Invalid typesetting anchor: {spec}")


def extract_citation(label, token):
    value = token.strip().removeprefix("[").removesuffix("]")
    match = re.fullmatch(
        r"(Eq\.?|Theorem|Figure|Table|Lines|Cite:)\s+(.+)", value, re.I
    )
    if not match:
        return None
    kind, target = match[1].lower().rstrip("."), match[2]
    if kind == "cite:":
        return CitationPill(label, "typeset_span", {"citation": target})
    prefix = {"eq": "eq:", "lines": "lines:"}.get(kind, f"env:{kind}:")
    try:
        return CitationPill(label, "typeset_span", parse_anchor(prefix + target))
    except GlassError:
        return None


def _blank(text):
    return "".join("\n" if c == "\n" else " " for c in text)


def lexical_mask(text, typst=False, *, strings=False):
    """Erase comments/raw spans without moving source offsets or line numbers."""
    out = list(text)
    i = 0
    while i < len(text):
        end = None
        if typst and text.startswith("//", i) or not typst and text[i] == "%":
            end = text.find("\n", i)
            if end < 0:
                end = len(text)
        elif typst and text.startswith("/*", i):
            depth, end = 1, i + 2
            while depth and end < len(text):
                if text.startswith("/*", end):
                    depth, end = depth + 1, end + 2
                elif text.startswith("*/", end):
                    depth, end = depth - 1, end + 2
                else:
                    end += 1
            if depth:
                raise GlassError("Unclosed Typst block comment")
        elif typst and text[i] == "`":
            size = len(re.match(r"`+", text[i:])[0])
            close = text.find("`" * size, i + size)
            if close < 0:
                raise GlassError("Unclosed Typst raw block")
            end = close + size
        elif (
            not typst
            and text.startswith("\\verb", i)
            and re.match(r"\\verb\*?[^A-Za-z\s]", text[i:])
        ):
            start = i + (6 if text.startswith("\\verb*", i) else 5)
            close = text.find(text[start], start + 1)
            if close < 0 or "\n" in text[start:close]:
                raise GlassError("Unclosed LaTeX verb span")
            end = close + 1
        elif not typst and (
            match := re.match(r"\\begin\{(verbatim\*?|lstlisting|minted)\}", text[i:])
        ):
            close = text.find("\\end{" + match[1] + "}", i + len(match[0]))
            if close < 0:
                raise GlassError(f"Unclosed LaTeX raw environment {match[1]}")
            end = close + len("\\end{" + match[1] + "}")
        elif typst and text[i] == '"':
            end = i + 1
            while end < len(text):
                if text[end] == "\\":
                    end += 2
                elif text[end] == '"':
                    end += 1
                    break
                else:
                    end += 1
            else:
                raise GlassError("Unclosed Typst string")
            if not strings:
                i = end
                continue
        elif text[i] == "\\" and i + 1 < len(text):
            if typst or (not text[i + 1].isalpha() and text[i + 1] not in "[]()"):
                end = i + 2
            else:
                i += 2
                continue
        if end is not None:
            out[i:end] = _blank(text[i:end])
            i = end
        else:
            i += 1
    return "".join(out)


def structure(text, typst=False, *, path="source"):
    clean = lexical_mask(text, typst, strings=typst)
    pattern = (
        r"[{}\[\]()$]"
        if typst
        else r"\\(?:begin|end)\s*\{[^{}]+\}|\\[\[\]()]|[{}]|\${1,2}"
    )
    stack, spans = [], []
    closers = {"}": "{", "]": "[", ")": "(", r"\]": r"\[", r"\)": r"\("}
    for match in re.finditer(pattern, clean):
        token = match[0]
        env = re.fullmatch(r"\\(begin|end)\s*\{([^{}]+)\}", token)
        opening = None
        if env:
            key = "env:" + env[2]
            opening = env[1] == "begin"
        elif token in {"$", "$$"}:
            key = token
            opening = not (stack and stack[-1][0] == key)
        elif token in closers:
            key, opening = closers[token], False
        else:
            key, opening = token, True
        if opening:
            stack.append((key, match.start(), match.end()))
        else:
            if not stack or stack[-1][0] != key:
                line = text.count("\n", 0, match.start()) + 1
                raise GlassError(f"{path}:{line}: mismatched {token}")
            _, start, inner = stack.pop()
            spans.append(
                {
                    "kind": key,
                    "start": start,
                    "inner": inner,
                    "end": match.end(),
                    "close": match.start(),
                }
            )
    if stack:
        key, start, _ = stack[-1]
        raise GlassError(f"{path}:{text.count(chr(10), 0, start) + 1}: unclosed {key}")
    return sorted(spans, key=lambda s: s["start"])


def _group(clean, start, left="{", right="}"):
    while start < len(clean) and clean[start].isspace():
        start += 1
    if start >= len(clean) or clean[start] != left:
        raise GlassError("Expected a literal delimited argument")
    depth = 1
    for end in range(start + 1, len(clean)):
        if clean[end] == left:
            depth += 1
        elif clean[end] == right:
            depth -= 1
        if depth == 0:
            return clean[start + 1 : end], end + 1
    raise GlassError("Unclosed argument")


def _tex_commands(clean, names):
    for match in re.finditer(r"\\(" + "|".join(names) + r")\*?(?![A-Za-z])", clean):
        start = match.end()
        while start < len(clean) and clean[start].isspace():
            start += 1
        if start < len(clean) and clean[start] == "[":
            _, start = _group(clean, start, "[", "]")
        value, end = _group(clean, start)
        yield match[1], value, match.start(), end


def visible_prose(text, typst=False):
    clean = lexical_mask(text, typst, strings=typst)
    spans = structure(text, typst)
    out = list(clean)
    for span in spans:
        kind = span["kind"]
        if (
            kind in {"$", "$$", r"\[", r"\("}
            or kind.removeprefix("env:").rstrip("*") in MATH_ENVS
        ):
            out[span["start"] : span["end"]] = _blank(
                clean[span["start"] : span["end"]]
            )
    clean = "".join(out)
    if typst:
        # Typst code expressions and labels are mechanics, content blocks remain prose.
        clean = re.sub(r"(?m)^\s*#(?:let|set|show|import|include)\b[^\n]*", "", clean)
        clean = re.sub(r"#[\w.-]+|<[^<>\n]+>", "", clean)
        return re.sub(r"[{}\[\]()]", "", clean)
    # Metadata and macro definitions have non-prose arguments; formatting commands
    # retain their argument text so \\textbf{new filler} cannot evade the prose gate.
    mechanics = {
        "label",
        "ref",
        "eqref",
        "cite",
        "citep",
        "citet",
        "input",
        "include",
        "bibliography",
        "addbibresource",
        "bibliographystyle",
        "documentclass",
        "usepackage",
        "begin",
        "end",
        "includegraphics",
    }
    for _, _, start, end in reversed(list(_tex_commands(clean, sorted(mechanics)))):
        clean = clean[:start] + _blank(clean[start:end]) + clean[end:]
    clean = re.sub(r"\\[A-Za-z@]+\*?", "", clean)
    return clean.replace("{", "").replace("}", "")


def _references(text, typst):
    clean = lexical_mask(text, typst)
    if typst:
        for match in re.finditer(
            r'#(?:include|import)\s+"([^"\n]+)"|#(?:bibliography|image|read|csv)\s*\(\s*"([^"\n]+)"',
            clean,
        ):
            yield match[1] or match[2], None
    else:
        for cmd, value, _, _ in _tex_commands(
            clean,
            ("input", "include", "bibliography", "addbibresource", "includegraphics"),
        ):
            for name in value.split(",") if cmd == "bibliography" else [value]:
                suffix = (
                    ".bib"
                    if cmd in {"bibliography", "addbibresource"}
                    else ".tex" if cmd in {"input", "include"} else None
                )
                yield name.strip(), suffix


def project(path, overrides=None):
    """Snapshot a static dependency graph. Reject escapes, missing includes and cycles."""
    path = Path(path).resolve()
    root, sources, assets, visiting = path.parent, {}, {}, set()
    overrides = overrides or {}

    def visit(file):
        name = file.relative_to(root).as_posix()
        if name in visiting:
            raise GlassError(f"Cyclic manuscript include: {name}")
        if name in sources or name in assets:
            return
        if not file.is_file():
            raise GlassError(f"Missing manuscript dependency: {name}")
        if file.suffix.lower() not in SOURCE_SUFFIXES:
            assets[name] = file.read_bytes()
            return
        text = overrides.get(name, file.read_bytes().decode("utf-8"))
        sources[name] = text
        visiting.add(name)
        if file.suffix.lower() != ".bib":
            structure(text, file.suffix.lower() == ".typ", path=name)
            for value, suffix in _references(text, file.suffix.lower() == ".typ"):
                relative = _relative(value)
                # TeX resolves includes from the root compile directory; Typst
                # resolves imports relative to the importing module.
                base = file.parent if file.suffix.lower() == ".typ" else root
                target = _confined(root, (base / relative).relative_to(root).as_posix())
                if not target.suffix and suffix:
                    target = target.with_suffix(suffix)
                if not target.suffix and suffix is None:
                    candidates = [
                        target.with_suffix(s)
                        for s in (".pdf", ".png", ".jpg", ".jpeg", ".svg")
                        if target.with_suffix(s).is_file()
                    ]
                    if len(candidates) != 1:
                        raise GlassError(f"Ambiguous or missing image: {relative}")
                    target = candidates[0]
                if not target.resolve().is_relative_to(root):
                    raise GlassError(f"Dependency escapes manuscript root: {value}")
                visit(target.resolve())
        visiting.remove(name)

    visit(path)
    return sources, assets


def index_sources(sources):
    blocks, bibliography, counts = [], [], Counter()
    for name, text in sources.items():
        typst = name.endswith(".typ")
        clean = lexical_mask(text, typst)
        if name.endswith(".bib"):
            for match in re.finditer(r"(?m)^\s*@([\w]+)\s*[{(]\s*([^,\s]+)\s*,", clean):
                if match[1].lower() not in {"comment", "preamble", "string"}:
                    bibliography.append(
                        {
                            "key": match[2],
                            "path": name,
                            "line_start": text.count("\n", 0, match.start()) + 1,
                        }
                    )
            continue
        local = []

        def add(kind, start, end, **values):
            counts[kind] += 1
            item = {
                "kind": kind,
                "index": counts[kind],
                "path": name,
                "line_start": text.count("\n", 0, start) + 1,
                "line_end": text.count("\n", 0, max(start, end - 1)) + 1,
                "text": text[start:end],
                **values,
            }
            local.append(item)
            return item

        spans = structure(text, typst, path=name)
        if typst:
            for match in re.finditer(r"(?m)^(={1,6})\s+(.+)$", clean):
                title = match[2].strip()
                label = re.search(r"\s*<([^<>]+)>\s*$", title)
                add(
                    "section",
                    match.start(),
                    match.end(),
                    level=len(match[1]),
                    title=title[: label.start()].strip() if label else title,
                    label=label[1] if label else "",
                )
            for span in spans:
                if span["kind"] == "$":
                    label = re.match(r"\s*<([^<>]+)>", clean[span["end"] :])
                    add(
                        "equation",
                        span["start"],
                        span["end"],
                        label=label[1] if label else "",
                    )
            groups = {s["start"]: s for s in spans if s["kind"] == "("}
            for match in re.finditer(r"#?(figure|table|theorem)\s*\(", clean):
                span = groups.get(match.end() - 1)
                if span:
                    label = re.match(r"\s*<([^<>]+)>", clean[span["end"] :])
                    add(
                        match[1],
                        match.start(),
                        span["end"],
                        label=label[1] if label else "",
                    )
        else:
            levels = {
                "part": 1,
                "chapter": 2,
                "section": 3,
                "subsection": 4,
                "subsubsection": 5,
            }
            for cmd, title, start, end in _tex_commands(clean, levels):
                label = re.match(r"\s*\\label\{([^{}]+)\}", clean[end:])
                add(
                    "section",
                    start,
                    end,
                    title=title,
                    level=levels[cmd],
                    label=label[1] if label else "",
                )
            for span in spans:
                env = span["kind"].removeprefix("env:").rstrip("*")
                kind = (
                    "equation"
                    if env in MATH_ENVS or span["kind"] in {r"\[", "$$"}
                    else env if span["kind"].startswith("env:") else None
                )
                if kind and kind != "document":
                    label = re.search(
                        r"\\label\{([^{}]+)\}", clean[span["inner"] : span["close"]]
                    )
                    add(
                        kind,
                        span["start"],
                        span["end"],
                        label=label[1] if label else "",
                        environment=env,
                    )
        headings = [b for b in local if b["kind"] == "section"]
        lines = text.splitlines()
        for i, heading in enumerate(headings):
            following = next(
                (b for b in headings[i + 1 :] if b["level"] <= heading["level"]), None
            )
            heading["line_end"] = (
                following["line_start"] - 1 if following else max(1, len(lines))
            )
            heading["text"] = "\n".join(
                lines[heading["line_start"] - 1 : heading["line_end"]]
            )
        blocks.extend(local)
    return {
        "blocks": blocks,
        "outline": [b for b in blocks if b["kind"] == "section"],
        "bibliography": bibliography,
    }


def synctex(path):
    """Read SyncTeX Input records and sheet nodes, retaining many-to-many links."""
    path = Path(path).resolve()
    plain, zipped = path.with_suffix(".synctex"), path.with_suffix(".synctex.gz")
    source = zipped if zipped.is_file() else plain
    if not source.is_file():
        return []
    if not source.resolve().is_relative_to(path.parent):
        raise GlassError("SyncTeX file escapes manuscript root")
    try:
        content = (
            gzip.decompress(source.read_bytes()).decode()
            if source == zipped
            else source.read_text()
        )
    except (OSError, UnicodeError, EOFError) as exc:
        raise GlassError(f"Invalid SyncTeX: {exc}") from exc
    files, page, records, seen = {}, None, [], set()
    for line in content.splitlines():
        if match := re.fullmatch(r"Input:(\d+):(.+)", line):
            file = Path(match[2])
            file = (
                file.resolve() if file.is_absolute() else (path.parent / file).resolve()
            )
            # TeX system packages may appear in Input records; never expose or
            # open them as manuscript sources.
            if file.is_relative_to(path.parent):
                files[int(match[1])] = file.relative_to(path.parent).as_posix()
        elif re.fullmatch(r"\{[1-9]\d*", line):
            page = int(line[1:])
        elif line == "}":
            page = None
        elif page and (
            match := re.match(r"[\[\(vhkxrg$](\d+),(\d+)(?:,[-\d]+)?:", line)
        ):
            tag, number = int(match[1]), int(match[2])
            if tag in files and number > 0 and (files[tag], number, page) not in seen:
                seen.add((files[tag], number, page))
                records.append({"path": files[tag], "line": number, "pdf_page": page})
    return records


def _pdf_path(path):
    candidate = path.with_suffix(".pdf")
    if not candidate.resolve().is_relative_to(path.parent.resolve()):
        raise GlassError("Sibling PDF escapes manuscript root")
    return candidate.resolve()


def _sync_files(path):
    result = {}
    for suffix in (".synctex", ".synctex.gz"):
        candidate = path.with_suffix(suffix)
        if candidate.is_file():
            if not candidate.resolve().is_relative_to(path.parent.resolve()):
                raise GlassError("SyncTeX file escapes manuscript root")
            result[candidate.resolve()] = candidate.read_bytes()
    return result


def _pdf_info(path, *, images=False, page=None):
    import glass_pdf

    if not path.is_file():
        return None, []
    index = glass_pdf.index_pdf_document(path, pages=[page] if page else None)
    pictures = []
    if images:
        with tempfile.TemporaryDirectory(prefix="glass-typeset-render-") as directory:
            selected = [page] if page else [p.page for p in index.pages[:3]]
            for number in selected:
                output = Path(directory) / f"{number}.png"
                glass_pdf.render_pdf_page(path, number, output)
                pictures.append(output.read_bytes())
    return {
        "page_count": index.page_count,
        "sha256": index.sha256,
        "path": str(path),
    }, pictures


def _select(model, sources, locator, main, mapping):
    if not locator:
        return model["blocks"]
    if "pdf_page" in locator:
        rows = [
            r
            for r in mapping
            if r["pdf_page"] == locator["pdf_page"] and r["path"] in sources
        ]
        # A PDF without SyncTeX remains navigable as a page, without fabricated lines.
        return [
            {
                **r,
                "line_start": r["line"],
                "line_end": r["line"],
                "text": sources[r["path"]].splitlines()[r["line"] - 1],
            }
            for r in rows
            if r["line"] <= len(sources[r["path"]].splitlines())
        ]
    if "line_start" in locator:
        name = _relative(locator.get("path", main))
        if name not in sources:
            raise GlassError(f"Unknown manuscript source: {name}")
        lines = sources[name].splitlines()
        start, end = locator["line_start"], locator["line_end"]
        if (
            type(start) is not int
            or type(end) is not int
            or not 1 <= start <= end <= len(lines)
        ):
            raise GlassError("Source line selection is out of range")
        return [
            {
                "path": name,
                "line_start": start,
                "line_end": end,
                "text": "\n".join(lines[start - 1 : end]),
            }
        ]
    if "citation" in locator:
        selected = [r for r in model["bibliography"] if r["key"] == locator["citation"]]
    else:
        selected = []
        for block in model["blocks"]:
            if (
                "section" in locator
                and block["kind"] == "section"
                and locator["section"] in {block["title"], block["label"]}
            ):
                selected.append(block)
            elif (
                "equation" in locator
                and block["kind"] == "equation"
                and str(locator["equation"]) in {str(block["index"]), block["label"]}
            ):
                selected.append(block)
            elif (
                "environment" in locator
                and locator["environment"] in {block["kind"], block.get("environment")}
                and locator.get("index") == block["index"]
            ):
                selected.append(block)
    if not selected:
        raise GlassError("Selected typesetting span does not exist")
    if len(selected) > 1 and ("section" in locator or "equation" in locator):
        raise GlassError("Ambiguous typesetting label; select a file and line range")
    return selected


def build_context(
    session, anchor, question="", *, images=False, editing=False, lossless=False
):
    sources, assets = project(session.path)
    model = index_sources(sources)
    mapping = synctex(session.path)
    pdf, pictures = _pdf_info(
        _pdf_path(session.path), images=images, page=anchor.locator.get("pdf_page")
    )
    if "pdf_page" in anchor.locator and pdf is None:
        raise GlassError("The manuscript has no sibling PDF")
    selected = _select(model, sources, anchor.locator, session.path.name, mapping)
    return {
        **model,
        "sources": {
            str(session.path.parent / name): text for name, text in sources.items()
        },
        "source_files": list(sources),
        "asset_hashes": {
            name: hashlib.sha256(content).hexdigest()
            for name, content in assets.items()
        },
        "selection": selected,
        "pdf": pdf,
        "synctex": mapping,
        "synctex_hashes": {
            str(p): hashlib.sha256(b).hexdigest()
            for p, b in _sync_files(session.path).items()
        },
        "mechanics": {
            "language": "Typst" if session.path.suffix == ".typ" else "LaTeX",
            "index_method": "static lexical structure; macros not expanded",
        },
    }, pictures


def compiler_command(path, stage):
    names = ("typst",) if path.suffix.lower() == ".typ" else ("latexmk", "pdflatex")
    executable = None
    for name in names:
        executable = shutil.which(name)
        texbin = Path("/Library/TeX/texbin") / name
        if not executable and texbin.is_file() and os.access(texbin, os.X_OK):
            executable = str(texbin)
        if executable:
            break
    if not executable and COMPILER_RUNNER is not None:
        executable = "typst" if path.suffix.lower() == ".typ" else "pdflatex"
    if not executable:
        return None
    engine = Path(executable).name
    if engine == "typst":
        # Typst has no shell execution facility or shell-escape flag.
        return [
            executable,
            "compile",
            "--root",
            str(stage),
            path.name,
            path.with_suffix(".pdf").name,
        ]
    flags = [
        "-no-shell-escape",
        "-interaction=nonstopmode",
        "-halt-on-error",
        "-file-line-error",
        "-synctex=1",
    ]
    if engine == "latexmk":
        flags = ["-norc", "-pdf", *flags]
    return [executable, *flags, path.name]


def compile_candidate(path, sources, assets, *, required=False, sync_paths=()):
    mode = os.environ.get("AGENT_DO_GLASS_TYPESET_COMPILE", "auto").strip().lower()
    if mode not in {"auto", "always", "never"}:
        raise GlassError(
            "AGENT_DO_GLASS_TYPESET_COMPILE must be auto, always, or never"
        )
    if mode == "never":
        if required:
            raise GlassError(
                "A tracked sibling PDF requires compilation; compile=never would leave it stale"
            )
        return None, {"status": "not_run", "reason": "compile=never"}, {}
    with tempfile.TemporaryDirectory(prefix="glass-typeset-compile-") as directory:
        stage = Path(directory).resolve()
        command = compiler_command(path, stage)
        if command is None:
            if required or mode == "always":
                raise GlassError(
                    "No typesetting compiler available; tracked PDF cannot be updated"
                )
            return (
                None,
                {
                    "status": "not_run",
                    "reason": "compiler unavailable; structural gate only",
                },
                {},
            )
        for name, content in {
            **assets,
            **{n: t.encode() for n, t in sources.items()},
        }.items():
            target = _confined(stage, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        # Do not inherit user TeX startup/config or external output permissions.
        env = {
            **os.environ,
            "openin_any": "p",
            "openout_any": "p",
            "shell_escape": "f",
            "TEXMFOUTPUT": str(stage),
        }
        try:
            result = (COMPILER_RUNNER or subprocess.run)(
                command, cwd=stage, env=env, capture_output=True, text=True, timeout=120
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GlassError(f"Typesetting compilation failed: {exc}") from exc
        diagnostics = (result.stdout or "") + "\n" + (result.stderr or "")
        log = stage / path.with_suffix(".log").name
        if log.is_file():
            diagnostics += "\n" + log.read_text(errors="replace")
        if result.returncode != 0 or re.search(
            r"(?m)^!|^.*:\d+:\s*(?:LaTeX Error|Undefined control sequence|error)|^error:",
            diagnostics,
        ):
            raise GlassError(
                "Typesetting compiler rejected candidate:\n" + diagnostics.strip()
            )
        output = stage / path.with_suffix(".pdf").name
        if not output.is_file():
            raise GlassError("Compiler exited successfully without producing a PDF")
        info, _ = _pdf_info(output)
        if not info or info["page_count"] < 1:
            raise GlassError("Compiler produced no valid PDF pages")
        sync_updates = {}
        if sync_paths:
            sync_candidates = _sync_files(stage / path.name)
            if not sync_candidates or not synctex(stage / path.name):
                raise GlassError(
                    "Compiler did not refresh the existing SyncTeX mapping"
                )
            sync_path, content = next(iter(sync_candidates.items()))
            content = gzip.decompress(content) if sync_path.suffix == ".gz" else content
            # Compiler Input records must not point at the disposable stage.
            lines = []
            for line in content.decode().splitlines(keepends=True):
                match = re.match(r"(Input:\d+:)(.*?)(\n?)$", line)
                if match:
                    source = Path(match[2])
                    if source.is_absolute() and source.is_relative_to(stage):
                        line = (
                            match[1] + source.relative_to(stage).as_posix() + match[3]
                        )
                lines.append(line)
            content = "".join(lines).encode()
            sync_updates = {
                str(p): (
                    gzip.compress(content, mtime=0) if p.suffix == ".gz" else content
                )
                for p in sync_paths
            }
        return (
            output.read_bytes(),
            {
                "status": "passed",
                "engine": Path(command[0]).name,
                "command": command,
                "page_count": info["page_count"],
                "shell_escape": False,
            },
            sync_updates,
        )


EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "op": {"const": "patch_source"},
        "path": {"type": "string"},
        "search": {"type": "string", "minLength": 1},
        "replacement": {"type": "string"},
    },
    "required": ["op", "path", "search", "replacement"],
    "additionalProperties": False,
}
GRAMMAR = """Patch exact unique source substrings with {op:'patch_source',path,search,replacement}.
Use only supplied manuscript-relative source_files paths. Preserve mathematical
meaning and citations. Explain the result in plain English; put macros, syntax,
and derivations in mechanics (How it works). Cite [Eq. label], [Theorem 2],
[Figure 1], [Lines 20-45], and [Cite: key]. Never claim compilation unless the
compiler verification status is passed. Structural verification alone is partial.
"""


def _unchanged(session, context):
    sources, assets = project(session.path)
    current = {str(session.path.parent / n): t for n, t in sources.items()}
    if (
        current != context["sources"]
        or {n: hashlib.sha256(b).hexdigest() for n, b in assets.items()}
        != context["asset_hashes"]
    ):
        raise GlassConflictError("Manuscript dependencies changed while planning")
    pdf = _pdf_path(session.path)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest() if pdf.is_file() else None
    if digest != (context["pdf"]["sha256"] if context["pdf"] else None):
        raise GlassConflictError("Sibling PDF changed while planning")
    if {
        str(p): hashlib.sha256(b).hexdigest()
        for p, b in _sync_files(session.path).items()
    } != context["synctex_hashes"]:
        raise GlassConflictError("SyncTeX mapping changed while planning")
    return sources, assets


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    before, assets = _unchanged(session, context)
    after = dict(before)
    for edit in plan["edits"]:
        if (
            not isinstance(edit, dict)
            or set(edit) != set(EDIT_SCHEMA["required"])
            or edit.get("op") != "patch_source"
            or any(
                not isinstance(edit[k], str) for k in ("path", "search", "replacement")
            )
        ):
            raise GlassError("Invalid patch_source edit")
        name = _relative(edit["path"])
        _confined(session.path.parent, name)
        if name not in before:
            raise GlassError(
                f"Only discovered manuscript sources may be edited: {name}"
            )
        search = edit["search"]
        if not search or after[name].count(search) != 1:
            raise GlassError(f"{name}: patch search must match exactly once")
        after[name] = after[name].replace(search, edit["replacement"], 1)
    changed = {n: t for n, t in after.items() if t != before[n]}
    if not changed:
        raise GlassError("Edit did not change manuscript sources")
    for name, text in changed.items():
        typst = name.endswith(".typ")
        structure(text, typst, path=name)
        lint = lint_prose_delta(
            visible_prose(before[name], typst),
            visible_prose(text, typst),
            register="auto",
            filename="manuscript.md",
        )
        if not lint["ok"]:
            raise GlassError(
                "deai rejected new prose: " + json.dumps(lint["regressions"])
            )
    candidate_sources, candidate_assets = project(session.path, after)
    # Keep the mutation's complete dependency footprint fixed throughout planning.
    if set(candidate_sources) != set(before) or candidate_assets != assets:
        raise GlassError(
            "Patch changes manuscript dependency membership; open the revised project before editing"
        )
    pdf = _pdf_path(session.path)
    compiled, evidence, artifact_updates = compile_candidate(
        session.path,
        candidate_sources,
        assets,
        required=context["pdf"] is not None or bool(context["synctex_hashes"]),
        sync_paths=[Path(p) for p in context["synctex_hashes"]],
    )
    _unchanged(session, context)
    units = [
        TextPatchUnit(str(session.path.parent / n), before[n], text)
        for n, text in changed.items()
    ]
    if compiled is not None and pdf.is_file():
        artifact_updates[str(pdf)] = compiled
    for name, content in artifact_updates.items():
        a, b = session.journal.store_blob(
            Path(name).read_bytes()
        ), session.journal.store_blob(content)
        units.append(
            ArtifactSnapshotUnit(
                name,
                a,
                b,
                str(session.journal.blob_dir / a),
                str(session.journal.blob_dir / b),
            )
        )

    def verify(prepared):
        _unchanged(session, context)
        for name, text in changed.items():
            if prepared[str(session.path.parent / name)].read_bytes() != text.encode():
                raise GlassError("Staged source differs from verified candidate")
        for name, content in artifact_updates.items():
            if prepared[name].read_bytes() != content:
                raise GlassError("Staged artifact differs from compiled candidate")
        return {"ok": True, "staged_candidate_verified": True}

    return {
        "units": units,
        "verifier": verify,
        "verifications": {
            "structural": True,
            "prose_delta": True,
            "compiler": evidence,
            "pdf_updated": compiled is not None and pdf.is_file(),
            "source_hashes": {
                n: hashlib.sha256(t.encode()).hexdigest()
                for n, t in candidate_sources.items()
            },
        },
    }


def undo(session, tx_id=None):
    active = [t for t in session.journal.list_transactions() if t["status"] == "active"]
    if not active:
        raise GlassError("No active transaction to undo")
    tx_id = tx_id or active[-1]["tx_id"]

    def verify(prepared):
        current, _ = project(session.path)
        tx = next((t for t in active if t["tx_id"] == tx_id), None)
        if tx and any(u["kind"] == "binary_artifact" for u in tx["units"]):
            if {
                n: hashlib.sha256(t.encode()).hexdigest() for n, t in current.items()
            } != active[-1]["verifications"].get("source_hashes"):
                raise GlassConflictError(
                    "Manuscript changed outside the journal; PDF snapshot Undo refused"
                )
        overrides = {
            Path(n).relative_to(session.path.parent).as_posix(): p.read_text()
            for n, p in prepared.items()
            if Path(n).suffix.lower() in SOURCE_SUFFIXES
        }
        project(session.path, overrides)
        return {"ok": True, "structural": True}

    # Snapshot-backed selective Undo fails closed on a later PDF edit; it must
    # never pair an old PDF with newer sources. The journal names the conflict.
    return {"transaction": session.journal.undo(tx_id, verifier=verify)}


def studio_media(session, query):
    pdf = _pdf_path(session.path)
    return pdf if query.get("kind", "pdf") == "pdf" and pdf.is_file() else None


STUDIO_STYLE = """<style>
.typeset-studio{display:grid;grid-template-columns:minmax(140px,190px) minmax(250px,1fr) minmax(260px,1fr);gap:18px;padding:20px;background:#eef0f3;color:#223045;min-height:100%;align-items:start}.typeset-nav{position:sticky;top:12px;max-height:85vh;overflow:auto;font:13px/1.5 system-ui}.typeset-nav button{display:block;text-align:left;width:100%;border:0;background:none;color:#28528c;padding:8px;cursor:pointer}.typeset-source{min-width:0;background:#fff;padding:16px;overflow:auto;border:1px solid #d6dce5}.typeset-source h2{font:600 14px system-ui;margin:4px 0 12px}.typeset-line{display:block;white-space:pre;font:12px/1.65 Menlo,monospace;cursor:pointer}.typeset-line:hover,.typeset-nav button:hover{background:#e7effb}.typeset-line span{display:inline-block;min-width:4ch;text-align:right;margin-right:14px;color:#738096;user-select:none}.typeset-preview{position:sticky;top:12px;min-width:0}.typeset-preview iframe{width:100%;height:82vh;border:1px solid #ccd5e0;background:white}.typeset-card{background:white;border:1px solid #d6dce5;padding:14px;margin-bottom:12px;overflow-wrap:anywhere}.typeset-card pre{white-space:pre-wrap}.typeset-studio button:focus-visible{outline:2px solid #28528c}@media(max-width:900px){.typeset-studio{grid-template-columns:150px minmax(0,1fr)}.typeset-preview{position:static;grid-column:2}.typeset-preview iframe{height:65vh}}@media(max-width:560px){.typeset-studio{display:block;padding:10px}.typeset-nav{position:static;max-height:160px;margin-bottom:16px}.typeset-preview{margin-top:16px}}
</style>"""


def studio_state(session):
    sources, _ = project(session.path)
    model = index_sources(sources)
    nav = []
    for block in model["blocks"]:
        if block["kind"] == "section":
            selection, label = (
                "sec:" + (block["label"] or block["title"]),
                block["title"],
            )
        elif block["kind"] == "equation":
            selection, label = (
                "eq:" + (block["label"] or str(block["index"])),
                f'Equation {block["index"]}',
            )
        elif block["kind"] in {"table", "figure", "theorem"}:
            selection, label = (
                f'env:{block["kind"]}:{block["index"]}',
                f'{block["kind"].title()} {block["index"]}',
            )
        else:
            continue
        nav.append(
            f'<button type="button" data-glass-select="{escape(selection, quote=True)}">{escape(label)}</button>'
        )
    body = []
    for name, text in sources.items():
        body.append(f"<h2>{escape(name)}</h2>")
        prefix = "lines" if name == session.path.name else name
        for number, line in enumerate(text.splitlines(), 1):
            for block in model["blocks"]:
                if block["path"] == name and block["line_start"] == number:
                    selection = f'{prefix}:{number}-{block["line_end"]}'
                    label = block.get("title", block["kind"].title())
                    body.append(
                        f'<button type="button" data-glass-select="{escape(selection, quote=True)}">{escape(label)} · lines {number}-{block["line_end"]}</button>'
                    )
            body.append(
                f'<div class="typeset-line" tabindex="0" role="button" data-glass-select="{escape(prefix, quote=True)}:{number}-{number}"><span>{number}</span>{escape(line)}</div>'
            )
    if _pdf_path(session.path).is_file():
        preview = '<iframe title="Compiled manuscript PDF" src="/api/media?kind=pdf"></iframe>'
        health = "Source and PDF"
    else:
        preview = "<p>No compiled PDF. Showing source structure.</p>" + "".join(
            f'<section class="typeset-card"><strong>{escape(b["kind"].title())} {b["index"]}</strong><pre>{escape(b["text"])}</pre></section>'
            for b in model["blocks"]
            if b["kind"] != "section"
        )
        health = "Source structure only"
    return {
        "title": session.path.name,
        "subtitle": "Source + PDF binder",
        "health": health,
        "view_html": STUDIO_STYLE
        + '<div class="typeset-studio"><nav class="typeset-nav" aria-label="Manuscript outline">'
        + "".join(nav)
        + '</nav><article class="typeset-source">'
        + "".join(body)
        + '</article><aside class="typeset-preview">'
        + preview
        + "</aside></div>",
        "script": "if(!window.glassTypesetKeys){window.glassTypesetKeys=true;document.addEventListener('keydown',e=>{if((e.key==='Enter'||e.key===' ')&&e.target.matches('.typeset-line')){e.preventDefault();e.target.click();}});}",
    }


SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="typesetting",
    anchor_kind="typeset_span",
    suffixes=(".tex", ".ltx", ".typ"),
    requires_local_file=True,
    whole_label="Whole manuscript",
    target_hint="Select source lines, a section, or an equation",
    subject_singular="selected manuscript span",
    subject_plural="manuscript sections",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    edit_schemas={"typesetting": EDIT_SCHEMA},
    default_schema_key="typesetting",
    grammar=GRAMMAR,
    build_context=build_context,
    apply_edits=apply_edits,
    undo=undo,
    studio_state=studio_state,
    studio_media=studio_media,
    needs_visual_evidence=lambda session, anchor, prompt, editing: False,
)

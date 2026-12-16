"""Measured prose rules and register policy, with no network or input writes."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import extract  # noqa: E402

REGISTERS = ("all", "briefing", "email", "default", "product-answer")
# Intent names and old names keep working for installed hooks and scripts; the result echoes the name asked for.
ALIASES = {"essay": "all", "voice": "all", "technical": "default"}
CHOICES = REGISTERS + tuple(ALIASES)
AUTO = "auto"
LINT_CHOICES = CHOICES + (AUTO,)


def canonical_register(register):
    return ALIASES.get(register, register)


def pack_for(packs, register):
    return packs[canonical_register(register)]


WORD_RE = re.compile(r"[A-Za-z']+")
PREPROCESSING = "deai-prose-v1"

# --register auto routing tables (first match wins, in detect_register order).
VOICE_DIRS = frozenset({"drafts", "essays", "readings", "manuscript", "manuscripts", "chapters", "letters", "substack"})
EMAIL_DIRS = frozenset({"email", "emails"})
PRODUCT_ANSWER_DIRS = frozenset({"product-answers", "product_answers"})
TECH_DOC_DIRS = frozenset({"docs", ".handoff", ".manna", "specs"})
TECH_DOC_PREFIXES = ("readme", "changelog", "architecture", "contributing", "license")
TECH_DOC_NAMES = frozenset({"claude.md", "agents.md", "security.md"})
SOFTWARE_MANIFESTS = ("package.json", "Cargo.toml", "pyproject.toml", "requirements.txt", "go.mod",
                      "registry.yaml", "Makefile")
_FRONTMATTER_RE = re.compile(r"\A---[^\S\n]*\n(.*?)\n(?:---|\.\.\.)[^\S\n]*(?:\n|$)", re.S)
_FM_REGISTER_RE = re.compile(r"^deai[_-]register\s*:\s*['\"]?([A-Za-z-]+)['\"]?\s*$", re.M)
_COMMENT_REGISTER_RE = re.compile(r"<!--\s*deai-register\s*:\s*([A-Za-z-]+)\s*-->")
# Attributed quotation: the source must name at least three visible characters.
_QUOTE_RE = re.compile(r"<!--\s*deai-quote\s*:\s*(?P<source>.*?)\s*-->(?P<body>.*?)<!--\s*/deai-quote\s*-->", re.S)
_WAIVER_RE = re.compile(r"<!--\s*deai-allow(?P<doc>-doc)?\s+(?P<rule>[a-z][a-z0-9-]*)\s*:\s*(?P<reason>.*?)\s*-->", re.S)
MIN_QUOTE_SOURCE_CHARS = 3
MIN_WAIVER_REASON_CHARS = 8


def _directive_register(raw_text):
    if not raw_text:
        return None
    candidates = []
    front = _FRONTMATTER_RE.match(raw_text)
    if front:
        candidates.extend(_FM_REGISTER_RE.findall(front.group(1)))
    candidates.extend(_COMMENT_REGISTER_RE.findall(_mask_code_and_frontmatter(raw_text)))
    for name in candidates:
        if name.lower() in CHOICES:
            return canonical_register(name.lower())
    return None


def _git_root(start):
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _inside_code_repo(path):
    """True when the nearest git root above `path` carries a software manifest."""
    root = _git_root(path if path.is_dir() else path.parent)
    return root is not None and any((root / name).exists() for name in SOFTWARE_MANIFESTS)


def detect_register(path, raw_text=None):
    """Pick the register a document is held to when `--register auto` is used.

    1. An explicit directive wins: frontmatter `deai_register:` / `deai-register:` or
       `<!-- deai-register: NAME -->` (any register or alias).
    2. Writing folders: drafts/essays/readings/manuscript/chapters/letters -> all;
       email(s) -> email; product-answers -> product-answer.
    3. Rendered deliverables (.pdf .docx .pptx .rtf .odt) -> briefing.
    4. Repository technical docs (README*, CHANGELOG*, docs/, .handoff/, ... or any file in a git
       repo with a software manifest) -> default.
    5. Everything else (standalone notes, memos, client folders) -> briefing.
    """
    directive = _directive_register(raw_text)
    if directive:
        return directive
    target = Path.cwd() / "stdin" if str(path) == "-" else Path(path).expanduser()
    try:
        target = target.resolve()
    except OSError:
        target = target.absolute()
    dirs = {part.lower() for part in target.parent.parts}
    for part in reversed(target.parent.parts):
        low = part.lower()
        if low in VOICE_DIRS:
            return "all"
        if low in EMAIL_DIRS:
            return "email"
        if low in PRODUCT_ANSWER_DIRS:
            return "product-answer"
    if target.suffix.lower() in extract.RICH_SUFFIXES:
        return "briefing"
    name = target.name.lower()
    if name.startswith(TECH_DOC_PREFIXES) or name in TECH_DOC_NAMES or dirs & TECH_DOC_DIRS:
        return "default"
    if _inside_code_repo(target):
        return "default"
    return "briefing"


def bank_pattern(members):
    """One alternation over every member, longest term first so a phrase wins over its own words."""
    return "(?:" + "|".join(m["pattern"] for m in sorted(members, key=lambda m: -len(m["term"]))) + ")"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate_data(catalog, packs):
    """Every ceiling resolves to a measured value, denominator, and pattern."""
    require(isinstance(catalog, dict) and isinstance(packs, dict), "rule data must be objects")
    require(catalog.get("schema") == "deai-rules-v1", "unsupported rule schema")
    require(catalog["rate_basis_words"] == 10_000, "rates must be per 10,000 words")
    require(number(catalog["test"]["alpha"]) and 0 < catalog["test"]["alpha"] < 1
            and catalog["test"]["source"], "missing test policy provenance")
    rules = catalog["rules"]
    by_id = {r["id"]: r for r in rules}
    require(len(rules) == len(by_id) and bool(rules), "duplicate or empty rule inventory")
    for rule in rules:
        require(re.fullmatch(r"[a-z][a-z0-9-]*", rule["id"]), "invalid rule id")
        require(rule["tier"] in (1, 2, 3) and rule["label"] and rule["evidence"],
                f"{rule['id']}: missing tier, label, or evidence")
        regex = re.compile(rule["pattern"], re.I)
        require(not regex.search(""), f"{rule['id']}: empty-match pattern")
    rate_ids = {r["id"] for r in rules if r["tier"] != 1}
    require(set(packs) == set(REGISTERS), "register pack inventory is incomplete")
    for name, pack in packs.items():
        require(isinstance(pack, dict), f"{name}: pack must be an object")
        require(pack.get("schema") == "deai-pack-v1" and pack["register"] == name,
                f"{name}: invalid pack identity")
        require(isinstance(pack["provenance"], dict), f"{name}: missing pack provenance")
        require(all(pack["provenance"].get(k) for k in ("source", "calibration", "policy")),
                f"{name}: missing pack provenance")
        require(set(pack["ceilings"]) == rate_ids, f"{name}: missing or unknown rule ceilings")
        for rule_id, ceiling in pack["ceilings"].items():
            require(isinstance(ceiling, dict), f"{name}/{rule_id}: bare ceiling has no measurement")
            rate = ceiling["per_10k"]
            require(number(rate), f"{name}/{rule_id}: invalid ceiling")
            measurement = catalog["measurements"][ceiling["measurement"]]
            require(measurement["kind"] in ("reported", "computed"), "unknown measurement kind")
            require(type(measurement["words"]) is int and measurement["words"] > 0,
                    f"{rule_id}: missing measured denominator")
            require(measurement["source"] and measurement["method"] and
                    re.fullmatch(r"\d{4}-\d{2}-\d{2}", measurement["measured_on"]),
                    f"{rule_id}: missing measurement provenance")
            require(rate == measurement["ceilings"][rule_id],
                    f"{rule_id}: ceiling differs from measurement")
            require(by_id[rule_id]["pattern"] == measurement["patterns"][rule_id],
                    f"{rule_id}: pattern changed without measurement")
            if "members" in measurement:
                # A word bank: every member carries its own human rate; the bank's ceiling is their sum.
                members = measurement["members"]
                require(isinstance(members, list) and members, f"{rule_id}: empty word bank")
                for member in members:
                    require(member["term"] and number(member["per_10k"]),
                            f"{rule_id}: bank member needs a term and a measured rate")
                    require(not re.compile(member["pattern"], re.I).search(""),
                            f"{rule_id}/{member['term']}: empty-match pattern")
                require(rate == math.fsum(m["per_10k"] for m in members),
                        f"{rule_id}: bank ceiling differs from its members' rates")
                require(by_id[rule_id]["pattern"] == bank_pattern(members),
                        f"{rule_id}: bank pattern differs from its members")
            if measurement["kind"] == "computed":
                require(measurement["preprocessing"] == PREPROCESSING,
                        f"{rule_id}: incompatible measurement preprocessing")
                files = measurement["files"]
                require(files and all(re.fullmatch(r"[a-f0-9]{64}", f["sha256"]) and
                                      type(f["words"]) is int and f["words"] >= 0 and
                                      type(f["count"]) is int and f["count"] >= 0 for f in files),
                        f"{rule_id}: missing measurement file receipts")
                require(sum(f["words"] for f in files) == measurement["words"] and
                        sum(f["count"] for f in files) == measurement["counts"][rule_id],
                        f"{rule_id}: measurement totals disagree")
                expected = measurement["counts"][rule_id] * catalog["rate_basis_words"] / measurement["words"]
                require(rate == expected, f"{rule_id}: measured rate disagrees with counts")
        allowed = set()
        for entry in pack["whitelist"]:
            require(entry["source"] and entry["reason"] and entry["rules"],
                    f"{name}: whitelist needs provenance and reason")
            ids = set(entry["rules"])
            require(ids <= by_id.keys() and not ids & allowed and len(ids) == len(entry["rules"]),
                    f"{name}: unknown or repeated whitelist rule")
            allowed.update(ids)


def load(root=HERE):
    catalog = json.loads((root / "rules.json").read_text(encoding="utf-8"))
    packs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (root / "packs").glob("*.json")}
    validate_data(catalog, packs)
    return catalog, packs


def _mask_code_and_frontmatter(raw):
    """Mask YAML frontmatter, fenced code blocks, and inline code spans while keeping HTML comments visible."""
    text = raw.replace("\u2019", "'").replace("\u2018", "'").replace("\r", " ")

    def mask(match):
        return re.sub(r"[^\n]", "\0", match.group(0))

    text = re.sub(r"\A---[^\S\n]*\n.*?\n(?:---|\.\.\.)[^\S\n]*(?:\n|$)", mask, text, flags=re.S)
    lines = text.splitlines(keepends=True)
    fence = None
    for i, line in enumerate(lines):
        if fence:
            closing = re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(fence[1]) + r",}[ \t]*\n?", line)
            lines[i] = re.sub(r"[^\n]", "\0", line)
            if closing:
                fence = None
        else:
            opening = re.match(r" {0,3}(`{3,}|~{3,})([^\n]*)", line)
            if opening and not (opening[1][0] == "`" and "`" in opening[2]):
                fence = (opening[1][0], len(opening[1]))
                lines[i] = re.sub(r"[^\n]", "\0", line)
    text = "".join(lines)
    return re.sub(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", mask, text, flags=re.S)


def quote_spans(raw):
    """Attributed `<!-- deai-quote: SOURCE -->...<!-- /deai-quote -->` spans outside code; empty sources ignored."""
    masked = _mask_code_and_frontmatter(raw)
    spans = []
    for match in _QUOTE_RE.finditer(masked):
        source = match.group("source").strip()
        if "\0" not in source and len(re.sub(r"\s+", "", source)) >= MIN_QUOTE_SOURCE_CHARS:
            spans.append({"source": source, "start": match.start(), "end": match.end()})
    return spans


def mask_nonprose(raw):
    """Keep offsets/newlines; NUL spans cannot contribute words or matches."""
    text = _mask_code_and_frontmatter(raw)

    def mask(match):
        return re.sub(r"[^\n]", "\0", match.group(0))

    for span in quote_spans(raw):
        start, end = span["start"], span["end"]
        text = text[:start] + re.sub(r"[^\n]", "\0", text[start:end]) + text[end:]

    for pattern in (r"<!--.*?(?:-->|\Z)", r"https?://[^\s\x00]+", r"\[(?:subscribe|share|comment)\]"):
        text = re.sub(pattern, mask, text, flags=re.S)
    return text


def matches(pattern, text):
    hits = list(re.finditer(pattern, text, re.I))
    require(all(m.end() > m.start() for m in hits), "rule patterns must consume text")
    return [m for m in hits if "\0" not in m[0]]


def poisson_tail(k, lam):
    """P(X >= k), summing from the boundary to avoid underflow at large lambda."""
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    index = k if k > lam else k - 1
    term = math.exp(-lam + index * math.log(lam) - math.lgamma(index + 1))
    total = term
    if k > lam:
        while term > total * sys.float_info.epsilon:
            index += 1
            term *= lam / index
            total += term
        return min(1.0, total)
    while index > 0 and term > total * sys.float_info.epsilon:
        term *= index / lam
        index -= 1
        total += term
    return max(0.0, min(1.0, 1.0 - total))


def repeat_p_value(repeat, measurement, words, basis):
    """Family-wise chance that ANY bank member reaches `repeat` uses at its own human rate."""
    if repeat <= 0:
        return 1.0
    log_none = sum(math.log1p(-min(poisson_tail(repeat, m["per_10k"] * words / basis), 1.0 - sys.float_info.epsilon))
                   for m in measurement["members"])
    return -math.expm1(log_none)


def max_passing_count(lam, alpha, ceiling):
    """Largest c >= 0 with P(X >= c) >= alpha: the most uses a document of this length can carry."""
    count = 0
    while count < ceiling and poisson_tail(count + 1, lam) >= alpha:
        count += 1
    return count


def bank_allowance(counts, words, measurement, catalog):
    """Shared allowance plus no-favorites: is the most-repeated member improbable for human prose?

    Under human rates every member count is Poisson; the chance that ANY member reaches the observed
    maximum is 1 - prod P(X_i < max). Testing the maximum, not each word, keeps one family-wise test
    however many members the bank holds, and it grows lenient with length the way human repetition does.
    `counts` contains unwaived member hits, summed across documents when pooling.
    """
    basis = catalog["rate_basis_words"]
    alpha = catalog["test"]["alpha"]
    top = max(counts.values())
    used = {t: c for t, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if c}
    p_value = repeat_p_value(top, measurement, words, basis) if top else 1.0
    result = {"members_used": used, "max_repeat": top,
              "repeated": [t for t, c in used.items() if c == top and top > 1],
              "repeat_p_value": p_value}
    if top and p_value < alpha:
        allowed = 0
        while allowed + 1 < top and repeat_p_value(allowed + 1, measurement, words, basis) >= alpha:
            allowed += 1
        result["max_allowed_repeat"] = allowed
        result["repeat_cuts_needed"] = {t: c - allowed for t, c in used.items() if c > allowed}
    return result


def parse_waivers(raw, catalog):
    """Visible, attributed exemptions outside code fences: `<!-- deai-allow RULE: REASON -->` (this line and the next)
    or `<!-- deai-allow-doc RULE: REASON -->` (whole document). Unknown rules or thin reasons are refused."""
    known = {rule["id"] for rule in catalog["rules"]}
    code_masked = _mask_code_and_frontmatter(raw)
    line_starts = [0] + [m.end() for m in re.finditer("\n", raw)]
    accepted, refused = [], []
    for match in _WAIVER_RE.finditer(code_masked):
        if "\0" in match.group(0):
            continue
        line = bisect_right(line_starts, match.start())
        end_line = bisect_right(line_starts, max(match.start(), match.end() - 1))
        rule, reason = match.group("rule"), " ".join(match.group("reason").split())
        record = {"rule": rule, "line": line, "reason": reason,
                  "scope": "document" if match.group("doc") else "line"}
        if rule not in known:
            refused.append({**record, "error": "unknown rule id"})
        elif len(re.sub(r"\s+", "", reason)) < MIN_WAIVER_REASON_CHARS:
            refused.append({**record, "error": f"reason must name at least {MIN_WAIVER_REASON_CHARS} characters"})
        else:
            record["lines"] = [] if match.group("doc") else list(range(line, end_line + 2))
            accepted.append(record)
    return accepted, refused


_SENTENCE_END = re.compile(r"[.!?]+(?:[\"')\]]+)?\s+(?=[A-Z\"'\u2018\u201c0-9])")
_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|vs|cf|etc|Mr|Mrs|Ms|Dr|St|No|Fig)\.$", re.I)
_BLOCK_MARKER = re.compile(r"^\s*(?:#{1,6}\s+|[-*]\s+|\d+\.\s+|>\s+)")


def sentence_windows(raw, masked):
    """Offset-preserving sentence spans with context confined to a prose block."""
    blocks = []
    start = end = None
    for line in re.finditer(r"[^\n]+(?:\n|$)|\n", raw):
        visible = masked[line.start():line.end()].replace("\0", " ")
        marker = _BLOCK_MARKER.match(line[0])
        heading = bool(re.match(r"^\s*#{1,6}\s+", line[0]))
        if not visible.strip() or marker:
            if start is not None:
                blocks.append((start, end))
                start = None
        if not visible.strip():
            continue
        if start is None:
            start = line.start()
        end = line.end()
        if heading:
            blocks.append((start, end))
            start = None
    if start is not None:
        blocks.append((start, end))

    spans = []
    for start, end in blocks:
        sentences = []
        cursor = start
        marker = _BLOCK_MARKER.match(raw[start:end])
        search_start = start + marker.end() if marker else start
        for boundary in _SENTENCE_END.finditer(raw, search_start, end):
            punctuation_end = boundary.start() + len(boundary[0].rstrip())
            if _ABBREVIATION.search(raw, cursor, punctuation_end):
                continue
            sentences.append((cursor, boundary.end()))
            cursor = boundary.end()
        if cursor < end:
            sentences.append((cursor, end))
        normalized = [" ".join(raw[a:b].split()) for a, b in sentences]
        for index, (a, b) in enumerate(sentences):
            spans.append((a, b, normalized[index],
                          " ".join(normalized[max(0, index - 1):index + 2])))
    return spans


def collect_text(raw, catalog, pack, anchors=None):
    """Collect unwaived hits before applying document or pool statistics."""
    text = mask_nonprose(raw)
    words = len(WORD_RE.findall(text))
    line_starts = [0] + [m.end() for m in re.finditer("\n", raw)]
    allowed = {rule_id for entry in pack["whitelist"] for rule_id in entry["rules"]}
    waivers, refused = parse_waivers(raw, catalog)
    doc_waived = {w["rule"] for w in waivers if w["scope"] == "document"}
    line_waived = {}
    for waiver in waivers:
        for line_no in waiver["lines"]:
            line_waived.setdefault(waiver["rule"], set()).add(line_no)
    sentences = sentence_windows(raw, text)
    sentence_starts = [span[0] for span in sentences]

    def line_of(offset):
        return bisect_right(line_starts, offset)

    def keeper(rule_id):
        if rule_id in doc_waived:
            return lambda hit: False
        waived_lines = line_waived.get(rule_id)
        if not waived_lines:
            return lambda hit: True
        return lambda hit: line_of(hit.start()) not in waived_lines

    waived_counts = {}
    findings = []
    for rule in catalog["rules"]:
        if rule["id"] in allowed:
            continue
        all_hits = matches(rule["pattern"], text)
        if not all_hits:
            continue
        keep = keeper(rule["id"])
        hits = [hit for hit in all_hits if keep(hit)]
        if len(hits) != len(all_hits):
            waived_counts[rule["id"]] = len(all_hits) - len(hits)
        if not hits:
            continue
        finding = {"rule": rule["id"], "tier": rule["tier"], "label": rule["label"],
                   "count": len(hits), "evidence": rule["evidence"]}
        if rule["tier"] != 1:
            measurement = catalog["measurements"][pack["ceilings"][rule["id"]]["measurement"]]
            if "members" in measurement:
                finding["member_counts"] = {
                    member["term"]: sum(1 for hit in matches(member["pattern"], text) if keep(hit))
                    for member in measurement["members"]}
        finding["occurrences"] = []
        for hit in hits:
            line = line_of(hit.start())
            column = hit.start() - line_starts[line - 1] + 1
            anchor = anchors[line - 1] if anchors and line <= len(anchors) else f"{line}:{column}"
            # Some construction patterns consume leading blank lines; source locations
            # retain that span, while context belongs to its first visible character.
            context_offset = hit.start() + len(hit[0]) - len(hit[0].lstrip())
            index = bisect_right(sentence_starts, context_offset) - 1
            sentence, context = sentences[index][2:] if index >= 0 else ("", "")
            finding["occurrences"].append({"line": line, "column": column, "anchor": anchor,
                                           "text": raw[hit.start():hit.end()],
                                           "sentence": sentence, "context": context})
        findings.append(finding)
    receipts = [{"rule": w["rule"], "line": w["line"], "reason": w["reason"], "scope": w["scope"],
                 "waived_occurrences": waived_counts.get(w["rule"], 0)} for w in waivers]
    result = {"words": words, "clean": not findings, "findings": findings, "waivers": receipts,
              "quotes": [{"source": q["source"], "line": line_of(q["start"])} for q in quote_spans(raw)]}
    if refused:
        result["refused_waivers"] = refused
    return result


def evaluate_findings(documents, catalog, pack, pooled=False):
    """Apply one statistical decision per rule, retaining each file's own locations."""
    words = sum(document["words"] for document in documents)
    basis, alpha = catalog["rate_basis_words"], catalog["test"]["alpha"]
    by_rule = {}
    for document in documents:
        for finding in document["findings"]:
            by_rule.setdefault(finding["rule"], []).append((document, finding))
        document["findings"] = []
    summary = []
    for rule_hits in by_rule.values():
        first = rule_hits[0][1]
        count = sum(finding["count"] for _, finding in rule_hits)
        stats = {}
        if first["tier"] != 1:
            ceiling = pack["ceilings"][first["rule"]]
            measurement = catalog["measurements"][ceiling["measurement"]]
            effective = max(ceiling["per_10k"], basis / measurement["words"])
            lam = effective * words / basis
            p = poisson_tail(count, lam)
            bank = None
            if "members" in measurement:
                counts = {m["term"]: sum(f["member_counts"][m["term"]] for _, f in rule_hits)
                          for m in measurement["members"]}
                bank = bank_allowance(counts, words, measurement, catalog)
            if p >= alpha and not (bank and bank["repeat_p_value"] < alpha):
                continue
            max_hits = max_passing_count(lam, alpha, count)
            stats.update(ceiling=ceiling, effective_ceiling_per_10k=effective,
                         baseline_words=measurement["words"], p_value=p,
                         rate_per_10k=count * basis / max(words, 1),
                         max_passing_hits=max_hits, cuts_needed=count - max_hits if p < alpha else 0)
            if bank:
                bank.update(over_allowance=p < alpha, allowance=lam)
                stats["bank"] = bank
            if pooled:
                stats.update(pooled=True, pool_words=words, pool_count=count)
        summary.append({key: first[key] for key in ("rule", "tier", "label", "evidence")}
                       | {"count": count, **stats})
        for document, finding in rule_hits:
            finding.pop("member_counts", None)
            document["findings"].append({**finding, **stats})
    for document in documents:
        document["clean"] = not document["findings"]
    return summary


def lint_text(raw, catalog, pack, anchors=None):
    """Lint prose; optional per-line anchors identify extracted document locations."""
    result = collect_text(raw, catalog, pack, anchors)
    evaluate_findings([result], catalog, pack)
    return result


def read_inputs(paths):
    require(paths.count("-") <= 1, "stdin may be read only once")
    # Decode raw bytes so the receipt is the file's hash, including CRLFs.
    return [(name, sys.stdin.read() if name == "-" else Path(name).read_bytes().decode("utf-8")) for name in paths]


def lint_paths(paths, register, catalog, packs, pool=False):
    """Lint every input (text, Markdown, HTML, RTF, PDF, DOCX, PPTX, ODT) under a register or `auto`."""
    require(paths.count("-") <= 1, "stdin may be read only once")
    results = []
    for name in paths:
        document = extract.load_document(name)
        resolved = detect_register(name, document.text) if register == AUTO else canonical_register(register)
        lint = collect_text(document.text, catalog, packs[resolved], document.anchors)
        results.append({"path": name, "format": document.format, "sha256": document.sha256,
                        "resolved_register": resolved, **lint})
    groups = {}
    for index, result in enumerate(results):
        key = result["resolved_register"] if pool else index
        groups.setdefault(key, []).append(result)
    pools = []
    for group in groups.values():
        resolved = group[0]["resolved_register"]
        pooled = pool and len(group) > 1
        summary = evaluate_findings(group, catalog, packs[resolved], pooled=pooled)
        if pooled:
            pools.append({"register": resolved, "files": [r["path"] for r in group],
                          "words": sum(r["words"] for r in group),
                          "clean": all(r["clean"] for r in group), "findings_summary": summary})
    return results, pools


def measure(inputs, rule_id, pattern, source, catalog):
    require(re.fullmatch(r"[a-z][a-z0-9-]*", rule_id), "invalid rule id")
    require(source.strip(), "measurement source must be explicit")
    require(not re.compile(pattern, re.I).search(""), "empty-match pattern")
    files = []
    for name, raw in inputs:
        text = mask_nonprose(raw)
        files.append({"path": name, "sha256": hashlib.sha256(raw.encode()).hexdigest(),
                      "words": len(WORD_RE.findall(text)), "count": len(matches(pattern, text))})
    require(len({f["sha256"] for f in files}) == len(files), "duplicate corpus content would inflate the denominator")
    words = sum(f["words"] for f in files)
    count = sum(f["count"] for f in files)
    require(words > 0, "measurement requires a nonempty prose corpus")
    return {"kind": "computed", "measured_on": datetime.now(timezone.utc).date().isoformat(),
            "source": source, "method": "Exact matches / prose words; caller attests corpus provenance.",
            "preprocessing": PREPROCESSING, "words": words, "counts": {rule_id: count},
            "patterns": {rule_id: pattern}, "ceilings": {rule_id: count * catalog["rate_basis_words"] / words},
            "files": files}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def print_rate_guidance(finding, alpha):
    why = []
    if finding.get("cuts_needed"):
        count = finding.get("pool_count", finding["count"])
        why.append(f"{count} uses; cut at least {finding['cuts_needed']} "
                   f"(at most {finding['max_passing_hits']} pass at this length)")
    bank = finding.get("bank")
    if bank and bank["repeat_p_value"] < alpha:
        cuts = ", ".join(f"{term} -{n}" for term, n in bank.get("repeat_cuts_needed", {}).items())
        why.append(f"favorite repeated: {', '.join(bank['repeated']) or 'top member'} "
                   f"x{bank['max_repeat']} (reduce {cuts})")
    print(f"  TIER{finding['tier']} [{finding['rule']}] {'; '.join(why)}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = Parser(prog="agent-deai", description="Offline prose-tell lint with measured register packs.",
                    epilog="Exit: 0 clean/success; 1 prose findings; 2 input or rule-data error. "
                           "Guard check always exits 0 (advisory). Never rewrites prose input.")
    sub = parser.add_subparsers(dest="command", required=True)
    lint = sub.add_parser("lint", help="Lint text, Markdown, HTML, RTF, PDF, DOCX, PPTX, or ODT files (or - for stdin); "
                                        "default register 'all' runs every rule, 'auto' picks one per file")
    lint.add_argument("paths", nargs="+")
    lint.add_argument("--pool", action="store_true",
                      help="Evaluate files sharing a resolved register against their combined prose length")
    lint.add_argument("--register", choices=LINT_CHOICES, default="all",
                      help="all (alias voice, essay), briefing, default (alias technical), email, product-answer, or auto")
    packs_parser = sub.add_parser("packs", help="Show rules, ceilings, whitelists, and provenance")
    packs_parser.add_argument("--register", choices=CHOICES)
    validation = sub.add_parser("validate", help="Validate all rule measurements and register packs")
    measurement = sub.add_parser("measure", help="Measure a proposed rule on an explicitly sourced local corpus")
    measurement.add_argument("paths", nargs="+")
    measurement.add_argument("--rule-id", required=True)
    measurement.add_argument("--pattern", required=True)
    measurement.add_argument("--source", required=True)
    guard_parser = sub.add_parser("guard", help="Warn on staged prose or install the advisory Git pre-commit hook")
    guard_sub = guard_parser.add_subparsers(dest="guard_command", required=True)
    for verb in ("check", "install"):
        child = guard_sub.add_parser(verb, help="Check staged prose" if verb == "check" else "Install the advisory hook")
        child.add_argument("--register", choices=CHOICES, default="all")
        child.add_argument("--json", action="store_true")
    for child in (lint, packs_parser, validation, measurement):
        child.add_argument("--json", action="store_true", help="Emit the complete machine-readable result")
    try:
        args = parser.parse_args(argv)
        if args.command == "guard":
            from guard import run
            return run(args)
        catalog, packs = load()
        code = 0
        payload = {"schema": "deai-result-v1", "tool": "deai", "command": args.command, "success": True}
        if args.command == "lint":
            results, pools = lint_paths(args.paths, args.register, catalog, packs, pool=args.pool)
            clean = all(result["clean"] for result in results)
            payload.update(register=args.register, clean=clean, files=results, total_files=len(results),
                           total_findings=sum(len(r["findings"]) for r in results))
            if args.pool and len(results) > 1:
                payload.update(pooled=True, pools=pools)
            if args.register == AUTO:
                payload["provenance"] = {r["path"]: packs[r["resolved_register"]]["provenance"] for r in results}
            else:
                payload["provenance"] = pack_for(packs, args.register)["provenance"]
            code = 0 if clean else 1
        elif args.command == "packs":
            selected = {args.register: pack_for(packs, args.register)} if args.register else packs
            payload.update(packs=selected, rules=catalog["rules"], measurements=catalog["measurements"],
                           test=catalog["test"], provenance=catalog["provenance"], total_packs=len(selected))
        elif args.command == "validate":
            payload.update(total_rules=len(catalog["rules"]), total_packs=len(packs))
        else:
            payload["measurement"] = measure(read_inputs(args.paths), args.rule_id, args.pattern, args.source, catalog)
        if args.json or args.command in ("packs", "measure"):
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        elif args.command == "validate":
            print(f"deai: {len(catalog['rules'])} rules, {len(packs)} packs; measurements and policy valid")
        else:
            alpha = catalog["test"]["alpha"]
            for pool in payload.get("pools", []):
                print(f"== Pool ({pool['register']}; {len(pool['files'])} files; {pool['words']} words) ==")
                if pool["clean"]:
                    print("  clean: no prose-tell flags across the pool")
                for finding in pool["findings_summary"]:
                    if finding["tier"] == 1:
                        print(f"  TIER1 [{finding['rule']}] {finding['count']} uses; remove every unwaived hit")
                    else:
                        print_rate_guidance(finding, alpha)
            for result in payload["files"]:
                label = (f"auto -> {result['resolved_register']}" if args.register == AUTO
                         else args.register)
                print(f"== {result['path']} ({result['words']} words; {label}) ==")
                if result["clean"]:
                    print("  clean: no prose-tell flags")
                for finding in result["findings"]:
                    tier = f"TIER{finding['tier']}"
                    if finding["tier"] != 1 and not finding.get("pooled"):
                        print_rate_guidance(finding, alpha)
                    shown_contexts = set()
                    for hit in finding["occurrences"]:
                        print(f"  {tier} {hit['anchor']}: {hit['text']!r} [{finding['rule']}]")
                        if hit["context"] not in shown_contexts:
                            print(f"    context: {hit['context']}")
                            shown_contexts.add(hit["context"])
                for waiver in result.get("waivers", []):
                    print(f"  WAIVED [{waiver['rule']}] line {waiver['line']} ({waiver['scope']}, "
                          f"{waiver['waived_occurrences']} occurrence(s)): {waiver['reason']}")
                for refused in result.get("refused_waivers", []):
                    print(f"  REFUSED WAIVER [{refused['rule']}] line {refused['line']}: {refused['error']}")
                for quote in result.get("quotes", []):
                    print(f"  QUOTED line {quote['line']}: attributed to {quote['source']}")
            if code == 1:
                print("\nRewrite whole sentences in context: read each 3-sentence window, trim 3-4 item lists "
                      "down to the 1-2 sharpest nouns, and split overloaded multi-clause sentences into plain "
                      "standalone subject-verb sentences. Never patch a flagged word or comma in place with "
                      "filler glue (as well as, alongside, along with, together with, A and B and C).")
        return code
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, re.error) as exc:
        if "--json" in argv:
            print(json.dumps({"schema": "deai-result-v1", "tool": "deai", "success": False, "error": str(exc)}))
        else:
            print(f"deai: {exc}", file=sys.stderr)
        return 2

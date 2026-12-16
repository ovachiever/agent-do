"""Deterministic findings and explicit, reasoned waiver accounting."""

from __future__ import annotations

import fnmatch
import ipaddress
from pathlib import PurePosixPath
import re
from urllib.parse import unquote, urlsplit

CATEGORIES = ("leakage", "sprawl", "code_slop", "doc_rot", "history")
DOCS = {
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "ARCHITECTURE.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CHANGELOG.md",
}
SOURCE_SUFFIXES = {
    ".py",
    ".sh",
    ".bash",
    ".zsh",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".mjs",
    ".cjs",
    ".rs",
    ".go",
    ".c",
    ".h",
    ".cpp",
    ".swift",
    ".rb",
    ".java",
    ".kt",
}
SECRETS = re.compile(
    r"-----BEGIN (?:(?:RSA |EC |OPENSSH )?PRIVATE KEY|(?:RSA |EC |OPENSSH |PRIVATE )?KEY)-----"
    r"|\bghp_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bsk-ant-[A-Za-z0-9_-]{10,}|\bsk-(?:proj|live)-[A-Za-z0-9_-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{35}\b|\bsk_live_[A-Za-z0-9]{10,}"
    r"|https?://[^\s/@:'\"<>()\[\]{}\\]+:[^\s/@'\"<>()\[\]{}\\]+@[^\s/'\"<>()\\]+"
)
IP = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\w.])")
NETWORKS = tuple(
    ipaddress.ip_network(x)
    for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)
WAIVER = re.compile(
    r"hygiene-allow(?P<file>-file)?:\s*(?P<rule>[a-z][a-z0-9-]*)\s+--\s*(?P<reason>.*?)\s*(?:\*/|-->)?\s*$"
)
SLOP = {
    "narrated-ticket-or-elision-comment": re.compile(
        r"(?:#|//|/\*).*?(?:\.{3}\s*existing code\s*\.{3}|rest of (?:code|implementation) (?:remains the same|unchanged)|(?:Added for|Fix for(?: ticket)?)\s+mn-[0-9a-f]{6})",
        re.I,
    ),
    "unfinished-placeholder-stub": re.compile(
        r"\b(?:TODO|FIXME):\s*implement\b|\bpass\s*#\s*(?:placeholder|TODO)\b", re.I
    ),
    "tls-verification-disabled": re.compile(
        r"\bverify\s*=\s*False\b|\bCERT_NONE\b|\bNODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0\b|\bcurl\b[^\n]*(?:\s-k\b|\s--insecure\b)"
    ),
}
INLINE = re.compile(r"\b(?:python3?|node)\s+(?:-c|-e)\s+\"((?:\\.|[^\"\\])*)\"", re.S)
EXPANSION = re.compile(r"(?<!\\)(?:\\\\)*\$[A-Za-z_{]")


def canonical_doc(path):
    return path in DOCS or (path.startswith("docs/") and path.endswith(".md"))


def is_test(path):
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return (
        any(x in ("test", "tests", "__tests__") for x in parts[:-1])
        or name.startswith("test_")
        or bool(re.search(r"_test\.", name))
    )


def source_file(path, text):
    return PurePosixPath(path).suffix in SOURCE_SUFFIXES or text.startswith("#!")


def finding(category, rule, path, line=1, column=1, message=None, excerpt=""):
    return {
        "category": category,
        "rule": rule,
        "path": path,
        "line": line,
        "column": column,
        "message": message or rule.replace("-", " "),
        "excerpt": excerpt,
        "remediation": {
            "leakage": "Remove the literal or replace it with runtime configuration; rotate exposed credentials.",
            "sprawl": "Keep local artifacts in ignored .dev/; remove inappropriate files from tracking.",
            "code_slop": "Replace the unsafe or unfinished implementation, or document a reasoned waiver.",
            "doc_rot": "Update the link to an existing repository target.",
            "history": "Correct the affected unpublished commit before pushing.",
        }[category],
    }


def placeholder_secret(value):
    if not value.startswith(("https://", "http://")):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    pair = (parsed.username or "", parsed.password or "")
    return (
        pair in (("user", "pass"), ("username", "password"))
        or parsed.hostname == "example.com"
        or any(
            x.lower() in ("xxx", "<token>") or x.upper().startswith("YOUR_")
            for x in pair
        )
    )


def scan_text(path, text, profile, tracked=True, added=None, code=True, category=None):
    hits = []
    lines = text.splitlines()
    check_code = code and source_file(path, text) and not is_test(path)

    def hit(rule, number, column, kind="leakage"):
        # Do not reproduce credentials, private addresses or machine identities in logs.
        hits.append(
            finding(
                category or kind,
                rule,
                path,
                number,
                column,
                excerpt="[matched literal redacted]"
                if kind == "leakage"
                else "[matched source line]",
            )
        )

    for number, line in enumerate(lines, 1):
        for match in SECRETS.finditer(line):
            if not placeholder_secret(match.group()):
                hit("secret-literal", number, match.start() + 1)
        if tracked:
            for token in profile.get("deny_paths", []):
                if token and token in line:
                    hit("machine-user-path", number, line.index(token) + 1)
            if profile["visibility"] == "public":
                for token in dict.fromkeys(
                    profile.get("org_tokens", []) + profile.get("rig_tokens", [])
                ):
                    if token:
                        match = re.search(
                            r"(?<![A-Za-z0-9])" + re.escape(token) + r"(?![A-Za-z0-9])",
                            line,
                            re.I,
                        )
                        if match:
                            hit("org-or-rig-token", number, match.start() + 1)
                for match in IP.finditer(line):
                    value = match.group()
                    try:
                        address = ipaddress.ip_address(value.split("/")[0])
                    except ValueError:
                        continue
                    # An exact network definition in a network-validation module is not a host endpoint.
                    network_module = re.search(
                        r"(?:network|ipaddr|ip_address|cidr|subnet|validate_ip)",
                        path,
                        re.I,
                    ) or re.search(
                        r"\bipaddress\.(?:ip_network|IPv4Network|IPv6Network)\s*\(",
                        text,
                    )
                    if (
                        value in {str(x) for x in NETWORKS}
                        and network_module
                        and source_file(path, text)
                        and not is_test(path)
                    ):
                        continue
                    if any(address in network for network in NETWORKS):
                        hit("private-network-ip", number, match.start() + 1)
        if check_code and (added is None or number in added):
            for rule, regex in SLOP.items():
                match = regex.search(line)
                if match:
                    hit(rule, number, match.start() + 1, "code_slop")
    if check_code:
        spans = [(match.start(1), match.group(1)) for match in INLINE.finditer(text)]
        # Unquoted interpreter heredocs, including `cat <<EOF | python3`.
        heredoc = re.compile(r"^([^\n]*<<-?\s*([A-Za-z_][A-Za-z0-9_]*)[^\n]*)\n", re.M)
        for match in heredoc.finditer(text):
            if not re.search(r"\b(?:python3?|node)\b", match.group(1)):
                continue
            end = re.search(
                r"^\t*" + re.escape(match.group(2)) + r"\s*$", text[match.end() :], re.M
            )
            if end:
                spans.append(
                    (match.end(), text[match.end() : match.end() + end.start()])
                )
        for start, body in spans:
            for match in EXPANSION.finditer(body):
                offset = start + match.start()
                number = text.count("\n", 0, offset) + 1
                if added is None or number in added:
                    hit(
                        "unquoted-inline-code-interpolation",
                        number,
                        offset - text.rfind("\n", 0, offset),
                        "code_slop",
                    )
    return hits


def scan_path(path, profile, tracked):
    parts = PurePosixPath(path).parts
    name = parts[-1]
    if parts[0] == ".dev" and not tracked:
        return []
    rules = []
    if name in (".DS_Store", "Thumbs.db") or name.endswith((".swp", ".swo", "~")):
        rules.append("os-or-editor-junk")
    if name.endswith((".bak", ".orig", ".rej", ".old")):
        rules.append("backup-or-reject-artifact")
    if len(parts) == 1 and any(
        fnmatch.fnmatchcase(name, pattern)
        for pattern in (
            "scratch*",
            "tmp*",
            "temp_*",
            "debug_*",
            "*.sqlite",
            "*.sqlite3",
            "*.db",
            "Screen Shot*.png",
            "Screenshot*.png",
        )
    ):
        rules.append("root-scratch-clutter")
    if tracked:
        if (
            name in (".env", ".env.local", ".env.production")
            or name.endswith(".pyc")
            or any(x in (".venv", "node_modules", "__pycache__") for x in parts[:-1])
        ):
            rules.append("committed-env-or-build-dir")
        if profile["visibility"] == "public" and parts[0] in (
            ".manna",
            ".handoff",
            ".zpc",
            ".coord",
        ):
            rules.append("public-workflow-tracking")
    return [finding("sprawl", rule, path) for rule in rules]


def scan_identity(commit, author, committer, profile):
    if profile["visibility"] != "public":
        return []
    findings = []
    for role, email in (("author", author), ("committer", committer)):
        if not re.fullmatch(
            r"[^@\s]+@users\.noreply\.github\.com", email, re.I
        ) and email not in profile.get("public_emails", []):
            findings.append(
                finding(
                    "history",
                    "public-git-identity",
                    commit,
                    message=role + " email is not approved for public history",
                    excerpt="[email redacted]",
                )
            )
    return findings


def scan_docs(path, text, exists):
    masked, fence = [], None
    for line in text.splitlines(keepends=True):
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if match:
            token = match.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            masked.append("\n" if line.endswith("\n") else "")
        else:
            masked.append(("\n" if line.endswith("\n") else "") if fence else line)
    clean = "".join(masked)
    clean = re.sub(
        r"<!--.*?(?:-->|$)", lambda m: "\n" * m.group().count("\n"), clean, flags=re.S
    )
    findings = []
    for match in re.finditer(r"!?\[[^\]\n]*\]\(([^\n]*?)\)", clean):
        target = match.group(1).strip()
        if not target or "<" in target or "*" in target or target.startswith("#"):
            continue
        target = re.split(r"\s+['\"]", target, maxsplit=1)[0].split("#", 1)[0]
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target) or target.startswith("//"):
            continue
        target = unquote(target.split("?", 1)[0])
        if not target or exists(path, target):
            continue
        findings.append(
            finding(
                "doc_rot",
                "broken-doc-reference",
                path,
                clean.count("\n", 0, match.start()) + 1,
                match.start() - clean.rfind("\n", 0, match.start()),
                "Relative documentation target does not exist inside the repository",
                target,
            )
        )
    return findings


def comment_directives(text):
    """Locate directives in comments, excluding quoted strings and docstrings."""
    quote, block_comment = None, False
    for number, line in enumerate(text.splitlines(), 1):
        index = 0
        while index < len(line):
            if block_comment:
                end = line.find("*/", index)
                fragment = line[index : end + 2] if end >= 0 else line[index:]
                match = WAIVER.search(fragment)
                if match:
                    yield number, match
                if end < 0:
                    break
                block_comment, index = False, end + 2
            elif quote:
                if line[index] == "\\":
                    index += 2
                elif line.startswith(quote, index):
                    index += len(quote)
                    quote = None
                else:
                    index += 1
            elif line.startswith(("#", "//", "<!--"), index):
                match = WAIVER.search(line[index:])
                if match:
                    yield number, match
                break
            elif line.startswith("/*", index):
                block_comment, index = True, index + 2
            elif line.startswith(('"""', "'''"), index):
                quote = line[index : index + 3]
                index += 3
            elif line[index] in "\"'`":
                quote = line[index]
                index += 1
            else:
                index += 1
        # Ordinary quotes in prose are not multiline strings. Triple quoted
        # source strings and block comments retain their state across lines.
        if quote and len(quote) == 1 and not line.endswith("\\"):
            quote = None


def apply_waivers(findings, text, profile):
    if not findings:
        return [], []
    directives = []
    for number, match in comment_directives(text):
        scope = "file" if match.group("file") else "inline"
        reason = match.group("reason").strip()
        if len(re.sub(r"\s", "", reason)) >= 8 and (scope != "file" or number <= 10):
            directives.append((match.group("rule"), number, scope, reason))
    remaining, honored = [], []
    for hit in findings:
        waiver = None
        for rule, number, scope, reason in directives:
            if hit["rule"] == rule and (
                scope == "file" or hit["line"] in (number, number + 1)
            ):
                waiver = {
                    "rule": rule,
                    "path": hit["path"],
                    "line": number,
                    "scope": scope,
                    "reason": reason,
                }
                break
        if waiver is None:
            for entry in profile.get("waivers", []):
                if not isinstance(entry, dict):
                    continue
                reason, pattern = entry.get("reason"), entry.get("path")
                if (
                    entry.get("rule") == hit["rule"]
                    and isinstance(reason, str)
                    and isinstance(pattern, str)
                    and len(re.sub(r"\s", "", reason)) >= 8
                    and fnmatch.fnmatchcase(hit["path"], pattern)
                ):
                    waiver = {
                        "rule": hit["rule"],
                        "path": hit["path"],
                        "line": hit["line"],
                        "scope": "repo",
                        "reason": reason,
                    }
                    break
        if waiver:
            if waiver not in honored:
                honored.append(waiver)
        else:
            remaining.append(hit)
    return remaining, honored

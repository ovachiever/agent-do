"""Deterministic findings and explicit, reasoned waiver accounting."""

from __future__ import annotations

import fnmatch
import ast
from bisect import bisect_left
from functools import lru_cache
import ipaddress
import json
from pathlib import PurePosixPath
import re
import shlex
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
    r"|\bnpm_[A-Za-z0-9]{36}\b|\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}\b"
    r"|\bhf_[A-Za-z0-9]{34,}\b|\bgsk_[A-Za-z0-9]{48,}\b"
    r"|\br8_[A-Za-z0-9]{36,}\b|\blin_api_[A-Za-z0-9]{36,}\b"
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
GATE_VARIABLES = {"AGENT_DO_HYGIENE", "AGENT_DO_PROSE_LINT", "AGENT_DO_DESIGN_STOP_GATE"}
INLINE = re.compile(r"\b(?:python3?|node)\s+(?:-c|-e)\s+\"((?:\\.|[^\"\\])*)\"", re.S)
EXPANSION = re.compile(r"(?<!\\)(?:\\\\)*\$[A-Za-z_{]")
HISTORICAL_DOC_TOKENS = (
    "changelog",
    "release-notes",
    "releases",
    "history",
    "migration",
    "upgrading",
)
HISTORICAL_DOC_DIRS = {
    "adr",
    "adrs",
    "decisions",
    "migrations",
    "releases",
    "changelog",
    "history",
}
INVENTORY_SOURCES = {
    "lib/runtimes.json",
    "lib/launch-identity.json",
    "registry.yaml",
    "models.yaml",
    ".hygiene.yaml",
}
RUNTIME_OVERVIEW_DOCS = {
    "README.md",
    "CLAUDE.md",
    "ARCHITECTURE.md",
    "docs/INTEGRATION.md",
}
NUMBER_WORDS = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_CAPABILITY_VERBS = (
    "accept|add|admit|allow|apply|audit|bind|block|build|cache|call|capture|carry|"
    "check|classify|clean|clear|close|collect|compile|compute|configure|connect|"
    "consume|contain|convert|copy|count|create|decode|default|delegate|deliver|"
    "deny|derive|detect|dispatch|display|drop|emit|enable|encode|enforce|ensure|"
    "evaluate|execute|expect|expose|export|extract|fail|fall|fetch|filter|find|"
    "fire|fix|flag|follow|format|forward|gate|generate|group|guard|handle|hold|"
    "honor|identify|ignore|implement|import|include|index|infer|inject|inspect|"
    "install|invoke|isolate|issue|keep|launch|limit|link|lint|list|live|load|"
    "lock|log|lose|maintain|make|manage|map|mark|mask|match|measure|merge|migrate|"
    "mint|mirror|mount|move|name|normalize|notify|observe|offer|open|operate|own|"
    "package|parse|pass|patch|perform|persist|pick|pin|place|plan|poll|pool|"
    "populate|prefer|prepare|present|preserve|prevent|print|probe|process|produce|"
    "promote|protect|prove|provide|prune|publish|pull|push|query|queue|quote|"
    "raise|re-check|read|reap|rebuild|receive|recognize|reconcile|record|recover|"
    "redact|redirect|reduce|reflow|refresh|refuse|register|reject|release|reload|"
    "rely|remain|remove|rename|render|reopen|repair|repeat|replace|replay|reply|"
    "report|request|require|rerank|rerun|reset|resolve|respect|respond|restore|"
    "restrict|resume|retain|retire|retrieve|retry|return|reveal|reverse|revert|"
    "review|rewrite|route|run|sample|sanitize|save|scan|schedule|scope|score|"
    "scrub|seal|search|seed|select|send|separate|serialize|serve|set|share|ship|"
    "show|sign|skip|sort|source|spawn|split|stage|stamp|start|state|stop|store|"
    "stream|strip|submit|substitute|succeed|summarize|supersede|supply|support|"
    "suppress|surface|sweep|switch|sync|take|target|terminate|test|throw|touch|"
    "trace|track|translate|transport|treat|trigger|trim|trust|turn|unblock|undo|"
    "unify|unlink|unlock|unpack|update|upgrade|upload|use|validate|verify|view|"
    "wait|wake|walk|warn|watch|win|wire|work|wrap|write"
).split("|")


def _inflect_3sg(verb):
    if verb.endswith("y") and verb[-2] not in "aeiou":
        return verb[:-1] + "ies"
    if verb.endswith(("s", "x", "z", "ch", "sh", "o")):
        return verb + "es"
    return verb + "s"


CHANGELOG_VOICE_PATTERNS = (
    re.compile(
        r"\bnow\s+(?:"
        + "|".join([_inflect_3sg(v) for v in _CAPABILITY_VERBS] + ["has"])
        + r")\b",
        re.I,
    ),
    re.compile(
        r'(?<=[A-Za-z0-9x)\]\'"]\s)now\s+(?:'
        + "|".join(_CAPABILITY_VERBS + ["have"])
        + r")\b"
    ),
    re.compile(
        r"\b(?:as of|new in|added in|introduced in|starting in|deprecated in|removed in)\s+(?:version\s+)?v?\d+\.\d+(?:\.\d+)?\b",
        re.I,
    ),
    re.compile(
        r"\b(?:newly|recently)\s+(?:supported|introduced|shipped|released|landed|deprecated|updated|migrated|replaced)\b"
        r"|\b(?:previously|formerly)\s*,?\s+(?:[^.;\n]{0,60}?\s+)?(?:supported|used|named|called|known\s+as|required|accepted)\b"
        r"|\(\s*formerly\s+[^)\n]+\)",
        re.I,
    ),
)
RUNTIME_COUNT_RE = re.compile(
    r"\b(?P<count>\d+|"
    + "|".join(NUMBER_WORDS)
    + r")\s+(?:supported\s+|active\s+)?(?:agent\s+|coding\s+|cli\s+)?runtimes\b"
    r"|\b(?P<hyphen>\d+|" + "|".join(NUMBER_WORDS) + r")-runtime\b"
    r"|Native Hooks Across\s+(?P<heading>\d+|"
    + "|".join(NUMBER_WORDS)
    + r")\s+Agent Runtimes",
    re.I,
)
TOOL_COUNT_RE = re.compile(
    r"\b(?P<qualified>\d{2,4})\s+(?:bundled\s+|production\s+|registered\s+|verified\s+|machine-contracted\s+)tools\b"
    r"|#\s*(?P<comment>\d{2,4})\s+tools\b"
    r"|\b(?P<badge>\d{2,4})\s+Tools\b"
)
MODEL_ROLE_COUNT_RE = re.compile(
    r"\b(?P<roles>\d+)\s+(?:internal\s+|capability\s+)model\s+roles\b"
    r"|\b(?P<cap_roles>\d+)\s+capability\s+roles\s+across\b",
    re.I,
)


def canonical_doc(path):
    from doc_parity import eligible

    parts = PurePosixPath(path).parts
    return (
        bool(parts)
        and eligible(path)
        and (parts[-1] in DOCS or ("docs" in parts[:-1] and path.endswith(".md")))
    )


def evergreen_doc(path):
    if not canonical_doc(path):
        return False
    return not voice_exempt_doc(path)


def voice_exempt_doc(path):
    """Historical documents can describe change without evergreen voice rules."""
    pure = PurePosixPath(path)
    name = pure.name.lower()
    if any(token in name for token in HISTORICAL_DOC_TOKENS):
        return True
    if re.match(r"^\d{4}-\d{2}-\d{2}[-_]", name):
        return True
    return any(part.lower() in HISTORICAL_DOC_DIRS for part in pure.parts[:-1])


def inventory_source(path):
    if path in INVENTORY_SOURCES or PurePosixPath(path).name in (
        "package.json",
        "Cargo.toml",
        "pyproject.toml",
        "go.mod",
    ):
        return True
    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 3 and parts[0] == "hooks" and not parts[1].startswith((".", "_"))
    )


def doc_trigger_path(path, status=None, text=""):
    """One structural-change predicate shared by Git, turn lint and Stop."""
    from doc_parity import extract_cli_and_manifest_surfaces, public_module

    if status in ("D", "R", "deleted_or_moved"):
        return True
    if canonical_doc(path) or inventory_source(path):
        return True
    if status in ("A", "??", "created_untracked") and public_module(path):
        return True
    return bool(text and extract_cli_and_manifest_surfaces([path], lambda _: text))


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


def finding(
    category,
    rule,
    path,
    line=1,
    column=1,
    message=None,
    excerpt="",
    remediation=None,
):
    return {
        "category": category,
        "rule": rule,
        "path": path,
        "line": line,
        "column": column,
        "message": message or rule.replace("-", " "),
        "excerpt": excerpt,
        "remediation": remediation
        or {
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


def _bypassed_argv(argv):
    return (
        len(argv) >= 3 and argv[0] == "git" and argv[1] in ("commit", "push")
        and "--no-verify" in argv[2:argv.index("--") if "--" in argv else len(argv)]
    )


def _shell_bypass_lines(text):
    """Inspect shell command words, never quoted messages or comment bodies."""
    def bypassed(command):
        words = [value for value, _ in command]
        index = 0
        environment_command = False
        while index < len(words) and words[index] in {"export", "env", "then", "do", "if", "!"}:
            environment_command |= words[index] in {"export", "env"}
            index += 1
        while index < len(words) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[index], re.S):
            if not environment_command and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", command[index][1]):
                break
            key, value = words[index].split("=", 1)
            if key in GATE_VARIABLES and value == "0":
                return True
            index += 1
        return _bypassed_argv(words[index:])

    hits, pending = set(), []
    for number, line in enumerate(text.splitlines(), 1):
        pending.append(line)
        if line.endswith(chr(92)):
            continue
        lexer = shlex.shlex("\n".join(pending), posix=False, punctuation_chars=";&|()")
        lexer.whitespace_split = True
        try:
            words = list(lexer)
        except ValueError:
            # Keep multiline quoted strings together, including quoted prose.
            continue
        command = []
        for word in words + [";"]:
            if word and all(char in ";&|()" for char in word):
                if bypassed(command):
                    hits.update(range(number - len(pending) + 1, number + 1))
                command = []
            else:
                # Keep quoted punctuation distinct from command separators.
                try:
                    decoded = shlex.split(word)
                except ValueError:
                    decoded = []
                command.append((decoded[0] if len(decoded) == 1 else word, word))
        pending = []
    return hits


def _python_bypass_lines(text):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update({x.asname or x.name: x.name for x in node.names})
        elif isinstance(node, ast.ImportFrom) and node.module:
            aliases.update({x.asname or x.name: node.module + "." + x.name for x in node.names})

    def name(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return name(node.value) + "." + node.attr
        return ""

    def literal(node):
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError):
            return None

    def disabled_env(node):
        return isinstance(node, ast.Dict) and any(
            isinstance(literal(key), str) and literal(key) in GATE_VARIABLES
            and literal(value) == "0" for key, value in zip(node.keys, node.values)
        )

    hits = set()
    execution = {"subprocess." + method for method in (
        "run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"
    )} | {"os.system", "os.popen", "asyncio.create_subprocess_shell", "asyncio.create_subprocess_exec"}
    for node in ast.walk(tree):
        bypass = False
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bypass = literal(node.value) == "0" and any(
                isinstance(target, ast.Subscript) and name(target.value) == "os.environ"
                and literal(target.slice) in GATE_VARIABLES
                for target in targets
                if isinstance(target, ast.Subscript) and isinstance(literal(target.slice), str)
            )
        if isinstance(node, ast.Call):
            called = name(node.func)
            if called in {"os.putenv", "os.environ.__setitem__"} and len(node.args) >= 2:
                key = literal(node.args[0])
                bypass = isinstance(key, str) and key in GATE_VARIABLES and literal(node.args[1]) == "0"
            if called == "os.environ.update":
                bypass = any(disabled_env(arg) for arg in node.args) or any(
                    kw.arg in GATE_VARIABLES and literal(kw.value) == "0" for kw in node.keywords
                )
            if called in execution:
                bypass |= any(kw.arg == "env" and disabled_env(kw.value) for kw in node.keywords)
                command = node.args[0] if node.args else next(
                    (kw.value for kw in node.keywords if kw.arg == "args"), None
                )
                value = literal(command)
                if isinstance(value, str):
                    bypass |= bool(_shell_bypass_lines(value))
                elif isinstance(value, (list, tuple)):
                    bypass |= _bypassed_argv(value)
                if called == "asyncio.create_subprocess_exec":
                    bypass |= _bypassed_argv([literal(arg) for arg in node.args])
        if bypass:
            hits.update(range(node.lineno, node.end_lineno + 1))
    return hits


_CODE_TOKENS = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)"
    r'|(?P<string>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`)'
    r"|(?P<name>[A-Za-z_$][\w$]*)|(?P<punct>\S)"
)


def _compiled_bypass_lines(text):
    """Closed literal env/execution forms in JS/TS, Rust and Go token streams."""
    tokens = []
    source_offset, source_line = 0, 1
    for match in _CODE_TOKENS.finditer(text):
        source_line += text.count("\n", source_offset, match.start())
        source_offset = match.start()
        if match.lastgroup == "comment":
            continue
        value = match.group()
        if match.lastgroup == "string":
            # Decode only the shared literal escapes; foreign-language literals
            # must never be parsed as Python code or leak parser warnings.
            value = re.sub(r"\\(['\"\\])", r"\1", value[1:-1])
            value = json.dumps(value)
        tokens.append((value, source_line))
    # Canonical token spelling removes comments while keeping strings indivisible.
    stream = " ".join(value for value, _ in tokens)
    offsets = []
    cursor = 0
    for value, line in tokens:
        offsets.append((cursor, cursor + len(value), line))
        cursor += len(value) + 1
    starts = [start for start, _, _ in offsets]
    code_starts = {start: i for i, (start, _, _) in enumerate(offsets)
                   if not tokens[i][0].startswith('"')}
    key = "(?:" + "|".join(sorted(GATE_VARIABLES)) + ")"
    patterns = (
        rf'\bprocess \. env (?:\. {key}|\[ "{key}" \]) = "0"',
        rf'\b(?:os \. Setenv|(?:std : : )?env : : set_var) \( "{key}" , "0"',
        rf'\. env \( "{key}" , "0"',
    )
    hits = set()
    for pattern in patterns:
        for match in re.finditer(pattern, stream):
            if match.start() not in code_starts:
                continue
            hits.update(line for _, line in tokens[code_starts[match.start()]:bisect_left(starts, match.end())])
    # Parse balanced call arguments rather than treating arbitrary string contents
    # as executable commands. This includes Rust's literal arg/args builder chain.
    call = re.compile(r'\b(?:execSync|exec|execFile|execFileSync|spawn|spawnSync|exec \. Command|Command : : new) \(')
    for match in call.finditer(stream):
        if match.start() not in code_starts:
            continue
        start_index = bisect_left(starts, match.end())
        if start_index == len(tokens):
            continue
        depth, end_index = 1, start_index
        for end_index in range(start_index, len(tokens)):
            value = tokens[end_index][0]
            depth += (value == "(") - (value == ")")
            if depth == 0:
                break
        selected = tokens[start_index:end_index]
        if match.group().startswith("Command : : new"):
            cursor = end_index + 1
            while cursor + 2 < len(tokens) and tokens[cursor][0] == "." and tokens[cursor + 1][0] in {"arg", "args"}:
                cursor += 3
                depth = 1
                while cursor < len(tokens) and depth:
                    value = tokens[cursor][0]
                    depth += (value == "(") - (value == ")")
                    if depth:
                        selected.append(tokens[cursor])
                    cursor += 1
        values = [json.loads(value) for value, _ in selected if value.startswith('"')]
        env_disabled = re.search(rf'\benv : \{{[^}}]*"?{key}"? : "0"', " ".join(value for value, _ in selected))
        if values and (bool(_shell_bypass_lines(values[0])) or _bypassed_argv(values) or env_disabled):
            hits.update(line for _, line in selected)
    return hits


def gate_bypass_lines(path, text):
    suffix = PurePosixPath(path).suffix
    if suffix == ".py":
        return _python_bypass_lines(text)
    if suffix in {".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs", ".rs", ".go"}:
        return _compiled_bypass_lines(text)
    if suffix in {".yml", ".yaml"}:
        hits, run_indent = set(), None
        for number, line in enumerate(text.splitlines(), 1):
            indent = len(line) - len(line.lstrip())
            entry = re.match(r"\s*(AGENT_DO_\w+)\s*:\s*['\"]?0['\"]?\s*(?:#.*)?$", line)
            if entry and entry[1] in GATE_VARIABLES:
                hits.add(number)
            run = re.match(r"\s*(?:-\s*)?run:\s*(.*)", line)
            if run:
                body = run[1]
                run_indent = indent if body in {"|", ">", "|-", ">-"} else None
                if run_indent is None:
                    if body.startswith(("'", '"')) and body[-1:] == body[:1]:
                        body = body[1:-1]
                    if _shell_bypass_lines(body):
                        hits.add(number)
            elif run_indent is not None:
                if line.strip() and indent <= run_indent:
                    run_indent = None
                elif _shell_bypass_lines(line):
                    hits.add(number)
        return hits
    if PurePosixPath(path).name in {"Makefile", "Justfile"}:
        text = re.sub(r"(?m)^(\s*)[@+-]+", r"\1", text)
    return _shell_bypass_lines(text)


def scan_text(path, text, profile, tracked=True, added=None, code=True, category=None):
    hits = []
    lines = text.splitlines()
    check_code = code and source_file(path, text) and not is_test(path)
    check_gate = code and not is_test(path) and (
        check_code
        or PurePosixPath(path).name in {"Makefile", "Justfile"}
        or (
            PurePosixPath(path).parent == PurePosixPath(".github/workflows")
            and path.endswith((".yml", ".yaml"))
        )
    )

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
    if check_gate:
        for number in sorted(gate_bypass_lines(path, text)):
            if added is None or number in added:
                hit("gate-bypass-in-repo", number, 1, "code_slop")
    if code and tracked and not is_test(path):
        conflict_text = _mask_markdown(text) if path.endswith(".md") else text
        opening = separator = None
        for number, line in enumerate(conflict_text.splitlines(), 1):
            if line.startswith("<" * 7 + " "):
                opening, separator = number, None
            elif opening is not None:
                if line == "=" * 7 or line.startswith(
                    ("=" * 7 + " ", "|" * 7 + " ")
                ):
                    separator = number
                elif line.startswith(">" * 7 + " "):
                    if separator is not None and (
                        added is None or bool({opening, separator, number} & added)
                    ):
                        hit("unresolved-merge-conflict", opening, 1, "code_slop")
                    opening = separator = None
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
        env_file = name == ".env" or (
            name.startswith(".env.")
            and name not in {
                ".env.example", ".env.sample", ".env.template",
                ".env.defaults", ".env.dist", ".env.schema",
            }
            and not name.endswith((".example", ".sample", ".template", ".dist", ".schema"))
        )
        private_key = not is_test(path) and (
            name in {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}
            or name.endswith((".pem", ".key", ".p12", ".pfx", ".keystore"))
        )
        if (
            env_file
            or private_key
            or name.endswith((
                ".db-wal", ".db-shm", ".sqlite-wal", ".sqlite-shm",
                ".sqlite3-wal", ".sqlite3-shm",
            ))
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


MARKDOWN_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[^\n]*(?:\n|$)", re.M)
MARKDOWN_QUOTE = re.compile(r"^[ \t]*>[^\n]*(?:\n|$)", re.M)


@lru_cache(maxsize=64)
def _mask_markdown(text, mask_inline_code=False, mask_blockquotes=False):
    # Walk fence markers, not every prose line. Preserve exact newline counts.
    fence, start, cursor, chunks = None, 0, 0, []
    if "```" in text or "~~~" in text:
        for match in MARKDOWN_FENCE.finditer(text):
            token = match[1]
            if fence is None:
                fence, start = token, match.start()
            elif token[0] == fence[0] and len(token) >= len(fence):
                chunks.extend(
                    (text[cursor:start], "\n" * text.count("\n", start, match.end()))
                )
                cursor, fence = match.end(), None
        if fence:
            chunks.extend((text[cursor:start], "\n" * text.count("\n", start)))
            cursor = len(text)
        chunks.append(text[cursor:])
        text = "".join(chunks)
    if mask_blockquotes and ">" in text:
        text = MARKDOWN_QUOTE.sub(lambda m: "\n" if m[0].endswith("\n") else "", text)
    if "<!--" in text:
        text = re.sub(
            r"<!--.*?(?:-->|$)", lambda m: "\n" * m[0].count("\n"), text, flags=re.S
        )
    if mask_inline_code and "`" in text:
        text = re.sub(r"`[^`\n]+`", lambda m: "x" * len(m[0]), text)
    return text


def _count_yaml_section_keys(text, section):
    in_section = False
    count = 0
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not in_section:
            if re.match(r"^" + re.escape(section) + r":\s*(?:#.*)?$", line):
                in_section = True
            continue
        if not line.startswith(" "):
            break
        if re.match(r"^  [A-Za-z0-9][A-Za-z0-9_-]*:\s*(?:#.*)?$", line):
            count += 1
    return count


def _mentioned_hook_dirs(text):
    # Match bare `hooks/<dir>/` tokens (excluding `hooks/<dir>/<file>` script citations)
    # and ASCII directory-tree children under a `├── hooks/` / `└── hooks/` block.
    if "hooks/" not in text:
        return set()
    mentioned = {
        match.group(1)
        for match in re.finditer(
            r"(?<![/\w.-])hooks/([a-z0-9_-]+)/(?![A-Za-z0-9_-])",
            text,
        )
    }
    in_hooks_tree = False
    for line in text.splitlines():
        if "hooks/" in line and re.search(r"[├└]──\s+hooks/\s*(?:#.*)?$", line):
            in_hooks_tree = True
            continue
        if in_hooks_tree:
            child = re.match(r"^[│\s]*[├└]──\s+([a-z0-9_-]+)/\s*(?:#.*)?$", line)
            if child and not line.lstrip().startswith(("├──", "└──")):
                mentioned.add(child.group(1))
                continue
            in_hooks_tree = False
    return mentioned


def discover_inventory(paths, read_text, profile=None):
    from doc_parity import build_inventory

    cache = {}
    source_reader = read_text

    def read_text(path):
        if path not in cache:
            cache[path] = source_reader(path)
        return cache[path]

    inventory = {
        "runtimes": [],
        "hook_dirs": [],
        "tool_count": None,
        "model_role_count": None,
    }
    path_set = set(paths)
    if "lib/runtimes.json" in path_set:
        try:
            parsed = json.loads(read_text("lib/runtimes.json"))
        except (OSError, ValueError, TypeError):
            parsed = {}
        runtimes = parsed.get("runtimes") if isinstance(parsed, dict) else None
        if isinstance(runtimes, dict) and runtimes:
            inventory["runtimes"] = sorted(
                key for key in runtimes if isinstance(key, str) and key.strip()
            )
    hook_dirs = sorted(
        {
            PurePosixPath(p).parts[1]
            for p in path_set
            if p.startswith("hooks/")
            and len(PurePosixPath(p).parts) >= 3
            and not PurePosixPath(p).parts[1].startswith((".", "_"))
        }
    )
    if len(hook_dirs) >= 2:
        inventory["hook_dirs"] = hook_dirs
    if "registry.yaml" in path_set:
        try:
            count = _count_yaml_section_keys(read_text("registry.yaml"), "tools")
        except OSError:
            count = 0
        if count > 0:
            inventory["tool_count"] = count
    if "models.yaml" in path_set:
        try:
            roles = _count_yaml_section_keys(read_text("models.yaml"), "roles")
        except OSError:
            roles = 0
        if roles > 0:
            inventory["model_role_count"] = roles
    inventory.update(build_inventory(path_set, read_text, profile))
    return inventory


def scan_evergreen_voice(path, text):
    if not evergreen_doc(path):
        return []
    clean = _mask_markdown(text, mask_inline_code=True, mask_blockquotes=True)
    remediation = (
        "State current behavior in timeless present tense as if it always existed; "
        "move release-delta phrasing to CHANGELOG.md."
    )
    seen = set()
    hits = []
    for number, line in enumerate(clean.splitlines(), 1):
        lower = line.lower()
        if not (
            "now" in lower
            or "added" in lower
            or "introduced" in lower
            or "deprecated" in lower
            or "removed" in lower
            or "new" in lower
            or "as" in lower
            or "starting" in lower
            or "newly" in lower
            or "recently" in lower
            or "previously" in lower
            or "formerly" in lower
        ):
            continue
        for pattern in CHANGELOG_VOICE_PATTERNS:
            for match in pattern.finditer(line):
                span = (number, match.start() + 1)
                if span in seen:
                    continue
                seen.add(span)
                hits.append(
                    finding(
                        "doc_rot",
                        "changelog-voice-in-evergreen-doc",
                        path,
                        number,
                        match.start() + 1,
                        "Evergreen documentation uses temporal changelog phrasing instead of timeless present tense",
                        match.group(0),
                        remediation=remediation,
                    )
                )
    hits.sort(key=lambda item: (item["line"], item["column"]))
    return hits


def _parse_number_token(raw):
    token = raw.lower()
    return int(token) if token.isdigit() else NUMBER_WORDS[token]


def scan_doc_inventory(path, text, inventory=None, profile=None, *, include_cli=True):
    from doc_parity import active_text, scan_doc_parity

    if not canonical_doc(path):
        return []
    text = active_text(path, text)
    if not text:
        return []
    inventory = inventory or {}
    profile = profile or {}
    remediation = (
        "Update evergreen documentation counts and member lists to match the "
        "repository's live registries, hook directories, and .hygiene.yaml doc_facts."
    )
    no_comments = re.sub(
        r"<!--.*?(?:-->|$)", lambda m: "\n" * m.group().count("\n"), text, flags=re.S
    )
    prose = _mask_markdown(text, mask_inline_code=False, mask_blockquotes=True)
    hits = []

    runtimes = inventory.get("runtimes") or []
    if runtimes:
        expected = len(runtimes)
        for number, line in enumerate(prose.splitlines(), 1):
            if "runtime" not in line.lower():
                continue
            for match in RUNTIME_COUNT_RE.finditer(line):
                token = (
                    match.group("count")
                    or match.group("hyphen")
                    or match.group("heading")
                )
                actual = _parse_number_token(token)
                if actual != expected:
                    hits.append(
                        finding(
                            "doc_rot",
                            "stale-doc-inventory",
                            path,
                            number,
                            match.start() + 1,
                            f"Document states {actual} runtimes, contradicting lib/runtimes.json ({expected})",
                            match.group(0),
                            remediation=remediation,
                        )
                    )
        if path in RUNTIME_OVERVIEW_DOCS:
            for runtime in runtimes:
                if not re.search(
                    r"(?<![A-Za-z0-9])" + re.escape(runtime) + r"(?![A-Za-z0-9])",
                    no_comments,
                    re.I,
                ):
                    hits.append(
                        finding(
                            "doc_rot",
                            "stale-doc-inventory",
                            path,
                            1,
                            1,
                            f"Document omits registered runtime '{runtime}' from lib/runtimes.json",
                            runtime,
                            remediation=remediation,
                        )
                    )

    hook_dirs = inventory.get("hook_dirs") or []
    if hook_dirs and PurePosixPath(path).name.lower() != "changelog.md":
        mentioned = _mentioned_hook_dirs(no_comments)
        if len(mentioned & set(hook_dirs)) >= 4:
            for missing in sorted(set(hook_dirs) - mentioned):
                hits.append(
                    finding(
                        "doc_rot",
                        "stale-doc-inventory",
                        path,
                        1,
                        1,
                        f"Document enumerates hooks/ directories but omits 'hooks/{missing}/'",
                        "hooks/" + missing + "/",
                        remediation=remediation,
                    )
                )

    tool_count = inventory.get("tool_count")
    if tool_count:
        for number, line in enumerate(no_comments.splitlines(), 1):
            if "tools" not in line.lower():
                continue
            for match in TOOL_COUNT_RE.finditer(line):
                token = (
                    match.group("qualified")
                    or match.group("comment")
                    or match.group("badge")
                )
                actual = int(token)
                if actual != tool_count:
                    hits.append(
                        finding(
                            "doc_rot",
                            "stale-doc-inventory",
                            path,
                            number,
                            match.start() + 1,
                            f"Document states {actual} tools, contradicting registry.yaml ({tool_count})",
                            match.group(0),
                            remediation=remediation,
                        )
                    )

    role_count = inventory.get("model_role_count")
    if role_count:
        for number, line in enumerate(no_comments.splitlines(), 1):
            if "roles" not in line.lower():
                continue
            for match in MODEL_ROLE_COUNT_RE.finditer(line):
                actual = int(match.group("roles") or match.group("cap_roles"))
                if actual != role_count:
                    hits.append(
                        finding(
                            "doc_rot",
                            "stale-doc-inventory",
                            path,
                            number,
                            match.start() + 1,
                            f"Document states {actual} model roles, contradicting models.yaml ({role_count})",
                            match.group(0),
                            remediation=remediation,
                        )
                    )

    for entry in profile.get("doc_facts", []):
        if not isinstance(entry, dict) or not fnmatch.fnmatchcase(
            path, entry.get("path", "")
        ):
            continue
        for required in entry.get("must_contain") or []:
            if required not in no_comments:
                hits.append(
                    finding(
                        "doc_rot",
                        "stale-doc-inventory",
                        path,
                        1,
                        1,
                        f"Document is missing required current fact '{required}'",
                        required,
                        remediation=remediation,
                    )
                )
        for forbidden in entry.get("forbid") or []:
            for number, line in enumerate(no_comments.splitlines(), 1):
                col = line.find(forbidden)
                if col >= 0:
                    hits.append(
                        finding(
                            "doc_rot",
                            "stale-doc-inventory",
                            path,
                            number,
                            col + 1,
                            f"Document contains superseded fact '{forbidden}'",
                            forbidden,
                            remediation=remediation,
                        )
                    )
    hits.extend(scan_doc_parity(path, inventory, include_cli=include_cli))
    return hits


def scan_docs(path, text, exists, inventory=None, profile=None, *, include_cli=True):
    clean = _mask_markdown(text)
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
    findings.extend(scan_evergreen_voice(path, text))
    findings.extend(
        scan_doc_inventory(path, text, inventory, profile, include_cli=include_cli)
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

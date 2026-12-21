"""Prose turn ledger: which prose documents THIS session wrote during THIS turn.

The failure this exists for: a turn-end prose gate that infers "the agent wrote
a document" from `git status`, Spotlight, or a directory listing. Each of
those reports other lanes' edits, files the human dropped in, and documents
that were already dirty before the turn began, so the gate either hijacks a
sibling agent or lags behind the file system.

The honest condition is narrower and deterministic:

* a turn starts at the prompt hook (`mark_turn_start`), which stamps
  `turn_start_ns` and snapshots `(mtime_ns, size)` for every prose document
  under the working directory;
* every tool call this session makes is recorded (`record_tool_activity`):
  edit tools name their files directly, and shell commands name redirect
  targets, referenced documents, generator scripts and output directories;
* at Stop (`discover_turn_documents`) a document counts only when this
  session named it explicitly, or when it sits in a directory this session
  touched and its stamp changed after the turn began. Without a turn start the
  ledger falls back strictly to explicit paths and never scans for drift.

State lives under `$AGENT_DO_HOME/hooks/prose-turns/<session-key>.json`, keyed
by `touch_ledger.session_key` so Claude Code, Codex, Cursor and Antigravity
sessions stay isolated, and every read-modify-write holds an `fcntl.flock` on
a sibling `.lock` file so concurrent hooks of one session never lose updates.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts run without locking
    fcntl = None  # type: ignore[assignment]

import touch_ledger

STATE_VERSION = 1

TEXT_SOURCE_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst"})
RENDERED_SUFFIXES = frozenset({".pdf", ".docx", ".pptx", ".rtf", ".odt"})
DOC_SUFFIXES = TEXT_SOURCE_SUFFIXES | RENDERED_SUFFIXES
GENERATOR_SUFFIXES = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".bash", ".rb"})

# Directories whose contents are tooling state, dependencies or build output,
# never prose an agent authored for a reader.
SKIP_DIR_NAMES = frozenset({
    ".git", ".venv", "venv", "node_modules", ".manna", ".coord", ".zpc", ".dev",
    "dist", "build", "target", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".system_generated", ".user_uploaded",
})
SKIP_PATH_SEQUENCES = (("tests", "fixtures"),)

# Shell and edit tool names across Claude Code, Codex, Cursor and Antigravity.
FILE_TOOLS = frozenset({
    "write", "edit", "multiedit", "notebookedit", "write_file", "edit_file",
    "create_file", "write_to_file", "str_replace_editor",
    "str_replace_based_edit_tool", "afterfileedit", "apply_patch", "applypatch",
    "apply-patch",
})
SHELL_TOOLS = frozenset({
    "bash", "shell", "exec", "exec_command", "run_terminal_cmd", "terminal",
    "execute_command", "local_shell", "run_command", "aftershellexecution",
})

# Flags whose next argument (or `=value`) names an output file or directory.
OUTPUT_FLAGS = frozenset({
    "-o", "--out", "--output", "--outfile", "--output-file", "--out-file",
    "--folder", "--dir", "--outdir", "--out-dir", "--output-dir", "--dest",
    "--destination", "--target", "--save", "--save-to", "--write",
})
REDIRECT_OPERATORS = frozenset({">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", ">|"})
SHELL_SEPARATORS = frozenset({"|", "||", "&&", ";", "&"})
ATTACHED_REDIRECT = re.compile(r"^(?:[12&]?>>?|>\|)(?P<target>.+)$")

# The walk that stamps a turn's baseline runs inside a prompt hook. A normal
# repository finishes in milliseconds; this ceiling only protects a session
# started in a huge tree. An incomplete baseline still works: the mtime test
# alone excludes every document untouched since the turn began.
WALK_BUDGET_SECONDS = 0.5

# Marker the stop gate puts at the top of every blocking reason, so a runtime
# that re-submits the reason as a prompt (Cursor follow-ups) continues the
# same turn instead of resetting its bounce count.
GATE_MARKER = "Prose gate (agent-do deai)"


# ── storage ───────────────────────────────────────────────────────────────


def agent_do_home() -> Path:
    raw = os.environ.get("AGENT_DO_HOME") or str(Path.home() / ".agent-do")
    return Path(raw).expanduser()


def state_dir() -> Path:
    return agent_do_home() / "hooks" / "prose-turns"


def state_path(key: str) -> Path:
    return state_dir() / f"{key}.json"


def session_key(payload: dict) -> str:
    key, _scope = touch_ledger.session_key(payload)
    return key


@contextlib.contextmanager
def _locked(key: str) -> Iterator[None]:
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    lock_file = directory / f"{key}.lock"
    with open(lock_file, "a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_state(key: str) -> dict | None:
    path = state_path(key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        return None
    return data


def _write_state(key: str, state: dict) -> None:
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    state["updated_ns"] = time.time_ns()
    fd, temp_name = tempfile.mkstemp(prefix=f".{key}.", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, state_path(key))
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp_name)
        raise
    _sweep_stale(directory)


def _sweep_stale(directory: Path) -> None:
    """Drop state files of sessions that never reached a Stop hook."""
    now = time.time()
    try:
        for entry in directory.iterdir():
            if entry.suffix in (".json", ".lock") and now - entry.stat().st_mtime > touch_ledger.SWEEP_AFTER_SECONDS:
                entry.unlink()
    except OSError:
        pass


def load_state(key: str) -> dict | None:
    with _locked(key):
        return _read_state(key)


def clear_turn(key: str) -> None:
    with _locked(key):
        with contextlib.suppress(FileNotFoundError):
            state_path(key).unlink()


def _empty_state(cwd: str) -> dict:
    return {
        "version": STATE_VERSION,
        "cwd": cwd,
        "turn_start_ns": None,
        "baseline": {},
        "baseline_complete": False,
        "explicit_paths": [],
        "shell_paths": [],
        "watched_dirs": [cwd],
        "generator_scripts": [],
        "bounce_count": 0,
        "last_total_hits": None,
        "last_signature": None,
        "pending_followup": None,
    }


# ── paths ─────────────────────────────────────────────────────────────────


def canonical(raw: str | os.PathLike, cwd: str | os.PathLike | None = None) -> str:
    """One spelling per file: user-expanded, cwd-joined, symlinks resolved."""
    text = os.path.expanduser(os.fspath(raw))
    if not os.path.isabs(text) and cwd is not None:
        text = os.path.join(os.fspath(cwd), text)
    return os.path.realpath(text)


def is_skipped(path: str | os.PathLike) -> bool:
    parts = Path(path).parts
    if any(part in SKIP_DIR_NAMES for part in parts):
        return True
    for sequence in SKIP_PATH_SEQUENCES:
        width = len(sequence)
        if any(tuple(parts[i:i + width]) == sequence for i in range(len(parts) - width + 1)):
            return True
    return False


def is_document(path: str | os.PathLike) -> bool:
    return Path(path).suffix.lower() in DOC_SUFFIXES and not is_skipped(path)


def _shallow_only(directory: str) -> bool:
    """Home and filesystem roots are watched one level deep, never walked."""
    home = os.path.realpath(str(Path.home()))
    return directory in (home, os.path.realpath(os.sep)) or os.path.dirname(directory) == directory


def walk_documents(directories: list[str], deadline: float) -> tuple[dict[str, os.stat_result], bool]:
    """Every prose document under the directories, with its stat; complete flag."""
    found: dict[str, os.stat_result] = {}
    complete = True
    seen_dirs: set[str] = set()
    for root in directories:
        root = os.path.realpath(root)
        if root in seen_dirs or not os.path.isdir(root) or is_skipped(root):
            continue
        seen_dirs.add(root)
        if _shallow_only(root):
            try:
                with os.scandir(root) as entries:
                    for entry in entries:
                        if entry.is_file() and is_document(entry.path):
                            with contextlib.suppress(OSError):
                                found[entry.path] = entry.stat()
            except OSError:
                continue
            continue
        for current, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline:
                complete = False
                break
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIR_NAMES
                           and not is_skipped(os.path.join(current, name))]
            for name in filenames:
                if Path(name).suffix.lower() not in DOC_SUFFIXES:
                    continue
                full = os.path.join(current, name)
                if is_skipped(full):
                    continue
                with contextlib.suppress(OSError):
                    found[full] = os.stat(full)
    return found, complete


# ── turn start ────────────────────────────────────────────────────────────


def _digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def mark_turn_start(key: str, cwd: str, prompt: str | None = None) -> dict:
    """Stamp a new turn, or continue the current one when the prompt is the gate's own follow-up."""
    root = canonical(cwd)
    with _locked(key):
        state = _read_state(key)
        pending = state.get("pending_followup") if state else None
        if state and pending and isinstance(prompt, str) and (
            _digest(prompt) == pending or GATE_MARKER in prompt
        ):
            state["pending_followup"] = None
            _write_state(key, state)
            return state
        fresh = _empty_state(root)
        fresh["turn_start_ns"] = time.time_ns()
        baseline, complete = walk_documents([root], time.monotonic() + WALK_BUDGET_SECONDS)
        fresh["baseline"] = {path: [st.st_mtime_ns, st.st_size] for path, st in baseline.items()}
        fresh["baseline_complete"] = complete
        _write_state(key, fresh)
        return fresh


# ── tool activity ─────────────────────────────────────────────────────────


def _command_text(tool_input: Any) -> str:
    if isinstance(tool_input, str):
        return tool_input
    if isinstance(tool_input, dict):
        for field in ("command", "CommandLine", "cmd", "commandLine", "script"):
            value = tool_input.get(field)
            if isinstance(value, str):
                return value
            if isinstance(value, list):
                return " ".join(shlex.quote(str(part)) for part in value)
    if isinstance(tool_input, list):
        return " ".join(shlex.quote(str(part)) for part in tool_input)
    return ""


def _tokens(command: str) -> list[str]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;<>")
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return re.findall(r"[^\s'\"|;&<>]+|[|;&<>]+", command)


def parse_shell_command(command: str, cwd: str) -> dict[str, list[str]]:
    """Paths a shell command writes, references, runs, or points output at."""
    tokens = _tokens(command)
    written: list[str] = []
    referenced: list[str] = []
    directories: list[str] = []
    generators: list[str] = []

    def consider(raw: str, *, output: bool) -> None:
        raw = raw.strip().strip(";")
        if not raw or raw.startswith("-") or "://" in raw or raw.startswith("&") or raw.startswith("/dev/"):
            return
        path = canonical(raw, cwd)
        suffix = Path(path).suffix.lower()
        if suffix in DOC_SUFFIXES:
            if not is_skipped(path):
                (written if output else referenced).append(path)
        elif suffix in GENERATOR_SUFFIXES:
            if os.path.isfile(path):
                generators.append(path)
        elif os.path.isdir(path):
            directories.append(path)

    expect_target = False
    in_tee = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token in SHELL_SEPARATORS:
            in_tee = False
            expect_target = False
            continue
        if token in REDIRECT_OPERATORS or token in (">", ">>"):
            expect_target = True
            continue
        if expect_target:
            expect_target = False
            consider(token, output=True)
            continue
        attached = ATTACHED_REDIRECT.match(token)
        if attached and not token.startswith(("2>&", ">&", "1>&")):
            consider(attached.group("target"), output=True)
            continue
        if token == "tee":
            in_tee = True
            continue
        if in_tee:
            if not token.startswith("-"):
                consider(token, output=True)
            continue
        flag, _, value = token.partition("=")
        if flag in OUTPUT_FLAGS:
            if value:
                consider(value, output=True)
            elif index < len(tokens) and tokens[index] not in SHELL_SEPARATORS:
                consider(tokens[index], output=True)
                index += 1
            continue
        if flag.startswith("--") and value:
            consider(value, output=False)
            continue
        consider(token, output=False)

    for path in written + referenced:
        parent = os.path.dirname(path)
        if os.path.isdir(parent):
            directories.append(parent)
    return {
        "written": _unique(written),
        "referenced": _unique(referenced),
        "directories": _unique(directories),
        "generators": _unique(generators),
    }


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def _merge(state: dict, field: str, values: list[str]) -> None:
    state[field] = _unique([*state.get(field, []), *values])


def classify_tool(tool_name: str, event: str | None = None) -> str:
    name = (tool_name or "").strip().lower()
    if not name and event:
        lowered = event.strip().lower()
        if lowered == "afterfileedit":
            return "file"
        if lowered in ("aftershellexecution", "beforeshellexecution"):
            return "shell"
    if name in FILE_TOOLS:
        return "file"
    if name in SHELL_TOOLS:
        return "shell"
    return ""


def changed_since_turn(path: str, state: dict) -> bool:
    start = state.get("turn_start_ns")
    if not isinstance(start, int):
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_mtime_ns >= start and state.get("baseline", {}).get(path) != [st.st_mtime_ns, st.st_size]


def record_tool_activity(key: str, cwd: str, tool_name: str, tool_input: Any, event: str | None = None) -> dict:
    """Record what one tool call wrote or referenced; returns the documents it touched."""
    kind = classify_tool(tool_name, event)
    if not kind:
        return {"kind": "", "documents": []}
    root = canonical(cwd)
    touched: list[str] = []
    with _locked(key):
        state = _read_state(key) or _empty_state(root)
        if kind == "file":
            name = (tool_name or "afterFileEdit").strip()
            raw_paths = touch_ledger.extract_paths(name, tool_input if tool_input is not None else {})
            paths = [canonical(raw, root) for raw in raw_paths]
            docs = [path for path in paths if Path(path).suffix.lower() in DOC_SUFFIXES and not is_skipped(path)]
            scripts = [path for path in paths if Path(path).suffix.lower() in GENERATOR_SUFFIXES]
            _merge(state, "explicit_paths", docs)
            _merge(state, "generator_scripts", scripts)
            _merge(state, "watched_dirs", [os.path.dirname(path) for path in docs if os.path.isdir(os.path.dirname(path))])
            touched = docs
        else:
            parsed = parse_shell_command(_command_text(tool_input), root)
            _merge(state, "explicit_paths", parsed["written"])
            _merge(state, "shell_paths", parsed["referenced"])
            _merge(state, "watched_dirs", parsed["directories"])
            _merge(state, "generator_scripts", parsed["generators"])
            touched = [path for path in parsed["written"] if os.path.isfile(path)]
            touched += [path for path in parsed["referenced"] if changed_since_turn(path, state)]
            touched = _unique(touched)
        _write_state(key, state)
    return {"kind": kind, "documents": touched}


# ── discovery at Stop ─────────────────────────────────────────────────────


def _claimed_by_other_sessions(key: str, since_ns: int) -> set[str]:
    """Documents another live session named explicitly during this turn."""
    claimed: set[str] = set()
    try:
        entries = list(state_dir().glob("*.json"))
    except OSError:
        return claimed
    for entry in entries:
        if entry.stem == key:
            continue
        try:
            other = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(other, dict) or not isinstance(other.get("updated_ns"), int):
            continue
        if other["updated_ns"] < since_ns:
            continue
        claimed.update(path for path in other.get("explicit_paths", []) if isinstance(path, str))
    return claimed


def discover_turn_documents(key: str, cwd: str | None = None) -> list[dict]:
    """The documents this session wrote this turn, source-wins deduplicated."""
    state = load_state(key)
    if not state:
        return []
    explicit = [path for path in state.get("explicit_paths", []) if os.path.isfile(path) and is_document(path)]
    start = state.get("turn_start_ns")
    candidates: list[str] = list(explicit)
    if isinstance(start, int):
        candidates += [path for path in state.get("shell_paths", []) if is_document(path) and changed_since_turn(path, state)]
        others = _claimed_by_other_sessions(key, start)
        found, _complete = walk_documents(list(state.get("watched_dirs", [])), time.monotonic() + WALK_BUDGET_SECONDS)
        for path, st in found.items():
            if path in others or st.st_mtime_ns < start:
                continue
            if state.get("baseline", {}).get(path) == [st.st_mtime_ns, st.st_size]:
                continue
            candidates.append(path)
    return group_documents(_unique(candidates), [path for path in state.get("generator_scripts", []) if os.path.isfile(path)])


def group_documents(paths: list[str], generators: list[str]) -> list[dict]:
    """Source wins: lint the editable text, name the rendered files to rebuild."""
    by_stem: dict[str, list[str]] = {}
    for path in paths:
        by_stem.setdefault(Path(path).stem.lower(), []).append(path)
    documents: list[dict] = []
    for stem in sorted(by_stem):
        group = sorted(by_stem[stem])
        sources = [path for path in group if Path(path).suffix.lower() in TEXT_SOURCE_SUFFIXES]
        rendered = [path for path in group if Path(path).suffix.lower() in RENDERED_SUFFIXES]
        if sources:
            for source in sources:
                documents.append({"path": source, "rebuilds": rendered, "generator_hint": []})
        else:
            for output in rendered:
                documents.append({"path": output, "rebuilds": [], "generator_hint": sorted(generators)})
    return documents


# ── gate bookkeeping ──────────────────────────────────────────────────────


def gate_state(key: str) -> dict:
    state = load_state(key) or {}
    return {
        "bounce_count": int(state.get("bounce_count") or 0),
        "last_total_hits": state.get("last_total_hits"),
        "last_signature": state.get("last_signature"),
    }


def record_block(key: str, total_hits: int, signature: str, reason: str) -> dict:
    """Count one blocking bounce; returns the updated gate state."""
    with _locked(key):
        state = _read_state(key)
        if state is None:
            raise OSError("prose turn state vanished before the gate could record its bounce")
        state["bounce_count"] = int(state.get("bounce_count") or 0) + 1
        state["last_total_hits"] = total_hits
        state["last_signature"] = signature
        state["pending_followup"] = _digest(reason)
        _write_state(key, state)
        return state

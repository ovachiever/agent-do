"""Touch ledger: which files THIS agent's edit tools touched, per session.

The failure this exists for: a Stop-time quality gate that infers "the agent
did design work" from `git status`. Worktree drift is not agent action — it
includes another lane's edits, a file the human dropped in, and anything
untracked that was already there. Every one of those produced a false
"UI files changed without a browser session" advisory, with advice that could
not be followed because there was no app to open.

The honest condition is: this agent actually edited a design-classified file.
A PostToolUse hook knows exactly that — tool name and file path, per call —
so it appends a line here, keyed by session. The Stop gate peeks the ledger
for its own session and consumes it once a post-edit design audit passes (or
after firing its single continuation-guarded bounce), so the gate means "you
changed this UI file THIS TURN and have not audited it", and never loops.

Shared across Claude Code, Codex, Cursor, and Antigravity hooks (`hooks/claude/`,
`hooks/codex/`, `hooks/cursor/`, `hooks/antigravity/`) and `design_audit.py`.
Imports nothing from the repo.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import time
from typing import Iterator
from pathlib import Path

try:
    import fcntl
except ModuleNotFoundError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

AGENT_DO_HOME = Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do"))
LEDGER_DIR = AGENT_DO_HOME / "hooks" / "touched"

# Ledgers are consumed at Stop on runtimes that have a gate; on runtimes that
# do not, a session's file outlives its session and nothing tells this module
# the session ended. A week is longer than any session that could still be
# writing to the same ledger, so older files are dead and swept on write.
SWEEP_AFTER_SECONDS = 7 * 24 * 3600

# The session key becomes a filename component. POSIX NAME_MAX is 255 bytes
# and the longest real id this sees is a 36-char UUID or an opaque Codex thread
# id of similar size; 64 holds any of them with the ".jsonl" suffix to spare
# while guaranteeing the component never approaches the filesystem limit.
KEY_MAX_CHARS = 64

# When no session id exists the key degrades to a digest of the working
# directory. 16 hex characters is 64 bits — collisions among one user's
# working directories are not a realistic concern, and the key stays short.
CWD_DIGEST_HEX_CHARS = 16

# Tool names that edit a file and carry its path directly in tool_input.
_PATH_TOOLS = {
    "edit",
    "write",
    "multiedit",
    "notebookedit",
    "str_replace_editor",
    "str_replace_based_edit_tool",
    "create_file",
    "write_file",
    "edit_file",
    "write_to_file",
    "afterfileedit",
}
_PATH_KEYS = (
    "file_path",
    "path",
    "Path",
    "notebook_path",
    "filename",
    "filePath",
    "target_file",
)

# Codex edits through apply_patch; the patch text names its files.
_PATCH_TOOLS = {"apply_patch", "applypatch", "apply-patch"}
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$", re.M)
_PATCH_MOVE_RE = re.compile(r"^\*\*\* Move to: (.+?)\s*$", re.M)

# Shell writes: `> path`, `>> path`, `tee path`, `tee -a path`. Heuristic and
# bounded — only redirect targets that look like files (an extension or a
# slash) count, so `2>&1` and `> /dev/null` never do.
_SHELL_TOOLS = {
    "bash",
    "shell",
    "exec",
    "run_terminal_cmd",
    "terminal",
    "execute_command",
    "local_shell",
    "run_command",
}
_REDIRECT_RE = re.compile(r"(?:>>?|\btee\b(?:\s+-a)?)\s*(['\"]?)([^\s'\"|;&<>]+)\1")
_FILE_LIKE_RE = re.compile(r"(?:/|\.[A-Za-z0-9]{1,8}$)")

_PAYLOAD_SESSION_FIELDS = (
    "session_id",
    "thread_id",
    "conversation_id",
    "conversationId",
)

_ENV_SESSION_VARS = (
    "CLAUDE_SESSION_ID",
    "CODEX_THREAD_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_ROOT_CONVERSATION_ID",
    "CURSOR_SESSION_ID",
    "CURSOR_TRACE_ID",
    "OPENCODE_SESSION_ID",
    "AGENT_DO_COORD_SESSION",
)


def _sanitize(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return cleaned[:KEY_MAX_CHARS] or "unknown"


def _resolve_cwd(payload: dict) -> str:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    roots = payload.get("workspace_roots") or payload.get("workspacePaths")
    if isinstance(roots, list) and roots:
        first = roots[0]
        if isinstance(first, str) and first.strip():
            return first.strip()
    return os.getcwd()


def session_key(payload: dict) -> tuple[str, str]:
    """Return (key, scope). scope is 'session' when a real session id was
    found, 'cwd' when the key degraded to the working directory — both the
    writer and the reader degrade the same way, so they still agree."""
    for field in _PAYLOAD_SESSION_FIELDS:
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            return _sanitize(value.strip()), "session"
    for env in _ENV_SESSION_VARS:
        value = os.environ.get(env)
        if value and value.strip():
            return _sanitize(value.strip()), "session"
    cwd = _resolve_cwd(payload)
    digest = hashlib.sha1(str(cwd).encode("utf-8")).hexdigest()[:CWD_DIGEST_HEX_CHARS]
    return f"cwd-{digest}", "cwd"


def ledger_path(key: str) -> Path:
    return LEDGER_DIR / f"{key}.jsonl"


def lock_path(key: str) -> Path:
    return LEDGER_DIR / f"{key}.lock"


@contextmanager
def _ledger_lock(key: str, *, shared: bool = False) -> Iterator[None]:
    """Acquire an advisory flock (`<key>.lock`) around JSONL reads, appends, and truncations."""
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path(key)), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _as_text(tool_input) -> str:
    if isinstance(tool_input, str):
        return tool_input
    if isinstance(tool_input, dict):
        for field in ("patch", "input", "content", "command", "cmd", "CommandLine"):
            value = tool_input.get(field)
            if isinstance(value, str):
                return value
            if isinstance(value, list):
                return " ".join(str(part) for part in value)
        return json.dumps(tool_input)
    if isinstance(tool_input, list):
        return " ".join(str(part) for part in tool_input)
    return str(tool_input or "")


def extract_paths(tool_name: str, tool_input) -> list[str]:
    """Paths an edit tool call touched, as written (may be relative)."""
    name = (tool_name or "").strip().lower()
    paths: list[str] = []
    if name in _PATH_TOOLS and isinstance(tool_input, dict):
        for field in _PATH_KEYS:
            value = tool_input.get(field)
            if isinstance(value, str) and value.strip():
                paths.append(value.strip())
                break
    elif name in _PATCH_TOOLS:
        text = _as_text(tool_input)
        paths.extend(m.group(1) for m in _PATCH_FILE_RE.finditer(text))
        paths.extend(m.group(1) for m in _PATCH_MOVE_RE.finditer(text))
    elif name in _SHELL_TOOLS:
        text = _as_text(tool_input)
        for match in _REDIRECT_RE.finditer(text):
            target = match.group(2)
            if target.startswith("&") or target.startswith("/dev/"):
                continue
            if _FILE_LIKE_RE.search(target):
                paths.append(target)
    seen: set[str] = set()
    unique: list[str] = []
    for path in paths:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def _sweep_stale() -> None:
    try:
        now = time.time()
        for entry in LEDGER_DIR.iterdir():
            if (
                entry.suffix == ".jsonl"
                and now - entry.stat().st_mtime > SWEEP_AFTER_SECONDS
            ):
                key = entry.stem
                lpath = lock_path(key)
                fd = -1
                try:
                    fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if (
                        entry.exists()
                        and now - entry.stat().st_mtime > SWEEP_AFTER_SECONDS
                    ):
                        entry.unlink(missing_ok=True)
                        lpath.unlink(missing_ok=True)
                except OSError:
                    continue
                finally:
                    if fd >= 0:
                        try:
                            if fcntl is not None:
                                fcntl.flock(fd, fcntl.LOCK_UN)
                        except OSError:
                            pass
                        os.close(fd)
    except OSError:
        pass


def _parse_ledger_lines(raw_text: str) -> list[dict]:
    entries: list[dict] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                entries.append(parsed)
        except json.JSONDecodeError:
            continue
    return entries


def record(payload: dict, runtime: str = "") -> list[str]:
    """Append the files this tool call touched. Returns the absolute paths
    recorded (empty when the tool was not an edit)."""
    tool_name = payload.get("tool_name") or payload.get("tool") or ""
    tool_input = payload.get("tool_input")
    if tool_input is None:
        tool_input = payload.get("input") or payload.get("arguments")
    # Cursor afterFileEdit payloads carry file_path at the top level with no tool_name.
    if not tool_name and payload.get("hook_event_name") == "afterFileEdit":
        tool_name = "afterFileEdit"
        if tool_input is None:
            tool_input = payload
    if tool_input is None:
        tool_input = {}
    raw_paths = extract_paths(tool_name, tool_input)
    if not raw_paths:
        return []
    cwd = _resolve_cwd(payload)
    key, scope = session_key(payload)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    _sweep_stale()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    recorded: list[str] = []
    lines_out: list[str] = []
    for raw in raw_paths:
        absolute = (
            str(Path(cwd, os.path.expanduser(raw)).resolve())
            if not os.path.isabs(raw)
            else str(Path(raw).resolve())
        )
        recorded.append(absolute)
        lines_out.append(
            json.dumps(
                {
                    "ts": stamp,
                    "runtime": runtime or os.environ.get("AGENT_DO_HOOK_RUNTIME", ""),
                    "tool": tool_name,
                    "path": absolute,
                    "cwd": str(cwd),
                    "scope": scope,
                }
            )
            + "\n"
        )
    with _ledger_lock(key, shared=False):
        with ledger_path(key).open("a", encoding="utf-8") as handle:
            handle.writelines(lines_out)
            handle.flush()
    return recorded


def peek(key: str) -> list[dict]:
    """Return every recorded entry for the session without truncating the ledger."""
    path = ledger_path(key)
    if not path.exists():
        return []
    try:
        with _ledger_lock(key, shared=True):
            if not path.exists():
                return []
            return _parse_ledger_lines(path.read_text(encoding="utf-8"))
    except OSError:
        return []


def read_and_consume(key: str) -> list[dict]:
    """Atomically return every entry for the session and truncate the ledger under one exclusive flock."""
    path = ledger_path(key)
    if not path.exists():
        return []
    entries: list[dict] = []
    try:
        with _ledger_lock(key, shared=False):
            if not path.exists():
                return []
            entries = _parse_ledger_lines(path.read_text(encoding="utf-8"))
            path.write_text("", encoding="utf-8")
    except OSError:
        return entries
    return entries


def hook_registered(runtime: str) -> bool:
    """Whether the touch-ledger hook is registered for this runtime — the
    difference between 'no edits this turn' and 'nobody is writing ledgers'."""
    antigravity_json = Path(
        os.environ.get(
            "AGENT_DO_ANTIGRAVITY_HOOKS_JSON",
            Path.home() / ".gemini" / "config" / "hooks.json",
        )
    ).expanduser()
    cursor_json = Path(
        os.environ.get("CURSOR_HOOKS_JSON", Path.home() / ".cursor" / "hooks.json")
    ).expanduser()
    codex_json = Path(
        os.environ.get("CODEX_HOOKS_JSON", Path.home() / ".codex" / "hooks.json")
    ).expanduser()
    claude_json = Path(
        os.environ.get(
            "CLAUDE_SETTINGS_PATH", Path.home() / ".claude" / "settings.json"
        )
    ).expanduser()

    spec = {
        "codex": ([codex_json], ("agent-do-touch-ledger",)),
        "claude": ([claude_json], ("agent-do-touch-ledger",)),
        "cursor": ([cursor_json], ("agent-do-touch-ledger",)),
        "antigravity": (
            [antigravity_json],
            ("agent-do-antigravity-hook", "agent-do-touch-ledger"),
        ),
    }.get(runtime)
    if not spec:
        return False
    candidates, markers = spec
    for candidate in candidates:
        try:
            text = candidate.read_text(encoding="utf-8")
            if any(marker in text for marker in markers):
                return True
        except OSError:
            continue
    return False

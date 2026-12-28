"""Session-owned repository changes, recorded at tool boundaries.

Explicit paths belong to the invoking session. Unnamed shell output belongs
to it only when no sibling tool overlapped the pre/post snapshot. Ambiguous
output is left to the Git guard, never assigned from a whole-turn Git delta.
Commands and file contents are not persisted.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

import touch_ledger

GATE_MARKER = "Hygiene gate (agent-do hygiene)"
PROMPTS = {"UserPromptSubmit", "PreInvocation", "beforeSubmitPrompt"}
PRE = {"PreToolUse", "preToolUse", "beforeShellExecution"}
SHELL = {"bash", "shell", "exec", "exec_command", "shell_command", "run_command",
         "run_terminal_cmd", "execute_command", "local_shell", "aftershellexecution"}


def directory() -> Path:
    return Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do")) / "hooks/hygiene"


def session_key(payload: dict) -> str | None:
    key, scope = touch_ledger.session_key(payload)
    # A cwd is not an identity: unnamed peers must never share a ledger.
    if scope != "session":
        return None
    cwd = touch_ledger._resolve_cwd(payload)
    return hashlib.sha256((key + "\0" + os.path.realpath(cwd)).encode()).hexdigest()


@contextlib.contextmanager
def locked():
    directory().mkdir(parents=True, exist_ok=True)
    with (directory() / "ledger.lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _load(key: str) -> dict | None:
    try:
        value = json.loads((directory() / (key + ".json")).read_text())
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _save(key: str, state: dict) -> None:
    fd, name = tempfile.mkstemp(dir=directory(), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(state, handle)
        os.replace(name, directory() / (key + ".json"))
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def load_state(key: str) -> dict | None:
    # Atomic replacement permits a cheap Stop read without creating state.
    return _load(key)


def clear_turn(key: str) -> None:
    with locked():
        with contextlib.suppress(FileNotFoundError):
            (directory() / (key + ".json")).unlink()


def git(root: str, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=5)
    if result.returncode:
        raise ValueError("Cannot read repository snapshot")
    return result.stdout


def names(raw: bytes) -> set[str]:
    return {os.fsdecode(path) for path in raw.split(b"\0") if path}


def snapshot(root: str) -> dict:
    tracked = names(git(root, "ls-files", "-z", "--cached"))
    untracked = names(git(root, "ls-files", "-z", "--others", "--exclude-standard"))
    try:
        head = git(root, "rev-parse", "HEAD").decode().strip()
        tracked |= names(git(root, "ls-tree", "-rz", "--name-only", "HEAD"))
    except ValueError:  # A repository before its first commit.
        head = None
    stamps = {}
    for path in tracked | untracked:
        try:
            stat = (Path(root) / path).lstat()
            stamps[path] = [stat.st_mtime_ns, stat.st_size, stat.st_mode]
        except FileNotFoundError:
            pass
    return {"head": head, "untracked": sorted(untracked), "tracked": sorted(tracked),
            "deleted": sorted(tracked - stamps.keys()), "stamps": stamps}


def _fresh(root: str) -> dict:
    baseline = snapshot(root)
    return {"root": root, "baseline_untracked": baseline["untracked"],
            "baseline_tracked": baseline["tracked"],
            "baseline_deleted": baseline["deleted"], "head": baseline["head"],
            "touched": [], "created_untracked": [], "deleted_or_moved": [],
            "pending": {}, "owned_stamps": {}, "shell_invocations": 0, "bounce_count": 0,
            "last_total_findings": None, "review_blocked": False, "review_digest": None,
            "started_ns": time.time_ns()}


def _relative(raw: str, cwd: str, root: str) -> str | None:
    # Preserve symlink names: hygiene must inspect the link, not its target.
    path = Path(os.path.abspath(os.path.join(cwd, os.path.expanduser(raw))))
    path = Path(os.path.realpath(path.parent)) / path.name
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return None


def _paths(name: str, arguments, cwd: str, root: str) -> set[str]:
    raw = touch_ledger.extract_paths("Bash" if name in SHELL else name, arguments)
    if name in SHELL:
        try:
            tokens = shlex.split(touch_ledger._as_text(arguments))
            # Only mutation operands are explicit ownership evidence. Read
            # arguments must not claim a sibling's concurrent edits.
            for index, token in enumerate(tokens):
                if token not in {"rm", "mv", "cp", "touch", "mkdir"}:
                    continue
                operands = []
                for value in tokens[index + 1:]:
                    if value in {";", "&&", "||", "|"}:
                        break
                    if not value.startswith("-"):
                        operands.append(value)
                raw += operands[-1:] if token == "cp" else operands
        except ValueError:
            pass
    return {path for item in raw if (path := _relative(item, cwd, root)) is not None}


def record(payload: dict) -> None:
    if os.environ.get("AGENT_DO_HYGIENE") == "0":
        return
    key = session_key(payload)
    if key is None:
        return
    cwd = touch_ledger._resolve_cwd(payload)
    event = payload.get("hook_event_name") or payload.get("event") or "PostToolUse"
    name = str(payload.get("tool_name") or event).lower().rsplit(".", 1)[-1]
    if event not in PROMPTS and name not in SHELL | touch_ledger._PATH_TOOLS | touch_ledger._PATCH_TOOLS:
        return
    arguments = payload.get("tool_input", payload)
    if isinstance(arguments, dict):
        cwd = arguments.get("workdir") or arguments.get("cwd") or arguments.get("Cwd") or cwd
    root = os.fsdecode(git(cwd, "rev-parse", "--show-toplevel")).strip()
    tool_id = str(payload.get("tool_use_id") or payload.get("call_id") or
                  hashlib.sha256((("shell" + touch_ledger._as_text(arguments)) if name in SHELL
                                  else name + json.dumps(arguments, sort_keys=True)).encode()).hexdigest())
    with locked():
        state = _load(key)
        if event in PROMPTS:
            prompt = str(payload.get("prompt") or "")
            if state and (state["bounce_count"] or state.get("review_blocked")) and GATE_MARKER in prompt:
                return
            _save(key, _fresh(root))
            return
        if not state or state["root"] != root:
            state = _fresh(root)
        explicit = _paths(name, arguments, cwd, root)
        if event in PRE:
            before = snapshot(root)
            pending = {"before": before, "overlap": False, "explicit": sorted(explicit), "shell": name in SHELL}
            for peer_file in directory().glob("*.json"):
                if peer_file.stem == key:
                    continue
                peer = _load(peer_file.stem)
                if peer and peer["root"] == root and peer.get("pending"):
                    pending["overlap"] = True
                    for value in peer["pending"].values():
                        value["overlap"] = True
                    _save(peer_file.stem, peer)
            state["pending"][tool_id] = pending
            _save(key, state)
            return
        after = snapshot(root)
        pending = state["pending"].pop(tool_id, None)
        if pending is None and name not in SHELL and explicit:
            # Cursor's afterFileEdit changes the event/tool spelling and omits
            # edit text. Match its unique named edit, not the envelope bytes.
            matches = [ident for ident, value in state["pending"].items()
                       if not value.get("shell") and set(value["explicit"]) == explicit]
            if len(matches) == 1:
                pending = state["pending"].pop(matches[0])
        before = pending["before"] if pending else None
        changed = set()
        if before:
            changed = {path for path in before["stamps"].keys() | after["stamps"].keys()
                       if before["stamps"].get(path) != after["stamps"].get(path)}
            explicit |= set(pending["explicit"])
        deleted = set(after["deleted"])
        if before:
            deleted |= set(before["tracked"]) - after["stamps"].keys()
        owned = explicit & (set(after["stamps"]) | deleted)
        if name in SHELL:
            state["shell_invocations"] += 1
            # Shell arguments name read paths too. Only changed names count.
            owned &= changed if before else set()
            if pending and not pending["overlap"]:
                owned |= changed
            for peer_file in directory().glob("*.json"):
                if peer_file.stem != key:
                    peer = _load(peer_file.stem)
                    if peer and peer["root"] == root:
                        peer_owned = {path for path, stamp in peer.get("owned_stamps", {}).items()
                                      if after["stamps"].get(path) == stamp}
                        owned -= peer_owned - explicit
        for field, paths in (
            ("touched", owned),
            ("created_untracked", owned - set(state.get("baseline_tracked", []))
             - set(state.get("baseline_untracked", []))),
            ("deleted_or_moved", owned & (deleted - set(state["baseline_deleted"]))),
        ):
            state[field] = sorted(set(state[field]) | paths)
        state["owned_stamps"].update({path: after["stamps"].get(path) for path in owned})
        _save(key, state)


def manifest(key: str) -> tuple[dict | None, dict]:
    state = load_state(key)
    result = {"touched": [], "created_untracked": [], "deleted_or_moved": []}
    if not state:
        return None, result
    root = Path(state["root"])
    for field in result:
        for path in state[field]:
            exists = os.path.lexists(root / path)
            if exists == (field != "deleted_or_moved"):
                result[field].append(path)
    if any(result.values()):
        result["baseline_head"] = state.get("head")
    return state, result


def record_block(key: str, total: int) -> None:
    with locked():
        state = _load(key)
        if state:
            state["bounce_count"] += 1
            state["last_total_findings"] = total
            _save(key, state)


def record_review_block(key: str, digest: str | None) -> None:
    with locked():
        state = _load(key)
        if state:
            state["review_blocked"] = True
            state["review_digest"] = digest
            _save(key, state)

#!/usr/bin/env python3
"""Deliver leased project/global tripwires before a prompt, command, or file
operation. One lesson ID fires once across all sensors in a session. Advisory
only: no match produces no output and never blocks the user's tool.
"""

# Hooks run under whatever python3 the harness resolves, which on macOS is the
# system 3.9 where `X | None` in an annotation raises at import time.
from __future__ import annotations

import json
import hashlib
import fcntl
import re
import os
import subprocess
import sys
import time
from pathlib import Path

HOOK_START = time.monotonic()

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "lib"))

try:
    from telemetry import record_hook_decision, record_nudge_event
except ModuleNotFoundError:
    record_hook_decision = None
    record_nudge_event = None

# install.sh registers this hook with a 5-second timeout, after which Claude
# Code kills it and drops its output. The subprocess gets what is left of that
# window minus the time already spent here, and a margin to print in.
REGISTERED_HOOK_TIMEOUT_SECONDS = 5.0
CI_HOOK_TIMEOUT_SECONDS = 12.0
PRINT_MARGIN_SECONDS = 0.3


def hook_timeout_seconds() -> float:
    raw = os.environ.get("AGENT_DO_HOOK_DEADLINE_SECONDS", "").strip()
    if raw:
        try:
            parsed = float(raw)
            if parsed >= 1.0:
                return parsed
        except ValueError:
            pass
    if os.environ.get("CI"):
        return CI_HOOK_TIMEOUT_SECONDS
    return REGISTERED_HOOK_TIMEOUT_SECONDS

EVENT_KINDS = {
    "UserPromptSubmit": "prompt",
    "PreToolUse": "command",
    "PostToolUse": "path",
}


def resolve_agent_do_binary() -> str | None:
    env_root = os.environ.get("AGENT_DO_REPO")
    if env_root:
        candidate = Path(env_root).expanduser() / "agent-do"
        if candidate.exists():
            return str(candidate)
    repo_candidate = Path(__file__).resolve().parents[2] / "agent-do"
    if repo_candidate.exists():
        return str(repo_candidate)
    breadcrumb = Path.home() / ".agent-do" / "install-path"
    if breadcrumb.is_file():
        try:
            candidate = Path(breadcrumb.read_text().strip()).expanduser() / "agent-do"
            if candidate.exists():
                return str(candidate)
        except OSError:
            pass
    return None


def value_for(kind: str, input_data: dict) -> str:
    if kind == "prompt":
        return (input_data.get("prompt") or "").strip()
    tool_input = input_data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return ""
    name = str(input_data.get("tool_name", "")).split(".")[-1]
    if kind == "command":
        if name not in ("Bash", "exec_command", "shell_command", "run_command"):
            return ""
        return (tool_input.get("command") or tool_input.get("cmd") or tool_input.get("CommandLine") or "").strip()
    if kind == "path":
        if name not in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "read_file", "edit_file", "write_file"):
            return ""
        return (tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path") or tool_input.get("Path") or "").strip()
    return ""


def session_key(input_data: dict) -> str:
    return (
        input_data.get("session_id")
        or input_data.get("thread_id")
        or os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("AGENT_DO_COORD_SESSION")
        or "unknown"
    )


def seen_path(session: str) -> Path:
    home = Path(os.environ.get("AGENT_DO_HOME") or (Path.home() / ".agent-do"))
    safe = session if re.fullmatch(r"[A-Za-z0-9_.-]+", session) else hashlib.sha256(session.encode()).hexdigest()
    return home / "zpc" / ".state" / "trigger-seen" / f"{safe}.json"


def load_seen(session: str) -> dict:
    path = seen_path(session)
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_seen(session: str, seen: dict) -> None:
    path = seen_path(session)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(seen))
    except OSError:
        pass


def run_bounded(cmd: list[str], cwd: str | None, timeout: float) -> str:
    import signal

    if timeout <= 0:
        return ""
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True,
            env=dict(os.environ, AGENT_DO_ZPC_SOURCE="hook"),
        )
    except OSError:
        return ""
    try:
        out, _ = proc.communicate(timeout=timeout)
        return out or ""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        return ""


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)
    if not isinstance(input_data, dict):
        sys.exit(0)

    event = input_data.get("hook_event_name") or ""
    if event not in ("UserPromptSubmit", "PreToolUse"):
        return
    agent_do = resolve_agent_do_binary()
    if not agent_do:
        return
    cwd = input_data.get("cwd") or os.getcwd()
    sensors = []
    for kind in (("prompt",) if event == "UserPromptSubmit" else ("command", "path")):
        value = value_for(kind, input_data)
        if value:
            sensors.append((kind, value))
    if event == "PreToolUse" and str(input_data.get("tool_name", "")).split(".")[-1] == "apply_patch":
        patch = input_data.get("tool_input") or ""
        if isinstance(patch, dict):
            patch = patch.get("patch") or patch.get("input") or ""
        if isinstance(patch, str):
            sensors.extend(("path", p) for p in re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", patch, re.MULTILINE))
    # Claim-time topic lookup reads Manna; it never runs the supplied command.
    command = next((v for k, v in sensors if k == "command"), "")
    claim = re.search(r"(?:^|[\s;&|])(?:agent-do\s+)?manna\s+claim\s+(mn-[0-9a-f]+)(?=\s|$|[;&|])", command)
    total_timeout = hook_timeout_seconds()
    if claim:
        remaining = total_timeout - (time.monotonic() - HOOK_START) - PRINT_MARGIN_SECONDS
        claim_budget = min(max(2.5, total_timeout * 0.5), remaining)
        raw = run_bounded([agent_do, "manna", "show", claim[1], "--json"], cwd, claim_budget)
        try:
            item = json.loads(raw)
            item = item.get("result", item).get("issue", {})
            topic = " ".join(str(item.get(k) or "") for k in ("title", "description"))
            if topic.strip():
                sensors.append(("prompt", topic))
        except (ValueError, AttributeError):
            pass
    if not sensors:
        return
    session = session_key(input_data)
    if session == "unknown":
        return  # No trustworthy session key means no cross-session suppression.
    state_path = seen_path(session)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        seen = load_seen(session)
        already = {item for values in seen.values() if isinstance(values, list) for item in values}
        fresh, contexts = [], []
        for kind, value in sensors:
            budget = total_timeout - (time.monotonic() - HOOK_START) - PRINT_MARGIN_SECONDS
            raw = run_bounded([agent_do, "zpc", "inject", "--trigger", kind, value, "--json"], cwd, budget)
            try:
                payload = json.loads(raw)
                payload = payload.get("result", payload)
                entries = payload.get("entries", [])
            except (ValueError, AttributeError):
                continue
            for entry in entries:
                identifier, text = entry.get("id"), entry.get("text")
                if identifier and text and identifier not in already:
                    contexts.append(text)
                    fresh.append(identifier)
                    already.add(identifier)
        if not contexts:
            return
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": event, "additionalContext": "\n\n".join(contexts)
        }}), flush=True)
        save_seen(session, {"ids": sorted(already)})
        if record_nudge_event is not None:
            record_nudge_event("zpc_lesson_fired", "zpc_trigger", lessons=fresh, cwd=cwd)



if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        # A lesson is a convenience; the prompt, command, or edit already
        # happened or is about to. Nothing here is worth a nonzero exit.
        sys.exit(0)

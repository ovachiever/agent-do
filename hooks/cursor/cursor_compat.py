#!/usr/bin/env python3
"""Translate Cursor CLI and IDE hook events at the canonical Claude hook seam."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

EVENTS = {
    "sessionStart": "SessionStart",
    "beforeSubmitPrompt": "UserPromptSubmit",
    "preToolUse": "PreToolUse",
    "afterFileEdit": "PostToolUse",
    "afterShellExecution": "PostToolUse",
    "stop": "Stop",
}


class HookError(RuntimeError):
    """A required hook did not produce a usable result."""


def resolve_repo() -> Path | None:
    explicit = os.environ.get("AGENT_DO_REPO", "").strip()
    if explicit:
        candidates = [Path(explicit).expanduser()]
    else:
        # A source checkout owns itself; installed copies use the breadcrumb.
        candidates = [Path(__file__).resolve().parents[2]]
        homes = [
            Path(os.environ.get("AGENT_DO_HOME") or Path.home() / ".agent-do"),
            Path.home() / ".agent-do",
        ]
        for home in dict.fromkeys(homes):
            try:
                installed = (home / "install-path").read_text().strip()
                if installed:
                    candidates.append(Path(installed).expanduser())
            except OSError:
                pass
    for candidate in candidates:
        if all(
            (candidate / name).is_file()
            for name in (
                "lib/hook_identity.py",
                "lib/hook_runner.py",
                "lib/runtimes.json",
                "lib/launch-identity.json",
            )
        ):
            return candidate.resolve()
    return None


def normalize_cwd(raw: dict[str, Any]) -> str:
    cwd = raw.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd
    roots = raw.get("workspace_roots")
    if isinstance(roots, list):
        for root in roots:
            if isinstance(root, str) and root.strip():
                return root
    return os.getcwd()


def native_session(raw: dict[str, Any]) -> str:
    for value in (
        raw.get("conversation_id"),
        raw.get("session_id"),
        os.environ.get("CURSOR_SESSION_ID"),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def identity_updates(repo: Path, host_session: str) -> dict[str, str]:
    sys.path.insert(0, str(repo / "lib"))
    from hook_identity import complete_pin, session_updates

    updates = session_updates(host_session, os.environ, "cursor")
    # The shared helper preserves a complete pin, including its coord identity.
    # Cursor still needs its native id beside that pin for later hook events.
    updates["CURSOR_SESSION_ID"] = host_session
    if host_session and complete_pin(os.environ):
        updates.update(
            {
                key: os.environ[key]
                for key in ("MANNA_SESSION_ID", "MANNA_SESSION_TOKEN")
            }
        )
    elif not host_session:
        for key in ("MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"):
            if key in os.environ:
                updates[key] = ""
    # A Cursor hook must never append exports to its launcher's Claude env file.
    if "CLAUDE_ENV_FILE" in os.environ:
        updates["CLAUDE_ENV_FILE"] = ""
    return updates


def normalize_payload(raw: dict[str, Any], event: str) -> dict[str, Any]:
    payload = dict(
        raw,
        cwd=normalize_cwd(raw),
        session_id=native_session(raw),
        hook_event_name=EVENTS[event],
    )
    if event == "beforeSubmitPrompt":
        prompt = raw.get("prompt", raw.get("message", ""))
        payload["prompt"] = prompt if isinstance(prompt, str) else ""
    if event in {"preToolUse", "afterFileEdit", "afterShellExecution"}:
        given = raw.get("tool_input")
        tool_input = dict(given) if isinstance(given, dict) else {}
        tool_name = raw.get("tool_name", "")
        tool_name = tool_name if isinstance(tool_name, str) else ""
        if (
            event == "afterShellExecution"
            or tool_name in {"Shell", "Bash"}
            or "command" in raw
        ):
            tool_name = "Bash"
            if "command" in raw:
                tool_input["command"] = raw["command"]
        elif event == "afterFileEdit":
            tool_name = "Edit"
            tool_input.update(
                {key: raw[key] for key in ("file_path", "edits") if key in raw}
            )
        payload.update(tool_name=tool_name, tool_input=tool_input)
        if event == "afterShellExecution":
            response = raw.get("tool_response")
            response = dict(response) if isinstance(response, dict) else {}
            response["output"] = raw.get("output", "")
            if isinstance(raw.get("exit_code"), int):
                response["is_error"] = raw["exit_code"] != 0
            payload["tool_response"] = response
    if event == "stop":
        count = raw.get("loop_count", 0)
        payload["stop_hook_active"] = raw.get("stop_hook_active") is True or (
            isinstance(count, int) and count > 0
        )
    return payload


def claude_to_cursor_output(payload: dict[str, Any], *, event: str) -> dict[str, Any]:
    """Emit only fields belonging to the receiving Cursor hook stage."""
    specific = payload.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    permission = specific.get("permissionDecision")
    permission = permission if isinstance(permission, str) else None
    blocked = (
        payload.get("decision") == "block"
        or payload.get("continue") is False
        or permission == "deny"
    )
    reason = (
        specific.get("permissionDecisionReason")
        or specific.get("reason")
        or payload.get("reason")
        or payload.get("stopReason")
    )
    context = (
        specific.get("additionalContext")
        or payload.get("additional_context")
        or payload.get("systemMessage")
    )
    output: dict[str, Any] = {}
    if event == "stop":
        followup = payload.get("followup_message") or (reason if blocked else None)
        if isinstance(followup, str) and followup.strip():
            output["followup_message"] = followup
        elif blocked:
            output["followup_message"] = (
                "agent-do Stop gate blocked completion; resolve its findings before finishing."
            )
        # Receipts are diagnostics, not instructions to start another turn.
        if isinstance(context, str) and context.strip():
            print(context, file=sys.stderr)
        return output
    if isinstance(context, str) and context.strip():
        output["additional_context"] = context
    if event in {"sessionStart", "beforeSubmitPrompt"}:
        output["continue"] = not blocked
        if blocked and isinstance(reason, str) and reason.strip():
            output["user_message"] = reason
    elif event == "preToolUse":
        output["permission"] = (
            "deny"
            if blocked
            else permission
            if permission in {"allow", "ask"}
            else "allow"
        )
        if isinstance(reason, str) and reason.strip():
            output["agent_message"] = reason
        updated = specific.get("updatedInput")
        if isinstance(updated, dict):
            output["updated_input"] = updated
    elif blocked and isinstance(reason, str) and reason.strip():
        # A completed tool cannot be denied retroactively. Keep a failed
        # post-tool check visible to the agent as an unchecked result.
        output["additional_context"] = "\n\n".join(
            filter(None, (output.get("additional_context"), reason))
        )
    return output


def run_canonical_hook(
    repo: Path, hook_rel: str, stdin_payload: dict[str, Any], *, timeout: int = 8
) -> dict[str, Any]:
    hook = repo / hook_rel
    if not hook.is_file():
        raise HookError(f"agent-do hook is missing: {hook_rel}")
    env = dict(os.environ, **identity_updates(repo, stdin_payload["session_id"]))
    env["AGENT_DO_HOOK_RUNTIME"] = "cursor"
    env["PATH"] = str(repo) + os.pathsep + env.get("PATH", "")
    cmd = [sys.executable, str(hook)] if hook.suffix == ".py" else ["bash", str(hook)]
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(stdin_payload),
            text=True,
            capture_output=True,
            check=False,
            env=env,
            cwd=stdin_payload["cwd"],
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise HookError(
            f"agent-do hook could not run: {hook_rel} ({type(error).__name__})"
        ) from error
    if proc.returncode == 2:
        return {
            "decision": "block",
            "reason": f"agent-do hook blocked this event: {hook_rel}",
        }
    if proc.returncode != 0:
        raise HookError(f"agent-do hook failed: {hook_rel} (exit {proc.returncode})")
    if not proc.stdout.strip():
        return {}
    try:
        parsed = json.loads(proc.stdout)
    except ValueError as error:
        raise HookError(f"agent-do hook returned invalid JSON: {hook_rel}") from error
    if not isinstance(parsed, dict):
        raise HookError(f"agent-do hook returned a non-object: {hook_rel}")
    return parsed


def run_event(raw: dict[str, Any], event: str, repo: Path) -> dict[str, Any]:
    payload = normalize_payload(raw, event)
    if not payload["session_id"]:
        raise HookError(
            "agent-do Cursor hook requires conversation_id, session_id, or CURSOR_SESSION_ID"
        )
    hooks: list[tuple[str, int]]
    if event == "sessionStart":
        hooks = [("session-start.sh", 12)]
    elif event == "beforeSubmitPrompt":
        hooks = [("touch-ledger.py", 4), ("prose-lint.py", 4), ("prompt-router.py", 8)]
    elif event == "preToolUse":
        hooks = [("touch-ledger.py", 4)]
        if payload.get("tool_name") in {
            "Bash",
            "Agent",
            "Task",
            "task",
            "subagent",
            "Subagent",
        }:
            hooks.append(("pretooluse-check.py", 8))
    elif event in {"afterFileEdit", "afterShellExecution"}:
        hooks = [("touch-ledger.py", 4)]
        if event == "afterFileEdit":
            hooks.append(("design-check.py", 4))
        hooks.append(("prose-lint.py", 8))
    else:
        hooks = [
            ("design-stop-gate.py", 4),
            ("prose-stop-gate.py", 28),
            ("hygiene-stop-gate.py", 28),
        ]
    output = claude_to_cursor_output({}, event=event)
    for name, timeout in hooks:
        try:
            result = run_canonical_hook(
                repo, "hooks/claude/agent-do-" + name, payload, timeout=timeout
            )
        except HookError as error:
            # Keep running independent Stop gates so all findings survive.
            result = {"decision": "block", "reason": str(error)}
            print(str(error), file=sys.stderr)
        translated = claude_to_cursor_output(result, event=event)
        for key, value in translated.items():
            if (
                key
                in {
                    "additional_context",
                    "agent_message",
                    "user_message",
                    "followup_message",
                }
                and key in output
            ):
                output[key] += "\n\n" + value
            elif key == "continue":
                output[key] = output.get(key, True) and value
            elif key == "permission" and output.get(key) == "deny":
                continue
            else:
                output[key] = value
    if event == "sessionStart" and output.get("continue"):
        output["env"] = identity_updates(repo, payload["session_id"])
        output["env"]["PATH"] = str(repo) + os.pathsep + os.environ.get("PATH", "")
    return output


def main(event: str | None = None) -> None:
    """One JSON response per Cursor event, including hook infrastructure failures."""
    repo: Path | None = None
    try:
        raw = json.load(sys.stdin)
        if not isinstance(raw, dict):
            raise HookError("agent-do Cursor hook expected a JSON object")
        event = event or raw.get("hook_event_name")
        if not isinstance(event, str) or event not in EVENTS:
            raise HookError("agent-do Cursor hook received an unsupported event")
        repo = resolve_repo()
        if repo is None:
            raise HookError(
                "agent-do repository is unavailable; check AGENT_DO_REPO or ~/.agent-do/install-path"
            )
        output = run_event(raw, event, repo)
    except (ValueError, OSError, ImportError, HookError) as error:
        print(str(error), file=sys.stderr)
        if not isinstance(event, str) or event not in EVENTS:
            print("{}")
            return
        output = claude_to_cursor_output(
            {"decision": "block", "reason": str(error)}, event=event
        )
        if event == "sessionStart" and repo is not None:
            output["env"] = identity_updates(repo, "")
    print(json.dumps(output))

#!/usr/bin/env python3
"""Factory event translation; policy and ledgers stay in the canonical hooks."""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path


def text(value: object) -> str:
    return value.strip() if isinstance(value, str) and "\0" not in value else ""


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


def host_session(raw: dict) -> str:
    for value in (
        raw.get("session_id"),
        raw.get("sessionId"),
        raw.get("conversation_id"),
        os.environ.get("DROID_SESSION_ID"),
        os.environ.get("FACTORY_SESSION_ID"),
    ):
        if own := text(value):
            return own
    return ""


def identity_updates(repo: Path, session: str) -> dict[str, str]:
    import hook_identity

    # Use the launch contract for inherited markers and the shared helper for
    # pin/coord selection. Never copy the private pin into output or export files.
    contract = json.loads((repo / "lib/launch-identity.json").read_text())
    pinned = hook_identity.complete_pin(os.environ)
    updates = {
        row["name"]: ""
        for row in contract["clear"]
        if row["name"] in os.environ
        and not (pinned and row["name"] in {"MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"})
    }
    updates.update(hook_identity.session_updates(session, os.environ, "droid"))
    updates["DROID_SESSION_ID"] = session
    updates["AGENT_DO_COORD_RUNTIME"] = "droid"
    updates["MANNA_OPERATOR"] = "0"
    updates["PATH"] = os.pathsep.join(
        [str(repo), os.environ.get("PATH") or "/usr/bin:/bin"]
    )
    return updates


def persist_environment(updates: dict[str, str]) -> None:
    exports = "".join(
        f"export {name}={shlex.quote(value)}\n" for name, value in updates.items()
    )
    # Factory currently documents CLAUDE_ENV_FILE. Accept FACTORY_ENV_FILE
    # when a host supplies it, without writing the same file twice.
    paths = {
        text(os.environ.get(name)) for name in ("FACTORY_ENV_FILE", "CLAUDE_ENV_FILE")
    }
    for path in paths - {""}:
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(exports)
        except OSError:
            pass


def combine(event: str, answers: list[dict]) -> dict:
    """Keep blocking decisions, context, and receipts in Droid's JSON dialect."""
    output: dict = {}
    specific: dict = {}
    contexts, reasons, messages = [], [], []
    rank = {None: 0, "allow": 1, "ask": 2, "deny": 3}
    for answer in answers:
        child = answer.get("hookSpecificOutput")
        child = child if isinstance(child, dict) else {}
        if context := text(child.get("additionalContext")):
            contexts.append(context)
        if message := text(answer.get("systemMessage")):
            messages.append(message)
        if answer.get("continue") is False:
            output["continue"] = False
            output["stopReason"] = (
                text(answer.get("stopReason")) or "Stopped by agent-do hook"
            )
        if answer.get("decision") == "block":
            output["decision"] = "block"
            reasons.append(text(answer.get("reason")) or "Blocked by agent-do hook")
        permission = child.get("permissionDecision")
        if (
            event == "PreToolUse"
            and isinstance(permission, str)
            and permission in {"allow", "ask", "deny"}
        ):
            if rank[permission] > rank[specific.get("permissionDecision")]:
                specific["permissionDecision"] = permission
                specific["permissionDecisionReason"] = (
                    text(child.get("permissionDecisionReason"))
                    or text(answer.get("reason"))
                    or "agent-do preflight decision"
                )
        if event == "PreToolUse" and isinstance(child.get("updatedInput"), dict):
            specific.setdefault("updatedInput", {}).update(child["updatedInput"])
    if reasons:
        output["reason"] = "\n\n".join(reasons)
        # Droid gives the newer permission field precedence over legacy block.
        if event == "PreToolUse":
            specific.update(
                permissionDecision="deny", permissionDecisionReason=output["reason"]
            )
    if contexts:
        if event in {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse"}:
            specific["additionalContext"] = "\n\n---\n\n".join(contexts)
        else:
            messages.extend(contexts)
    if specific:
        output["hookSpecificOutput"] = {"hookEventName": event, **specific}
    if messages:
        output["systemMessage"] = "\n\n".join(messages)
    return output


def run(event: str, raw: dict, repo: Path) -> dict:
    sys.path.insert(0, str(repo / "lib"))
    import hook_runner

    session = host_session(raw)
    cwd = Path(text(raw.get("cwd")) or os.getcwd())
    if not session or not cwd.is_absolute() or not cwd.is_dir():
        return {}
    updates = identity_updates(repo, session)
    env = hook_runner.session_env(repo, dict(os.environ, **updates), None, "droid")
    # This adapter owns the export file. The canonical SessionStart must not
    # append a second set or report an unwritable host file on stderr.
    for name in ("FACTORY_ENV_FILE", "CLAUDE_ENV_FILE"):
        env.pop(name, None)
    payload = dict(
        raw,
        session_id=updates["AGENT_DO_COORD_SESSION"],
        cwd=str(cwd),
        hook_event_name=event,
    )

    if event == "SessionStart":
        persist_environment(updates)
        hooks = (hook_runner.SESSION_START_HOOK,)
    elif event == "SessionEnd":
        hooks = (hook_runner.SESSION_END_HOOK,)
    elif event == "UserPromptSubmit":
        if not text(raw.get("prompt")):
            return {}
        hooks = tuple(
            row
            for row in hook_runner.PROMPT_HOOKS
            if row[0]
            in {
                "agent-do-prompt-router.py",
                "agent-do-prose-lint.py",
                "agent-do-touch-ledger.py",
            }
        )
    elif event in {"PreToolUse", "PostToolUse"}:
        tool = text(raw.get("tool_name"))
        tool = {"Execute": "Bash", "Create": "Write", "ApplyPatch": "apply_patch"}.get(
            tool, tool
        )
        if not isinstance(raw.get("tool_input"), dict):
            return {}
        payload["tool_name"] = tool
        if tool == "Bash" and not text(raw["tool_input"].get("command")):
            return {}
        if event == "PreToolUse":
            hooks = tuple(
                row
                for row in hook_runner.COMMAND_HOOKS
                if (
                    row[0] == "agent-do-touch-ledger.py"
                    or (
                        tool
                        in {"Bash", "Agent", "Task", "task", "Subagent", "subagent"}
                        and row[0] == "agent-do-pretooluse-check.py"
                    )
                )
            )
        elif tool == "Bash":
            hooks = hook_runner.SHELL_POST_HOOKS
        elif tool in {"Write", "Edit", "MultiEdit", "apply_patch"}:
            hooks = hook_runner.EDIT_HOOKS
        else:
            return {}
    elif event == "Stop":
        hooks = tuple(
            row
            for row in hook_runner.STOP_HOOKS
            if row[0] != "agent-do-coord-doorbell.py"
        )
    else:
        return {}

    answers = []
    for name, seconds in hooks:
        answer = hook_runner.run_script(repo, name, seconds, payload, cwd, env)
        answers.append(answer)
        # A denied tool has no post event; do not leave a pending snapshot.
        reply = combine(event, answers)
        if event == "PreToolUse" and (
            reply.get("decision") == "block"
            or reply.get("continue") is False
            or reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"
        ):
            return reply
    return combine(event, answers)


def main(default_event: str) -> None:
    try:
        raw = json.load(sys.stdin)
        if not isinstance(raw, dict):
            return
        event = raw.get("hook_event_name", default_event)
        allowed = (
            {default_event, "SessionEnd"}
            if default_event == "SessionStart"
            else {default_event}
        )
        if not isinstance(event, str) or event not in allowed:
            return
        repo = resolve_repo()
        if repo is None:
            return
        answer = run(event, raw, repo)
    except (OSError, ValueError, ImportError):
        return
    if answer:
        print(json.dumps(answer))

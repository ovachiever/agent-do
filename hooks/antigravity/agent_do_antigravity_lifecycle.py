#!/usr/bin/env python3
"""Run agent-do session, prompt, tool and stop hooks for a bound conversation.

Identity comes from the adapter's verified runtime binding. Host presentation
and transport belong to the host; this module never writes terminal options.
Permission replies preserve the native policy and never auto-approve commands.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import hook_runner
from hook_runner import (
    COMMAND_HOOKS,
    EDIT_HOOKS,
    FACT_BUDGET_SECONDS,
    FILE_HOOKS,
    PROMPT_HOOKS,
    SESSION_START_HOOK,
    SHELL_POST_HOOKS,
    STOP_HOOK_PURPOSES,
    STOP_HOOKS,
    WAKE_BUDGET_SECONDS,
    Pane,
    context_of,
    run_script,
    uses_project_coord,
    wake_context,
)

RUNTIME = "antigravity"
EXECUTABLE = "agy"

# Antigravity tools and the Claude tool names agent-do's hooks know them by.
COMMAND_TOOL = "run_command"
EDIT_TOOLS = {"write_file": "Write", "edit_file": "Edit"}
SCHEDULE_TOOL = "schedule"

# How a turn ended, lowercased. `no_tool_call` is what agy 1.5.12 sent for
# every turn the model ended itself (five of five, 2026-11-18); `model_stop`
# is the hooks reference's name for the same. `user_canceled` is the value the
# bridge this replaces acted on; it has not been observed here.
OWN_STOP_REASONS = {"no_tool_call", "model_stop"}
CANCELED_REASON = "user_canceled"


def hook_budget_seconds(event: str) -> int:
    """The longest this module's scripts may take for one event, in the order it runs them."""
    table = {
        "SessionStart": (SESSION_START_HOOK,),
        "PreInvocation": (*PROMPT_HOOKS, ("coord wake context", WAKE_BUDGET_SECONDS)),
        "PreToolUse": COMMAND_HOOKS,
        # An edit and a command run different scripts; the handler waits for the longer of the two.
        "PostToolUse": max(
            EDIT_HOOKS, SHELL_POST_HOOKS, key=lambda hooks: sum(s for _n, s in hooks)
        ),
        "Stop": STOP_HOOKS,
    }
    return sum(seconds for _name, seconds in table.get(event, ()))


def pane_budget_seconds(event: str | None = None) -> int:
    """One bounded read to verify inherited terminal identity; no host writes."""
    return FACT_BUDGET_SECONDS


def inject(contexts: list[str]) -> dict:
    """Antigravity's shape for context a hook adds to the conversation."""
    kept = [context for context in contexts if context]
    if not kept:
        return {}
    return {
        "injectSteps": [{"systemMessage": {"systemMessage": "\n\n---\n\n".join(kept)}}]
    }


# --- a new prompt, once -----------------------------------------------------


def turn_stamp(home: Path, conversation: str) -> Path:
    name = hashlib.sha256(conversation.encode("utf-8")).hexdigest()
    return home / "antigravity" / "turns" / f"{name}.sha"


def is_new_prompt(
    home: Path, conversation: str, prompt: str, invocation: object
) -> bool:
    """PreInvocation fires before every model call of a turn; the prompt hooks run once per prompt.

    A turn's first invocation is number 0. The same prompt text seen again
    with any other number is the same turn continuing.
    """
    stamp = turn_stamp(home, conversation)
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    try:
        previous = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
        if previous.startswith("continue:") and (
            previous[9:] == digest or "Hygiene gate (agent-do hygiene)" in prompt
        ):
            stamp.write_text(digest, encoding="utf-8")
            return False
        if previous == digest and invocation != 0:
            return False
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(digest, encoding="utf-8")
        return True
    except OSError:
        return invocation in (0, None)


def forget_prompt(home: Path, conversation: str) -> None:
    """At the end of a turn: the same words sent again are a new prompt."""
    try:
        turn_stamp(home, conversation).unlink()
    except OSError:
        pass


# --- this runtime's view of the shared runner -------------------------------


def session_env(
    root: Path, cleared: dict[str, str], pane: Pane | None
) -> dict[str, str]:
    return hook_runner.session_env(root, cleared, pane, RUNTIME)


def verify_pane(env: dict[str, str], hook_pid: int) -> tuple[Pane | None, str]:
    return hook_runner.verify_pane(env, hook_pid, EXECUTABLE)


# --- the events -------------------------------------------------------------


def run(
    root: Path,
    event: str,
    payload: dict,
    conversation: str,
    cwd: Path,
    cleared: dict[str, str],
    pane: Pane | None,
    record: dict,
) -> dict | None:
    """Return native hook context for a verified conversation."""
    env = session_env(root, cleared, pane)
    home = Path(
        env.get("AGENT_DO_HOME")
        or (Path(env.get("HOME") or "~").expanduser() / ".agent-do")
    )
    base = {"session_id": conversation, "cwd": str(cwd)}
    tool = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = tool.get("name") if isinstance(tool.get("name"), str) else ""
    arguments = tool.get("args") if isinstance(tool.get("args"), dict) else {}

    if event == "SessionStart":
        name, seconds = SESSION_START_HOOK
        answer = run_script(
            root, name, seconds, dict(base, hook_event_name="SessionStart"), cwd, env
        )
        return inject([context_of(answer)]) or None

    if event == "PreInvocation":
        prompt = (
            payload.get("lastUserInput")
            if isinstance(payload.get("lastUserInput"), str)
            else ""
        )
        if not is_new_prompt(home, conversation, prompt, payload.get("invocationNum")):
            return None
        claude = dict(base, hook_event_name="UserPromptSubmit", prompt=prompt)
        contexts = [
            context_of(run_script(root, name, seconds, claude, cwd, env))
            for name, seconds in PROMPT_HOOKS
        ]
        if uses_project_coord(cwd):
            contexts.append(wake_context(root, cwd, env))
        return inject(contexts) or None

    if event == "PreToolUse":
        if tool_name in ("read_file", "edit_file", "write_file"):
            path = (
                arguments.get("Path")
                or arguments.get("path")
                or arguments.get("file_path")
                or ""
            )
            claude = dict(
                base,
                hook_event_name="PreToolUse",
                tool_name={
                    "read_file": "Read",
                    "edit_file": "Edit",
                    "write_file": "Write",
                }[tool_name],
                tool_input={"file_path": path},
            )
            contexts = [
                context_of(run_script(root, name, seconds, claude, cwd, env))
                for name, seconds in FILE_HOOKS
            ]
            reason = "\n\n".join(c for c in contexts if c)
            return {"decision": "allow", "reason": reason} if reason else None
        if tool_name == "invoke_subagent":
            claude = dict(
                base,
                hook_event_name="PreToolUse",
                tool_name="invoke_subagent",
                tool_input=arguments,
            )
            answer = run_script(
                root, "agent-do-pretooluse-check.py", 5, claude, cwd, env
            )
            specific = (
                answer.get("hookSpecificOutput")
                if isinstance(answer.get("hookSpecificOutput"), dict)
                else {}
            )
            if specific.get("permissionDecision") == "deny":
                refusal = specific.get("permissionDecisionReason")
                return {
                    "decision": "deny",
                    "reason": refusal
                    if isinstance(refusal, str) and refusal.strip()
                    else (context_of(answer) or "Blocked by an agent-do hook"),
                }
            return None
        if tool_name != COMMAND_TOOL:
            return None
        command = (
            arguments.get("CommandLine")
            if isinstance(arguments.get("CommandLine"), str)
            else ""
        )
        claude = dict(
            base,
            hook_event_name="PreToolUse",
            tool_name="Bash",
            tool_input={"command": command},
        )
        reasons: list[str] = []
        for name, seconds in COMMAND_HOOKS:
            answer = run_script(root, name, seconds, claude, cwd, env)
            specific = (
                answer.get("hookSpecificOutput")
                if isinstance(answer.get("hookSpecificOutput"), dict)
                else {}
            )
            if specific.get("permissionDecision") == "deny":
                refusal = specific.get("permissionDecisionReason")
                return {
                    "decision": "deny",
                    "reason": refusal
                    if isinstance(refusal, str) and refusal.strip()
                    else (context_of(answer) or "Blocked by an agent-do hook"),
                }
            reasons.append(context_of(answer))
        reasons = [reason for reason in reasons if reason]
        # The adapter's own reply, with the scripts' advice on it. A script's decision is
        # never passed on: only its refusal, above.
        return (
            {"decision": "allow", "reason": "\n\n".join(reasons)} if reasons else None
        )

    if event == "PostToolUse":
        if tool_name in EDIT_TOOLS:
            path = (
                arguments.get("Path") if isinstance(arguments.get("Path"), str) else ""
            )
            if path.strip():
                claude = dict(
                    base,
                    hook_event_name="PostToolUse",
                    tool_name=EDIT_TOOLS[tool_name],
                    tool_input={"file_path": path.strip()},
                )
                contexts = [
                    context_of(run_script(root, name, seconds, claude, cwd, env))
                    for name, seconds in EDIT_HOOKS
                ]
                return inject(contexts) or None
        if tool_name == COMMAND_TOOL:
            command = (
                arguments.get("CommandLine")
                if isinstance(arguments.get("CommandLine"), str)
                else ""
            )
            if command.strip():
                claude = dict(
                    base,
                    hook_event_name="PostToolUse",
                    tool_name="Bash",
                    tool_input={"command": command},
                )
                contexts = [
                    context_of(run_script(root, name, seconds, claude, cwd, env))
                    for name, seconds in SHELL_POST_HOOKS
                ]
                return inject(contexts) or None
        return None

    if event == "Stop":
        reason = (
            (
                payload.get("terminationReason")
                if isinstance(payload.get("terminationReason"), str)
                else ""
            )
            .strip()
            .lower()
        )
        failed = reason == "error" or (
            isinstance(payload.get("error"), str) and bool(payload["error"].strip())
        )
        canceled = reason == CANCELED_REASON
        # A turn the model ended on its own may be asked to go on by a waiting
        # coord drop. One that ran out of steps, failed or was canceled is never
        # pushed further. Hygiene owns its two-block progress limit even on a
        # continuation; the other hooks retain their single-continuation guard.
        if reason in OWN_STOP_REASONS and not failed:
            claude = dict(
                base,
                hook_event_name="Stop",
                stop_hook_active=bool(payload.get("continuationActive")),
            )
            receipts = []
            for (name, seconds), why_continue in zip(STOP_HOOKS, STOP_HOOK_PURPOSES):
                if payload.get("continuationActive") and why_continue != "hygiene-gate":
                    continue
                answer = run_script(root, name, seconds, claude, cwd, env)
                message = context_of(answer)
                if why_continue == "hygiene-gate" and answer.get("systemMessage"):
                    receipts.append(message)
                if answer.get("decision") == "block":
                    if why_continue == "hygiene-gate":
                        stamp = turn_stamp(home, conversation)
                        try:
                            previous = stamp.read_text(encoding="utf-8").removeprefix(
                                "continue:"
                            )
                            stamp.write_text("continue:" + previous, encoding="utf-8")
                        except OSError:
                            pass
                    return {
                        "decision": "continue",
                        "reason": message
                        or "agent-do has something for this session before it stops",
                    }
            forget_prompt(home, conversation)
            return inject(receipts) or None
        forget_prompt(home, conversation)
        return None

    return None

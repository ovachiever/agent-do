#!/usr/bin/env python3
"""The Amp side of agent-do's hooks: one event in, one JSON answer out.

`agent-do.ts`, the plugin Amp loads, calls this with the event as its
argument and a JSON payload on stdin. It runs agent-do's own hook scripts
(`hooks/claude/`, through `lib/hook_runner.py`) as the Amp session the
payload names, and answers with at most one of:

    {"context": "..."}    text for the model to read on its next step
    {"deny": "..."}       refuse this tool call, with the reason
    {"continue": "..."}   the turn ended and something is waiting: go on

`Contract` is the exception. It answers what the plugin needs to know about
this process: which inherited variables to take out of the shells Amp
runs, whether its terminal pane is its own, and how long each event may take.

Nothing here may cost the session anything: an unreadable payload, a missing
script or a script that overruns answers `{}`, and the exit code is always 0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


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


ROOT = resolve_repo()
if ROOT is None:
    print("{}")
    raise SystemExit(0)
sys.path.insert(0, str(ROOT / "lib"))

import hook_identity  # noqa: E402
import hook_runner  # noqa: E402

RUNTIME = "amp"
EXECUTABLE = "amp"
CONTRACT = "agent-do-amp/1"
PIN_NAMES = ("MANNA_SESSION_ID", "MANNA_SESSION_TOKEN")

# Amp tools and the names agent-do's hooks know them by.
COMMAND_TOOLS = {"Bash", "shell_command"}
PATCH_TOOL = "apply_patch"
FILE_TOOLS = {"Read": "Read", "edit_file": "Edit", "create_file": "Write"}
EDIT_TOOLS = {"edit_file", "create_file", PATCH_TOOL}
SUBAGENT_TOOLS = {"Task", "task", "Agent", "subagent"}

# The scripts each event runs, in order. What one may take is its registered
# timeout; `budgets()` adds them up for the plugin's own bound.
EVENT_HOOKS = {
    "SessionStart": (hook_runner.SESSION_START_HOOK,),
    "UserPromptSubmit": hook_runner.PROMPT_HOOKS,
    "PreToolUse": hook_runner.COMMAND_HOOKS,
    "PostToolUse": hook_runner.EDIT_HOOKS,
    "Stop": hook_runner.STOP_HOOKS,
}


def text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def budgets() -> dict[str, int]:
    """Milliseconds the plugin waits for each event before it goes on without an answer."""
    # Every event may verify the pane (the process table, then tmux) and record a pulse.
    shared = 2 * hook_runner.FACT_BUDGET_SECONDS + hook_runner.PULSE_HOOK[1]
    return {
        event: 1000
        * (
            shared
            + sum(seconds for _name, seconds in event_budget_hooks(event, hooks))
            + (hook_runner.WAKE_BUDGET_SECONDS if event == "UserPromptSubmit" else 0)
        )
        for event, hooks in EVENT_HOOKS.items()
    }


def event_budget_hooks(event: str, hooks: tuple) -> tuple:
    """The scripts one event may wait on: an edit and a command run different PostToolUse scripts."""
    if event == "PostToolUse":
        return max(
            hooks,
            hook_runner.SHELL_POST_HOOKS,
            key=lambda rows: sum(s for _n, s in rows),
        )
    return hooks


def clear_list() -> list[str]:
    contract = json.loads(
        (ROOT / "lib/launch-identity.json").read_text(encoding="utf-8")
    )
    return [row["name"] for row in contract["clear"]]


def own_pane() -> hook_runner.Pane | None:
    return hook_runner.verify_pane(dict(os.environ), os.getpid(), EXECUTABLE)[0]


def describe() -> dict:
    """What the plugin applies to every shell Amp runs."""
    pane = own_pane()
    return {
        "contract": CONTRACT,
        "clear": clear_list(),
        "pin": {
            "names": list(PIN_NAMES),
            "token_min_bytes": hook_identity.MANNA_TOKEN_MIN_BYTES,
        },
        "pane": {"TMUX": pane.tmux, "TMUX_PANE": pane.pane_id}
        if pane is not None
        else None,
        "budgets_ms": budgets(),
    }


def child_env(session: str) -> dict[str, str]:
    """The session's own identity and nothing a launcher left behind.

    A complete explicit Manna pin stays: the session's shells keep it too, and
    its hooks must not speak for anyone else.
    """
    cleared = set(clear_list())
    if hook_identity.complete_pin(dict(os.environ)):
        cleared -= set(PIN_NAMES)
    env = {name: value for name, value in os.environ.items() if name not in cleared}
    env["AMP_THREAD_ID"] = session
    env["AGENT_DO_COORD_SESSION"] = (
        env["MANNA_SESSION_ID"].strip() if hook_identity.complete_pin(env) else session
    )
    env["AGENT_DO_COORD_RUNTIME"] = RUNTIME
    env["MANNA_OPERATOR"] = "0"
    return hook_runner.session_env(ROOT, env, own_pane(), RUNTIME)


def pulse(payload: dict, cwd: Path, env: dict[str, str]) -> None:
    """Telemetry. The script detaches its own write and prints nothing, so its output is not waited on."""
    name, seconds = hook_runner.PULSE_HOOK
    try:
        subprocess.run(
            ["bash", str(ROOT / "hooks" / "claude" / name)],
            input=json.dumps(payload),
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(cwd),
            env=env,
            timeout=seconds,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass


def tool_call(tool: str, arguments: dict, cwd: Path) -> tuple[str, dict]:
    """An Amp tool call as agent-do's hooks read one, or the tool's own name and no input."""
    if tool in COMMAND_TOOLS:
        return "Bash", {"command": text(arguments.get("command", arguments.get("cmd")))}
    if tool in FILE_TOOLS and text(arguments.get("path")):
        return FILE_TOOLS[tool], {
            "file_path": str(cwd / os.path.expanduser(text(arguments["path"])))
        }
    if tool == PATCH_TOOL:
        return "apply_patch", {
            "patch": text(arguments.get("patch", arguments.get("input")))
        }
    if tool in SUBAGENT_TOOLS:
        return tool, dict(arguments)
    return tool, {}


def handle(event: str, payload: dict) -> dict:
    if event == "Contract":
        return describe()
    session = text(payload.get("sessionID"))
    cwd = Path(text(payload.get("cwd")) or "/nonexistent")
    arguments = payload.get("input") if isinstance(payload.get("input"), dict) else {}
    if payload.get("tool") in COMMAND_TOOLS:
        directory = text(arguments.get("workdir", arguments.get("cwd")))
        if directory:
            cwd = cwd / os.path.expanduser(directory)
    if (
        event not in EVENT_HOOKS
        or not session.startswith("T-")
        or not cwd.is_absolute()
        or not cwd.is_dir()
    ):
        return {}

    env = child_env(session)
    base: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "hook_event_name": event,
    }
    if text(payload.get("model")):
        base["model"] = text(payload["model"])
    hooks = EVENT_HOOKS[event]

    if event == "UserPromptSubmit":
        base["prompt"] = (
            payload["prompt"] if isinstance(payload.get("prompt"), str) else ""
        )
    elif event in ("PreToolUse", "PostToolUse"):
        tool = text(payload.get("tool"))
        base["tool_name"], base["tool_input"] = tool_call(tool, arguments, cwd)
        if event == "PreToolUse":
            hooks = (
                hooks
                if tool in COMMAND_TOOLS
                else (("agent-do-pretooluse-check.py", 5),)
                if tool in SUBAGENT_TOOLS
                else hook_runner.FILE_HOOKS
                if tool in FILE_TOOLS
                else (("agent-do-touch-ledger.py", 5),)
                if tool == PATCH_TOOL
                else ()
            )
        elif tool in COMMAND_TOOLS:
            # The prose ledger records documents a finished command wrote.
            hooks = (
                hook_runner.SHELL_POST_HOOKS
                if text(arguments.get("command", arguments.get("cmd")))
                else ()
            )
        elif tool not in EDIT_TOOLS:
            hooks = ()
    elif event == "Stop":
        base["stop_hook_active"] = payload.get("stopHookActive") is True
        if payload.get("outcome") != "succeeded":
            # A turn that failed or was interrupted is recorded and never pushed on.
            hooks = ()
            if payload.get("outcome") == "failed":
                base["hook_event_name"] = "StopFailure"

    # Not at the end: the pulse detaches its write, and one landing after
    # `coord stop` would put back the presence that had just been retired.
    if event != "SessionStart":
        pulse(base, cwd, env)

    contexts: list[str] = []
    for name, seconds in hooks:
        if (
            event == "Stop"
            and base.get("stop_hook_active")
            and name != "agent-do-hygiene-stop-gate.py"
        ):
            continue
        answer = hook_runner.run_script(ROOT, name, seconds, base, cwd, env)
        message = hook_runner.context_of(answer)
        if event == "PreToolUse":
            specific = answer.get("hookSpecificOutput")
            if (
                isinstance(specific, dict)
                and specific.get("permissionDecision") == "deny"
            ):
                return {
                    "deny": text(specific.get("permissionDecisionReason"))
                    or message
                    or "Blocked by an agent-do hook"
                }
        # Only an explicit block continues a turn; a receipt alone never loops it.
        if event == "Stop" and answer.get("decision") == "block":
            reply = {
                "continue": message
                or "agent-do has something for this session before it stops"
            }
            if name == "agent-do-hygiene-stop-gate.py":
                reply["hygieneContinuation"] = True
            return reply
        contexts.append(message)
    if event == "UserPromptSubmit" and hook_runner.uses_project_coord(cwd):
        contexts.append(hook_runner.wake_context(ROOT, cwd, env))
    joined = "\n\n---\n\n".join(context for context in contexts if context)
    return {"context": joined} if joined else {}


def main() -> int:
    answer: dict = {}
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if len(sys.argv) > 1 and isinstance(payload, dict):
            answer = handle(sys.argv[1], payload)
    except Exception:  # the session must never pay for this hook
        answer = {}
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())

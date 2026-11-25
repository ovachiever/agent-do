#!/usr/bin/env python3
"""agent-do hook adapter for the Antigravity CLI (`agy`).

One command serves every event agent-do registers (SessionStart,
PreInvocation, PreToolUse for `run_command`, PostToolUse, Stop). The event
name is the first argument; the payload
is the JSON `agy` writes on stdin (https://antigravity.google/docs/hooks/).

What it does, in order:

1. Binds the conversation. The payload's `conversationId` goes unchanged to
   `manna identity --bind-hook antigravity`, which records it against the
   `agy` process above this hook. From then on every `agent-do manna` and
   `agent-do coord` call made under that process is that conversation, by
   ancestry, and reads no identity from the environment. Every event binds
   (an unchanged bind writes nothing): `agy` fires SessionStart for a new
   conversation only, so a resumed one is first seen at PreInvocation.

   Manna accepts the bind because this hook runs where `agy` runs its hooks:
   in the `agy` process's own session. A command the agent runs is started
   in a session of its own and is refused, so running this script as a tool
   binds nothing. Manna also requires the process above to be the signed
   Antigravity CLI holding that conversation's presence lock. One process
   binds one conversation, the first its hooks name. When this hook is run
   for any other conversation in the same process, Manna records the
   conflict and gives nobody an identity beneath that process for as long
   as it runs. That is what a subagent's first event does: a subagent runs
   inside its parent's `agy` process, its commands cannot be told from the
   parent's there, and so from that event on neither is identified until
   the parent conversation is resumed in a process of its own. Any other
   conversation the process's hooks come to name does the same. Delivering
   that event to Manna is this hook's part in it, and it is why the hook is
   registered for every event that comes before a command. A conversation
   still bound to another running process is not taken a second time.
2. Registers coord presence the first time a process is bound to a
   conversation (and on every SessionStart), in projects that already use
   coord.
3. Forwards the event to coord's pulse telemetry in the shape the Claude and
   Codex hooks already send.

4. Hands the event to the lifecycle module beside this file
   (`agent_do_antigravity_lifecycle.py`), which runs agent-do's own session,
   prompt, tool and stop hooks for the conversation and publishes Holy's pane
   state to a pane verified to be the session's (mn-b62013).

Steps 2 to 4 happen only after a successful bind. `~/.gemini/config/hooks.json`
is shared with the Antigravity app and IDE, where no `agy` process is above
the hook: there the bind is refused and this hook does nothing at all.

Its PreToolUse reply is `allow`, or `deny` when agent-do's own command check
refuses, and never `auto_approve`. In the 2026-11-23 headless comparison on
CLI 1.5.15, the installed bridge's `allow` left `request-review` in force:
the command was refused, while adding a fixture hook's `auto_approve` ran it.
That measured `run_command` case does not establish interactive handling
(mn-bd79e4) or other tools, policies or builds (README.md, Permissions).
It never fails the session: any error ends in the neutral reply for the
event and exit 0. If the lifecycle module cannot load, steps 1 to 3 are
unaffected, and `AGENT_DO_ANTIGRAVITY_LIFECYCLE=off` asks for exactly that:
identity only. Antigravity has no
session-end event, so a session is retired by its `agy` process ending, which
coord verifies from the anchor it recorded.

Observed with agy 1.5.9 (2026-11-16): hooks are direct children of the `agy`
process and run outside its terminal sandbox, in the directory that holds the
hooks file; `cwd` in the payload is the workspace.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUNTIME = "antigravity"
CONVERSATION_FIELD = "conversationId"

# Every event binds: the bind is what says this hook runs under `agy` at all,
# and it is a no-op when the process is already bound to the conversation.
BIND_EVENTS = {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"}

# agy event -> the event name coord's pulse reducer knows. SessionStart moves
# no pulse state (the reducer ignores it) but still renews presence and
# carries the model; PostInvocation carries nothing.
PULSE_EVENTS = {
    "SessionStart": "SessionStart",
    "PreInvocation": "PreInvocation",
    "PreToolUse": "PreToolUse",
    "PostToolUse": "PostToolUse",
    "Stop": "Stop",
}

# One Manna or coord read gets the bound coord gives a Manna read inside a
# hook (tools/agent-coord, MANNA_READ_BUDGET_SECONDS), honoring its override.
CALL_BUDGET_SECONDS = float(os.environ.get("AGENT_DO_COORD_MANNA_BUDGET_SECONDS", "2"))


def identity_budget_seconds() -> float:
    """The longest this adapter's own calls may take for one event: the bind, a touch, a pulse (see each)."""
    bind_calls, touch_calls, pulse_calls = 1, 2, 1
    return CALL_BUDGET_SECONDS * (bind_calls + touch_calls + pulse_calls)


def repo_root() -> Path:
    env_root = os.environ.get("AGENT_DO_REPO")
    if env_root and Path(env_root).expanduser().is_dir():
        return Path(env_root).expanduser()
    return Path(__file__).resolve().parents[2]


def reply_for(event: str) -> dict:
    """The reply that changes nothing: tools proceed, the turn ends when it would have."""
    if event in {"PreToolUse", "Stop"}:
        # PreToolUse: `allow` says this hook has no objection. Whether that
        # defers to the next hook and the default policy (the public hooks
        # reference) or approves the call (the documentation bundled with
        # the CLI) has not been observed; see README.md, Permissions.
        # Stop: any value but "continue" lets the agent stop.
        return {"decision": "allow"}
    return {}


def clear_list(root: Path) -> list[str]:
    """Variables a launcher clears (lib/launch-identity.json): the same ones
    this hook withholds from the calls it backgrounds."""
    try:
        contract = json.loads((root / "lib" / "launch-identity.json").read_text(encoding="utf-8"))
        return [str(entry["name"]) for entry in contract["clear"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def trace(record: dict) -> None:
    """Append one line of what happened, when the operator asked for it. Shape only: never the prompt or a tool's arguments."""
    target = os.environ.get("AGENT_DO_ANTIGRAVITY_HOOK_LOG")
    if not target:
        return
    try:
        record["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
    except OSError:
        pass


def bind(root: Path, raw: str) -> dict:
    """Hand the payload to Manna. Returns its JSON answer, or the refusal as `{"error": ...}`."""
    manna = root / "tools" / "agent-manna" / "agent-manna"
    if not manna.is_file():
        return {"error": f"manna is not installed at {manna}"}
    try:
        done = subprocess.run(
            [str(manna), "identity", "--bind-hook", RUNTIME, "--json"],
            input=raw,
            text=True,
            capture_output=True,
            timeout=CALL_BUDGET_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"manna identity --bind-hook did not answer within {CALL_BUDGET_SECONDS:g}s"}
    except OSError as exc:
        return {"error": f"manna identity --bind-hook could not start: {exc}"}
    try:
        answer = json.loads(done.stdout) if done.stdout.strip() else {}
    except ValueError:
        answer = {}
    if isinstance(answer, dict) and answer.get("success"):
        return answer
    message = answer.get("error") if isinstance(answer, dict) else None
    refusal = {"error": message or done.stdout.strip() or done.stderr.strip() or f"manna exited {done.returncode}"}
    resolution = answer.get("resolution") if isinstance(answer, dict) else None
    if isinstance(resolution, dict) and isinstance(resolution.get("state"), str):
        # Which refusal it was: `conflict` (a second conversation on this
        # process, a subagent's included), `not-a-hook` (run as a command),
        # `unavailable`, `payload`.
        refusal["state"] = resolution["state"]
    return refusal


def project_dir(payload: dict) -> Path | None:
    """The directory the agent works in: `cwd`, else the first workspace."""
    candidates = [payload.get("cwd")]
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        candidates.extend(workspaces)
    for candidate in candidates:
        if isinstance(candidate, str) and candidate and Path(candidate).is_dir():
            return Path(candidate)
    return None


def uses_coord(cwd: Path) -> bool:
    """Only projects that already run coord get presence and pulse rows; this hook never creates a board."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            cwd=str(cwd),
            text=True,
            capture_output=True,
            timeout=CALL_BUDGET_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    git_dir = done.stdout.strip()
    if done.returncode != 0 or not git_dir:
        return False
    path = Path(git_dir)
    if not path.is_absolute():
        path = cwd / path
    return (path / "agent-do" / "coord").is_dir()


def child_env(root: Path, pane: object = None) -> dict[str, str]:
    """This hook's environment without any session's identity in it.

    The foreground call resolves the conversation by ancestry and needs none
    of these. The backgrounded pulse call outlives this hook, loses that
    ancestry, and must then find nothing to mistake for the session; the
    runtime label is the one thing it is told, because it can no longer see
    the agy process to work it out.

    A tmux pane is a claim like any other. `TMUX` and `TMUX_PANE` are passed
    on only for a pane the lifecycle module verified to be this session's
    (mn-b62013): an `agy` started from an agent's pane inherits that agent's
    pane id, and coord would record it as this session's.
    """
    cleared = set(clear_list(root)) | {"TMUX", "TMUX_PANE"}
    env = {key: value for key, value in os.environ.items() if key not in cleared}
    env["AGENT_DO_COORD_RUNTIME"] = RUNTIME
    env["MANNA_OPERATOR"] = "0"
    if pane is not None:
        env["TMUX"] = pane.tmux
        env["TMUX_PANE"] = pane.pane_id
    return env


# AGENT_DO_ANTIGRAVITY_LIFECYCLE=off keeps this hook to the identity it gives a
# session: the bind, coord presence and the pulse. No script is run, no context
# injected and no pane written.
LIFECYCLE_SWITCH = "AGENT_DO_ANTIGRAVITY_LIFECYCLE"


def lifecycle_is_off() -> bool:
    return os.environ.get(LIFECYCLE_SWITCH, "").strip().lower() in {"off", "0", "no", "false"}


def lifecycle():
    """The module beside this file that runs a bound session's other hooks, or None when it cannot load."""
    path = Path(__file__).resolve().parent / "agent_do_antigravity_lifecycle.py"
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("agent_do_antigravity_lifecycle", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        # Dataclass-free and import-light on purpose: this runs in every hook.
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:  # identity never depends on the rest of the hook
        return None


def touch(root: Path, cwd: Path, env: dict[str, str]) -> str | None:
    """Register presence and bind the Manna proof on the coord record. Returns an error, or None."""
    coord = root / "tools" / "agent-coord"
    if not coord.is_file():
        return f"coord is not installed at {coord}"
    try:
        done = subprocess.run(
            [str(coord), "touch", "--json"],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=CALL_BUDGET_SECONDS * 2,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "coord touch did not finish in time"
    except OSError as exc:
        return f"coord touch could not start: {exc}"
    return None if done.returncode == 0 else (done.stderr.strip() or f"coord touch exited {done.returncode}")


def stopped_on_error(payload: dict) -> bool:
    """A turn that ended on a system error: `error` carries the message (empty
    on a normal stop), and the documented reason for one is "error"."""
    message = payload.get("error")
    reason = payload.get("terminationReason")
    return (isinstance(message, str) and bool(message.strip())) or (isinstance(reason, str) and reason.strip().lower() == "error")


def pulse(root: Path, event: str, conversation: str, cwd: Path, payload: dict, env: dict[str, str]) -> None:
    """Forward the event to the pulse hook Claude and Codex already use.

    That script checks the project for a coord store, bounds the write, and
    backgrounds it, so this call returns at once.
    """
    name = PULSE_EVENTS.get(event)
    script = root / "hooks" / "claude" / "agent-do-pulse-record.sh"
    if name is None or not script.is_file():
        return
    if event == "Stop" and stopped_on_error(payload):
        name = "StopFailure"
    forwarded: dict[str, object] = {"hook_event_name": name, "session_id": conversation, "cwd": str(cwd)}
    if isinstance(payload.get("modelName"), str) and payload["modelName"].strip():
        # The payload is the one place the model is read from; a label in the
        # environment could be a launcher's.
        forwarded["model"] = payload["modelName"].strip()
    tool = payload.get("toolCall")
    if isinstance(tool, dict) and isinstance(tool.get("name"), str):
        forwarded["tool_name"] = tool["name"]
    if event == "PreInvocation" and isinstance(payload.get("lastUserInput"), str):
        forwarded["prompt"] = payload["lastUserInput"]
    try:
        subprocess.run(
            ["bash", str(script)],
            input=json.dumps(forwarded),
            text=True,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=CALL_BUDGET_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    raw = ""
    reply: dict | None = None
    record: dict[str, object] = {"event": event}
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        if not event and isinstance(payload.get("hookEventName"), str):
            event = payload["hookEventName"]
            record["event"] = event
        conversation = payload.get(CONVERSATION_FIELD)
        if not isinstance(conversation, str) or not conversation.strip():
            record["skipped"] = f"no {CONVERSATION_FIELD} in the payload"
        else:
            conversation = conversation.strip()
            record["conversation"] = conversation
            root = repo_root()
            changed = False
            if event in BIND_EVENTS:
                answer = bind(root, raw)
                if "error" in answer:
                    record["bind_error"] = answer["error"]
                    if "state" in answer:
                        record["bind_state"] = answer["state"]
                else:
                    changed = bool(answer.get("changed"))
                    record["bound"] = True
                    record["changed"] = changed
                    record["session"] = answer.get("session")
            cwd = project_dir(payload)
            # Presence, pulse and everything else only for a conversation
            # bound to an agy process: without that this is not the CLI (or
            # Manna is absent, or the process hosts a second conversation),
            # and a row, a pane option or a context block written anyway
            # would speak for a session nobody can verify.
            if record.get("bound"):
                life = None if lifecycle_is_off() else lifecycle()
                pane = None
                if life is None:
                    record["lifecycle"] = "off" if lifecycle_is_off() else "unavailable"
                else:
                    pane, why = life.verify_pane(dict(os.environ), os.getpid())
                    record["pane"] = pane.pane_id if pane is not None else None
                    record["pane_check"] = why
                env = child_env(root, pane)
                if cwd is not None and uses_coord(cwd):
                    if changed or event == "SessionStart":
                        problem = touch(root, cwd, env)
                        record["touched"] = problem is None
                        if problem:
                            record["touch_error"] = problem
                    pulse(root, event, conversation, cwd, payload, env)
                    record["coord"] = True
                if life is not None:
                    reply = life.run(root, event, payload, conversation, cwd if cwd is not None else Path.cwd(), env, pane, record)
            elif record.get("bind_state") in {"conflict", "not-genuine"}:
                # Holy's pane indicator is not an agent-do identity: keep Manna,
                # coord and agent-do's own hooks strictly bound-only while
                # letting a verified pane show its root conversation's state
                # across subagent conflicts and in-place CLI upgrades (mn-b718c3).
                if lifecycle_is_off():
                    record["lifecycle"] = "off"
                else:
                    life = lifecycle()
                    if life is None:
                        record["lifecycle"] = "unavailable"
                    elif life.PANE_WRITES.get(event):
                        pane, why = life.verify_pane(dict(os.environ), os.getpid())
                        record["pane"] = pane.pane_id if pane is not None else None
                        record["pane_check"] = why
                        if pane is not None:
                            life.run_holy_fallback(event, payload, conversation, dict(os.environ), pane, str(record["bind_state"]), record)
    except Exception as exc:  # the session must never pay for this hook
        record["error"] = f"{type(exc).__name__}: {exc}"
        reply = None
    trace(record)
    print(json.dumps(reply if isinstance(reply, dict) and reply else reply_for(event)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

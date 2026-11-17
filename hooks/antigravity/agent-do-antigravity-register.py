#!/usr/bin/env python3
"""Register, inspect or remove the agent-do hook in Antigravity's hooks.json.

    agent-do-antigravity-register.py print  --command <installed hook>
    agent-do-antigravity-register.py apply  --command <installed hook> [--hooks-json <path>]
    agent-do-antigravity-register.py remove [--hooks-json <path>]
    agent-do-antigravity-register.py status --command <installed hook> [--hooks-json <path>]
    agent-do-antigravity-register.py trust        --agent-do-home <dir> [--app-data-dir <dir>]
    agent-do-antigravity-register.py trust-status --agent-do-home <dir>

Antigravity reads hook definitions for its CLI from `~/.gemini/config/hooks.json`
(https://antigravity.google/docs/hooks/), a JSON object mapping a hook name to
its events. agent-do owns exactly one name in that object, `agent-do`. Every
other name is the user's: apply and remove never read into it, reorder it, or
drop it.

apply and remove write only when something changes, back the file up first,
and refuse a file that is not a JSON object rather than replace it. `install.sh`
calls this after asking; it prints one machine-readable line per fact, in the
vocabulary the installer already uses for Claude's settings.json.

`trust` writes into agent-do's own home, never Antigravity's: the one fact
Manna needs before a hook may bind a conversation, which is where the
Antigravity CLI keeps its state (`$AGENT_DO_HOME/manna/host-runtimes.json`,
beside the session identity key). A bind is taken only from a process that
runs the signed Antigravity CLI and holds that directory's presence lock for
the conversation; `trust-status` says whether the installed `agy` is that
signed code and what the record holds. `remove --agent-do-home` drops the
entry again.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOOK_NAME = "agent-do"
DEFAULT_HOOKS_JSON = "~/.gemini/config/hooks.json"

RUNTIME = "antigravity"
# Where the Antigravity CLI keeps its state (https://antigravity.google/docs/hooks/,
# transcriptPath: "~/.gemini/antigravity-cli for Antigravity CLI").
DEFAULT_APP_DATA = "~/.gemini/antigravity-cli"
# The published launch contract carries the code requirement as data; the
# Manna binary carries the same value as its default.
CONTRACT = Path(__file__).resolve().parents[2] / "lib" / "launch-identity.json"

# Events agent-do registers, in the two shapes the hooks schema defines: a
# list of handlers for session and invocation events, and matcher groups for
# tool events. PreToolUse is scoped to `run_command`, the one tool that starts
# the shells agent-do commands run in, so no other tool call pays for the hook.
# No timeout is set: each handler takes Antigravity's documented default.
PLAIN_EVENTS = ("SessionStart", "PreInvocation", "Stop")
TOOL_EVENTS = {"PreToolUse": "run_command"}


def handler(command: str, event: str) -> dict:
    return {"type": "command", "command": f"{shlex.quote(command)} {event}"}


def definition(command: str) -> dict:
    entry: dict = {}
    for event in PLAIN_EVENTS:
        entry[event] = [handler(command, event)]
    for event, matcher in TOOL_EVENTS.items():
        entry[event] = [{"matcher": matcher, "hooks": [handler(command, event)]}]
    return entry


def fail(message: str):
    sys.stderr.write(message + "\n")
    raise SystemExit(3)


def events_of(entry: object) -> object:
    """An entry without the user's on/off switch, for comparing what it runs."""
    if isinstance(entry, dict):
        return {name: value for name, value in entry.items() if name != "enabled"}
    return entry


def load(target: Path) -> dict | None:
    """The file's object, None when it does not exist. Anything else refuses."""
    if not target.exists():
        return None
    if not target.is_file():
        fail(f"{target} is not a regular file; refusing to write")
    try:
        # utf-8-sig: Antigravity accepts a hooks.json saved with a byte order mark.
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        fail(f"{target} is not valid JSON ({exc}); refusing to write")
    if not isinstance(data, dict):
        fail(f"{target} is not a JSON object; refusing to write")
    return data


def write(target: Path, data: dict) -> None:
    if target.is_file():
        stamp = int(time.time())
        backup = target.with_name(f"{target.name}.bak.{stamp}")
        collision = 1
        while backup.exists():
            backup = target.with_name(f"{target.name}.bak.{stamp}-{collision}")
            collision += 1
        shutil.copy2(str(target), str(backup))
        print(f"BACKUP|{backup}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))
    print(f"WROTE|{target}")


def find_agy() -> str | None:
    """Where the Antigravity CLI is, without running it."""
    found = shutil.which("agy")
    if found:
        return found
    documented = Path("~/.local/bin/agy").expanduser()
    return str(documented) if documented.is_file() and os.access(documented, os.X_OK) else None


def trust_record(home: str) -> Path:
    return Path(home).expanduser() / "manna" / "host-runtimes.json"


def code_requirement() -> str | None:
    try:
        return json.loads(CONTRACT.read_text(encoding="utf-8"))["runtimes"][RUNTIME]["code_requirement"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_private(target: Path, data: dict) -> None:
    """agent-do's own store: owner-only, replaced in one step."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(str(tmp), 0o600)
    os.replace(str(tmp), str(target))


def trust(home: str, app_data_dir: str | None) -> int:
    """Record where the Antigravity CLI keeps its state. Nothing else in the record is touched."""
    app = Path(app_data_dir or DEFAULT_APP_DATA).expanduser()
    if not app.is_dir():
        print(f"NOSTATE|{app} does not exist; nothing was recorded. Run this again once the Antigravity CLI has been started")
        return 0
    # The kernel reports open files by their resolved paths, and Manna compares against this.
    resolved = str(app.resolve())
    target = trust_record(home)
    data = load(target) or {}
    entry = data.get(RUNTIME)
    if entry is not None and not isinstance(entry, dict):
        fail(f"{target} carries an {RUNTIME} entry that is not an object; refusing to write")
    if isinstance(entry, dict) and entry.get("app_data_dir") == resolved:
        print(f"NOCHANGE|{target} already records {resolved}")
        return 0
    merged = dict(data)
    merged[RUNTIME] = {**(entry or {}), "app_data_dir": resolved}
    write_private(target, merged)
    print(f"TRUSTED|{target} records {resolved}")
    return 0


def untrust(home: str) -> None:
    target = trust_record(home)
    data = load(target)
    if data is None or RUNTIME not in data:
        return
    remaining = {name: value for name, value in data.items() if name != RUNTIME}
    if remaining:
        write_private(target, remaining)
    else:
        target.unlink()
    print(f"UNTRUSTED|{target}")


def trust_status(home: str) -> int:
    """Whether the installed agy is the code a bind requires, and what the record holds. Runs codesign, never agy."""
    agy = find_agy()
    requirement = code_requirement()
    if agy is None:
        print("NOAGY|agy is not on PATH or at ~/.local/bin/agy")
    elif sys.platform != "darwin":
        print("NOCODESIGN|a bind checks the code an agy process runs against its signature, which only macOS offers; elsewhere no Antigravity session is identified")
    elif requirement is None:
        print(f"NOCODESIGN|{CONTRACT} names no code requirement")
    else:
        try:
            checked = subprocess.run(
                ["/usr/bin/codesign", "--verify", f"-R={requirement}", str(Path(agy).resolve())],
                text=True, capture_output=True, check=False,
            )
            detail = checked.stderr.strip().replace("\n", "; ")
            print(f"SIGNED|{agy} is the signed Antigravity CLI" if checked.returncode == 0 else f"UNSIGNED|{agy} is not the signed Antigravity CLI ({detail})")
        except OSError as exc:
            print(f"NOCODESIGN|codesign could not run: {exc}")
    target = trust_record(home)
    try:
        data = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
    except (OSError, ValueError) as exc:
        print(f"BADTRUST|{target}: {exc}")
        return 0
    entry = data.get(RUNTIME) if isinstance(data, dict) else None
    recorded = entry.get("app_data_dir") if isinstance(entry, dict) else None
    if not recorded:
        print(f"NOTRUST|{target} does not say where the Antigravity CLI keeps its state")
    elif not Path(recorded).is_dir():
        print(f"NOSTATE|{target} records {recorded}, which does not exist")
    else:
        print(f"TRUST|{target} records {recorded}")
    if isinstance(entry, dict) and entry.get("code_requirement"):
        print(f"OVERRIDE|{target} replaces the code requirement an agy process must satisfy")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("mode", choices=["print", "apply", "remove", "status", "trust", "trust-status"])
    parser.add_argument("--command", help="path of the installed agent-do Antigravity hook")
    parser.add_argument("--hooks-json", default=os.environ.get("AGENT_DO_ANTIGRAVITY_HOOKS_JSON") or DEFAULT_HOOKS_JSON)
    parser.add_argument("--agent-do-home", help="agent-do's own home, where the trust record lives")
    parser.add_argument("--app-data-dir", help=f"the Antigravity CLI's state directory (default {DEFAULT_APP_DATA})")
    args = parser.parse_args()
    target = Path(args.hooks_json).expanduser()

    if args.mode in ("trust", "trust-status"):
        if not args.agent_do_home:
            fail(f"{args.mode} needs --agent-do-home <dir>")
        return trust(args.agent_do_home, args.app_data_dir) if args.mode == "trust" else trust_status(args.agent_do_home)

    if args.mode != "remove" and not args.command:
        fail(f"{args.mode} needs --command <installed hook>")

    if args.mode == "print":
        print(json.dumps({HOOK_NAME: definition(args.command)}, indent=2))
        return 0

    if args.mode == "status":
        agy = find_agy()
        print(f"AGY|{agy}" if agy else "NOAGY|agy is not on PATH or at ~/.local/bin/agy")
        if not Path(args.command).is_file():
            print(f"NOHOOK|{args.command}")
        if not target.exists():
            print(f"UNREGISTERED|{target} does not exist")
            return 0
        try:
            data = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"INVALID|{target}: {exc}")
            return 0
        if not isinstance(data, dict):
            print(f"INVALID|{target}: not a JSON object")
        elif events_of(data.get(HOOK_NAME)) == definition(args.command):
            print(f"DISABLED|{target}" if data[HOOK_NAME].get("enabled") is False else f"REGISTERED|{target}")
        elif HOOK_NAME in data:
            print(f"STALE|{target} carries an {HOOK_NAME} entry that differs from this install")
        else:
            print(f"UNREGISTERED|{target} has no {HOOK_NAME} entry")
        return 0

    data = load(target)

    if args.mode == "apply":
        wanted = definition(args.command)
        current = (data or {}).get(HOOK_NAME)
        if isinstance(current, dict) and current.get("enabled") is False:
            # The user switched the hook off (the `enabled` field, or /hooks).
            # Keep that choice while bringing the events up to date.
            wanted = {"enabled": False, **wanted}
        if current == wanted:
            print(f"PRESENT|{HOOK_NAME}|{target}")
            print("NOCHANGE|already in the desired state")
            return 0
        merged = dict(data or {})
        merged[HOOK_NAME] = wanted
        print(f"{'UPDATED' if current is not None else 'ADDED'}|{HOOK_NAME}|{target}")
        write(target, merged)
        return 0

    # remove
    if args.agent_do_home:
        untrust(args.agent_do_home)
    if data is None or HOOK_NAME not in data:
        print("NOCHANGE|nothing to remove")
        return 0
    remaining = {name: value for name, value in data.items() if name != HOOK_NAME}
    print(f"REMOVED|{HOOK_NAME}|{target}")
    write(target, remaining)
    return 0


if __name__ == "__main__":
    sys.exit(main())

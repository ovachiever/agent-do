#!/usr/bin/env python3
"""Register, inspect or remove the agent-do hook in Antigravity's hooks.json.

    agent-do-antigravity-register.py print  --command <installed hook>
    agent-do-antigravity-register.py apply  --command <installed hook> [--hooks-json <path>]
    agent-do-antigravity-register.py remove [--hooks-json <path>]
    agent-do-antigravity-register.py status --command <installed hook> [--hooks-json <path>] [--project <dir>] [--json]
    agent-do-antigravity-register.py retire-legacy [--hooks-json <path>] [--entry <name>]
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

`status` also reads every other entry in the global file and, with
`--project`, in that project's `.agents/hooks.json`, and says which of them
would be a second voice for the same session: another registration of this
hook, or a hook whose command or script runs agent-do's own hooks, names a
session in its environment, or writes Holy's pane state. A session is not
called ready while one is enabled. Ready says only what was read: a hooks
file that cannot be inspected (unreadable, not JSON, not an object) makes the
session not ready and is named with the reason; the legacy bridge's
registration is a conflict even when its script is not there to read; and any
other entry whose behaviour could not be established (a missing script, a
program that is not a script) is named `UNVERIFIED`, neither called a second
voice nor called clear. `--json` prints the same facts as one object, the form
a readiness reader takes. It never runs `agy` or any hook.

`retire-legacy` is the one migration step: it switches off (`"enabled": false`)
an entry `status` reports as a conflict, by default the bridge named
`holy-and-agent-do`, and prints what that entry also did that agent-do does not
take over. It deletes nothing and touches no script; setting `enabled` back to
true undoes it. `apply` never retires anything.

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
# the shells agent-do commands run in, so no other tool call pays for the hook
# before it runs. PostToolUse takes every tool: a finished tool call is the
# activity Holy's pane state and coord's pulse are fed from, and an edit is
# what the touch ledger records.
PLAIN_EVENTS = ("SessionStart", "PreInvocation", "Stop")
TOOL_EVENTS = {"PreToolUse": "run_command", "PostToolUse": "*"}

# The bridge this bundle replaces, as it was installed on 2026-11-17: the
# entry's name and its script. `status` recognizes a conflict by what an
# entry's script does, and names this one when it is it.
LEGACY_ENTRY = "holy-and-agent-do"
LEGACY_SCRIPT = "gemini-hook-bridge.py"

LIFECYCLE = Path(__file__).resolve().parent / "agent_do_antigravity_lifecycle.py"
ADAPTER = Path(__file__).resolve().parent / "agent-do-antigravity-hook.py"


def handler_timeout(event: str) -> int | None:
    """Seconds a handler needs for one event: the adapter's own calls, the scripts it runs, the pane.

    Read from the two files that spend the time, so the registration cannot
    promise less than the hook may take. None when either cannot be read; the
    handler then takes Antigravity's default.
    """
    try:
        import importlib.util

        loaded = []
        for name, path in (("agent_do_antigravity_lifecycle", LIFECYCLE), ("agent_do_antigravity_hook", ADAPTER)):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            loaded.append(module)
        life, adapter = loaded
        return int(adapter.identity_budget_seconds() + life.hook_budget_seconds(event) + life.pane_budget_seconds(event))
    except Exception:
        return None


# https://antigravity.google/docs/hooks/, handler fields: "Timeout in seconds. Defaults to 30."
ANTIGRAVITY_DEFAULT_TIMEOUT_SECONDS = 30


def handler(command: str, event: str) -> dict:
    """One registered handler. A timeout is written only where the hook may need longer than Antigravity's default."""
    entry: dict = {"type": "command", "command": f"{shlex.quote(command)} {event}"}
    seconds = handler_timeout(event)
    if seconds is not None and seconds > ANTIGRAVITY_DEFAULT_TIMEOUT_SECONDS:
        entry["timeout"] = seconds
    return entry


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


def handler_commands(entry: object) -> list[tuple[str, str]]:
    """Every (event, command) an entry registers, in either schema shape."""
    found: list[tuple[str, str]] = []
    if not isinstance(entry, dict):
        return found
    for event, value in entry.items():
        if event == "enabled" or not isinstance(value, list):
            continue
        for item in value:
            if not isinstance(item, dict):
                continue
            nested = item.get("hooks")
            for one in (nested if isinstance(nested, list) else [item]):
                if isinstance(one, dict) and isinstance(one.get("command"), str):
                    found.append((event, one["command"]))
    return found


SCRIPT_SUFFIXES = (".py", ".sh")
# How a file that is run by name says it is a script and not a compiled program.
SCRIPT_OPENS = b"#!"


def command_sources(command: str, bases: list[Path]) -> tuple[list[str], list[str]]:
    """What can be read of a hook command without running it.

    The first list is the text of every script the command names: each word
    ending `.py` or `.sh`, and a program named by path that opens with `#!`. A
    relative name is looked for under each of `bases`. The second list is what
    that leaves unestablished, in words: a named script that is missing or
    cannot be read, or a command that names no script at all, where only the
    program it runs knows what it does. Nothing here interprets shell: the
    command's own text is searched by the caller, as written.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    bodies: list[str] = []
    unestablished: list[str] = []

    def places(word: str) -> list[Path]:
        path = Path(os.path.expanduser(word))
        return [path] if path.is_absolute() else [base / path for base in bases]

    named = [word for word in words if word.endswith(SCRIPT_SUFFIXES)]
    for word in named:
        found = [path for path in places(word) if path.is_file()]
        if not found:
            looked = [str(path) for path in places(word)]
            unestablished.append(f"its script {looked[0]} is not there" if looked == [word] else f"its script {word} is not at {' or '.join(looked)}")
        for path in found:
            try:
                bodies.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError as exc:
                unestablished.append(f"its script {path} could not be read ({exc})")
    if named:
        return bodies, unestablished

    # No script is named. An environment assignment is not the program.
    program = next((word for word in words if "=" not in word.split("/")[0]), "")
    if not program:
        return bodies, ["it runs no program this can name"]
    if "/" in program or program.startswith("~"):
        for path in places(program):
            try:
                with path.open("rb") as handle:
                    if handle.read(len(SCRIPT_OPENS)) != SCRIPT_OPENS:
                        continue
                bodies.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    if not bodies:
        unestablished.append(f"it runs {program}, which is not a script this can read; only the command's own text was inspected")
    return bodies, unestablished


# What makes another entry a second voice for the same session, read from its
# command and from the scripts that command names. Each is a thing only this
# bundle may do for an Antigravity conversation (docs/LAUNCH-IDENTITY.md).
CONFLICT_SIGNS = (
    ("names the session in its environment (CLAUDE_SESSION_ID)", ("CLAUDE_SESSION_ID",)),
    ("names the session to coord (AGENT_DO_COORD_SESSION)", ("AGENT_DO_COORD_SESSION",)),
    ("runs agent-do's own hooks", ("agent-do-session-start", "agent-do-prompt-router", "agent-do-pulse-record", "agent-do-coord-doorbell")),
    ("writes Holy's pane state", ("agent-state-hook.sh", "@holy_")),
)
# Personal hooks a legacy bridge ran that this bundle does not take over.
PERSONAL_HOOK = "/.claude/hooks/"


def read_hooks_file(target: Path) -> tuple[dict | None, str | None]:
    """One hooks file's object, or why it could not be inspected. Never both, never neither."""
    if not target.is_file():
        return None, "is not a regular file"
    try:
        # utf-8-sig: Antigravity accepts a hooks.json saved with a byte order mark.
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return None, f"could not be read ({exc})"
    except ValueError as exc:
        return None, f"is not valid JSON ({exc})"
    if not isinstance(data, dict):
        return None, "is not a JSON object"
    return data, None


def inspect_entries(target: Path, command: str | None, *, managed: bool = True) -> tuple[list[dict], str | None]:
    """Every entry of one hooks file but agent-do's own that is, or may be, a second voice for a session.

    The second value is why the file could not be inspected at all, and is
    None when it was: a file that could not be read establishes nothing, and
    an empty list beside a reason is not a clean file.

    Each entry reported has a `kind`:

      duplicate   it registers this same hook a second time;
      conflict    its command, or a script that command names, does what only
                  this bundle may do for a session; or it is the legacy bridge
                  registration (by its name or its script's) and what it runs
                  could not be read;
      unverified  nothing above was found, and what it runs could not be
                  established: a script it names is missing or unreadable, or
                  it runs a program that is not a script. Said, never guessed
                  either way.

    An entry whose every script was read and showed none of this is not
    reported. `managed` says this is the file agent-do registers itself in:
    its entry named `agent-do` there is the registration, not a second one.
    In any other file that applies to the session, an entry running this hook
    is a duplicate.
    """
    data, problem = read_hooks_file(target)
    if data is None:
        return [], problem
    own = Path(command).name if command else ADAPTER.name
    # A relative script is looked for beside the hooks file and, for a
    # project's file, in the project itself. Reading both can only find more.
    bases = [target.parent] if managed else [target.parent, target.parent.parent]
    report: list[dict] = []
    for name, entry in data.items():
        if managed and name == HOOK_NAME:
            continue
        if not isinstance(entry, dict):
            report.append({
                "entry": name, "file": str(target), "enabled": True, "events": [], "kind": "unverified", "legacy_bridge": name == LEGACY_ENTRY,
                "reasons": ["it is not an object, and what Antigravity makes of that is not established"], "also_ran": [],
            })
            continue
        commands = handler_commands(entry)
        registers = sorted(event for event in entry if event != "enabled")
        reasons: list[str] = []
        personal: list[str] = []
        unestablished: list[str] = []
        duplicate = False
        if registers and not commands:
            unestablished.append(f"it registers {', '.join(registers)} with no command this can read")
        for _event, text in commands:
            if own in text or ADAPTER.name in text:
                duplicate = True
            bodies, unknown = command_sources(text, bases)
            unestablished += [item for item in unknown if item not in unestablished]
            for reason, needles in CONFLICT_SIGNS:
                if reason not in reasons and any(needle in source for needle in needles for source in (text, *bodies)):
                    reasons.append(reason)
            for body in bodies:
                for line in body.splitlines():
                    if PERSONAL_HOOK in line or '"hooks" / "' in line or "CLAUDE_HOOKS_DIR /" in line:
                        for word in line.replace('"', " ").replace("'", " ").split():
                            if word.endswith(".sh") and word not in personal and not word.startswith("agent-do-"):
                                personal.append(word)
        enabled = entry.get("enabled") is not False
        legacy = name == LEGACY_ENTRY or any(LEGACY_SCRIPT in text for _event, text in commands)
        if duplicate:
            kind, said = "duplicate", ["registers this same hook a second time"]
        elif reasons:
            kind, said = "conflict", reasons
        elif legacy and unestablished:
            # The bridge this bundle replaces, known by its name or its script's.
            # Its script not being there to read does not make it something else.
            kind, said = "conflict", [f"is registered as the legacy bridge ({LEGACY_ENTRY}, {LEGACY_SCRIPT}), and what it runs could not be read: " + "; ".join(unestablished)]
        elif unestablished and enabled:
            kind, said = "unverified", unestablished
        else:
            continue
        report.append({
            "entry": name,
            "file": str(target),
            "enabled": enabled,
            "events": sorted({event for event, _text in commands}),
            "kind": kind,
            "legacy_bridge": legacy,
            "reasons": said,
            "also_ran": personal,
        })
    return report, None


def chain_files(target: Path, project: str | None) -> list[tuple[Path, bool]]:
    """The hooks files that apply to a session, each with whether it is the one agent-do registers in.

    A path that is there in any form is in the chain: one that is not a
    regular file is reported as not inspected, never passed over as absent.
    """
    files = [(target, True)]
    if project:
        files.append((Path(project).expanduser() / ".agents" / "hooks.json", False))
    return [(path, managed) for path, managed in files if path.exists() or path.is_symlink()]


def retire_legacy(target: Path, entry_name: str | None) -> int:
    data = load(target)
    if data is None:
        print(f"NOCHANGE|{target} does not exist")
        return 0
    # `load` above has already refused a file that cannot be inspected.
    entries, _problem = inspect_entries(target, None)
    found = [item for item in entries if item["kind"] == "conflict"]
    wanted = [item for item in found if (item["entry"] == entry_name if entry_name else item["legacy_bridge"])]
    if not wanted:
        print(f"NOCHANGE|no {'entry named ' + entry_name if entry_name else 'legacy bridge entry'} conflicts with agent-do in {target}")
        return 0
    merged = dict(data)
    changed = False
    for item in wanted:
        name = item["entry"]
        if not item["enabled"]:
            print(f"RETIRED|{name}|already switched off")
            continue
        merged[name] = {"enabled": False, **{key: value for key, value in data[name].items() if key != "enabled"}}
        changed = True
        print(f"RETIRED|{name}|switched off; set \"enabled\": true to undo")
        for reason in item["reasons"]:
            print(f"WAS|{name}|{reason}")
        for script in item["also_ran"]:
            print(f"NOTCARRIED|{name}|{script} is a personal hook: agent-do does not run it; register it under an entry of your own")
    if changed:
        write(target, merged)
    else:
        print("NOCHANGE|already in the desired state")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("mode", choices=["print", "apply", "remove", "status", "retire-legacy", "trust", "trust-status"])
    parser.add_argument("--project", help="a project directory whose .agents/hooks.json also applies (status)")
    parser.add_argument("--json", action="store_true", help="status as one JSON object")
    parser.add_argument("--entry", help="the entry to switch off (retire-legacy; default: the legacy bridge)")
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

    if args.mode == "retire-legacy":
        return retire_legacy(target, args.entry)

    if args.mode != "remove" and not args.command:
        fail(f"{args.mode} needs --command <installed hook>")

    if args.mode == "print":
        print(json.dumps({HOOK_NAME: definition(args.command)}, indent=2))
        return 0

    if args.mode == "status":
        facts: list[tuple[str, str]] = []
        agy = find_agy()
        facts.append(("AGY", agy) if agy else ("NOAGY", "agy is not on PATH or at ~/.local/bin/agy"))
        if not Path(args.command).is_file():
            facts.append(("NOHOOK", args.command))
        registered = False
        if not target.exists():
            facts.append(("UNREGISTERED", f"{target} does not exist"))
        else:
            try:
                data = json.loads(target.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                data = None
                facts.append(("INVALID", f"{target}: {exc}"))
            if data is not None and not isinstance(data, dict):
                facts.append(("INVALID", f"{target}: not a JSON object"))
            elif isinstance(data, dict):
                if events_of(data.get(HOOK_NAME)) == definition(args.command):
                    if data[HOOK_NAME].get("enabled") is False:
                        facts.append(("DISABLED", str(target)))
                    else:
                        registered = True
                        facts.append(("REGISTERED", str(target)))
                elif HOOK_NAME in data:
                    facts.append(("STALE", f"{target} carries an {HOOK_NAME} entry that differs from this install"))
                else:
                    facts.append(("UNREGISTERED", f"{target} has no {HOOK_NAME} entry"))
        # What was read, what could not be, and what each other entry was found to be.
        inspected: list[str] = []
        uninspected: list[dict] = []
        others: list[dict] = []
        unverified: list[dict] = []
        for path, managed in chain_files(target, args.project):
            entries, problem = inspect_entries(path, args.command, managed=managed)
            if problem is not None:
                uninspected.append({"file": str(path), "reason": problem})
                if not managed:
                    # The managed file's own INVALID line was written above.
                    facts.append(("INVALID", f"{path}: {problem}"))
                continue
            inspected.append(str(path))
            for item in entries:
                (unverified if item["kind"] == "unverified" else others).append(item)
        blocking = [item for item in others if item["enabled"]]
        for item in others:
            word = ("DUPLICATE" if item["kind"] == "duplicate" else "CONFLICT") if item["enabled"] else "RETIRED"
            facts.append((word, f"{item['entry']}|{item['file']}|{'; '.join(item['reasons'])}"))
        for item in unverified:
            facts.append(("UNVERIFIED", f"{item['entry']}|{item['file']}|{'; '.join(item['reasons'])}"))
        # Ready means one voice, and says only what was established: this hook
        # registered and on, its file in place, every hooks file that applies
        # read, and nothing enabled in them found to speak for the session.
        # An entry whose behaviour could not be established is named beside
        # that and is neither called a second voice nor called clear.
        ready = registered and Path(args.command).is_file() and not blocking and not uninspected
        if registered:
            if ready:
                detail = f"one registration, and nothing else enabled in {', '.join(inspected)} was found to speak for the session"
                if unverified:
                    detail += "; what these entries run was not established: " + ", ".join(item["entry"] for item in unverified)
                facts.append(("READY", detail))
            else:
                why = []
                if blocking:
                    why.append("another enabled entry speaks for the same session: " + ", ".join(item["entry"] for item in blocking))
                if uninspected:
                    why.append("a hooks file that applies to the session could not be inspected: " + ", ".join(f"{item['file']} {item['reason']}" for item in uninspected))
                if not Path(args.command).is_file():
                    why.append("the installed hook file is missing")
                facts.append(("NOTREADY", "; ".join(why)))
        if args.json:
            print(json.dumps({
                "contract": "antigravity-hooks-status/1",
                "ready": ready,
                "registered": registered,
                "hooks_file": str(target),
                "project_hooks_file": str(Path(args.project).expanduser() / ".agents" / "hooks.json") if args.project else None,
                "facts": [{"kind": kind, "detail": detail} for kind, detail in facts],
                "others": others,
                "unverified": unverified,
                "inspected": inspected,
                "uninspected": uninspected,
            }, indent=2))
        else:
            for kind, detail in facts:
                print(f"{kind}|{detail}")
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

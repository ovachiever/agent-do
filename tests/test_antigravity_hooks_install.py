#!/usr/bin/env python3
"""The Antigravity hook registration owns one entry in hooks.json and nothing else (mn-9c9959).

Executed against throwaway files: the register helper install.sh calls, the
wrapper install.sh generates, and the coherence of what is registered with
what the adapter handles and the launch contract publishes. Nothing here
reads or writes the developer's ~/.gemini.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "hooks" / "antigravity" / "agent-do-antigravity-register.py"
HOOK = ROOT / "hooks" / "antigravity" / "agent-do-antigravity-hook.py"
INSTALL = ROOT / "install.sh"
CONTRACT = ROOT / "lib" / "launch-identity.json"
REFUSED = 3

USER_HOOKS = {
    "my-linter-hook": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./scripts/lint.sh", "timeout": 10}]}]},
    "safety-gate": {"enabled": False, "PreToolUse": [{"matcher": "run_command", "hooks": [{"command": "./scripts/safety-check.sh"}]}]},
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def register(mode: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(REGISTER), mode, *args], text=True, capture_output=True, check=False, env=env)


def kinds(proc: subprocess.CompletedProcess) -> list[str]:
    return [line.split("|", 1)[0] for line in proc.stdout.splitlines() if line.strip()]


def backups(target: Path) -> list[Path]:
    return sorted(target.parent.glob(f"{target.name}.bak.*"))


def test_apply_and_remove_touch_only_their_entry(root: Path) -> None:
    command = str(root / "agent do home" / "agent-do-antigravity-hook.py")  # a path with a space
    target = root / "config" / "hooks.json"

    # No file yet: apply creates it with the one entry.
    proc = register("apply", "--command", command, "--hooks-json", str(target))
    require(proc.returncode == 0 and kinds(proc) == ["ADDED", "WROTE"], f"first apply adds and writes: {proc.stdout}{proc.stderr}")
    data = json.loads(target.read_text(encoding="utf-8"))
    require(list(data) == ["agent-do"], f"a new file holds only the agent-do entry: {list(data)}")
    entry = data["agent-do"]
    require(sorted(entry) == ["PostToolUse", "PreInvocation", "PreToolUse", "SessionStart", "Stop"], f"the registered events: {sorted(entry)}")
    require(entry["PreToolUse"][0]["matcher"] == "run_command", f"the gate before a tool is scoped to the shell tool: {entry['PreToolUse']}")
    require(entry["PostToolUse"][0]["matcher"] == "*", f"every finished tool is activity: {entry['PostToolUse']}")
    event_handlers = [
        ("SessionStart", entry["SessionStart"][0]),
        ("PreInvocation", entry["PreInvocation"][0]),
        ("Stop", entry["Stop"][0]),
        ("PreToolUse", entry["PreToolUse"][0]["hooks"][0]),
        ("PostToolUse", entry["PostToolUse"][0]["hooks"][0]),
    ]
    handlers = [h for _, h in event_handlers]
    require(all(h["type"] == "command" for h in handlers), f"every handler is a command: {handlers}")
    # Only events whose budget exceeds Antigravity's native 30-second default
    # (PreInvocation, plus Stop when stop gates push Stop > 30s) carry an
    # explicit timeout matching handler_timeout(event).
    import importlib.util

    reg_spec = importlib.util.spec_from_file_location("antigravity_register", REGISTER)
    reg_mod = importlib.util.module_from_spec(reg_spec)
    reg_spec.loader.exec_module(reg_mod)
    expected_timed = [
        h
        for ev, h in event_handlers
        if (reg_mod.handler_timeout(ev) or 0) > reg_mod.ANTIGRAVITY_DEFAULT_TIMEOUT_SECONDS
    ]
    timed = [h for h in handlers if "timeout" in h]
    require(
        timed == expected_timed
        and expected_timed in ([entry["PreInvocation"][0]], [entry["PreInvocation"][0], entry["Stop"][0]]),
        f"only events exceeding the {reg_mod.ANTIGRAVITY_DEFAULT_TIMEOUT_SECONDS}s default need an explicit timeout: {handlers}",
    )
    require(
        entry["SessionStart"][0]["command"] == f"'{command}' SessionStart",
        f"the command is quoted and names its event: {entry['SessionStart'][0]['command']}",
    )
    require(not backups(target), "nothing existed to back up")

    # Beside a user's own hooks: theirs survive untouched, in order.
    target.write_text(json.dumps(USER_HOOKS, indent=4) + "\n", encoding="utf-8")
    proc = register("apply", "--command", command, "--hooks-json", str(target))
    require(proc.returncode == 0 and kinds(proc) == ["ADDED", "BACKUP", "WROTE"], f"apply beside user hooks backs up first: {proc.stdout}")
    data = json.loads(target.read_text(encoding="utf-8"))
    require(list(data) == ["my-linter-hook", "safety-gate", "agent-do"], f"user entries keep their order, ours goes last: {list(data)}")
    require({k: v for k, v in data.items() if k != "agent-do"} == USER_HOOKS, "user entries are unchanged")
    require(len(backups(target)) == 1 and json.loads(backups(target)[0].read_text()) == USER_HOOKS, "the backup is the file as it was")

    # Idempotent: a second apply writes nothing.
    before = target.read_bytes()
    proc = register("apply", "--command", command, "--hooks-json", str(target))
    require(proc.returncode == 0 and kinds(proc) == ["PRESENT", "NOCHANGE"], f"second apply changes nothing: {proc.stdout}")
    require(target.read_bytes() == before and len(backups(target)) == 1, "the file and its backups are untouched")

    # A moved install updates the entry; the user's off switch survives it.
    data["agent-do"]["enabled"] = False
    target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    moved = str(root / "elsewhere" / "agent-do-antigravity-hook.py")
    proc = register("apply", "--command", moved, "--hooks-json", str(target))
    require(proc.returncode == 0 and kinds(proc) == ["UPDATED", "BACKUP", "WROTE"], f"a changed command updates the entry: {proc.stdout}")
    data = json.loads(target.read_text(encoding="utf-8"))
    require(data["agent-do"]["enabled"] is False and moved in data["agent-do"]["Stop"][0]["command"], f"updated, still switched off: {data['agent-do']}")
    proc = register("status", "--command", moved, "--hooks-json", str(target))
    require("DISABLED" in kinds(proc), f"status says the hook is switched off: {proc.stdout}")

    # Remove takes only ours.
    proc = register("remove", "--hooks-json", str(target))
    require(proc.returncode == 0 and kinds(proc) == ["REMOVED", "BACKUP", "WROTE"], f"remove drops the entry: {proc.stdout}")
    require(json.loads(target.read_text(encoding="utf-8")) == USER_HOOKS, "after remove the file is the user's again")
    proc = register("remove", "--hooks-json", str(target))
    require(proc.returncode == 0 and kinds(proc) == ["NOCHANGE"], f"a second remove changes nothing: {proc.stdout}")
    print("  ok: apply adds one named entry beside the user's, updates it in place, keeps an off switch; remove takes only that entry; both are idempotent and back up first")


def test_a_file_it_cannot_parse_is_never_replaced(root: Path) -> None:
    command = str(root / "hook.py")
    for label, content in (("invalid JSON", "{ not json"), ("an array", "[]"), ("a string", '"hooks"')):
        target = root / f"refuse-{label.replace(' ', '-')}.json"
        target.write_text(content, encoding="utf-8")
        for mode in ("apply", "remove"):
            args = ["--command", command] if mode == "apply" else []
            proc = register(mode, *args, "--hooks-json", str(target))
            require(proc.returncode == REFUSED and "refusing to write" in proc.stderr, f"{mode} refuses {label}: {proc.returncode} {proc.stderr}")
            require(target.read_text(encoding="utf-8") == content and not backups(target), f"{mode} left {label} exactly as it was")
        proc = register("status", "--command", command, "--hooks-json", str(target))
        require(proc.returncode == 0 and "INVALID" in kinds(proc), f"status reports {label} instead of failing: {proc.stdout}")

    # A file saved with a byte order mark is a valid hooks.json to Antigravity.
    bom = root / "bom.json"
    bom.write_bytes(b"\xef\xbb\xbf" + json.dumps(USER_HOOKS).encode("utf-8"))
    proc = register("apply", "--command", command, "--hooks-json", str(bom))
    require(proc.returncode == 0 and "ADDED" in kinds(proc), f"a BOM is read, not refused: {proc.stdout}{proc.stderr}")
    require({k: v for k, v in json.loads(bom.read_text(encoding="utf-8")).items() if k != "agent-do"} == USER_HOOKS, "and the user's entries survive it")
    print("  ok: invalid JSON, an array and a string are refused untouched (exit 3) and reported by status; a BOM is read")


def test_status_says_what_is_missing(root: Path) -> None:
    command = root / "installed" / "agent-do-antigravity-hook.py"
    target = root / "status" / "hooks.json"
    empty_home = root / "empty-home"
    empty_home.mkdir()
    nowhere = {**os.environ, "HOME": str(empty_home), "PATH": "/usr/bin:/bin"}
    proc = register("status", "--command", str(command), "--hooks-json", str(target), env=nowhere)
    require(kinds(proc) == ["NOAGY", "NOHOOK", "UNREGISTERED"], f"no CLI, no wrapper, no registration, each said: {proc.stdout}")

    bindir = root / "bin"
    bindir.mkdir()
    fake = bindir / "agy"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    command.parent.mkdir(parents=True)
    command.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    present = {**nowhere, "PATH": f"{bindir}:/usr/bin:/bin"}
    register("apply", "--command", str(command), "--hooks-json", str(target), env=present)
    proc = register("status", "--command", str(command), "--hooks-json", str(target), env=present)
    require(kinds(proc) == ["AGY", "REGISTERED", "REGISTRATION_OK", "NOPROJECT"] and str(fake) in proc.stdout, f"found without being run, registered, and the only voice read; no session was asked about: {proc.stdout}")
    workspace = root / "a-workspace"
    workspace.mkdir()
    proc = register("status", "--command", str(command), "--hooks-json", str(target), "--project", str(workspace), env=present)
    require(kinds(proc) == ["AGY", "REGISTERED", "REGISTRATION_OK", "READY"], f"and a session in a project with no other hook source is ready: {proc.stdout}")
    proc = register("status", "--command", str(root / "other" / "hook.py"), "--hooks-json", str(target), env=present)
    require("STALE" in kinds(proc), f"an entry for another install is called out of date: {proc.stdout}")
    print("  ok: status names a missing CLI, a missing wrapper, a missing, stale or switched-off registration; it never runs agy")


def test_the_trust_record_is_agent_dos_own(root: Path) -> None:
    """`trust` records where the CLI keeps its state, in agent-do's home and nowhere else."""
    home = root / "trust home"
    record = home / "manna" / "host-runtimes.json"
    state = root / "gemini" / "antigravity-cli"
    hooks_json = root / "trust-config" / "hooks.json"

    # No state directory yet (the CLI was never started): nothing is recorded.
    proc = register("trust", "--agent-do-home", str(home), "--app-data-dir", str(state))
    require(proc.returncode == 0 and kinds(proc) == ["NOSTATE"] and not record.exists(), f"nothing is recorded for a directory that does not exist: {proc.stdout}{proc.stderr}")

    state.mkdir(parents=True)
    link = root / "state-link"
    link.symlink_to(state)
    proc = register("trust", "--agent-do-home", str(home), "--app-data-dir", str(link))
    require(proc.returncode == 0 and kinds(proc) == ["TRUSTED"], f"trust writes the record: {proc.stdout}{proc.stderr}")
    data = json.loads(record.read_text(encoding="utf-8"))
    require(data == {"antigravity": {"app_data_dir": str(state.resolve())}}, f"the resolved directory and nothing else: {data}")
    require(record.stat().st_mode & 0o077 == 0, f"the record is the owner's alone: {oct(record.stat().st_mode)}")
    before = record.read_bytes()
    proc = register("trust", "--agent-do-home", str(home), "--app-data-dir", str(state))
    require(proc.returncode == 0 and kinds(proc) == ["NOCHANGE"] and record.read_bytes() == before, f"a second trust changes nothing: {proc.stdout}")

    # What an operator put there stays: another runtime's entry, a replaced requirement.
    record.write_text(json.dumps({"codex": {"note": "theirs"}, "antigravity": {"code_requirement": "anchor apple", "app_data_dir": "/somewhere/old"}}), encoding="utf-8")
    proc = register("trust", "--agent-do-home", str(home), "--app-data-dir", str(state))
    data = json.loads(record.read_text(encoding="utf-8"))
    require(
        proc.returncode == 0 and data == {"codex": {"note": "theirs"}, "antigravity": {"code_requirement": "anchor apple", "app_data_dir": str(state.resolve())}},
        f"only the directory is brought up to date: {data}",
    )
    proc = register("trust-status", "--agent-do-home", str(home), env={**os.environ, "HOME": str(root / "nobody"), "PATH": "/usr/bin:/bin"})
    require({"NOAGY", "TRUST", "OVERRIDE"} == set(kinds(proc)), f"status says there is no CLI, what the record holds, and that the requirement is replaced: {proc.stdout}")

    # A record that is not an object is refused, untouched.
    for content in ("[]", "{ not json", json.dumps({"antigravity": "yes"})):
        record.write_text(content, encoding="utf-8")
        proc = register("trust", "--agent-do-home", str(home), "--app-data-dir", str(state))
        require(proc.returncode == REFUSED and record.read_text(encoding="utf-8") == content, f"trust refuses {content!r}: {proc.returncode} {proc.stderr}")

    # status with a CLI that is not the signed one, and remove.
    record.write_text(json.dumps({"codex": {"note": "theirs"}, "antigravity": {"app_data_dir": str(state.resolve())}}), encoding="utf-8")
    bindir = root / "trust-bin"
    bindir.mkdir()
    fake = bindir / "agy"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    proc = register("trust-status", "--agent-do-home", str(home), env={**os.environ, "HOME": str(root / "nobody"), "PATH": f"{bindir}:/usr/bin:/bin"})
    expected = "UNSIGNED" if sys.platform == "darwin" else "NOCODESIGN"
    require(set(kinds(proc)) == {expected, "TRUST"}, f"a file named agy that is not the signed CLI is called that, without being run: {proc.stdout}")
    proc = register("remove", "--hooks-json", str(hooks_json), "--agent-do-home", str(home))
    require(proc.returncode == 0 and kinds(proc) == ["UNTRUSTED", "NOCHANGE"], f"remove drops the entry: {proc.stdout}{proc.stderr}")
    require(json.loads(record.read_text(encoding="utf-8")) == {"codex": {"note": "theirs"}}, "and leaves the rest of the record")
    record.write_text(json.dumps({"antigravity": {"app_data_dir": str(state.resolve())}}), encoding="utf-8")
    register("remove", "--hooks-json", str(hooks_json), "--agent-do-home", str(home))
    require(not record.exists(), "a record that held nothing else is removed")

    # One requirement: the contract publishes the value the Manna binary carries.
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))["runtimes"]["antigravity"]
    source = (ROOT / "tools" / "agent-manna" / "src" / "host.rs").read_text(encoding="utf-8")
    prefix = 'pub const ANTIGRAVITY_CODE_REQUIREMENT: &str = "'
    constant = next((line[len(prefix):] for line in source.splitlines() if line.startswith(prefix)), None)
    require(constant is not None, "the Manna binary carries a code requirement")
    require(constant.endswith('";'), f"the constant is one line: {constant}")
    carried = constant[: -len('";')].replace(chr(92) + '"', '"')
    require(carried == contract["code_requirement"], f"the contract's requirement is the binary's: {contract['code_requirement']} vs {carried}")
    install = INSTALL.read_text(encoding="utf-8")
    for needle in ("antigravity_hooks_register trust)", "antigravity_hooks_register trust-status", '--agent-do-home "$AGENT_DO_HOME"'):
        require(needle in install, f"install.sh wires {needle}")
    print("  ok: trust records the resolved state directory in agent-do's home only, keeps what else is there, refuses a record it cannot read; status names an unsigned agy without running it; remove drops the entry; one code requirement in contract and binary")


def test_registered_events_are_handled_and_published() -> None:
    printed = json.loads(register("print", "--command", "/x/hook.py").stdout)["agent-do"]
    registered = set(printed)
    hook_source = HOOK.read_text(encoding="utf-8")
    bind = set(re.search(r"BIND_EVENTS = \{([^}]*)\}", hook_source).group(1).replace('"', "").replace(" ", "").split(","))
    # SessionStart starts a new conversation, PreInvocation is the first event of
    # a resumed one, PreToolUse precedes the shell that may run agent-do: all
    # three must be registered, and whatever is registered must bind.
    require({"SessionStart", "PreInvocation", "PreToolUse"} <= registered and registered <= bind, f"every registered event binds: registered {sorted(registered)} bind {sorted(bind)}")
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))["runtimes"]["antigravity"]
    require(set(contract["hook_events"]) == registered, f"the contract publishes the registered events: {contract['hook_events']} vs {sorted(registered)}")
    require(contract["hooks_file"] == "~/.gemini/config/hooks.json", f"the contract names the hooks file: {contract['hooks_file']}")

    install = INSTALL.read_text(encoding="utf-8")
    for needle in ("--antigravity)", "--no-antigravity)", "antigravity_hooks_register apply", "antigravity_hooks_register remove", "antigravity_hooks_register print", "antigravity_hooks_register status", "antigravity_hooks_register retire-legacy", "--antigravity-retire-legacy)"):
        require(needle in install, f"install.sh wires {needle}")
    uninstall = install[install.index("uninstall() {"):install.index("# 1. Symlink")]
    require('rm "$ANTIGRAVITY_HOOKS_DIR/$ANTIGRAVITY_HOOK_NAME"' in uninstall and "antigravity_hooks_register remove" in uninstall, "uninstall removes the wrapper and the registration")
    require((ROOT / "hooks" / "antigravity" / "agent-do-antigravity-hook.py").is_file(), "the wrapper's source exists")
    example = json.loads((ROOT / "hooks" / "antigravity" / "hooks.json.example").read_text(encoding="utf-8"))
    placeholder = "/Users/you/.agent-do/hooks/antigravity/agent-do-antigravity-hook.py"
    require(example == json.loads(register("print", "--command", placeholder).stdout), "hooks.json.example is what the installer registers")
    print(f"  ok: registered events {sorted(registered)} are handled by the adapter, published by the contract, installed and uninstalled by install.sh")


def test_the_generated_wrapper_runs_the_adapter(root: Path) -> None:
    """install.sh's own wrapper generator, run for the Antigravity hook, then fed a payload the way agy feeds a hook."""
    wrapper = root / "wrapper" / "agent-do-antigravity-hook.py"
    wrapper.parent.mkdir()
    script = (
        'eval "$(sed -n \'/^install_py_wrapper() {/,/^}/p\' "$1")"; '
        'WRAPPER_VERSION=test; install_py_wrapper hooks/antigravity/agent-do-antigravity-hook.py "$2"'
    )
    made = subprocess.run(["bash", "-c", script, "wrapper", str(INSTALL), str(wrapper)], text=True, capture_output=True, check=False)
    require(made.returncode == 0 and wrapper.is_file() and os.access(wrapper, os.X_OK), f"install.sh generated the wrapper: {made.stderr}")

    log = root / "hook.log"
    home = root / "wrapper-home"
    home.mkdir()
    env = {**os.environ, "AGENT_DO_REPO": str(ROOT), "AGENT_DO_HOME": str(home), "AGENT_DO_ANTIGRAVITY_HOOK_LOG": str(log), "MANNA_OPERATOR": "0"}
    body = {"conversationId": "ec33ebf9-0cba-4100-8142-c61503f6c587", "workspacePaths": [str(root)], "modelName": "gemini-3.6-flash-medium", "lastUserInput": "a prompt that must not be logged"}
    replies = {}
    for event in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"):
        proc = subprocess.run([str(wrapper), event], input=json.dumps(body), text=True, capture_output=True, check=False, env=env, cwd=str(root))
        require(proc.returncode == 0, f"the wrapper never fails the session ({event}): {proc.stderr}")
        replies[event] = json.loads(proc.stdout)
    require(
        replies == {"SessionStart": {}, "PreInvocation": {}, "PreToolUse": {"decision": "allow"}, "PostToolUse": {}, "Stop": {"decision": "allow"}},
        f"each event gets the reply that changes nothing: {replies}",
    )
    # Garbage on stdin is answered too.
    proc = subprocess.run([str(wrapper), "PreToolUse"], input="not json", text=True, capture_output=True, check=False, env=env, cwd=str(root))
    require(proc.returncode == 0 and json.loads(proc.stdout) == {"decision": "allow"}, f"an unreadable payload still lets the tool run: {proc.stdout}{proc.stderr}")

    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    start = next(line for line in lines if line["event"] == "SessionStart")
    under_agy = "bound" in start
    require(under_agy or "nearest agent runtime" in start.get("bind_error", ""), f"outside agy the trace says why nothing was bound: {start}")
    if not under_agy:
        # Antigravity's hooks file is shared with its app and IDE, where no agy
        # process is above the hook: there the adapter must do nothing at all.
        require(all("bind_error" in line and "coord" not in line and "touched" not in line for line in lines if line.get("conversation")),
                f"with nothing bound the adapter touched no coord state on any event: {lines}")
    require("a prompt that must not be logged" not in log.read_text(encoding="utf-8"), "the trace never carries the prompt")
    print(f"  ok: install.sh's generated wrapper ran the adapter for five events with neutral replies; trace recorded {'a bind' if under_agy else 'the refusal to bind outside agy'} and no prompt text")


def test_the_antigravity_only_install(root: Path) -> None:
    """install.sh --antigravity-only, run for real against a throwaway home: the Antigravity pieces and nothing else."""
    import hashlib

    home = root / "only-home"
    config = home / ".gemini" / "config"
    (config / "hooks").mkdir(parents=True)
    (home / ".gemini" / "antigravity-cli").mkdir()
    (config / "hooks" / "gemini-hook-bridge.py").write_text("#!/usr/bin/env python3\nimport os\nos.environ['CLAUDE_SESSION_ID'] = 'the conversation'\n", encoding="utf-8")
    legacy = {"Stop": [{"type": "command", "command": "/usr/bin/python3 ~/.gemini/config/hooks/gemini-hook-bridge.py Stop", "timeout": 25}]}
    before = {"legacy-session-bridge": legacy, **USER_HOOKS}
    hooks = config / "hooks.json"
    hooks.write_text(json.dumps(before, indent=2) + "\n", encoding="utf-8")
    (home / ".agent-do").mkdir()
    env = {"HOME": str(home), "PATH": os.environ.get("PATH") or "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "LANG": "en_US.UTF-8"}

    def install(*flags: str) -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/bash", str(INSTALL), "--antigravity-only", *flags], text=True, capture_output=True, env=env, stdin=subprocess.DEVNULL, check=False)

    # Every agent-do entry point, this one included, keeps a link to the Bash it runs under in agent-do's own
    # home (lib/bash-runtime.sh). It is not part of an install and is there already on a machine that has one.
    runtime = home / ".agent-do" / "runtime"

    def tree() -> dict[str, str]:
        found = {}
        for directory, names, files in os.walk(home):
            if runtime in (Path(directory), *Path(directory).parents):
                continue
            for name in [*names, *files]:
                path = Path(directory) / name
                if path == runtime:
                    continue
                found[str(path.relative_to(home))] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    wrapper = home / ".agent-do" / "hooks" / "antigravity" / "agent-do-antigravity-hook.py"
    trust = home / ".agent-do" / "manna" / "host-runtimes.json"

    # The wrapper runs the checkout the breadcrumb names, and only a full install writes the breadcrumb.
    untouched = tree()
    refused = install("--register-hooks", "--antigravity-retire-legacy")
    require(refused.returncode == 1 and "install-path does not name this checkout" in refused.stdout + refused.stderr, f"without the breadcrumb it refuses: {refused.returncode} {refused.stdout[-300:]}")
    require(tree() == untouched, "and writes nothing")
    require(not runtime.exists() or sorted(str(path.relative_to(runtime)) for path in runtime.rglob("*")) == ["bin", "bin/bash"], "beyond the Bash link every agent-do entry point keeps")
    (home / ".agent-do" / "install-path").write_text(f"{ROOT}\n", encoding="utf-8")

    # Without consent to register: the wrapper and the trust record, and the entry printed, hooks.json untouched.
    printed = install()
    require(printed.returncode == 0 and wrapper.is_file() and os.access(wrapper, os.X_OK) and trust.is_file(), f"it writes the wrapper and the trust record: {printed.returncode} {printed.stdout[-300:]}{printed.stderr[-300:]}")
    require(json.loads(hooks.read_text(encoding="utf-8")) == before and '"agent-do"' in printed.stdout, "and without --register-hooks it prints the entry and leaves hooks.json alone")
    require(json.loads(trust.read_text(encoding="utf-8")) == {"antigravity": {"app_data_dir": str((home / ".gemini" / "antigravity-cli").resolve())}}, "the trust record says where the CLI keeps its state")

    done = install("--register-hooks", "--antigravity-retire-legacy")
    require(done.returncode == 0, f"registering and retiring exits 0: {done.stdout[-400:]}{done.stderr[-300:]}")
    after = json.loads(hooks.read_text(encoding="utf-8"))
    want = json.loads(register("print", "--command", str(wrapper)).stdout)["agent-do"]
    require(after["agent-do"] == want, "the agent-do entry is what the register script prints for the wrapper")
    require(after["legacy-session-bridge"] == {"enabled": False, **legacy}, "the bridge's entry is switched off and otherwise as it was")
    require({name: after[name] for name in USER_HOOKS} == USER_HOOKS and list(after) == [*before, "agent-do"], "every other entry is as it was, in its place")
    made = tree()
    backups = sorted(name for name in made if name.startswith(".gemini/config/hooks.json.bak."))
    expected = {".agent-do", ".agent-do/install-path", ".agent-do/hooks", ".agent-do/hooks/antigravity", ".agent-do/hooks/antigravity/agent-do-antigravity-hook.py",
                ".agent-do/manna", ".agent-do/manna/host-runtimes.json", ".gemini", ".gemini/antigravity-cli", ".gemini/config", ".gemini/config/hooks",
                ".gemini/config/hooks/gemini-hook-bridge.py", ".gemini/config/hooks.json", *backups}
    require(set(made) == expected and len(backups) == 2, f"nothing else is in the home: no symlink, index, Claude, Codex or Cursor file ({sorted(set(made) - expected)})")
    require(made[".gemini/config/hooks/gemini-hook-bridge.py"] == untouched[".gemini/config/hooks/gemini-hook-bridge.py"], "the bridge script is not touched")
    for needle in ("Installing Claude Code hooks", "Installing Python dependencies", "Symlinking agent-do", "Running health check"):
        require(needle not in done.stdout, f"it does not run the full install's step: {needle}")

    again = install("--register-hooks", "--antigravity-retire-legacy")
    require(again.returncode == 0 and tree() == made, "a second run changes nothing and writes no further backup")

    hooks.write_text("{ not json", encoding="utf-8")
    broken = install("--register-hooks")
    require(broken.returncode == 1 and hooks.read_text(encoding="utf-8") == "{ not json", f"a hooks.json it cannot parse is left as it is, and the installer exits 1: {broken.returncode}")
    print("  ok: install.sh --antigravity-only wrote the wrapper, the trust record and the one entry, switched the bridge off when asked, touched nothing else, and exits 1 when a step fails")


def test_a_failed_turn_is_told_from_a_finished_one() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("antigravity_hook", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    # The Stop payload agy 1.5.9 sent for a normal end (native run, 2026-11-16).
    finished = {"terminationReason": "NO_TOOL_CALL", "error": "", "fullyIdle": True, "executionNum": 0, "continuationActive": False}
    require(hook.stopped_on_error(finished) is False, "a normal stop is not a failure")
    require(hook.stopped_on_error({"terminationReason": "error", "error": "quota exceeded"}) is True, "the documented error stop is a failure")
    require(hook.stopped_on_error({"terminationReason": "ERROR"}) is True, "whatever the case of the reason")
    require(hook.stopped_on_error({"terminationReason": "max_steps_exceeded", "error": ""}) is False, "a step limit is not a system error")
    require(hook.reply_for("PreToolUse") == {"decision": "allow"} and hook.reply_for("Stop") == {"decision": "allow"} and hook.reply_for("SessionStart") == {}, "neutral replies")
    require(hook.BIND_EVENTS >= set(hook.PULSE_EVENTS), "every event that forwards a pulse binds first")
    print("  ok: a Stop with an error message or the error reason is a failed turn; NO_TOOL_CALL and a step limit are not")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        print("antigravity hook registration:")
        test_apply_and_remove_touch_only_their_entry(root)
        test_a_file_it_cannot_parse_is_never_replaced(root)
        test_status_says_what_is_missing(root)
        test_the_trust_record_is_agent_dos_own(root)
        test_registered_events_are_handled_and_published()
        test_the_generated_wrapper_runs_the_adapter(root)
        test_the_antigravity_only_install(root)
        test_a_failed_turn_is_told_from_a_finished_one()
    print("antigravity hook install tests passed")


if __name__ == "__main__":
    main()

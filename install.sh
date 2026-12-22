#!/bin/bash
# install.sh — Idempotent installer for agent-do + Claude Code (+ optional Codex) hooks
#
# What it does:
#   1. Symlinks agent-do into ~/.local/bin (adds to PATH)
#   2. Writes breadcrumb at ~/.agent-do/install-path
#   3. Generates the installed discovery index from registry.yaml
#   4. Copies Claude Code hooks to ~/.claude/hooks/
#   5. Optional: Codex hooks to ~/.codex/hooks/ (--codex or auto-detected)
#   5b. Optional: Cursor adapters to ~/.cursor/hooks/ (--cursor or auto-detected)
#   5c. Optional: Antigravity CLI hook to ~/.agent-do/hooks/antigravity/
#       (--antigravity or auto-detected)
#   5d. Optional: OpenCode 2.x adapter to ~/.agent-do/hooks/opencode/ and its
#       plugin to OpenCode's plugins/agent-do.ts (--opencode or auto-detected)
#   6. Installs Python dependencies
#   7. Optional: npm install for browse/unbrowse
#   8. Optional: cargo build for manna
#   8b. With --yes on macOS: prebuild native Glass companions
#   9. Runs agent-do --health
#  10. Registers the hooks in Claude settings.json (or prints the snippet)
#  11. Registers Codex and Cursor hooks (or prints their snippets)
#  11b. Registers the Antigravity hook in ~/.gemini/config/hooks.json (or prints
#       the entry) if the Antigravity install ran
#  12. Saves reference snippets and configures login/interactive zsh PATH
#
# Usage:
#   ./install.sh                  # Install (asks before touching settings.json)
#   ./install.sh --yes            # Non-interactive build of Node, Playwright, and Rust toolchains
#   ./install.sh --lazy-browsers  # Defer Node/Playwright browser download until first browser launch
#   ./install.sh --python <path>  # Pin an explicit Python 3.10+ interpreter instead of .venv
#   ./install.sh --register-hooks # Install and register hooks without asking
#   ./install.sh --print-only     # Print references without installing configuration
#   ./install.sh --codex          # Force Codex install even without ~/.codex/
#   ./install.sh --no-codex       # Skip Codex install even when ~/.codex/ exists
#   ./install.sh --droid-only     # Install and register only Factory Droid hooks
#   ./install.sh --cursor-only    # Install and register only native Cursor hooks
#   ./install.sh --amp-only       # Install only the Amp adapter and plugin
#   ./install.sh --droid / --no-droid # Force or skip Droid hooks
#   ./install.sh --amp / --no-amp # Force or skip Amp plugin
#   ./install.sh --cursor         # Force Cursor install even without ~/.cursor/
#   ./install.sh --no-cursor      # Skip Cursor install even when ~/.cursor/ exists
#   ./install.sh --antigravity    # Force the Antigravity CLI hook install even without agy
#   ./install.sh --no-antigravity # Skip it even when agy is installed
#   ./install.sh --antigravity-retire-legacy
#                                 # With --register-hooks: also switch off ("enabled": false) the
#                                 # older legacy session-bridge entry, which speaks for the same
#                                 # session a second time. Deletes nothing; never the default
#   ./install.sh --antigravity-only [--register-hooks] [--antigravity-retire-legacy]
#                                 # Only the Antigravity CLI hook: its wrapper, agent-do's trust record
#                                 # and the one entry in ~/.gemini/config/hooks.json. Nothing of Claude,
#                                 # Codex or Cursor is written, no package is installed, nothing is built
#   ./install.sh --opencode       # Force the OpenCode plugin install even when OpenCode is not found
#   ./install.sh --no-opencode    # Skip it even when OpenCode is installed
#   ./install.sh --opencode-only  # Only the OpenCode adapter and plugin; nothing else is written or built
#   ./install.sh --uninstall      # Remove symlink + hooks + settings.json entries (Claude, Codex, Cursor, Antigravity and OpenCode)

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/bash-runtime.sh
source "$REPO_DIR/lib/bash-runtime.sh"
agent_do_ensure_supported_bash "$REPO_DIR/install.sh" "$@" || exit $?

SYMLINK_DIR="$HOME/.local/bin"
SYMLINK_PATH="$SYMLINK_DIR/agent-do"
AGENT_DO_HOME="${AGENT_DO_HOME:-$HOME/.agent-do}"
SNIPPETS_DIR="$AGENT_DO_HOME/snippets"
AGENT_DO_SHELL_RC_DIR="${AGENT_DO_SHELL_RC_DIR:-${ZDOTDIR:-$HOME}}"
AGENT_DO_NO_SHELL_RC="${AGENT_DO_NO_SHELL_RC:-0}"
PYTHON_PIN_PATH="$AGENT_DO_HOME/python-path"
CLAUDE_HOOKS_DIR="$HOME/.claude/hooks"
CLAUDE_SETTINGS_PATH="${CLAUDE_SETTINGS_PATH:-$HOME/.claude/settings.json}"
CODEX_HOOKS_DIR="${CODEX_HOOKS_DIR:-$HOME/.codex/hooks}"
CODEX_HOOKS_JSON="${CODEX_HOOKS_JSON:-$HOME/.codex/hooks.json}"
FACTORY_DIR="${FACTORY_DIR:-$HOME/.factory}"
FACTORY_INDEX_PATH="$FACTORY_DIR/agent-do-index.yaml"
HOOKS_DIR="$REPO_DIR/hooks"
CODEX_HOOKS_SRC="$HOOKS_DIR/codex"
CURSOR_HOOKS_DIR="$HOME/.cursor/hooks"
CURSOR_HOOKS_JSON="${CURSOR_HOOKS_JSON:-$HOME/.cursor/hooks.json}"
CURSOR_HOOKS_SRC="$HOOKS_DIR/cursor"
DROID_HOOKS_SRC="$HOOKS_DIR/droid"
DROID_HOOKS_DIR="$AGENT_DO_HOME/hooks/droid"
DROID_SETTINGS_PATH="$FACTORY_DIR/settings.json"
DROID_DETECTED="no"
if [ -d "$FACTORY_DIR" ] || command -v droid >/dev/null 2>&1; then
    DROID_DETECTED="yes"
fi
AMP_HOOKS_SRC="$HOOKS_DIR/amp"
AMP_HOOKS_DIR="$AGENT_DO_HOME/hooks/amp"
AMP_PLUGIN="${XDG_CONFIG_HOME:-$HOME/.config}/amp/plugins/agent-do.ts"
CURSOR_HOOK_FILES=(
    "cursor_compat.py"
    "agent-do-session-start.py"
    "agent-do-prompt-router.py"
    "agent-do-pretooluse-check.py"
    "agent-do-posttooluse.py"
    "agent-do-stop-gate.py"
)
CURSOR_RETIRED_FILES=(
    "agent-do-touch-ledger.py"
    "agent-do-design-check.py"
    "agent-do-design-stop-gate.py"
    "agent-do-prose-lint.py"
    "agent-do-prose-stop-gate.py"
    "agent-do-hygiene-stop-gate.py"
)
# The Antigravity CLI (agy). Its hook wrapper lives under agent-do's own home;
# only the one named registration goes into Antigravity's config
# (https://antigravity.google/docs/hooks/: the CLI's global hooks file).
ANTIGRAVITY_HOOKS_SRC="$HOOKS_DIR/antigravity"
ANTIGRAVITY_HOOKS_DIR="$AGENT_DO_HOME/hooks/antigravity"
ANTIGRAVITY_HOOK_NAME="agent-do-antigravity-hook.py"
ANTIGRAVITY_HOOKS_JSON="${AGENT_DO_ANTIGRAVITY_HOOKS_JSON:-$HOME/.gemini/config/hooks.json}"
# OpenCode 2.x loads every file in the plugins folder of its config directory.
# OPENCODE_CONFIG_DIR replaces that directory, it does not add one.
OPENCODE_HOOKS_SRC="$HOOKS_DIR/opencode"
OPENCODE_HOOKS_DIR="$AGENT_DO_HOME/hooks/opencode"
OPENCODE_HOOK_NAME="agent-do-opencode-hook.py"
OPENCODE_CONFIG_HOME="${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/opencode}"
OPENCODE_PLUGIN="$OPENCODE_CONFIG_HOME/plugins/agent-do.ts"
# First line of every copy this installer wrote; anything else is not ours.
OPENCODE_PLUGIN_STAMP="// agent-do-opencode-plugin "

# Decide whether to install Codex hooks. Default: auto (yes if ~/.codex/ exists).
INSTALL_CODEX="auto"
# Decide whether to register hooks in settings.json. Default: ask (print-only if
# stdin is not a terminal, so piped installs never modify settings unasked).
REGISTER_HOOKS="ask"
PRINT_ONLY="no"
INSTALL_CURSOR="auto"
INSTALL_DROID="auto"
INSTALL_AMP="auto"
NATIVE_ONLY=""
# Default: auto (yes if the Antigravity CLI or its state directory is present).
INSTALL_ANTIGRAVITY="auto"
# Switching off another entry in the user's hooks file is never a default: it
# is asked for by name (--antigravity-retire-legacy).
RETIRE_ANTIGRAVITY_LEGACY="no"
# Only the Antigravity hook, and none of the rest of an install: for a machine
# whose other hooks are installed and in use, where rewriting them is not
# wanted (--antigravity-only).
ANTIGRAVITY_ONLY="no"
antigravity_registered="no"
# Set when an Antigravity step did not do what was asked. The full install
# warns and goes on, as it does for every optional part; --antigravity-only
# exits 1.
antigravity_trouble="no"
# Default: auto (yes if OpenCode 2.x or its config directory is present).
INSTALL_OPENCODE="auto"
OPENCODE_ONLY="no"
EXPLICIT_PYTHON_ARG=""
AUTO_BUILD_DEPS="no"
LAZY_BROWSERS="no"
if [[ "${CI:-}" == "true" || "${CI:-}" == "1" ]]; then
    AUTO_BUILD_DEPS="yes"
fi
while [[ $# -gt 0 ]]; do
    case "$1" in
        --codex)          INSTALL_CODEX="yes" ;;
        --no-codex)       INSTALL_CODEX="no"  ;;
        --droid) INSTALL_DROID="yes" ;;
        --no-droid) INSTALL_DROID="no" ;;
        --amp) INSTALL_AMP="yes" ;;
        --no-amp) INSTALL_AMP="no" ;;
        --droid-only|--cursor-only|--amp-only)
            NATIVE_ONLY="${1#--}"; NATIVE_ONLY="${NATIVE_ONLY%-only}" ;;
        --cursor)         INSTALL_CURSOR="yes" ;;
        --no-cursor)      INSTALL_CURSOR="no"  ;;
        --antigravity)    INSTALL_ANTIGRAVITY="yes" ;;
        --no-antigravity) INSTALL_ANTIGRAVITY="no"  ;;
        --antigravity-retire-legacy) RETIRE_ANTIGRAVITY_LEGACY="yes" ;;
        --antigravity-only) ANTIGRAVITY_ONLY="yes"; INSTALL_ANTIGRAVITY="yes" ;;
        --opencode)       INSTALL_OPENCODE="yes" ;;
        --no-opencode)    INSTALL_OPENCODE="no"  ;;
        --opencode-only)  OPENCODE_ONLY="yes"; INSTALL_OPENCODE="yes" ;;
        --register-hooks) REGISTER_HOOKS="yes" ;;
        --print-only)     PRINT_ONLY="yes"; REGISTER_HOOKS="no" ;;
        --yes|-y)         AUTO_BUILD_DEPS="yes" ;;
        --lazy-browsers)  LAZY_BROWSERS="yes" ;;
        --python)
            shift
            EXPLICIT_PYTHON_ARG="${1:-}"
            ;;
        --python=*)
            EXPLICIT_PYTHON_ARG="${1#--python=}"
            ;;
        --uninstall)
            DO_UNINSTALL="yes"
            ;;
    esac
    shift
done

# Colors (skip if not a terminal)
if [ -t 1 ]; then
    GREEN='\033[0;32m'
    YELLOW='\033[1;33m'
    RED='\033[0;31m'
    BLUE='\033[0;34m'
    BOLD='\033[1m'
    NC='\033[0m'
else
    GREEN='' YELLOW='' RED='' BLUE='' BOLD='' NC=''
fi

info()  { echo -e "${GREEN}✓${NC} $*"; }
warn()  { echo -e "${YELLOW}⚠${NC} $*"; }
err()   { echo -e "${RED}✗${NC} $*"; }
step()  { echo -e "\n${BOLD}${BLUE}→${NC} ${BOLD}$*${NC}"; }

# Print a path the way a person writes it: ~/x for anything under $HOME.
display_path() { case "$1" in "$HOME"/*) echo "~${1#"$HOME"}" ;; *) echo "$1" ;; esac; }

# ─── The registered hook set ─────────────────────────────────────────────────
#
# One source of truth for what agent-do registers in Claude's settings.json.
# The merge, the printed snippet, and the uninstall sweep all read this array,
# so the three can never drift apart.
#
# Format: event | matcher | installed-hook-name | timeout-seconds
# An empty matcher means "every invocation of this event", which is how Claude
# Code's own settings.json spells it.
#
# A matcher is a regex and may itself contain `|` (Edit|Write). Both parsers
# below therefore read the fields from the ends — first field, then last two —
# instead of splitting left to right. One spec row per hook is not a style
# choice: the merge dedupes on (event, command) across every matcher, so a hook
# split into two rows would register only its first matcher and silently never
# fire on the second.
CLAUDE_SETTINGS_SPECS=(
    "SessionStart||agent-do-session-start.sh|10"
    "UserPromptSubmit||agent-do-prompt-router.py|10"
    "UserPromptSubmit||agent-do-correction-keys.py|10"
    "UserPromptSubmit||agent-do-now-stamp.py|10"
    "UserPromptSubmit||agent-do-coord-doorbell.py|5"
    "UserPromptSubmit||agent-do-prose-lint.py|5"
    "UserPromptSubmit||agent-do-touch-ledger.py|5"
    "PreToolUse||agent-do-touch-ledger.py|5"
    "Stop||agent-do-coord-doorbell.py|5"
    "Stop||agent-do-design-stop-gate.py|5"
    "Stop||agent-do-prose-stop-gate.py|30"
    "Stop||agent-do-hygiene-stop-gate.py|30"
    "PreToolUse|Bash|Agent|Task|agent-do-pretooluse-check.py|5"
    "UserPromptSubmit||agent-do-zpc-trigger.py|10"
    "PreToolUse|Bash|Read|Edit|Write|MultiEdit|agent-do-zpc-trigger.py|5"
    "SessionEnd||agent-do-coord-stop.sh|10"
    "PostToolUse|ExitPlanMode|agent-do-zpc-position-nudge.sh|5"
    "PostToolUse|Edit|Write|agent-do-quantity-check.py|5"
    "PostToolUse|Edit|Write|MultiEdit|Bash|agent-do-prose-lint.py|10"
    "PostToolUse||agent-do-touch-ledger.py|5"
    "PostToolUse|Edit|Write|MultiEdit|agent-do-design-check.py|5"
    "UserPromptSubmit||agent-do-pulse-record.sh|5"
    "PreToolUse||agent-do-pulse-record.sh|5"
    "PostToolUse||agent-do-pulse-record.sh|5"
    "Notification||agent-do-pulse-record.sh|5"
    "Stop||agent-do-pulse-record.sh|5"
    "StopFailure||agent-do-pulse-record.sh|5"
    "SessionEnd||agent-do-pulse-record.sh|5"
)

# Emit the spec as event|matcher|command|timeout, with the command spelled the
# way settings.json wants it: `~/.claude/hooks/x` for a stock install, an
# absolute path when the hooks directory has been relocated.
claude_settings_stream() {
    local spec event matcher name timeout command rest
    for spec in "${CLAUDE_SETTINGS_SPECS[@]}"; do
        # Read from the ends: event is the first field, timeout the last, name
        # the one before it, and whatever remains in the middle is the matcher,
        # `|` and all.
        event="${spec%%|*}"
        rest="${spec#*|}"
        timeout="${rest##*|}"
        rest="${rest%|*}"
        name="${rest##*|}"
        matcher="${rest%|*}"
        if [ "$CLAUDE_HOOKS_DIR" = "$HOME/.claude/hooks" ]; then
            command="~/.claude/hooks/$name"
        else
            command="$CLAUDE_HOOKS_DIR/$name"
        fi
        printf '%s|%s|%s|%s\n' "$event" "$matcher" "$command" "$timeout"
    done
}

# Merge modes:
#   print  — write the settings.json snippet to stdout, touch nothing
#   apply  — add any missing registration to $CLAUDE_SETTINGS_PATH
#   remove — strip exactly the registrations this installer owns
#
# apply and remove are idempotent by construction: they compute the additions
# or removals first and return without writing when the set is empty, so a
# second run leaves the file byte-identical. Every write is preceded by a
# timestamped backup, and unrelated hooks and settings keys are never touched.
claude_settings_merge() {
    settings_hooks_merge "$1" "$CLAUDE_SETTINGS_PATH" "$(claude_settings_stream)"
}

# The shipped template is the canonical Codex registration spec. Relocation
# changes only the installed directory, retaining each command's interpreter.
codex_hooks_stream() {
    python3 - "$CODEX_HOOKS_SRC/hooks.json.example" "$CODEX_HOOKS_DIR" <<'PYSPECS'
import json
import sys
from pathlib import Path

source, directory = sys.argv[1:]
stock = "~/.codex/hooks"
if Path(directory) == Path.home() / ".codex/hooks":
    directory = stock
for event, groups in json.loads(Path(source).read_text())["hooks"].items():
    for group in groups:
        for entry in group["hooks"]:
            command = entry["command"].replace(stock + "/", directory + "/", 1)
            print(f"{event}|{group.get('matcher', '')}|{command}|{entry['timeout']}")
PYSPECS
}

codex_hooks_merge() {
    local specs
    specs="$(codex_hooks_stream)" || return $?
    settings_hooks_merge "$1" "$CODEX_HOOKS_JSON" "$specs"
}

# Cursor has flat event arrays, unlike Claude and Codex's matcher groups.
# Print, registration, upgrades and removal all use its shipped template.
cursor_hooks_merge() {
    python3 - "$1" "$CURSOR_HOOKS_JSON" "$CURSOR_HOOKS_SRC/hooks.json.example" "$CURSOR_HOOKS_DIR" <<'PYCURSOR'
import copy
import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path

mode, filename, source, directory = sys.argv[1:]
target = Path(filename).expanduser()
template = json.loads(Path(source).read_text())
spec = {"version": 1, "hooks": template["hooks"]}
owned = {
    "agent-do-touch-ledger.py", "agent-do-design-check.py",
    "agent-do-design-stop-gate.py", "agent-do-prose-lint.py",
    "agent-do-prose-stop-gate.py", "agent-do-hygiene-stop-gate.py",
}
for entries in spec["hooks"].values():
    for entry in entries:
        argv = shlex.split(entry["command"])
        name = Path(argv[1]).name
        owned.add(name)
        argv[1] = str(Path(directory) / name)
        entry["command"] = shlex.join(argv)

def fail(message):
    sys.stderr.write(f"{target}: {message}; refusing to write\n")
    raise SystemExit(3)

def is_ours(entry):
    try:
        argv = shlex.split(entry.get("command", ""))
    except ValueError:
        return False
    if argv and Path(argv[0]).name in ("python", "python3"):
        argv = argv[1:]
        while argv and argv[0] in ("-u", "-B"):
            argv = argv[1:]
    return bool(argv) and Path(argv[0]).name in owned

if mode == "print":
    print(json.dumps(spec, indent=2))
    raise SystemExit(0)
if mode not in ("apply", "remove"):
    fail(f"unknown mode {mode}")
if not target.exists() and mode == "remove":
    print("NOCHANGE|nothing to remove")
    raise SystemExit(0)
raw = target.read_text() if target.exists() else ""
try:
    data = json.loads(raw) if raw.strip() else {}
except ValueError as exc:
    fail(f"invalid JSON ({exc})")
if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
    fail("expected an object with a hooks object")
if "version" in data and (type(data["version"]) is not int or data["version"] != 1):
    fail("unsupported Cursor hooks version")
before = copy.deepcopy(data)
hooks = data.get("hooks", {})
for event, entries in list(hooks.items()):
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) or not isinstance(entry.get("command", ""), str)
        for entry in entries
    ):
        fail(f"hooks.{event} must be an array of hook objects")
    remaining = [entry for entry in entries if not is_ours(entry)]
    if remaining != entries:
        if remaining or (mode == "apply" and event in spec["hooks"]):
            hooks[event] = remaining
        else:
            del hooks[event]
if mode == "apply":
    data["version"] = 1
    data["hooks"] = hooks
    for event, entries in spec["hooks"].items():
        hooks.setdefault(event, []).extend(entries)
if data == before:
    print("NOCHANGE|already in the desired state")
    raise SystemExit(0)
if raw.strip():
    backup = target.with_name(f"{target.name}.bak.{time.time_ns()}")
    shutil.copy2(target, backup)
    print(f"BACKUP|{backup}")
target.parent.mkdir(parents=True, exist_ok=True)
pending = target.with_name(f"{target.name}.tmp.{os.getpid()}")
try:
    pending.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    if target.exists():
        shutil.copymode(target, pending)
    os.replace(pending, target)
finally:
    if pending.exists():
        pending.unlink()
print(f"WROTE|{target}")
PYCURSOR
}

# Only fenced installer-owned lines are changed; all other shell setup stays.
shell_path_configure() {
    [ "$AGENT_DO_NO_SHELL_RC" != "1" ] || return 0
    python3 - "$1" "$AGENT_DO_SHELL_RC_DIR" "${SHELL:-}" <<'PYSHELL'
import os
import shutil
import sys
from pathlib import Path

mode, directory, shell = sys.argv[1:]
start, end = "# >>> agent-do PATH >>>", "# <<< agent-do PATH <<<"
block = '''# >>> agent-do PATH >>>
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
# <<< agent-do PATH <<<
'''
changes = []
for name in (".zprofile", ".zshrc"):
    path = Path(directory) / name
    if not path.exists() and (mode == "remove" or (name == ".zshrc" and Path(shell).name != "zsh")):
        continue
    # Keep a user's symlink and the permissions of its target.
    path = path.resolve()
    original = path.read_text() if path.exists() else ""
    result, inside, inserted = [], False, False
    for line in original.splitlines(keepends=True):
        marker = line.rstrip("\r\n")
        if marker == start:
            if inside:
                raise SystemExit(f"{path}: nested agent-do PATH fence; refusing to write")
            inside = True
            if mode == "apply" and not inserted:
                result.append(block)
                inserted = True
        elif marker == end:
            if not inside:
                raise SystemExit(f"{path}: unmatched agent-do PATH fence; refusing to write")
            inside = False
        elif not inside:
            result.append(line)
    if inside:
        raise SystemExit(f"{path}: unterminated agent-do PATH fence; refusing to write")
    updated = "".join(result)
    if mode == "apply" and not inserted:
        updated += ("\n" if updated and not updated.endswith("\n") else "") + block
    if updated != original:
        changes.append((path, updated))
# Validate both files before touching either one.
for path, updated in changes:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        pending.write_text(updated)
        if path.exists():
            shutil.copymode(path, pending)
        os.replace(pending, path)
    finally:
        if pending.exists():
            pending.unlink()
    print(f"Updated {path}")
PYSHELL
}

# Shared safety rules for Claude settings.json and Codex hooks.json.
settings_hooks_merge() {
    local mode="$1"
    # The spec travels by environment, not by pipe: `python3 -` reads its own
    # program from stdin, which would swallow anything piped in.
    AGENT_DO_REPLACE_OWNED="${4:-}" \
    AGENT_DO_MERGE_MODE="$mode" \
    AGENT_DO_SETTINGS_PATH="$2" \
    AGENT_DO_MERGE_SPECS="$3" \
    python3 - <<'PYMERGE'
import copy
import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path

mode = os.environ.get("AGENT_DO_MERGE_MODE", "print")
target = Path(os.environ.get("AGENT_DO_SETTINGS_PATH", "")).expanduser()

specs = []
for line in os.environ.get("AGENT_DO_MERGE_SPECS", "").splitlines():
    if not line.strip():
        continue
    # Read from the ends, because a matcher is a regex and may contain `|`.
    event, remainder = line.split("|", 1)
    remainder, timeout = remainder.rsplit("|", 1)
    matcher, command = remainder.rsplit("|", 1)
    specs.append((event, matcher, command, int(timeout)))

if not specs:
    sys.stderr.write("no hook specs supplied; refusing to touch settings\n")
    raise SystemExit(3)


def hook_entry(command, timeout):
    return {"type": "command", "command": command, "timeout": timeout}


def fail(message):
    sys.stderr.write(message + "\n")
    raise SystemExit(3)


if mode == "print":
    hooks = {}
    for event, matcher, command, timeout in specs:
        groups = hooks.setdefault(event, [])
        for group in groups:
            if group["matcher"] == matcher:
                group["hooks"].append(hook_entry(command, timeout))
                break
        else:
            groups.append({"matcher": matcher, "hooks": [hook_entry(command, timeout)]})
    print(json.dumps({"hooks": hooks}, indent=2))
    raise SystemExit(0)

if target.is_file():
    raw = target.read_text()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        fail(f"{target} is not valid JSON ({exc}); refusing to write")
    if not isinstance(data, dict):
        fail(f"{target} is not a JSON object; refusing to write")
elif mode == "remove":
    print("NOCHANGE|nothing to remove")
    raise SystemExit(0)
else:
    data = {}

hooks = data.get("hooks", {})
if not isinstance(hooks, dict):
    fail(f"{target} has a 'hooks' key that is not an object; refusing to write")

before = copy.deepcopy(data)
changed = []
owned = set(os.environ.get("AGENT_DO_REPLACE_OWNED", "").split())
if owned:
    for event, groups in list(hooks.items()):
        if (event == "claudeHooksImported" and type(groups) is bool) or (
            event == "importedClaudeHooks"
            and isinstance(groups, list)
            and all(isinstance(item, str) for item in groups)
        ):
            continue
        if not isinstance(groups, list):
            fail(f"{target}: hooks.{event} must be a list")
        surviving = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                fail(f"{target}: hooks.{event} must contain hook groups")
            remaining = []
            for entry in group["hooks"]:
                if not isinstance(entry, dict):
                    fail(f"{target}: hooks.{event} must contain command objects")
                cmd = entry.get("command")
                if not isinstance(cmd, str):
                    if cmd is None and entry.get("type") == "command":
                        remaining.append(entry)
                        continue
                    fail(f"{target}: hooks.{event} must contain command objects")
                try:
                    argv = shlex.split(cmd)
                except ValueError:
                    argv = []
                if argv and Path(argv[0]).name in ("python", "python3"):
                    argv = argv[1:]
                    while argv and argv[0] in ("-u", "-B"):
                        argv = argv[1:]
                if argv and Path(argv[0]).name in owned:
                    changed.append(cmd)
                else:
                    remaining.append(entry)
            if remaining or not group["hooks"]:
                surviving.append(dict(group, hooks=remaining))
        if surviving or not groups:
            hooks[event] = surviving
        else:
            del hooks[event]

def matcher_tokens(value):
    return {part for part in value.split("|") if part}


if mode == "apply":
    for event, matcher, command, timeout in specs:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            fail(f"{target}: hooks.{event} is not a list; refusing to write")
        # Dedupe on the command across every group of the event, not just the
        # group we would write into. When an earlier install registered this
        # exact command under a narrower strict-subset matcher (e.g. "Bash"
        # before "Bash|Agent|Task"), migrate it in place to the widened matcher
        # while leaving custom user matchers untouched.
        matching_groups = [
            group
            for group in groups
            if isinstance(group, dict)
            and any(
                isinstance(entry, dict) and entry.get("command") == command
                for entry in (group.get("hooks") or [])
            )
        ]
        if matching_groups:
            new_tokens = matcher_tokens(matcher)
            can_widen = bool(new_tokens) and all(
                bool(matcher_tokens(group.get("matcher", "")))
                and matcher_tokens(group.get("matcher", "")) < new_tokens
                for group in matching_groups
            )
            if not can_widen:
                print(f"PRESENT|{event}|{command}")
                continue
            migrated_entry = None
            surviving_groups = []
            for group in groups:
                if group not in matching_groups:
                    surviving_groups.append(group)
                    continue
                entries = group.get("hooks") or []
                remaining = []
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("command") == command:
                        if migrated_entry is None:
                            migrated_entry = dict(entry)
                            migrated_entry.setdefault("type", "command")
                            migrated_entry.setdefault("timeout", timeout)
                    else:
                        remaining.append(entry)
                if remaining:
                    group["hooks"] = remaining
                    surviving_groups.append(group)
            groups = surviving_groups
            entry_to_add = migrated_entry or hook_entry(command, timeout)
            verb = "UPDATED"
        else:
            entry_to_add = hook_entry(command, timeout)
            verb = "ADDED"
        for group in groups:
            if isinstance(group, dict) and group.get("matcher", "") == matcher:
                group.setdefault("hooks", []).append(entry_to_add)
                break
        else:
            groups.append({"matcher": matcher, "hooks": [entry_to_add]})
        hooks[event] = groups
        data["hooks"] = hooks
        changed.append(command)
        print(f"{verb}|{event}|{command}")

elif mode == "remove":
    owned = {(event, command) for event, _matcher, command, _timeout in specs}
    for event, groups in list(hooks.items()):
        if not isinstance(groups, list):
            continue
        surviving_groups = []
        touched_event = False
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                surviving_groups.append(group)
                continue
            entries = group["hooks"]
            ours = [
                entry for entry in entries
                if isinstance(entry, dict) and (event, entry.get("command")) in owned
            ]
            if not ours:
                surviving_groups.append(group)
                continue
            touched_event = True
            for entry in ours:
                changed.append(entry["command"])
                print(f"REMOVED|{event}|{entry['command']}")
            group["hooks"] = [entry for entry in entries if entry not in ours]
            # A group we emptied is ours to drop; a group that was already
            # empty belongs to the user and stays.
            if group["hooks"]:
                surviving_groups.append(group)
        if touched_event:
            if surviving_groups:
                hooks[event] = surviving_groups
            else:
                del hooks[event]
else:
    fail(f"unknown merge mode: {mode}")

if data == before:
    print("NOCHANGE|already in the desired state")
    raise SystemExit(0)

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
tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
if target.is_file():
    shutil.copymode(target, tmp)
os.replace(str(tmp), str(target))
print(f"WROTE|{target}")
PYMERGE
}

# Turn the merge script's machine-readable lines into installer output.
report_settings_merge() {
    local kind field_a field_b
    while IFS='|' read -r kind field_a field_b; do
        case "$kind" in
            ADDED)    info "Registered ${field_a}: ${field_b}" ;;
            UPDATED)  info "Updated registration ${field_a}: ${field_b}" ;;
            REMOVED)  info "Unregistered ${field_a}: ${field_b}" ;;
            PRESENT)  info "Already registered ${field_a}: ${field_b}" ;;
            BACKUP)   info "Backed up settings to ${field_a}" ;;
            WROTE)    info "Updated ${field_a}" ;;
            NOCHANGE) info "No registration change needed (${field_a})" ;;
            UNTRUSTED) info "Removed the Antigravity entry from ${field_a}" ;;
        esac
    done
}

# The Antigravity registration is one named entry in Antigravity's hooks.json.
# The helper owns that entry and nothing else in the file; modes are print,
# apply, remove and status, with the same idempotence and backup rules as the
# Claude merge above. `trust` and `trust-status` concern agent-do's own record
# of where the CLI keeps its state, and never write Antigravity's files.
antigravity_hooks_register() {
    local mode="$1"
    python3 "$ANTIGRAVITY_HOOKS_SRC/agent-do-antigravity-register.py" "$mode" \
        --command "$ANTIGRAVITY_HOOKS_DIR/$ANTIGRAVITY_HOOK_NAME" \
        --hooks-json "$ANTIGRAVITY_HOOKS_JSON" \
        --agent-do-home "$AGENT_DO_HOME"
}

# Say plainly what is and is not in place for the Antigravity hook: the CLI
# itself, the installed wrapper, and the registration.
report_antigravity_status() {
    local kind detail
    while IFS='|' read -r kind detail; do
        case "$kind" in
            AGY)          info "Antigravity CLI found: ${detail}" ;;
            NOAGY)        warn "Antigravity CLI not found (${detail}); the hook is installed but nothing runs it yet" ;;
            NOHOOK)       warn "Hook wrapper missing: ${detail}" ;;
            REGISTERED)   info "Hook registered in ${detail}" ;;
            DISABLED)     warn "Hook registered but switched off (\"enabled\": false) in ${detail}" ;;
            UNREGISTERED) warn "Hook not registered: ${detail}. Antigravity sessions hold no agent-do identity until it is" ;;
            STALE)        warn "Hook registration is out of date: ${detail}" ;;
            INVALID)      warn "Cannot read the hooks file: ${detail}" ;;
            # What a bind rests on (docs/LAUNCH-IDENTITY.md): the code an agy
            # process runs, and where the CLI keeps its presence locks.
            SIGNED)       info "${detail}" ;;
            UNSIGNED)     warn "${detail}; its sessions will hold no agent-do identity" ;;
            NOCODESIGN)   warn "${detail}" ;;
            TRUSTED)      info "Trust record written: ${detail}" ;;
            TRUST)        info "Trust record: ${detail}" ;;
            NOTRUST)      warn "${detail}; run ./install.sh --antigravity once the CLI has been started" ;;
            NOSTATE)      warn "${detail}" ;;
            BADTRUST)     warn "Cannot read the trust record: ${detail}" ;;
            OVERRIDE)     warn "${detail}" ;;
            UNTRUSTED)    info "Removed the Antigravity entry from ${detail}" ;;
            # One voice per session (mn-b62013): another enabled entry that
            # names the session, runs agent-do's hooks or writes external pane
            # state is a second one. The registration is one answer; ready is
            # a session's, and also needs every documented source of hooks for
            # that session's project read or absent, with nothing left open.
            REGISTRATION_OK)     info "Registration in order: ${detail}" ;;
            REGISTRATION_NOT_OK) warn "Registration not in order: ${detail}" ;;
            READY)        info "Ready: ${detail}" ;;
            NOTREADY)     warn "Not ready: ${detail}" ;;
            NOPROJECT)    info "Readiness was not asked for a session: ${detail}" ;;
            UNCOVERED)    warn "A source of hooks was not read: ${detail}" ;;
            CONFLICT)     warn "Another hook entry speaks for the same session: ${detail}. Switch it off with ./install.sh --antigravity --register-hooks --antigravity-retire-legacy" ;;
            DUPLICATE)    warn "This hook is registered a second time: ${detail}. Remove the extra entry" ;;
            # Said, never guessed: an entry status read and could not tell
            # what it runs is neither a second voice nor shown to be clear.
            UNVERIFIED)   warn "Not established what this hook entry runs: ${detail}" ;;
            RETIRED)      info "Switched off: ${detail}" ;;
            WAS)          info "  it ${detail#*|}" ;;
            NOTCARRIED)   warn "  ${detail#*|}" ;;
            BACKUP)       info "Backed up to ${detail}" ;;
            WROTE)        info "Wrote ${detail}" ;;
            NOCHANGE)     info "${detail}" ;;
        esac
    done
}

# The wrapper generators (step 4 says why installed hooks are wrappers). They
# are defined here, before any step runs, so that --antigravity-only has them.
WRAPPER_VERSION="2"
# v2: hooks restructured into hooks/claude/ + hooks/codex/ symmetric dirs.
#     Auto-commit removed from the bundle (it's git automation, not agent-do).

install_py_wrapper() {
    local repo_hook_rel="$1"  # e.g. "hooks/agent-do-prompt-router.py"
    local installed="$2"      # e.g. "$CLAUDE_HOOKS_DIR/agent-do-prompt-router.py"
    local hook_name
    hook_name=$(basename "$installed")
    cat > "$installed" <<WRAPPER
#!/usr/bin/env python3
# agent-do hook wrapper v$WRAPPER_VERSION (managed by install.sh; do not edit).
# Delegates to the canonical hook under the agent-do repo so that future
# \`git pull\` updates flow through without re-running install.sh.
import os
import runpy
import sys
from pathlib import Path


def _resolve_repo():
    env_root = os.environ.get("AGENT_DO_REPO")
    if env_root:
        candidate = Path(env_root).expanduser()
        if candidate.is_dir():
            return candidate
    breadcrumb = Path.home() / ".agent-do" / "install-path"
    if breadcrumb.is_file():
        try:
            candidate = Path(breadcrumb.read_text().strip()).expanduser()
            if candidate.is_dir():
                return candidate
        except OSError:
            pass
    return None


def _maybe_reexec_pinned_python(repo: Path) -> None:
    if os.environ.get("_AGENT_DO_WRAPPER_REEXEC") == "1":
        return
    try:
        import yaml  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    home_dir = Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do")).expanduser()
    candidates = []
    if os.environ.get("AGENT_DO_PYTHON"):
        candidates.append(Path(os.environ["AGENT_DO_PYTHON"]).expanduser())
    for pin in (home_dir / "python-path", Path.home() / ".agent-do" / "python-path"):
        if pin.is_file():
            try:
                raw = pin.read_text(encoding="utf-8").strip()
                if raw:
                    candidates.append(Path(raw).expanduser())
            except OSError:
                pass
    candidates.append(repo / ".venv" / "bin" / "python3")
    current = Path(sys.executable).resolve()
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            try:
                if candidate.resolve() != current:
                    os.environ["_AGENT_DO_WRAPPER_REEXEC"] = "1"
                    os.execv(str(candidate), [str(candidate), *sys.argv])
            except OSError:
                continue


def main():
    repo = _resolve_repo()
    if repo is None:
        sys.stderr.write(
            "[$hook_name wrapper] could not resolve agent-do repo; "
            "set AGENT_DO_REPO or run install.sh\\n"
        )
        return
    hook = repo / "$repo_hook_rel"
    if not hook.is_file():
        sys.stderr.write(f"[$hook_name wrapper] canonical hook missing: {hook}\\n")
        return
    _maybe_reexec_pinned_python(repo)
    sys.path.insert(0, str(repo / "lib"))
    runpy.run_path(str(hook), run_name="__main__")


if __name__ == "__main__":
    main()
WRAPPER
    chmod +x "$installed"
}

install_sh_wrapper() {
    local repo_hook_rel="$1"
    local installed="$2"
    local hook_name
    hook_name=$(basename "$installed")
    cat > "$installed" <<WRAPPER
#!/usr/bin/env bash
# agent-do hook wrapper v$WRAPPER_VERSION (managed by install.sh; do not edit).
# Delegates to the canonical hook under the agent-do repo so that future
# \`git pull\` updates flow through without re-running install.sh.
set -uo pipefail
repo="\${AGENT_DO_REPO:-\$(cat "\$HOME/.agent-do/install-path" 2>/dev/null)}"
if [ -z "\$repo" ] || [ ! -d "\$repo" ]; then
    echo "[$hook_name wrapper] could not resolve agent-do repo; set AGENT_DO_REPO or run install.sh" >&2
    exit 0
fi
canonical="\$repo/$repo_hook_rel"
if [ ! -x "\$canonical" ]; then
    echo "[$hook_name wrapper] canonical hook missing or not executable: \$canonical" >&2
    exit 0
fi
exec "\$canonical" "\$@"
WRAPPER
    chmod +x "$installed"
}

# The Antigravity CLI hook: its wrapper under agent-do's own home, and
# agent-do's record of where the CLI keeps its state. Returns 1 when the hook
# is not in this checkout. Called by the full install (step 3d) and by
# --antigravity-only.
install_antigravity_wrapper() {
    step "Installing the Antigravity CLI hook (wrapper-based)"
    ANTIGRAVITY_HOOK_REL="hooks/antigravity/$ANTIGRAVITY_HOOK_NAME"
    if [ -f "$REPO_DIR/$ANTIGRAVITY_HOOK_REL" ]; then
        mkdir -p "$ANTIGRAVITY_HOOKS_DIR"
        install_py_wrapper "$ANTIGRAVITY_HOOK_REL" "$ANTIGRAVITY_HOOKS_DIR/$ANTIGRAVITY_HOOK_NAME"
        info "Installed Antigravity wrapper: $ANTIGRAVITY_HOOK_NAME → $ANTIGRAVITY_HOOK_REL"
        # agent-do's own record of where the CLI keeps its state. A hook's bind
        # is taken only from a process holding that directory's presence lock
        # for the conversation. This writes nothing of Antigravity's.
        if trust_output=$(antigravity_hooks_register trust); then
            printf '%s\n' "$trust_output" | report_antigravity_status
        else
            warn "Could not write the Antigravity trust record under $AGENT_DO_HOME/manna"
            antigravity_trouble="yes"
        fi
    else
        err "Antigravity hook source not found: $REPO_DIR/$ANTIGRAVITY_HOOK_REL"
        return 1
    fi
}

# OpenCode's version, or nothing when it is not found or will not say.
opencode_version() {
    local candidate
    for candidate in "$(command -v opencode 2>/dev/null || true)" "$HOME/.opencode/bin/opencode" "$HOME/.local/bin/opencode"; do
        if [ -n "$candidate" ] && [ -x "$candidate" ]; then
            "$candidate" --version 2>/dev/null | sed -nE 's/^[^0-9]*([0-9]+\.[0-9]+\.[0-9]+).*/\1/p' | head -n 1
            return 0
        fi
    done
}

opencode_plugin_is_ours() {
    local first=""
    IFS= read -r first < "$OPENCODE_PLUGIN" 2>/dev/null || true
    case "$first" in "$OPENCODE_PLUGIN_STAMP"*) return 0 ;; *) return 1 ;; esac
}

# The OpenCode adapter's wrapper under agent-do's own home, and the plugin
# OpenCode loads, stamped with that wrapper's path. Returns 1, having written
# nothing, when it cannot be installed. Called by the full install (step 3e)
# and by --opencode-only.
install_opencode_plugin() {
    step "Installing the OpenCode plugin"
    local version hook_rel="hooks/opencode/$OPENCODE_HOOK_NAME"
    version="$(opencode_version)"
    case "$version" in
        0.*|1.*)
            err "OpenCode $version is installed; agent-do needs OpenCode 2.0.0 or later (its plugin interface changed)"
            return 1
            ;;
    esac
    if [ ! -f "$REPO_DIR/$hook_rel" ] || [ ! -f "$OPENCODE_HOOKS_SRC/agent-do.ts" ]; then
        err "OpenCode hook sources not found under $OPENCODE_HOOKS_SRC"
        return 1
    fi
    if { [ -e "$OPENCODE_PLUGIN" ] || [ -L "$OPENCODE_PLUGIN" ]; } && ! opencode_plugin_is_ours; then
        err "$OPENCODE_PLUGIN exists and is not agent-do's; move it away and run ./install.sh --opencode-only"
        return 1
    fi
    mkdir -p "$OPENCODE_HOOKS_DIR" "$(dirname "$OPENCODE_PLUGIN")"
    install_py_wrapper "$hook_rel" "$OPENCODE_HOOKS_DIR/$OPENCODE_HOOK_NAME"
    info "Installed OpenCode adapter: $OPENCODE_HOOK_NAME → $hook_rel"
    if ! python3 - "$OPENCODE_HOOKS_SRC/agent-do.ts" "$OPENCODE_PLUGIN" "$OPENCODE_HOOKS_DIR/$OPENCODE_HOOK_NAME" <<'PY'
import json
import os
import sys
from pathlib import Path

source, target, adapter = sys.argv[1:]
blank = 'const STAMPED_ADAPTER = ""\n'
text = Path(source).read_text(encoding="utf-8")
if text.count(blank) != 1:
    sys.exit(f"{source}: no single line to stamp")
# A name OpenCode does not load, so it never reads half a file.
partial = Path(target + ".partial")
partial.write_text(text.replace(blank, f"const STAMPED_ADAPTER = {json.dumps(adapter)}\n"), encoding="utf-8")
os.replace(partial, target)
PY
    then
        err "Could not write $OPENCODE_PLUGIN"
        return 1
    fi
    info "Installed OpenCode plugin: $(display_path "$OPENCODE_PLUGIN")"
}

# Native adapters read this breadcrumb. Refuse a partial install that would
# silently retarget hooks already installed from another checkout.
native_repo_check() {
    if [ -e "$AGENT_DO_HOME/install-path" ] && [ "$(cat "$AGENT_DO_HOME/install-path")" != "$REPO_DIR" ]; then
        err "$AGENT_DO_HOME/install-path names another checkout; run its installer or a full install from here"
        return 1
    fi
}

native_repo_write() {
    mkdir -p "$AGENT_DO_HOME"
    if [ ! -e "$AGENT_DO_HOME/install-path" ]; then
        printf '%s\n' "$REPO_DIR" > "$AGENT_DO_HOME/install-path"
    fi
}

# Validate every destination before copying. Existing copies must match the
# source's identifying header or an older installer's generated wrapper stamp.
install_native_files() {
    local source="$1" destination="$2"
    shift 2
    python3 - "$source" "$destination" "$@" <<'PYNATIVE'
import os
import sys
from pathlib import Path

source, destination = map(Path, sys.argv[1:3])
files = []
for name in sys.argv[3:]:
    src, dst = source / name, destination / name
    content = src.read_bytes()
    if dst.is_symlink():
        sys.exit(f"Refusing to overwrite symlink: {dst}")
    if dst.exists():
        old = dst.read_bytes()
        header = b"\n".join(content.splitlines()[:2])
        wrapper = b"# agent-do hook wrapper v"
        legacy_headers = {
            "agent-do-session-start.py": b'"""Cursor sessionStart hook adapter for agent-do."""',
            "agent-do-prompt-router.py": b'"""Cursor beforeSubmitPrompt hook adapter for agent-do."""',
            "agent-do-pretooluse-check.py": b'"""Cursor preToolUse hook adapter for agent-do shell nudges."""',
            "cursor_compat.py": b"\"\"\"Translate between Cursor hook payloads and agent-do's Claude hook format.\"\"\"",
        }
        legacy = source.name == "cursor" and len(old.splitlines()) > 1 and old.splitlines()[1] == legacy_headers.get(name)
        if not (old.startswith(header) or legacy or wrapper in b"\n".join(old.splitlines()[:2])):
            sys.exit(f"Refusing to overwrite foreign hook: {dst}")
    files.append((dst, content, 0o755 if src.suffix in (".py", ".sh") else 0o644))
for dst, content, mode in files:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or dst.read_bytes() != content:
        pending = dst.with_name(dst.name + f".partial.{os.getpid()}")
        try:
            pending.write_bytes(content)
            pending.chmod(mode)
            os.replace(pending, dst)
        finally:
            pending.unlink(missing_ok=True)
    dst.chmod(mode)
PYNATIVE
}

install_cursor_hooks() {
    native_repo_check || return $?
    install_native_files "$CURSOR_HOOKS_SRC" "$CURSOR_HOOKS_DIR" "${CURSOR_HOOK_FILES[@]}" || return $?
    native_repo_write
    info "Installed six native Cursor hook files"
}

retire_cursor_wrappers() {
    local name path
    for name in "${CURSOR_RETIRED_FILES[@]}"; do
        path="$CURSOR_HOOKS_DIR/$name"
        if [ -f "$path" ] && [ ! -L "$path" ] && head -n 2 "$path" | grep -q '^# agent-do hook wrapper v'; then
            rm "$path"
        fi
    done
}

droid_settings_merge() {
    local specs
    specs=$(python3 - "$DROID_HOOKS_SRC/settings.hooks.example.json" "$DROID_HOOKS_DIR" <<'PYDROID'
import json
import shlex
import sys
from pathlib import Path

template = json.loads(Path(sys.argv[1]).read_text())
for event, groups in template["hooks"].items():
    for group in groups:
        for entry in group["hooks"]:
            argv = shlex.split(entry["command"])
            argv[1] = str(Path(sys.argv[2]) / Path(argv[1]).name)
            print(f'{event}|{group.get("matcher", "")}|{shlex.join(argv)}|{entry["timeout"]}')
PYDROID
    ) || return $?
    settings_hooks_merge "$1" "$DROID_SETTINGS_PATH" "$specs" \
        'agent-do-session-start.py agent-do-session-start.sh agent-do-prompt-router.py agent-do-pretooluse-check.py agent-do-posttooluse.py agent-do-stop-gate.py agent-do-correction-keys.py agent-do-now-stamp.py agent-do-coord-doorbell.py agent-do-coord-stop.sh agent-do-zpc-write-nudge.sh agent-do-zpc-position-nudge.sh agent-do-quantity-check.py agent-do-prose-lint.py agent-do-prose-stop-gate.py agent-do-hygiene-stop-gate.py agent-do-zpc-trigger.py agent-do-touch-ledger.py agent-do-design-check.py agent-do-design-stop-gate.py agent-do-pulse-record.sh'
}

install_droid_hooks() {
    native_repo_check || return $?
    local files=() source output
    for source in "$DROID_HOOKS_SRC"/*; do
        [ -f "$source" ] && files+=("$(basename "$source")")
    done
    install_native_files "$DROID_HOOKS_SRC" "$DROID_HOOKS_DIR" "${files[@]}" || return $?
    native_repo_write
    output=$(droid_settings_merge apply) || return $?
    printf '%s\n' "$output" | report_settings_merge
}

install_amp_plugin() {
    native_repo_check || return $?
    python3 - "$AMP_HOOKS_SRC/agent-do.ts" "$AMP_PLUGIN" "$AMP_HOOKS_DIR/agent-do-amp-hook.py" <<'PYAMP'
import json
import sys
from pathlib import Path

source, target, adapter = map(Path, sys.argv[1:])
text = source.read_text()
blank = 'const STAMPED_ADAPTER = ""\n'
if text.count(blank) != 1:
    sys.exit(f"{source}: no single line to stamp")
if target.is_symlink() or (target.exists() and not target.read_text().startswith('// agent-do-amp-plugin ')):
    sys.exit(f"Refusing to overwrite foreign Amp plugin: {target}")
PYAMP
    # Check the plugin before copying any adapter or writing a breadcrumb.
    local result=$?
    [ "$result" = 0 ] || return "$result"
    install_native_files "$AMP_HOOKS_SRC" "$AMP_HOOKS_DIR" agent-do-amp-hook.py || return $?
    native_repo_write
    python3 - "$AMP_HOOKS_SRC/agent-do.ts" "$AMP_PLUGIN" "$AMP_HOOKS_DIR/agent-do-amp-hook.py" <<'PYAMP'
import json
import os
import sys
from pathlib import Path

source, target, adapter = map(Path, sys.argv[1:])
content = source.read_text().replace('const STAMPED_ADAPTER = ""\n', f'const STAMPED_ADAPTER = {json.dumps(str(adapter))}\n')
if target.exists() and target.read_text() == content:
    raise SystemExit(0)
target.parent.mkdir(parents=True, exist_ok=True)
pending = target.with_name(target.name + f".partial.{os.getpid()}")
try:
    pending.write_text(content)
    os.replace(pending, target)
finally:
    pending.unlink(missing_ok=True)
PYAMP
    info "Installed Amp plugin: $(display_path "$AMP_PLUGIN")"
}

# The registration of the Antigravity hook in hooks.json (or the entry,
# printed), the bridge migration when asked for, and what is in place
# afterwards. Called by the full install (step 9d) and by --antigravity-only.
configure_antigravity_hooks() {
    step "Antigravity hooks.json configuration"
    ANTIGRAVITY_DISPLAY="$(display_path "$ANTIGRAVITY_HOOKS_JSON")"

    print_antigravity_snippet() {
        echo ""
        echo "Add this entry to $ANTIGRAVITY_DISPLAY (a JSON object of named hooks;"
        echo "keep every entry already there):"
        echo ""
        antigravity_hooks_register print
        echo ""
    }

    do_register_antigravity="$REGISTER_HOOKS"
    if [ "$do_register_antigravity" = "ask" ]; then
        if [ -t 0 ]; then
            read -rp "Register the agent-do hook in $ANTIGRAVITY_DISPLAY? [y/N] " answer || answer=""
            if [[ "$answer" =~ ^[Yy] ]]; then do_register_antigravity="yes"; else do_register_antigravity="no"; fi
        else
            do_register_antigravity="no"
            info "Non-interactive shell — not touching $ANTIGRAVITY_DISPLAY (use --register-hooks)"
        fi
    fi

    if [ "$do_register_antigravity" = "yes" ]; then
        if merge_output=$(antigravity_hooks_register apply); then
            printf '%s\n' "$merge_output" | report_settings_merge
            antigravity_registered="yes"
        else
            err "Could not register the hook automatically — falling back to the entry"
            antigravity_trouble="yes"
            print_antigravity_snippet
        fi
    else
        print_antigravity_snippet
    fi

    # The one migration step, and only when asked for by name: the older
    # bridge entry is switched off, never deleted, and only beside a
    # registration that just succeeded. What it also did that agent-do does
    # not take over (a user's personal hooks) is printed, not dropped silently.
    if [ "$RETIRE_ANTIGRAVITY_LEGACY" = "yes" ]; then
        if [ "${antigravity_registered:-no}" = "yes" ]; then
            if retire_output=$(antigravity_hooks_register retire-legacy); then
                printf '%s\n' "$retire_output" | report_antigravity_status
            else
                err "Could not switch off the legacy bridge entry in $ANTIGRAVITY_DISPLAY; nothing was changed"
                antigravity_trouble="yes"
            fi
        else
            warn "--antigravity-retire-legacy does nothing without a registration: add --register-hooks"
        fi
    fi

    # What is actually in place now, whichever path ran. Registering a hook
    # signs nobody in and starts no session: agy uses its own sign-in.
    antigravity_hooks_register status | report_antigravity_status
    antigravity_hooks_register trust-status | report_antigravity_status
    info "Check inside agy with /hooks; a session started before the hook was registered stays unbound until it is restarted or resumed"
    info "agent-do identifies an Antigravity session only when its commands run outside agy's terminal sandbox; see docs/LAUNCH-IDENTITY.md"
}

project_claude_snippet() {
cat << 'CLAUDE_SNIPPET'
## agent-do (Universal Automation CLI)

BEFORE using raw commands (xcrun, adb, osascript, curl for APIs, etc.),
CHECK if agent-do has a tool:

```bash
agent-do <tool> <command> [args...]   # Structured API (AI/scripts)
agent-do -n "what you want"           # Natural language (humans)
agent-do --list                       # List all registered tools
agent-do <tool> --help                # Per-tool help
```

Key tools: vercel, render, supabase, gcp, browse, ios, android, macos, tui, db,
docker, k8s, cloud, ssh, excel, slack, image, video, audio, zpc
CLAUDE_SNIPPET
}

# ─── Uninstall ───────────────────────────────────────────────────────────────

uninstall() {
    step "Uninstalling agent-do"

    # Remove symlink
    if [ -L "$SYMLINK_PATH" ]; then
        rm "$SYMLINK_PATH"
        info "Removed symlink $SYMLINK_PATH"
    else
        warn "No symlink at $SYMLINK_PATH"
    fi

    # Remove breadcrumb
    if [ -f "$AGENT_DO_HOME/install-path" ]; then
        rm "$AGENT_DO_HOME/install-path"
        info "Removed breadcrumb $AGENT_DO_HOME/install-path"
    fi
    if [ -f "$PYTHON_PIN_PATH" ]; then
        rm "$PYTHON_PIN_PATH"
        info "Removed Python runtime pin $PYTHON_PIN_PATH"
    fi

    # Remove only an index carrying this repository's generated marker.
    if [ -f "$FACTORY_INDEX_PATH" ] && grep -q '^# Generated by agent-do/bin/gen-index\.' "$FACTORY_INDEX_PATH"; then
        rm "$FACTORY_INDEX_PATH"
        info "Removed generated index $FACTORY_INDEX_PATH"
    fi

    # Remove Claude hooks that agent-do installs (only those, not personal hooks)
    local hooks=(
        "agent-do-session-start.sh"
        "agent-do-prompt-router.py"
        "agent-do-correction-keys.py"
        "agent-do-now-stamp.py"
        "agent-do-coord-doorbell.py"
        "agent-do-pretooluse-check.py"
        "agent-do-coord-stop.sh"
        "agent-do-zpc-write-nudge.sh"
        "agent-do-zpc-position-nudge.sh"
        "agent-do-quantity-check.py"
        "agent-do-prose-lint.py"
        "agent-do-prose-stop-gate.py"
        "agent-do-hygiene-stop-gate.py"
        "agent-do-zpc-trigger.py"
        "agent-do-touch-ledger.py"
        "agent-do-design-check.py"
        "agent-do-design-stop-gate.py"
        "agent-do-pulse-record.sh"
    )
    for hook in "${hooks[@]}"; do
        if [ -f "$CLAUDE_HOOKS_DIR/$hook" ]; then
            rm "$CLAUDE_HOOKS_DIR/$hook"
            info "Removed hook $CLAUDE_HOOKS_DIR/$hook"
        fi
    done

    # Unregister before removing wrappers so a failed merge leaves hooks usable.
    step "Unregistering hooks from Codex hooks.json"
    local codex_output
    codex_output=$(codex_hooks_merge remove) || return $?
    printf '%s\n' "$codex_output" | report_settings_merge

    # Remove Codex hooks that agent-do installs (only those, not personal hooks)
    local codex_hooks=(
        "agent-do-session-start.py"
        "agent-do-prompt-router.py"
        "agent-do-now-stamp.py"
        "agent-do-coord-doorbell.py"
        "agent-do-pretooluse-check.py"
        "agent-do-zpc-trigger.py"
        "agent-do-touch-ledger.py"
        "agent-do-design-check.py"
        "agent-do-design-stop-gate.py"
        "agent-do-prose-lint.py"
        "agent-do-prose-stop-gate.py"
        "agent-do-hygiene-stop-gate.py"
        "agent-do-pulse-record.sh"
    )
    for hook in "${codex_hooks[@]}"; do
        if [ -f "$CODEX_HOOKS_DIR/$hook" ]; then
            rm "$CODEX_HOOKS_DIR/$hook"
            info "Removed Codex hook $CODEX_HOOKS_DIR/$hook"
        fi
    done

    step "Unregistering hooks from Cursor hooks.json"
    local cursor_output
    cursor_output=$(cursor_hooks_merge remove) || return $?
    printf '%s\n' "$cursor_output" | report_settings_merge

    # Remove Cursor adapters that agent-do installs (only those, not personal hooks)
    local cursor_hooks=(
        "agent-do-session-start.py"
        "agent-do-prompt-router.py"
        "agent-do-pretooluse-check.py"
        "agent-do-posttooluse.py"
        "agent-do-stop-gate.py"
        "agent-do-touch-ledger.py"
        "agent-do-design-check.py"
        "agent-do-design-stop-gate.py"
        "agent-do-prose-lint.py"
        "agent-do-prose-stop-gate.py"
        "agent-do-hygiene-stop-gate.py"
        "cursor_compat.py"
    )
    for hook in "${cursor_hooks[@]}"; do
        if [ -f "$CURSOR_HOOKS_DIR/$hook" ]; then
            # Only remove files that are actually ours (all four carry the
            # agent-do marker); never delete a user's same-named hook.
            if grep -q 'agent-do' "$CURSOR_HOOKS_DIR/$hook" 2>/dev/null; then
                rm "$CURSOR_HOOKS_DIR/$hook"
                info "Removed Cursor adapter $CURSOR_HOOKS_DIR/$hook"
            else
                warn "Skipped $CURSOR_HOOKS_DIR/$hook (no agent-do marker; not ours)"
            fi
        fi
    done

    local droid_output source name
    droid_output=$(droid_settings_merge remove) || return $?
    printf '%s\n' "$droid_output" | report_settings_merge
    for source in "$DROID_HOOKS_SRC"/*; do
        [ -f "$source" ] || continue
        name="$(basename "$source")"
        if [ -f "$DROID_HOOKS_DIR/$name" ] && [ ! -L "$DROID_HOOKS_DIR/$name" ] && cmp -s "$source" "$DROID_HOOKS_DIR/$name"; then
            rm "$DROID_HOOKS_DIR/$name"
        fi
    done
    if [ -f "$AMP_PLUGIN" ] && [ ! -L "$AMP_PLUGIN" ] && head -n 1 "$AMP_PLUGIN" | grep -q '^// agent-do-amp-plugin '; then
        rm "$AMP_PLUGIN"
        if cmp -s "$AMP_HOOKS_SRC/agent-do-amp-hook.py" "$AMP_HOOKS_DIR/agent-do-amp-hook.py" && [ ! -L "$AMP_HOOKS_DIR/agent-do-amp-hook.py" ]; then
            rm "$AMP_HOOKS_DIR/agent-do-amp-hook.py"
        fi
    fi

    # Remove the Antigravity hook wrapper and its one registration entry. The
    # registration goes first for the same reason as Claude's below: an entry
    # naming a command that no longer exists fails on every event.
    if [ -f "$ANTIGRAVITY_HOOKS_SRC/agent-do-antigravity-register.py" ]; then
        local antigravity_output
        if antigravity_output=$(antigravity_hooks_register remove); then
            printf '%s\n' "$antigravity_output" | report_settings_merge
        else
            warn "Could not edit $ANTIGRAVITY_HOOKS_JSON; remove the \"agent-do\" entry by hand"
        fi
    fi
    if [ -f "$ANTIGRAVITY_HOOKS_DIR/$ANTIGRAVITY_HOOK_NAME" ]; then
        rm "$ANTIGRAVITY_HOOKS_DIR/$ANTIGRAVITY_HOOK_NAME"
        info "Removed Antigravity hook $ANTIGRAVITY_HOOKS_DIR/$ANTIGRAVITY_HOOK_NAME"
    fi

    # The OpenCode plugin before the adapter it calls.
    if [ -e "$OPENCODE_PLUGIN" ] || [ -L "$OPENCODE_PLUGIN" ]; then
        if opencode_plugin_is_ours; then
            rm "$OPENCODE_PLUGIN"
            info "Removed OpenCode plugin $OPENCODE_PLUGIN"
        else
            warn "Skipped $OPENCODE_PLUGIN (no agent-do stamp; not ours)"
        fi
    fi
    if [ -f "$OPENCODE_HOOKS_DIR/$OPENCODE_HOOK_NAME" ]; then
        rm "$OPENCODE_HOOKS_DIR/$OPENCODE_HOOK_NAME"
        info "Removed OpenCode adapter $OPENCODE_HOOKS_DIR/$OPENCODE_HOOK_NAME"
    fi

    # Unregister from settings.json. Removing the wrappers without removing the
    # entries would leave Claude Code invoking commands that no longer exist,
    # so the sweep is part of uninstalling, not a reminder to the user. Only
    # the exact command strings this installer writes are removed.
    step "Unregistering hooks from Claude settings.json"
    local merge_output
    if merge_output=$(claude_settings_merge remove); then
        printf '%s\n' "$merge_output" | report_settings_merge
    else
        warn "Could not edit $CLAUDE_SETTINGS_PATH — remove the agent-do hook"
        warn "entries by hand. Search for 'agent-do' in the hooks sections."
    fi

    echo ""
    shell_path_configure remove
    echo ""
    info "Uninstall complete. Repo at $REPO_DIR is untouched."
    exit 0
}

# A preview never registers hooks or writes shell configuration/snippet files,
# even when --register-hooks follows --print-only on the command line.
if [ "$PRINT_ONLY" = "yes" ]; then
    case "$NATIVE_ONLY" in
        droid) droid_settings_merge print; exit 0 ;;
        cursor) cursor_hooks_merge print; exit 0 ;;
        amp) info "Amp plugin: $AMP_PLUGIN; adapter: $AMP_HOOKS_DIR/agent-do-amp-hook.py"; exit 0 ;;
    esac
    step "Claude Code settings.json reference"
    claude_settings_merge print
    if [ "$INSTALL_CURSOR" = "yes" ] || { [ "$INSTALL_CURSOR" = "auto" ] && [ -d "$HOME/.cursor" ]; }; then
        step "Cursor hooks.json reference"
        cursor_hooks_merge print
    fi
    if [ "$INSTALL_CODEX" = "yes" ] || { [ "$INSTALL_CODEX" = "auto" ] && [ -d "$HOME/.codex" ]; }; then
        step "Codex hooks.json reference"
        codex_hooks_merge print
    fi
    if [ "$INSTALL_ANTIGRAVITY" = "yes" ]; then
        antigravity_hooks_register print
    fi
    step "Project CLAUDE.md reference"
    project_claude_snippet
    info "Preview only. No hooks, shell configuration or reference snippets were installed."
    exit 0
fi

if [ "${DO_UNINSTALL:-no}" = "yes" ]; then
    uninstall
fi

# ─── Antigravity only ────────────────────────────────────────────────────────
#
# The Antigravity part of the install below, by the same two functions, and
# nothing else: no symlink, breadcrumb or index, no Claude, Codex or Cursor
# file, no package and no build. The wrapper it writes runs the checkout that
# ~/.agent-do/install-path names, which only a full install writes, so that
# must already name this one. Exits 1 when a step did not do what was asked.
if [ "$ANTIGRAVITY_ONLY" = "yes" ]; then
    echo -e "${BOLD}agent-do installer: the Antigravity CLI hook only${NC}"
    echo "Repo: $REPO_DIR"
    if [ "$(cat "$AGENT_DO_HOME/install-path" 2>/dev/null)" != "$REPO_DIR" ]; then
        err "$AGENT_DO_HOME/install-path does not name this checkout ($REPO_DIR); the wrapper runs the checkout it names. Run the full ./install.sh from here first"
        exit 1
    fi
    install_antigravity_wrapper || exit 1
    configure_antigravity_hooks
    if [ "$antigravity_trouble" = "yes" ]; then
        err "The Antigravity hook is not fully in place; see above"
        exit 1
    fi
    exit 0
fi

# ─── OpenCode only ───────────────────────────────────────────────────────────
#
# The same function as the full install's step, and nothing else. Like the
# Antigravity wrapper, the adapter's runs the checkout install-path names.
if [ "$OPENCODE_ONLY" = "yes" ]; then
    echo -e "${BOLD}agent-do installer: the OpenCode plugin only${NC}"
    echo "Repo: $REPO_DIR"
    if [ "$(cat "$AGENT_DO_HOME/install-path" 2>/dev/null)" != "$REPO_DIR" ]; then
        err "$AGENT_DO_HOME/install-path does not name this checkout ($REPO_DIR); the adapter runs the checkout it names. Run the full ./install.sh from here first"
        exit 1
    fi
    install_opencode_plugin || exit 1
    info "Restart OpenCode to load it"
    exit 0
fi

# Native-only modes never build dependencies or touch other runtimes.
if [ -n "$NATIVE_ONLY" ]; then
    case "$NATIVE_ONLY" in
        cursor)
            install_cursor_hooks
            merge_output=$(cursor_hooks_merge apply)
            retire_cursor_wrappers
            printf '%s\n' "$merge_output" | report_settings_merge
            ;;
        droid) install_droid_hooks ;;
        amp) install_amp_plugin ;;
    esac
    exit 0
fi

# ─── Install ─────────────────────────────────────────────────────────────────

echo -e "${BOLD}agent-do installer${NC}"
echo "Repo: $REPO_DIR"
echo ""

# 1. Symlink into ~/.local/bin
step "Symlinking agent-do into PATH"
mkdir -p "$SYMLINK_DIR"
if [ -L "$SYMLINK_PATH" ]; then
    EXISTING=$(readlink "$SYMLINK_PATH" 2>/dev/null || true)
    if [ "$EXISTING" = "$REPO_DIR/agent-do" ]; then
        info "Symlink already correct: $SYMLINK_PATH → $REPO_DIR/agent-do"
    else
        ln -sf "$REPO_DIR/agent-do" "$SYMLINK_PATH"
        info "Updated symlink: $SYMLINK_PATH → $REPO_DIR/agent-do (was: $EXISTING)"
    fi
elif [ -e "$SYMLINK_PATH" ]; then
    err "$SYMLINK_PATH exists but is not a symlink — skipping (remove it manually)"
else
    ln -s "$REPO_DIR/agent-do" "$SYMLINK_PATH"
    info "Created symlink: $SYMLINK_PATH → $REPO_DIR/agent-do"
fi

# Login shells and interactive zsh sessions need the same guarded PATH entry.
shell_path_configure apply
if ! echo "$PATH" | tr ':' '\n' | grep -qx "$SYMLINK_DIR"; then
    if [ "$AGENT_DO_NO_SHELL_RC" = "1" ]; then
        warn "$SYMLINK_DIR is not in PATH; shell configuration was disabled"
    else
        info "Open a new shell to use $SYMLINK_DIR from the updated shell configuration"
    fi
fi

# 2. Write breadcrumb
step "Writing install-path breadcrumb"
mkdir -p "$AGENT_DO_HOME"
echo "$REPO_DIR" > "$AGENT_DO_HOME/install-path"
info "Wrote $AGENT_DO_HOME/install-path"

# 3. Install the generated discovery cache
step "Installing generated tool index"
mkdir -p "$FACTORY_DIR"
"$REPO_DIR/bin/gen-index" --output "$FACTORY_INDEX_PATH"
info "Generated $FACTORY_INDEX_PATH from registry.yaml"

# 4. Install hooks (wrapper-based, so `git pull` updates flow through)
#
# Installed hooks are thin wrappers that delegate to the canonical files
# under `<repo>/hooks/`. This means:
#   - `git pull` on the repo immediately changes hook behavior on the next
#     event. No re-install needed unless the wrapper itself changes (rare).
#   - Hooks that import from `<repo>/lib/` work correctly because the wrapper
#     resolves the repo root and sets sys.path before delegating.
#   - The wrappers themselves are version-tagged so re-running install.sh
#     refreshes them when the wrapper format changes.
#
# The canonical hook files stay in `hooks/` (Claude defaults) and
# `hooks/codex/` (Codex-specific variants). install.sh writes the
# corresponding wrapper at the installed path.

step "Installing Claude Code hooks (wrapper-based)"
mkdir -p "$CLAUDE_HOOKS_DIR"

# Map: installed-name | source-relative-to-repo | wrapper-kind | requirement
#
# Scope: only hooks that nudge agents toward agent-do tools, manage agent-do
# state, or implement agent-do conventions ship here. Personal productivity
# hooks (screenshot shorthand, prompt annotation, git auto-commit, generic
# OS notifications) belong in your dotfiles, not in the agent-do repo.
#
# `optional` means the canonical hook may legitimately be absent (a checkout
# predating it, a lane still landing it). The wrapper installs anyway: it
# resolves the canonical file at event time and exits 0 when it is missing, so
# an installed-but-unbacked wrapper is inert rather than broken.
CLAUDE_HOOK_SPECS=(
    "agent-do-session-start.sh|hooks/claude/agent-do-session-start.sh|sh|required"
    "agent-do-prompt-router.py|hooks/claude/agent-do-prompt-router.py|py|required"
    "agent-do-correction-keys.py|hooks/claude/agent-do-correction-keys.py|py|required"
    "agent-do-now-stamp.py|hooks/claude/agent-do-now-stamp.py|py|required"
    "agent-do-coord-doorbell.py|hooks/claude/agent-do-coord-doorbell.py|py|required"
    "agent-do-pretooluse-check.py|hooks/claude/agent-do-pretooluse-check.py|py|required"
    "agent-do-coord-stop.sh|hooks/claude/agent-do-coord-stop.sh|sh|required"
    "agent-do-zpc-position-nudge.sh|hooks/claude/agent-do-zpc-position-nudge.sh|sh|optional"
    "agent-do-quantity-check.py|hooks/claude/agent-do-quantity-check.py|py|required"
    "agent-do-prose-lint.py|hooks/claude/agent-do-prose-lint.py|py|required"
    "agent-do-prose-stop-gate.py|hooks/claude/agent-do-prose-stop-gate.py|py|required"
    "agent-do-hygiene-stop-gate.py|hooks/claude/agent-do-hygiene-stop-gate.py|py|required"
    "agent-do-zpc-trigger.py|hooks/claude/agent-do-zpc-trigger.py|py|required"
    "agent-do-touch-ledger.py|hooks/claude/agent-do-touch-ledger.py|py|required"
    "agent-do-design-check.py|hooks/claude/agent-do-design-check.py|py|required"
    "agent-do-design-stop-gate.py|hooks/claude/agent-do-design-stop-gate.py|py|required"
    "agent-do-pulse-record.sh|hooks/claude/agent-do-pulse-record.sh|sh|optional"
)
for spec in "${CLAUDE_HOOK_SPECS[@]}"; do
    IFS='|' read -r name rel kind requirement <<< "$spec"
    src="$REPO_DIR/$rel"
    dst="$CLAUDE_HOOKS_DIR/$name"
    if [ ! -f "$src" ]; then
        if [ "$requirement" = "optional" ]; then
            warn "Hook source not present yet: $rel (installing inert wrapper)"
        else
            err "Hook source not found: $src"
            continue
        fi
    fi
    case "$kind" in
        py) install_py_wrapper "$rel" "$dst" ;;
        sh) install_sh_wrapper "$rel" "$dst" ;;
    esac
    info "Installed Claude wrapper: $name → $rel"
done

# 3b. Optional: Codex hooks (also wrapper-based, same upgrade model)
should_install_codex="no"
case "$INSTALL_CODEX" in
    yes)  should_install_codex="yes" ;;
    auto) [ -d "$HOME/.codex" ] && should_install_codex="yes" ;;
esac

if [ "$should_install_codex" = "yes" ]; then
    step "Installing Codex hooks (wrapper-based)"
    mkdir -p "$CODEX_HOOKS_DIR"

    # The now stamp needs no Codex-side shim: it reads stdin, writes under
    # AGENT_DO_HOME, and imports nothing from the repo, so the canonical Claude
    # hook is already the whole implementation on both runtimes.
    CODEX_HOOK_SPECS=(
        "agent-do-session-start.py|hooks/codex/agent-do-session-start.py|py"
        "agent-do-prompt-router.py|hooks/codex/agent-do-prompt-router.py|py"
        "agent-do-now-stamp.py|hooks/claude/agent-do-now-stamp.py|py"
        "agent-do-coord-doorbell.py|hooks/claude/agent-do-coord-doorbell.py|py"
        "agent-do-pretooluse-check.py|hooks/codex/agent-do-pretooluse-check.py|py"
        "agent-do-zpc-trigger.py|hooks/claude/agent-do-zpc-trigger.py|py"
        "agent-do-touch-ledger.py|hooks/codex/agent-do-touch-ledger.py|py"
        "agent-do-design-check.py|hooks/claude/agent-do-design-check.py|py"
        "agent-do-design-stop-gate.py|hooks/claude/agent-do-design-stop-gate.py|py"
        "agent-do-prose-lint.py|hooks/claude/agent-do-prose-lint.py|py"
        "agent-do-prose-stop-gate.py|hooks/claude/agent-do-prose-stop-gate.py|py"
        "agent-do-hygiene-stop-gate.py|hooks/claude/agent-do-hygiene-stop-gate.py|py"
        "agent-do-pulse-record.sh|hooks/claude/agent-do-pulse-record.sh|sh"
    )
    for spec in "${CODEX_HOOK_SPECS[@]}"; do
        IFS='|' read -r name rel kind <<< "$spec"
        src="$REPO_DIR/$rel"
        dst="$CODEX_HOOKS_DIR/$name"
        if [ ! -f "$src" ]; then
            err "Codex hook source not found: $src"
            continue
        fi
        case "$kind" in
            py) install_py_wrapper "$rel" "$dst" ;;
            sh) install_sh_wrapper "$rel" "$dst" ;;
        esac
        info "Installed Codex wrapper: $name → $rel"
    done

    info "Codex registration template: $CODEX_HOOKS_SRC/hooks.json.example"
    info "Codex registration is configured in step 9b (--register-hooks applies it)"
else
    info "Skipped Codex install (use --codex to force, or install ~/.codex/ first)"
fi

# 3c. Native Cursor and Droid adapters; Amp's native plugin.
should_install_cursor="no"
if [ "$INSTALL_CURSOR" = "yes" ] || { [ "$INSTALL_CURSOR" = "auto" ] && { [ -d "$HOME/.cursor" ] || command -v cursor-agent >/dev/null 2>&1 || command -v agent >/dev/null 2>&1; }; }; then
    install_cursor_hooks
    should_install_cursor="yes"
fi
if [ "$INSTALL_DROID" = "yes" ] || { [ "$INSTALL_DROID" = "auto" ] && [ "$DROID_DETECTED" = "yes" ]; }; then
    install_droid_hooks
fi
if [ "$INSTALL_AMP" = "yes" ] || { [ "$INSTALL_AMP" = "auto" ] && { [ -d "${XDG_CONFIG_HOME:-$HOME/.config}/amp" ] || command -v amp >/dev/null 2>&1; }; }; then
    install_amp_plugin
fi

# 3d. Optional: the Antigravity CLI hook (wrapper-based, same upgrade model).
# One command serves every event; the registration names the event as its
# argument. It binds the conversation agy names on its hooks' stdin to the agy
# process, which is the only way an Antigravity session gets an agent-do
# identity (docs/LAUNCH-IDENTITY.md).
should_install_antigravity="no"
case "$INSTALL_ANTIGRAVITY" in
    yes)  should_install_antigravity="yes" ;;
    auto)
        if command -v agy >/dev/null 2>&1 || [ -x "$HOME/.local/bin/agy" ] || [ -d "$HOME/.gemini/antigravity-cli" ]; then
            should_install_antigravity="yes"
        fi
        ;;
esac

if [ "$should_install_antigravity" = "yes" ]; then
    install_antigravity_wrapper || should_install_antigravity="no"
else
    info "Skipped Antigravity install (use --antigravity to force, or install agy first)"
fi

# 3e. Optional: the OpenCode plugin. The file is agent-do's own, but OpenCode
# loads whatever is in that folder, so writing it is registering it: asked for
# by name (--opencode), or under the same consent as the registrations below.
should_install_opencode="no"
case "$INSTALL_OPENCODE" in
    yes)  should_install_opencode="yes" ;;
    auto)
        opencode_found="$(opencode_version)"
        case "$opencode_found" in
            0.*|1.*) warn "OpenCode $opencode_found found; agent-do's plugin needs 2.0.0 or later" ;;
            "")      [ ! -d "$OPENCODE_CONFIG_HOME" ] || should_install_opencode="yes" ;;
            *)       should_install_opencode="yes" ;;
        esac
        if [ "$should_install_opencode" = "yes" ]; then
            do_register_opencode="$REGISTER_HOOKS"
            if [ "$do_register_opencode" = "ask" ]; then
                do_register_opencode="no"
                if [ -t 0 ]; then
                    read -rp "Install the agent-do plugin at $(display_path "$OPENCODE_PLUGIN")? [y/N] " answer || answer=""
                    if [[ "$answer" =~ ^[Yy] ]]; then do_register_opencode="yes"; fi
                fi
            fi
            if [ "$do_register_opencode" != "yes" ]; then
                should_install_opencode="no"
                info "Not writing $(display_path "$OPENCODE_PLUGIN") (use --opencode or --register-hooks)"
            fi
        else
            info "Skipped OpenCode install (use --opencode to force, or install OpenCode 2.x first)"
        fi
        ;;
esac
if [ "$should_install_opencode" = "yes" ]; then
    install_opencode_plugin || warn "The OpenCode plugin is not installed; the rest of the install goes on"
fi

# 5. Python dependencies (PEP-668 safe managed .venv unless --python / AGENT_DO_PYTHON is pinned)
step "Installing Python dependencies"
PYTHON_BIN=""
REQUESTED_PYTHON="${EXPLICIT_PYTHON_ARG:-${AGENT_DO_PYTHON:-}}"
if [[ -n "$REQUESTED_PYTHON" ]]; then
    PYTHON_BIN="$(command -v "$REQUESTED_PYTHON" 2>/dev/null || true)"
    [[ -z "$PYTHON_BIN" && -x "$REQUESTED_PYTHON" ]] && PYTHON_BIN="$REQUESTED_PYTHON"
    if [[ -z "$PYTHON_BIN" ]] || ! "$PYTHON_BIN" -c \
        'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
        >/dev/null 2>&1; then
        warn "Explicit Python override must name Python 3.10 or newer: $REQUESTED_PYTHON"
        PYTHON_BIN=""
    fi
else
    SEED_PYTHON=""
    for candidate in \
        "$REPO_DIR/.venv/bin/python3" \
        "$REPO_DIR/.venv/bin/python" \
        "$(command -v python3 2>/dev/null || true)" \
        /opt/homebrew/bin/python3 \
        /usr/local/bin/python3 \
        /usr/bin/python3 \
        /home/linuxbrew/.linuxbrew/bin/python3
    do
        [[ -n "$candidate" && -x "$candidate" ]] || continue
        if "$candidate" -c \
            'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
            >/dev/null 2>&1; then
            SEED_PYTHON="$candidate"
            break
        fi
    done
    if [[ -n "$SEED_PYTHON" ]]; then
        VENV_DIR="$REPO_DIR/.venv"
        if [[ ! -x "$VENV_DIR/bin/python3" ]]; then
            if "$SEED_PYTHON" -m venv "$VENV_DIR" >/dev/null 2>&1; then
                info "Created managed virtualenv at $VENV_DIR"
            else
                warn "Could not create $VENV_DIR with $SEED_PYTHON -m venv (install python3-venv if on Debian/Ubuntu)"
            fi
        fi
        if [[ -x "$VENV_DIR/bin/python3" ]]; then
            PYTHON_BIN="$VENV_DIR/bin/python3"
        else
            PYTHON_BIN="$SEED_PYTHON"
        fi
    fi
fi

if [[ -n "$PYTHON_BIN" ]] && \
    "$PYTHON_BIN" -m pip install -r "$REPO_DIR/requirements.txt" --quiet && \
    "$PYTHON_BIN" -c 'import yaml' >/dev/null 2>&1; then
    PYTHON_BIN="$("$PYTHON_BIN" -c 'import sys; print(sys.executable)')"
    export AGENT_DO_PYTHON="$PYTHON_BIN"
    python_pin_pending=""
    if python_pin_pending="$(mktemp "$PYTHON_PIN_PATH.XXXXXX")" && \
        printf '%s\n' "$PYTHON_BIN" > "$python_pin_pending" && \
        mv -f "$python_pin_pending" "$PYTHON_PIN_PATH"; then
        info "Python dependencies installed and runtime pinned: $PYTHON_BIN"
    else
        [[ -n "$python_pin_pending" ]] && rm -f "$python_pin_pending"
        warn "Python dependencies installed, but runtime pin could not be written: $PYTHON_PIN_PATH"
    fi
elif [[ -n "$PYTHON_BIN" ]]; then
    warn "Python dependency install failed. Try: $PYTHON_BIN -m pip install -r requirements.txt"
else
    warn "Python 3.10+ not found. Set AGENT_DO_PYTHON or pass --python <path>"
fi

# 6. Optional: Node.js tools + Playwright headless Chromium
step "Browser tools (agent-browse, agent-unbrowse, chromium-headless-shell)"
if [[ "$LAZY_BROWSERS" == "yes" ]]; then
    info "Deferred to first browser launch (provisions automatically on first agent-do browse/design/glass call)"
elif command -v npm &>/dev/null; then
    do_node_build="$AUTO_BUILD_DEPS"
    if [[ "$do_node_build" != "yes" ]]; then
        # `|| answer=""` keeps an unattended run (stdin at /dev/null) from
        # dying on EOF under `set -e`; pass --yes or CI=true for auto-builds.
        if [[ -t 0 ]]; then
            read -rp "Install Node.js deps and Playwright headless Chromium? [y/N] " answer || answer=""
            [[ "$answer" =~ ^[Yy] ]] && do_node_build="yes"
        fi
    fi
    if [[ "$do_node_build" == "yes" ]]; then
        if (cd "$REPO_DIR/tools/agent-browse" && { [[ -f package-lock.json ]] && npm ci --quiet || npm install --quiet; }); then
            info "agent-browse deps installed"
            if (
                cd "$REPO_DIR/tools/agent-browse"
                pw_ver="$(node -p "require('./node_modules/playwright-core/package.json').version" 2>/dev/null || true)"
                npx -y "playwright@${pw_ver:-latest}" install chromium-headless-shell
            ); then
                info "Playwright chromium-headless-shell installed"
            else
                warn "Playwright chromium-headless-shell install failed"
            fi
        else
            warn "agent-browse npm install failed"
        fi
        if (cd "$REPO_DIR/tools/agent-unbrowse" && { [[ -f package-lock.json ]] && npm ci --quiet || npm install --quiet; }); then
            info "agent-unbrowse deps installed"
        else
            warn "agent-unbrowse npm install failed"
        fi
    else
        info "Skipped (pass --yes or run: cd tools/agent-browse && npm ci && npx playwright install chromium-headless-shell)"
    fi
else
    warn "npm not found — browser tools require Node.js 18+"
fi

# 7. Issue tracker (agent-manna: prebuilt release binary or local Rust build)
step "Issue tracker (agent-manna)"
PREBUILT_MANNA="$REPO_DIR/tools/agent-manna/target/release/manna-core"
manna_prebuilt_fresh="no"
if [[ -x "$PREBUILT_MANNA" ]] && "$PREBUILT_MANNA" --help >/dev/null 2>&1; then
    if ! command -v cargo &>/dev/null; then
        manna_prebuilt_fresh="yes"
    elif [[ -z "$(find "$REPO_DIR/tools/agent-manna/src" "$REPO_DIR/tools/agent-manna/Cargo.toml" -newer "$PREBUILT_MANNA" -print -quit 2>/dev/null || true)" ]]; then
        manna_prebuilt_fresh="yes"
    fi
fi
if [[ "$manna_prebuilt_fresh" == "yes" ]]; then
    info "agent-manna ready (prebuilt)"
elif command -v cargo &>/dev/null; then
    do_rust_build="$AUTO_BUILD_DEPS"
    if [[ "$do_rust_build" != "yes" && -t 0 ]]; then
        read -rp "Build agent-manna (Rust)? [y/N] " answer || answer=""
        [[ "$answer" =~ ^[Yy] ]] && do_rust_build="yes"
    fi
    if [[ "$do_rust_build" == "yes" ]]; then
        (cd "$REPO_DIR/tools/agent-manna" && cargo build --release --quiet) && \
            info "agent-manna built" || warn "cargo build failed"
    else
        info "Skipped (pass --yes or run: cd tools/agent-manna && cargo build --release)"
    fi
else
    warn "cargo not found and no prebuilt manna-core binary present"
fi

# 7b. Native Glass companions (compile only; never launch desktop apps)
if [[ "$AUTO_BUILD_DEPS" == "yes" && "$(uname -s)" == "Darwin" && -n "$PYTHON_BIN" ]] && xcrun --find swiftc &>/dev/null; then
    step "Native Glass companions"
    if "$PYTHON_BIN" - "$REPO_DIR" <<'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path[:0] = [str(root / "tools/agent-design"), str(root / "tools/agent-glass")]
from design_native_bridge import ensure_canvas_glass_binary
from glass_pdf import ensure_pdf_glass_binary

ensure_canvas_glass_binary()
ensure_pdf_glass_binary()
PY
    then
        info "agent-glass native companions ready"
    else
        warn "agent-glass native companion prebuild failed"
    fi
fi

# 8. Health check
step "Running health check"
"$REPO_DIR/agent-do" --health 2>/dev/null || warn "Health check had issues (non-fatal)"

# 9. Register the hooks in settings.json (or print the snippet)
step "Claude Code settings.json configuration"

SETTINGS_DISPLAY="$(display_path "$CLAUDE_SETTINGS_PATH")"

print_settings_snippet() {
    echo ""
    echo "Add the following to $SETTINGS_DISPLAY under the \"hooks\" key:"
    echo "(If you already have hooks entries, merge these into the existing arrays)"
    echo ""
    claude_settings_merge print
    echo ""
    echo "Note: agent-do's Stop entries are coord-doorbell, design-stop-gate, prose-stop-gate, hygiene-stop-gate, and pulse-record (no ZPC write nudge)."
    echo "Auto-commit and other personal turn-end behavior stay yours to"
    echo "register: add your own scripts alongside them under Stop."
    echo ""
}

do_register="$REGISTER_HOOKS"
if [ "$do_register" = "ask" ]; then
    if [ -t 0 ]; then
        read -rp "Register agent-do hooks in $SETTINGS_DISPLAY? [y/N] " answer || answer=""
        if [[ "$answer" =~ ^[Yy] ]]; then do_register="yes"; else do_register="no"; fi
    else
        do_register="no"
        info "Non-interactive shell — not touching settings.json (use --register-hooks)"
    fi
fi

if [ "$do_register" = "yes" ]; then
    if merge_output=$(claude_settings_merge apply); then
        printf '%s\n' "$merge_output" | report_settings_merge
        info "Hooks registered. Restart Claude Code to pick them up."
    else
        err "Could not register hooks automatically — falling back to the snippet"
        print_settings_snippet
    fi
else
    print_settings_snippet
fi

# 9b. Register Codex hooks with the same consent as Claude, or print the spec.
codex_registered="no"
if [ "$should_install_codex" = "yes" ]; then
    step "Codex hooks.json configuration"
    if [ "$do_register" = "yes" ]; then
        merge_output=$(codex_hooks_merge apply) || exit $?
        printf '%s\n' "$merge_output" | report_settings_merge
        codex_registered="yes"
        info "Codex hooks registered. Restart Codex to pick them up."
    else
        echo "Merge the following into $(display_path "$CODEX_HOOKS_JSON"):"
        codex_hooks_merge print
    fi
fi

# 9c. Register Cursor's flat hook arrays with the same consent as Claude.
cursor_registered="no"
if [ "$should_install_cursor" = "yes" ]; then
    step "Cursor hooks.json configuration"
    if [ "$do_register" = "yes" ] && [ "$PRINT_ONLY" != "yes" ]; then
        merge_output=$(cursor_hooks_merge apply) || exit $?
        retire_cursor_wrappers
        printf '%s\n' "$merge_output" | report_settings_merge
        cursor_registered="yes"
        info "Cursor hooks registered. Restart Cursor to pick them up."
    else
        echo "Merge the following into $(display_path "$CURSOR_HOOKS_JSON"):"
        cursor_hooks_merge print
    fi
fi

# 9d. Register the Antigravity hook (or print the entry). Same consent as the
# Claude registration above: --register-hooks applies, --print-only prints, and
# an interactive install asks. Antigravity's hooks.json is shared by its CLI,
# app and IDE, so the installer adds one named entry and leaves the rest.
antigravity_registered="no"
if [ "$should_install_antigravity" = "yes" ]; then
    configure_antigravity_hooks
fi

# Keep references available after terminal output has scrolled away.
mkdir -p "$SNIPPETS_DIR"
claude_settings_merge print > "$SNIPPETS_DIR/claude-settings.json"
cursor_hooks_merge print > "$SNIPPETS_DIR/cursor-hooks.json"
codex_hooks_merge print > "$SNIPPETS_DIR/codex-hooks.json"
project_claude_snippet > "$SNIPPETS_DIR/CLAUDE.md"
if [ "$should_install_antigravity" = "yes" ]; then
    antigravity_hooks_register print > "$SNIPPETS_DIR/antigravity-hooks.json"
fi

# 10. Print CLAUDE.md snippet
step "Project CLAUDE.md snippet"
echo ""
echo "Add the following to your project's CLAUDE.md to teach Claude about agent-do:"
echo ""
project_claude_snippet
echo ""

# Done
echo -e "\n${BOLD}${GREEN}Installation complete!${NC}"
echo ""
echo "Next steps:"
if [ "$do_register" = "yes" ]; then
    echo "  1. Hooks are registered in $SETTINGS_DISPLAY (nothing to merge by hand)"
else
    echo "  1. Merge $(display_path "$SNIPPETS_DIR/claude-settings.json") into $SETTINGS_DISPLAY"
    echo "     (or re-run: ./install.sh --register-hooks)"
fi
if [ "$should_install_cursor" = "yes" ]; then
    if [ "$cursor_registered" = "yes" ]; then
        echo "  1b. Cursor hooks are registered in $(display_path "$CURSOR_HOOKS_JSON") (nothing to merge by hand)"
    else
        echo "  1b. Merge $(display_path "$SNIPPETS_DIR/cursor-hooks.json") into $(display_path "$CURSOR_HOOKS_JSON") (or re-run: ./install.sh --register-hooks)"
    fi
fi
if [ "$should_install_codex" = "yes" ] && [ "$codex_registered" != "yes" ]; then
    echo "  1c. Merge $(display_path "$SNIPPETS_DIR/codex-hooks.json") into $(display_path "$CODEX_HOOKS_JSON")"
fi
if [ "$should_install_antigravity" = "yes" ] && [ "$antigravity_registered" != "yes" ]; then
    echo "  1d. Add $(display_path "$SNIPPETS_DIR/antigravity-hooks.json") to $(display_path "$ANTIGRAVITY_HOOKS_JSON")"
    echo "     (or re-run: ./install.sh --register-hooks)"
fi
echo "  2. Optionally add $(display_path "$SNIPPETS_DIR/CLAUDE.md") to your project's CLAUDE.md"
echo "  3. Restart the harness (Claude Code / Cursor / Codex / agy / OpenCode) to pick up the new hooks"
echo ""
echo "Verify: agent-do --list"

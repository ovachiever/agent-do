#!/usr/bin/env python3
"""
PreToolUse hook: NUDGE about agent-do when raw CLI commands are detected.
Non-blocking — adds context reminder but lets the command through.
Part of the agent-do hook trinity (nudge mode).

To switch to BLOCKING mode, change the output from:
    "additionalContext": nudge
to:
    "permissionDecision": "deny",
    "reason": nudge
"""

# Hooks run under whatever python3 the harness resolves, which on macOS is the
# system 3.9 where `X | None` in an annotation raises at import time. Deferring
# annotations keeps this file loadable there; the repo still targets 3.10+.
from __future__ import annotations

import json
import os
import sys
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse


# The repo copy lives at <repo>/hooks/claude/, so lib/ is two parents up.
# But the INSTALLED copy (~/.claude/hooks/) is not inside the repo, so that
# relative path misses — fall back to AGENT_DO_REPO, the ~/.agent-do install
# breadcrumb, and a PATH-resolved agent-do so registry-backed safety works
# wherever the hook is installed.
def _candidate_lib_dirs() -> list[Path]:
    seen: list[Path] = []

    def add(p: Path) -> None:
        if p not in seen:
            seen.append(p)

    add(Path(__file__).resolve().parent.parent.parent / "lib")
    repo_env = os.environ.get("AGENT_DO_REPO")
    if repo_env:
        add(Path(repo_env) / "lib")
    breadcrumb = Path.home() / ".agent-do" / "install-path"
    try:
        if breadcrumb.exists():
            add(Path(breadcrumb.read_text().strip()) / "lib")
    except Exception:
        pass
    resolved = shutil.which("agent-do")
    if resolved:
        add(Path(resolved).resolve().parent / "lib")
    return seen


for _lib_dir in _candidate_lib_dirs():
    if (_lib_dir / "registry.py").exists():
        sys.path.insert(0, str(_lib_dir))
        break

try:
    from registry import load_registry, find_raw_cli_equivalent, get_tool_readiness
except ModuleNotFoundError:
    load_registry = None
    find_raw_cli_equivalent = None
    get_tool_readiness = None

try:
    from registry import get_tool_contract_attributes
except ModuleNotFoundError:
    get_tool_contract_attributes = None

try:
    from telemetry import record_hook_decision, record_nudge_event
except ModuleNotFoundError:
    record_hook_decision = None
    record_nudge_event = None

# Patterns that have agent-do equivalents — grouped by tool
AGENT_DO_PATTERNS = {
    # === Vercel ===
    r"\bvercel\b": ("vercel", "agent-do vercel"),
    r"\bnpx\s+vercel\b": ("vercel", "agent-do vercel"),
    r"\bcurl\b.*\bapi\.vercel\.com\b": ("vercel", "agent-do vercel"),
    # === Render ===
    r"\brender\s+(services|deploys|deploy)\b": ("render", "agent-do render"),
    r"\bcurl\b.*\bapi\.render\.com\b": ("render", "agent-do render"),
    # === Supabase ===
    r"\bsupabase\b": ("supabase", "agent-do supabase"),
    r"\bnpx\s+supabase\b": ("supabase", "agent-do supabase"),
    r"\bcurl\b.*\bsupabase\.(co|com|io)\b": ("supabase", "agent-do supabase"),
    # === Browser automation ===
    r"\bnpx\s+playwright\b": ("browse", "agent-do browse"),
    r"\bplaywright\s+(test|codegen|install|show-report)\b": (
        "browse",
        "agent-do browse",
    ),
    r"\bpuppeteer\b": ("browse", "agent-do browse"),
    r"\bselenium\b": ("browse", "agent-do browse"),
    # === iOS Simulator ===
    r"\bxcrun\s+simctl\b": ("ios", "agent-do ios"),
    r"\bsimctl\b": ("ios", "agent-do ios"),
    # === Android Emulator ===
    r"\badb\s+(shell|install|uninstall|push|pull|logcat|devices)": (
        "android",
        "agent-do android",
    ),
    r"\bemulator\s": ("android", "agent-do android"),
    # === Desktop GUI ===
    r"\bosascript\b": ("macos", "agent-do macos"),
    r"\bautomator\b": ("macos", "agent-do macos"),
    # === Google Cloud ===
    r"\bgcloud\s+(auth|projects|iam|secrets|run|functions|compute)\b": (
        "gcp",
        "agent-do gcp",
    ),
    r"\bcurl\b.*\bgoogleapis\.com\b": ("gcp", "agent-do gcp"),
    # === Docker ===
    r"\bdocker\s+(ps|logs|exec|run|start|stop|compose)\b": (
        "docker",
        "agent-do docker",
    ),
    # === Kubernetes ===
    r"\bkubectl\s": ("k8s", "agent-do k8s"),
    # === SSH ===
    r"\bssh\s+\S+@": ("ssh", "agent-do ssh"),
    r"\bscp\s": ("ssh", "agent-do ssh"),
    # === Database ===
    r"\bpsql\s": ("db", "agent-do db"),
    r"\bmysql\s": ("db", "agent-do db"),
    # === Cloud ===
    r"\baws\s+(s3|ec2|lambda|iam)\b": ("cloud", "agent-do cloud"),
    r"\baz\s+(vm|storage|webapp)\b": ("cloud", "agent-do cloud"),
    # === Image ===
    r"\b(convert|mogrify|identify)\s.*\.(png|jpg|jpeg|gif|webp)": (
        "image",
        "agent-do image",
    ),
    r"\bffmpeg\b.*\.(png|jpg|jpeg|gif)": ("image", "agent-do image"),
    # === Video ===
    r"\bffmpeg\b.*\.(mp4|mkv|avi|mov|webm)": ("video", "agent-do video"),
    # === Audio ===
    r"\bffmpeg\b.*\.(mp3|wav|ogg|flac|m4a)": ("audio", "agent-do audio"),
    r"\bwhisper\b": ("audio", "agent-do audio"),
}

DOCS_FETCH_PATTERN = re.compile(
    r"\bcurl\b.*\b(llms(?:-full)?\.txt|docs?|documentation|reference|raw\.githubusercontent\.com|github\.com/.+/(?:blob|raw)/)",
    re.IGNORECASE,
)
URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+")

# Skip these entirely — no nudge needed
SKIP_PATTERNS = [
    r"(^|/)agent-do\b",
    r"(^|/)agent-(browse|browser|tui|ios|android|macos|manna|render|vercel|supabase|gcp|zpc)",
    r"^(ls|cat|head|tail|wc|grep|rg|find|which|pwd|cd|echo|printf)\b",
    r"^(mkdir|rm|cp|mv|touch|chmod|chown|ln|stat|file|diff)\b",
    r"^(git|npm|yarn|pnpm|pip|python|node|ruby|cargo|go|make|cmake|just)\b",
    r"^(brew|apt|yum|dnf|pacman)\b",
    r"^(jq|yq|sed|awk|sort|uniq|tee|xargs|tr|cut|paste)\b",
    r"^(curl\s.*localhost|curl\s.*127\.0\.0\.1|curl\s.*\[::1\])",
    r"--help\s*$",
    r"--version\s*$",
]


# Codex now supports `hookSpecificOutput.additionalContext` on PreToolUse
# (May 2026 hooks release). Previous versions of this hook suppressed output
# when AGENT_DO_HOOK_RUNTIME=codex because Codex rejected the field; that
# suppression is now obsolete. The hook emits the nudge regardless of
# runtime. The `is_codex_runtime` helper is preserved for any downstream
# callers that still want to branch on runtime for other reasons.
def is_codex_runtime() -> bool:
    runtime = os.environ.get("AGENT_DO_HOOK_RUNTIME", "").strip().lower()
    if runtime == "codex":
        return True
    if runtime in {"claude", "test"}:
        return False
    return any(
        os.environ.get(key)
        for key in (
            "CODEX_CI",
            "CODEX_THREAD_ID",
            "CODEX_MANAGED_BY_NPM",
        )
    )


def emit_context(nudge: str) -> None:
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": nudge,
        }
    }
    print(json.dumps(output))


# ---------------------------------------------------------------------------
# Session-aware nudge state
# ---------------------------------------------------------------------------
# Three behaviors layered on top of the raw pattern matchers:
#   1. Demonstration suppression — once `agent-do <tool>` (or `agent-<tool>`)
#      has been invoked in this session, suppress further nudges for that
#      tool. The agent has demonstrated it knows the tool exists; repeating
#      the hard nudge is noise.
#   2. Frequency degradation — even without a demonstration, the same tool
#      family won't get the full hard nudge over and over: first occurrence
#      is HARD, second is a FRIENDLY one-liner, third+ is silent. Per session.
#   3. Gap detection — if `agent-do <tool>` was used recently and the agent
#      now ran the raw equivalent, log a gap event. Over time these gaps are
#      the to-do list for what `agent-do <tool>` should add.
#
# State lives at $AGENT_DO_HOME/nudges/session-<sid>.json, keyed off the
# session_id from hook input. Old session files are TTL-cleaned best-effort.

import time

AGENT_DO_HOME = Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do"))
NUDGE_STATE_DIR = AGENT_DO_HOME / "nudges"
NUDGE_STATE_TTL_DAYS = 7
NUDGE_FRIENDLY_AFTER = 1  # after N hard nudges for a tool, degrade to friendly
NUDGE_SILENT_AFTER = 3  # after N total nudges for a tool, suppress entirely
GAP_WINDOW_SECONDS = 300  # raw CLI within this many seconds of agent-do = gap


def _resolve_session_id(input_data: dict) -> str:
    return (
        input_data.get("session_id")
        or os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("CODEX_THREAD_ID")
        or "default"
    )


def _session_state_path(session_id: str) -> Path:
    NUDGE_STATE_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:64]
    return NUDGE_STATE_DIR / f"session-{safe}.json"


def _empty_state() -> dict:
    return {
        "demonstrated": {},
        "nudge_counts": {},
        "last_agent_do_tool": None,
        "gap_events": [],
    }


def _load_session_state(session_id: str) -> dict:
    path = _session_state_path(session_id)
    if not path.exists():
        return _empty_state()
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return _empty_state()
    for key, default in _empty_state().items():
        data.setdefault(key, default)
    return data


def _save_session_state(session_id: str, state: dict) -> None:
    try:
        path = _session_state_path(session_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, path)
    except OSError:
        pass


def _cleanup_old_sessions() -> None:
    """Sweep session files older than TTL. Best-effort; cheap to skip."""
    try:
        if not NUDGE_STATE_DIR.exists():
            return
        cutoff = time.time() - NUDGE_STATE_TTL_DAYS * 86400
        for entry in NUDGE_STATE_DIR.glob("session-*.json"):
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                pass
    except OSError:
        pass


# Match `agent-do <tool>` (dispatcher form) or bare `agent-<tool>` (direct call).
_AGENT_DO_INVOCATION_RE = re.compile(
    r"(?:^|[\s/])agent-do\s+([A-Za-z][A-Za-z0-9_-]+)|"
    r"(?:^|[\s/])agent-([A-Za-z][A-Za-z0-9_-]+)(?=\s|$)"
)


def _verb_safety_note(tool: str, verb: str) -> str | None:
    """Advisory safety heads-up if an agent-do verb is destructive/sensitive.

    Reads the contracts safety surface so the nudge carries truth, not a
    guess. Never blocks — this is nudge mode; the agent stays in control.
    """
    if not verb or load_registry is None or get_tool_contract_attributes is None:
        return None
    try:
        info = (load_registry().get("tools") or {}).get(tool) or {}
    except Exception:
        return None
    attributes = get_tool_contract_attributes(info)
    first = verb.split()[0]
    flags = sorted(
        {
            attr
            for v, attrs in attributes.items()
            if v == verb or v.split()[0] == first
            for attr in attrs
            if attr in ("destructive", "sensitive")
        }
    )
    if not flags:
        return None
    what = " and ".join(flags)
    detail = {
        "destructive": "it can irreversibly remove data",
        "sensitive": "it emits or persists secret material",
    }
    reasons = "; ".join(detail[f] for f in flags)
    return (
        f"Safety: `agent-do {tool} {verb}` is marked {what} in its contract "
        f"({reasons}). Proceeding is allowed — this is a heads-up, not a block."
    )


def _extract_agent_do_invocation(command: str) -> tuple[str | None, str]:
    """Return (tool, verb_or_empty) if command is an agent-do invocation."""
    match = _AGENT_DO_INVOCATION_RE.search(command)
    if not match:
        return None, ""
    tool = match.group(1) or match.group(2)
    if not tool or tool == "do":
        return None, ""
    rest = command[match.end() :].lstrip()
    verb = rest.split()[0] if rest else ""
    if verb.startswith("-"):
        verb = ""
    return tool, verb


def _record_demonstration(state: dict, tool: str, verb: str) -> None:
    now = int(time.time())
    state["demonstrated"][tool] = now
    state["last_agent_do_tool"] = {"tool": tool, "verb": verb, "ts": now}


def _nudge_decision(state: dict, tool: str) -> str:
    """Return one of: hard | friendly | suppress_demonstrated | suppress_frequency."""
    if tool in state.get("demonstrated", {}):
        return "suppress_demonstrated"
    count = state.get("nudge_counts", {}).get(tool, 0)
    if count >= NUDGE_SILENT_AFTER:
        return "suppress_frequency"
    if count >= NUDGE_FRIENDLY_AFTER:
        return "friendly"
    return "hard"


def _record_nudge_emitted(state: dict, tool: str) -> None:
    state["nudge_counts"][tool] = state.get("nudge_counts", {}).get(tool, 0) + 1


def _detect_gap(state: dict, tool: str) -> bool:
    """If agent-do <tool> was invoked within the gap window, log this raw call as a gap."""
    last = state.get("last_agent_do_tool") or {}
    if last.get("tool") != tool:
        return False
    if int(time.time()) - int(last.get("ts", 0)) > GAP_WINDOW_SECONDS:
        return False
    state.setdefault("gap_events", []).append(
        {
            "tool": tool,
            "ts": int(time.time()),
            "agent_do_verb": last.get("verb", ""),
        }
    )
    return True


def _friendly_one_liner(replacement: str, example: str) -> str:
    return (
        f"Reminder: `{replacement}` exists for this; closest call is `{example}`. "
        "(Second occurrence this session; further nudges in this family will fall silent.)"
    )


def _gated_emit(
    state: dict,
    tool: str,
    *,
    hard_text: str,
    friendly_text: str,
    replacement: str,
    example: str,
    base_event: str,
    command: str,
    extra_tools: list[str] | None = None,
) -> None:
    """Decide and (maybe) emit. Records telemetry for every path."""
    decision = _nudge_decision(state, tool)
    gap = _detect_gap(state, tool)
    event = f"{base_event}_{decision}" + ("_gap" if gap else "")

    if record_hook_decision is not None:
        try:
            record_hook_decision(
                "PreToolUse",
                "pretool",
                "emit" if decision in ("hard", "friendly") else "suppress",
                tools=extra_tools or [tool],
                commands=[replacement, example],
                reason=event,
            )
        except Exception:
            pass
    if record_nudge_event is not None:
        try:
            record_nudge_event(
                event,
                "pretool",
                tool=tool,
                tools=extra_tools or [tool],
                commands=[replacement, example],
                replacement=replacement,
                command=command[:240],
            )
        except Exception:
            pass

    if decision in ("suppress_demonstrated", "suppress_frequency"):
        return
    emit_context(friendly_text if decision == "friendly" else hard_text)
    _record_nudge_emitted(state, tool)


def context_fetch_command_for_raw_docs(command: str) -> str:
    match = URL_PATTERN.search(command)
    if not match:
        return "agent-do context fetch <url>"

    url = match.group(0)
    parsed = urlparse(url)
    if (
        re.search(r"/llms(?:-full)?\.txt$", parsed.path, re.IGNORECASE)
        and parsed.netloc
    ):
        return f"agent-do context fetch-llms {parsed.netloc}"
    return f"agent-do context fetch {url}"


SUBAGENT_TOOLS = frozenset(
    {"invoke_subagent", "Agent", "Task", "task", "Subagent", "subagent", "spawn_agent"}
)
READ_ONLY_SUBAGENT_TYPES = frozenset({"research", "explore", "plan"})
NON_WORKER_SUBAGENT_TYPES = frozenset({"image-generator"})
_MANNA_LIFECYCLE_CUSTODY_RE = re.compile(
    r"\b(?:agent-do\s+manna|agent-manna|manna-core)\s+(?:claim|done|submit|abandon)\b",
    re.IGNORECASE,
)
_MANNA_TICKET_REF_RE = re.compile(
    r"\bmn-[0-9a-f]{6}\b|\.handoff/",
    re.IGNORECASE,
)


def _find_project_roots(cwd: Path) -> tuple[Path | None, Path | None]:
    """Return (manna_board_root, coord_agents_json) when cwd belongs to a Manna project."""
    cur = cwd.resolve()
    for candidate in (cur, *cur.parents):
        git_entry = candidate / ".git"
        if git_entry.is_dir():
            board_root = candidate if (candidate / ".manna").is_dir() else None
            for rel in (
                "agent-do/coord-canonical/agents.json",
                "agent-do/coord/agents.json",
            ):
                agents_file = git_entry / rel
                if agents_file.is_file():
                    return board_root, agents_file
            return board_root, None
        if git_entry.is_file():
            try:
                raw = git_entry.read_text(encoding="utf-8").strip()
                if raw.startswith("gitdir:"):
                    gitdir = (candidate / raw.split(":", 1)[1].strip()).resolve()
                    commondir = (
                        (
                            gitdir
                            / (gitdir / "commondir").read_text(encoding="utf-8").strip()
                        ).resolve()
                        if (gitdir / "commondir").is_file()
                        else gitdir
                    )
                    primary = commondir.parent
                    board_root = (
                        primary
                        if (primary / ".manna").is_dir()
                        else (candidate if (candidate / ".manna").is_dir() else None)
                    )
                    for rel in (
                        "agent-do/coord-canonical/agents.json",
                        "agent-do/coord/agents.json",
                    ):
                        agents_file = commondir / rel
                        if agents_file.is_file():
                            return board_root, agents_file
                    return board_root, None
            except OSError:
                pass
        if (candidate / ".manna").is_dir():
            return candidate, None
    return None, None


def _resolve_any_runtime_session_id(input_data: dict) -> str:
    for key in (
        "session_id",
        "sessionId",
        "sessionID",
        "conversationId",
        "conversation_id",
    ):
        val = input_data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for env_key in (
        "AGENT_DO_COORD_SESSION",
        "ANTIGRAVITY_CONVERSATION_ID",
        "CLAUDE_SESSION_ID",
        "CODEX_THREAD_ID",
        "CURSOR_SESSION_ID",
        "OPENCODE_SESSION_ID",
        "DROID_SESSION_ID",
        "AMP_THREAD_ID",
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    return ""


def _session_coord_role(agents_file: Path | None, session_id: str) -> str | None:
    env_home = os.environ.get("AGENT_DO_COORD_HOME", "").strip()
    if env_home and (Path(env_home) / "agents.json").is_file():
        agents_file = Path(env_home) / "agents.json"
    if agents_file is None or not session_id or session_id == "default":
        return None
    try:
        raw = json.loads(agents_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    records = (
        raw.get("agents")
        if isinstance(raw, dict) and isinstance(raw.get("agents"), dict)
        else raw
    )
    if not isinstance(records, dict):
        return None
    compact = re.sub(r"[^A-Za-z0-9]", "", session_id).lower()
    agent_key = f"session-{compact[:12]}" if compact else ""
    for key, rec in records.items():
        if not isinstance(rec, dict):
            continue
        if rec.get("dead") is True or rec.get("stopped") is True:
            continue
        role = rec.get("role")
        if not isinstance(role, str) or not role.strip():
            continue
        manna_session = (
            (rec.get("manna") or {}).get("session")
            if isinstance(rec.get("manna"), dict)
            else ""
        )
        if (
            key == agent_key
            or rec.get("session") == session_id
            or rec.get("identity_raw") == session_id
            or (
                compact
                and isinstance(manna_session, str)
                and manna_session.endswith("-" + compact[:16])
            )
        ):
            return role.strip().lower()
    return None


def _subagent_denial_reason(input_data: dict) -> str | None:
    tool_input = input_data.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    subagent_type = (
        str(
            tool_input.get("TypeName")
            or tool_input.get("subagent_type")
            or tool_input.get("agent")
            or tool_input.get("type")
            or ""
        )
        .strip()
        .lower()
    )
    if subagent_type in NON_WORKER_SUBAGENT_TYPES:
        return None

    cwd_raw = input_data.get("cwd") or os.getcwd()
    cwd = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw else Path.cwd()
    board_root, agents_file = _find_project_roots(cwd)
    if board_root is None:
        return None

    combined_text = " ".join(
        str(tool_input.get(field) or "")
        for field in ("Prompt", "prompt", "description", "Role", "role", "instructions")
    )

    # Law 1: No in-process subagent can hold independent Manna claim/done custody.
    custody_match = _MANNA_LIFECYCLE_CUSTODY_RE.search(combined_text)
    if custody_match:
        return (
            f"Refusing subagent Manna custody command ({custody_match.group(0)}): "
            "in-process subagents share the parent process and cannot hold Manna claims. "
            "Dispatch an isolated cross-lab worker via `agent-do manna dispatch <mn-id>`."
        )

    is_read_only_helper = subagent_type in READ_ONLY_SUBAGENT_TYPES
    session_id = _resolve_any_runtime_session_id(input_data)
    role = _session_coord_role(agents_file, session_id)

    # Law 2: Coord `overseer` Leads are read-only supervisors; they dispatch cross-lab workers,
    # never write-capable in-process subagents (read-only research/Explore discovery stays allowed).
    if role == "overseer" and not is_read_only_helper:
        return (
            "Refusing write-capable subagent launch from a Coord `overseer` Lead in a Manna repository: "
            "overseer Leads dispatch isolated cross-lab workers via `agent-do manna dispatch <mn-id>` "
            "(read-only `research` / `Explore` subagents remain permitted for codebase discovery)."
        )

    # Law 3: Non-builder sessions (e.g., a fresh Lead that has not yet set a Coord role)
    # cannot delegate Manna tickets / .handoff/ work orders to write-capable subagents,
    # while claimed `builder` workers remain free to use read-only or internal helpers in their own lane.
    if role != "builder" and not is_read_only_helper:
        ticket_match = _MANNA_TICKET_REF_RE.search(combined_text)
        if ticket_match:
            token = ticket_match.group(0)
            item_hint = token if token.lower().startswith("mn-") else "<mn-id>"
            return (
                f"Refusing write-capable subagent launch for Manna work ({token}) from a non-builder session: "
                f"seal the handoff and dispatch an isolated cross-lab worker via `agent-do manna dispatch {item_hint}`."
            )
    return None


def main():
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)

    tool_name = input_data.get("tool_name")
    if tool_name in SUBAGENT_TOOLS:
        denial = _subagent_denial_reason(input_data)
        if denial:
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": denial,
                        }
                    }
                )
            )
        sys.exit(0)

    if tool_name != "Bash":
        sys.exit(0)

    command = input_data.get("tool_input", {}).get("command", "").strip()
    if not command:
        sys.exit(0)

    session_id = _resolve_session_id(input_data)
    state = _load_session_state(session_id)
    # Best-effort sweep of old session files (~once per fire is fine)
    _cleanup_old_sessions()

    # Skip known-safe commands. The agent-do invocation case is special: we
    # record it as a demonstration before exiting so future raw nudges in this
    # session can be suppressed.
    for pattern in SKIP_PATTERNS:
        if re.search(pattern, command, re.IGNORECASE):
            tool, verb = _extract_agent_do_invocation(command)
            safety_note = _verb_safety_note(tool, verb) if tool else None
            if tool:
                _record_demonstration(state, tool, verb)
                _save_session_state(session_id, state)
            if record_hook_decision is not None:
                try:
                    record_hook_decision(
                        "PreToolUse",
                        "pretool",
                        "emit" if safety_note else "suppress",
                        reason="agent_do_safety_headsup"
                        if safety_note
                        else ("skip_pattern_demonstration" if tool else "skip_pattern"),
                    )
                except Exception:
                    pass
            if safety_note:
                emit_context(safety_note)
            sys.exit(0)

    # Docs-fetch nudge — gated.
    if DOCS_FETCH_PATTERN.search(command):
        replacement = context_fetch_command_for_raw_docs(command)
        hard_nudge = (
            "HARD NUDGE: `agent-do context` is the native path for fetching and indexing docs/reference content. "
            f"Closest replacement: `{replacement}`. "
            "It stores provenance and freshness metadata so later agents can use `agent-do context retrieve ... --fresh` instead of ad hoc downloaded files. "
            "Proceeding with your raw command is allowed, but agent-do context should be the default choice here."
        )
        friendly = _friendly_one_liner("agent-do context", replacement)
        _gated_emit(
            state,
            "context",
            hard_text=hard_nudge,
            friendly_text=friendly,
            replacement="agent-do context",
            example=replacement,
            base_event="pretool_context_fetch_nudge",
            command=command,
        )
        _save_session_state(session_id, state)
        sys.exit(0)

    # Registry-driven hard nudge — gated.
    if load_registry is not None and find_raw_cli_equivalent is not None:
        registry = load_registry()
        shared_match = find_raw_cli_equivalent(registry, command)
        if shared_match:
            readiness = (
                get_tool_readiness(shared_match["info"]) if get_tool_readiness else {}
            )
            replacement = shared_match["replacement"]
            example = shared_match.get("example") or replacement
            reason = (
                shared_match.get("reason")
                or "agent-do already exposes this workflow with structured output."
            )
            fix = readiness.get("fix")
            note = readiness.get("note")

            hard_nudge = (
                f"HARD NUDGE: `{replacement}` is the native agent-do path for this command family. "
                f"Closest replacement: `{example}`. "
                f"{reason} "
            )
            if fix and note:
                hard_nudge += f"If setup is missing: `{fix}`. {note} "
            elif note:
                hard_nudge += f"{note} "
            hard_nudge += "Proceeding with your raw command is allowed, but agent-do should be the default choice here."

            friendly = _friendly_one_liner(replacement, example)
            _gated_emit(
                state,
                shared_match["tool"],
                hard_text=hard_nudge,
                friendly_text=friendly,
                replacement=replacement,
                example=example,
                base_event="pretool_hard_nudge",
                command=command,
            )
            _save_session_state(session_id, state)
            sys.exit(0)

    # Legacy friendly-reminder patterns — already mild; gate on demonstration
    # + frequency but do not degrade further (friendly_text == hard_text).
    for pattern, (tool, hint) in AGENT_DO_PATTERNS.items():
        if re.search(pattern, command, re.IGNORECASE):
            reminder = (
                f"FRIENDLY REMINDER: `{hint}` exists and is purpose-built for this. "
                f"It returns structured, snapshot-based output optimized for AI agents. "
                f"Run `{hint} --help` for commands. "
                f"Proceeding with your command is fine, but next time prefer agent-do."
            )
            _gated_emit(
                state,
                tool,
                hard_text=reminder,
                friendly_text=reminder,
                replacement=hint,
                example=hint,
                base_event="pretool_legacy_nudge",
                command=command,
            )
            _save_session_state(session_id, state)
            sys.exit(0)

    if record_hook_decision is not None:
        try:
            record_hook_decision(
                "PreToolUse", "pretool", "suppress", reason="no_agent_do_match"
            )
        except Exception:
            pass
    _save_session_state(session_id, state)
    sys.exit(0)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
UserPromptSubmit hook: route prompts to coord requirements or precise agent-do suggestions.

Coord requirements are emitted as hard context, not blocking hook decisions. Tool suggestions
are advisory: exact worker lifecycle imperatives have deterministic routes; other requests
are AI-gated against the full agent-do catalog.
"""

# Hooks run under whatever python3 the harness resolves, which on macOS is the
# system 3.9 where `X | None` in an annotation raises at import time. Deferring
# annotations keeps this file loadable there; the repo still targets 3.10+.
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from shutil import which
from pathlib import Path

HOOK_START = time.monotonic()

# File lives at <repo>/hooks/claude/agent-do-prompt-router.py, so the repo
# root is two parents up and lib/ is its sibling.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "lib"))

from hook_identity import ADAPTER_RUNTIMES, session_environment as identity_environment

try:
    from registry import (
        load_registry,
        get_recommended_entrypoints,
    )
except ModuleNotFoundError:
    load_registry = None
    get_recommended_entrypoints = None

try:
    from telemetry import record_hook_decision, record_nudge_event
except ModuleNotFoundError:
    record_hook_decision = None
    record_nudge_event = None


def _resolve_call_json_model():
    """Lazy import: ai_router pulls in the provider SDK (~0.9s), a cost only
    the AI-routing path should pay — never a run that skips or gates it out.
    The module global stays as an override point (tests stub it there)."""
    if call_json_model is not None:
        return call_json_model
    try:
        from ai_router import call_json_model as fn
    except ModuleNotFoundError:
        return None
    return fn


call_json_model = None

# Intent classification (docs-retrieval, design-work, coord-discussion) is
# routed through the AI classifier in ai_route_prompt(). Keyword-only paths
# were removed because regex cannot distinguish "user wants X done now" from
# "user is discussing X as a topic" or "user is forwarding a handoff that
# describes X." Misfires from those false positives motivated this design.
# Exact, complete Manna lifecycle imperatives are the narrow exception below.
# When the AI router is unavailable, other intent-bound nudges stay silent. State-grounded paths (coord_required,
# needs_completion_check) still fire because they don't require classification.

COMPLETION_DIRECT_WORDS = {
    "continue",
    "cont",
}

COMPLETION_AFFIRMATIONS = {
    "agreed",
    "ok",
    "okay",
    "sure",
    "yep",
    "yes",
}

COMPLETION_STATUS_WORDS = {
    "next",
    "left",
    "else",
}

COMPLETION_STATUS_PATTERNS = [
    r"\bwhere(\s+are)?\s+we\s+at\b",
    r"\bhow('?s|\s+is)\s+it\s+going\b",
    r"\bhow\s+are\s+we\s+doing\b",
]

COMPLETION_CHECK_CONTEXT = """## Completion Check

Before proposing more work, first decide whether the primary goal is already complete.
If it is, stop and label anything else as optional backlog, not required next work.
"""

DESIGN_TOOLKIT_CONTEXT = """## Design Invariant Engine — FIRST ACTION REQUIRED (`DESIGN.md` Missing)

FIRST ACTION REQUIRED: Run `agent-do design init` (or `agent-do design init --explore 3` for net-new screens/redesigns) to lock a human visual archetype, CSS tokens, variable font pairing, and real domain copy in `DESIGN.md` before writing UI code.
- Live route exploration: build real `/proto-1`, `/proto-2`, `/proto-3` routes in the live app, audit all three (`agent-do design audit <base-url> --routes /proto-1,/proto-2,/proto-3`), and promote the human-picked winner via `agent-do design init --lock <1..3>` (deleting the 2 losers).
- Structural craft floor: bind styles to `DESIGN.md` `var(--*)` / `@theme` tokens; use `1px` hairlines and 12-col/70-30 grids (cards for interactive controls only); keep UI transitions crisp (`150-220ms` specific properties, zero `transition-all` or scroll-fade spam).
- Composable assets: generate layered SVGs, RGBA depth plates, or credited Wikimedia photography with `agent-do design asset svg|layers|photo` (never `placehold.co` or gray boxes).
- Mandatory Stop gate: run `agent-do design audit <localhost-url>` across `375/768/1440` and fix every `file:line` defect until `exit 0`.
"""


def _locate_repo_design_md(cwd: str | None) -> Path | None:
    start = (
        Path(cwd).resolve()
        if isinstance(cwd, str) and cwd.strip()
        else Path.cwd().resolve()
    )
    cur = start if start.is_dir() else start.parent
    while True:
        candidate = cur / "DESIGN.md"
        if candidate.is_file():
            return candidate
        if (cur / ".git").exists() or cur.parent == cur:
            break
        cur = cur.parent
    return None


def build_design_toolkit_context(cwd: str | None) -> str:
    design_md = _locate_repo_design_md(cwd)
    if design_md is None:
        return DESIGN_TOOLKIT_CONTEXT

    try:
        raw = design_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return DESIGN_TOOLKIT_CONTEXT

    digest_lines: list[str] = []
    design_dir = str(Path(__file__).resolve().parents[2] / "tools" / "agent-design")
    if design_dir not in sys.path:
        sys.path.insert(0, design_dir)
    import design_spec  # type: ignore

    spec = design_spec.parse_design_md(raw, source=design_md, strict_yaml=False)
    for err in spec.get("yaml_errors", []):
        digest_lines.append(
            f"- YAML error in DESIGN.md: {err} (run `agent-do design init --lint`)"
        )
    parsed = spec.get("tokens")
    if isinstance(parsed, dict) and spec.get("raw"):
        name = parsed.get("name")
        status = parsed.get("status")
        if name or status:
            digest_lines.append(
                f"- System: {name or design_md.parent.name}"
                + (f" (status: {status})" if status else "")
            )
        craft = parsed.get("craft")
        if isinstance(craft, dict):
            craft_bits = [
                f"{k}={craft[k]}"
                for k in (
                    "archetype",
                    "mode",
                    "macrostructure",
                    "grid",
                    "cards_policy",
                )
                if k in craft
            ]
            if craft_bits:
                digest_lines.append("- Craft: " + ", ".join(craft_bits))
            mb = craft.get("motion_budget")
            if isinstance(mb, dict):
                mb_bits = [f"{k}={v}" for k, v in mb.items()]
                if mb_bits:
                    digest_lines.append("- Motion budget: " + ", ".join(mb_bits))
        colors = parsed.get("colors")
        if isinstance(colors, dict) and colors:
            color_pairs = [f"--color-{k}: {v}" for k, v in list(colors.items())[:8]]
            digest_lines.append("- Tokens (colors): " + ", ".join(color_pairs))
        typo = parsed.get("typography")
        if isinstance(typo, dict) and typo:
            fonts = [
                f"{role}={cfg.get('fontFamily')}"
                for role, cfg in typo.items()
                if isinstance(cfg, dict) and cfg.get("fontFamily")
            ]
            if fonts:
                digest_lines.append("- Typography: " + ", ".join(fonts))

    if not digest_lines:
        first_heading = next(
            (line.strip() for line in raw.splitlines() if line.strip().startswith("#")),
            design_md.name,
        )
        digest_lines.append(f"- Spec: {first_heading}")

    digest_block = "\n".join(digest_lines)
    return (
        f"## Design Invariant Engine — `DESIGN.md` Active (`{design_md}`)\n\n"
        f"{digest_block}\n\n"
        "Enforce on every UI edit:\n"
        "- Bind all colors, fonts, radii, and spacing strictly to `DESIGN.md` CSS custom properties (`var(--*)` / `@theme`) — zero raw hex drift or unapproved fonts.\n"
        "- Craft floor: cards for interactive controls only (use `1px` `--color-rule` hairlines & 12-col/70-30 grids for static content); `150-220ms` specific-property transitions (zero `transition-all` or scroll-fade spam).\n"
        "- Composable visuals: `agent-do design asset svg|layers|photo` (never `placehold.co` or gray boxes); net-new screen exploration uses live `/proto-1..3` routes via `agent-do design init --explore 3` -> `--lock <1..3>`.\n"
        "- Mandatory Stop gate: run `agent-do design audit <localhost-url>` across `375/768/1440` and fix every `file:line` defect until `exit 0`.\n"
    )


COORD_WORK_PATTERNS = [
    r"\b(build|implement|fix|edit|change|update|refactor|write|add|remove|delete)\b",
    r"\b(run|test|debug|repair|review|merge|commit|push|deploy|ship)\b",
    r"\b(open|create)\s+(a\s+)?pr\b",
    r"\baddress\s+(comments?|feedback|review)\b",
    r"\bdo\s+it\b",
    r"\bgo\b.*\b(do|implement|fix|build|ship)\b",
]

COORD_DISCUSSION_PATTERNS = [
    r"\b(could|can)\s+you\s+(tell|explain|discuss)\b",
    r"\b(what|why|how|does|do|is|are)\b.*\?",
    r"\b(thoughts?|opinion|recommend|pick|choose|compare)\b",
    r"\b(let'?s|lets)\s+(talk|discuss|think|pick|choose)\b",
]

BLOCKING_INTERRUPT_KINDS = {"contention", "dependency"}
DEFAULT_HOOK_AI_CONFIDENCE = 0.86
DEFAULT_HOOK_DEADLINE_SECONDS = 4.2
DISABLED_AI_VALUES = {"0", "false", "no", "off", "disable", "disabled"}


def hook_ai_explicitly_disabled() -> bool:
    for var in ("AGENT_DO_HOOK_AI", "AGENT_DO_AI"):
        raw = os.environ.get(var, "").strip().lower()
        if raw in DISABLED_AI_VALUES:
            return True
    return False


def hook_deadline_seconds() -> float:
    raw = os.environ.get("AGENT_DO_HOOK_DEADLINE_SECONDS", "").strip()
    if raw:
        try:
            parsed = float(raw)
            if parsed >= 1.0:
                return parsed
        except ValueError:
            pass
    return DEFAULT_HOOK_DEADLINE_SECONDS

CONTEXT_RETRIEVE_QUERY_MAX_CHARS = 280

KNOWN_DOC_SOURCE_COMMANDS = [
    (
        re.compile(r"\b(anthropic|claude|opus|sonnet|haiku)\b", re.IGNORECASE),
        "agent-do context fetch-llms docs.claude.com --trust official --tags ai,llm,claude --register-source --source-name anthropic-docs",
    ),
]


def build_ai_catalog(registry: dict) -> list[dict]:
    """Return every tool as a latency-bounded classifier index."""
    catalog = []
    for tool, info in sorted(registry.get("tools", {}).items()):
        description = " ".join(str(info.get("description") or "").split())[:120]
        catalog.append(
            {
                "tool": tool,
                "description": description,
                "entrypoints": (
                    get_recommended_entrypoints(info)[:2]
                    if get_recommended_entrypoints
                    else []
                ),
            }
        )
    return catalog


def command_has_shell_control(command: str) -> bool:
    return any(token in command for token in ("\n", "\r", "&&", ";", "|", "`", "$("))


def command_parts(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return []


def valid_agent_do_command(
    command: str, registry: dict, expected_tool: str | None = None
) -> bool:
    command = command.strip()
    if not command or command_has_shell_control(command):
        return False
    parts = command_parts(command)
    if len(parts) < 2 or parts[0] != "agent-do":
        return False
    tool = parts[1]
    if tool not in registry.get("tools", {}):
        return False
    return expected_tool is None or tool == expected_tool


def valid_focus_command(command: str) -> bool:
    command = command.strip()
    if not command or command_has_shell_control(command):
        return False
    parts = command_parts(command)
    return len(parts) >= 5 and parts[:4] == ["agent-do", "coord", "focus", "set"]


def infer_focus_goal(prompt: str) -> str:
    prompt_lower = prompt.lower()
    if (
        "userprompt" in prompt_lower
        or "prompt submit" in prompt_lower
        or "prompt-router" in prompt_lower
    ):
        return "fix UserPromptSubmit coordination enforcement"
    if "global agents" in prompt_lower or "global agents file" in prompt_lower:
        return "update global AGENTS workflow policy"

    words = re.findall(r"[A-Za-z0-9_./-]+", prompt)
    goal = " ".join(words[:10]).strip()
    return goal or "repo work"


def infer_focus_paths(prompt: str, cwd: str | None) -> list[str]:
    prompt_lower = prompt.lower()
    paths: list[str] = []

    if "global agents" in prompt_lower or "global agents file" in prompt_lower:
        paths.append(str(Path.home() / ".codex" / "AGENTS.md"))

    if (
        "userprompt" in prompt_lower
        or "prompt submit" in prompt_lower
        or "prompt-router" in prompt_lower
        or "hook" in prompt_lower
    ):
        paths.extend(["hooks/agent-do-prompt-router.py", "tests/test_v11_routing.py"])

    if not paths:
        paths.append(".")

    return paths


def fallback_focus_command(prompt: str, cwd: str | None) -> str:
    command = f"agent-do coord focus set {shlex.quote(infer_focus_goal(prompt))}"
    for path in infer_focus_paths(prompt, cwd):
        command += f" --path {shlex.quote(path)}"
    return command


def compact_peers(active_peers: list[dict]) -> list[dict]:
    peers = [
        {
            "agent": peer.get("alias") or peer.get("agent_id"),
            "goal": ((peer.get("focus") or {}).get("goal")) or "",
            "paths": ((peer.get("focus") or {}).get("paths")) or [],
            "age": peer.get("age") or "",
            "phase": peer.get("phase") or "",
            "mode": peer.get("mode") or "writer",
            "role": peer.get("role") or "",
        }
        for peer in active_peers[:8]
    ]
    peers.sort(key=lambda item: 0 if item["mode"] == "writer" else 1)
    return peers


def format_peer_line(peer: dict) -> str:
    label = str(peer.get("agent"))
    details = []
    if peer.get("mode") == "read-only":
        details.append(f"{peer.get('role') or 'auditor'}, read-only")
    if peer.get("phase"):
        details.append(f"phase:{peer['phase']}")
    if peer.get("age"):
        details.append(peer["age"])
    suffix = f" ({', '.join(details)})" if details else ""
    goal = f" goal: {peer['goal']}" if peer.get("goal") else ""
    return f"- {label}{suffix}{goal}"


def compact_interrupts(interrupts: list[dict]) -> list[dict]:
    return [
        {
            "kind": item.get("kind"),
            "summary": item.get("summary"),
            "new": bool(item.get("new")),
        }
        for item in interrupts[:8]
    ]


def parse_confidence(value) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, confidence))


def hook_confidence_threshold() -> float:
    value = os.environ.get("AGENT_DO_HOOK_AI_CONFIDENCE")
    if value:
        try:
            parsed = float(value)
            if 0 <= parsed <= 1:
                return parsed
        except ValueError:
            pass
    return DEFAULT_HOOK_AI_CONFIDENCE


def build_context_retrieve_command(query: str) -> str:
    """Build the suggested context retrieve command from a short, focused query.

    The query is provided by the AI classifier as a distilled phrase describing
    what the user actually wants retrieved. The hook caps the query length so
    we never emit multi-kilobyte shell-quoted blobs, but the AI is expected to
    return something already short and specific.
    """
    query = (query or "").strip()
    if not query:
        return ""
    if len(query) > CONTEXT_RETRIEVE_QUERY_MAX_CHARS:
        query = query[:CONTEXT_RETRIEVE_QUERY_MAX_CHARS].rstrip() + "..."
    return f"agent-do context retrieve {shlex.quote(query)} --require-fresh --require-official --prefer-latest --max-tokens 8000"


def known_doc_source_commands(query: str) -> list[str]:
    commands = []
    for pattern, command in KNOWN_DOC_SOURCE_COMMANDS:
        if pattern.search(query):
            commands.append(command)
    return commands


def ai_context_retrieval_context(
    decision: dict | None,
) -> tuple[str, list[str], list[str]]:
    """Emit a context-retrieval nudge only when the AI classifier says the user
    is requesting external docs RIGHT NOW (intent, not topic). The classifier
    also supplies the focused retrieval query; the hook never derives the query
    from prompt text directly.
    """
    if (
        not isinstance(decision, dict)
        or decision.get("needs_docs_retrieval") is not True
    ):
        return "", [], []

    query = str(decision.get("docs_query") or "").strip()
    command = build_context_retrieve_command(query)
    if not command:
        return "", [], []

    source_commands = known_doc_source_commands(query)
    fallback = ""
    if source_commands:
        fallback = (
            "\nIf retrieval reports no fresh official result, fetch the known official source and retry:\n"
            + "\n".join(f"- `{source_command}`" for source_command in source_commands)
            + "\n"
        )

    return (
        "## agent-do Context Retrieval\n\n"
        "This prompt asks for current external docs/API/library behavior. Before answering or implementing, run:\n"
        f"- `{command}`\n\n"
        "Use the returned provenance and freshness metadata. If retrieval fails, say what remains stale instead of guessing.\n"
        f"{fallback}",
        ["context"],
        [command, *source_commands],
    )


def ai_is_design_work(decision: dict | None) -> bool:
    """The AI classifier says the user is performing UI/design work right now
    (not merely discussing design as a topic)."""
    return isinstance(decision, dict) and decision.get("is_design_work") is True


def needs_completion_check(prompt: str) -> bool:
    """Detect short continuation/status prompts that should refresh the stop condition."""
    prompt_lower = prompt.lower().strip()
    normalized = re.sub(r"[^a-z0-9'\s]+", " ", prompt_lower)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return False

    words = normalized.split()
    short_prompt = len(words) <= 8

    if short_prompt and any(word in COMPLETION_DIRECT_WORDS for word in words):
        return True

    if short_prompt and words and words[0] in COMPLETION_AFFIRMATIONS:
        if any(
            word in COMPLETION_DIRECT_WORDS or (word == "go" and "ahead" in words)
            for word in words[1:]
        ):
            return True

    if short_prompt and re.search(r"\bwhat('?s|\s+is)?\s+(next|left)\b", normalized):
        return True

    if short_prompt and "what" in words:
        if any(word in COMPLETION_STATUS_WORDS for word in words):
            return True

    if short_prompt and "anything" in words and "else" in words:
        return True

    for pattern in COMPLETION_STATUS_PATTERNS:
        if re.search(pattern, normalized):
            return True

    return False


def prompt_looks_like_coord_work(prompt: str) -> bool:
    prompt_lower = prompt.lower()
    work = any(re.search(pattern, prompt_lower) for pattern in COORD_WORK_PATTERNS)
    if not work:
        return False

    discussion = any(
        re.search(pattern, prompt_lower) for pattern in COORD_DISCUSSION_PATTERNS
    )
    if discussion and not re.search(
        r"\b(do\s+it|go|now|please\s+(build|fix|implement|update))\b", prompt_lower
    ):
        return False

    return True


def ai_route_prompt(
    prompt: str,
    *,
    cwd: str | None,
    coord_state: dict,
    registry: dict,
) -> dict | None:
    payload = {
        "prompt": prompt,
        "cwd": cwd,
        "coord": {
            "current_agent_has_focus": bool(coord_state.get("focus_goal")),
            "current_focus_goal": coord_state.get("focus_goal") or "",
            "active_peers": compact_peers(coord_state.get("active_peers") or []),
            "interrupts": compact_interrupts(coord_state.get("interrupts") or []),
        },
        "path_hints": {
            "global_agents": str(Path.home() / ".codex" / "AGENTS.md"),
            "repo_userprompt_hook": "hooks/agent-do-prompt-router.py",
            "repo_userprompt_tests": "tests/test_v11_routing.py",
        },
        "catalog": build_ai_catalog(registry),
    }
    prompt_text = f"""Classify a Codex UserPromptSubmit prompt and decide whether to emit anything.

Four products share this hook. All of them must be classified by INTENT, not by topic keywords. A prompt that discusses a topic is not the same as a prompt that asks the agent to act on that topic right now.

1. Coordination enforcement. The only product that may block. Fires when another active peer exists, this agent has no focus, and the prompt starts workspace work.
2. agent-do tool suggestions. Advisory. Emit at most one or two when an exact agent-do command is clearly the right first move for the user's immediate ask.
3. External docs/API retrieval (needs_docs_retrieval). Emit ONLY when the user is asking the agent to use, check, or rely on external docs/APIs/SDKs to perform the current task. A long handoff or design discussion that MENTIONS docs as a topic is NOT this intent. Mere occurrence of "docs," "api," "sdk," "library" is not enough; the user must be requesting their use right now.
4. Frontend/design work toolkit (is_design_work). Emit ONLY when the user is asking the agent to perform UI/visual/design work right now (build a page, score a UI, improve styling, audit visuals, screenshot-and-verify). A prompt that discusses design as a topic or reviews a design plan is NOT this intent.

Rules:
- "Workspace work" for coord includes editing files, debugging, testing, reviewing code/PRs, committing, pushing, deploying, or "do it/go" continuation of work.
- Pure discussion, status questions, explanations, model choice, and "no touching" prompts should not be blocked.
- For tool suggestions, inspect the complete compact index and emit only if one or two listed entrypoints are clearly stellar and exact.
- Do not emit generic setup/search/status suggestions unless the prompt directly asks for that operation.
- It is good to emit nothing. Be conservative on every classification. False positives are worse than false negatives.
- Worker lifecycle requests ("launch the agents", "dispatch wave", "claim and build mn-xxxxxx") route to `agent-do manna dispatch <id>` or `agent-do manna dispatch --ready`; "reap done workers" routes to `agent-do manna reap --done`. These are advice only, and mentions in a forwarded work order do not authorize another worker.
- Never invent tools. Commands must start with `agent-do <tool>`.

Specific guidance for needs_docs_retrieval:
- True only if the prompt's primary ask depends on current external API/library/SDK behavior the agent doesn't already know.
- Examples that ARE this intent: "use the latest Stripe webhook docs to fix our handler," "check the current Anthropic API for cache_control format," "look up the v11 better-auth migration guide and apply it."
- Examples that are NOT this intent: "review this handoff that discusses docs retrieval," "explain how agent-do context works," "the README mentions docs," forwarded narrative prose that incidentally contains the word "docs" or "api."
- If true, also produce docs_query: a SHORT focused phrase (max 200 chars) describing what should be retrieved. Not the full prompt. Not a question. Just the topic, e.g., "Anthropic prompt caching with cache_control," "Stripe webhook idempotency 2024."

Specific guidance for is_design_work:
- True only when the user is asking the agent to perform UI/visual/design work as the primary action of this turn.
- Examples that ARE this intent: "the landing page looks bad, fix it," "score this screenshot," "redesign the dashboard header," "audit the form's spacing."
- Examples that are NOT this intent: "review this design plan," "discuss the design system," any prompt where the agent will be editing backend code, infra, hooks, docs, or anything non-visual, even if the word "design" appears in the prompt.

Input JSON:
{
        json.dumps(
            {
                "prompt": payload["prompt"],
                "cwd": payload["cwd"],
                "coord": payload["coord"],
                "path_hints": payload["path_hints"],
                "catalog": payload["catalog"],
            },
            indent=2,
        )
    }

Respond with JSON only:
{{
  "prompt_kind": "work_starting|discussion|coordination|status|other",
  "starts_work": true,
  "coord": {{
    "block": true,
    "reason": "short reason",
    "focus_command": "agent-do coord focus set \\"goal\\" --path path"
  }},
  "needs_docs_retrieval": false,
  "docs_query": "",
  "is_design_work": false,
  "matched_intents": ["optional catalog routing intent labels"],
  "emit_tools": true,
  "tool_suggestions": [
    {{
      "tool": "tool-name-from-catalog",
      "command": "agent-do tool-name command",
      "why": "short reason",
      "confidence": 0.0
    }}
  ]
}}
"""
    # Claude Code kills the whole hook at its registered timeout and discards
    # ALL output. Base stages (registry, coord, models config) spend ~1.5s, so
    # the AI call gets only what remains of a 4.2s safety line, and is skipped
    # entirely when too little is left. The provider SDK import (~0.9s) is
    # deferred to here so runs that never reach this point never pay it; the
    # budget is re-read after the import because the import spends from it.
    # max_tokens stays small: a routing decision is a tiny JSON object, and a
    # large cap invites generations that eat the deadline.
    if hook_ai_explicitly_disabled():
        return None
    deadline = hook_deadline_seconds()
    if deadline - (time.monotonic() - HOOK_START) < 1.8:
        return None
    call = _resolve_call_json_model()
    if call is None:
        return None
    remaining = deadline - (time.monotonic() - HOOK_START)
    if remaining < 0.9:
        return None
    return call(
        prompt_text,
        flag_name="AGENT_DO_HOOK_AI",
        system=(
            "You are a fast, high-precision routing gate for Codex UserPromptSubmit hooks. "
            "Return strict JSON only. "
            "Be engineering-ready, clear, and concise. Use the fewest words that preserve correctness; "
            "do not omit necessary operational detail."
        ),
        max_tokens=600,
        timeout_seconds=min(1.75, remaining - 0.25),
        max_retries=0,
    )


def decision_starts_work(prompt: str, decision: dict | None) -> bool:
    if isinstance(decision, dict) and isinstance(decision.get("starts_work"), bool):
        return bool(decision["starts_work"])
    return prompt_looks_like_coord_work(prompt)


def blocking_interrupts(interrupts: list[dict]) -> list[dict]:
    return [item for item in interrupts if item.get("kind") in BLOCKING_INTERRUPT_KINDS]


def ai_coord_payload(decision: dict | None) -> dict:
    if not isinstance(decision, dict):
        return {}
    coord = decision.get("coord")
    return coord if isinstance(coord, dict) else {}


def format_coord_requirement(
    *,
    prompt: str,
    cwd: str | None,
    coord_state: dict,
    decision: dict | None,
    reason: str,
) -> str:
    coord = ai_coord_payload(decision)
    command = str(coord.get("focus_command") or "").strip()
    if not valid_focus_command(command):
        command = fallback_focus_command(prompt, cwd)

    peer_lines = [
        format_peer_line(peer)
        for peer in compact_peers(coord_state.get("active_peers") or [])
    ]
    counts = coord_state.get("peer_counts") or {}
    hidden = (
        int(counts.get("dead", 0))
        + int(counts.get("stale", 0))
        + int(counts.get("stopped", 0))
    )
    if hidden:
        peer_lines.append(
            f"- ({hidden} dead/stopped/stale sessions on the board, not shown)"
        )
    peers = "\n".join(peer_lines) if peer_lines else "- active peer present"

    return (
        "## Coord Focus Required\n\n"
        "Before starting workspace work, set coord focus. This is not a blocking hook decision, "
        "but it is required workflow context.\n\n"
        f"Reason: {reason}\n\n"
        f"Run before editing/testing/reviewing:\n`{command}`\n\n"
        f"Active peers:\n{peers}\n\n"
        "A drop interrupt names its id: `agent-do coord drop ack <drp-id>` quiets it for you alone; "
        "`agent-do coord drop resolve <drp-id> --reason ...` (owner or recipient) settles it for everyone.\n\n"
        "After focus is set, continue with the user request."
    )


def coord_required_context(
    prompt: str, cwd: str | None, coord_state: dict, decision: dict | None
) -> str | None:
    starts_work = decision_starts_work(prompt, decision)
    coord = ai_coord_payload(decision)
    ai_requested_block = (
        bool(coord.get("block")) if isinstance(coord.get("block"), bool) else False
    )
    active_peers = coord_state.get("active_peers") or []
    focus_goal = coord_state.get("focus_goal") or ""
    blockers = blocking_interrupts(coord_state.get("interrupts") or [])

    if blockers and (starts_work or ai_requested_block):
        summary = "; ".join(
            str(item.get("summary") or item.get("kind")) for item in blockers[:3]
        )
        return format_coord_requirement(
            prompt=prompt,
            cwd=cwd,
            coord_state=coord_state,
            decision=decision,
            reason=f"coord interrupt is active: {summary}",
        )

    if active_peers and not focus_goal and (starts_work or ai_requested_block):
        reason = str(
            coord.get("reason")
            or "another active peer exists and this agent has no declared focus"
        )
        return format_coord_requirement(
            prompt=prompt,
            cwd=cwd,
            coord_state=coord_state,
            decision=decision,
            reason=reason,
        )

    return None


def ai_tool_suggestion_context(
    decision: dict | None, registry: dict
) -> tuple[str, list[str], list[str]]:
    if not isinstance(decision, dict) or decision.get("emit_tools") is not True:
        return "", [], []

    threshold = hook_confidence_threshold()
    raw_suggestions = decision.get("tool_suggestions") or []
    if not isinstance(raw_suggestions, list):
        return "", [], []

    lines = []
    tools = []
    commands = []
    seen_commands = set()
    for item in raw_suggestions:
        if not isinstance(item, dict):
            continue
        tool = str(item.get("tool") or "").strip()
        command = str(item.get("command") or "").strip()
        confidence = parse_confidence(item.get("confidence"))
        why = str(item.get("why") or "").strip()
        if confidence < threshold:
            continue
        if not valid_agent_do_command(command, registry, expected_tool=tool):
            continue
        if command in seen_commands:
            continue
        seen_commands.add(command)
        tools.append(tool)
        commands.append(command)
        suffix = f" - {why}" if why else ""
        lines.append(f"- `{command}`{suffix}")

    if not lines:
        return "", [], []

    return (
        "## agent-do Tool Suggestion\n\n"
        "High-confidence agent-do path:\n" + "\n".join(lines) + "\n",
        tools,
        commands,
    )


def resolve_agent_do_binary() -> str | None:
    direct = which("agent-do")
    if direct:
        return direct

    # This file lives at <repo>/hooks/claude/; the dispatcher is two levels up.
    repo_candidate = Path(__file__).resolve().parents[2] / "agent-do"
    if repo_candidate.exists():
        return str(repo_candidate)

    local = Path.home() / ".local" / "bin" / "agent-do"
    if local.exists():
        return str(local)

    breadcrumb = Path.home() / ".agent-do" / "install-path"
    if breadcrumb.exists():
        resolved = breadcrumb.read_text().strip()
        candidate = Path(resolved) / "agent-do"
        if candidate.exists():
            return str(candidate)

    return None


def run_bounded(
    cmd: list[str],
    cwd: str | None,
    env: dict | None,
    timeout: float,
    stdin: str | None = None,
) -> tuple[int | None, str]:
    """Run with a hard wall-clock bound, SIGKILLing the whole process group.

    A plain subprocess.run(timeout=...) kills only the direct child; a wedged
    grandchild keeps the stdout pipe open and communicate() blocks anyway.
    start_new_session gives the child its own group so the kill takes the
    whole tree down and the pipe closes.
    """
    import signal

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            text=True,
            stdin=subprocess.PIPE if stdin is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return None, ""
    try:
        out, _ = proc.communicate(input=stdin, timeout=timeout)
        return proc.returncode, out or ""
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        try:
            proc.communicate(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            pass
        return None, ""


def resolve_coord_invocation() -> list[str] | None:
    """Prefer the coord tool script directly over the agent-do dispatcher.

    The dispatcher spends ~1-2s per call on registry/creds/telemetry
    interpreter spawns (worse under load) — a tax this hook cannot afford
    twice inside its budget. coord declares no secrets, so invoking the
    tool script is behaviorally identical and runs in ~0.4s.
    """
    candidates = [Path(__file__).resolve().parents[2] / "tools" / "agent-coord"]
    breadcrumb = Path.home() / ".agent-do" / "install-path"
    if breadcrumb.exists():
        try:
            candidates.append(
                Path(breadcrumb.read_text().strip()) / "tools" / "agent-coord"
            )
        except OSError:
            pass
    for candidate in candidates:
        if candidate.is_file():
            return [sys.executable, str(candidate)]
    agent_do = resolve_agent_do_binary()
    return [agent_do, "coord"] if agent_do else None


def hook_runtime() -> str:
    """Codex is selected by its wrapper, never by an inherited marker."""
    if globals().get("HOOK_RUNTIME") == "codex":
        return "codex"
    marker = os.environ.get("AGENT_DO_HOOK_RUNTIME", "").strip().lower()
    return marker if marker in ADAPTER_RUNTIMES else "claude"


def session_environment(session_id: str | None) -> dict:
    """Use the same identity selection as SessionStart and the Cursor adapter."""
    return identity_environment(session_id, os.environ, hook_runtime())


def load_coord_state(cwd: str | None, session_id: str | None = None) -> dict:
    state = {"active_peers": [], "peer_counts": {}, "focus_goal": "", "interrupts": []}
    if not cwd:
        return state
    coord = resolve_coord_invocation()
    if not coord:
        return state

    hook_env = session_environment(session_id)
    hook_env["AGENT_DO_TELEMETRY_SUPPRESS"] = "1"
    # Codex uses precisely its command environment, including refusal of a
    # conflicting inherited override. A fork payload can name the root; using
    # it here would invent a second Coord actor beside its own shell.
    hook_args = (
        ["--from-hook"]
        if hook_runtime() != "codex"
        and isinstance(session_id, str)
        and session_id.strip()
        else []
    )
    hook_input = json.dumps({"session_id": session_id}) if hook_args else None

    # Hard per-call budget: the hook itself gets 5s from Claude Code, and a
    # slow or wedged agent-do spawn must degrade to "no coord context", not
    # eat the whole hook (which discards ALL hook output).
    touch_rc, touch_out = run_bounded(
        [*coord, "touch", *hook_args, "--json"],
        cwd=cwd,
        env=hook_env,
        timeout=2.0,
        stdin=hook_input,
    )
    if touch_rc != 0 or not touch_out.strip():
        return state

    touch_payload = json.loads(touch_out)
    state["active_peers"] = touch_payload.get("active_peers", [])
    state["peer_counts"] = touch_payload.get("peer_counts", {})
    state["focus_goal"] = ((touch_payload.get("focus") or {}).get("goal")) or ""

    interrupts_rc, interrupts_out = run_bounded(
        [*coord, "interrupts", *hook_args, "--json", "--limit", "5"],
        cwd=cwd,
        env=hook_env,
        timeout=2.0,
        stdin=hook_input,
    )
    if interrupts_rc != 0 or not interrupts_out.strip():
        interrupts_payload = {"interrupts": []}
    else:
        interrupts_payload = json.loads(interrupts_out)

    state["interrupts"] = interrupts_payload.get("interrupts", [])
    return state


def manna_lifecycle_command(prompt: str) -> str | None:
    """Only complete imperative requests, never mentions inside work orders."""
    text = prompt.strip().rstrip(".!").lower()
    if re.fullmatch(
        r"(?:please )?(?:launch (?:the )?agents|dispatch (?:the )?wave)", text
    ):
        return "agent-do manna dispatch --ready"
    match = re.fullmatch(r"(?:please )?claim and build (mn-[0-9a-f]{6})", text)
    if match:
        return "agent-do manna dispatch " + match[1]
    if re.fullmatch(r"(?:please )?reap (?:the )?done workers", text):
        return "agent-do manna reap --done"
    return None


def main():
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON input: {e}", file=sys.stderr)
        sys.exit(1)

    prompt = input_data.get("prompt", "")
    if not prompt:
        sys.exit(0)
    cwd = input_data.get("cwd")
    session_id = input_data.get("session_id")

    registry = (
        load_registry()
        if load_registry is not None and not hook_ai_explicitly_disabled()
        else {"tools": {}}
    )
    coord_state = load_coord_state(cwd, session_id)
    ai_decision = ai_route_prompt(
        prompt, cwd=cwd, coord_state=coord_state, registry=registry
    )
    coord_required = coord_required_context(prompt, cwd, coord_state, ai_decision)
    tool_context, tool_tools, tool_commands = ai_tool_suggestion_context(
        ai_decision, registry
    )
    lifecycle_command = manna_lifecycle_command(prompt)
    if lifecycle_command:
        tool_context = (
            "## Manna worker lifecycle\nUse `"
            + lifecycle_command
            + "`. Dispatch validates readiness and the sealed work order; reap refuses unfinished, dirty or unmerged workers.\n"
        )
        tool_tools, tool_commands = ["manna"], [lifecycle_command]
    context_retrieve, context_tools, context_commands = ai_context_retrieval_context(
        ai_decision
    )
    is_design = ai_is_design_work(ai_decision)
    needs_completion = needs_completion_check(prompt)

    should_emit = bool(
        coord_required
        or tool_context
        or context_retrieve
        or is_design
        or needs_completion
    )
    if record_hook_decision is not None:
        try:
            decision_tools = []
            decision_commands = []
            if coord_required:
                decision_tools.append("coord")
            if tool_tools:
                decision_tools.extend(tool_tools)
                decision_commands.extend(tool_commands)
            if context_tools:
                decision_tools.extend(context_tools)
                decision_commands.extend(context_commands)
            if is_design:
                decision_tools.extend(["design", "browse"])
            record_hook_decision(
                "UserPromptSubmit",
                "prompt_router",
                "emit" if should_emit else "suppress",
                prompt=prompt,
                cwd=cwd,
                tools=list(dict.fromkeys(decision_tools)),
                commands=decision_commands,
                reason="context_emitted"
                if should_emit
                else "no_high_confidence_context",
            )
        except Exception:
            pass

    if should_emit:
        context = ""

        if coord_required:
            context += coord_required
            if record_nudge_event is not None:
                try:
                    record_nudge_event(
                        "prompt_coord_required",
                        "prompt_router",
                        tools=["coord"],
                        prompt=prompt[:240],
                        cwd=cwd,
                    )
                except Exception:
                    pass

        if tool_context:
            if context:
                context += "\n"
            context += tool_context
            if record_nudge_event is not None:
                try:
                    record_nudge_event(
                        "prompt_tool_suggestion",
                        "prompt_router",
                        tools=tool_tools,
                        commands=tool_commands,
                        prompt=prompt[:240],
                        cwd=cwd,
                    )
                except Exception:
                    pass

        if context_retrieve:
            if context:
                context += "\n"
            context += context_retrieve
            if record_nudge_event is not None:
                try:
                    record_nudge_event(
                        "prompt_context_retrieve",
                        "prompt_router",
                        tools=context_tools,
                        commands=context_commands,
                        prompt=prompt[:240],
                        cwd=cwd,
                    )
                except Exception:
                    pass

        if is_design:
            context += "\n" + build_design_toolkit_context(cwd)
            if record_nudge_event is not None:
                try:
                    record_nudge_event(
                        "prompt_design_toolkit",
                        "prompt_router",
                        tools=["design", "browse"],
                        prompt=prompt[:240],
                        cwd=cwd,
                    )
                except Exception:
                    pass

        if needs_completion:
            if context:
                context += "\n"
            context += COMPLETION_CHECK_CONTEXT
            if record_nudge_event is not None:
                try:
                    record_nudge_event(
                        "prompt_completion_check",
                        "prompt_router",
                        prompt=prompt[:240],
                        cwd=cwd,
                    )
                except Exception:
                    pass

        output = {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": context,
            }
        }
        print(json.dumps(output))
        sys.exit(0)

    # No matches — pass through
    sys.exit(0)


if __name__ == "__main__":
    main()

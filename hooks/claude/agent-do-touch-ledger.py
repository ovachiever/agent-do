#!/usr/bin/env python3
"""Record session-owned file changes and emit high-signal first-principles checks.

Prompt and pre-tool events initialize hygiene snapshots; post-tool events
record the delta. The design touch ledger still records explicit edits only.
At the two high-temptation decision moments — bug/diagnosis/screenshot prompts
at turn start, and once on the first source-code edit of an armed turn — this
hook injects the verbatim first-principles engineering standard without blocking
any tool or spamming routine conversational turns.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

OPERATOR_ENGINEERING_STANDARD = (
    "no duct tape, I don't seek to be pleased by next turn, "
    "I am only pleased by first principles, long horizon engineering"
)

_PROMPT_EVENTS = frozenset({"UserPromptSubmit", "PreInvocation", "beforeSubmitPrompt"})
_PRETOOL_EVENTS = frozenset({"PreToolUse", "preToolUse"})

_ROUTINE_PROMPT_RE = re.compile(
    r"^(?:yes|yep|yeah|no|nope|ok|okay|go|push|ship(?: it)?|done|thanks|thank you|"
    r"continue|cont|status|how'?s it (?:going|looking)\??|[123abc]|option [123abc])$",
    re.IGNORECASE,
)
_HIGH_SIGNAL_PROMPT_RE = re.compile(
    r"CleanShot|\.(?:png|jpe?g|webp)\b|"
    r"\b(?:Traceback|Exception|AssertionError|Error:|panic:|segfault|deadlock|exited with)\b|"
    r"\bwhy (?:is|are|did|does|didn'?t|doesn'?t|won'?t|can'?t|was|were)\b|"
    r"\b(?:bug|broken|breakage|regression|stalled|stuck|not working|not communicating|"
    r"misfir(?:e|ed|ing)|investigate|diagnose|root[- ]cause|first[- ]principles|duct[- ]tape|"
    r"refactor|redesign|rearchitect)\b|"
    r"(?:^|\s)fix\b",
    re.IGNORECASE,
)

_CODE_EDIT_SUFFIXES = frozenset(
    {
        ".py",
        ".rs",
        ".swift",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".zig",
        ".sh",
        ".bash",
        ".zsh",
        ".c",
        ".cc",
        ".cpp",
        ".h",
        ".hpp",
        ".rb",
        ".java",
        ".kt",
        ".sql",
        ".toml",
        ".yaml",
        ".yml",
    }
)


def _fp_state_path(touch_ledger_mod: object, payload: dict) -> Path:
    home = Path(os.environ.get("AGENT_DO_HOME", Path.home() / ".agent-do"))
    key, _scope = touch_ledger_mod.session_key(payload)  # type: ignore[attr-defined]
    directory = home / "hooks" / "first-principles"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{key}.json"


def _arm_turn(touch_ledger_mod: object, payload: dict) -> None:
    try:
        path = _fp_state_path(touch_ledger_mod, payload)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"audited": False, "ts": int(time.time())}), encoding="utf-8"
        )
        os.replace(tmp, path)
    except OSError:
        pass


def _consume_first_code_edit(
    touch_ledger_mod: object, payload: dict, recorded: list[str]
) -> bool:
    if not recorded:
        return False
    has_code = False
    for raw_path in recorded:
        p = Path(raw_path)
        if ".manna" in p.parts:
            continue
        if ".handoff" in p.parts:
            if (
                p.suffix.lower() == ".md"
                and p.name != "README.md"
                and ".archive" not in p.parts
            ):
                has_code = True
                break
            continue
        if (
            p.suffix.lower() in _CODE_EDIT_SUFFIXES
            or p.parent.name in {"bin", "tools"}
            and not p.suffix
        ):
            has_code = True
            break
    if not has_code:
        return False
    try:
        state_path = _fp_state_path(touch_ledger_mod, payload)
        if not state_path.is_file():
            return False
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("audited") is not False:
            return False
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"audited": True, "ts": int(time.time())}), encoding="utf-8"
        )
        os.replace(tmp, state_path)
        return True
    except (OSError, ValueError):
        return False


def _is_high_signal_prompt(prompt: str) -> bool:
    cleaned = prompt.strip()
    if not cleaned:
        return False
    if cleaned.startswith("The ledger has entries concerning you;"):
        return False
    if _ROUTINE_PROMPT_RE.fullmatch(cleaned.rstrip(".!")):
        return False
    return bool(_HIGH_SIGNAL_PROMPT_RE.search(cleaned))


def _emit(event_name: str, context: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": event_name,
                    "additionalContext": context,
                }
            }
        )
    )


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    repo_lib = Path(__file__).resolve().parents[2] / "lib"
    sys.path.insert(0, str(repo_lib))
    try:
        import touch_ledger  # type: ignore
    except Exception:
        return
    runtime = os.environ.get("AGENT_DO_HOOK_RUNTIME", "")
    if not runtime:
        if os.environ.get("CODEX_THREAD_ID"):
            runtime = "codex"
        elif os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDECODE"):
            runtime = "claude"
        elif os.environ.get("CURSOR_TRACE_ID") or os.environ.get("CURSOR_SESSION_ID"):
            runtime = "cursor"
    try:
        import hygiene_turn_ledger

        hygiene_turn_ledger.record(payload)
    except Exception:
        pass

    event = str(payload.get("hook_event_name") or "")
    if event in _PROMPT_EVENTS:
        _arm_turn(touch_ledger, payload)
        prompt = payload.get("prompt")
        if isinstance(prompt, str) and _is_high_signal_prompt(prompt):
            _emit(
                "UserPromptSubmit",
                f'Operator engineering standard: "{OPERATOR_ENGINEERING_STANDARD}"\n'
                "Diagnose the underlying state-machine invariant at its authoritative boundary across all registered runtimes; "
                "never ship a narrow symptom regex, single-case patch, or quick next-turn pleaser.",
            )
        return

    if event in _PRETOOL_EVENTS:
        return

    try:
        recorded = touch_ledger.record(payload, runtime=runtime)
    except Exception:
        return

    if _consume_first_code_edit(touch_ledger, payload, recorded):
        _emit(
            "PostToolUse",
            f'First-edit diff check ("{OPERATOR_ENGINEERING_STANDARD}"):\n'
            "Audit the code change you just wrote before finishing this turn: did it hardcode today's literal string/case "
            "or wire only a subset of runtimes, or does it enforce the general invariant cleanly?",
        )


if __name__ == "__main__":
    main()

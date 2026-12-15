#!/usr/bin/env python3
"""Regression tests for checked-in and installed global hooks.

Verifies:
1. `hooks/claude/agent-do-design-stop-gate.py` (shared across Claude, Codex,
   Cursor, and Antigravity) never blocks on un-ledgered worktree drift or non-UI
   edits, enforces a one-shot Stop block when this session edited UI files
   without a post-edit `design audit` receipt, releases cleanly on continuation
   (`stop_hook_active` / `continuationActive` / `loop_count > 0`) so offline
   turns never infinite-loop, and releases cleanly once a clean receipt exists.
2. Installed prompt-router wrappers (when present in `~/.codex/hooks` or
   `~/.claude/hooks`) stay advisory-only.
3. `hooks/claude/agent-do-pretooluse-check.py` surfaces advisory safety context
   on destructive `agent-do` verbs without blocking.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


HOME = Path.home()
ROOT = Path(__file__).resolve().parents[1]
DESIGN_STOP_GATE = ROOT / "hooks" / "claude" / "agent-do-design-stop-gate.py"
PROSE_LINT_HOOK = ROOT / "hooks" / "claude" / "agent-do-prose-lint.py"
PROSE_STOP_GATE = ROOT / "hooks" / "claude" / "agent-do-prose-stop-gate.py"
INSTALLED_CODEX_STOP = HOME / ".codex" / "hooks" / "agent-do-design-stop-gate.py"
CODEX_PROMPT_ROUTER = HOME / ".codex" / "hooks" / "agent-do-prompt-router.py"
CLAUDE_PROMPT_ROUTER = HOME / ".claude" / "hooks" / "agent-do-prompt-router.py"
PRETOOL_HOOK = ROOT / "hooks" / "claude" / "agent-do-pretooluse-check.py"
TOUCH_LEDGER = ROOT / "hooks" / "claude" / "agent-do-touch-ledger.py"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def run_hook(
    path: Path,
    payload: dict,
    cwd: Path | None = None,
    home: Path | None = None,
    env_extra: dict[str, str] | None = None,
) -> dict:
    env = os.environ.copy()
    if home is not None:
        env["HOME"] = str(home)
    env["AGENT_DO_REPO"] = str(ROOT)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, str(path)],
        cwd=str(cwd) if cwd else None,
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    require(proc.returncode == 0, f"{path} failed: {proc.stderr}")
    if not proc.stdout.strip():
        return {}
    return json.loads(proc.stdout)


def assert_not_blocking(payload: dict, label: str) -> None:
    require(
        payload.get("decision") != "block", f"{label} emitted decision:block: {payload}"
    )
    require(
        payload.get("continue") is not False,
        f"{label} emitted continue:false: {payload}",
    )


def test_design_stop_gate_ledger_attribution_and_single_bounce() -> None:
    """Test canonical hooks/claude/agent-do-design-stop-gate.py (and installed Codex wrapper if present)."""
    require(
        DESIGN_STOP_GATE.is_file(), f"missing canonical stop gate: {DESIGN_STOP_GATE}"
    )
    targets = [("canonical design stop gate", DESIGN_STOP_GATE)]
    if INSTALLED_CODEX_STOP.is_file():
        targets.append(("installed codex design stop gate", INSTALLED_CODEX_STOP))

    for label, gate_path in targets:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(
                ["git", "init", "-q"],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            )
            ui_file = repo / "app" / "page.tsx"
            ui_file.parent.mkdir(parents=True)
            ui_file.write_text(
                "export default function Page() { return <main>Hello</main>; }\n",
                encoding="utf-8",
            )
            non_ui_file = repo / "lib" / "helper.py"
            non_ui_file.parent.mkdir(parents=True)
            non_ui_file.write_text("VALUE = 1\n", encoding="utf-8")

            isolated_home = Path(tmp) / "agent-home"
            extra = {"AGENT_DO_HOME": str(isolated_home)}
            session = {
                "hook_event_name": "Stop",
                "cwd": str(repo),
                "session_id": "design-stop-gate-test",
            }

            # 1. Dirty worktree UI file without touch-ledger entry -> silent non-blocking exit.
            drift = run_hook(gate_path, session, cwd=repo, env_extra=extra)
            assert_not_blocking(drift, f"{label} (un-ledgered drift)")
            require(
                drift == {}, f"{label} must emit nothing on un-ledgered drift: {drift}"
            )

            # 2. Ledgered non-UI edit -> silent non-blocking exit.
            run_hook(
                TOUCH_LEDGER,
                {
                    "hook_event_name": "PostToolUse",
                    "cwd": str(repo),
                    "session_id": "design-stop-gate-test",
                    "tool_name": "Write",
                    "tool_input": {
                        "file_path": str(non_ui_file),
                        "content": "VALUE = 1\n",
                    },
                },
                cwd=repo,
                env_extra=extra,
            )
            non_ui_stop = run_hook(gate_path, session, cwd=repo, env_extra=extra)
            assert_not_blocking(non_ui_stop, f"{label} (non-UI edit)")

            # 3. Ledgered UI edit without audit receipt -> one-shot block naming design audit.
            run_hook(
                TOUCH_LEDGER,
                {
                    "hook_event_name": "PostToolUse",
                    "cwd": str(repo),
                    "session_id": "design-stop-gate-test",
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(ui_file), "content": "x"},
                },
                cwd=repo,
                env_extra=extra,
            )
            first_stop = run_hook(gate_path, session, cwd=repo, env_extra=extra)
            require(
                first_stop.get("decision") == "block"
                and "agent-do design audit" in str(first_stop.get("reason", "")),
                f"{label} must block once when UI edit lacks audit receipt: {first_stop}",
            )

            # 4. Second bounce (stop_hook_active=True) -> non-blocking release & consumes ledger.
            second_stop = run_hook(
                gate_path,
                {**session, "stop_hook_active": True},
                cwd=repo,
                env_extra=extra,
            )
            assert_not_blocking(second_stop, f"{label} (single-bounce safety release)")
            require(
                second_stop == {},
                f"{label} continuation release must be silent: {second_stop}",
            )

            # 5. Subsequent Stop with clean post-edit receipt -> non-blocking release.
            run_hook(
                TOUCH_LEDGER,
                {
                    "hook_event_name": "PostToolUse",
                    "cwd": str(repo),
                    "session_id": "design-stop-gate-test",
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(ui_file), "content": "y"},
                },
                cwd=repo,
                env_extra=extra,
            )
            sys.path.insert(0, str(ROOT / "lib"))
            import touch_ledger  # noqa: E402

            key, _ = touch_ledger.session_key(session)
            receipt_dir = isolated_home / "design" / "receipts"
            receipt_dir.mkdir(parents=True, exist_ok=True)
            (receipt_dir / f"{key}.json").write_text(
                json.dumps(
                    {"clean": True, "audited_at": time.time() + 10.0, "error_count": 0}
                ),
                encoding="utf-8",
            )
            clean_stop = run_hook(gate_path, session, cwd=repo, env_extra=extra)
            assert_not_blocking(clean_stop, f"{label} (clean audit receipt)")
            require(
                clean_stop == {},
                f"{label} clean receipt must allow Stop silently: {clean_stop}",
            )


def test_prompt_router_hooks_are_advisory() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        for label, hook in (
            ("codex prompt router", CODEX_PROMPT_ROUTER),
            ("claude prompt router", CLAUDE_PROMPT_ROUTER),
        ):
            if not hook.exists():
                continue
            payload = run_hook(
                hook, {"prompt": "continue", "session_id": "test-session"}, home=home
            )
            assert_not_blocking(payload, label)
            require(
                "hookSpecificOutput" in payload,
                f"{label} should emit context: {payload}",
            )


def test_pretool_safety_headsup_for_destructive_agent_do() -> None:
    """An agent-do call resolving to a destructive/sensitive verb gets an
    advisory safety heads-up — never a block."""
    if not PRETOOL_HOOK.exists():
        return
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        # manna delete is destructive; the hook should surface that, advisory-only.
        payload = run_hook(
            PRETOOL_HOOK,
            {
                "tool_name": "Bash",
                "tool_input": {"command": "agent-do manna delete mn-abc123"},
                "session_id": "safety-test",
            },
            home=home,
        )
        assert_not_blocking(payload, "pretool safety heads-up")
        ctx = json.dumps(payload).lower()
        require(
            "destructive" in ctx,
            f"destructive agent-do call must surface safety: {payload}",
        )

        # A read verb gets no safety heads-up (nothing to warn about).
        read_payload = run_hook(
            PRETOOL_HOOK,
            {
                "tool_name": "Bash",
                "tool_input": {"command": "agent-do manna list"},
                "session_id": "safety-test-2",
            },
            home=home,
        )
        assert_not_blocking(read_payload, "pretool read no-warn")
        require(
            "destructive" not in json.dumps(read_payload).lower(),
            f"read verb must not raise a destructive warning: {read_payload}",
        )


def test_prose_stop_gate_turn_isolation_and_stagnation_release() -> None:
    """Verify agent-do-prose-stop-gate.py ignores pre-turn drift and releases on stagnation."""
    require(PROSE_STOP_GATE.is_file(), f"missing prose stop gate: {PROSE_STOP_GATE}")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        isolated_home = Path(tmp) / "agent-home"
        extra = {"AGENT_DO_HOME": str(isolated_home)}

        # Pre-turn dirty markdown must NOT trigger the gate.
        stale = repo / "stale.md"
        stale.write_text("It is worth noting that we delve.\n", encoding="utf-8")
        time.sleep(0.02)

        run_hook(
            PROSE_LINT_HOOK,
            {"hook_event_name": "UserPromptSubmit", "cwd": str(repo), "session_id": "prose-gate-global", "prompt": "check"},
            cwd=repo,
            env_extra=extra,
        )
        untouched_stop = run_hook(
            PROSE_STOP_GATE,
            {"hook_event_name": "Stop", "cwd": str(repo), "session_id": "prose-gate-global"},
            cwd=repo,
            env_extra=extra,
        )
        assert_not_blocking(untouched_stop, "prose stop gate (pre-turn drift)")
        require(untouched_stop == {}, f"prose stop gate must be silent on pre-turn drift: {untouched_stop}")

        # Turn-written dirty markdown blocks once, then releases when unchanged (stagnation safety).
        fresh = repo / "fresh.md"
        fresh.write_text("It is worth noting that we delve.\n", encoding="utf-8")
        run_hook(
            PROSE_LINT_HOOK,
            {
                "hook_event_name": "PostToolUse",
                "cwd": str(repo),
                "session_id": "prose-gate-global",
                "tool_name": "Write",
                "tool_input": {"file_path": str(fresh), "content": fresh.read_text(encoding="utf-8")},
            },
            cwd=repo,
            env_extra=extra,
        )
        bounce_1 = run_hook(
            PROSE_STOP_GATE,
            {"hook_event_name": "Stop", "cwd": str(repo), "session_id": "prose-gate-global"},
            cwd=repo,
            env_extra=extra,
        )
        require(bounce_1.get("decision") == "block", f"prose stop gate must block on first dirty turn: {bounce_1}")

        bounce_2 = run_hook(
            PROSE_STOP_GATE,
            {"hook_event_name": "Stop", "cwd": str(repo), "session_id": "prose-gate-global", "stop_hook_active": True},
            cwd=repo,
            env_extra=extra,
        )
        assert_not_blocking(bounce_2, "prose stop gate (stagnation release)")
        require("systemMessage" in bounce_2, f"stagnation release must surface residual systemMessage: {bounce_2}")


def main() -> int:
    test_design_stop_gate_ledger_attribution_and_single_bounce()
    test_prose_stop_gate_turn_isolation_and_stagnation_release()
    test_prompt_router_hooks_are_advisory()
    test_pretool_safety_headsup_for_destructive_agent_do()
    print("global hook nonblocking tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

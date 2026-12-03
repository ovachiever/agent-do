#!/usr/bin/env python3
"""Regression coverage for Manna Board Steward (circuits, touch_paths, cycle-checked blockers, Rust parity)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVE_DIR = ROOT / "tools" / "agent-manna" / "serve"
LIB_DIR = ROOT / "lib"
for extra in (str(SERVE_DIR), str(LIB_DIR)):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import board_steward  # noqa: E402


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> None:
    canonical_yaml = ROOT / "tools" / "agent-manna" / "staffing.yaml"
    manna_bin = ROOT / "tools" / "agent-manna" / "agent-manna"

    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "agent-do-home"
        (home / "manna").mkdir(parents=True)
        shutil.copyfile(canonical_yaml, home / "manna" / "staffing.yaml")

        repo = tmp / "steward-repo"
        (repo / "src" / "roster").mkdir(parents=True)
        (repo / "src" / "hostlink").mkdir(parents=True)
        (repo / "src" / "roster" / "RosterView.swift").write_text("// roster\n")
        (repo / "src" / "hostlink" / "agent.py").write_text("# agent\n")

        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        subprocess.run(["git", "add", "src"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

        env = os.environ.copy()
        env.update(
            {
                "AGENT_DO_HOME": str(home),
                "AGENT_DO_AI": "1",
                "AGENT_DO_MANNA_AI": "0",  # manual invocation during test
                "OPENROUTER_API_KEY": "fake-openrouter-key",
                "MANNA_SESSION_ID": "ses_steward_test",
                "MANNA_SESSION_TOKEN": "steward-test-token-0123456789abcdef0123456789abcdef",
            }
        )
        for var in (
            "CODEX_THREAD_ID",
            "CLAUDE_THREAD_ID",
            "CLAUDE_SESSION_ID",
            "CLAUDE_AGENT_ID",
            "CLAUDE_CODE_SESSION_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
        ):
            env.pop(var, None)

        subprocess.run(
            [str(manna_bin), "init"],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

        def create_item(title: str, desc: str) -> str:
            out = subprocess.check_output(
                [str(manna_bin), "create", title, desc, "--json"],
                cwd=repo,
                env=env,
                text=True,
            )
            return json.loads(out)["issue"]["id"]

        id_shell = create_item(
            "Add Lead view sorting in RosterView.swift",
            "Updates RosterView.swift section grouping.",
        )
        id_sweep = create_item(
            "Add Sweep Done Workers sheet on top of Lead view",
            "Requires Lead view sorting in RosterView.swift to exist first.",
        )
        id_host = create_item(
            "Fix HostLink admission in src/hostlink/agent.py",
            "Updates src/hostlink/agent.py admission lane.",
        )

        ai_env = dict(env)
        ai_env["AGENT_DO_MANNA_AI"] = "1"

        def fake_llm_call(role: str, messages: list[dict[str, str]], **kwargs):
            require(
                role == "fast" and kwargs.get("effort") == "low",
                f"unexpected call: {kwargs}",
            )
            payload = {
                "circuits": [
                    {
                        "id": "roster-ux",
                        "label": "Roster & Lead UX",
                        "summary": "Session roster grouping and worker cleanup.",
                    },
                    {
                        "id": "host-link",
                        "label": "HostLink Transport",
                        "summary": "Remote SSH HostLink agent operations.",
                    },
                ],
                "items": [
                    {"id": id_shell, "circuit": "roster-ux", "touch_paths": []},
                    {
                        "id": id_sweep,
                        "circuit": "roster-ux",
                        "touch_paths": ["src/roster"],
                    },
                    {
                        "id": id_host,
                        "circuit": "host-link",
                        "touch_paths": ["src/hostlink/agent.py"],
                    },
                ],
                "missing_blockers": [
                    {
                        "id": id_sweep,
                        "blocked_by": id_shell,
                        "rationale": "Sweep sheet builds on the new Lead view section model.",
                    },
                    # Reverse edge would form a cycle; validator must drop it!
                    {
                        "id": id_shell,
                        "blocked_by": id_sweep,
                        "rationale": "Bogus reverse cycle edge.",
                    },
                ],
                "findings": [
                    {
                        "kind": "stale_or_shipped",
                        "severity": "info",
                        "ids": [id_host],
                        "summary": "Verify whether admission fix already landed on main.",
                    }
                ],
            }
            return SimpleNamespace(
                provider="openrouter",
                model="openai/gpt-6.1-terra",
                text=json.dumps(payload),
            )

        with mock.patch.dict(os.environ, ai_env, clear=True):
            import ai_router

            with mock.patch.object(ai_router, "llm_call", side_effect=fake_llm_call):
                receipt = board_steward.review_board(repo)
            require(
                receipt["reviewed"] is True
                and receipt["circuits"] == 2
                and receipt["missing_blockers"] == 1,
                f"unexpected steward receipt: {receipt}",
            )
            # Second pass must be warm with 0 LLM calls.
            warm = board_steward.review_board(repo)
            require(warm.get("warm") is True, f"expected warm cache: {warm}")

        # Verify Rust `manna state --json` reads exact hash parity & attaches per-item + top-level steward!
        state_out = subprocess.check_output(
            [str(manna_bin), "state", "--json"], cwd=repo, env=env, text=True
        )
        state = json.loads(state_out)
        steward = state["steward"]
        require(
            steward["present"] is True and steward["fresh"] is True,
            f"Rust state did not recognize steward hash parity: {steward}",
        )
        require(
            [(c["id"], c["open"]) for c in steward["circuits"]]
            == [("roster-ux", 2), ("host-link", 1)],
            f"unexpected resolved circuits: {steward['circuits']}",
        )
        require(
            len(steward["missing_blockers"]) == 1
            and steward["missing_blockers"][0]["id"] == id_sweep
            and steward["missing_blockers"][0]["blocked_by"] == id_shell,
            f"unexpected missing_blockers: {steward['missing_blockers']}",
        )
        by_id = {row["id"]: row for row in state["all"]}
        # Deterministic basename extraction resolved `RosterView.swift` -> `src/roster/RosterView.swift`!
        require(
            by_id[id_shell]["steward"]["touch_paths"]
            == ["src/roster/RosterView.swift"],
            f"deterministic basename resolution failed: {by_id[id_shell]['steward']}",
        )
        require(
            by_id[id_sweep]["steward"]["circuit_label"] == "Roster & Lead UX",
            f"circuit_label missing: {by_id[id_sweep]['steward']}",
        )

        # Applying the suggested blocker via `manna block` must IMMEDIATELY remove it from `missing_blockers` in Rust!
        subprocess.run(
            [str(manna_bin), "block", id_sweep, id_shell],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        after_block = json.loads(
            subprocess.check_output(
                [str(manna_bin), "state", "--json"], cwd=repo, env=env, text=True
            )
        )
        require(
            after_block["steward"]["missing_blockers"] == [],
            f"applied blocker still listed as missing: {after_block['steward']}",
        )

    print("manna board steward & Rust parity tests passed")


if __name__ == "__main__":
    main()

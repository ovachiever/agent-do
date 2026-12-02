#!/usr/bin/env python3
"""Regression coverage for generalized Manna staffing v3 and Python/Rust cache parity."""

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

import staffing_classify  # noqa: E402


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


BANNED_PROJECT_JARGON = (
    "swift",
    "swiftui",
    "zig",
    "metal",
    "simd",
    "ephemeris",
    "ketu",
    "sidereal",
    "substack",
    "deai",
    "stateful sql",
)


def main() -> None:
    canonical_yaml = ROOT / "tools" / "agent-manna" / "staffing.yaml"
    require(canonical_yaml.is_file(), f"missing {canonical_yaml}")
    yaml_text = canonical_yaml.read_text(encoding="utf-8")
    lower_yaml = yaml_text.lower()
    for term in BANNED_PROJECT_JARGON:
        require(
            term not in lower_yaml,
            f"project-specific jargon {term!r} leaked into {canonical_yaml}",
        )

    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "agent-do-home"
        (home / "manna").mkdir(parents=True)
        shutil.copyfile(canonical_yaml, home / "manna" / "staffing.yaml")

        repo = tmp / "sample-repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)

        base_env = os.environ.copy()
        base_env.update(
            {
                "AGENT_DO_HOME": str(home),
                "AGENT_DO_AI": "1",
                "AGENT_DO_MANNA_AI": "1",
                "AGENT_DO_SERVE_AI": "1",
                "OPENROUTER_API_KEY": "fake-openrouter-key",
                "MANNA_SESSION_ID": "ses_v3_staffing_test",
                "MANNA_SESSION_TOKEN": "v3-staffing-token-0123456789abcdef0123456789abcdef",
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
            base_env.pop(var, None)

        manna_bin = ROOT / "tools" / "agent-manna" / "agent-manna"
        subprocess.run(
            [str(manna_bin), "init"],
            cwd=repo,
            env=base_env,
            check=True,
            capture_output=True,
            text=True,
        )

        fixtures = [
            (
                "Sync normalized warehouse receipts and reconcile line-grain totals",
                "Build idempotent ingestion adapters and SQL reconciliation checks",
                "engineering",
                "codex",
                "gpt-6-astra",
                "high",
            ),
            (
                "Audit row-level permission boundaries and prove lock ordering",
                "Adversarial review of tenant isolation and release gate checks",
                "verification",
                "codex",
                "gpt-6-astra",
                "high",
            ),
            (
                "Shared operator shell, navigation drawer, and guided Q&A assistant",
                "Build cohesive multi-step interactive flows and conversational UX",
                "product_ux",
                "claude",
                "claude-opus-5-5",
                "high",
            ),
            (
                "Cross-layer domain boundary redesign across 25 modules",
                "Resolve ambiguous 0-to-1 domain ownership before parallelizing",
                "architecture",
                "claude",
                "claude-fable-5-2",
                "high",
            ),
            (
                "Founder launch essay and executive briefing narrative",
                "Long-form human-facing writing where voice and clarity lead",
                "editorial",
                "claude",
                "claude-opus-4-6",
                "high",
            ),
            (
                "Dense daily shipping worksheet matrix and live visual QA polish",
                "High-density operational grid with inline drilldowns and screenshot audit",
                "surface_and_sweep",
                "antigravity",
                "gemini-4-neon",
                "high",
            ),
            (
                "Whole-repository drift map across 400K tokens of specs and logs",
                "Read full specification and transcript corpus at once to extract drift",
                "corpus_synthesis",
                "antigravity",
                "gemini-4-carbon",
                "med",
            ),
            (
                "Provision live SSO app assignment and record stakeholder UAT sign-off",
                "Requires live external console setup and human stakeholder approval",
                "operator",
                None,
                None,
                None,
            ),
        ]

        created_expect: dict[str, tuple[str, str | None, str | None, str | None]] = {}
        for title, desc, intent, runtime, model, level in fixtures:
            proc = subprocess.run(
                [str(manna_bin), "create", title, desc, "--json"],
                cwd=repo,
                env=base_env,
                check=True,
                capture_output=True,
                text=True,
            )
            issue_id = json.loads(proc.stdout)["issue"]["id"]
            created_expect[issue_id] = (intent, runtime, model, level)

        captured_calls: list[dict[str, object]] = []

        def fake_llm_call(role: str, messages: list[dict[str, str]], **kwargs):
            captured_calls.append({"role": role, "messages": messages, **kwargs})
            results = [
                {
                    "id": issue_id,
                    "rationale": f"Core responsibility maps cleanly to {exp[0]}.",
                    "intent": exp[0],
                }
                for issue_id, exp in created_expect.items()
            ]
            return SimpleNamespace(
                provider="openrouter",
                model="openai/gpt-6.1-terra",
                text=json.dumps({"results": results}),
            )

        with mock.patch.dict(os.environ, base_env, clear=True):
            intents = staffing_classify.load_staffing_intents()
            require(
                [name for name, _ in intents]
                == [
                    "engineering",
                    "verification",
                    "product_ux",
                    "architecture",
                    "editorial",
                    "surface_and_sweep",
                    "corpus_synthesis",
                ],
                f"unexpected v3 intent order: {[name for name, _ in intents]}",
            )
            prompt_lower = staffing_classify._build_system_prompt(intents).lower()
            for term in BANNED_PROJECT_JARGON:
                require(
                    term not in prompt_lower,
                    f"project-specific jargon {term!r} leaked into classifier system prompt",
                )

            import ai_router

            with mock.patch.object(ai_router, "llm_call", side_effect=fake_llm_call):
                receipt = staffing_classify.classify_board(repo)

            require(
                receipt["classified"] == len(created_expect)
                and receipt["pending"] == 0,
                f"unexpected classify receipt: {receipt}",
            )
            require(
                len(captured_calls) == 1, f"expected 1 batch call: {captured_calls}"
            )
            call = captured_calls[0]
            require(call["role"] == "fast", f"expected fast role: {call}")
            require(
                call.get("effort") == "low",
                f"classifier must request effort='low' deduction: {call}",
            )
            item_schema = call["json_schema"]["properties"]["results"]["items"]  # type: ignore[index]
            require(
                item_schema["required"] == ["id", "rationale", "intent"],
                f"rationale must precede intent in required schema order: {item_schema}",
            )
            require(
                list(item_schema["properties"].keys()) == ["id", "rationale", "intent"],
                f"rationale must precede intent in property order: {item_schema}",
            )

            # Second pass must be a 0-work cache hit.
            second = staffing_classify.classify_board(repo)
            require(
                second == {"classified": 0, "pending": 0},
                f"expected warm cache on second pass: {second}",
            )

        # Verify Rust manna-core reads every Python-written cache entry with exact hash parity!
        no_spawn_env = dict(base_env)
        no_spawn_env["AGENT_DO_MANNA_AI"] = "0"
        state_proc = subprocess.run(
            [str(manna_bin), "state", "--json"],
            cwd=repo,
            env=no_spawn_env,
            check=True,
            capture_output=True,
            text=True,
        )
        state = json.loads(state_proc.stdout)
        require(
            state["staffing"]["valid"] is True,
            f"invalid staffing policy: {state['staffing']}",
        )
        require(
            state["staffing"]["defaults"]["default_intent"] == "engineering",
            f"unexpected default_intent: {state['staffing']['defaults']}",
        )
        by_id = {row["id"]: row for row in state["all"]}
        for issue_id, (intent, runtime, model, level) in created_expect.items():
            resolved = by_id[issue_id]["dispatch_resolved"]
            require(
                resolved["intent"] == intent,
                f"{issue_id}: Rust did not pick up cached intent {intent!r} (got {resolved}); check rubric/item hash parity!",
            )
            require(resolved["intent_source"] == "inferred", f"{issue_id}: {resolved}")
            require(resolved["runtime"] == runtime, f"{issue_id}: {resolved}")
            require(resolved["model"] == model, f"{issue_id}: {resolved}")
            require(resolved["level"] == level, f"{issue_id}: {resolved}")
            require(
                resolved["rationale"]
                == f"Core responsibility maps cleanly to {intent}.",
                f"{issue_id}: rationale did not round-trip into Rust state: {resolved}",
            )

    print("manna staffing v3 classification & Rust parity tests passed")


if __name__ == "__main__":
    main()

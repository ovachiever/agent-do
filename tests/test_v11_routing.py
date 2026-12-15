#!/usr/bin/env python3
"""Focused routing and nudge regression tests for v1.1."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
TEST_HOME = tempfile.TemporaryDirectory()
TEST_AGENT_DO_HOME = Path(TEST_HOME.name)

# This file simulates multi-session coord scenarios via hook payload
# fixtures; a real session's pinned identity would collapse them into one
# writer (env dicts here are os.environ copies, including raw subprocess
# calls that bypass run()). Scrub once at module level.
for variable in json.loads((ROOT / "lib/launch-identity.json").read_text())["clear"]:
    os.environ.pop(variable["name"], None)
os.environ["AGENT_DO_HOME"] = str(TEST_AGENT_DO_HOME)
os.environ["AGENT_DO_COORD_PID"] = str(os.getpid())
os.environ["AGENT_DO_COORD_PID_START"] = subprocess.check_output(
    ["ps", "-p", str(os.getpid()), "-o", "lstart="], text=True
).strip()
os.environ["PATH"] = str(ROOT) + os.pathsep + os.environ.get("PATH", "")

from registry import load_registry, match_prompt_tools, find_raw_cli_equivalent  # noqa: E402


def run(
    *args: str, input_text: str | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    run_env.setdefault("AGENT_DO_HOME", str(TEST_AGENT_DO_HOME))
    run_env.setdefault("AGENT_DO_SUGGEST_AI", "0")
    run_env.setdefault("AGENT_DO_HOOK_AI", "0")
    run_env.setdefault("AGENT_DO_HOOK_RUNTIME", "claude")
    run_env.setdefault("AGENT_DO_BOOTSTRAP_PROMPT_MODE", "disabled")
    return subprocess.run(
        list(args),
        cwd=ROOT,
        input=input_text,
        text=True,
        capture_output=True,
        env=run_env,
        check=False,
    )


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> int:
    registry = load_registry()

    vercel_matches = match_prompt_tools(
        registry, "deploy this on vercel and check logs", limit=3
    )
    require(vercel_matches, "expected shared prompt matches for vercel")
    require(
        vercel_matches[0]["tool"] == "vercel",
        f"unexpected top prompt match: {vercel_matches}",
    )

    resend_matches = match_prompt_tools(
        registry, "verify resend dkim and spf records for this domain", limit=3
    )
    require(resend_matches, "expected shared prompt matches for resend")
    require(
        resend_matches[0]["tool"] == "resend",
        f"unexpected resend prompt match: {resend_matches}",
    )

    browse_equivalent = find_raw_cli_equivalent(registry, "npx playwright test")
    require(
        browse_equivalent is not None,
        "expected a shared raw-command equivalent for playwright",
    )
    require(
        browse_equivalent["tool"] == "browse",
        f"unexpected raw equivalent: {browse_equivalent}",
    )
    require(
        browse_equivalent["replacement"] == "agent-do browse",
        f"unexpected browse replacement: {browse_equivalent}",
    )

    prompt_result = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text='{"prompt":"deploy this on vercel and check logs"}',
    )
    require(
        prompt_result.returncode == 0, f"prompt-router failed: {prompt_result.stderr}"
    )
    require(
        prompt_result.stdout.strip() == "",
        f"expected no non-AI tool suggestion, got: {prompt_result.stdout}",
    )

    design_result = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text='{"prompt":"check the design quality of this page"}',
    )
    require(
        design_result.returncode == 0,
        f"design prompt-router failed: {design_result.stderr}",
    )
    require(
        design_result.stdout.strip() == "",
        f"expected no non-AI design keyword route, got: {design_result.stdout}",
    )

    mail_result = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text='{"prompt":"check my mail inbox for the latest verification code"}',
    )
    require(
        mail_result.returncode == 0, f"mail prompt-router failed: {mail_result.stderr}"
    )
    require(
        mail_result.stdout.strip() == "",
        f"expected no non-AI email suggestion, got: {mail_result.stdout}",
    )

    gh_prompt = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text='{"prompt":"what PRs need me on GitHub"}',
    )
    require(gh_prompt.returncode == 0, f"gh prompt-router failed: {gh_prompt.stderr}")
    require(
        gh_prompt.stdout.strip() == "",
        f"expected no non-AI gh suggestion, got: {gh_prompt.stdout}",
    )

    gh_awaiting_prompt = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text='{"prompt":"which PRs are awaiting my review on GitHub"}',
    )
    require(
        gh_awaiting_prompt.returncode == 0,
        f"gh awaiting prompt-router failed: {gh_awaiting_prompt.stderr}",
    )
    require(
        gh_awaiting_prompt.stdout.strip() == "",
        f"expected no non-AI gh awaiting suggestion, got: {gh_awaiting_prompt.stdout}",
    )

    spec_prompt_result = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text='{"prompt":"write a change proposal and spec package for this feature"}',
    )
    require(
        spec_prompt_result.returncode == 0,
        f"spec prompt-router failed: {spec_prompt_result.stderr}",
    )
    require(
        spec_prompt_result.stdout.strip() == "",
        f"expected no non-AI spec suggestion, got: {spec_prompt_result.stdout}",
    )

    completion_prompts = [
        "continue",
        "agreed, continue",
        "what's left",
        "how's it going",
        "where we at",
    ]
    for completion_prompt in completion_prompts:
        completion_result = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text=json.dumps({"prompt": completion_prompt}),
        )
        require(
            completion_result.returncode == 0,
            f"completion prompt-router failed: {completion_result.stderr}",
        )
        completion_payload = json.loads(completion_result.stdout)
        completion_context = completion_payload["hookSpecificOutput"][
            "additionalContext"
        ]
        require(
            "## Completion Check" in completion_context,
            f"expected completion check context, got: {completion_context}",
        )
        require(
            "primary goal is already complete" in completion_context,
            f"unexpected completion check wording: {completion_context}",
        )

    playwright_nudge = run(
        "python3",
        "hooks/claude/agent-do-pretooluse-check.py",
        input_text='{"tool_name":"Bash","tool_input":{"command":"npx playwright test"}}',
    )
    require(
        playwright_nudge.returncode == 0,
        f"pretool hook failed: {playwright_nudge.stderr}",
    )
    playwright_payload = json.loads(playwright_nudge.stdout)
    playwright_context = playwright_payload["hookSpecificOutput"]["additionalContext"]
    require(
        "HARD NUDGE:" in playwright_context,
        f"expected hard nudge wording, got: {playwright_context}",
    )
    require(
        "agent-do browse" in playwright_context,
        f"expected browse replacement, got: {playwright_context}",
    )

    ios_nudge = run(
        "python3",
        "hooks/claude/agent-do-pretooluse-check.py",
        input_text='{"tool_name":"Bash","tool_input":{"command":"xcrun simctl io booted screenshot /tmp/out.png"}}',
    )
    require(ios_nudge.returncode == 0, f"ios pretool hook failed: {ios_nudge.stderr}")
    ios_payload = json.loads(ios_nudge.stdout)
    ios_context = ios_payload["hookSpecificOutput"]["additionalContext"]
    require(
        "agent-do ios screenshot" in ios_context,
        f"expected ios replacement, got: {ios_context}",
    )

    docs_fetch_nudge = run(
        "python3",
        "hooks/claude/agent-do-pretooluse-check.py",
        input_text='{"tool_name":"Bash","tool_input":{"command":"curl https://raw.githubusercontent.com/example/project/main/docs/api.md"}}',
    )
    require(
        docs_fetch_nudge.returncode == 0,
        f"docs fetch pretool hook failed: {docs_fetch_nudge.stderr}",
    )
    docs_fetch_payload = json.loads(docs_fetch_nudge.stdout)
    docs_fetch_context = docs_fetch_payload["hookSpecificOutput"]["additionalContext"]
    require(
        "agent-do context fetch https://raw.githubusercontent.com/example/project/main/docs/api.md"
        in docs_fetch_context,
        f"expected context fetch nudge, got: {docs_fetch_context}",
    )

    # Codex now supports `hookSpecificOutput.additionalContext` on PreToolUse
    # (May 2026 hooks release). The Codex-specific wrapper file was deleted;
    # Codex's `~/.codex/hooks/agent-do-pretooluse-check.py` runpy-passes
    # through to this repo's hook directly. AGENT_DO_HOOK_RUNTIME=codex no
    # longer suppresses output: the hook emits the same nudge in both
    # runtimes, and Codex consumes it.
    codex_direct = run(
        "python3",
        "hooks/claude/agent-do-pretooluse-check.py",
        input_text='{"tool_name":"Bash","tool_input":{"command":"npx playwright test"}}',
        env={"AGENT_DO_HOOK_RUNTIME": "codex"},
    )
    require(
        codex_direct.returncode == 0,
        f"codex direct pretool failed: {codex_direct.stderr}",
    )
    codex_payload = json.loads(codex_direct.stdout)
    codex_context = codex_payload["hookSpecificOutput"]["additionalContext"]
    require(
        "agent-do browse" in codex_context,
        f"codex runtime should emit the same browse nudge as claude, got: {codex_context}",
    )

    offline = run("python3", "bin/pattern-matcher", "--json", "deploy this on vercel")
    require(offline.returncode == 0, f"pattern matcher failed: {offline.stderr}")
    offline_payload = json.loads(offline.stdout)
    require(
        offline_payload["tool"] == "vercel",
        f"unexpected offline tool: {offline_payload}",
    )
    require(
        offline_payload["command"] == "deploy",
        f"unexpected offline command: {offline_payload}",
    )
    require(
        offline_payload.get("from_registry_routing") is True,
        f"expected registry-driven offline routing, got: {offline_payload}",
    )

    gh_offline = run(
        "python3", "bin/pattern-matcher", "--json", "what PRs need me on GitHub"
    )
    require(
        gh_offline.returncode == 0, f"gh pattern matcher failed: {gh_offline.stderr}"
    )
    gh_payload = json.loads(gh_offline.stdout)
    require(gh_payload["tool"] == "gh", f"unexpected gh offline tool: {gh_payload}")
    require(
        gh_payload["command"] == "inbox",
        f"expected gh inbox for actionable PR prompt: {gh_payload}",
    )

    gh_awaiting = run(
        "python3", "bin/pattern-matcher", "--json", "which PRs are awaiting my review"
    )
    require(
        gh_awaiting.returncode == 0,
        f"gh awaiting pattern matcher failed: {gh_awaiting.stderr}",
    )
    gh_awaiting_payload = json.loads(gh_awaiting.stdout)
    require(
        gh_awaiting_payload["tool"] == "gh",
        f"unexpected gh awaiting tool: {gh_awaiting_payload}",
    )
    require(
        gh_awaiting_payload["command"] == "awaiting",
        f"expected gh awaiting for awaiting-review prompt: {gh_awaiting_payload}",
    )

    suggest = run("./agent-do", "suggest", "deploy this on vercel", "--json")
    require(suggest.returncode == 0, f"suggest failed: {suggest.stderr}")
    suggest_payload = json.loads(suggest.stdout)
    require(
        suggest_payload["results"], f"expected suggest results, got: {suggest_payload}"
    )
    require(
        suggest_payload["results"][0]["tool"] == "vercel",
        f"unexpected suggest result: {suggest_payload}",
    )

    docs_suggest = run(
        "./agent-do", "suggest", "use latest TanStack Query docs", "--json"
    )
    require(docs_suggest.returncode == 0, f"docs suggest failed: {docs_suggest.stderr}")
    docs_suggest_payload = json.loads(docs_suggest.stdout)
    require(
        docs_suggest_payload["results"],
        f"expected docs suggest results, got: {docs_suggest_payload}",
    )
    docs_top = docs_suggest_payload["results"][0]
    require(
        docs_top["tool"] == "context",
        f"expected context suggestion, got: {docs_suggest_payload}",
    )
    require(
        docs_top["primary"]
        == "agent-do context retrieve 'use latest TanStack Query docs' --fresh --prefer-latest --max-tokens 8000",
        f"expected query-specific retrieve command, got: {docs_top}",
    )

    # Intent-bound nudges (docs retrieval, design toolkit, coord advisory) are
    # gated by the AI classifier. With AI off (test default), the hook must be
    # SILENT on these even for prompts that look like clear keyword matches.
    # This was a deliberate structural change: the old keyword paths produced
    # false positives on forwarded narratives mentioning "docs"/"api" as a
    # topic. The agent-first audit principle is: emit only when the classifier
    # confirms intent, otherwise stay silent.
    docs_prompt = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text=json.dumps({"prompt": "use latest TanStack Query docs"}),
    )
    require(
        docs_prompt.returncode == 0, f"docs prompt-router failed: {docs_prompt.stderr}"
    )
    # With AI off, the hook should produce no output (silent fallthrough).
    require(
        docs_prompt.stdout.strip() == "",
        f"expected silent fallthrough with AI off, got: {docs_prompt.stdout!r}",
    )

    # Forwarded handoff prompts that mention "docs"/"api" as a topic must also
    # produce no false-positive nudges. This was the live misfire that
    # motivated the structural fix.
    forwarded_handoff = (
        "## For Codex review: the full package\n\n"
        "Three things, one architecture. The agent-do contracts proposal at "
        "`.handoff/AGENT-DO-CONTRACTS-PLAN.md` operationalizes the README's "
        "five-beat mental model. The full session handoff has the api build, "
        "context redesign, and audit. Team-sharing folds in via scope metadata.\n\n"
        "### Coord and docs\n\n"
        "agent-do context retrieve respects scope. Tools declare contracts. "
        "Review this handoff, then react in writing with blockers.\n"
    )
    forwarded = run(
        "python3",
        "hooks/claude/agent-do-prompt-router.py",
        input_text=json.dumps({"prompt": forwarded_handoff}),
    )
    require(
        forwarded.returncode == 0, f"forwarded handoff hook failed: {forwarded.stderr}"
    )
    require(
        forwarded.stdout.strip() == "",
        f"forwarded handoff must produce no nudges with AI off, got: {forwarded.stdout!r}",
    )

    find = run("./agent-do", "find", "playwright", "--json")
    require(find.returncode == 0, f"find failed: {find.stderr}")
    find_payload = json.loads(find.stdout)
    require(find_payload["results"], f"expected find results, got: {find_payload}")
    require(
        find_payload["results"][0]["tool"] == "browse",
        f"unexpected find result: {find_payload}",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        project = Path(tmpdir)
        (project / "package.json").write_text(
            '{"dependencies":{"next":"15.0.0"}}', encoding="utf-8"
        )
        (project / "vercel.json").write_text("{}", encoding="utf-8")
        (project / "README.md").write_text(
            "Use agent-do browse for web verification", encoding="utf-8"
        )

        project_suggest = run(
            "./agent-do", "suggest", "--project", "--cwd", str(project), "--json"
        )
        require(
            project_suggest.returncode == 0,
            f"project suggest failed: {project_suggest.stderr}",
        )
        project_payload = json.loads(project_suggest.stdout)
        require(
            "vercel" in project_payload["signals"],
            f"expected vercel signal, got: {project_payload}",
        )
        require(
            project_payload["results"],
            f"expected project results, got: {project_payload}",
        )
        require(
            project_payload["results"][0]["tool"] in {"vercel", "browse"},
            f"unexpected project top tool: {project_payload}",
        )

        hook_input = json.dumps({"cwd": str(project)})
        session_hook = run(
            "bash", "hooks/claude/agent-do-session-start.sh", input_text=hook_input
        )
        require(
            session_hook.returncode == 0, f"session hook failed: {session_hook.stderr}"
        )
        session_payload = json.loads(session_hook.stdout)
        additional = session_payload["hookSpecificOutput"]["additionalContext"]
        # `suggest --project` is an on-demand command, never a session-start
        # one: against a real repo it needs longer than a session hook can wait,
        # so the section it fed was killed before it rendered and paid for
        # nothing. The discovery hint stays — that is what points at the
        # command when someone actually wants it.
        require(
            "Project-Scoped agent-do Tools" not in additional,
            f"session start must not run suggest --project, got: {additional}",
        )
        require(
            "agent-do suggest --project" in additional,
            f"expected project discovery hint, got: {additional}",
        )

    with tempfile.TemporaryDirectory() as tmpdir:
        project = Path(tmpdir)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / "AGENTS.md").write_text(
            "Use agent-do zpc in this repo.\n", encoding="utf-8"
        )

        env = os.environ.copy()
        env["AGENT_DO_HOME"] = str(project / ".agent-do-home")
        env["PATH"] = f"{ROOT}:{env.get('PATH', '')}"
        env["AGENT_DO_BOOTSTRAP_PROMPT_MODE"] = "native"
        env["AGENT_DO_BOOTSTRAP_AUTO_RESPONSE"] = "bootstrap"

        bootstrap_hook = run(
            "bash",
            "hooks/claude/agent-do-session-start.sh",
            input_text=json.dumps({"cwd": str(project)}),
            env=env,
        )
        require(
            bootstrap_hook.returncode == 0,
            f"bootstrap session hook failed: {bootstrap_hook.stderr}",
        )
        require(
            (project / ".zpc").is_dir(),
            "expected native bootstrap hook to initialize .zpc",
        )
        require(
            (project / ".manna" / "workflow.yaml").is_file(),
            "expected native bootstrap hook to initialize the Manna workflow",
        )
        require(
            (project / ".manna" / "federation.yaml").is_file(),
            "expected native bootstrap hook to initialize federation identity",
        )
        require(
            (project / ".handoff" / "README.md").is_file(),
            "expected native bootstrap hook to initialize the handoff root",
        )

        bootstrap_payload = json.loads(bootstrap_hook.stdout)
        bootstrap_context = bootstrap_payload["hookSpecificOutput"]["additionalContext"]
        require(
            "Bootstrap Opportunity" not in bootstrap_context,
            f"did not expect fallback bootstrap context: {bootstrap_context}",
        )

    with tempfile.TemporaryDirectory() as tmpdir:
        project = Path(tmpdir)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / "README.md").write_text("coord hook test", encoding="utf-8")

        env = os.environ.copy()
        env["AGENT_DO_HOME"] = str(project / ".agent-do-home")

        first_env = dict(env)
        first_env.update(
            CLAUDE_SESSION_ID="alpha-123", AGENT_DO_COORD_SESSION="alpha-123"
        )
        first_hook = run(
            "bash",
            "hooks/claude/agent-do-session-start.sh",
            input_text=json.dumps({"cwd": str(project), "session_id": "alpha-123"}),
            env=first_env,
        )
        require(
            first_hook.returncode == 0,
            f"first coord session hook failed: {first_hook.stderr}",
        )
        first_payload = json.loads(first_hook.stdout)
        first_additional = first_payload["hookSpecificOutput"]["additionalContext"]
        require(
            "Coord Interrupts" not in first_additional,
            f"unexpected coord interrupt context for first session: {first_additional}",
        )
        require(
            "Coord Focus Reminder" not in first_additional,
            f"unexpected coord focus reminder for first session: {first_additional}",
        )

        second_env = dict(env)
        second_env.update(
            CLAUDE_SESSION_ID="beta-456", AGENT_DO_COORD_SESSION="beta-456"
        )
        second_hook = run(
            "bash",
            "hooks/claude/agent-do-session-start.sh",
            input_text=json.dumps({"cwd": str(project), "session_id": "beta-456"}),
            env=second_env,
        )
        require(
            second_hook.returncode == 0,
            f"second coord session hook failed: {second_hook.stderr}",
        )
        second_payload = json.loads(second_hook.stdout)
        second_additional = second_payload["hookSpecificOutput"]["additionalContext"]
        require(
            "Coord Focus Reminder" in second_additional,
            f"expected coord focus reminder, got: {second_additional}",
        )
        require(
            "agent-do coord focus set" in second_additional,
            f"expected coord focus hint, got: {second_additional}",
        )

        quiet_prompt = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text=json.dumps(
                {
                    "prompt": "could you tell me whether agent-do suggest uses an AI model?",
                    "cwd": str(project),
                    "session_id": "beta-456",
                }
            ),
            env=second_env,
        )
        require(
            quiet_prompt.returncode == 0,
            f"quiet coord prompt-router failed: {quiet_prompt.stderr}",
        )
        require(
            quiet_prompt.stdout.strip() == "",
            f"did not expect coord noise for discussion prompt, got: {quiet_prompt.stdout}",
        )

        work_prompt = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text=json.dumps(
                {
                    "prompt": "fix the render config in this repo",
                    "cwd": str(project),
                    "session_id": "beta-456",
                }
            ),
            env=second_env,
        )
        require(
            work_prompt.returncode == 0,
            f"work coord prompt-router failed: {work_prompt.stderr}",
        )
        work_payload = json.loads(work_prompt.stdout)
        work_context = work_payload["hookSpecificOutput"]["additionalContext"]
        require(
            "Coord Focus Required" in work_context,
            f"expected coord focus context, got: {work_context}",
        )
        require(
            "agent-do coord focus set" in work_context,
            f"expected focus command, got: {work_context}",
        )
        require(
            work_payload.get("decision") != "block",
            f"did not expect blocking hook output: {work_payload}",
        )

        docs_prompt = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text=json.dumps(
                {
                    "prompt": "update docs, clean repo, update readme, do the thang and THEN push",
                    "cwd": str(project),
                    "session_id": "beta-456",
                }
            ),
            env=second_env,
        )
        require(
            docs_prompt.returncode == 0,
            f"docs prompt-router failed: {docs_prompt.stderr}",
        )
        docs_payload = json.loads(docs_prompt.stdout)
        docs_context = docs_payload["hookSpecificOutput"]["additionalContext"]
        require(
            "Coord Focus Required" in docs_context,
            f"expected coord focus context for docs work prompt, got: {docs_prompt.stdout}",
        )
        require(
            "agent-do context search" not in docs_context,
            f"did not expect context nudge in coord context: {docs_context}",
        )
        require(
            docs_payload.get("decision") != "block",
            f"did not expect blocking hook output: {docs_payload}",
        )

        subprocess.run(
            [
                str(ROOT / "agent-do"),
                "coord",
                "focus",
                "set",
                "render work",
                "--path",
                "web-console/render.yaml",
                "--json",
            ],
            cwd=project,
            env=first_env,
            text=True,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            [
                str(ROOT / "agent-do"),
                "coord",
                "claim",
                "web-console/render.yaml",
                "--reason",
                "service render config update",
                "--json",
            ],
            cwd=project,
            env=first_env,
            text=True,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            [
                str(ROOT / "agent-do"),
                "coord",
                "focus",
                "set",
                "review overlap",
                "--path",
                "web-console/render.yaml",
                "--json",
            ],
            cwd=project,
            env=second_env,
            text=True,
            capture_output=True,
            check=True,
        )

        overlap_hook = run(
            "bash",
            "hooks/claude/agent-do-session-start.sh",
            input_text=json.dumps({"cwd": str(project), "session_id": "beta-456"}),
            env=second_env,
        )
        require(
            overlap_hook.returncode == 0,
            f"overlap coord session hook failed: {overlap_hook.stderr}",
        )
        overlap_payload = json.loads(overlap_hook.stdout)
        overlap_additional = overlap_payload["hookSpecificOutput"]["additionalContext"]
        require(
            "Coord Interrupts" in overlap_additional,
            f"expected coord interrupts, got: {overlap_additional}",
        )
        require(
            "contention" in overlap_additional,
            f"expected contention interrupt, got: {overlap_additional}",
        )

        coord_prompt = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text=json.dumps(
                {
                    "prompt": "please review the other agent's work so we do not conflict",
                    "cwd": str(project),
                    "session_id": "beta-456",
                }
            ),
            env=second_env,
        )
        require(
            coord_prompt.returncode == 0,
            f"coord prompt-router failed: {coord_prompt.stderr}",
        )
        coord_prompt_payload = json.loads(coord_prompt.stdout)
        coord_prompt_context = coord_prompt_payload["hookSpecificOutput"][
            "additionalContext"
        ]
        require(
            "Coord Focus Required" in coord_prompt_context,
            f"expected coord focus context, got: {coord_prompt_context}",
        )
        require(
            "coord interrupt is active" in coord_prompt_context,
            f"expected interrupt reason, got: {coord_prompt_context}",
        )
        require(
            coord_prompt_payload.get("decision") != "block",
            f"did not expect blocking hook output: {coord_prompt_payload}",
        )

    # Shell and hooks share one coord identity (mn-812cd9): an acknowledgment
    # made from the shell quiets the hook's reminder, an unresolved action
    # drop keeps reminding at work boundaries, and a different session still
    # sees the delivery.
    with tempfile.TemporaryDirectory() as tmpdir:
        project = Path(tmpdir)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / "README.md").write_text("hook identity test", encoding="utf-8")
        base = os.environ.copy()
        base["AGENT_DO_HOME"] = str(project / ".agent-do-home")
        base["AGENT_DO_HOOK_AI"] = "off"
        for key in (
            "AGENT_DO_COORD_SESSION",
            "CODEX_THREAD_ID",
            "CLAUDE_THREAD_ID",
            "CLAUDE_SESSION_ID",
            "CLAUDE_AGENT_ID",
            "CLAUDE_CODE_SESSION_ID",
            "TMUX_PANE",
        ):
            base.pop(key, None)
        lead_shell = dict(base, AGENT_DO_COORD_SESSION="lead-session-0001")
        other_shell = dict(base, AGENT_DO_COORD_SESSION="other-session-0002")
        sender = dict(base, CODEX_THREAD_ID="sender-9")
        lead_id = json.loads(
            subprocess.run(
                [str(ROOT / "agent-do"), "coord", "whoami", "--json"],
                cwd=project,
                env=lead_shell,
                text=True,
                capture_output=True,
                check=True,
            ).stdout
        )["agent_id"]
        other_id = json.loads(
            subprocess.run(
                [str(ROOT / "agent-do"), "coord", "whoami", "--json"],
                cwd=project,
                env=other_shell,
                text=True,
                capture_output=True,
                check=True,
            ).stdout
        )["agent_id"]
        subprocess.run(
            [
                str(ROOT / "agent-do"),
                "coord",
                "focus",
                "set",
                "lead lane",
                "--path",
                "src",
                "--json",
            ],
            cwd=project,
            env=lead_shell,
            text=True,
            capture_output=True,
            check=True,
        )

        def drop(args: list[str]) -> dict:
            out = subprocess.run(
                [str(ROOT / "agent-do"), "coord", "drop", "add", *args, "--json"],
                cwd=project,
                env=sender,
                text=True,
                capture_output=True,
                check=True,
            )
            return json.loads(out.stdout)["drop"]

        info = drop([".dev/notes.md", "--for", "any", "--note", "fyi"])
        action = drop(
            [".dev/todo.md", "--for", lead_id, "--note", "please do", "--action"]
        )

        def hook_for(
            session_id: str, prompt: str = "fix the build in this repo now"
        ) -> str:
            proc = run(
                "python3",
                "hooks/claude/agent-do-prompt-router.py",
                input_text=json.dumps(
                    {"prompt": prompt, "cwd": str(project), "session_id": session_id}
                ),
                env=base,
            )
            require(proc.returncode == 0, f"prompt-router failed: {proc.stderr}")
            if not proc.stdout.strip():
                return ""
            payload = json.loads(proc.stdout)
            return payload.get("hookSpecificOutput", {}).get("additionalContext", "")

        before = hook_for("lead-session-0001")
        require(
            action["id"] in before,
            f"hook must remind the lead of the unread action drop: {before}",
        )
        require(
            info["id"] not in before,
            f"an informational drop is never a blocker in the router: {before}",
        )
        require(
            lead_id not in before.split("Active peers:")[-1],
            f"the hook must not list the lead's own shell as a peer: {before}",
        )

        subprocess.run(
            [str(ROOT / "agent-do"), "coord", "drop", "ack", action["id"], "--json"],
            cwd=project,
            env=lead_shell,
            text=True,
            capture_output=True,
            check=True,
        )
        after_ack = hook_for("lead-session-0001")
        require(
            action["id"] in after_ack and "unresolved" in after_ack,
            f"an acknowledged action drop keeps reminding until resolved: {after_ack}",
        )
        quiet = hook_for("lead-session-0001", "what does this hook do, just curious?")
        require(
            quiet == "" or action["id"] not in quiet,
            f"reminders belong to work boundaries, not every question: {quiet}",
        )

        subprocess.run(
            [
                str(ROOT / "agent-do"),
                "coord",
                "drop",
                "resolve",
                action["id"],
                "--reason",
                "done",
                "--json",
            ],
            cwd=project,
            env=lead_shell,
            text=True,
            capture_output=True,
            check=True,
        )
        after_resolve = hook_for("lead-session-0001")
        require(
            action["id"] not in after_resolve,
            f"a resolved drop stops nudging the hook: {after_resolve}",
        )

        # Another session's hook is a different reader: the broadcast info
        # drop is still its notice, visible through session-start.
        other_start = run(
            "bash",
            "hooks/claude/agent-do-session-start.sh",
            input_text=json.dumps(
                {"cwd": str(project), "session_id": "other-session-0002"}
            ),
            env=base,
        )
        require(
            other_start.returncode == 0, f"session-start failed: {other_start.stderr}"
        )
        other_context = json.loads(other_start.stdout)["hookSpecificOutput"][
            "additionalContext"
        ]
        require(
            info["id"] in other_context,
            f"session-start shows the broadcast to another reader: {other_context}",
        )
        subprocess.run(
            [str(ROOT / "agent-do"), "coord", "drop", "ack", info["id"], "--json"],
            cwd=project,
            env=other_shell,
            text=True,
            capture_output=True,
            check=True,
        )
        other_again = run(
            "bash",
            "hooks/claude/agent-do-session-start.sh",
            input_text=json.dumps(
                {"cwd": str(project), "session_id": "other-session-0002"}
            ),
            env=base,
        )
        other_context_again = json.loads(other_again.stdout)["hookSpecificOutput"][
            "additionalContext"
        ]
        require(
            info["id"] not in other_context_again,
            f"the shell's ack quiets session-start for the same session: {other_context_again}",
        )
        require(
            other_id not in other_context_again.split("Active peers:")[-1],
            f"session-start must not list its own session as a peer: {other_context_again}",
        )

    with tempfile.TemporaryDirectory() as telemetry_home:
        env = os.environ.copy()
        env["AGENT_DO_HOME"] = telemetry_home

        clear = run("./agent-do", "nudges", "clear", "--json", env=env)
        require(clear.returncode == 0, f"nudges clear failed: {clear.stderr}")

        _ = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text='{"prompt":"deploy this on vercel"}',
            env=env,
        )
        _ = run(
            "python3",
            "hooks/claude/agent-do-prompt-router.py",
            input_text='{"prompt":"continue"}',
            env=env,
        )
        _ = run(
            "python3",
            "hooks/claude/agent-do-pretooluse-check.py",
            input_text='{"tool_name":"Bash","tool_input":{"command":"npx playwright test"}}',
            env=env,
        )

        stats = run("./agent-do", "nudges", "stats", "--json", env=env)
        require(stats.returncode == 0, f"nudges stats failed: {stats.stderr}")
        stats_payload = json.loads(stats.stdout)
        require(
            stats_payload["total_events"] >= 2,
            f"expected telemetry events, got: {stats_payload}",
        )
        require(
            "prompt_router" in stats_payload["sources"],
            f"missing prompt router telemetry: {stats_payload}",
        )
        require(
            "pretool" in stats_payload["sources"],
            f"missing pretool telemetry: {stats_payload}",
        )

    with tempfile.TemporaryDirectory() as cache_home:
        cache_code = """
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path('lib').resolve()))
from cache import cache_result, check_cache, fuzzy_match, note_route_outcome

project_a = '/tmp/project-a'
project_b = '/tmp/project-b'

cache_result('deploy app', {'tool': 'render', 'command': 'deploy'}, project_scope=project_a, route_source='llm')
cache_result('deploy app', {'tool': 'vercel', 'command': 'deploy'}, project_scope='', route_source='llm')
note_route_outcome('deploy app', {'tool': 'render', 'command': 'deploy'}, success=True, project_scope=project_a, route_source='llm')
note_route_outcome('deploy app', {'tool': 'vercel', 'command': 'deploy'}, success=False, project_scope='', route_source='llm')

cache_result('deploy service', {'tool': 'render', 'command': 'deploy'}, project_scope=project_a, route_source='llm')
note_route_outcome('deploy service', {'tool': 'render', 'command': 'deploy'}, success=True, project_scope=project_a, route_source='llm')
cache_result('deploy site', {'tool': 'vercel', 'command': 'deploy'}, project_scope='', route_source='llm')
note_route_outcome('deploy site', {'tool': 'vercel', 'command': 'deploy'}, success=False, project_scope='', route_source='llm')

print(json.dumps({
  'exact_project': check_cache('deploy app', project_scope=project_a),
  'exact_global': check_cache('deploy app', project_scope=project_b),
  'fuzzy_project': fuzzy_match('deploy production app', threshold=0.2, project_scope=project_a),
}))
"""
        env = os.environ.copy()
        env["AGENT_DO_HOME"] = cache_home
        cache_proc = run("python3", "-c", cache_code, env=env)
        require(
            cache_proc.returncode == 0,
            f"cache regression script failed: {cache_proc.stderr}",
        )
        cache_payload = json.loads(cache_proc.stdout)
        require(
            cache_payload["exact_project"]["tool"] == "render",
            f"expected project-scoped exact cache, got: {cache_payload}",
        )
        require(
            cache_payload["exact_global"]["tool"] == "vercel",
            f"expected global exact cache, got: {cache_payload}",
        )
        require(
            cache_payload["fuzzy_project"]["tool"] == "render",
            f"expected fuzzy project bias toward render, got: {cache_payload}",
        )

    print("v1.1 routing tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

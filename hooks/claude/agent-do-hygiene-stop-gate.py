#!/usr/bin/env python3
"""Turn-end repository hygiene checks shared by all seven runtime adapters."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))


def lint(root: str, manifest: dict) -> dict:
    import hygiene_turn_ledger as ledger

    # Use the session state directory, never the repository release tree.
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", dir=ledger.directory()
    ) as handle:
        json.dump(manifest, handle)
        handle.flush()
        command = [
            str(ROOT / "agent-do"),
            "hygiene",
            "lint",
            "--turn-manifest",
            handle.name,
            "--json",
        ]
        canonical_docs = {
            "README.md",
            "AGENTS.md",
            "CLAUDE.md",
            "ARCHITECTURE.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            "CHANGELOG.md",
        }
        inventory_sources = {
            "lib/runtimes.json",
            "lib/launch-identity.json",
            "registry.yaml",
            "models.yaml",
            ".hygiene.yaml",
        }
        if manifest["deleted_or_moved"] or any(
            path in canonical_docs
            or path in inventory_sources
            or (path.startswith("docs/") and path.endswith(".md"))
            or (path.startswith("hooks/") and path.count("/") >= 2)
            for path in manifest["touched"] + manifest["created_untracked"]
        ):
            command.append("--check-docs")
        with subprocess.Popen(
            command,
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        ) as process:
            try:
                output, _ = process.communicate(timeout=24)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                raise ValueError("hygiene lint exceeded the Stop time budget") from None
        if process.returncode not in (0, 1):
            raise ValueError(
                "hygiene lint failed; run agent-do hygiene lint --json to diagnose"
            )
        result = json.loads(output)
        if (
            not isinstance(result, dict)
            or result.get("schema") != "hygiene-audit-v1"
            or result.get("success") is not True
            or result.get("errors")
            or not isinstance(result.get("findings"), list)
        ):
            raise ValueError("hygiene lint returned an incomplete report")
        return result


def run(payload: dict) -> dict:
    import hygiene_turn_ledger as ledger

    if os.environ.get("AGENT_DO_HYGIENE") == "0":
        return {}
    event = payload.get("hook_event_name") or "Stop"
    if event not in {"Stop", "stop"} or payload.get("status") in {"aborted", "error"}:
        return {}
    key = ledger.session_key(payload)
    if key is None:
        return {}
    state, manifest = ledger.manifest(key)
    if not any(manifest.values()):
        if state:
            ledger.clear_turn(key)
        return {}
    try:
        result = lint(state["root"], manifest)
    except (OSError, ValueError) as error:
        result = {
            "findings": [
                {"path": ".", "line": 1, "rule": "lint-error", "message": str(error)}
            ]
        }
    findings = result["findings"]
    if not findings:
        ledger.clear_turn(key)
        waivers = result.get("waivers", [])
        if waivers:
            if len(waivers) > 2:
                file_count = len({w["path"] for w in waivers})
                return {
                    "systemMessage": (
                        f"{ledger.GATE_MARKER}: clean "
                        f"({len(waivers)} attributed waivers across {file_count} files)"
                    )
                }
            receipt = "; ".join(
                f"{w['path']}:{w['line']} [{w['rule']}] {w['reason']}" for w in waivers
            )
            return {
                "systemMessage": f"{ledger.GATE_MARKER}: clean with attributed waivers: {receipt}"
            }
        return {}
    total = len(findings)
    bounce = state["bounce_count"]
    last = state["last_total_findings"]
    details = "\n".join(
        f"{f['path']}:{f.get('line', 1)} [{f['rule']}] {f['message']}" for f in findings
    )
    if bounce >= 2 or (bounce and total >= last):
        ledger.clear_turn(key)
        why = "two-block limit reached" if bounce >= 2 else "no reduction in findings"
        return {
            "systemMessage": f"{ledger.GATE_MARKER}: released with {total} residual findings ({why}).\n{details}"
        }
    reason = (
        f"{ledger.GATE_MARKER}: {total} findings, block {bounce + 1}/2.\n{details}\n"
        "Move scratch files into .dev/ or remove them, and resolve the listed hygiene findings before finishing. "
        "Keep evergreen docs in timeless present tense (put release-delta phrasing in CHANGELOG.md), "
        "sync doc counts/inventories when registries change, and repair broken documentation links. "
        "Use a reasoned hygiene-allow waiver only for an intentional exception."
    )
    ledger.record_block(key, total)
    answer = {"decision": "block", "reason": reason}
    if event == "stop":
        answer["followup_message"] = reason
    return answer


def main() -> None:
    if os.environ.get("AGENT_DO_HYGIENE") == "0":
        return
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if isinstance(payload, dict):
        answer = run(payload)
        if answer:
            print(json.dumps(answer))


if __name__ == "__main__":
    main()

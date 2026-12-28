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
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "tools/agent-hygiene"))
import first_principles_review as review  # noqa: E402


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
        sys.path.insert(0, str(ROOT / "tools/agent-hygiene"))
        import rules

        def triggers(path):
            target = Path(root) / path
            text = (
                target.read_text(errors="replace")
                if target.is_file() and not target.is_symlink()
                else ""
            )
            status = (
                "created_untracked" if path in manifest["created_untracked"] else None
            )
            return rules.doc_trigger_path(path, status, text)

        if manifest["deleted_or_moved"] or any(
            triggers(path)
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


def _review_turn(key: str, state: dict, manifest: dict, event: str, remaining: float):
    import hygiene_turn_ledger as ledger

    digest = None
    try:
        with review.review_deadline(remaining):
            needed, paths = review.needs_architectural_review(state["root"], manifest)
            if not needed:
                return None
            digest, _ = review.review_snapshot(state["root"], manifest, paths)
            if review.cached_receipt(digest):
                return None
            if state.get("review_blocked") and digest == state.get("review_digest"):
                result = {
                    "verdict": "block",
                    "summary": "Source and test contents are unchanged.",
                }
            else:
                result = review.review_manifest(
                    state["root"], manifest, timeout_seconds=min(22.0, remaining)
                )
            if (
                result["verdict"] == "pass"
                and result.get("skipped") != "review_unavailable"
            ):
                return None
            if result.get("skipped") == "review_unavailable":
                detail = "Rival-lab architectural review was unavailable; no clean review receipt was recorded."
            else:
                detail = "\n".join(
                    f"{f['path']}:{f['line']} [first-principles-shortcut] {f['message']} "
                    f"Remediation: {f['remediation']}"
                    for f in result.get("findings", [])
                ) or result.get("summary", "Architectural review blocked.")
            unavailable = result.get("executed") is False
    except (TimeoutError, subprocess.TimeoutExpired):
        detail = (
            "rival-lab architectural review exceeded the 22s inline Stop budget; "
            "run `agent-do hygiene lint --review --json` (120s budget) to complete "
            "the first-principles check and record the receipt before finishing."
        )
        unavailable = False
    except (OSError, ValueError):
        detail = "Rival-lab architectural review was unavailable; no clean review receipt was recorded."
        unavailable = True
    if state.get("review_blocked") or unavailable:
        ledger.clear_turn(key)
        limit = (
            " (one-review-block limit reached)" if state.get("review_blocked") else ""
        )
        return {"systemMessage": f"{ledger.GATE_MARKER}{limit}: {detail}"}
    ledger.record_review_block(key, digest)
    reason = f"{ledger.GATE_MARKER}: {detail}"
    answer = {"decision": "block", "reason": reason}
    if event == "stop":
        answer["followup_message"] = reason
    return answer


def run(payload: dict) -> dict:
    import hygiene_turn_ledger as ledger

    started = time.monotonic()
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
        answer = _review_turn(
            key, state, manifest, event, 26.0 - (time.monotonic() - started)
        )
        if answer is not None:
            return answer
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

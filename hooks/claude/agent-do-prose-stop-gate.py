#!/usr/bin/env python3
"""Universal 4-runtime turn-end prose quality Stop gate (`agent-do deai`).

Contract across Claude Code, Codex, Cursor, and Antigravity:
1. Respects `AGENT_DO_PROSE_LINT=0` opt-out (`0ms` silent `exit 0`).
2. Reads `lib/prose_turn_ledger.py` for THIS session (`discover_turn_documents`):
   - Never runs `git status` or Spotlight (`mdfind`), so sibling agents' files
     and pre-existing dirty documents never trigger false positives.
   - Applies source-wins deduplication when `<stem>.md` and `<stem>.pdf` (or
     `.docx`/`.pptx`/`.rtf`/`.odt`) both changed in the same turn, and points
     standalone rendered outputs back to any generator script run in the turn.
3. Runs `agent-do deai lint <paths...> --register auto --json`, adding `--pool`
   for multiple documents (with older-CLI fallback for unsupported options).
4. If clean: clears the session's turn ledger and exits `0` (emitting a 1-line
   `systemMessage` receipt only when inline `deai-allow` waivers were used).
5. If findings remain: enforces monotonic progress with a strict 2-bounce cap:
   - Blocks (`{"decision": "block", "reason": ...}`) on bounce 1 (`bounce_count == 0`),
     and at most once more (`bounce_count == 1`) ONLY when total hit count
     strictly decreased (`current_total_hits < last_total_hits`).
   - Releases cleanly (`clear_turn` + non-blocking `systemMessage` + `exit 0`)
     as soon as a revision makes zero progress (`current_total_hits >= last_total_hits`)
     or reaches `bounce_count >= 2`, preventing infinite Stop loops.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

# Registered with 30s across all 4 runtimes; reserve 6s for startup & JSON output.
STOP_GATE_BUDGET_SECONDS = 24.0


def _load_prose_lint_module():
    sibling = Path(__file__).resolve().parent / "agent-do-prose-lint.py"
    spec = importlib.util.spec_from_file_location("agent_do_prose_lint", sibling)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load {sibling}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _resolve_cwd(payload: dict) -> Path:
    raw = payload.get("cwd")
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip()).resolve()
    roots = payload.get("workspace_roots") or payload.get("workspacePaths")
    if isinstance(roots, list) and roots and isinstance(roots[0], str):
        return Path(roots[0]).resolve()
    return Path.cwd().resolve()


def _display_path(raw_path: str | Path, cwd: Path) -> str:
    candidate = Path(raw_path)
    try:
        return candidate.resolve().relative_to(cwd).as_posix()
    except ValueError:
        return candidate.as_posix()


def _finding_hit_count(finding: dict) -> int:
    count = finding.get("count")
    if isinstance(count, int) and count >= 0:
        return count
    occurrences = finding.get("occurrences")
    return len(occurrences) if isinstance(occurrences, list) else 0


def _findings_signature(dirty_docs: list[dict], prose_lint) -> str:
    rows: list[str] = []
    for doc in sorted(dirty_docs, key=lambda d: str(d["path"])):
        for finding in sorted(doc["findings"], key=lambda f: str(f.get("rule", ""))):
            locs = ",".join(
                prose_lint.location(o)
                for o in (finding.get("occurrences") or [])
                if isinstance(o, dict)
            )
            rows.append(
                f"{doc['path']}|{finding.get('rule')}|{_finding_hit_count(finding)}|{locs}"
            )
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def _remediation_line(doc: dict, cwd: Path) -> str:
    target_rel = _display_path(doc["path"], cwd)
    rebuilds = [_display_path(p, cwd) for p in (doc.get("rebuilds") or [])]
    generators = [_display_path(p, cwd) for p in (doc.get("generator_hint") or [])]
    suffix = Path(doc["path"]).suffix.lower()

    if rebuilds:
        joined = ", ".join(f"`{r}`" for r in rebuilds)
        return f"  Action: Revise `{target_rel}` and rebuild {joined}."
    if suffix in {".pdf", ".docx", ".pptx", ".rtf", ".odt"}:
        if generators:
            gen_list = ", ".join(f"`{g}`" for g in generators)
            return f"  Action: Fix the prose in {gen_list} / source and regenerate `{target_rel}`."
        return f"  Action: Fix the prose in the source/generator and regenerate `{target_rel}`."
    return f"  Action: Rewrite whole sentences or paragraphs in `{target_rel}` using the context windows below."


def _format_blocking_report(
    dirty_docs: list[dict],
    unchecked_docs: list[dict],
    total_hits: int,
    bounce_number: int,
    cwd: Path,
    prose_lint,
    gate_marker: str,
    all_paths: list[str],
) -> str:
    policy = prose_lint._deai_policy()
    doc_word = "document" if len(dirty_docs) == 1 else "documents"
    hit_word = "hit" if total_hits == 1 else "hits"
    lines = [
        f"{gate_marker}: {total_hits} flagged prose {hit_word} across {len(dirty_docs)} turn {doc_word} (pass {bounce_number}/2)."
    ]
    lines.append(prose_lint.REWRITE_GUIDANCE)
    for doc in dirty_docs:
        rel = _display_path(doc["path"], cwd)
        reg = doc.get("register_used") or "default"
        doc_hits = sum(_finding_hit_count(f) for f in doc["findings"])
        lines.append(f"\n== {rel} (register: {reg}; {doc_hits} hit{'s' if doc_hits != 1 else ''}) ==")
        lines.append(_remediation_line(doc, cwd))
        lines.extend(prose_lint.render_findings(doc["findings"], policy))
        lines.extend(prose_lint.render_waivers(doc.get("waivers")))

    for bad in unchecked_docs:
        rel = _display_path(bad["path"], cwd)
        lines.append(f"\n== {rel} (unchecked: {bad.get('error', 'lint error')}) ==")

    cmd = shlex.join(["agent-do", "deai", "lint", *all_paths, "--register", "auto",
                      *(["--pool"] if len(all_paths) >= 2 else [])])
    lines.extend(
        [
            "",
            f"Re-verify with: `{cmd}`",
            "For verbatim external quotes use `<!-- deai-quote: <source> --> ... <!-- /deai-quote -->`; "
            "for justified domain terms use `<!-- deai-allow <rule>: <concrete reason> -->`.",
        ]
    )
    return "\n".join(lines)


def _format_residual_release(
    dirty_docs: list[dict],
    total_hits: int,
    why_released: str,
    cwd: Path,
    prose_lint,
    gate_marker: str,
) -> str:
    summaries: list[str] = []
    for doc in dirty_docs:
        rel = _display_path(doc["path"], cwd)
        rules = []
        for finding in doc["findings"]:
            locs = [
                prose_lint.location(o)
                for o in (finding.get("occurrences") or [])[:4]
                if isinstance(o, dict)
            ]
            loc_str = f" @ {', '.join(locs)}" if locs else ""
            rules.append(f"{finding.get('rule')} ({_finding_hit_count(finding)}x{loc_str})")
        summaries.append(f"{rel}: {'; '.join(rules)}")
    return (
        f"{gate_marker}: releasing turn with {total_hits} residual prose hit{'s' if total_hits != 1 else ''} "
        f"({why_released}) — {' | '.join(summaries)}"
    )


def run(payload: object) -> None:
    if not isinstance(payload, dict):
        return
    event = str(payload.get("hook_event_name") or "Stop")
    if event not in {"Stop", "stop"}:
        return
    status = payload.get("status")
    if isinstance(status, str) and status.lower() in {"aborted", "error"}:
        return

    import prose_turn_ledger as ledger

    cwd = _resolve_cwd(payload)
    key = ledger.session_key(payload)
    discovered = ledger.discover_turn_documents(key, str(cwd))
    if not discovered:
        return

    prose_lint = _load_prose_lint_module()
    deadline = time.monotonic() + STOP_GATE_BUDGET_SECONDS
    target_paths = [Path(item["path"]) for item in discovered]
    lint_results = prose_lint.lint_paths(target_paths, deadline, pool=len(target_paths) >= 2)

    by_path = {str(Path(item["path"])): item for item in lint_results if isinstance(item, dict) and item.get("path")}

    dirty_docs: list[dict] = []
    unchecked_docs: list[dict] = []
    clean_waivers: list[str] = []

    for doc_meta in discovered:
        raw_path = str(Path(doc_meta["path"]))
        res = by_path.get(raw_path)
        if not res or res.get("error"):
            unchecked_docs.append({**doc_meta, "error": (res or {}).get("error") or "deai failed"})
            continue
        findings = res.get("findings") or []
        waivers = res.get("waivers") or []
        if findings:
            dirty_docs.append(
                {
                    **doc_meta,
                    "findings": findings,
                    "waivers": waivers,
                    "register_used": res.get("register_used") or "default",
                }
            )
        elif isinstance(waivers, list) and waivers:
            rel = _display_path(raw_path, cwd)
            for w in waivers:
                if isinstance(w, dict):
                    clean_waivers.append(f"{rel}:{w.get('line')} [{w.get('rule')}] ({w.get('reason')})")

    if not dirty_docs:
        ledger.clear_turn(key)
        if unchecked_docs:
            rels = ", ".join(_display_path(d["path"], cwd) for d in unchecked_docs)
            print(
                json.dumps(
                    {
                        "systemMessage": (
                            f"{ledger.GATE_MARKER}: could not lint {rels}; "
                            "run `agent-do deai lint <path> --register auto` manually."
                        )
                    }
                )
            )
        elif clean_waivers:
            print(
                json.dumps(
                    {
                        "systemMessage": (
                            f"{ledger.GATE_MARKER}: clean ({len(clean_waivers)} attributed waiver"
                            f"{'s' if len(clean_waivers) != 1 else ''}: {'; '.join(clean_waivers)})."
                        )
                    }
                )
            )
        return

    current_total_hits = sum(
        _finding_hit_count(finding)
        for doc in dirty_docs
        for finding in doc["findings"]
    )
    current_sig = _findings_signature(dirty_docs, prose_lint)
    gstate = ledger.gate_state(key)
    bounce_count = int(gstate.get("bounce_count") or 0)
    last_total_hits = gstate.get("last_total_hits")
    last_sig = gstate.get("last_signature")

    progressed = (
        isinstance(last_total_hits, int)
        and current_total_hits < last_total_hits
        and current_sig != last_sig
    )
    should_block = (bounce_count == 0) or (bounce_count < 2 and progressed)

    if not should_block:
        why = (
            f"no reduction from {last_total_hits} to {current_total_hits} hits"
            if bounce_count < 2
            else f"2-pass ceiling reached ({current_total_hits} residual hits)"
        )
        ledger.clear_turn(key)
        msg = _format_residual_release(
            dirty_docs, current_total_hits, why, cwd, prose_lint, ledger.GATE_MARKER
        )
        print(json.dumps({"systemMessage": msg}))
        return

    reason = _format_blocking_report(
        dirty_docs,
        unchecked_docs,
        current_total_hits,
        bounce_count + 1,
        cwd,
        prose_lint,
        ledger.GATE_MARKER,
        [str(path) for path in target_paths],
    )
    ledger.record_block(key, current_total_hits, current_sig, reason)
    output: dict[str, object] = {"decision": "block", "reason": reason}
    if event == "stop":
        output["followup_message"] = reason
    print(json.dumps(output))


def main() -> None:
    if os.environ.get("AGENT_DO_PROSE_LINT", "").strip() == "0":
        return
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    try:
        run(payload)
    except Exception:
        return


if __name__ == "__main__":
    main()

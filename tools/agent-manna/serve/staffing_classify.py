#!/usr/bin/env python3
"""Content-hashed staffing intent classification for Manna boards.

Evaluates actionable un-pinned Manna items against `~/.agent-do/manna/staffing.yaml`
using `agent-do`'s configured `fast` model (`openai/gpt-6.1-terra`, `effort: low`)
and persists hash-keyed recommendations under `$AGENT_DO_HOME/manna/staffing-cache/`.
Pure-Rust `manna state`, `list`, and `show` read the cache in under a millisecond
without blocking UI refreshes on network calls.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

SERVE_DIR = Path(__file__).resolve().parent
REPO_LIB = SERVE_DIR.parents[2] / "lib"
if str(REPO_LIB) not in sys.path:
    sys.path.insert(0, str(REPO_LIB))

FLAG_NAME = "AGENT_DO_MANNA_AI"
ITEMS_PER_CALL = 20
TEXT_SNIPPET_CHARS = 700
HANDOFF_LINES_CAP = 24
DECISION_MARKERS = (
    "[DECISION]",
    "[OWNER]",
    "[HUMAN]",
    "[APPROVAL]",
    "[GATE]",
    "[POLICY]",
)


def _ai_enabled() -> bool:
    if os.environ.get("AGENT_DO_SERVE_AI", "").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
        "never",
        "disabled",
    }:
        return False
    from ai_router import ai_requested  # type: ignore

    return bool(ai_requested(FLAG_NAME))


def agent_do_home() -> Path:
    raw = os.environ.get("AGENT_DO_HOME", "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".agent-do"


def staffing_yaml_path() -> Path:
    return agent_do_home() / "manna" / "staffing.yaml"


def cache_dir() -> Path:
    path = agent_do_home() / "manna" / "staffing-cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def board_hash(root: Path) -> str:
    canonical = str(root.resolve())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def cache_path(root: Path) -> Path:
    return cache_dir() / f"{board_hash(root)}.json"


def lock_path(root: Path) -> Path:
    return cache_dir() / f"{board_hash(root)}.lock"


def load_staffing_intents() -> list[tuple[str, dict[str, Any]]]:
    """Load ordered `(intent_name, config)` pairs from `staffing.yaml`."""
    path = staffing_yaml_path()
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict) or raw.get("version", 1) not in (1, 2, 3):
        return []
    intents_raw = raw.get("intents")
    if not isinstance(intents_raw, dict) or not intents_raw:
        return []
    ordered: list[tuple[str, dict[str, Any]]] = []
    for key, cfg in intents_raw.items():
        if not isinstance(key, str) or not isinstance(cfg, dict):
            continue
        norm_key = key.strip().lower()
        if norm_key:
            ordered.append((norm_key, cfg))
    return ordered


def policy_rubric_hash(intents: list[tuple[str, dict[str, Any]]]) -> str:
    parts = ["staffing-rubric/3"]
    for name, cfg in intents:
        desc = str(cfg.get("description") or "").strip()
        parts.append(f"{name}\x1f{desc}")
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]


def issue_classification_hash(rubric_hash: str, issue: dict[str, Any]) -> str:
    issue_id = str(issue.get("id") or "")
    title = str(issue.get("title") or "").strip()
    description = str(issue.get("description") or "").strip()
    handoff_digest = str(issue.get("handoff_digest") or "").strip()
    material = f"staffing-item/1\0{rubric_hash}\0{issue_id}\0{title}\0{description}\0{handoff_digest}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def load_cache(root: Path) -> dict[str, dict[str, Any]]:
    path = cache_path(root)
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    items = payload.get("items") if isinstance(payload, dict) else None
    return items if isinstance(items, dict) else {}


def save_cache(root: Path, items: dict[str, dict[str, Any]]) -> None:
    path = cache_path(root)
    tmp = path.with_suffix(".json.tmp")
    payload = {"version": 1, "items": items}
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _is_structural_operator(title: str) -> bool:
    upper = title.upper()
    lower = title.strip().lower()
    if lower.startswith("field check:") or "[field check]" in lower:
        return True
    return any(marker in upper for marker in DECISION_MARKERS)


def _extract_handoff_snippet(root: Path, prompt_rel: str | None) -> str:
    if not prompt_rel:
        return ""
    candidate = (root / prompt_rel).resolve()
    try:
        if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
            return ""
        lines = candidate.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    kept: list[str] = []
    capture = False
    for line in lines:
        if line.startswith("## Scope") or line.startswith("### Owned changes"):
            capture = True
        elif line.startswith("## ") or (
            line.startswith("### ") and not line.startswith("### Owned")
        ):
            capture = False
        if capture:
            kept.append(line)
            if len(kept) >= HANDOFF_LINES_CAP:
                break
    return "\n".join(kept)[:TEXT_SNIPPET_CHARS]


def load_board_issues(root: Path) -> list[dict[str, Any]]:
    issues_file = root / ".manna" / "issues.jsonl"
    if not issues_file.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in issues_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                obj = json.loads(line)
                if isinstance(obj, dict) and obj.get("id"):
                    rows.append(obj)
    except (OSError, json.JSONDecodeError):
        return []
    return rows


def pending_issues(
    root: Path,
) -> tuple[list[tuple[str, dict[str, Any]]], str, list[dict[str, Any]]]:
    intents = load_staffing_intents()
    if not intents:
        return [], "", []
    rubric = policy_rubric_hash(intents)
    cache = load_cache(root)
    valid_names = {name for name, _ in intents} | {"operator"}
    missing: list[dict[str, Any]] = []
    for issue in load_board_issues(root):
        if issue.get("dispatch"):
            continue
        if issue.get("status") == "done":
            continue
        issue_type = issue.get("type") or "item"
        if issue_type == "dream":
            continue
        if issue_type == "track" and not issue.get("handoff_digest"):
            continue
        title = str(issue.get("title") or "")
        if _is_structural_operator(title):
            continue
        expected = issue_classification_hash(rubric, issue)
        cached = cache.get(str(issue["id"]))
        if (
            isinstance(cached, dict)
            and cached.get("hash") == expected
            and cached.get("intent") in valid_names
        ):
            continue
        missing.append(issue)
    return intents, rubric, missing


def _build_system_prompt(intents: list[tuple[str, dict[str, Any]]]) -> str:
    table_lines = []
    for name, cfg in intents:
        runtime = cfg.get("runtime", "")
        model = cfg.get("model") or ""
        level = cfg.get("level") or ""
        desc = str(cfg.get("description") or "").strip()
        table_lines.append(f"- `{name}` ({runtime} / {model} / {level}): {desc}")
    table_lines.append(
        "- `operator` (human-only action): Pure human tasks with no agent coding, CLI provisioning, or automated verification work (such as physical hardware or unlocked-desktop checks, legal/billing sign-off, or pure human product decisions)."
    )
    joined_table = "\n".join(table_lines)
    return (
        "# Role\n"
        "Deduce the primary cognitive responsibility of each ticket and route it to the single best specialist role from the staffing table below.\n\n"
        "# Staffing Roles\n"
        f"{joined_table}\n\n"
        "# Deduction Rules\n"
        "- Judge each ticket by what makes it genuinely hard to get right, looking past surface nouns in the title.\n"
        "- `engineering` (Codex) is the default builder. Whenever the primary challenge is how the system works under the hood (logic, data models, storage, queries, ingestion/sync, rules, calculations, state machines, concurrency, CLI/system tooling, cloud/SSO/service provisioning via CLI, integrations, permissions, or bug fixes), route to `engineering`, even when the output feeds a UI.\n"
        "- Reserve `product_ux` (Claude) for tickets whose primary craft is how a human experiences, navigates, or converses with an interface, and `architecture` (Claude) for ambiguous 0-to-1 shaping or thorny 20+ file cross-cutting restructures.\n"
        "- Route high-density operational views (tables, grids, worksheets, queues, forms), live visual/layout QA polish, and fast mechanical multi-file sweeps to `surface_and_sweep` (Antigravity), and whole-repo or massive-corpus/multimodal synthesis to `corpus_synthesis` (Antigravity).\n"
        "- Route adversarial code/spec reviews, security/boundary checks, invariant proofs, and end-to-end test/release-gate verification to `verification` (Codex).\n"
        "- Agents have CLI access to cloud, database, hosting, browser, and identity tools. Use `operator` ONLY when a ticket has zero coding, CLI provisioning, or automated verification work for an agent to perform; if an agent builds, provisions, or verifies before human sign-off, route to the matching agent role (`engineering` or `verification`).\n"
        "- Write `rationale` first in one plain sentence under 140 characters stating the core responsibility, then choose `intent`.\n"
        '- Return JSON matching `{"results": [{"id": "<ticket-id>", "rationale": "<one sentence>", "intent": "<role-name>"}]}`.'
    )


def _classify_batch(
    root: Path,
    intents: list[tuple[str, dict[str, Any]]],
    batch: list[dict[str, Any]],
) -> tuple[dict[str, tuple[str, str]], str | None]:
    from ai_router import _extract_json, ai_max_tokens, llm_call  # type: ignore

    if not _ai_enabled():
        return {}, None
    valid_names = [name for name, _ in intents] + ["operator"]
    items_payload = [
        {
            "id": str(issue["id"]),
            "title": str(issue.get("title") or "")[:300],
            "description": str(issue.get("description") or "")[:TEXT_SNIPPET_CHARS],
            "handoff": _extract_handoff_snippet(root, issue.get("prompt")),
        }
        for issue in batch
    ]
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["results"],
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "rationale", "intent"],
                    "properties": {
                        "id": {"type": "string"},
                        "rationale": {"type": "string"},
                        "intent": {"type": "string", "enum": valid_names},
                    },
                },
            }
        },
    }
    response = llm_call(
        "fast",
        [
            {"role": "system", "content": _build_system_prompt(intents)},
            {"role": "user", "content": json.dumps(items_payload, ensure_ascii=False)},
        ],
        json_schema=schema,
        max_tokens=ai_max_tokens(),
        effort="low",
    )
    parsed = _extract_json(response.text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
        return {}, None
    valid_set = set(valid_names)
    out: dict[str, tuple[str, str]] = {}
    for entry in parsed["results"]:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "").strip()
        intent = str(entry.get("intent") or "").strip().lower()
        rationale = " ".join(str(entry.get("rationale") or "").split()).strip()
        if item_id and intent in valid_set:
            out[item_id] = (intent, rationale[:240])
    return out, f"{response.provider}/{response.model}"


def classify_board(root: Path, *, max_batches: int | None = None) -> dict[str, Any]:
    root = root.resolve()
    if not _ai_enabled():
        return {"classified": 0, "pending": 0, "skipped": "ai_disabled_or_unconfigured"}

    lpath = lock_path(root)
    with open(lpath, "w", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"classified": 0, "pending": 0, "skipped": "already_running"}

        intents, rubric, missing = pending_issues(root)
        if not missing:
            return {"classified": 0, "pending": 0}

        cache = load_cache(root)
        classified_total = 0
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        batches = [
            missing[idx : idx + ITEMS_PER_CALL]
            for idx in range(0, len(missing), ITEMS_PER_CALL)
        ]
        if max_batches is not None:
            batches = batches[:max_batches]

        used_model: str | None = None
        for batch in batches:
            try:
                decisions, batch_model = _classify_batch(root, intents, batch)
            except Exception as exc:
                sys.stderr.write(f"staffing_classify: {type(exc).__name__}: {exc}\n")
                break
            if batch_model:
                used_model = batch_model
            for issue in batch:
                item_id = str(issue["id"])
                if item_id not in decisions:
                    continue
                intent, rationale = decisions[item_id]
                cache[item_id] = {
                    "hash": issue_classification_hash(rubric, issue),
                    "intent": intent,
                    "rationale": rationale,
                    "model": used_model,
                    "updated_at": now_iso,
                }
                classified_total += 1
            save_cache(root, cache)

        remaining = max(0, len(missing) - classified_total)
        return {
            "classified": classified_total,
            "pending": remaining,
            "model": used_model,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Warm content-hashed staffing classifications for a Manna board"
    )
    parser.add_argument(
        "--board", default=".", help="Repository or board root directory"
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Exit 0 if uncached items exist, 1 if warm",
    )
    parser.add_argument(
        "--max-batches",
        type=int,
        default=None,
        help="Optional cap on batches per invocation",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON receipt")
    args = parser.parse_args(argv)

    root = Path(args.board).resolve()
    if args.check_only:
        _, _, missing = pending_issues(root)
        return 0 if missing else 1

    receipt = classify_board(root, max_batches=args.max_batches)
    if args.max_batches is None:
        try:
            import board_steward  # type: ignore

            steward_receipt = board_steward.review_board(root)
            if args.json:
                receipt["steward"] = steward_receipt
        except Exception as exc:
            sys.stderr.write(f"board_steward: {type(exc).__name__}: {exc}\n")
    if args.json:
        print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Content-hashed Manna Board Steward (gpt-6.1-terra, effort: low).

Reviews all active items on a Manna board in a single whole-board pass to derive:
1. `circuits`: cohesive cross-track groups of related work for War Plan filtering,
2. `touch_paths`: repo-relative files or narrow module directories each item touches
   (combining `git ls-files` grounding with LLM module deduction) so War Plan
   packs 100% collision-free launch waves without fake `blocked_by` locks,
3. `missing_blockers`: cycle-checked true logical prerequisites missed when tickets
   were added piecemeal across tracks, and
4. `findings`: actionable board hygiene flags (`duplicate`, `stale_or_shipped`,
   `bad_blocker`).

Results are cached outside git under `$AGENT_DO_HOME/manna/steward-cache/<board>.json`
and attached in <1ms by `manna-core state --json`.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SERVE_DIR = Path(__file__).resolve().parent
REPO_LIB = SERVE_DIR.parents[2] / "lib"
if str(SERVE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVE_DIR))
if str(REPO_LIB) not in sys.path:
    sys.path.insert(0, str(REPO_LIB))

import staffing_classify as sc  # noqa: E402

STEWARD_SCHEMA_PREFIX = "steward-board/1"
MAX_ITEMS_PROMPT_CHARS = 46_000
MAX_HANDOFF_READ_CHARS = 3_200
MAX_TOUCH_PATHS_PER_ITEM = 8
MAX_CIRCUITS = 10
MAX_MISSING_BLOCKERS = 24
MAX_FINDINGS = 24

BROAD_ROOT_SEGMENTS = {
    ".",
    "src",
    "lib",
    "app",
    "apps",
    "packages",
    "tools",
    "macos",
    "macos/Sources",
    "macos/Sources/HolyGhostty",
    "macos/Tests",
    "macos/Tests/HolyGhostty",
    "tests",
    "docs",
}

PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)+|[A-Za-z0-9_+-]+\.(?:swift|rs|py|ts|tsx|js|jsx|zig|go|sql|sh|zsh|yaml|yml|toml|md))(?!\w)"
)


def steward_cache_dir() -> Path:
    path = sc.agent_do_home() / "manna" / "steward-cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def steward_cache_path(root: Path) -> Path:
    return steward_cache_dir() / f"{sc.board_hash(root)}.json"


def steward_lock_path(root: Path) -> Path:
    return steward_cache_dir() / f"{sc.board_hash(root)}.lock"


def active_board_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for row in issues:
        if row.get("status") == "done":
            continue
        kind = str(row.get("type") or "item")
        if kind == "dream":
            continue
        if row.get("id"):
            active.append(row)
    active.sort(key=lambda r: str(r["id"]))
    return active


def board_state_hash(issues: list[dict[str, Any]]) -> str:
    """Exact content hash shared with Rust `src/steward.rs`."""
    parts = [STEWARD_SCHEMA_PREFIX]
    for row in active_board_issues(issues):
        issue_id = str(row.get("id") or "")
        kind = str(row.get("type") or "item")
        status = str(row.get("status") or "open")
        track = str(row.get("track") or "")
        blocked_raw = row.get("blocked_by")
        blocked = (
            ",".join(sorted(str(b) for b in blocked_raw if b))
            if isinstance(blocked_raw, list)
            else ""
        )
        title = str(row.get("title") or "").strip()
        desc = str(row.get("description") or "").strip()
        handoff = str(row.get("handoff_digest") or "").strip()
        parts.append(
            f"{issue_id}\x1f{kind}\x1f{status}\x1f{track}\x1f{blocked}\x1f{title}\x1f{desc}\x1f{handoff}"
        )
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]


def load_steward_cache(root: Path) -> dict[str, Any]:
    path = steward_cache_path(root)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_steward_cache(root: Path, payload: dict[str, Any]) -> None:
    path = steward_cache_path(root)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def is_board_warm(root: Path) -> bool:
    issues = sc.load_board_issues(root)
    actionable = [
        r for r in active_board_issues(issues) if (r.get("type") or "item") == "item"
    ]
    if not actionable:
        return True
    cached = load_steward_cache(root)
    return cached.get("hash") == board_state_hash(issues)


def _repo_file_index(root: Path) -> tuple[set[str], dict[str, list[str]], list[str]]:
    """Return `(all_files, by_basename, module_dirs)` from `git ls-files`."""
    try:
        proc = subprocess.run(
            ["git", "ls-files"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        raw_files = proc.stdout.splitlines() if proc.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        raw_files = []

    files: set[str] = set()
    by_base: dict[str, list[str]] = defaultdict(list)
    dir_counts: dict[str, int] = defaultdict(int)

    for rel in raw_files:
        rel = rel.strip().strip("/")
        if not rel or rel.startswith(".manna/") or rel.startswith(".handoff/"):
            continue
        files.add(rel)
        base = os.path.basename(rel)
        if len(by_base[base]) < 4:
            by_base[base].append(rel)
        parent = os.path.dirname(rel)
        if parent and parent not in BROAD_ROOT_SEGMENTS:
            parts = parent.split("/")
            # Keep up to 4 segments so module directories stay informative and compact.
            capped = "/".join(parts[: min(len(parts), 4)])
            if capped not in BROAD_ROOT_SEGMENTS:
                dir_counts[capped] += 1

    top_dirs = [
        d for d, _ in sorted(dir_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:60]
    ]
    return files, dict(by_base), top_dirs


def _read_handoff_text(root: Path, prompt_rel: str | None) -> str:
    if not prompt_rel:
        return ""
    candidate = (root / prompt_rel).resolve()
    try:
        if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
            return ""
        text = candidate.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    # Strip YAML frontmatter so token budget goes to real scope/files.
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            text = text[end + 5 :]
    return text[:MAX_HANDOFF_READ_CHARS]


def _normalize_touch_path(
    raw: str, files: set[str], by_base: dict[str, list[str]], valid_dirs: set[str]
) -> str | None:
    cleaned = raw.strip().strip("`'\"()[]{}:;,")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")
    # Strip `:line` suffix if present (e.g. `HolySessionRosterView.swift:455`).
    if ":" in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    if not cleaned or ".." in cleaned.split("/") or cleaned.startswith("/"):
        return None
    if cleaned.startswith(".manna") or cleaned.startswith(".handoff"):
        return None
    if cleaned in BROAD_ROOT_SEGMENTS:
        return None
    if cleaned in files or cleaned in valid_dirs:
        return cleaned
    # Suffix match against tracked files (e.g. `Remote/HostLink/holy_host_agent.py`).
    if "/" in cleaned:
        suffix = "/" + cleaned
        matches = [f for f in files if f.endswith(suffix)]
        if len(matches) == 1:
            return matches[0]
        dir_matches = [d for d in valid_dirs if d == cleaned or d.endswith(suffix)]
        if len(dir_matches) == 1:
            return dir_matches[0]
        # Keep plausible 2+ segment relative path if repo has few/no tracked files yet.
        if not files and len(cleaned) <= 140:
            return cleaned
        if any(f.startswith(cleaned + "/") for f in files):
            return cleaned
        return None
    # Unique basename resolution (e.g. `HolyWorkspaceView.swift`).
    base_hits = by_base.get(cleaned) or []
    if len(base_hits) == 1:
        return base_hits[0]
    return None


def _extract_explicit_paths(
    text: str, files: set[str], by_base: dict[str, list[str]], valid_dirs: set[str]
) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in PATH_TOKEN_RE.finditer(text):
        norm = _normalize_touch_path(match.group(1), files, by_base, valid_dirs)
        if norm and norm not in seen:
            seen.add(norm)
            found.append(norm)
            if len(found) >= MAX_TOUCH_PATHS_PER_ITEM:
                break
    return found


def _collapse_nested_paths(paths: list[str]) -> list[str]:
    """Keep specific file paths and non-redundant module prefixes."""
    dedup: list[str] = []
    seen: set[str] = set()
    for p in paths:
        if p and p not in seen:
            seen.add(p)
            dedup.append(p)
    return dedup[:MAX_TOUCH_PATHS_PER_ITEM]


def _slugify_circuit(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.strip().lower()).strip("-")
    return slug[:36] or "general"


def _has_path_in_dag(adj: dict[str, set[str]], start: str, target: str) -> bool:
    stack = [start]
    visited: set[str] = set()
    while stack:
        node = stack.pop()
        if node == target:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(adj.get(node, ()))
    return False


def _validate_missing_blockers(
    raw_blockers: list[Any],
    active_items_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    """Keep only cycle-free, non-redundant missing logical blockers between active items."""
    # `adj[a]` = set of prerequisites `b` that `a` already waits on (`a` blocked_by `b`).
    adj: dict[str, set[str]] = defaultdict(set)
    for item_id, row in active_items_by_id.items():
        for blk in row.get("blocked_by") or []:
            blk_id = str(blk)
            if blk_id in active_items_by_id and blk_id != item_id:
                adj[item_id].add(blk_id)

    accepted: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for entry in raw_blockers:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "").strip()
        blocker_id = str(entry.get("blocked_by") or "").strip()
        rationale = " ".join(str(entry.get("rationale") or "").split()).strip()[:220]
        if (
            not item_id
            or not blocker_id
            or item_id == blocker_id
            or (item_id, blocker_id) in seen_pairs
            or item_id not in active_items_by_id
            or blocker_id not in active_items_by_id
        ):
            continue
        # Never block an already in-progress item behind an unstarted one.
        if active_items_by_id[item_id].get("status") == "in_progress":
            continue
        # Skip if already directly or transitively blocked by `blocker_id`.
        if _has_path_in_dag(adj, item_id, blocker_id):
            continue
        # Reject if adding `item_id -> blocker_id` would create a cycle (`blocker_id` depends on `item_id`).
        if _has_path_in_dag(adj, blocker_id, item_id):
            continue
        adj[item_id].add(blocker_id)
        seen_pairs.add((item_id, blocker_id))
        accepted.append(
            {
                "id": item_id,
                "blocked_by": blocker_id,
                "rationale": rationale or f"Requires {blocker_id} to land first.",
            }
        )
        if len(accepted) >= MAX_MISSING_BLOCKERS:
            break
    return accepted


def _build_system_prompt(module_dirs: list[str]) -> str:
    dirs_preview = (
        ", ".join(f"`{d}`" for d in module_dirs[:40])
        if module_dirs
        else "(none indexed)"
    )
    return (
        "# Role\n"
        "You are the Manna Board Steward. Review all active tickets across tracks on this repository's board and return a cohesive operational organization and sanity check.\n\n"
        f"# Repository Module Directories\n{dirs_preview}\n\n"
        "# Responsibilities\n"
        "1. **Circuits (`circuits` + per-item `circuit`)**:\n"
        "   - Group every active ticket into 2 to 8 cohesive **Circuits** of related work across tracks (for example: `host-link` / `HostLink & Remote`, `roster-ux` / `Roster & Lead UX`, `board-war-plan` / `Board & War Plan`).\n"
        "   - Give each circuit a short kebab-case `id`, a crisp 2-4 word `label`, and a plain one-sentence `summary`.\n"
        "   - Every ticket in the input MUST appear in `items` and reference one declared circuit `id`.\n"
        "2. **Touch Paths (`touch_paths` per ticket)**:\n"
        "   - Predict the 1 to 6 specific repo-relative files or narrow module directories each builder ticket will edit.\n"
        "   - Preserve each ticket's verified `explicit_paths` when accurate, and infer module/file paths from `# Repository Module Directories` when a ticket does not name exact files.\n"
        "   - Leave `touch_paths` empty (`[]`) for pure human decision, field-check, or editorial-only tickets that do not edit shared code.\n"
        "   - Never use root-wide catch-all paths like `.` or `src` or `macos`: use specific files or narrow subsystem directories so War Plan only separates tickets that genuinely collide.\n"
        "3. **Missing Logical Blockers (`missing_blockers`)**:\n"
        "   - Emit `{id, blocked_by, rationale}` ONLY when ticket `id` genuinely CANNOT be built or verified until `blocked_by`'s feature, schema, API, or prerequisite behavior exists first, AND `blocked_by` is not already in `id`'s `blocked_by` list.\n"
        "   - CRITICAL: Do NOT emit `missing_blockers` merely because two independent features edit the same file! `touch_paths` already spaces file-sharing tickets into separate launch waves while still letting the human launch either one first.\n"
        "4. **Board Hygiene Findings (`findings`)**:\n"
        "   - Flag genuine board sanity issues across tracks: `duplicate` (two open tickets asking for the same change), `stale_or_shipped` (an open ticket clearly superseded or already satisfied by newer work), or `bad_blocker` (an existing `blocked_by` edge that appears inverted or purely artificial file-locking between independent asks).\n"
        "   - Keep `findings` high-signal (`[]` when the board is clean). Plain English, under 160 characters per summary, no em-dashes."
    )


def review_board(root: Path, *, force: bool = False) -> dict[str, Any]:
    root = root.resolve()
    if not sc._ai_enabled():
        return {"reviewed": False, "skipped": "ai_disabled_or_unconfigured"}

    lpath = steward_lock_path(root)
    with open(lpath, "w", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"reviewed": False, "skipped": "already_running"}

        issues = sc.load_board_issues(root)
        current_hash = board_state_hash(issues)
        cached = load_steward_cache(root)
        if not force and cached.get("hash") == current_hash:
            return {"reviewed": False, "warm": True, "hash": current_hash}

        active = active_board_issues(issues)
        tracks_by_id = {
            str(r["id"]): str(r.get("title") or "")
            for r in active
            if (r.get("type") or "item") == "track"
        }
        actionable = [r for r in active if (r.get("type") or "item") == "item"]
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        if not actionable:
            empty_payload = {
                "version": 1,
                "hash": current_hash,
                "updated_at": now_iso,
                "model": None,
                "circuits": [],
                "items": {},
                "missing_blockers": [],
                "findings": [],
            }
            save_steward_cache(root, empty_payload)
            return {"reviewed": True, "items": 0, "circuits": 0, "hash": current_hash}

        files, by_base, top_dirs = _repo_file_index(root)
        valid_dirs = set(top_dirs)
        for f in files:
            parent = os.path.dirname(f)
            while parent and parent not in BROAD_ROOT_SEGMENTS:
                valid_dirs.add(parent)
                parent = os.path.dirname(parent)

        per_item_budget = max(
            180, min(550, MAX_ITEMS_PROMPT_CHARS // max(1, len(actionable)))
        )
        explicit_by_id: dict[str, list[str]] = {}
        prompt_items: list[dict[str, Any]] = []
        active_items_by_id: dict[str, dict[str, Any]] = {}

        for row in actionable:
            iid = str(row["id"])
            active_items_by_id[iid] = row
            title = str(row.get("title") or "").strip()
            desc = str(row.get("description") or "").strip()
            handoff_text = _read_handoff_text(root, row.get("prompt"))
            combined_text = f"{title}\n{desc}\n{handoff_text}"
            explicit = _extract_explicit_paths(
                combined_text, files, by_base, valid_dirs
            )
            explicit_by_id[iid] = explicit
            snippet = (desc + ("\n" + handoff_text if handoff_text else "")).strip()[
                :per_item_budget
            ]
            prompt_items.append(
                {
                    "id": iid,
                    "status": str(row.get("status") or "open"),
                    "track": tracks_by_id.get(
                        str(row.get("track") or ""), str(row.get("track") or "")
                    ),
                    "blocked_by": [str(b) for b in (row.get("blocked_by") or []) if b],
                    "title": title[:240],
                    "details": snippet,
                    "explicit_paths": explicit,
                }
            )

        from ai_router import _extract_json, ai_max_tokens, llm_call  # type: ignore

        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["circuits", "items", "missing_blockers", "findings"],
            "properties": {
                "circuits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "label", "summary"],
                        "properties": {
                            "id": {"type": "string"},
                            "label": {"type": "string"},
                            "summary": {"type": "string"},
                        },
                    },
                },
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "circuit", "touch_paths"],
                        "properties": {
                            "id": {"type": "string"},
                            "circuit": {"type": "string"},
                            "touch_paths": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                    },
                },
                "missing_blockers": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "blocked_by", "rationale"],
                        "properties": {
                            "id": {"type": "string"},
                            "blocked_by": {"type": "string"},
                            "rationale": {"type": "string"},
                        },
                    },
                },
                "findings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["kind", "severity", "ids", "summary"],
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": [
                                    "duplicate",
                                    "stale_or_shipped",
                                    "bad_blocker",
                                ],
                            },
                            "severity": {
                                "type": "string",
                                "enum": ["warn", "info"],
                            },
                            "ids": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "summary": {"type": "string"},
                        },
                    },
                },
            },
        }

        response = llm_call(
            "fast",
            [
                {"role": "system", "content": _build_system_prompt(top_dirs)},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"board": root.name, "tickets": prompt_items},
                        ensure_ascii=False,
                    ),
                },
            ],
            json_schema=schema,
            max_tokens=ai_max_tokens(),
            effort="low",
        )
        parsed = _extract_json(response.text)
        if not isinstance(parsed, dict):
            return {"reviewed": False, "error": "invalid_json"}

        circuits_out: list[dict[str, str]] = []
        circuits_by_id: dict[str, dict[str, str]] = {}
        for raw_c in parsed.get("circuits") or []:
            if not isinstance(raw_c, dict):
                continue
            cid = _slugify_circuit(str(raw_c.get("id") or raw_c.get("label") or ""))
            label = " ".join(str(raw_c.get("label") or cid).split()).strip()[:48]
            summary = " ".join(
                str(raw_c.get("summary") or "").replace("—", "; ").split()
            ).strip()[:200]
            if cid and cid not in circuits_by_id:
                entry = {"id": cid, "label": label or cid, "summary": summary}
                circuits_by_id[cid] = entry
                circuits_out.append(entry)
                if len(circuits_out) >= MAX_CIRCUITS:
                    break

        if not circuits_out:
            fallback_c = {
                "id": "core-work",
                "label": "Core Work",
                "summary": "Active board items.",
            }
            circuits_out.append(fallback_c)
            circuits_by_id["core-work"] = fallback_c
        default_cid = circuits_out[0]["id"]

        items_out: dict[str, dict[str, Any]] = {}
        for raw_i in parsed.get("items") or []:
            if not isinstance(raw_i, dict):
                continue
            iid = str(raw_i.get("id") or "").strip()
            if iid not in active_items_by_id:
                continue
            cid = _slugify_circuit(str(raw_i.get("circuit") or ""))
            if cid not in circuits_by_id:
                cid = default_cid
            merged_paths: list[str] = list(explicit_by_id.get(iid) or [])
            for raw_p in raw_i.get("touch_paths") or []:
                if isinstance(raw_p, str):
                    norm = _normalize_touch_path(raw_p, files, by_base, valid_dirs)
                    if norm:
                        merged_paths.append(norm)
            title_str = str(active_items_by_id[iid].get("title") or "")
            if sc._is_structural_operator(title_str):
                merged_paths = []
            items_out[iid] = {
                "circuit": cid,
                "circuit_label": circuits_by_id[cid]["label"],
                "touch_paths": _collapse_nested_paths(merged_paths),
            }

        # Backfill any active item omitted by the model so coverage is 100%.
        for iid, row in active_items_by_id.items():
            if iid not in items_out:
                title_str = str(row.get("title") or "")
                paths = (
                    []
                    if sc._is_structural_operator(title_str)
                    else _collapse_nested_paths(explicit_by_id.get(iid) or [])
                )
                items_out[iid] = {
                    "circuit": default_cid,
                    "circuit_label": circuits_by_id[default_cid]["label"],
                    "touch_paths": paths,
                }

        # Prune circuits that ended up with 0 assigned items.
        used_cids = {v["circuit"] for v in items_out.values()}
        circuits_out = [c for c in circuits_out if c["id"] in used_cids]

        missing_blockers = _validate_missing_blockers(
            parsed.get("missing_blockers") or [], active_items_by_id
        )

        findings_out: list[dict[str, Any]] = []
        for raw_f in parsed.get("findings") or []:
            if not isinstance(raw_f, dict):
                continue
            kind = str(raw_f.get("kind") or "").strip()
            severity = str(raw_f.get("severity") or "info").strip()
            if kind not in {"duplicate", "stale_or_shipped", "bad_blocker"}:
                continue
            if severity not in {"warn", "info"}:
                severity = "info"
            ids = [
                str(x).strip()
                for x in (raw_f.get("ids") or [])
                if str(x).strip() in active_items_by_id
            ]
            summary = " ".join(
                str(raw_f.get("summary") or "").replace("—", "; ").split()
            ).strip()[:220]
            if ids and summary:
                findings_out.append(
                    {
                        "kind": kind,
                        "severity": severity,
                        "ids": ids[:6],
                        "summary": summary,
                    }
                )
                if len(findings_out) >= MAX_FINDINGS:
                    break

        used_model = f"{response.provider}/{response.model}"
        payload = {
            "version": 1,
            "hash": current_hash,
            "updated_at": now_iso,
            "model": used_model,
            "circuits": circuits_out,
            "items": items_out,
            "missing_blockers": missing_blockers,
            "findings": findings_out,
        }
        save_steward_cache(root, payload)
        return {
            "reviewed": True,
            "items": len(items_out),
            "circuits": len(circuits_out),
            "missing_blockers": len(missing_blockers),
            "findings": len(findings_out),
            "model": used_model,
            "hash": current_hash,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Warm content-hashed Manna Board Steward circuits, touch_paths, and sanity checks"
    )
    parser.add_argument("--board", default=".", help="Repository or board root")
    parser.add_argument("--force", action="store_true", help="Re-evaluate even if warm")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Exit 0 if board needs steward review, 1 if warm",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON receipt")
    args = parser.parse_args(argv)

    root = Path(args.board).resolve()
    if args.check_only:
        return 0 if not is_board_warm(root) else 1

    receipt = review_board(root, force=args.force)
    if args.json:
        print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

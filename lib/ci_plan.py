"""Deterministic Two-Tier CI planner for agent-do.

Parses suite registrations directly from ``test.sh`` so there is a single source
of truth for the executable test surface, then maps a Git event + changed-file
set into one of three execution tiers:

- ``none``: Pure documentation or non-executable metadata changes already fully
  verified by the 20s Linux preflight job (syntax, contracts/bounds/quantities
  gates, docs sync, and public hygiene audit). Spawns 0 macOS runners.
- ``targeted``: Focused code, hook, library, workflow, or single-tool changes.
  Spawns 1 macOS runner executing ``./test.sh --smoke --only-list <file>`` (and
  skips Playwright browser installation when no selected suite uses a browser).
- ``full``: Release tags (``refs/tags/v*``), nightly schedule, manual
  ``workflow_dispatch`` (``full``), core global router/runtime changes, or broad
  refactors touching more than ``FULL_PROMOTION_THRESHOLD`` suites. Spawns 3
  parallel macOS shards (``1/3``, ``2/3``, ``3/3``) across 100% of suites.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Iterable, Sequence


FULL_SHARDS: list[str] = ["1/3", "2/3", "3/3"]
TARGETED_SHARDS: list[str] = ["1/1"]
FULL_PROMOTION_THRESHOLD = 42

SKIP_WALK_DIRS: frozenset[str] = frozenset(
    {"node_modules", "target", "__pycache__", ".git", ".dev", ".venv", "venv"}
)

GLOBAL_FULL_PATHS: frozenset[str] = frozenset(
    {
        "agent-do",
        "requirements.txt",
        "lib/bash-runtime.sh",
        "lib/snapshot.sh",
        "lib/json-output.sh",
    }
)

DOCS_ONLY_EXACT: frozenset[str] = frozenset(
    {
        "LICENSE",
        ".gitignore",
        ".gitattributes",
        ".editorconfig",
        ".hygiene-waivers.yaml",
    }
)

SUITE_LINE_RE = re.compile(
    r'^\s*(run_suite|run_serial_suite)\s+"([^"]+)"\s+(.+)$',
    re.MULTILINE,
)
SCRIPT_REL_RE = re.compile(r'\$SCRIPT_DIR/([^\s"\']+)')

# Explicit cross-tool runtime couplings where one tool invokes another binary
# indirectly without naming it in every test file.
CROSS_TOOL_COUPLINGS: dict[str, tuple[str, ...]] = {
    "coord": ("manna", "git"),
    "manna": ("coord", "git"),
    "browse": ("auth", "design", "glass", "unbrowse"),
    "glass": ("design", "browse", "pdf", "excel"),
    "design": ("glass", "browse"),
    "unbrowse": ("browse",),
    "git": ("manna", "coord"),
    "creds": ("psql", "auth"),
}


@dataclass(frozen=True)
class SuiteSpec:
    key: str
    desc: str
    cmd: str
    relpath: str | None
    serial: bool
    needs_browser: bool


@dataclass(frozen=True)
class CIPlan:
    tier: str  # "none" | "targeted" | "full"
    reason: str
    shards: list[str]
    suites: list[str]
    suite_count: int
    total_suites: int
    needs_browser: bool
    changed_files: list[str]


def _read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _walk_source_files(root: Path, suffixes: set[str]) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_WALK_DIRS)
        base = Path(dirpath)
        for fname in sorted(filenames):
            fpath = base / fname
            if fpath.suffix in suffixes:
                found.append(fpath)
    return found


def _load_suite_corpus(repo_root: Path, relpath: str | None, cmd: str) -> str:
    if not relpath:
        return cmd
    target = repo_root / relpath
    if relpath == "tools/agent-manna/Cargo.toml":
        parts = [cmd]
        manna_dir = repo_root / "tools/agent-manna"
        for sub in ("tests", "src"):
            for rs in _walk_source_files(manna_dir / sub, {".rs"}):
                parts.append(_read_text_safe(rs))
        return "\n".join(parts)
    if target.is_file():
        return cmd + "\n" + _read_text_safe(target)
    return cmd


def _suite_needs_browser(relpath: str | None, serial: bool, corpus: str) -> bool:
    if relpath:
        if (
            "browse_daemon" in relpath
            or "browse_session" in relpath
            or "live_browser" in relpath
            or "auth_advance" in relpath
            or relpath.startswith("tools/agent-browse/")
            or relpath.startswith("tools/agent-unbrowse/")
        ):
            return True
        if serial and relpath.startswith("tools/agent-design/test/"):
            return True
    if re.search(r"(?:from\s+playwright|import\s+playwright|playwright\.sync_api|playwright-core)", corpus):
        return True
    return False


@lru_cache(maxsize=4)
def discover_suites(repo_root: Path) -> tuple[tuple[SuiteSpec, ...], dict[str, str]]:
    """Parse ``test.sh`` into ordered unique ``SuiteSpec`` items + search text."""
    test_sh = repo_root / "test.sh"
    raw = test_sh.read_text(encoding="utf-8")
    suites: list[SuiteSpec] = []
    corpora: dict[str, str] = {}
    seen_keys: set[str] = set()

    for match in SUITE_LINE_RE.finditer(raw):
        kind, desc, cmd = match.groups()
        rel_match = SCRIPT_REL_RE.search(cmd)
        relpath = rel_match.group(1) if rel_match else None
        key = relpath if relpath else desc
        if key in seen_keys:
            continue
        seen_keys.add(key)
        serial = kind == "run_serial_suite"
        corpus = _load_suite_corpus(repo_root, relpath, cmd)
        needs_browser = _suite_needs_browser(relpath, serial, corpus)
        suites.append(
            SuiteSpec(
                key=key,
                desc=desc,
                cmd=cmd,
                relpath=relpath,
                serial=serial,
                needs_browser=needs_browser,
            )
        )
        corpora[key] = f"{key}\n{desc}\n{corpus}"

    return tuple(suites), corpora


def _normalize_relpath(path: str) -> str:
    norm = path.strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def is_docs_only_path(path: str) -> bool:
    norm = _normalize_relpath(path)
    if not norm:
        return True
    if norm in DOCS_ONLY_EXACT:
        return True
    posix = PurePosixPath(norm)
    if posix.suffix.lower() == ".md":
        return True
    if posix.parts and posix.parts[0] == "assets":
        return True
    return False


def _tool_slug_from_path(norm: str) -> str | None:
    parts = PurePosixPath(norm).parts
    if len(parts) >= 2 and parts[0] == "tools" and parts[1].startswith("agent-"):
        return parts[1][len("agent-") :]
    return None


@lru_cache(maxsize=4)
def _build_lib_to_tools_map(repo_root: Path) -> dict[str, set[str]]:
    """Map ``lib/<stem>`` to tool slugs that import or invoke it."""
    tools_dir = repo_root / "tools"
    tool_texts: dict[str, str] = {}
    code_suffixes = {"", ".py", ".sh", ".js", ".mjs", ".ts", ".rs"}
    if tools_dir.is_dir():
        for entry in sorted(tools_dir.iterdir()):
            if not entry.name.startswith("agent-"):
                continue
            slug = entry.name[len("agent-") :]
            if entry.is_file():
                tool_texts[slug] = _read_text_safe(entry)
            elif entry.is_dir():
                chunks = [
                    _read_text_safe(child)
                    for child in _walk_source_files(entry, code_suffixes)
                ]
                tool_texts[slug] = "\n".join(chunks)

    mapping: dict[str, set[str]] = {}
    lib_dir = repo_root / "lib"
    for item in _walk_source_files(lib_dir, {".py", ".sh", ".json", ".yaml"}):
        stem = item.stem
        if stem == "__init__":
            continue
        pat = re.compile(
            rf"(?:\blib\.{re.escape(stem)}\b"
            rf"|\bfrom\s+lib\s+import\b[^\n]*\b{re.escape(stem)}\b"
            rf"|lib/{re.escape(item.name)}\b"
            rf"|\bimport\s+{re.escape(stem)}\b)"
        )
        consumers = {slug for slug, txt in tool_texts.items() if pat.search(txt)}
        mapping[stem] = consumers
    return mapping


def _match_tool_suites(
    slug: str,
    suites: Sequence[SuiteSpec],
    corpora: dict[str, str],
) -> set[str]:
    matched: set[str] = set()
    slugs = {slug, *CROSS_TOOL_COUPLINGS.get(slug, ())}
    for active_slug in slugs:
        under = active_slug.replace("-", "_")
        prefix = f"tools/agent-{active_slug}/"
        name_re = re.compile(
            rf"(?:^|[_/])test_{re.escape(under)}(?:_|\.)|_{re.escape(under)}(?:_|\.)"
        )
        invoke_re = re.compile(
            rf"(?:\bagent-{re.escape(active_slug)}\b"
            rf"|tools/agent-{re.escape(active_slug)}\b"
            rf"|\bagent-do\s+(?:--raw\s+)?{re.escape(active_slug)}\b"
            rf"|(?:AGENT_DO|agent_do)\b[^\n]{{0,40}}[\"']{re.escape(active_slug)}[\"'])"
        )
        for suite in suites:
            if suite.relpath and suite.relpath.startswith(prefix):
                matched.add(suite.key)
                continue
            if name_re.search(suite.key) or invoke_re.search(corpora[suite.key]):
                matched.add(suite.key)
    return matched


def plan_ci(
    repo_root: Path,
    *,
    event_name: str = "push",
    ref: str = "refs/heads/main",
    dispatch_tier: str = "full",
    changed_files: Iterable[str] | None = None,
    full_threshold: int = FULL_PROMOTION_THRESHOLD,
) -> CIPlan:
    suites, corpora = discover_suites(repo_root)
    suite_by_key = {s.key: s for s in suites}
    total_suites = len(suites)

    if event_name == "schedule":
        return CIPlan(
            tier="full",
            reason="scheduled_nightly_full_suite",
            shards=list(FULL_SHARDS),
            suites=[s.key for s in suites],
            suite_count=total_suites,
            total_suites=total_suites,
            needs_browser=True,
            changed_files=[],
        )

    if ref.startswith("refs/tags/v"):
        return CIPlan(
            tier="full",
            reason=f"release_tag:{ref}",
            shards=list(FULL_SHARDS),
            suites=[s.key for s in suites],
            suite_count=total_suites,
            total_suites=total_suites,
            needs_browser=True,
            changed_files=[],
        )

    if event_name == "workflow_dispatch" and dispatch_tier != "targeted":
        return CIPlan(
            tier="full",
            reason="workflow_dispatch_full",
            shards=list(FULL_SHARDS),
            suites=[s.key for s in suites],
            suite_count=total_suites,
            total_suites=total_suites,
            needs_browser=True,
            changed_files=[],
        )

    if changed_files is None:
        return CIPlan(
            tier="full",
            reason="diff_unavailable_fallback",
            shards=list(FULL_SHARDS),
            suites=[s.key for s in suites],
            suite_count=total_suites,
            total_suites=total_suites,
            needs_browser=True,
            changed_files=[],
        )

    norm_files = sorted(
        {_normalize_relpath(f) for f in changed_files if f and _normalize_relpath(f)}
    )
    if not norm_files:
        return CIPlan(
            tier="none",
            reason="empty_diff",
            shards=[],
            suites=[],
            suite_count=0,
            total_suites=total_suites,
            needs_browser=False,
            changed_files=[],
        )

    global_hits = [f for f in norm_files if f in GLOBAL_FULL_PATHS]
    if global_hits:
        return CIPlan(
            tier="full",
            reason=f"global_core_path:{global_hits[0]}",
            shards=list(FULL_SHARDS),
            suites=[s.key for s in suites],
            suite_count=total_suites,
            total_suites=total_suites,
            needs_browser=True,
            changed_files=norm_files,
        )

    if all(is_docs_only_path(f) for f in norm_files):
        return CIPlan(
            tier="none",
            reason="docs_and_metadata_only",
            shards=[],
            suites=[],
            suite_count=0,
            total_suites=total_suites,
            needs_browser=False,
            changed_files=norm_files,
        )

    selected: set[str] = set()
    # Fast router baseline always included whenever macOS targeted tier runs.
    if "tests/test_dispatch.py" in suite_by_key:
        selected.add("tests/test_dispatch.py")

    lib_to_tools: dict[str, set[str]] | None = None

    for path in norm_files:
        # These authorities feed the shared documentation graph. The Stop gate
        # also needs the complete hygiene suites, not just its adapter tests.
        if path in {
            ".hygiene.yaml", "registry.yaml", "models.yaml", "lib/runtimes.json",
            "lib/launch-identity.json", "hooks/claude/agent-do-hygiene-stop-gate.py",
        }:
            selected |= _match_tool_suites("hygiene", suites, corpora)
        if is_docs_only_path(path):
            continue

        # 1. Direct suite file match
        if path in suite_by_key:
            selected.add(path)
            continue

        parts = PurePosixPath(path).parts
        top = parts[0] if parts else ""

        # 2. Tool changes: tools/agent-<slug>/**
        slug = _tool_slug_from_path(path)
        if slug:
            selected |= _match_tool_suites(slug, suites, corpora)
            continue

        # 3. Shared library changes: lib/**
        if top == "lib":
            stem = PurePosixPath(path).stem
            if lib_to_tools is None:
                lib_to_tools = _build_lib_to_tools_map(repo_root)
            pat = re.compile(rf"(?:\b{re.escape(stem)}\b|{re.escape(path)})")
            for suite in suites:
                if pat.search(corpora[suite.key]):
                    selected.add(suite.key)
            for consumer_slug in lib_to_tools.get(stem, ()):
                selected |= _match_tool_suites(consumer_slug, suites, corpora)
            if path == "lib/launch-identity.json":
                for suite in suites:
                    if "identity" in suite.key or "hook" in suite.key:
                        selected.add(suite.key)
            continue

        # 4. Runtime integration hooks: hooks/<runtime>/**
        if top == "hooks":
            runtime = parts[1] if len(parts) >= 2 else ""
            stem = PurePosixPath(path).stem
            hook_re = re.compile(rf"(?:{re.escape(path)}|\b{re.escape(stem)}\b)")
            for suite in suites:
                if hook_re.search(corpora[suite.key]):
                    selected.add(suite.key)
            for core_hook_suite in (
                "tests/test_install_specs.py",
                "tests/test_global_hooks_nonblocking.py",
                "tests/test_hook_outcome_telemetry.py",
            ):
                if core_hook_suite in suite_by_key:
                    selected.add(core_hook_suite)
            if runtime == "antigravity":
                for agy_suite in (
                    "tests/test_antigravity_hooks_install.py",
                    "tests/test_antigravity_lifecycle.py",
                ):
                    if agy_suite in suite_by_key:
                        selected.add(agy_suite)
            elif runtime == "opencode" and "tests/test_opencode_hooks.py" in suite_by_key:
                selected.add("tests/test_opencode_hooks.py")
            continue

        # 5. Core bin helpers: bin/<name>
        if top == "bin" and len(parts) >= 2:
            script_name = parts[1]
            bin_re = re.compile(
                rf"(?:bin/{re.escape(script_name)}\b|\b{re.escape(script_name)}\b)"
            )
            for suite in suites:
                if bin_re.search(corpora[suite.key]):
                    selected.add(suite.key)
            for fallback in (
                "tests/test_v11_routing.py",
                "tests/test_routing_contracts.py",
                "tests/test_index_generation.sh",
            ):
                if script_name in {
                    "gen-index",
                    "intent-router",
                    "pattern-matcher",
                    "suggest",
                } and fallback in suite_by_key:
                    selected.add(fallback)
            continue

        # 6. Top-level manifests, catalogs, installer, test runner, and CI workflows
        if path == "registry.yaml":
            for key in (
                "tests/test_contracts_gate.py",
                "tests/test_contracts_drift.py",
                "tests/test_contracts_audit.py",
                "tests/test_bounds_gate.py",
                "tests/test_routing_contracts.py",
                "tests/test_quantities.py",
                "tests/test_harness.py",
                "tests/test_v11_routing.py",
                "tests/test_index_generation.sh",
                "bin/gen-tools-doc",
                "contracts drift channel empty",
                "bounds drift clean against the authority",
            ):
                if key in suite_by_key:
                    selected.add(key)
            continue

        if path == "models.yaml":
            for key in (
                "tests/test_models.py",
                "tests/test_ai_router_media.py",
                "tests/test_suggest_ai.py",
                "tests/test_prompt_hook_ai.py",
                "tests/test_manna_steward.py",
            ):
                if key in suite_by_key:
                    selected.add(key)
            continue

        if path == "install.sh":
            for key in (
                "tests/test_install_specs.py",
                "tests/test_antigravity_hooks_install.py",
                "tests/test_bash_runtime.py",
                "tests/test_dispatch.py",
            ):
                if key in suite_by_key:
                    selected.add(key)
            continue

        if path == "test.sh" or path.startswith(".github/"):
            for key in (
                "tests/test_ci_plan.py",
                "tests/test_bash_runtime.py",
                "tests/test_dispatch.py",
            ):
                if key in suite_by_key:
                    selected.add(key)
            continue

        # 7. Support files under tests/ (helpers/fixtures) or any other path
        if top == "tests":
            stem = PurePosixPath(path).stem
            pat = re.compile(rf"\b{re.escape(stem)}\b")
            for suite in suites:
                if pat.search(corpora[suite.key]):
                    selected.add(suite.key)
            if "tests/test_tool_regressions.py" in suite_by_key:
                selected.add("tests/test_tool_regressions.py")
            continue

        for fallback in ("tests/test_tool_regressions.py", "tests/test_bash_runtime.py"):
            if fallback in suite_by_key:
                selected.add(fallback)

    ordered_suites = [s.key for s in suites if s.key in selected]

    if len(ordered_suites) > full_threshold:
        return CIPlan(
            tier="full",
            reason=f"suite_fanout_exceeded:{len(ordered_suites)}>{full_threshold}",
            shards=list(FULL_SHARDS),
            suites=[s.key for s in suites],
            suite_count=total_suites,
            total_suites=total_suites,
            needs_browser=True,
            changed_files=norm_files,
        )

    needs_browser = any(suite_by_key[k].needs_browser for k in ordered_suites)
    return CIPlan(
        tier="targeted",
        reason=f"targeted_suites:{len(ordered_suites)}",
        shards=list(TARGETED_SHARDS),
        suites=ordered_suites,
        suite_count=len(ordered_suites),
        total_suites=total_suites,
        needs_browser=needs_browser,
        changed_files=norm_files,
    )


def _git_commit_exists(repo_root: Path, rev: str) -> bool:
    if not rev or set(rev) == {"0"}:
        return False
    proc = subprocess.run(
        ["git", "cat-file", "-e", f"{rev}^{{commit}}"],
        cwd=repo_root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0


def _git_diff_names(repo_root: Path, *diff_args: str) -> list[str] | None:
    proc = subprocess.run(
        ["git", "diff", "--name-only", *diff_args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def resolve_changed_files(
    repo_root: Path,
    *,
    event_name: str,
    base_ref: str = "",
    before_sha: str = "",
    head_sha: str = "HEAD",
) -> list[str] | None:
    """Resolve changed file paths from Git history for CI events."""
    head = head_sha if head_sha else "HEAD"
    if event_name == "pull_request" and base_ref:
        remote_base = f"origin/{base_ref}"
        if _git_commit_exists(repo_root, remote_base):
            names = _git_diff_names(repo_root, f"{remote_base}...{head}")
            if names is not None:
                return names
        if _git_commit_exists(repo_root, base_ref):
            names = _git_diff_names(repo_root, f"{base_ref}...{head}")
            if names is not None:
                return names
        return None

    if before_sha and _git_commit_exists(repo_root, before_sha):
        # Two-dot diff accurately reports net changed files across both normal
        # fast-forward pushes and history-rewriting force-pushes.
        return _git_diff_names(repo_root, before_sha, head)

    if _git_commit_exists(repo_root, f"{head}~1"):
        return _git_diff_names(repo_root, f"{head}~1", head)

    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic Two-Tier CI planner")
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Repository root containing test.sh",
    )
    parser.add_argument(
        "--event",
        default=os.environ.get("GITHUB_EVENT_NAME", "push"),
        help="GitHub event name (push, pull_request, schedule, workflow_dispatch)",
    )
    parser.add_argument(
        "--ref",
        default=os.environ.get("GITHUB_REF", "refs/heads/main"),
        help="Git ref (e.g. refs/heads/main or refs/tags/v2)",
    )
    parser.add_argument(
        "--dispatch-tier",
        default=os.environ.get("INPUT_TIER", "full"),
        help="workflow_dispatch tier input (full or targeted)",
    )
    parser.add_argument(
        "--base-ref",
        default=os.environ.get("GITHUB_BASE_REF", ""),
        help="Pull request base branch name",
    )
    parser.add_argument(
        "--before",
        default=os.environ.get("GITHUB_EVENT_BEFORE", ""),
        help="Previous commit SHA on push events",
    )
    parser.add_argument(
        "--head",
        default=os.environ.get("GITHUB_SHA", "HEAD"),
        help="Head commit SHA",
    )
    parser.add_argument(
        "--changed-file",
        action="append",
        dest="changed_files",
        help="Explicit changed file path (repeatable; bypasses git diff when passed)",
    )
    parser.add_argument(
        "--write-only-list",
        default="",
        help="Write newline-delimited selected suite keys to this file",
    )
    parser.add_argument(
        "--github-output",
        default=os.environ.get("GITHUB_OUTPUT", ""),
        help="Path to GITHUB_OUTPUT key=value file",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print full plan as JSON",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    if args.changed_files is not None:
        changed = args.changed_files
    elif args.event == "schedule" or args.ref.startswith("refs/tags/v") or (
        args.event == "workflow_dispatch" and args.dispatch_tier != "targeted"
    ):
        changed = []
    else:
        changed = resolve_changed_files(
            repo_root,
            event_name=args.event,
            base_ref=args.base_ref,
            before_sha=args.before,
            head_sha=args.head,
        )

    plan = plan_ci(
        repo_root,
        event_name=args.event,
        ref=args.ref,
        dispatch_tier=args.dispatch_tier,
        changed_files=changed,
    )

    if args.write_only_list:
        out_path = Path(args.write_only_list)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            "\n".join(plan.suites) + ("\n" if plan.suites else ""),
            encoding="utf-8",
        )

    if args.github_output:
        suites_payload = "\n".join(plan.suites) + ("\n" if plan.suites else "")
        suites_b64 = base64.b64encode(suites_payload.encode("utf-8")).decode("ascii")
        gh_out = Path(args.github_output)
        with gh_out.open("a", encoding="utf-8") as fh:
            fh.write(f"tier={plan.tier}\n")
            fh.write(f"reason={plan.reason}\n")
            fh.write(f"shards={json.dumps(plan.shards)}\n")
            fh.write(
                f"needs_browser={'true' if plan.needs_browser else 'false'}\n"
            )
            fh.write(f"suite_count={plan.suite_count}\n")
            fh.write(f"total_suites={plan.total_suites}\n")
            fh.write(f"suites_b64={suites_b64}\n")

    if args.json:
        print(json.dumps(asdict(plan), indent=2))
    else:
        print(
            f"ci-plan: tier={plan.tier} reason={plan.reason} "
            f"suites={plan.suite_count}/{plan.total_suites} "
            f"shards={plan.shards} needs_browser={plan.needs_browser}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

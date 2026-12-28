#!/usr/bin/env python3
"""Regression coverage for the git-tracked Manna steward catalog (`.manna/steward.json`).

Covers the unified pipeline in `tools/agent-manna/serve/steward.py` and its
Rust reader (`src/steward.rs`):

- catalog round-tripping and byte parity between the Python writer and Rust,
- per-ticket content-hash invalidation (one edited ticket is read again, the
  others are left alone),
- `shared_surfaces` inference (project index on a new source file, migrations
  directory on a schema edit),
- `needs_spec` and `serial_driver` classification, including the structural
  overrides that hold whatever the model answers,
- unified staffing read back through `manna state --json`,
- the whole-board Steward (circuits, cycle-checked missing blockers, findings),
- the board lock, superseded answers, and the `manna sync` receipt.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import yaml
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVE_DIR = ROOT / "tools" / "agent-manna" / "serve"
LIB_DIR = ROOT / "lib"
FIXTURE = (
    ROOT / "tools" / "agent-manna" / "tests" / "fixtures" / "steward-catalog-v3.json"
)
for extra in (str(SERVE_DIR), str(LIB_DIR)):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import steward  # noqa: E402

BANNED_PROJECT_JARGON = (
    "swift",
    "swiftui",
    "xcode",
    "pbxproj",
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

PBXPROJ = "app/App.xcodeproj/project.pbxproj"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


# --------------------------------------------------------------------------
# Unit: deterministic inference
# --------------------------------------------------------------------------


def test_shared_surfaces_inference() -> None:
    index = steward.RepoIndex.from_files(
        [
            PBXPROJ,
            "app/Sources/Roster/RosterView.swift",
            "tools/cli/tool.xcodeproj/project.pbxproj",
            "tools/cli/Sources/main.swift",
            "db/migrations/001_init.sql",
            "db/schema.sql",
            "services/billing/migrations/0001_initial.py",
            "services/billing/schema.prisma",
            "src/hostlink/agent.py",
            ".manna/issues.jsonl",
            ".handoff/README.md",
        ]
    )
    require(
        ".manna/issues.jsonl" not in index.files, "board paperwork leaked into index"
    )

    # A new source file edits the project index of the project that contains it.
    require(
        steward.infer_shared_surfaces(["app/Sources/Roster/SweepSheet.swift"], index)
        == [PBXPROJ],
        "new source file under app/ must add app's project index",
    )
    require(
        steward.infer_shared_surfaces(["tools/cli/Sources/flags.swift"], index)
        == ["tools/cli/tool.xcodeproj/project.pbxproj"],
        "new source file must pick the nearest containing project",
    )
    # With no containing project, every project index is a candidate.
    require(
        steward.infer_shared_surfaces(["src/hostlink/Bridge.swift"], index)
        == [PBXPROJ, "tools/cli/tool.xcodeproj/project.pbxproj"],
        "uncontained new source file must name every project index",
    )
    # Editing an existing source file does not touch the project index.
    require(
        steward.infer_shared_surfaces(["app/Sources/Roster/RosterView.swift"], index)
        == [],
        "existing source file must not add a project index",
    )
    # A new or existing migration contends on its migrations directory.
    require(
        steward.infer_shared_surfaces(["db/migrations/002_add_leads.sql"], index)
        == ["db/migrations"],
        "migration file must add its migrations directory",
    )
    # A schema edit adds the nearest migrations directory.
    require(
        steward.infer_shared_surfaces(["services/billing/schema.prisma"], index)
        == ["services/billing/migrations"],
        "schema edit must add the nearest migrations directory",
    )
    require(
        steward.infer_shared_surfaces(["db/schema.sql"], index) == ["db/migrations"],
        "schema.sql must add db/migrations",
    )
    require(
        steward.infer_shared_surfaces(["src/hostlink/agent.py"], index) == [],
        "ordinary file must add no shared surface",
    )

    # Path normalization: tracked, unique basename, new file, refusals.
    require(
        steward.normalize_path("RosterView.swift", index)
        == "app/Sources/Roster/RosterView.swift",
        "unique basename must resolve",
    )
    require(
        steward.normalize_path("`Sources/Roster/RosterView.swift:455`", index)
        == "app/Sources/Roster/RosterView.swift",
        "suffix with line number must resolve",
    )
    require(
        steward.normalize_path("app/Sources/Roster/SweepSheet.swift", index)
        == "app/Sources/Roster/SweepSheet.swift",
        "new file in a tracked directory must be kept",
    )
    for refused in (
        "nowhere/Ghost.swift",
        "tools",
        "../etc/passwd",
        "/abs/path.py",
        ".manna/issues.jsonl",
        ".handoff/README.md",
    ):
        require(
            steward.normalize_path(refused, index) is None,
            f"{refused!r} must not become a footprint path",
        )


def test_route_paths_preserve_balanced_internal_segments() -> None:
    paths = [
        "apps/web/app/(cockpit)",
        "apps/web/app/orders/[id]",
        "apps/web/app/@modal/(.)peek",
        "apps/web/app/[[...slug]]",
    ]
    index = steward.RepoIndex.from_files([p + "/page.tsx" for p in paths])
    for path in paths:
        for token in (path, f"({path})", f"[{path}]", f"`{path}`:", f'"{path}",'):
            require(steward.normalize_path(token, index) == path, f"corrupted {token}")
        require(
            steward.extract_mentioned_paths(f"Edit ({path}), then stop.", index)
            == [path],
            f"prose punctuation entered path: {path}",
        )
    for invalid in (
        "apps/web/app/(cockpit",
        "apps/web/app/orders/[id",
        "apps/web/app/bad)/x",
        "apps/web/app/([bad)]",
    ):
        require(steward.normalize_path(invalid, index) is None, f"accepted {invalid}")


def test_guessed_folder_resolves_unique_basename_but_explicit_creation_survives() -> (
    None
):
    actual = "packages/recommendations/src/order-status.ts"
    guessed = "apps/dashboard/lib/order-status.ts"
    new_route = "apps/web/app/inventory/page.tsx"
    index = steward.RepoIndex.from_files(
        [
            actual,
            "apps/dashboard/lib/helpers.ts",
            "apps/web/app/inventory/layout.tsx",
            "apps/web/app/orders/page.tsx",
        ]
    )
    require(steward.normalize_path(guessed, index) == actual, "guessed folder bypass")
    require(
        steward.normalize_path(guessed, index, explicit_text_paths={guessed})
        == guessed,
        "explicit new file was redirected",
    )
    require(
        steward.normalize_path(new_route, index) == new_route, "route was redirected"
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "order.md").write_text(f"Create `{guessed}`.")
        ctx = steward.IntakeContext(root, index, [], {}, [], {}, "")
        row = {
            "id": "mn-aaaaaa",
            "title": "Add status",
            "type": "item",
            "prompt": "order.md",
        }
        answer = {"work_kind": "build", "paths": [guessed]}
        result = steward.build_entry(row, answer, ctx, model=None)
        require(result["footprint"]["paths"] == [guessed], "handoff explicit path lost")
        row.pop("prompt")
        result = steward.build_entry(row, answer, ctx, model=None)
        require(
            result["footprint"]["paths"] == [actual], "model guess survived build_entry"
        )


DOCS_FIRST_FILES = {
    "README.md": "# Project\n",
    "AGENTS.md": "# Engineering\n",
    "docs/architecture/program-plan.md": "# Plan\n",
    "scripts/check.sh": "#!/bin/sh\n",
}


def test_grounded_untracked_paths() -> None:
    index = steward.RepoIndex.from_files(list(DOCS_FIRST_FILES))
    targets = [
        "package.json",
        "pnpm-workspace.yaml",
        "turbo.json",
        "tsconfig.json",
        "Cargo.toml",
        "pyproject.toml",
        "render.yaml",
        "pnpm-lock.yaml",
        "supabase/migrations/0001_init.sql",
        "packages/database/src/index.ts",
        "tools/agent-new/foo.py",
        "apps/web/app/@modal/(.)peek",
        "apps/web/app/[[...slug]]",
        "apps/web/app/orders/[id]",
        "packages/domain",
        "services/sync",
        "crates/core",
        ".github/workflows",
        "scripts/new-module",
        "custom-root/src/main.rs",
        *sorted(steward.KNOWN_EXTENSIONLESS_FILES),
        *[
            f"sample.{ext}"
            for ext in (
                "json",
                "mjs",
                "cjs",
                "mts",
                "cts",
                "css",
                "scss",
                "html",
                "prisma",
                "graphql",
                "proto",
                "lock",
            )
        ],
    ]
    tokens = {
        match.group(1)
        for match in steward.PATH_TOKEN_RE.finditer(
            "Create " + ", ".join(f"`{path}`" for path in targets)
        )
    }
    require(tokens == set(targets), f"create target tokenization: {tokens}")
    for path in targets:
        require(
            steward.normalize_path(
                path,
                index,
                explicit_text_paths=tokens,
                allow_new_untracked=True,
            )
            == path,
            f"grounded create path lost: {path}",
        )
    for path, explicit in (
        ("packages/domain", {"packages/domain/src/index.ts"}),
        ("packages/domain/src/index.ts", {"packages/domain"}),
    ):
        require(
            steward.normalize_path(
                path,
                index,
                explicit_text_paths=explicit,
                allow_new_untracked=True,
            )
            == path,
            f"grounded directory relation lost: {path}",
        )
    invalid = [
        "@org/pkg",
        "@types/node",
        "EN/ES",
        "B/R",
        "PDF/CSV",
        "14d/28d",
        "draft/submit/review",
        "CI/Render/Supabase",
        "custom-root/no-context",
        "Next.js",
        "Node.js",
        "React.js",
        "Vue.js",
        "v1.0.4",
        "values/122.5",
        "packages/domain/*",
        "packages/domain/foo?.ts",
        "https://host/file.ts",
        "packages/../private.ts",
        "packages",
        "apps",
        "packages//domain",
    ]
    for repo in (index, steward.RepoIndex.from_files([])):
        for path in invalid:
            require(
                steward.normalize_path(
                    path,
                    repo,
                    explicit_text_paths={path},
                    allow_new_untracked=True,
                )
                is None,
                f"prose or invalid target admitted: {path}",
            )
        require(
            steward.normalize_path(
                "nowhere/Ghost.swift",
                repo,
                explicit_text_paths=tokens,
                allow_new_untracked=True,
            )
            is None,
            "ungrounded model invention admitted",
        )
    require(
        steward.normalize_path("packages/domain/src/index.ts", index) is None
        and steward.normalize_path("package.json", index) is None,
        "default normalization became permissive",
    )
    require(
        steward.extract_mentioned_paths("Create packages/domain/src/index.ts", index)
        == [],
        "read-only mentioned-path extraction changed its contract",
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ctx = steward.IntakeContext(root, index, [], {}, [], {}, "")
        (root / "order.md").write_text("Create packages/domain/src/index.ts")
        row = {"id": "mn-aaaaaa", "title": "Build domain", "prompt": "order.md"}
        result = steward.build_entry(
            row, {"paths": ["packages/domain"]}, ctx, model=None
        )
        require(
            result["footprint"]["paths"] == ["packages/domain"],
            "handoff grounding lost",
        )


def test_citations_do_not_become_write_paths() -> None:
    index = steward.RepoIndex.from_files(
        [
            "docs/spec.md",
            "AGENTS.md",
            "schemas/api.yaml",
            "scripts/check.sh",
            "app/RosterView.swift",
            "db/schema.sql",
            "src/hostlink/agent.py",
        ]
    )
    ctx = steward.IntakeContext(Path("."), index, [], {}, [], {}, "")

    def footprint(text: str, **answer: object) -> list[str]:
        row = {"id": "mn-aaaaaa", "title": "Build parser", "description": text}
        return steward.build_entry(row, answer, ctx, model=None)["footprint"]["paths"]

    introducers = [
        "per",
        "as per",
        "see",
        "see also",
        "refer to",
        "referring to",
        "cited in",
        "citing",
        "according to",
        "conforming to",
        "in accordance with",
        "compliant with",
        "based on",
        "source:",
        "spec:",
        "specification:",
        "reference:",
        "ref:",
        "input:",
        "inputs:",
        "context:",
        "read",
        "consult",
        "run",
        "execute",
        *[
            f"as {verb} {prep}"
            for verb in (
                "defined",
                "specified",
                "described",
                "documented",
                "outlined",
                "detailed",
                "mandated",
                "governed",
                "guided",
                "locked",
                "sealed",
                "ratified",
                "recorded",
                "captured",
                "established",
            )
            for prep in ("in", "by")
        ],
        *[
            f"{verb} against"
            for verb in (
                "verify",
                "verified",
                "validate",
                "validated",
                "check",
                "checked",
                "reconcile",
                "reconciled",
                "test",
                "tested",
                "audit",
                "audited",
                "compare",
                "compared",
            )
        ],
    ]
    for intro in introducers:
        for reference in (
            "docs/spec.md",
            "the sealed canonical shared spec `docs/spec.md`",
        ):
            require(
                footprint(f"Implement parser {intro} {reference}.") == [],
                f"citation leaked: {intro}",
            )
    require(
        footprint("see AGENTS.md; according to schemas/api.yaml; run scripts/check.sh")
        == [],
        "read-only inputs leaked",
    )
    require(
        footprint("Add Lead view sorting in RosterView.swift")
        == ["app/RosterView.swift"],
        "bare in lost edit",
    )
    require(
        footprint("Fix race in src/hostlink/agent.py") == ["src/hostlink/agent.py"],
        "bare in lost repair",
    )
    require(footprint("Edits db/schema.sql") == ["db/schema.sql"], "direct edit lost")
    require(
        footprint("Uses docs/spec.md", read_only_paths=["docs/spec.md"]) == [],
        "model read-only ignored",
    )
    require(
        footprint("Uses spec.md", read_only_paths=["docs/spec.md"]) == [],
        "read-only alias ignored",
    )
    for verb in (
        "edit",
        "edits",
        "update",
        "updates",
        "modify",
        "modifies",
        "rewrite",
        "rewrites",
        "patch",
        "patches",
        "create",
        "creates",
        "delete",
        "deletes",
        "remove",
        "removes",
    ):
        require(
            footprint(
                f"Per docs/spec.md. {verb} docs/spec.md.",
                read_only_paths=["docs/spec.md"],
            )
            == ["docs/spec.md"],
            f"direct mutation lost: {verb}",
        )
    require(
        footprint("Per docs/spec.md. Work in docs/spec.md.") == ["docs/spec.md"],
        "second non-citation lost",
    )
    require(
        footprint(
            "Per docs/spec.md", paths=["docs/spec.md"], read_only_paths=["docs/spec.md"]
        )
        == ["docs/spec.md"],
        "explicit model edit lost",
    )
    require(
        steward.extract_mentioned_paths("Per docs/spec.md", index) == ["docs/spec.md"],
        "intake lost citation context",
    )


def test_schema_work_reserves_generated_database_types() -> None:
    generated = [
        "packages/database/types/database.ts",
        "database.types.ts",
        "src/database.types.js",
        "src/db.types.ts",
        "src/supabase.types.ts",
    ]
    index = steward.RepoIndex.from_files(
        ["supabase/migrations/001.sql", "db/schema.prisma", "src/unrelated.ts"]
        + generated
    )
    for path in (
        "supabase/migrations/002.sql",
        "supabase/migrations",
        "db/schema.prisma",
        "db/schema.sql",
        "db/schema.rb",
        "db/structure.sql",
    ):
        actual = steward.infer_shared_surfaces([path], index)
        require(
            set(actual) == set(generated + ["supabase/migrations"]),
            f"schema footprint missing generated types: {path}: {actual}",
        )
    require(
        steward.infer_shared_surfaces(["src/unrelated.ts"], index) == [],
        "ordinary work reserved database types",
    )
    no_migrations = steward.RepoIndex.from_files(generated)
    require(
        set(steward.infer_shared_surfaces(["schema.sql"], no_migrations))
        == set(generated),
        "schema-only repo lost generated types",
    )


def test_steward_roles_support_configured_effort_and_structured_outputs() -> None:
    import models

    with mock.patch.dict(
        os.environ, {"AGENT_DO_MODELS_FILE": str(ROOT / "models.yaml")}
    ):
        config = models.load_config()
        for role, effort in (
            ("fast", "low"),
            ("steward_intake", "high"),
            ("steward_board", "high"),
        ):
            require(role in models.VALID_ROLES, f"{role} not admitted")
            require(config["roles"][role]["generation"]["effort"] == effort, role)
            for index, ref in enumerate(config["roles"][role]["chain"]):
                provider, model = models.parse_model_ref(ref)
                entry = config["models"][ref]
                record = entry["capabilities"]
                is_ga_fallback = entry.get("tier") == "ga"
                if index == 0:
                    require(
                        not is_ga_fallback, f"{role} primary {ref} must be frontier"
                    )
                require(
                    record["structured_outputs"]["supported"],
                    f"{ref} lacks structured output",
                )
                params = models.generation_params(model, provider, role)
                if provider == "anthropic":
                    effort_supported = (record.get("effort") or {}).get(
                        "supported"
                    ) is True
                    thinking_supported = (
                        (record.get("thinking") or {}).get("types") or {}
                    ).get("adaptive", {}).get("supported") is True
                    if not is_ga_fallback:
                        require(
                            effort_supported and thinking_supported,
                            f"{ref} missing effort/thinking capabilities",
                        )
                    if effort_supported:
                        require(
                            params["output_config"]["effort"] == effort,
                            f"{ref}: {params}",
                        )
                    else:
                        require("output_config" not in params, f"{ref}: {params}")
                    if thinking_supported:
                        require(
                            params["thinking"]["type"] == "adaptive", f"{ref}: {params}"
                        )
                    else:
                        require("thinking" not in params, f"{ref}: {params}")
                elif provider == "google":
                    level_supported = (record.get("thinking_level") or {}).get(
                        "supported"
                    ) is True
                    if not is_ga_fallback:
                        require(
                            level_supported, f"{ref} missing thinking_level capability"
                        )
                    if level_supported:
                        require(
                            params["thinkingConfig"]["thinkingLevel"] == effort.upper(),
                            f"{ref}: {params}",
                        )
                    else:
                        require("thinkingConfig" not in params, f"{ref}: {params}")
                else:
                    reasoning_supported = (record.get("reasoning_effort") or {}).get(
                        "supported"
                    ) is True
                    if not is_ga_fallback:
                        require(
                            reasoning_supported,
                            f"{ref} missing reasoning_effort capability",
                        )
                    if reasoning_supported:
                        require(
                            params["reasoning"]["effort"] == effort, f"{ref}: {params}"
                        )
                    else:
                        require("reasoning" not in params, f"{ref}: {params}")


def test_design_first_and_driver_signals() -> None:
    directives = [
        "Design first, do not build from this text.",
        "Spec-first: the shape is undecided.",
        "Do not build yet; the contract is open.",
        "Don't implement this until the schema ruling lands.",
        "This is not yet ready to build.",
        "Needs a spec before any code.",
        "[DESIGN-FIRST] Rework admission",
    ]
    for text in directives:
        require(
            steward.detect_design_first(text) is not None,
            f"directive not detected: {text!r}",
        )
    not_directives = [
        "Measure VAX/VAC rows first, then implement prefix rule",
        "Step 1: query read-only VAX/VAC rows; Step 2: implement the prefix rule in order-status.ts and catalog-categories.ts.",
        # A ticket describing the rule, in quotes or code, is not giving it.
        'Tickets whose text says "design first / do not build yet" get `readiness: needs_spec`.',
        "Mark such rows `needs_spec` and raise a finding.",
        "Do not build a second index; reuse the first.",
        "Build the roster sort.",
        "```\ndesign first\n```",
        # The compound as a modifier describes; it does not instruct. Measured
        # on this board: a delivery note about the rule held its own ticket back.
        "Design-first wording outside quotations is needs_spec.",
        "A spec-first approach was considered and dropped.",
        "Make the design first-class in the roster.",
    ]
    for text in not_directives:
        require(
            steward.detect_design_first(text) is None,
            f"false positive on: {text!r} -> {steward.detect_design_first(text)!r}",
        )

    require(
        steward.has_driver_marker("[ACCOUNTS][L0][DRIVER] Roll out accounts"),
        "driver tag",
    )
    require(
        steward.has_driver_marker("[lane driver] Release train"), "driver tag words"
    )
    require(not steward.has_driver_marker("Update the GPU driver shim"), "prose driver")
    require(not steward.has_driver_marker("[DRIVERS] Printer drivers"), "plural tag")
    require(
        steward.is_structural_operator("Field check: reboot the studio"), "field check"
    )
    require(
        steward.is_structural_operator("[DECISION] Pick the vendor"), "decision marker"
    )
    require(
        steward.strip_markers("[HOLY][BOARD] War plan waves") == "War plan waves",
        "strip_markers",
    )


def test_deterministic_rows_and_staffing_records() -> None:
    """Dreams and umbrella tracks get the row their type implies, with no
    model call; staffing records what `staffing.yaml` says an intent means."""
    dream = {
        "id": "mn-d00001",
        "type": "dream",
        "title": "  [IDEA] Voice roster ",
        "description": "Speak a name to jump to it. Maybe later.",
    }
    row = steward.deterministic_entry(dream)
    require(
        (
            row["work_kind"],
            row["readiness"],
            row["priority"],
            row["staffing"],
            row["model"],
        )
        == ("dream", "needs_spec", "p3", None, None)
        and row["display_title"] == "Voice roster"
        and row["summary"] == "Speak a name to jump to it."
        and row["content_hash"] == steward.item_content_hash(dream)
        and row["footprint"]
        == {"paths": [], "shared_surfaces": [], "live_surfaces": []},
        f"dream row: {row}",
    )
    umbrella = {"id": "mn-t00001", "type": "track", "title": "Roster program"}
    row = steward.deterministic_entry(umbrella)
    require(
        (row["work_kind"], row["readiness"], row["priority"])
        == ("track", "ready", "p2")
        and row["summary"] == "Roster program",
        f"umbrella track row: {row}",
    )
    require(
        not steward.needs_model(dream) and not steward.needs_model(umbrella),
        "dreams and umbrella tracks must not cost a model call",
    )
    require(
        steward.needs_model(
            {**umbrella, "prompt": ".handoff/x.md", "handoff_digest": "sha256:1"}
        )
        and steward.needs_model({"id": "mn-i00001", "title": "An item"}),
        "items and dispatchable tracks are read by the model",
    )
    # Dreams never count toward freshness; done rows never count at all.
    rows = [dream, umbrella, {"id": "mn-i00002", "title": "Closed", "status": "done"}]
    require(
        [r["id"] for r in steward.cataloged_rows(rows)] == ["mn-t00001"],
        "cataloged_rows must be open non-dream rows",
    )

    config = {
        "defaults": {"intent": "engineering"},
        "runtimes": {
            "codex": {"model": "gpt-6-astra", "level": "high"},
            "antigravity": {"model": "gemini-4-neon", "level": "high", "tier": "fast"},
        },
        "intents": {
            "engineering": {"runtime": "codex", "level": "high"},
            "corpus_synthesis": {"runtime": "antigravity", "level": "med"},
        },
    }
    require(
        steward.resolve_staffing("engineering", "build", "Core logic.", config)
        == {
            "intent": "engineering",
            "actor": "builder",
            "runtime": "codex",
            "tier": "flagship",
            "level": "high",
            "rationale": "Core logic.",
        },
        "builder staffing record",
    )
    require(
        steward.resolve_staffing("corpus_synthesis", "verify", "", config)
        == {
            "intent": "corpus_synthesis",
            "actor": "reviewer",
            "runtime": "antigravity",
            "tier": "fast",
            "level": "med",
            "rationale": None,
        },
        "reviewer staffing record must take the runtime's declared tier",
    )
    require(
        steward.resolve_staffing("operator", "check", "A person decides.", config)
        == {
            "intent": "operator",
            "actor": "operator",
            "runtime": None,
            "tier": None,
            "level": None,
            "rationale": "A person decides.",
        },
        "operator staffing record",
    )
    # Hash inputs: id, type, title, description, handoff digest; nothing else.
    base = {"id": "mn-i00003", "title": "Sort leads", "description": "Sort them."}
    digest = steward.item_content_hash(base)
    require(
        steward.item_content_hash(
            {
                **base,
                "status": "in_progress",
                "claimed_by": "x",
                "blocked_by": ["mn-i00001"],
                "track": "mn-t00001",
                "title": "  Sort leads\n",
            }
        )
        == digest,
        "status, claims, blockers, track and outer whitespace must not change the content hash",
    )
    for change in (
        {"title": "Sort leads first"},
        {"description": "Sort them all."},
        {"handoff_digest": "sha256:feed"},
        {"type": "dream"},
        {"id": "mn-i00004"},
    ):
        require(
            steward.item_content_hash({**base, **change}) != digest,
            f"{change} must change the content hash",
        )


def test_design_first_floor_reads_the_ticket_not_the_handoff() -> None:
    """The deterministic floor is the title and description. A handoff that
    mentions the wording leaves `readiness` to the model's answer."""
    index = steward.RepoIndex.from_files(["src/roster.py", "README.md"])
    ctx = steward.IntakeContext(
        root=Path("."),
        index=index,
        intents=[("engineering", {})],
        staffing_config={
            "defaults": {"intent": "engineering"},
            "runtimes": {"codex": {"model": "gpt-6-astra", "level": "high"}},
            "intents": {"engineering": {"runtime": "codex", "level": "high"}},
        },
        circuits=[],
        tracks_by_id={},
        system_prompt="",
    )

    def answer(readiness: str) -> dict:
        return {
            "rationale": "Core logic.",
            "intent": "engineering",
            "display_title": "Sort the roster",
            "summary": "The roster sorts by lead.",
            "work_kind": "build",
            "readiness": readiness,
            "readiness_reason": "The handoff says the shape is undecided.",
            "priority": "p2",
            "paths": ["src/roster.py"],
            "shared_surfaces": [],
            "circuit": "",
        }

    # The handoff is not an argument at all: nothing in it can reach the floor.
    plain = {
        "id": "mn-f00001",
        "title": "Sort the roster",
        "description": "Sort it by lead.",
    }
    row = steward.build_entry(plain, answer("ready"), ctx, model="p/m")
    require(
        row["readiness"] == "ready" and row["findings"] == [],
        f"model's ready must stand: {row}",
    )
    # The model's own needs_spec (its reading of the handoff) is kept, with its reason.
    row = steward.build_entry(plain, answer("needs_spec"), ctx, model="p/m")
    require(
        row["readiness"] == "needs_spec"
        and row["findings"][0]["kind"] == "park_as_dream"
        and "undecided" in row["findings"][0]["summary"],
        f"model's needs_spec must carry its reason: {row}",
    )
    # The ticket's own description is the floor, whatever the model answered.
    told = {**plain, "description": "Design first, do not build from this text."}
    row = steward.build_entry(told, answer("ready"), ctx, model="p/m")
    require(
        row["readiness"] == "needs_spec"
        and "Design first" in row["findings"][0]["summary"],
        f"a description that says design first must hold the ticket: {row}",
    )


def test_canonical_bytes_match_rust_fixture() -> None:
    """The fixture is the shared proof: Rust parses it and re-emits identical
    bytes (`python_written_fixture_round_trips_to_identical_bytes`); here the
    Python writer does the same."""
    text = FIXTURE.read_text(encoding="utf-8")
    require(
        steward.canonical_json(json.loads(text)) == text,
        "Python canonical_json no longer reproduces the shared fixture",
    )
    with tempfile.TemporaryDirectory() as tmp_raw:
        root = Path(tmp_raw)
        (root / ".manna").mkdir()
        (root / steward.CATALOG_REL).write_text(text, encoding="utf-8")
        loaded = steward.load_catalog(root)
        require(steward.canonical_json(loaded) == text, "load_catalog lost a field")

        # The writer never overwrites a catalog it cannot read.
        for bad in (
            "<<<<<<< ours\n{}\n",
            '{"schema": "steward-catalog/4", "items": {}}',
        ):
            (root / steward.CATALOG_REL).write_text(bad, encoding="utf-8")
            try:
                steward.update_catalog(root, lambda *_: None)
            except steward.CatalogError:
                pass
            else:
                raise AssertionError(f"unreadable catalog was overwritten: {bad!r}")
            require(
                (root / steward.CATALOG_REL).read_text(encoding="utf-8") == bad,
                "refused catalog must be left exactly as found",
            )


def test_prompts_are_project_agnostic() -> None:
    canonical_yaml = ROOT / "tools" / "agent-manna" / "staffing.yaml"
    lower_yaml = canonical_yaml.read_text(encoding="utf-8").lower()
    for term in BANNED_PROJECT_JARGON:
        require(term not in lower_yaml, f"jargon {term!r} leaked into staffing.yaml")
    with tempfile.TemporaryDirectory() as tmp_raw:
        home = Path(tmp_raw)
        (home / "manna").mkdir()
        shutil.copyfile(canonical_yaml, home / "manna" / "staffing.yaml")
        with mock.patch.dict(os.environ, {"AGENT_DO_HOME": str(home)}):
            intents = steward.load_staffing_intents()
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
        f"unexpected intent order: {[name for name, _ in intents]}",
    )
    for prompt in (steward.intake_instructions(intents), steward.board_instructions()):
        lower = prompt.lower()
        for phrase in (
            "agent-do",
            "agent-do manna dispatch",
            "up to N",
            "Git worktrees",
            "local tracked source files ONLY",
            "Supabase, Postgres",
            "cloud storage",
            "webhooks/queues",
            "rate-limited APIs",
            "LLM/vision",
            "work_kind: live_run",
            "live_surfaces",
            "paid_llm_batch",
            ".dev/",
            "read-only data",
            "readiness: ready",
            "park_as_dream",
            "human",
            "1-hop",
            "# Tracked Files",
            "packages/*/src/index.ts",
            "mod.rs",
            "lib.rs",
            "workspaces.ts",
            "routes.ts",
            "nav.ts",
            "Project Reality Header",
            "handoff_slot",
            "recent_commits",
            "recent_closed",
            "project_memory",
        ):
            require(phrase in prompt, f"missing execution/context law: {phrase}")
        require("\u2014" not in prompt, "prompt must contain zero em-dashes")
        for term in BANNED_PROJECT_JARGON:
            require(term not in lower, f"jargon {term!r} leaked into a system prompt")
    schema = steward.intake_schema(steward.intent_names(intents))
    require(
        schema["properties"]["read_only_paths"]
        == {"type": "array", "items": {"type": "string"}}
        and "`read_only_paths`" in steward.intake_instructions(intents),
        "intake must request read-only input paths",
    )
    keys = list(schema["properties"].keys())
    require(
        keys[:2] == ["rationale", "intent"] and schema["required"] == keys,
        f"rationale must precede intent and every field is required: {keys}",
    )
    require(
        schema["properties"]["work_kind"]["enum"]
        == ["build", "live_run", "verify", "check", "maintenance", "serial_driver"],
        f"unexpected work_kind enum: {schema['properties']['work_kind']}",
    )


# --------------------------------------------------------------------------
# Integration: a real board, a fake model, the real Rust reader
# --------------------------------------------------------------------------


class Board:
    def __init__(self, tmp: Path, *, files: dict[str, str] | None = None) -> None:
        self.manna_bin = ROOT / "tools" / "agent-manna" / "agent-manna"
        self.home = tmp / "agent-do-home"
        (self.home / "manna").mkdir(parents=True)
        shutil.copyfile(
            ROOT / "tools" / "agent-manna" / "staffing.yaml",
            self.home / "manna" / "staffing.yaml",
        )
        self.repo = tmp / "steward-repo"
        files = (
            files
            if files is not None
            else {
                PBXPROJ: "// project index\n",
                "app/Sources/Roster/RosterView.swift": "// roster\n",
                "src/hostlink/agent.py": "# agent\n",
                "db/migrations/001_init.sql": "-- init\n",
                "db/schema.sql": "-- schema\n",
            }
        )
        for rel, body in files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("add", *files)
        self.git("commit", "-q", "-m", "init")

        env = os.environ.copy()
        env.update(
            {
                "AGENT_DO_HOME": str(self.home),
                "AGENT_DO_AI": "1",
                # The CLI never starts an intake in this test; the test calls
                # the pipeline itself with a fake model.
                "AGENT_DO_MANNA_AI": "0",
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
            "OPENCODE_SESSION_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
            "AGENT_DO_SERVE_AI",
        ):
            env.pop(var, None)
        self.env = env
        self.ai_env = {**env, "AGENT_DO_MANNA_AI": "1"}
        self.manna("init")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True
        ).stdout

    def manna(self, *args: str) -> dict:
        proc = subprocess.run(
            [str(self.manna_bin), *args],
            cwd=self.repo,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        )
        # Commands without a --json flag answer in YAML.
        return (
            json.loads(proc.stdout) if "--json" in args else yaml.safe_load(proc.stdout)
        )

    def create(self, title: str, desc: str, *extra: str) -> str:
        return self.manna("create", title, desc, *extra, "--json")["issue"]["id"]

    def state(self) -> dict:
        return self.manna("state", "--json")

    def catalog_text(self) -> str:
        return (self.repo / steward.CATALOG_REL).read_text(encoding="utf-8")

    def catalog(self) -> dict:
        return json.loads(self.catalog_text())


def test_docs_first_scaffold_and_parallel_packages() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        board = Board(Path(tmp), files=DOCS_FIRST_FILES)
        targets = [
            "package.json",
            "pnpm-workspace.yaml",
            "turbo.json",
            "supabase/migrations/0001_init.sql",
            "packages/database/src/index.ts",
        ]
        scaffold = board.create(
            "Create workspace scaffold",
            "Create " + ", ".join(targets) + " per docs/architecture/program-plan.md.",
        )
        packages = {
            board.create(
                f"Create {name} package",
                f"Create packages/{name}/src/index.ts per docs/architecture/program-plan.md. "
                f"Package @acme/{name} supports EN/ES, PDF/CSV, 14d/28d, draft/submit/review with Next.js and Node.js.",
            ): f"packages/{name}/src/index.ts"
            for name in ("domain", "semantics", "auth", "rag")
        }
        for item in packages:
            board.manna("block", item, scaffold)
        issues = steward.load_board_issues(board.repo)
        catalog = steward.empty_catalog()
        ctx = steward.IntakeContext(
            board.repo,
            steward.RepoIndex.load(board.repo),
            [],
            {},
            [],
            {},
            "",
        )
        require(ctx.index.files == set(DOCS_FIRST_FILES), "fixture is not docs-first")
        for row in issues:
            # An empty answer must still retain explicit new targets. The same
            # catalog must result when the classifier names those targets.
            expected = targets if row["id"] == scaffold else [packages[row["id"]]]
            for answer in ({}, {"paths": expected}):
                entry = steward.build_entry(row, answer, ctx, model=None)
                require(
                    entry["footprint"]["paths"] == expected, f"wrong footprint: {entry}"
                )
                require(entry["readiness"] == "ready", "scaffold held as a spec")
            catalog["items"][row["id"]] = entry
        require(
            catalog["items"][scaffold]["footprint"]["shared_surfaces"]
            == ["supabase/migrations"],
            "untracked migration surface lost",
        )
        catalog["board"]["hash"] = steward.board_state_hash(issues)
        steward.catalog_path(board.repo).write_text(steward.canonical_json(catalog))
        state = board.state()
        require(state["steward"]["fresh"], "Rust rejected fresh v3 catalog")
        launchable = {
            row["id"]
            for wave in state["dispatch_plan"]["waves"]
            for row in wave["launchable_builders"]
        }
        require(scaffold in launchable, "scaffold has missing_or_invalid_footprint")
        require(not set(packages) & launchable, "package dependencies were ignored")
        board.manna("claim", scaffold)
        board.manna("done", scaffold)
        state = board.state()
        require(
            any(
                set(packages) == {row["id"] for row in wave["launchable_builders"]}
                for wave in state["dispatch_plan"]["waves"]
            ),
            f"shared citation serialized four sibling packages: {state['dispatch_plan']}",
        )


def test_v2_and_partial_upgrade_stay_dispatchable_then_force_warms_v3() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        board = Board(Path(tmp))
        ids = [
            board.create("Edit roster", "Edit app/Sources/Roster/RosterView.swift."),
            board.create("Edit host", "Edit src/hostlink/agent.py."),
        ]
        issues = steward.load_board_issues(board.repo)
        legacy = steward.empty_catalog()
        legacy["schema"] = steward.LEGACY_CATALOG_SCHEMA
        legacy["board"]["hash"] = steward.board_state_hash(
            issues,
            prefix="steward-board/2",
            item_prefix="steward-item/2",
        )
        paths = ["app/Sources/Roster/RosterView.swift", "src/hostlink/agent.py"]
        for row, path in zip(issues, paths):
            entry = steward.deterministic_entry(row)
            entry.update(
                work_kind="build",
                readiness="ready",
                content_hash=steward.item_content_hash(row, prefix="steward-item/2"),
            )
            entry["footprint"] = {"paths": [path], "shared_surfaces": []}
            legacy["items"][row["id"]] = entry
        steward.catalog_path(board.repo).write_text(steward.canonical_json(legacy))

        def check_readable() -> None:
            state = board.state()
            require(
                state["steward"]["error"] is None
                and state["steward"]["fresh"]
                and state["steward"]["needs_warm"],
                f"legacy board went blind: {state['steward']}",
            )
            require(
                all(row["steward"]["fresh"] for row in state["all"]), "v2 row stale"
            )
            placed = [
                row
                for wave in state["dispatch_plan"]["waves"]
                for row in wave["launchable_builders"]
            ]
            require(
                {row["id"] for row in placed} == set(ids), "legacy builders folded away"
            )
            loaded = steward.load_catalog(board.repo)
            require(
                steward.catalog_is_fresh(issues, loaded),
                "Python read freshness disagrees",
            )
            require(
                steward.catalog_needs_warm(issues, loaded),
                "v2 did not request migration",
            )

        check_readable()
        first = issues[0]
        upgraded = dict(legacy["items"][first["id"]])
        upgraded["content_hash"] = steward.item_content_hash(first)
        upgraded["footprint"] = {**upgraded["footprint"], "live_surfaces": []}
        require(
            steward._commit_entry(board.repo, first, upgraded),
            "partial upgrade refused",
        )
        require(
            board.catalog()["schema"] == steward.CATALOG_SCHEMA,
            "writer did not emit v3",
        )
        check_readable()

        import ai_router

        def answer(role, messages, **kwargs):
            if role == "steward_intake":
                payload = {
                    "work_kind": "live_run",
                    "readiness": "ready",
                    "intent": "engineering",
                    "paths": [],
                    "live_surfaces": ["Staging DB", "paid-llm-batch", "Staging DB"],
                }
            else:
                payload = {"circuits": [], "missing_blockers": [], "findings": []}
            return SimpleNamespace(
                provider="test", model="fixture", text=json.dumps(payload)
            )

        with mock.patch.dict(os.environ, board.ai_env, clear=True):
            with mock.patch.object(ai_router, "llm_call", side_effect=answer):
                receipt = steward.run(board.repo, force=True)
        require(
            receipt["fresh"] and not receipt["needs_warm"], f"force failed: {receipt}"
        )
        state = board.state()
        require(
            state["steward"]["fresh"] and not state["steward"]["needs_warm"],
            "Rust warming mismatch",
        )
        for row in state["all"]:
            require(
                row["steward"]["work_kind"] == "live_run"
                and row["steward"]["live_surfaces"] == ["staging_db", "paid_llm_batch"],
                f"live surfaces lost: {row}",
            )
        require(
            all(not w["launchable_builders"] for w in state["dispatch_plan"]["waves"]),
            "live run entered bulk builders",
        )
        for row in state["dispatch_plan"]["waves"][0]["folded_verify_and_specs"]:
            require(
                row["dispatch_reason"] == "live_surface_serial",
                "live discriminator missing",
            )
        # A legacy digest never exempts changed source text from invalidation.
        board.manna("update", ids[1], "--description", "Changed scope")
        changed = {row["id"]: row for row in board.state()["all"]}
        require(not changed[ids[1]]["steward"]["fresh"], "edited row stayed fresh")


def test_pipeline_end_to_end() -> None:
    with tempfile.TemporaryDirectory() as tmp_raw:
        board = Board(Path(tmp_raw))
        repo = board.repo

        id_sort = board.create(
            "[ROSTER] Add Lead view sorting in RosterView.swift",
            "Updates RosterView.swift section grouping and adds a LeadSort helper.",
        )
        id_sweep = board.create(
            "Add Sweep Done Workers sheet on top of Lead view",
            "Requires Lead view sorting to exist first.",
        )
        id_driver = board.create(
            "[ACCOUNTS][L0][DRIVER] Roll out accounts across lanes",
            "Sequences the accounts tickets lane by lane.",
        )
        id_design = board.create(
            "Rework HostLink admission",
            "Design first, do not build from this text. The admission model is undecided.",
        )
        id_check = board.create(
            "Field check: reboot the studio and confirm the roster",
            "A person reboots and looks.",
        )
        id_schema = board.create(
            "Add leads table to the schema",
            "Edits db/schema.sql and adds the migration.",
        )
        id_tests = board.create(
            "[TESTS] Repair the flaky roster suite",
            "Stabilize existing tests; no behavior change.",
        )
        id_track = board.create(
            "Roster program", "Umbrella for roster work.", "--type", "track"
        )
        id_dream = board.manna("dream", "Voice-driven roster")["issue"]["id"]
        all_ids = [
            id_sort,
            id_sweep,
            id_driver,
            id_design,
            id_check,
            id_schema,
            id_tests,
        ]

        # `issues.jsonl` must be byte-identical before and after the pipeline.
        issues_file = repo / ".manna" / "issues.jsonl"
        issues_before = issues_file.read_bytes()

        answers = {
            id_sort: {
                "rationale": "Sorting logic over the roster model.",
                "intent": "engineering",
                "display_title": "Add Lead view sorting",
                "summary": "The roster sorts and groups leads first.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Scope names the file and the change.",
                "priority": "p1",
                # A new source file, an ambiguous-free tracked file, one bogus path.
                "paths": ["app/Sources/Roster/LeadSort.swift", "nowhere/Ghost.swift"],
                "shared_surfaces": [],
                "circuit": "",
            },
            id_sweep: {
                "rationale": "Interaction design of the sweep sheet.",
                "intent": "product_ux",
                "display_title": "Add Sweep Done Workers sheet",
                "summary": "A sheet sweeps finished workers off the Lead view.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Buildable once sorting exists.",
                "priority": "p2",
                "paths": ["app/Sources/Roster"],
                "shared_surfaces": [],
                "circuit": "",
            },
            # The model misreads the driver as a plain build: the tag wins.
            id_driver: {
                "rationale": "Coordinates the accounts rollout.",
                "intent": "engineering",
                "display_title": "Roll out accounts across lanes",
                "summary": "Accounts tickets land lane by lane.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Sequence is stated.",
                "priority": "p1",
                "paths": [],
                "shared_surfaces": [],
                "circuit": "",
            },
            # The model calls a design-first ticket ready: its own text wins.
            id_design: {
                "rationale": "Admission model for the transport.",
                "intent": "architecture",
                "display_title": "Rework HostLink admission",
                "summary": "HostLink admission follows a decided model.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Looks buildable.",
                "priority": "p2",
                "paths": ["src/hostlink/agent.py"],
                "shared_surfaces": [],
                "circuit": "",
            },
            # The model routes a field check to an agent: the marker wins.
            id_check: {
                "rationale": "Reboot and confirm.",
                "intent": "engineering",
                "display_title": "Reboot the studio and confirm the roster",
                "summary": "A person confirms the roster after a reboot.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Clear action.",
                "priority": "p3",
                "paths": ["app/Sources/Roster/RosterView.swift"],
                "shared_surfaces": [PBXPROJ],
                "circuit": "",
            },
            id_schema: {
                "rationale": "Schema and migration for leads.",
                "intent": "engineering",
                "display_title": "Add leads table",
                "summary": "The schema carries a leads table.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Files named.",
                "priority": "p2",
                "paths": [],
                "shared_surfaces": [],
                "circuit": "",
            },
            # A track created on a strict board carries a sealed work order, so
            # the model reads it; its type keeps `work_kind: track` whatever
            # the answer says.
            id_track: {
                "rationale": "Shapes the roster program across its tickets.",
                "intent": "architecture",
                "display_title": "Roster program",
                "summary": "The roster program's tickets land in order.",
                "work_kind": "build",
                "readiness": "ready",
                "readiness_reason": "Track order is stated.",
                "priority": "p2",
                "paths": [],
                "shared_surfaces": [],
                "circuit": "",
            },
            id_tests: {
                "rationale": "Test-suite upkeep with no behavior change.",
                "intent": "verification",
                "display_title": "Repair the flaky roster suite",
                "summary": "The roster suite passes reliably.",
                "work_kind": "maintenance",
                "readiness": "ready",
                "readiness_reason": "Scope is upkeep.",
                "priority": "p3",
                "paths": [],
                "shared_surfaces": [],
                "circuit": "",
            },
        }
        board_answer = {
            "circuits": [
                {
                    "id": "roster-ux",
                    "label": "Roster & Lead UX",
                    "summary": "Session roster grouping and worker cleanup.",
                },
                {
                    "id": "Platform Core",
                    "label": "Platform Core",
                    "summary": "Transport, accounts, and schema.",
                },
            ],
            "items": [
                {"id": id_sort, "circuit": "roster-ux"},
                {"id": id_sweep, "circuit": "roster-ux"},
                {"id": id_tests, "circuit": "roster-ux"},
                {"id": id_design, "circuit": "platform-core"},
                {"id": id_schema, "circuit": "platform-core"},
                {"id": id_driver, "circuit": "no-such-circuit"},
                # id_check omitted: must be backfilled.
            ],
            "missing_blockers": [
                {
                    "id": id_sweep,
                    "blocked_by": id_sort,
                    "rationale": "Sweep sheet builds on the new Lead view section model.",
                },
                # Reverse edge would form a cycle; the validator must drop it.
                {
                    "id": id_sort,
                    "blocked_by": id_sweep,
                    "rationale": "Bogus reverse edge.",
                },
            ],
            "findings": [
                {
                    "kind": "stale_or_shipped",
                    "severity": "info",
                    "ids": [id_schema],
                    "summary": "Verify whether the leads table already landed.",
                },
                {
                    "kind": "duplicate",
                    "severity": "warn",
                    "ids": [id_sort, "mn-gone00"],
                    "summary": "Dropped at read time: only one live id.",
                },
            ],
        }
        calls: list[dict] = []
        call_lock = threading.Lock()
        on_intake: dict[str, object] = {}

        def fake_llm_call(role: str, messages: list[dict[str, str]], **kwargs):
            user = json.loads(messages[1]["content"])
            expected = "steward_intake" if "ticket" in user else "steward_board"
            require(
                role == expected and "effort" not in kwargs,
                f"configured reasoning role must govern: {role} {kwargs}",
            )
            if "ticket" in user:
                ticket = user["ticket"]
                with call_lock:
                    calls.append(
                        {
                            "kind": "intake",
                            "id": ticket["id"],
                            "user": user,
                            "system": messages[0]["content"],
                        }
                    )
                hook = on_intake.get(ticket["id"])
                if callable(hook):
                    hook()
                payload = answers[ticket["id"]]
            else:
                with call_lock:
                    calls.append({"kind": "board", "user": user})
                payload = board_answer
            return SimpleNamespace(
                provider="openrouter",
                model="openai/gpt-6.1-terra",
                text=json.dumps(payload),
            )

        def run(**kwargs) -> dict:
            with mock.patch.dict(os.environ, board.ai_env, clear=True):
                import ai_router

                with mock.patch.object(
                    ai_router, "llm_call", side_effect=fake_llm_call
                ):
                    return steward.run(repo, **kwargs)

        # --- AI off: nothing runs, nothing is written -----------------------
        with mock.patch.dict(os.environ, board.env, clear=True):
            off = steward.run(repo)
        require(
            off == {"ran": False, "skipped": "ai_disabled_or_unconfigured"}, f"{off}"
        )
        require(
            not (repo / steward.CATALOG_REL).exists(), "catalog written with AI off"
        )
        cold = board.state()["steward"]
        require(
            cold["present"] is False
            and cold["fresh"] is False
            and cold["stale_items"] == len(all_ids) + 1,
            f"cold board must report every cataloged row stale: {cold}",
        )

        # --- Scoped write-time intake (create / update / handoff seal) ------
        scoped = run(items=[id_sort])
        require(
            scoped["intake"]
            == {
                "targets": 1,
                "written": 1,
                "deterministic": 0,
                "superseded": 0,
                "errors": [],
                "model": "openrouter/openai/gpt-6.1-terra",
            },
            f"unexpected scoped receipt: {scoped}",
        )
        require(
            scoped["board"] == {"reviewed": False, "reason": "tickets_still_stale"},
            f"board pass must wait until every ticket is current: {scoped}",
        )
        require(
            [c["kind"] for c in calls] == ["intake"] and calls[0]["id"] == id_sort,
            f"scoped run must read exactly its ticket: {calls}",
        )
        require(
            list(board.catalog()["items"]) == [id_sort], "scoped run wrote other rows"
        )
        intake_call = calls[0]
        # The full handoff and the full file listing reach the model, untruncated.
        handoff_rel = board.manna("show", id_sort, "--json")["issue"]["prompt"]
        handoff_body = steward.read_handoff(repo, handoff_rel)
        require(
            intake_call["user"]["ticket"]["work_order"] == handoff_body
            and handoff_body,
            "intake did not receive the whole work order",
        )
        for tracked in (PBXPROJ, "db/migrations/001_init.sql", "src/hostlink/agent.py"):
            require(
                tracked in intake_call["system"], f"{tracked} missing from file listing"
            )
        require(
            "app/Sources/Roster/RosterView.swift"
            in intake_call["user"]["ticket"]["mentioned_paths"],
            f"mentioned paths not resolved: {intake_call['user']['ticket']}",
        )

        # --- Full run (`manna sync`): every stale ticket, then the board ----
        calls.clear()
        full = run()
        intake_ids = sorted(c["id"] for c in calls if c["kind"] == "intake")
        require(
            intake_ids == sorted((set(all_ids) - {id_sort}) | {id_track}),
            f"full run must read every stale ticket once and skip the current one: {intake_ids}",
        )
        require(
            full["intake"]["targets"] == len(all_ids) - 1 + 2
            and full["intake"]["written"] == len(all_ids) - 1 + 2
            and full["intake"]["deterministic"] == 1
            and full["intake"]["errors"] == [],
            f"unexpected full receipt: {full}",
        )
        require(
            full["board"]["reviewed"] is True
            and full["board"]["circuits"] == 2
            and full["board"]["missing_blockers"] == 1
            and full["board"]["items"] == len(all_ids)
            and full["fresh"] is True,
            f"unexpected board receipt: {full}",
        )
        board_calls = [c for c in calls if c["kind"] == "board"]
        require(
            len(board_calls) == 1, f"expected one whole-board pass: {len(board_calls)}"
        )
        records = {r["id"]: r for r in board_calls[0]["user"]["tickets"]}
        require(
            set(records) == set(all_ids),
            f"whole-board pass must see every active item and no track or dream: {set(records)}",
        )
        require(
            records[id_design]["readiness"] == "needs_spec"
            and records[id_driver]["work_kind"] == "serial_driver"
            and records[id_sort]["title"] == "Add Lead view sorting"
            and PBXPROJ in records[id_sort]["paths"]
            and "description" not in records[id_sort],
            f"board pass must read compact structured records: {records[id_sort]}",
        )

        require(
            issues_file.read_bytes() == issues_before, "pipeline changed issues.jsonl"
        )
        text = board.catalog_text()
        catalog = json.loads(text)
        require(
            steward.canonical_json(catalog) == text, "catalog file is not canonical"
        )
        require(
            catalog["schema"] == "steward-catalog/3", f"schema: {catalog['schema']}"
        )
        rows = catalog["items"]

        # work_kind, readiness, and the structural overrides.
        require(rows[id_sort]["work_kind"] == "build", f"{rows[id_sort]}")
        require(rows[id_tests]["work_kind"] == "maintenance", f"{rows[id_tests]}")
        require(
            rows[id_driver]["work_kind"] == "serial_driver",
            f"[DRIVER] tag must classify serial_driver: {rows[id_driver]}",
        )
        require(
            rows[id_design]["readiness"] == "needs_spec"
            and rows[id_design]["findings"][0]["kind"] == "park_as_dream"
            and "Design first" in rows[id_design]["findings"][0]["summary"],
            f"design-first ticket must be needs_spec with a park_as_dream finding: {rows[id_design]}",
        )
        require(
            all(
                rows[i]["readiness"] == "ready" and rows[i]["findings"] == []
                for i in all_ids
                if i != id_design
            ),
            "only the design-first ticket may be needs_spec",
        )
        require(
            rows[id_check]["work_kind"] == "check"
            and rows[id_check]["staffing"]["intent"] == "operator"
            and rows[id_check]["staffing"]["actor"] == "operator"
            and rows[id_check]["staffing"]["runtime"] is None
            and rows[id_check]["footprint"]
            == {"paths": [], "shared_surfaces": [], "live_surfaces": []},
            f"field check must be a human check with no footprint: {rows[id_check]}",
        )
        require(
            rows[id_track]["work_kind"] == "track"
            and rows[id_track]["staffing"]["intent"] == "architecture"
            and rows[id_track]["readiness"] == "ready",
            f"a dispatchable track keeps work_kind track and gets staffing: {rows[id_track]}",
        )
        require(
            rows[id_dream]["work_kind"] == "dream"
            and rows[id_dream]["readiness"] == "needs_spec"
            and rows[id_dream]["display_title"] == "Voice-driven roster"
            and rows[id_dream]["staffing"] is None
            and rows[id_dream]["model"] is None,
            f"dream row must be deterministic: {rows[id_dream]}",
        )

        # Footprints and shared surfaces.
        require(
            rows[id_sort]["footprint"]
            == {
                "paths": [
                    "app/Sources/Roster/RosterView.swift",
                    "app/Sources/Roster/LeadSort.swift",
                ],
                "shared_surfaces": [PBXPROJ],
                "live_surfaces": [],
            },
            f"new source file must add the project index: {rows[id_sort]['footprint']}",
        )
        require(
            rows[id_schema]["footprint"]
            == {
                "paths": ["db/schema.sql"],
                "shared_surfaces": ["db/migrations"],
                "live_surfaces": [],
            },
            f"schema edit must add the migrations directory: {rows[id_schema]['footprint']}",
        )
        require(
            rows[id_sweep]["footprint"]
            == {
                "paths": ["app/Sources/Roster"],
                "shared_surfaces": [],
                "live_surfaces": [],
            },
            f"{rows[id_sweep]['footprint']}",
        )

        # Display titles, staffing, circuits.
        require(
            rows[id_sort]["display_title"] == "Add Lead view sorting", "display_title"
        )
        require(
            rows[id_sort]["staffing"]
            == {
                "intent": "engineering",
                "actor": "builder",
                "runtime": "codex",
                "tier": "flagship",
                "level": "high",
                "rationale": "Sorting logic over the roster model.",
            },
            f"unified staffing: {rows[id_sort]['staffing']}",
        )
        require(
            rows[id_sort]["circuit"] == "roster-ux"
            and rows[id_design]["circuit"] == "platform-core"
            and rows[id_driver]["circuit"] == "roster-ux"  # unknown circuit -> default
            and rows[id_check]["circuit"] == "roster-ux"  # omitted -> backfilled
            and rows[id_track]["circuit"] == "",
            f"circuit assignment: { {k: v['circuit'] for k, v in rows.items()} }",
        )
        require(
            [c["id"] for c in catalog["board"]["circuits"]]
            == ["roster-ux", "platform-core"],
            f"circuit ids must be slugs: {catalog['board']['circuits']}",
        )
        for row_id, row in rows.items():
            current = next(
                r for r in steward.load_board_issues(repo) if r["id"] == row_id
            )
            require(
                row["content_hash"] == steward.item_content_hash(current),
                f"{row_id}: stored content_hash does not match its ticket",
            )

        # --- Git visibility --------------------------------------------------
        ignored = subprocess.run(
            ["git", "check-ignore", "--no-index", "-q", steward.CATALOG_REL], cwd=repo
        ).returncode
        require(ignored == 1, "steward.json must be visible to Git")
        board.git("add", ".manna", ".handoff")
        board.git("commit", "-q", "-m", "board")
        require(
            steward.CATALOG_REL in board.git("ls-files", ".manna"),
            "steward.json did not enter the Git index",
        )

        # --- Rust reader parity ---------------------------------------------
        state = board.state()
        top = state["steward"]
        require(
            top["present"] is True
            and top["fresh"] is True
            and top["stale_items"] == 0
            and top["schema"] == "steward-catalog/3"
            and top["error"] is None,
            f"Rust did not recognize the catalog as fresh (hash parity): {top}",
        )
        require(
            [(c["id"], c["open"]) for c in top["circuits"]]
            == [("roster-ux", 5), ("platform-core", 2)],
            f"unexpected resolved circuits: {top['circuits']}",
        )
        require(
            len(top["missing_blockers"]) == 1
            and top["missing_blockers"][0]["id"] == id_sweep
            and top["missing_blockers"][0]["blocked_by"] == id_sort,
            f"unexpected missing_blockers: {top['missing_blockers']}",
        )
        kinds = sorted((f["kind"], tuple(f["ids"])) for f in top["findings"])
        require(
            kinds
            == [("park_as_dream", (id_design,)), ("stale_or_shipped", (id_schema,))],
            f"findings must merge board and per-ticket findings and drop dead ones: {kinds}",
        )
        by_id = {row["id"]: row for row in state["all"]}
        sort_row = by_id[id_sort]["steward"]
        require(
            sort_row["work_kind"] == "build"
            and sort_row["readiness"] == "ready"
            and sort_row["priority"] == "p1"
            and sort_row["fresh"] is True
            and sort_row["circuit_label"] == "Roster & Lead UX"
            and sort_row["display_title"] == "Add Lead view sorting"
            and sort_row["footprint"] == rows[id_sort]["footprint"]
            and sort_row["touch_paths"]
            == rows[id_sort]["footprint"]["paths"] + [PBXPROJ],
            f"per-row steward facts: {sort_row}",
        )
        require(
            by_id[id_design]["steward"]["readiness"] == "needs_spec"
            and by_id[id_driver]["steward"]["work_kind"] == "serial_driver"
            and by_id[id_dream]["steward"]["work_kind"] == "dream",
            "Rust rows lost readiness or work_kind",
        )
        require(
            '"actor"' not in json.dumps(state["steward"])
            and "staffing" not in sort_row,
            "steward state must not carry staffing or actor",
        )
        expected_staffing = {
            id_sort: ("engineering", "codex", "gpt-6-astra", "high"),
            id_sweep: ("product_ux", "claude", "claude-opus-5-5", "high"),
            id_design: ("architecture", "claude", "claude-fable-5-2", "high"),
            id_tests: ("verification", "codex", "gpt-6-astra", "high"),
            id_check: ("operator", None, None, None),
        }
        for issue_id, (intent, runtime, model, level) in expected_staffing.items():
            resolved = by_id[issue_id]["dispatch_resolved"]
            require(
                (
                    resolved["intent"],
                    resolved["runtime"],
                    resolved["model"],
                    resolved["level"],
                )
                == (intent, runtime, model, level)
                and resolved["intent_source"] == "inferred",
                f"{issue_id}: Rust did not resolve catalog staffing: {resolved}",
            )
        require(
            by_id[id_sort]["dispatch_resolved"]["rationale"]
            == "Sorting logic over the roster model.",
            "staffing rationale did not round-trip into Rust state",
        )

        # --- Warm: nothing to read, nothing rewritten -----------------------
        calls.clear()
        warm = run()
        require(
            calls == []
            and warm["intake"]["targets"] == 0
            and warm["board"] == {"reviewed": False, "reason": "warm"}
            and warm["fresh"],
            f"warm run must make no model call: {warm} {calls}",
        )
        require(board.catalog_text() == text, "warm run rewrote the catalog")
        require(steward.is_board_warm(repo), "is_board_warm disagrees")

        # --- Claims, blockers, and closes do not invalidate anything --------
        board.manna("block", id_sweep, id_sort)
        after_block = board.state()["steward"]
        require(
            after_block["missing_blockers"] == [] and after_block["fresh"] is True,
            f"applied blocker must vanish at once and keep the catalog fresh: {after_block}",
        )
        board.manna("claim", id_tests)
        require(
            board.state()["steward"]["fresh"] is True, "a claim made the catalog stale"
        )

        # --- Content-hash invalidation: one edited ticket, one read ---------
        board.manna(
            "update",
            id_sweep,
            "--description",
            "Requires Lead view sorting. Adds a new SweepSheet source file.",
        )
        stale_state = board.state()
        require(
            stale_state["steward"]["fresh"] is False
            and stale_state["steward"]["stale_items"] == 1,
            f"edited ticket must make exactly one row stale: {stale_state['steward']}",
        )
        stale_by_id = {row["id"]: row for row in stale_state["all"]}
        require(
            stale_by_id[id_sweep]["steward"]["fresh"] is False
            and stale_by_id[id_sort]["steward"]["fresh"] is True,
            "per-row freshness must follow the edited ticket only",
        )
        # A stale staffing recommendation is never used: cue scoring answers.
        require(
            stale_by_id[id_sweep]["dispatch_resolved"].get("rationale") is None,
            f"stale catalog staffing leaked: {stale_by_id[id_sweep]['dispatch_resolved']}",
        )
        answers[id_sweep] = {
            **answers[id_sweep],
            "paths": ["app/Sources/Roster/SweepSheet.swift"],
        }
        untouched_before = {i: rows[i]["updated_at"] for i in all_ids if i != id_sweep}
        calls.clear()
        reread = run(items=[id_sweep])
        require(
            [c.get("id") for c in calls if c["kind"] == "intake"] == [id_sweep],
            f"only the edited ticket may be read again: {calls}",
        )
        require(
            reread["intake"]["written"] == 1
            and reread["board"]["reviewed"] is True
            and reread["fresh"] is True,
            f"an intake that leaves every ticket current runs the board pass: {reread}",
        )
        rows = board.catalog()["items"]
        require(
            rows[id_sweep]["footprint"]
            == {
                "paths": ["app/Sources/Roster/SweepSheet.swift"],
                "shared_surfaces": [PBXPROJ],
                "live_surfaces": [],
            },
            f"re-read ticket footprint: {rows[id_sweep]['footprint']}",
        )
        require(
            all(
                rows[i]["updated_at"] == stamp for i, stamp in untouched_before.items()
            ),
            "unchanged tickets were rewritten",
        )
        require(
            board.state()["steward"]["fresh"] is True, "Rust disagrees after re-read"
        )

        # --- Superseded: the ticket changes while the model is thinking -----
        board.manna("update", id_schema, "--description", "Edits db/schema.sql only.")

        def edit_mid_flight() -> None:
            board.manna(
                "update",
                id_schema,
                "--description",
                "Edits db/schema.sql; a later rewrite of this ticket.",
            )

        on_intake[id_schema] = edit_mid_flight
        calls.clear()
        raced = run(items=[id_schema])
        on_intake.clear()
        require(
            raced["intake"]["superseded"] == 1 and raced["intake"]["written"] == 0,
            f"an answer about replaced text must be dropped: {raced}",
        )
        current = next(
            r for r in steward.load_board_issues(repo) if r["id"] == id_schema
        )
        require(
            board.catalog()["items"][id_schema]["content_hash"]
            != steward.item_content_hash(current),
            "superseded answer landed under the new text's hash",
        )
        settled = run()
        require(
            settled["fresh"] is True, f"follow-up run must settle the board: {settled}"
        )

        # --- The board lock is the one manna-core takes ----------------------
        # While the writer is inside its read-modify-write, a second handle
        # on `.manna/board.lock` cannot take the lock: the catalog is written
        # under the same flock every issue mutation in manna-core holds.
        held_during_write: list[bool] = []

        def probe(_catalog: dict, _issues: list) -> None:
            fd = os.open(repo / ".manna" / "board.lock", os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held_during_write.append(True)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                held_during_write.append(False)
            finally:
                os.close(fd)

        steward.update_catalog(repo, probe)
        require(
            held_during_write == [True],
            "catalog writer must hold .manna/board.lock while it writes",
        )
        fd = os.open(repo / ".manna" / "board.lock", os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released after the write
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

        # --- Closed and deleted tickets leave the catalog ---------------------
        board.manna("done", id_tests)
        calls.clear()
        pruned = run()
        require(
            id_tests not in board.catalog()["items"],
            f"a done ticket must be pruned from the catalog: {pruned}",
        )
        require(
            [c["kind"] for c in calls] == [] and pruned["fresh"] is True,
            f"closing a ticket must not cost a model call: {calls} {pruned}",
        )

        # --- `manna sync` receipt (Rust gate) ---------------------------------
        sync = board.manna("sync")
        require(
            sync["steward"]
            == {
                "ran": False,
                "warm": True,
                "catalog": ".manna/steward.json",
                "gitignore_updated": False,
            },
            f"warm sync receipt: {sync.get('steward')}",
        )
        board.manna(
            "update", id_driver, "--description", "Sequences accounts, lane by lane."
        )
        sync = board.manna("sync")
        require(
            sync["steward"]["ran"] is False
            and sync["steward"]["skipped"] == "ai_disabled_or_unconfigured"
            and sync["steward"]["stale_items"] == 1,
            f"sync with AI off must say so and count the stale row: {sync['steward']}",
        )


def test_sync_allowlists_catalog_on_an_ignoring_board() -> None:
    """A board whose `.gitignore` predates the catalog ignores it under
    `.manna/*`. `manna sync` writes the allowlist rule."""
    with tempfile.TemporaryDirectory() as tmp_raw:
        board = Board(Path(tmp_raw))
        gitignore = board.repo / ".gitignore"
        gitignore.write_text(
            "# agent-do workflow: .manna and .handoff are durable state\n"
            "!.manna/\n.manna/*\n!.manna/issues.jsonl\n!.manna/sessions.jsonl\n"
            "!.manna/board.yaml\n!.manna/workflow.yaml\n!.manna/handoff-order.yaml\n"
            "!.manna/federation.yaml\n!.manna/drift.yaml\n!.manna/coordinators.json\n"
            "!.manna/managed.json\n!.manna/lifecycle.jsonl\n.manna/board.lock\n"
            ".manna/transactions/\n!.handoff/\n!.handoff/**\n"
        )

        def ignored() -> bool:
            return (
                subprocess.run(
                    ["git", "check-ignore", "--no-index", "-q", steward.CATALOG_REL],
                    cwd=board.repo,
                ).returncode
                == 0
            )

        require(ignored(), "fixture board must start out ignoring the catalog")
        board.create("Add a thing", "Does a thing.")
        sync = board.manna("sync")
        require(
            sync["steward"].get("gitignore_updated") is True,
            f"sync must report the allowlist write: {sync['steward']}",
        )
        require(
            "!.manna/steward.json" in gitignore.read_text().splitlines()
            and not ignored(),
            "sync did not allowlist .manna/steward.json",
        )
        again = board.manna("sync")
        require(
            again["steward"].get("gitignore_updated") is False,
            "allowlist not idempotent",
        )

    # A freshly scaffolded ignore block carries the rule from the start.
    with tempfile.TemporaryDirectory() as tmp_raw:
        root = Path(tmp_raw)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        (root / ".gitignore").write_text(".manna/\n")
        manna_bin = ROOT / "tools" / "agent-manna" / "agent-manna"
        base = os.environ.copy()
        base.update(
            {
                "AGENT_DO_HOME": str(root / "home"),
                "AGENT_DO_MANNA_AI": "0",
                "MANNA_SESSION_ID": "ses_steward_scaffold",
                "MANNA_SESSION_TOKEN": "steward-scaffold-token-0123456789abcdef0123456789",
            }
        )
        for var in (
            "CODEX_THREAD_ID",
            "CLAUDE_THREAD_ID",
            "CLAUDE_SESSION_ID",
            "CLAUDE_AGENT_ID",
            "CLAUDE_CODE_SESSION_ID",
            "OPENCODE_SESSION_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
        ):
            base.pop(var, None)
        subprocess.run(
            [str(manna_bin), "init"],
            cwd=root,
            env=base,
            check=True,
            capture_output=True,
            text=True,
        )
        require(
            "!.manna/steward.json" in (root / ".gitignore").read_text().splitlines(),
            "scaffolded .gitignore block is missing the steward allowlist rule",
        )


def test_ripple_surfaces_stay_in_the_named_feature_slice() -> None:
    files = [
        "packages/domain/src/index.ts",
        "packages/domain/src/existing.ts",
        "packages/other/src/index.ts",
        "packages/core/src/lib.rs",
        "packages/core/src/orders/mod.rs",
        "packages/core/src/orders/existing.rs",
        "apps/web/src/workspaces.ts",
        "apps/web/src/routes.ts",
        "apps/web/src/nav.ts",
        "apps/web/src/orders/page.tsx",
        "apps/admin/src/workspaces.ts",
    ]
    index = steward.RepoIndex.from_files(files)
    require(
        steward.infer_shared_surfaces(
            ["packages/domain/src/orders.ts"], index, "Add a new exported domain module"
        )
        == ["packages/domain/src/index.ts"],
        "new export must reserve its own barrel",
    )
    require(
        steward.infer_shared_surfaces(
            ["packages/core/src/orders/new.rs"],
            index,
            "Add a new exported domain module",
        )
        == ["packages/core/src/lib.rs", "packages/core/src/orders/mod.rs"],
        "Rust module must reserve the containing module indexes",
    )
    require(
        set(
            steward.infer_shared_surfaces(
                ["apps/web/src/orders/page.tsx"],
                index,
                "Register the top-level orders workspace",
            )
        )
        == {
            "apps/web/src/workspaces.ts",
            "apps/web/src/routes.ts",
            "apps/web/src/nav.ts",
        },
        "workspace registration must reserve only this app's registries",
    )
    for path, text in (
        ("packages/domain/src/existing.ts", "Fix the exported domain module"),
        ("packages/domain/src/internal.ts", "Add a private helper"),
        ("apps/web/src/orders/page.tsx", "Fix a label in the existing workspace"),
    ):
        require(
            steward.infer_shared_surfaces([path], index, text) == [],
            "ordinary edits must not contend on unrelated registries",
        )


def test_project_reality_context_extracts_full_read_only_evidence() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        (root / ".manna").mkdir()
        (root / ".zpc/memory").mkdir(parents=True)
        (root / "AGENTS.md").write_text(
            "\n".join("Architecture " + "x" * 90 for _ in range(100))
        )
        (root / "CLAUDE.md").write_text("fallback architecture")
        for name in ("README.md", "ARCHITECTURE.md", "DESIGN.md"):
            (root / name).write_text((name + " full vision\n") * 150)
        order = [f"mn-{i:06d}" for i in range(35)]
        (root / ".manna/handoff-order.yaml").write_text(
            yaml.safe_dump({"version": 1, "items": order})
        )
        decisions = [
            {
                "id": f"dec-{i:06d}",
                "date": f"2026-11-{i + 1:02d}",
                "decision": "Architecture",
                "chosen": "x" * 900,
            }
            for i in range(25)
        ]
        decisions += [
            {"retracts": "dec-000024", "takeaway": "withdrawn"},
            {"id": "inactive", "active": False},
            {"id": "superseded", "status": "superseded"},
        ]
        positions = [
            {
                "id": "pos-active",
                "ts": "2026-11-30T00:00:00Z",
                "verdict": "keep",
                "falsifier": "proof",
            },
            {"id": "pos-withdrawn", "verdict": "withdrawn"},
        ]
        for name, rows in (("decisions", decisions), ("positions", positions)):
            (root / f".zpc/memory/{name}.jsonl").write_text(
                "\n".join(json.dumps(row) for row in rows) + "\nnot json\n[]\n"
            )
        for args in (
            ("init", "-q"),
            ("add", "AGENTS.md"),
            (
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-qm",
                "Shipped prefix rule",
            ),
        ):
            subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)
        closed = [
            {
                "id": f"closed-{i:02d}",
                "title": "Shipped",
                "status": "done",
                "type": "track" if i % 2 else "item",
                "updated_at": f"2026-11-{i + 1:02d}T00:00:00Z",
            }
            for i in range(25)
        ]
        row = {
            "id": order[32],
            "title": "Prefix fix",
            "created_at": "2026-11-29T00:00:00Z",
            "updated_at": "2026-11-30T01:00:00+01:00",
            "live_surfaces": ["staging_db"],
        }
        active = [
            {
                "id": f"active-{i}",
                "type": "track" if i % 2 else "item",
                "status": ("open", "blocked", "in_progress")[i % 3],
                "description": "scope" * 200,
            }
            for i in range(40)
        ]
        issues = closed + [row] + active
        before_hashes = (
            steward.board_state_hash(issues),
            steward.item_content_hash(row),
        )
        sources = {
            p: p.read_bytes()
            for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        reality = steward.ProjectRealityContext.build(
            root, issues, now="2026-12-01T00:00:00Z"
        )
        header = reality.header
        require(
            header["active_board"] == active,
            "every active item and track, with full fields",
        )
        docs = header["repo_docs"]
        require(
            len(docs) == 5
            and all(text == (root / name).read_text() for name, text in docs.items())
            and len(docs["AGENTS.md"]) > 3000
            and len(docs["AGENTS.md"].splitlines()) > 80,
            "all vision docs must survive without line or character cuts",
        )
        require(
            header["handoff_order"]["total"] == 35
            and len(header["handoff_order"]["slots"]) == 35,
            "complete Lead priority order",
        )
        record = steward.compact_record(row, None, {}, reality)
        require(
            record["handoff_slot"] == 33
            and record["created_at"] == row["created_at"]
            and record["updated_at"] == row["updated_at"]
            and record["created_age_seconds"] == 172800
            and record["updated_age_seconds"] == 86400
            and record["live_surfaces"] == ["staging_db"],
            "complete per-ticket temporal signals",
        )
        require(
            "Shipped prefix rule" in header["recent_commits"][0],
            "actual recent git history",
        )
        require(
            header["recent_closed"]["total"] == 25
            and len(header["recent_closed"]["items"]) == 20
            and header["recent_closed"]["items"][0]["id"] == "closed-24",
            "recent closures sorted and bounded",
        )
        memory = header["project_memory"]
        require(
            memory["decisions"]["active_total"] == 24
            and len(memory["decisions"]["items"]) == 24
            and memory["decisions"]["items"][0]["id"] == "dec-000023"
            and memory["decisions"]["items"][0]["chosen"] == "x" * 900,
            "all active decisions and full fields",
        )
        require(
            [r["id"] for r in memory["positions"]["items"]] == ["pos-active"],
            "withdrawn positions excluded",
        )
        require(
            before_hashes
            == (steward.board_state_hash(issues), steward.item_content_hash(row)),
            "context must not change hash contracts",
        )
        require(
            all(p.read_bytes() == body for p, body in sources.items()),
            "context must not mutate sources",
        )
        require(
            reality
            == steward.ProjectRealityContext.build(root, issues, now=header["as_of"]),
            "fixed snapshot is deterministic",
        )


def test_project_reality_context_degrades_without_optional_sources() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        reality = steward.ProjectRealityContext.build(
            root, [], now="2026-12-01T00:00:00Z"
        )
        require(
            reality.handoff_slots == {}
            and reality.header["repo_docs"] == {}
            and reality.header["recent_commits"] == []
            and list(root.iterdir()) == [],
            "bare directory must stay empty and degrade cleanly",
        )
        signals = reality.ticket_signals({"id": "unknown", "created_at": "bad"})
        require(
            signals["handoff_slot"] is None
            and signals["created_age_seconds"] is None
            and signals["updated_at"] is None,
            "missing/invalid temporal data remains unknown",
        )
        (root / "CLAUDE.md").write_text("Architecture fallback")
        (root / ".manna").mkdir()
        (root / ".manna/handoff-order.yaml").write_text("items: [broken")
        (root / ".zpc").mkdir()
        (root / ".zpc/positions.jsonl").write_text('{"id":"direct","verdict":"keep"}\n')
        with mock.patch.object(
            steward.subprocess, "run", side_effect=FileNotFoundError
        ):
            fallback = steward.ProjectRealityContext.build(root, [])
        require(
            fallback.header["repo_docs"] == {"CLAUDE.md": "Architecture fallback"}
            and fallback.handoff_slots == {}
            and fallback.header["recent_commits"] == []
            and fallback.header["project_memory"]["positions"]["items"][0]["id"]
            == "direct",
            "malformed optional files and absent git must not prevent remaining context",
        )


def test_project_reality_reaches_intake_and_board_payloads() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        row = {
            "id": "mn-000001",
            "title": "Prefix fix",
            "description": "Measure VAX/VAC rows first, then implement prefix rule",
            "created_at": "2026-11-29T00:00:00Z",
            "updated_at": "2026-11-30T00:00:00Z",
        }
        catalog = steward.empty_catalog()
        catalog["items"][row["id"]] = {
            "content_hash": steward.item_content_hash(row),
            "footprint": {"live_surfaces": ["staging_db"]},
        }
        ctx = steward.IntakeContext.build(root, [row], catalog)
        calls = []

        def llm(role, messages, **kwargs):
            require(
                kwargs.get("timeout_seconds") == 180.0,
                "both architect calls use the explicit review deadline",
            )
            calls.append((role, json.loads(messages[1]["content"])))
            return SimpleNamespace(
                text=json.dumps({"work_kind": "build", "readiness": "ready"}),
                provider="test",
                model="test",
            )

        with (
            mock.patch("ai_router.llm_call", side_effect=llm),
            mock.patch("ai_router.ai_max_tokens", return_value=1000),
        ):
            entry = steward.intake_item(row, ctx)
            steward.review_board(root, [row], catalog, ctx.reality)
        require(
            entry["readiness"] == "ready"
            and entry["work_kind"] == "build"
            and entry["findings"] == [],
            "empirical precheck must not force needs_spec",
        )
        for role, payload in calls:
            require(
                payload["project_reality"] == ctx.reality.header,
                "both calls need the Project Reality Header",
            )
            ticket = (
                payload["ticket"] if role == "steward_intake" else payload["tickets"][0]
            )
            require(
                ticket["created_at"] == row["created_at"]
                and ticket["updated_at"] == row["updated_at"]
                and ticket["handoff_slot"] is None
                and ticket["live_surfaces"] == ["staging_db"],
                "timestamps, slot and fresh live surfaces must reach both prompts",
            )


def test_prerequisite_hold_bracketed_field_checks_and_feature_prefixes() -> None:
    require(
        steward.is_structural_operator("[P2][WAR PLAN] field check: verify Wave Runner")
        and steward.is_structural_operator("Field check: confirm roster"),
        "bracket-prefixed field checks must be recognized as structural operator checks",
    )
    require(
        steward.preserve_feature_prefix(
            "Holy Ghost: native right-panel conversation, project contexts and Holy of Holies",
            "Native Ghost conversations and project contexts",
        )
        == "Holy Ghost: Native Ghost conversations and project contexts",
        "feature prefix dropped by LLM must be restored",
    )
    require(
        steward.preserve_feature_prefix(
            "Fresh Lead: deliver Rounds 2-3 through native channels",
            "Deliver Fresh Lead follow-ups through native channels",
        )
        == "Deliver Fresh Lead follow-ups through native channels",
        "feature prefix already present in display_title must not stutter",
    )
    require(
        steward.preserve_feature_prefix(
            "Field check: reboot the studio",
            "Reboot the studio",
        )
        == "Reboot the studio",
        "generic Field check prefix must not be forced onto display_title",
    )

    with tempfile.TemporaryDirectory() as tmp_raw:
        board = Board(Path(tmp_raw))
        repo = board.repo
        id_ghost = board.create(
            "Holy Ghost: direct lead controls and canonical report presentation",
            "Users can appoint or transfer leads without opening Ghost.",
        )
        id_tagged_check = board.create(
            "[P2][WAR PLAN] field check: verify Wave Runner campaign in installed app",
            "Operator runs installed app and verifies human gate pause.",
        )
        (repo / ".manna" / "federation.yaml").write_text(
            "version: 1\n"
            "board_id: mb-11111111111111111111111111111111\n"
            "relations:\n"
            f"- from: {id_ghost}\n"
            "  kind: depends_on\n"
            "  to: manna://mb-22222222222222222222222222222222/mn-8af047\n"
            "  hint: Accepted lead foundation\n",
            encoding="utf-8",
        )
        issues = steward.load_board_issues(repo)
        catalog = steward.empty_catalog()
        ctx = steward.IntakeContext.build(repo, issues, catalog)
        require(
            ctx.federation_relations_by_id.get(id_ghost)
            == [
                {
                    "kind": "depends_on",
                    "to": "manna://mb-22222222222222222222222222222222/mn-8af047",
                    "hint": "Accepted lead foundation",
                }
            ],
            f"federation relations did not load: {ctx.federation_relations_by_id}",
        )
        row_ghost = next(r for r in issues if r["id"] == id_ghost)
        row_tagged = next(r for r in issues if r["id"] == id_tagged_check)

        prereq_answer = {
            "rationale": "Implement canonical lead controls on Board and roster.",
            "intent": "engineering",
            "display_title": "Add direct lead controls and team responsibility views",
            "summary": "Users can appoint or transfer leads without opening Ghost.",
            "work_kind": "build",
            "readiness": "needs_spec",
            "readiness_reason": 'The order requires independent acceptance of two cross-board interfaces before dependent implementation and says an "open, unaccepted prerequisite stops dependent work".',
            "priority": "p2",
            "paths": ["app/Sources/Roster/RosterView.swift"],
            "shared_surfaces": [],
            "live_surfaces": [],
            "circuit": "",
        }
        built_ghost = steward.build_entry(row_ghost, prereq_answer, ctx, model="p/m")
        require(
            built_ghost["readiness"] == "ready"
            and built_ghost["findings"] == []
            and built_ghost["display_title"]
            == "Holy Ghost: Add direct lead controls and team responsibility views",
            f"paired ticket held only over prerequisite acceptance must normalize to ready: {built_ghost}",
        )

        wrong_verify_answer = {
            "rationale": "Verify installed Wave Runner.",
            "intent": "verification",
            "display_title": "Verify Wave Runner campaign in installed app",
            "summary": "Installed Wave Runner verified.",
            "work_kind": "verify",
            "readiness": "ready",
            "readiness_reason": "Clear check.",
            "priority": "p2",
            "paths": ["app/Sources/Roster/RosterView.swift"],
            "shared_surfaces": [],
            "live_surfaces": [],
            "circuit": "",
        }
        built_tagged = steward.build_entry(
            row_tagged, wrong_verify_answer, ctx, model="p/m"
        )
        require(
            built_tagged["work_kind"] == "check"
            and built_tagged["staffing"]["intent"] == "operator"
            and built_tagged["footprint"]["paths"] == [],
            f"bracketed field check must override verify to operator check: {built_tagged}",
        )

        # Verify Rust read-time normalization + stale_rows drift detection on pre-existing drifted catalog entries.
        drifted_catalog = steward.empty_catalog()
        drifted_catalog["board"]["hash"] = steward.board_state_hash(issues)
        drifted_catalog["board"]["findings"] = [
            {
                "kind": "park_as_dream",
                "severity": "warn",
                "ids": [id_ghost],
                "summary": "Blocked on cross-board prerequisite acceptance.",
            }
        ]
        drifted_catalog["items"][id_ghost] = {
            **built_ghost,
            "readiness": "needs_spec",
            "display_title": "Add direct lead controls and team responsibility views",
            "findings": [
                {
                    "kind": "park_as_dream",
                    "severity": "warn",
                    "summary": "Requires independent acceptance of cross-board counterpart first.",
                }
            ],
        }
        drifted_catalog["items"][id_tagged_check] = {
            **built_tagged,
            "work_kind": "verify",
            "staffing": {
                "intent": "verification",
                "actor": "reviewer",
                "runtime": "codex",
                "tier": "flagship",
                "level": "high",
                "rationale": "Verify installed Wave Runner.",
            },
        }
        (repo / steward.CATALOG_REL).write_text(
            steward.canonical_json(drifted_catalog), encoding="utf-8"
        )
        drifted_ids = {r["id"] for r in steward.stale_rows(issues, drifted_catalog)}
        require(
            drifted_ids == {id_ghost, id_tagged_check},
            f"stale_rows must detect contract drift for targeted repair: {drifted_ids}",
        )
        state = board.state()
        by_id = {r["id"]: r for r in state["all"]}
        require(
            by_id[id_ghost]["steward"]["readiness"] == "ready"
            and by_id[id_ghost]["steward"]["display_title"]
            == "Holy Ghost: Add direct lead controls and team responsibility views"
            and state["steward"]["findings"] == [],
            f"Rust StewardSnapshot must normalize prerequisite-only hold and drop stale park_as_dream finding: {state['steward']}",
        )
        require(
            by_id[id_tagged_check]["steward"]["work_kind"] == "check"
            and by_id[id_tagged_check]["dispatch_resolved"]["intent"] == "operator"
            and by_id[id_tagged_check]["dispatch_resolved"]["runtime"] is None,
            f"Rust StewardSnapshot and StaffingPolicy must normalize bracketed field check: {by_id[id_tagged_check]}",
        )


def test_architect_source_family_upgrade_and_codebase_drift() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        board = Board(
            Path(tmp),
            files={
                "src/owner.py": "def owner():\n    return 1\n",
                "src/caller.py": "from owner import owner\nowner()\n",
                "src/blob.py": "\0binary",
                "Cargo.lock": "ignored lock",
            },
        )
        item = board.create(
            "Repair owner",
            "Edit src/owner.py and inspect `owner()` plus src/blob.py and Cargo.lock.",
        )
        row = next(r for r in steward.load_board_issues(board.repo) if r["id"] == item)
        path = board.repo / row["prompt"]
        original = path.read_bytes()
        old_digest = row["handoff_digest"]
        recursion_probe = board.home / "unexpected-child"
        python_probe = board.home / "python-probe"
        python_probe.write_text(f"#!/bin/sh\nprintf child > '{recursion_probe}'\n")
        python_probe.chmod(0o755)
        board.ai_env["AGENT_DO_PYTHON"] = str(python_probe)
        (board.repo / "src/owner.py").write_text(
            "def owner():\n    return 2\n" + "# full source\n" * 400
        )
        board.git("add", "src/owner.py")
        board.git("commit", "-qm", "Change the owner since drafting")
        revision = steward.read_handoff(board.repo, row["prompt"]).replace(
            "## Work order\n",
            "## Work order\n\nRepair the authoritative owner and all callers. Test a clean environment and counterfactual failure.\n",
        )
        calls = []

        def answer(role, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            if role == "steward_intake":
                calls.append((payload, kwargs))
                value = {
                    "work_kind": "build",
                    "readiness": "ready",
                    "paths": ["src/owner.py"],
                    "handoff_verdict": "upgrade_handoff",
                    "upgrade_rationale": "Fix the owner",
                    "upgraded_handoff_body": revision,
                }
            else:
                value = {"circuits": [], "missing_blockers": [], "findings": []}
            return SimpleNamespace(
                provider="openrouter",
                model="openai/gpt-6.2-sol",
                text=json.dumps(value),
            )

        def run(**kwargs):
            with (
                mock.patch.dict(os.environ, board.ai_env, clear=True),
                mock.patch("ai_router.llm_call", side_effect=answer),
            ):
                return steward.run(board.repo, items=[item], **kwargs)

        # Crash after native reseal but before Python's catalog commit. The
        # native transaction must already have saved the revision markers.
        with mock.patch.object(
            steward, "_commit_entry", side_effect=RuntimeError("interrupted after seal")
        ):
            try:
                run(author_runtime="claude")
            except RuntimeError as exc:
                require(str(exc) == "interrupted after seal", str(exc))
            else:
                raise AssertionError("interruption did not exercise catalog boundary")
        receipt = run(author_runtime="claude")
        require(
            receipt["intake"]["targets"] == 0,
            "restart must not repeat an already sealed revision",
        )
        require(receipt.get("fresh") and not receipt["intake"]["errors"], str(receipt))
        payload, options = calls[0]
        code = payload["ticket"]["codebase"]
        require(
            code["sources"]["src/owner.py"]
            == (board.repo / "src/owner.py").read_text(),
            "full target source",
        )
        require(
            "src/caller.py" in code["caller_paths"]
            and "src/caller.py:2: owner()" in code["caller_references"]
            and "src/caller.py" not in code["sources"],
            "direct callers",
        )
        require(
            "return 2" in code["changes_since_draft"]
            and "return 1" in code["changes_since_draft"],
            "draft diff",
        )
        require(
            "src/blob.py" not in code["sources"]
            and "Cargo.lock" not in code["sources"],
            "binary/lock exclusions",
        )
        require(
            options["exclude_families"] == {"anthropic"}
            and options["strict_family_exclusion"] is True,
            "strict rival lab",
        )
        entry = board.catalog()["items"][item]
        require(entry["author_family"] == "anthropic", "author persisted")
        updated = board.manna("show", item)["issue"]
        require(
            updated["handoff_digest"] != old_digest
            and entry["steward_revised_to"] == updated["handoff_digest"],
            "new seal catalog binding",
        )
        archive = (
            board.repo
            / f".handoff/.archive/steward-revisions/{item}-{old_digest[7:19]}.md"
        )
        require(archive.read_bytes() == original, "exact original archive")
        require(
            f"base_commit: {board.git('rev-parse', 'HEAD').strip()}"
            in path.read_text(),
            "new base commit",
        )
        require(steward.is_board_warm(board.repo), "upgrade must leave board warm")
        require(
            not recursion_probe.exists(),
            "internal seal must never launch recursive intake",
        )
        require(run()["intake"]["targets"] == 0, "no second automatic intake")
        first_revision = path.read_bytes()
        run(force=True)
        require(
            path.read_bytes() == first_revision,
            "forced intake must not rewrite its own draft",
        )
        old_hash = entry["codebase_hash"]
        (board.repo / "src/caller.py").write_text("owner()\n# caller-only change\n")
        board.git("add", "src/caller.py")
        board.git("commit", "-qm", "Unrelated caller change")
        require(
            steward.is_board_warm(board.repo),
            "caller-only drift must not stale the ticket",
        )
        require(
            "src/caller.py" not in entry["codebase_paths"],
            "caller references must not expand target invalidation",
        )
        (board.repo / "src/owner.py").write_text("def owner():\n    return 3\n")
        board.git("add", "src/owner.py")
        board.git("commit", "-qm", "New owner behavior")
        issues = steward.load_board_issues(board.repo)
        require(
            any(
                r["id"] == item
                for r in steward.stale_rows(issues, board.catalog(), root=board.repo)
            ),
            "code drift is stale",
        )
        require(
            board.state()["steward"]["needs_warm"], "Rust sees Python codebase drift"
        )
        plan_probe = board.home / "plan-intake"
        plan_python = board.home / "plan-python"
        plan_python.write_text(
            f"#!/bin/sh\nprintf invoked > '{plan_probe}'\nprintf '{{\"ran\":true}}'\n"
        )
        plan_python.chmod(0o755)
        original_env = board.env
        board.env = {**board.ai_env, "AGENT_DO_PYTHON": str(plan_python)}
        try:
            board.manna("plan", "--json")
        finally:
            board.env = original_env
        require(plan_probe.exists(), "plan must request intake for codebase drift")
        require(
            not steward.is_board_warm(board.repo), "drift must invalidate board warmth"
        )
        require(run()["intake"]["written"] == 1, "new code allows one revision")
        require(
            board.catalog()["items"][item]["codebase_hash"] != old_hash,
            "new codebase bound",
        )
        revised = path.read_bytes()
        board.manna("claim", item)
        run(force=True)
        require(
            path.read_bytes() == revised, "claimed/in_progress handoffs cannot change"
        )


def test_target_ownership_separates_commands_and_prohibitions() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "docs/guide.md": "Full guide\n",
            "bin/generate.py": "def generator_owner(): pass\n",
            "tools/protected.py": "def protected_owner(): pass\n",
            "tests/check.py": "def verification_owner(): pass\n",
            "source.py": "def source_owner(): pass\n",
            "agent-do": "echo dispatch\n",
        }
        board = Board(Path(tmp), files=files)
        handoff = """## Inputs
- `docs/guide.md` (`bin/generate.py`)
- Do NOT touch `tools/protected.py`.
## Work order
Update docs/guide.md.
Run bin/generate.py and edit source.py.
- `./agent-do`
## Verification
```bash
python tests/check.py
python bin/generate.py
./agent-do check
```
## Completion
Keep the deliverables intact.
"""
        row = {
            "id": "mn-roles",
            "title": "Update documentation",
            "description": handoff,
        }
        ctx = steward.IntakeContext.build(board.repo, [row], steward.empty_catalog())
        code = steward._source_context(row, handoff, ctx)
        expected = {"docs/guide.md", "source.py", "agent-do"}
        require(
            set(code["paths"]) == expected, f"editable targets only: {code['paths']}"
        )
        require(
            set(code["sources"]) == expected,
            "command and prohibited source not expanded",
        )
        require(
            not code["caller_references"], "excluded declarations never seed callers"
        )
        entry = steward.build_entry(row, {"paths": list(files)}, ctx, model=None)
        require(
            set(entry["footprint"]["paths"]) == expected,
            "model cannot restore excluded ownership",
        )
        code = steward._source_context(row, handoff + "\nEdit tools/.\n", ctx)
        require(
            "tools/protected.py" not in code["sources"],
            "a parent target cannot restore prohibited descendants",
        )


def test_source_symbols_require_code_evidence() -> None:
    names = steward._source_symbols(
        {
            "owner.py": "def public():\n    def nested(): pass\nasync def async_owner(): pass\nclass Thing: pass\ndef _hidden(): pass\ndef _named(): pass\n",
            "owner.rs": "pub async fn rust_owner() {}\ntrait HostTrait {}\n// fn comment_fake() {}\n/* class CommentFake {} */\n# function shell_fake\n",
            **{
                f"guide{suffix}": "def prose(): pass\n"
                for suffix in steward.NON_CODE_SUFFIXES
            },
        },
        "`lint` `hygiene` `manna` staying(strictly) covering(foo) "
        "`FooBar` fooBar HTTPServer foo_bar module.symbol Type::method "
        "`invoke(...)` `_named` module.go README.md registry.yaml app.swift "
        "hygiene.commands.lint module.code_symbol Type::callMethod `main()`",
    )
    require(
        set(names)
        == {
            "public",
            "async_owner",
            "Thing",
            "_named",
            "rust_owner",
            "HostTrait",
            "FooBar",
            "fooBar",
            "HTTPServer",
            "foo_bar",
            "code_symbol",
            "callMethod",
            "invoke",
        },
        f"only declarations and explicit code symbols: {names}",
    )


def test_doc_handoff_context_stays_bounded_to_targets() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "README.md": "# Guide\ndef documentation_only(): pass\n",
            "AGENTS.md": "# Instructions\n",
            "registry.yaml": "name: manna\n",
            "docs/TOOLS.md": "# Tools\n",
            "Cargo.lock": "release_notes()\n",
            "nested/uv.lock": "release_notes()\n",
            "nested/package-lock.json": "release_notes()\n",
            "nested/binary.dat": "\0release_notes()\n",
        }
        for n in range(320):
            files[f"src/unrelated_{n:03}.py"] = (
                "# lint hygiene manna staying covering documentation_only\n"
                "release_notes()\n"
                + ("boundary_25()\n" if n < 25 else "")
                + ("boundary_26()\n" if n < 26 else "")
                + "# unrelated content\n" * 2000
            )
        board = Board(Path(tmp), files=files)
        handoff = (
            "Update `lint`, `hygiene`, `manna` covering(all tools), staying(strictly scoped). "
            "Edit README.md, AGENTS.md, registry.yaml, docs/TOOLS.md."
        )
        row = {"id": "mn-docs", "title": "Documentation", "description": handoff}
        ctx = steward.IntakeContext.build(board.repo, [row], steward.empty_catalog())
        with mock.patch.object(steward.subprocess, "run", wraps=subprocess.run) as run:
            code = steward._source_context(row, handoff, ctx)
        require(
            set(code["sources"]) == {"registry.yaml", "docs/TOOLS.md"},
            "only nonduplicated targets",
        )
        require(
            code["already_in_repo_docs"] == ["AGENTS.md", "README.md"],
            "repo docs included once",
        )
        require(
            not code["caller_paths"] and not code["caller_references"],
            "prose must not select callers",
        )
        require(
            not any(c.args[0][1] == "grep" for c in run.call_args_list),
            "prose must not trigger grep",
        )

        # An explicitly cited symbol needs reference lines, never full caller blobs.
        with mock.patch.object(steward.subprocess, "run", wraps=subprocess.run) as run:
            code = steward._source_context(
                row,
                handoff + " Inspect `release_notes`, `boundary_25`, and `boundary_26`.",
                ctx,
            )
        reads = [c for c in run.call_args_list if c.args[0][1] == "cat-file"]
        require(len(reads) == 4, "read target blobs only, not 320 caller files")
        require(
            len(code["caller_paths"]) == 25 and len(code["caller_references"]) == 25,
            "all specific reference lines retained",
        )
        require(
            code["caller_references"][0] == "src/unrelated_000.py:3: boundary_25()",
            "path and line provenance",
        )
        require(
            code["high_fanout_symbols"]
            == [
                {"symbol": "boundary_26", "file_count": 26},
                {"symbol": "release_notes", "file_count": 320},
            ],
            "ambiguous fanout reported explicitly at the 25-file boundary",
        )
        require(
            set(code["sources"]) == {"registry.yaml", "docs/TOOLS.md"},
            "caller blobs excluded",
        )
        require(
            all(code["sources"][p] == files[p] for p in code["sources"]),
            "full target text retained",
        )

        # A working-tree doc differing from HEAD cannot replace its target blob.
        (board.repo / "README.md").write_text("Local uncommitted guide\n")
        ctx = steward.IntakeContext.build(board.repo, [row], steward.empty_catalog())
        code = steward._source_context(row, handoff, ctx)
        require(
            code["sources"]["README.md"] == files["README.md"],
            "deduplicate by exact content, not filename",
        )
        require(
            code["already_in_repo_docs"] == ["AGENTS.md"],
            "changed guidance must retain both versions",
        )


def test_model_call_estimates_complete_messages_and_schema() -> None:
    from models import estimate_tokens

    messages = [{"role": "user", "content": "é🙂" * 100}]
    schema = {"type": "object", "description": "full schema" * 100}
    with mock.patch("ai_router.llm_call") as call:
        steward._model_call("steward_intake", messages, schema)
    payload = json.dumps([messages, schema], ensure_ascii=False)
    require(
        call.call_args.kwargs["input_tokens"] == estimate_tokens(payload),
        "shared estimator includes schema",
    )
    require(call.call_args.args[1] == messages, "messages remain complete")
    require(call.call_args.kwargs["json_schema"] == schema, "schema remains complete")


def test_architect_refuses_invalid_upgrade_and_budget_overflow() -> None:
    with (
        mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "test"}, clear=True),
        mock.patch("ai_router.input_token_budget", return_value=8),
        mock.patch("ai_router._openrouter_call") as call,
    ):
        try:
            steward._model_call(
                "steward_intake", [{"role": "user", "content": "large context"}], {}
            )
        except ValueError:
            pass
        else:
            raise AssertionError(
                "context overflow must refuse before calling the model"
            )
        call.assert_not_called()
    with tempfile.TemporaryDirectory() as tmp:
        board = Board(Path(tmp))
        item = board.create("Repair source", "Edit src/hostlink/agent.py")
        row = next(r for r in steward.load_board_issues(board.repo) if r["id"] == item)
        path = board.repo / row["prompt"]
        original = path.read_bytes()
        ctx = steward.IntakeContext.build(board.repo, [row], steward.empty_catalog())
        entry = steward.build_entry(row, {"work_kind": "build"}, ctx, model=None)
        try:
            steward._apply_handoff_upgrade(
                row, entry, {"upgraded_handoff_body": "# bad body"}, ctx
            )
        except steward.CatalogError:
            pass
        else:
            raise AssertionError("malformed handoff accepted")
        require(path.read_bytes() == original, "invalid proposal never touches disk")
        body = steward.read_handoff(board.repo, row["prompt"])
        board.manna("claim", item)
        try:
            with mock.patch.dict(os.environ, board.ai_env, clear=True):
                steward._apply_handoff_upgrade(
                    row, entry, {"upgraded_handoff_body": body}, ctx
                )
        except steward.CatalogError:
            pass
        else:
            raise AssertionError("claim race accepted")
        require(
            path.read_bytes() == original,
            "claim race never exposes an unsealed proposal",
        )


def test_already_shipped_blocks_readiness() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        board = Board(Path(tmp))
        item = board.create("Implement source", "Edit src/hostlink/agent.py")
        row = next(r for r in steward.load_board_issues(board.repo) if r["id"] == item)
        ctx = steward.IntakeContext.build(board.repo, [row], steward.empty_catalog())
        response = SimpleNamespace(
            provider="openrouter",
            model="openai/gpt-6.2-sol",
            text=json.dumps(
                {
                    "handoff_verdict": "already_shipped",
                    "upgrade_rationale": "HEAD implements every deliverable",
                    "readiness": "ready",
                }
            ),
        )
        with mock.patch("ai_router.llm_call", return_value=response):
            entry = steward.intake_item(row, ctx)
        require(
            entry["readiness"] == "needs_spec"
            and any(f["kind"] == "stale_or_shipped" for f in entry["findings"]),
            "shipped work blocks workers",
        )


def main() -> None:
    test_target_ownership_separates_commands_and_prohibitions()
    test_source_symbols_require_code_evidence()
    test_doc_handoff_context_stays_bounded_to_targets()
    test_model_call_estimates_complete_messages_and_schema()
    test_architect_source_family_upgrade_and_codebase_drift()
    test_architect_refuses_invalid_upgrade_and_budget_overflow()
    test_already_shipped_blocks_readiness()
    test_prerequisite_hold_bracketed_field_checks_and_feature_prefixes()
    test_ripple_surfaces_stay_in_the_named_feature_slice()
    test_project_reality_context_extracts_full_read_only_evidence()
    test_project_reality_context_degrades_without_optional_sources()
    test_project_reality_reaches_intake_and_board_payloads()
    test_shared_surfaces_inference()
    test_route_paths_preserve_balanced_internal_segments()
    test_guessed_folder_resolves_unique_basename_but_explicit_creation_survives()
    test_grounded_untracked_paths()
    test_citations_do_not_become_write_paths()
    test_docs_first_scaffold_and_parallel_packages()
    test_schema_work_reserves_generated_database_types()
    test_steward_roles_support_configured_effort_and_structured_outputs()
    test_design_first_and_driver_signals()
    test_deterministic_rows_and_staffing_records()
    test_design_first_floor_reads_the_ticket_not_the_handoff()
    test_canonical_bytes_match_rust_fixture()
    test_prompts_are_project_agnostic()
    test_pipeline_end_to_end()
    test_v2_and_partial_upgrade_stay_dispatchable_then_force_warms_v3()
    test_sync_allowlists_catalog_on_an_ignoring_board()
    print("manna steward catalog, intake, board steward & Rust parity tests passed")


if __name__ == "__main__":
    main()

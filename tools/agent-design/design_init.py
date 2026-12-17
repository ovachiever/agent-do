"""DESIGN.md specification compiler, linter, 50-archetype x 21-macrostructure dealer, and /proto-1..N evolutionary route controller."""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]
from typing import Any

from design_browser import DesignError
from design_spec import (
    compile_tokens_css,
    compile_tokens_rn,
    compile_tokens_swiftui,
    contrast_ratio,
    lint_design_md,
    load_design_md,
    parse_design_md,
    suggest_closest_key,
)

TOOL_DIR = Path(__file__).resolve().parent
ARCHETYPES_PATH = TOOL_DIR / "archetypes.json"

HISTORY_BLOCK_SLUGS = 8
HISTORY_BLOCK_TRIPLES = 3
MAX_HISTORY_ENTRIES = 64
MAX_EXPLORE_PROTOS = 10

ROUTE_ROOT_CANDIDATES: tuple[str, ...] = (
    "app",
    "src/app",
    "app/(protos)",
    "src/app/(protos)",
    "pages",
    "src/pages",
    "src/routes",
    "routes",
)

ROUTE_FILE_EXTENSIONS: tuple[str, ...] = (
    ".tsx",
    ".ts",
    ".jsx",
    ".js",
    ".vue",
    ".svelte",
    ".astro",
    ".html",
)

SWIFT_PROTO_ROOTS: tuple[str, ...] = ("Protos", "Sources/Protos")


def detect_project_targets(root: Path) -> list[str]:
    """Inspect app and workspace sources, excluding generated/vendor trees and symlinks."""
    found: set[str] = set()
    excluded = {"node_modules", "vendor", "Pods", "build", "dist", "DerivedData"}
    web_deps = {
        "next",
        "react-dom",
        "react-native-web",
        "vite",
        "astro",
        "nuxt",
        "vue",
        "svelte",
        "@sveltejs/kit",
        "@angular/core",
    }
    for directory, dirs, files in os.walk(root, followlinks=False):
        base = Path(directory)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".")
            and d not in excluded
            and not (base / d).is_symlink()
        )
        if any(d.endswith((".xcodeproj", ".xcworkspace")) for d in dirs):
            found.add("swiftui")
        for name in sorted(files):
            path = base / name
            if path.is_symlink():
                continue
            if name == "package.json":
                try:
                    package = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(package, dict):
                    continue
                deps = set()
                for section in ("dependencies", "devDependencies", "peerDependencies"):
                    if isinstance(package.get(section), dict):
                        deps.update(package[section])
                if deps & {"react-native", "expo"}:
                    found.add("rn")
                if deps & web_deps:
                    found.add("web")
            elif name in {
                "app.json",
                "app.config.js",
                "app.config.ts",
                "app.config.mjs",
                "app.config.cjs",
                "expo.config.js",
                "expo.config.ts",
            }:
                found.add("rn")
            elif name == "Package.swift":
                found.add("swiftui")
            elif path.suffix == ".swift":
                try:
                    if re.search(
                        r"\bimport\s+SwiftUI\b", path.read_text(encoding="utf-8")
                    ):
                        found.add("swiftui")
                except (OSError, UnicodeError):
                    pass
            elif path.suffix.lower() in {
                ".html",
                ".htm",
                ".css",
                ".scss",
                ".sass",
                ".less",
                ".vue",
                ".svelte",
                ".astro",
            }:
                found.add("web")
    if not found or {"rn", "swiftui"}.issubset(found):
        found.add("web")
    return [target for target in ("web", "rn", "swiftui") if target in found]


SAFE_PROTO_TREE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".tsx",
        ".ts",
        ".jsx",
        ".js",
        ".mjs",
        ".cjs",
        ".vue",
        ".svelte",
        ".astro",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".less",
        ".svg",
        ".png",
        ".webp",
        ".jpg",
        ".jpeg",
        ".avif",
        ".json",
        ".map",
    }
)

SITE_KIND_KEYWORDS: dict[str, tuple[str, ...]] = {
    "software": (
        "app",
        "saas",
        "cli",
        "sdk",
        "api",
        "cloud",
        "dashboard",
        "workbench",
        "database",
        "devops",
        "platform",
        "editor",
        "ide",
        "analytics",
        "workflow",
        "agent",
        "compiler",
        "query",
        "auth",
        "deploy",
    ),
    "tech": (
        "hardware",
        "robotics",
        "silicon",
        "chip",
        "sensor",
        "firmware",
        "quantum",
        "compute",
        "semiconductor",
        "aerospace",
        "device",
        "instrument",
        "rf",
        "drone",
    ),
    "gaming": (
        "game",
        "arcade",
        "multiplayer",
        "rpg",
        "engine",
        "shader",
        "quest",
        "esports",
        "console",
        "leaderboard",
        "steam",
    ),
    "product": (
        "shop",
        "store",
        "ceramic",
        "watch",
        "furniture",
        "apparel",
        "leather",
        "bottle",
        "roastery",
        "skincare",
        "packaging",
        "footwear",
        "edition",
        "goods",
    ),
    "service": (
        "agency",
        "advisory",
        "legal",
        "counsel",
        "clinic",
        "firm",
        "studio",
        "logistics",
        "accounting",
        "architecture",
        "practice",
        "consulting",
        "press",
    ),
    "place": (
        "hotel",
        "restaurant",
        "cafe",
        "museum",
        "gallery",
        "park",
        "theatre",
        "botanical",
        "garden",
        "sanctuary",
        "campus",
        "pavilion",
        "bistro",
        "inn",
    ),
}


def load_catalog() -> dict[str, Any]:
    """Load the 50-archetype x 21-macrostructure human design catalog."""
    if not ARCHETYPES_PATH.is_file():
        raise DesignError(f"Archetypes catalog missing at {ARCHETYPES_PATH}")
    data = json.loads(ARCHETYPES_PATH.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or "archetypes" not in data
        or "macrostructures" not in data
    ):
        raise DesignError("Invalid archetypes.json schema")
    return data


def history_file_path() -> Path:
    """Resolve ~/.agent-do/design-history.json honoring AGENT_DO_DESIGN_HISTORY and AGENT_DO_HOME."""
    explicit = os.environ.get("AGENT_DO_DESIGN_HISTORY")
    if explicit:
        return Path(explicit)
    agent_home = os.environ.get("AGENT_DO_HOME")
    if agent_home:
        return Path(agent_home) / "design-history.json"
    return Path.home() / ".agent-do" / "design-history.json"


def load_design_history(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or history_file_path()
    if not target.is_file():
        return []
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
        return [e for e in payload["entries"] if isinstance(e, dict)]
    if isinstance(payload, list):
        return [e for e in payload if isinstance(e, dict)]
    return []


def append_design_history(
    entries_to_add: list[dict[str, Any]],
    *,
    path: Path | None = None,
) -> None:
    target = path or history_file_path()
    existing = load_design_history(target)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for item in entries_to_add:
        existing.append({**item, "ts": item.get("ts", now_iso)})
    trimmed = existing[-MAX_HISTORY_ENTRIES:]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({"version": 2, "entries": trimmed}, indent=2) + "\n",
        encoding="utf-8",
    )


def _tokenize_words(text: str) -> list[str]:
    return [
        tok
        for tok in re.findall(r"[a-z0-9][a-z0-9-]{1,30}", text.lower())
        if len(tok) >= 2
    ]


def _humanize_project_name(raw: str) -> str:
    stripped = raw.strip()
    scope_match = re.match(r"^@([a-z0-9_-]+)/(.+)$", stripped, flags=re.IGNORECASE)
    if scope_match:
        scope_raw, pkg_raw = scope_match.group(1), scope_match.group(2)
        if pkg_raw.strip().lower() in GENERIC_SUBPACKAGE_STEMS:
            cleaned = f"{scope_raw} {pkg_raw}"
        else:
            cleaned = pkg_raw
    else:
        cleaned = stripped
    parts = [p for p in re.split(r"[-_.\s/]+", cleaned) if p]
    if not parts:
        return "Workspace System"
    return " ".join(
        p.upper() if len(p) <= 2 and p.isalpha() else p.capitalize() for p in parts
    )


VALID_MODES: tuple[str, ...] = ("operate", "persuade", "read", "experience")

GENERIC_SUBPACKAGE_STEMS: frozenset[str] = frozenset(
    {
        "web",
        "app",
        "frontend",
        "client",
        "ui",
        "site",
        "portal",
        "www",
        "packages",
        "apps",
    }
)

ROUTE_SCAN_DIRS: tuple[str, ...] = (
    "app",
    "src/app",
    "pages",
    "src/pages",
    "src/routes",
    "routes",
    "src/components",
    "components",
    "Sources",
    "Views",
    "Protos",
)

ROUTE_SCAN_MAX_ENTRIES = 120

ROUTE_NOISE_STEMS: frozenset[str] = frozenset(
    {
        "page",
        "layout",
        "loading",
        "error",
        "not-found",
        "template",
        "default",
        "route",
        "index",
        "app",
        "main",
        "root",
        "providers",
        "provider",
        "client",
        "server",
        "types",
        "utils",
        "hooks",
        "styles",
        "globals",
        "shared",
        "common",
        "ui",
        "lib",
        "api",
        "icons",
        "icon",
        "button",
        "input",
        "modal",
        "card",
    }
)

OPERATE_SIGNALS: frozenset[str] = frozenset(
    {
        "operate",
        "operational",
        "workbench",
        "dashboard",
        "console",
        "terminal",
        "admin",
        "portal",
        "erp",
        "crm",
        "wms",
        "tms",
        "mes",
        "pos",
        "runsheet",
        "dispatch",
        "shipping",
        "shipment",
        "shipments",
        "logistics",
        "warehouse",
        "inventory",
        "fulfillment",
        "manifest",
        "orders",
        "order",
        "invoices",
        "invoice",
        "billing",
        "ledger",
        "reconciliation",
        "accounting",
        "telemetry",
        "monitoring",
        "observability",
        "metrics",
        "analytics",
        "logs",
        "traces",
        "incidents",
        "queues",
        "queue",
        "pipeline",
        "pipelines",
        "scheduler",
        "schedule",
        "roster",
        "triage",
        "patients",
        "ehr",
        "tickets",
        "kanban",
        "inspector",
        "settings",
        "audit",
        "compliance",
        "fleet",
        "routing",
        "customs",
        "freight",
        "receiving",
        "picking",
        "packing",
        "dock",
        "berth",
        "demurrage",
    }
)

READ_SIGNALS: frozenset[str] = frozenset(
    {
        "essay",
        "essays",
        "journal",
        "magazine",
        "article",
        "articles",
        "blog",
        "documentation",
        "docs",
        "handbook",
        "manual",
        "treatise",
        "monograph",
        "publication",
        "reader",
        "newsletter",
        "editorial",
        "longform",
        "syllabus",
        "encyclopedia",
        "lexicon",
        "archive",
    }
)

PERSUADE_SIGNALS: frozenset[str] = frozenset(
    {
        "landing",
        "marketing",
        "campaign",
        "waitlist",
        "pricing",
        "testimonials",
        "brochure",
        "launch",
        "signup",
        "subscribe",
        "conversion",
        "promo",
        "storefront",
        "checkout",
        "shop",
        "boutique",
    }
)

EXPERIENCE_SIGNALS: frozenset[str] = frozenset(
    {
        "gallery",
        "exhibition",
        "museum",
        "lookbook",
        "cinema",
        "soundscape",
        "installation",
        "immersive",
        "portfolio",
        "film",
        "album",
        "festival",
        "theatre",
    }
)

OPERATE_PREFERRED_MACROS: frozenset[str] = frozenset(
    {
        "05-workbench",
        "04-stat-led",
        "13-index-first",
        "19-map-diagram",
        "21-component-playground",
    }
)

OPERATE_INCOMPATIBLE_SLUGS: frozenset[str] = frozenset({"vellum", "overprint"})
OPERATE_INCOMPATIBLE_MACROS: frozenset[str] = frozenset(
    {"02-long-document", "03-marquee-hero"}
)


def _sanitize_project_text(text: str) -> str:
    """Strip banned placeholder or generic marketing buzzwords from external READMEs so Voice gate stays clean."""
    replacements = (
        (r"lorem\s+ipsum[^.!?\n]*", ""),
        (r"dolor\s+sit\s+amet[^.!?\n]*", ""),
        (r"\[\s*(?:placeholder|tbd|todo|insert[^\]]*)\s*\]", ""),
        (r"\b(?:tbd|todo)\b", ""),
        (r"\bseamlessly\b", "directly"),
        (r"\belevate\s+your\b", "support"),
        (r"\bunlock\s+the\s+power\s+of\b", "operate"),
        (r"\bsupercharge\b", "accelerate"),
        (r"\bgame-changer\b", "system"),
        (r"\bnext-generation\b", "modern"),
        (r"\brevolutionize\b", "improve"),
        (r"\bcutting-edge\b", "verified"),
        (r"\breimagining\b", "building"),
        (r"\bempower\s+your\b", "enable"),
        (r"\bdelve\s+into\b", "inspect"),
    )
    out = text
    for pat, rep in replacements:
        out = re.sub(pat, rep, out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip()


def _is_generic_subpackage_name(raw_name: str) -> bool:
    unscoped = re.sub(r"^@[a-z0-9_-]+/", "", raw_name.strip().lower())
    return not unscoped or unscoped in GENERIC_SUBPACKAGE_STEMS


def _ancestor_context_dirs(resolved: Path, max_parents: int = 4) -> list[Path]:
    """Walk upward from `resolved` to the enclosing `.git` root (or at most `max_parents` levels)."""
    if (resolved / ".git").exists():
        return []
    stop_roots = {Path("/")}
    for candidate_stop in (Path.home(), Path(tempfile.gettempdir()), Path("/tmp")):
        try:
            stop_roots.add(candidate_stop.resolve())
        except OSError:
            pass
    ancestors: list[Path] = []
    cur = resolved
    for _ in range(max_parents):
        parent = cur.parent
        if parent == cur or parent in stop_roots:
            break
        ancestors.append(parent)
        if (parent / ".git").exists():
            break
        cur = parent
    return ancestors


def _extract_markdown_summary(doc_path: Path) -> tuple[str, str, list[str]]:
    """Extract `(h1_title, first_paragraph_summary, heading_tokens)` from a Markdown doc."""
    if not doc_path.is_file():
        return "", "", []
    try:
        lines = doc_path.read_text(encoding="utf-8", errors="ignore").splitlines()[:60]
    except OSError:
        return "", "", []
    h1 = ""
    para_lines: list[str] = []
    extra_tokens: list[str] = []
    in_fence = False
    for rline in lines:
        s = rline.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            if para_lines:
                break
            continue
        if in_fence:
            continue
        if not s or s.startswith(("![", "[![", "<", "---")):
            if para_lines:
                break
            continue
        if s.startswith("# "):
            cand = _sanitize_project_text(s[2:].strip())
            if cand and len(cand) <= 60 and not h1:
                h1 = cand
                extra_tokens.extend(_tokenize_words(cand))
            continue
        if s.startswith("#"):
            heading_text = _sanitize_project_text(s.lstrip("#").strip())
            if heading_text:
                extra_tokens.extend(_tokenize_words(heading_text))
            continue
        cleaned_line = re.sub(r"^[-*+]\s+", "", s)
        para_lines.append(cleaned_line)
    para = _sanitize_project_text(" ".join(para_lines)[:220]) if para_lines else ""
    if para:
        extra_tokens.extend(_tokenize_words(para))
    return h1, para, extra_tokens


def _extract_toml_manifest(directory: Path) -> tuple[str, str, list[str]]:
    """Extract `(name, description, tokens)` from `pyproject.toml` or `Cargo.toml` when present."""
    if tomllib is None:
        return "", "", []
    found_name = ""
    found_desc = ""
    tokens: list[str] = []
    pyproject = directory / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="ignore"))
            proj = data.get("project") if isinstance(data.get("project"), dict) else {}
            if not proj and isinstance(data.get("tool"), dict):
                poetry = data["tool"].get("poetry")
                if isinstance(poetry, dict):
                    proj = poetry
            if isinstance(proj.get("name"), str) and proj["name"].strip():
                found_name = proj["name"].strip()
                tokens.extend(_tokenize_words(found_name))
            if isinstance(proj.get("description"), str) and proj["description"].strip():
                found_desc = _sanitize_project_text(proj["description"])
                tokens.extend(_tokenize_words(found_desc))
            if isinstance(proj.get("keywords"), list):
                for kw in proj["keywords"]:
                    if isinstance(kw, str):
                        tokens.extend(_tokenize_words(kw))
        except Exception:
            pass
    cargo = directory / "Cargo.toml"
    if cargo.is_file():
        try:
            data = tomllib.loads(cargo.read_text(encoding="utf-8", errors="ignore"))
            pkg = data.get("package") if isinstance(data.get("package"), dict) else {}
            if not pkg and isinstance(data.get("workspace"), dict):
                wpkg = data["workspace"].get("package")
                if isinstance(wpkg, dict):
                    pkg = wpkg
            if (
                not found_name
                and isinstance(pkg.get("name"), str)
                and pkg["name"].strip()
            ):
                found_name = pkg["name"].strip()
                tokens.extend(_tokenize_words(found_name))
            if (
                not found_desc
                and isinstance(pkg.get("description"), str)
                and pkg["description"].strip()
            ):
                found_desc = _sanitize_project_text(pkg["description"])
                tokens.extend(_tokenize_words(found_desc))
            if isinstance(pkg.get("keywords"), list):
                for kw in pkg["keywords"]:
                    if isinstance(kw, str):
                        tokens.extend(_tokenize_words(kw))
        except Exception:
            pass
    return found_name, found_desc, tokens


def _discover_route_stems(resolved: Path) -> list[str]:
    """Bounded shallow scan of app route/component stems to harvest domain & operational signals."""
    ignored_dirs = {
        "node_modules",
        ".next",
        ".git",
        ".svelte-kit",
        "dist",
        "build",
        "coverage",
        "__pycache__",
        "(protos)",
    }
    stems: list[str] = []
    entries_seen = 0
    for rel_root in ROUTE_SCAN_DIRS:
        scan_root = resolved / rel_root
        if not scan_root.is_dir():
            continue
        for cur_root, dirnames, filenames in os.walk(scan_root):
            rel_depth = len(Path(cur_root).relative_to(scan_root).parts)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith((".", "_", "proto-"))
                and d not in ignored_dirs
                and rel_depth < 3
            )
            for dname in dirnames:
                entries_seen += 1
                if entries_seen > ROUTE_SCAN_MAX_ENTRIES:
                    return stems
                if dname.startswith("(") and dname.endswith(")"):
                    continue
                if dname.startswith("[") and dname.endswith("]"):
                    continue
                decamel_dir = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", dname)
                for tok in _tokenize_words(re.sub(r"[-_]+", " ", decamel_dir)):
                    if tok not in ROUTE_NOISE_STEMS and not tok.isdigit():
                        stems.append(tok)
            for fname in sorted(filenames):
                entries_seen += 1
                if entries_seen > ROUTE_SCAN_MAX_ENTRIES:
                    return stems
                if fname.startswith((".", "_", "+", "proto-")):
                    continue
                p = Path(fname)
                if p.suffix.lower() not in (*ROUTE_FILE_EXTENSIONS, ".swift"):
                    continue
                stem = p.stem
                if stem.endswith((".test", ".spec", ".stories", ".d")):
                    continue
                if stem.startswith("[") and stem.endswith("]"):
                    continue
                # Split PascalCase / camelCase / kebab-case component names (e.g. RunsheetTable -> runsheet, table)
                decamel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", stem)
                for tok in _tokenize_words(re.sub(r"[-_]+", " ", decamel)):
                    if tok not in ROUTE_NOISE_STEMS and not tok.isdigit():
                        stems.append(tok)
    return stems


def _infer_target_mode(
    *,
    mode_override: str | None,
    brief_tokens: list[str],
    route_tokens: list[str],
    keywords: list[str],
    site_kind: str | None,
    framework: str,
) -> str | None:
    if mode_override is not None:
        cleaned = mode_override.strip().lower()
        if cleaned not in VALID_MODES:
            raise DesignError(
                f"Invalid --mode '{mode_override}'. Expected one of: {', '.join(VALID_MODES)}"
            )
        return cleaned

    buckets: dict[str, int] = {
        "operate": 0,
        "persuade": 0,
        "read": 0,
        "experience": 0,
    }

    def _accumulate(tokens: list[str], weight: int) -> None:
        for tok in tokens:
            if tok in OPERATE_SIGNALS:
                buckets["operate"] += weight
            if tok in PERSUADE_SIGNALS:
                buckets["persuade"] += weight
            if tok in READ_SIGNALS:
                buckets["read"] += weight
            if tok in EXPERIENCE_SIGNALS:
                buckets["experience"] += weight

    _accumulate(brief_tokens, 3)
    _accumulate(route_tokens, 2)
    _accumulate(keywords, 1)

    top_score = max(buckets.values())
    if top_score > 0:
        if buckets["operate"] == top_score:
            return "operate"
        if buckets["read"] == top_score and buckets["read"] >= 2:
            return "read"
        if buckets["experience"] == top_score and buckets["experience"] >= 2:
            return "experience"
        if buckets["persuade"] == top_score:
            return "persuade"

    # App-framework repositories (Next.js, React, SvelteKit, Vue, or software manifests)
    # without marketing-landing or longform-essay signals default to operational UI (`operate`)
    # rather than falling through to catalog index 0 (`vellum` / `overprint`).
    if site_kind == "software" or framework in ("nextjs", "react", "sveltekit", "vue"):
        return "operate"
    return None


def discover_project_context(
    target_dir: Path,
    mode_override: str | None = None,
    brief_override: str | None = None,
) -> dict[str, Any]:
    """Inspect local & monorepo ancestor manifests/docs + route stems to anchor domain scoring and Voice copy."""
    resolved = target_dir.resolve()
    raw_pkg_name = resolved.name
    name = _humanize_project_name(resolved.name)
    name_is_generic = _is_generic_subpackage_name(resolved.name)
    summary = ""
    framework = "web"
    keywords: list[str] = [
        t for t in _tokenize_words(resolved.name) if t not in GENERIC_SUBPACKAGE_STEMS
    ]

    def _harvest_package_json(pkg_file: Path, *, is_local: bool) -> None:
        nonlocal raw_pkg_name, name, name_is_generic, summary, framework
        if not pkg_file.is_file():
            return
        try:
            pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(pkg, dict):
            return
        pkg_name = pkg.get("name")
        if isinstance(pkg_name, str) and pkg_name.strip():
            if is_local:
                raw_pkg_name = pkg_name.strip()
                name = _humanize_project_name(raw_pkg_name)
                name_is_generic = _is_generic_subpackage_name(raw_pkg_name)
            elif name_is_generic and not _is_generic_subpackage_name(pkg_name):
                name = _humanize_project_name(pkg_name)
                name_is_generic = False
            keywords.extend(
                t
                for t in _tokenize_words(pkg_name)
                if t not in GENERIC_SUBPACKAGE_STEMS
            )
        if isinstance(pkg.get("description"), str) and pkg["description"].strip():
            cleaned_desc = _sanitize_project_text(pkg["description"])
            if cleaned_desc:
                if not summary:
                    summary = cleaned_desc
                keywords.extend(_tokenize_words(cleaned_desc))
        if isinstance(pkg.get("keywords"), list):
            for kw in pkg["keywords"]:
                if isinstance(kw, str):
                    keywords.extend(_tokenize_words(kw))
        workspaces = pkg.get("workspaces")
        if isinstance(workspaces, list):
            for ws in workspaces:
                if isinstance(ws, str):
                    keywords.extend(
                        t
                        for t in _tokenize_words(ws)
                        if t not in GENERIC_SUBPACKAGE_STEMS
                    )
        deps = {
            **(
                pkg.get("dependencies")
                if isinstance(pkg.get("dependencies"), dict)
                else {}
            ),
            **(
                pkg.get("devDependencies")
                if isinstance(pkg.get("devDependencies"), dict)
                else {}
            ),
        }
        if framework == "web":
            if "next" in deps:
                framework = "nextjs"
            elif "@sveltejs/kit" in deps or "svelte" in deps:
                framework = "sveltekit"
            elif "astro" in deps:
                framework = "astro"
            elif "vue" in deps or "nuxt" in deps:
                framework = "vue"
            elif "react" in deps:
                framework = "react"

    _harvest_package_json(resolved / "package.json", is_local=True)

    local_toml_name, local_toml_desc, local_toml_tokens = _extract_toml_manifest(
        resolved
    )
    if local_toml_name and name_is_generic:
        name = _humanize_project_name(local_toml_name)
        name_is_generic = _is_generic_subpackage_name(local_toml_name)
    if local_toml_desc and not summary:
        summary = local_toml_desc
    keywords.extend(local_toml_tokens)

    for doc_name in ("README.md", "AGENTS.md", "CLAUDE.md"):
        h1, para, doc_tokens = _extract_markdown_summary(resolved / doc_name)
        if doc_name == "README.md" and h1:
            name = h1
            name_is_generic = False
        elif h1 and name_is_generic and doc_name in ("AGENTS.md", "CLAUDE.md"):
            if not h1.lower().endswith(("guide", "instructions")):
                name = h1
                name_is_generic = False
        if para and not summary:
            summary = para
        keywords.extend(doc_tokens)

    # Monorepo ancestor walk when local subpackage lacks description/README or carries a generic stem
    if not summary or name_is_generic:
        for anc in _ancestor_context_dirs(resolved):
            was_generic_before_anc = name_is_generic
            _harvest_package_json(anc / "package.json", is_local=False)
            anc_toml_name, anc_toml_desc, anc_toml_tokens = _extract_toml_manifest(anc)
            if (
                anc_toml_name
                and name_is_generic
                and not _is_generic_subpackage_name(anc_toml_name)
            ):
                name = _humanize_project_name(anc_toml_name)
                name_is_generic = False
            if anc_toml_desc and not summary:
                summary = anc_toml_desc
            keywords.extend(anc_toml_tokens)
            for doc_name in ("README.md", "AGENTS.md", "CLAUDE.md"):
                h1, para, doc_tokens = _extract_markdown_summary(anc / doc_name)
                if (
                    doc_name == "README.md"
                    and h1
                    and (name_is_generic or was_generic_before_anc)
                ):
                    name = h1
                    name_is_generic = False
                    was_generic_before_anc = False
                if para and not summary:
                    summary = para
                keywords.extend(doc_tokens)

    route_tokens = _discover_route_stems(resolved)
    keywords.extend(route_tokens)

    brief_tokens: list[str] = []
    if brief_override is not None and brief_override.strip():
        cleaned_brief = _sanitize_project_text(brief_override)
        if cleaned_brief:
            summary = cleaned_brief
            brief_tokens = _tokenize_words(cleaned_brief)
            keywords = brief_tokens * 2 + keywords

    # Classify site_kind by token overlap
    kind_scores: dict[str, int] = {k: 0 for k in SITE_KIND_KEYWORDS}
    for tok in keywords:
        for kind, vocab in SITE_KIND_KEYWORDS.items():
            if tok in vocab:
                kind_scores[kind] += 2
            elif any(
                tok.startswith(v) or v.startswith(tok)
                for v in vocab
                if len(v) >= 4 and len(tok) >= 4
            ):
                kind_scores[kind] += 1

    best_kind = max(kind_scores, key=lambda k: kind_scores[k])
    site_kind = (
        best_kind
        if kind_scores[best_kind] > 0
        else ("software" if framework != "web" else None)
    )

    target_mode = _infer_target_mode(
        mode_override=mode_override,
        brief_tokens=brief_tokens,
        route_tokens=route_tokens,
        keywords=keywords,
        site_kind=site_kind,
        framework=framework,
    )

    if not summary:
        summary = f"{name} operational interface and structured domain workspace."

    return {
        "name": name,
        "summary": summary,
        "framework": framework,
        "site_kind": site_kind,
        "target_mode": target_mode,
        "route_tokens": route_tokens,
        "tokens": keywords,
    }


def score_archetypes_tfidf(
    archetypes: list[dict[str, Any]],
    context: dict[str, Any],
) -> dict[str, float]:
    """Compute first-principles TF-IDF domain fit scores for all 50 archetypes."""
    query_tokens = context.get("tokens", [])
    site_kind = context.get("site_kind")
    target_mode = context.get("target_mode") or context.get("mode")
    seed_name = str(context.get("name") or "")

    docs: dict[str, list[str]] = {}
    doc_freq: dict[str, int] = {}
    total_docs = max(1, len(archetypes))

    for arch in archetypes:
        bag = _tokenize_words(
            " ".join(arch.get("keywords", []))
            + " "
            + str(arch.get("rationale", ""))
            + " "
            + str(arch.get("genre", ""))
            + " "
            + str(arch.get("mode", ""))
        )
        docs[arch["slug"]] = bag
        for unique_tok in set(bag):
            doc_freq[unique_tok] = doc_freq.get(unique_tok, 0) + 1

    scores: dict[str, float] = {}
    for arch in archetypes:
        slug = arch["slug"]
        bag = docs[slug]
        bag_len = max(1, len(bag))
        score = 0.0
        for q_tok in query_tokens:
            tf = bag.count(q_tok) / bag_len
            if tf > 0:
                idf = (
                    math.log((total_docs + 1.0) / (doc_freq.get(q_tok, 0) + 1.0)) + 1.0
                )
                score += tf * idf * 10.0

        if site_kind:
            if site_kind in arch.get("allowed_site_kinds", []):
                score += 0.35
            else:
                score -= 0.75

        if target_mode:
            arch_mode = arch.get("mode")
            if arch_mode == target_mode:
                score += 2.50
            else:
                score -= 1.50

            if target_mode == "operate":
                pref_macros = arch.get("preferred_macrostructures") or []
                if pref_macros and pref_macros[0] in OPERATE_PREFERRED_MACROS:
                    score += 0.65
                elif any(m in OPERATE_PREFERRED_MACROS for m in pref_macros):
                    score += 0.35
                if slug in OPERATE_INCOMPATIBLE_SLUGS or arch_mode in (
                    "read",
                    "experience",
                ):
                    score -= 2.50
                elif all(m in OPERATE_INCOMPATIBLE_MACROS for m in pref_macros if m):
                    score -= 1.50

        # Deterministic hash tie-breaker across catalog slugs so index 0 never gets positional bias
        tie_hash = int(
            hashlib.sha256(f"{seed_name}:{slug}".encode("utf-8")).hexdigest()[:8],
            16,
        )
        score += (tie_hash / 0xFFFFFFFF) * 1e-3
        scores[slug] = score

    return scores


def _extract_history_blocks(
    history: list[dict[str, Any]],
) -> tuple[set[str], set[tuple[str, str, str]], tuple[str, str, str] | None]:
    blocked_slugs = {
        str(e["slug"])
        for e in history[-HISTORY_BLOCK_SLUGS:]
        if isinstance(e.get("slug"), str)
    }
    blocked_triples: set[tuple[str, str, str]] = set()
    for entry in history[-HISTORY_BLOCK_TRIPLES:]:
        pb = entry.get("paper_band")
        dc = entry.get("display_class")
        ab = entry.get("accent_band")
        if isinstance(pb, str) and isinstance(dc, str) and isinstance(ab, str):
            blocked_triples.add((pb, dc, ab))
        elif isinstance(entry.get("triple"), str) and entry["triple"].count("/") == 2:
            parts = entry["triple"].split("/")
            blocked_triples.add((parts[0], parts[1], parts[2]))

    last_axes: tuple[str, str, str] | None = None
    if history:
        last = history[-1]
        pb, dc, ab = (
            last.get("paper_band"),
            last.get("display_class"),
            last.get("accent_band"),
        )
        if isinstance(pb, str) and isinstance(dc, str) and isinstance(ab, str):
            last_axes = (pb, dc, ab)
    return blocked_slugs, blocked_triples, last_axes


def _select_macrostructure(
    archetype: dict[str, Any],
    macro_by_id: dict[str, dict[str, Any]],
    macrostructures: list[dict[str, Any]],
    used_macro_ids: set[str],
    *,
    target_mode: str | None = None,
) -> dict[str, Any]:
    disallowed = (
        OPERATE_INCOMPATIBLE_MACROS if target_mode == "operate" else frozenset()
    )
    effective_mode = target_mode or archetype.get("mode", "persuade")
    for pref_id in archetype.get("preferred_macrostructures", []):
        if (
            pref_id in macro_by_id
            and pref_id not in used_macro_ids
            and pref_id not in disallowed
        ):
            return macro_by_id[pref_id]
    for macro in macrostructures:
        if (
            macro["id"] not in used_macro_ids
            and macro["id"] not in disallowed
            and effective_mode in macro.get("modes", [])
        ):
            return macro
    for macro in macrostructures:
        if macro["id"] not in used_macro_ids and macro["id"] not in disallowed:
            return macro
    for macro in macrostructures:
        if macro["id"] not in used_macro_ids:
            return macro
    return macrostructures[0]


def lookup_archetype(catalog: dict[str, Any], slug: str) -> dict[str, Any]:
    archetypes: list[dict[str, Any]] = catalog["archetypes"]
    by_slug = {a["slug"]: a for a in archetypes}
    cleaned = slug.strip().lower()
    if cleaned in by_slug:
        return by_slug[cleaned]
    suggestion = suggest_closest_key(cleaned, tuple(by_slug.keys()), max_dist=4)
    hint = f" Did you mean '{suggestion}'?" if suggestion else ""
    sample = ", ".join(sorted(by_slug.keys())[:10])
    raise DesignError(
        f"Unknown archetype slug '{slug}'.{hint} Available examples: {sample}..."
    )


def deal_single_brief(
    catalog: dict[str, Any],
    context: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    explicit_slug: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deal 1 non-repeating (archetype, macrostructure) honoring 8-slug and 3-triple blocks."""
    archetypes: list[dict[str, Any]] = catalog["archetypes"]
    macrostructures: list[dict[str, Any]] = catalog["macrostructures"]
    macro_by_id = {m["id"]: m for m in macrostructures}

    recent_macros = {
        str(e["macrostructure"])
        for e in history[-3:]
        if isinstance(e.get("macrostructure"), str)
    }

    if explicit_slug is not None:
        chosen = lookup_archetype(catalog, explicit_slug)
        macro = _select_macrostructure(
            chosen,
            macro_by_id,
            macrostructures,
            set(),
            target_mode=context.get("target_mode"),
        )
        return chosen, macro

    scores = score_archetypes_tfidf(archetypes, context)
    blocked_slugs, blocked_triples, last_axes = _extract_history_blocks(history)
    target_mode = context.get("target_mode")

    eligible = [
        a
        for a in archetypes
        if a["slug"] not in blocked_slugs
        and (a["paper_band"], a["display_class"], a["accent_band"])
        not in blocked_triples
        and (target_mode != "operate" or a["slug"] not in OPERATE_INCOMPATIBLE_SLUGS)
    ]
    if not eligible:
        eligible = [
            a
            for a in archetypes
            if a["slug"] not in blocked_slugs
            and (
                target_mode != "operate" or a["slug"] not in OPERATE_INCOMPATIBLE_SLUGS
            )
        ] or list(archetypes)

    if last_axes is not None:
        strictly_shifted = [
            a
            for a in eligible
            if a["paper_band"] != last_axes[0]
            and a["display_class"] != last_axes[1]
            and a["accent_band"] != last_axes[2]
        ]
        if strictly_shifted:
            eligible = strictly_shifted

    eligible.sort(key=lambda a: scores[a["slug"]], reverse=True)
    chosen = eligible[0]
    macro = _select_macrostructure(
        chosen,
        macro_by_id,
        macrostructures,
        recent_macros,
        target_mode=target_mode,
    )
    return chosen, macro


def deal_orthogonal_briefs(
    catalog: dict[str, Any],
    context: dict[str, Any],
    history: list[dict[str, Any]],
    count: int,
    *,
    explicit_slug: str | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Deal N mutually orthogonal (archetype, macrostructure) briefs across paper/display/accent."""
    if count < 1 or count > MAX_EXPLORE_PROTOS:
        raise DesignError(
            f"--explore N must be between 1 and {MAX_EXPLORE_PROTOS} (got {count})"
        )

    archetypes: list[dict[str, Any]] = catalog["archetypes"]
    macrostructures: list[dict[str, Any]] = catalog["macrostructures"]
    macro_by_id = {m["id"]: m for m in macrostructures}
    scores = score_archetypes_tfidf(archetypes, context)

    pinned: dict[str, Any] | None = None
    if explicit_slug is not None:
        pinned = lookup_archetype(catalog, explicit_slug)

    if count == 1:
        arch, macro = deal_single_brief(
            catalog, context, history, explicit_slug=explicit_slug
        )
        return [(arch, macro)]

    blocked_slugs, blocked_triples, _ = _extract_history_blocks(history)
    mode_hint = context.get("target_mode")
    pool = [
        a
        for a in archetypes
        if (pinned is not None and a["slug"] == pinned["slug"])
        or (
            a["slug"] not in blocked_slugs
            and (a["paper_band"], a["display_class"], a["accent_band"])
            not in blocked_triples
            and (mode_hint != "operate" or a["slug"] not in OPERATE_INCOMPATIBLE_SLUGS)
        )
    ]
    if len(pool) < count:
        pool = [
            a
            for a in archetypes
            if (pinned is not None and a["slug"] == pinned["slug"])
            or mode_hint != "operate"
            or a["slug"] not in OPERATE_INCOMPATIBLE_SLUGS
        ] or list(archetypes)
    pool.sort(key=lambda a: scores[a["slug"]], reverse=True)

    picked_archetypes: list[dict[str, Any]] = []

    if count <= 3:
        # Exact optimal search over top-scoring candidates per paper_band guaranteeing
        # distinct paper_band, distinct display_class, and distinct accent_band!
        by_paper: dict[str, list[dict[str, Any]]] = {"light": [], "mid": [], "dark": []}
        for cand in pool:
            by_paper[cand["paper_band"]].append(cand)
        # Fallback if a paper band was completely exhausted by synthetic history
        for band in ("light", "mid", "dark"):
            if not by_paper[band]:
                fallback_band = (
                    [
                        a
                        for a in archetypes
                        if a["paper_band"] == band
                        and a["slug"] not in blocked_slugs
                        and (
                            mode_hint != "operate"
                            or a["slug"] not in OPERATE_INCOMPATIBLE_SLUGS
                        )
                    ]
                    or [
                        a
                        for a in archetypes
                        if a["paper_band"] == band
                        and (
                            mode_hint != "operate"
                            or a["slug"] not in OPERATE_INCOMPATIBLE_SLUGS
                        )
                    ]
                    or [a for a in archetypes if a["paper_band"] == band]
                )
                fallback_band.sort(key=lambda a: scores[a["slug"]], reverse=True)
                by_paper[band] = fallback_band

        band_combos = (
            [("light", "mid", "dark")]
            if count == 3
            else [("light", "dark"), ("mid", "dark"), ("light", "mid")]
        )
        best_tuple: tuple[dict[str, Any], ...] | None = None
        best_val = -1e9

        for bands in band_combos:
            if pinned is not None and pinned["paper_band"] not in bands:
                continue
            band_lists = [
                [pinned]
                if (pinned is not None and pinned["paper_band"] == b)
                else by_paper[b][:8]
                for b in bands
            ]
            for combo in itertools.product(*band_lists):
                if len({a["display_class"] for a in combo}) < count:
                    continue
                if len({a["accent_band"] for a in combo}) < count:
                    continue
                if len({a["slug"] for a in combo}) < count:
                    continue
                val = sum(scores[a["slug"]] for a in combo)
                val += 0.25 * len({a["genre"] for a in combo})
                val += 0.25 * len({a["posture"] for a in combo})
                val += 0.20 * len({a["grid"] for a in combo})
                if val > best_val:
                    best_val = val
                    best_tuple = combo

        if best_tuple is None:
            raise DesignError(
                "Unable to find mutually orthogonal 3-axis archetype combination"
            )

        ordered = list(best_tuple)
        if pinned is not None:
            ordered.sort(key=lambda a: 0 if a["slug"] == pinned["slug"] else 1)
        picked_archetypes = ordered
    else:
        # For 4 <= count <= 10: distinct display_class, distinct accent_band, balanced paper_band rotation
        used_slugs: set[str] = set()
        used_displays: set[str] = set()
        used_accents: set[str] = set()
        paper_cycle = ("light", "mid", "dark")

        if pinned is not None:
            picked_archetypes.append(pinned)
            used_slugs.add(pinned["slug"])
            used_displays.add(pinned["display_class"])
            used_accents.add(pinned["accent_band"])

        while len(picked_archetypes) < count:
            target_paper = paper_cycle[len(picked_archetypes) % 3]
            candidates = [
                a
                for a in pool
                if a["slug"] not in used_slugs
                and a["display_class"] not in used_displays
                and a["accent_band"] not in used_accents
                and a["paper_band"] == target_paper
            ]
            if not candidates:
                candidates = [
                    a
                    for a in pool
                    if a["slug"] not in used_slugs
                    and a["display_class"] not in used_displays
                    and a["accent_band"] not in used_accents
                ]
            if not candidates:
                candidates = [
                    a
                    for a in archetypes
                    if a["slug"] not in used_slugs
                    and a["display_class"] not in used_displays
                    and a["accent_band"] not in used_accents
                ]
            if not candidates:
                raise DesignError(
                    f"Could not satisfy distinct display/accent axes for N={count}"
                )
            chosen = candidates[0]
            picked_archetypes.append(chosen)
            used_slugs.add(chosen["slug"])
            used_displays.add(chosen["display_class"])
            used_accents.add(chosen["accent_band"])

    used_macros: set[str] = set()
    used_navs: set[str] = set()
    target_mode = context.get("target_mode")
    disallowed_macros = (
        OPERATE_INCOMPATIBLE_MACROS if target_mode == "operate" else frozenset()
    )
    dealt: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for arch in picked_archetypes:
        macro = None
        for pref_id in arch.get("preferred_macrostructures", []):
            if pref_id in disallowed_macros:
                continue
            cand_m = macro_by_id.get(pref_id)
            if (
                cand_m
                and pref_id not in used_macros
                and cand_m["nav_archetype"]["id"] not in used_navs
            ):
                macro = cand_m
                break
        if macro is None:
            macro = _select_macrostructure(
                arch,
                macro_by_id,
                macrostructures,
                used_macros,
                target_mode=target_mode,
            )
        used_macros.add(macro["id"])
        used_navs.add(macro["nav_archetype"]["id"])
        dealt.append((arch, macro))

    return dealt


def _yaml_quote(val: str) -> str:
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def build_design_md_content(
    *,
    project_name: str,
    project_summary: str,
    archetype: dict[str, Any],
    macrostructure: dict[str, Any],
    status: str = "locked",
    explore_protos: list[dict[str, Any]] | None = None,
    round_num: int = 1,
) -> str:
    """Render a complete, 100% contract-lint-clean DESIGN.md document."""
    colors: dict[str, str] = archetype["colors"]
    typography: dict[str, dict[str, Any]] = archetype["typography"]
    rounded: dict[str, str] = archetype["rounded"]
    spacing: dict[str, str] = archetype["spacing"]
    motion: dict[str, dict[str, Any]] = archetype["motion"]
    grid = macrostructure.get("grid") or archetype["grid"]

    cr_surface = contrast_ratio(colors["on-surface"], colors["surface"])
    cr_sheet = contrast_ratio(colors["on-surface"], colors["surface-sheet"])
    cr_primary = contrast_ratio(colors["on-primary"], colors["primary"])

    desc_line = (
        f"{project_name} — {archetype['name']} ({archetype['triple']}) paired with "
        f"{macrostructure['name']} ({macrostructure['id']})."
    )

    fm_lines: list[str] = [
        "---",
        'version: "1.0"',
        f"name: {_yaml_quote(project_name)}",
        f"description: {_yaml_quote(desc_line)}",
        f"status: {_yaml_quote(status)}",
        "craft:",
        f"  mode: {_yaml_quote(archetype['mode'])}",
        f"  archetype: {_yaml_quote(archetype['slug'])}",
        f"  axes: {_yaml_quote(archetype['triple'])}",
        f"  genre: {_yaml_quote(archetype['genre'])}",
        f"  posture: {_yaml_quote(archetype['posture'])}",
        f"  macrostructure: {_yaml_quote(macrostructure['id'])}",
        f"  grid: {_yaml_quote(grid)}",
        '  cards_policy: "interactive-only"',
        "  motion_budget:",
        "    state_ms: [150, 200]",
        '    view_transitions: "native"',
        '    springs: "gesture-only"',
        '    scroll_fade_ins: "forbidden"',
        f"    atmosphere: {_yaml_quote(archetype['atmosphere'])}",
        "colors:",
    ]
    for c_key, c_val in colors.items():
        fm_lines.append(f"  {c_key}: {_yaml_quote(c_val)}")

    fm_lines.append("typography:")
    for role, t_spec in typography.items():
        fm_lines.append(f"  {role}:")
        for prop, p_val in t_spec.items():
            if isinstance(p_val, (int, float)) and not isinstance(p_val, bool):
                fm_lines.append(f"    {prop}: {p_val}")
            else:
                fm_lines.append(f"    {prop}: {_yaml_quote(str(p_val))}")

    fm_lines.append("rounded:")
    for r_key, r_val in rounded.items():
        fm_lines.append(f"  {r_key}: {_yaml_quote(r_val)}")

    fm_lines.append("spacing:")
    for s_key, s_val in spacing.items():
        fm_lines.append(f"  {s_key}: {_yaml_quote(s_val)}")

    fm_lines.append("motion:")
    for m_key, m_spec in motion.items():
        fm_lines.append(f"  {m_key}:")
        for prop, p_val in m_spec.items():
            fm_lines.append(f"    {prop}: {_yaml_quote(str(p_val))}")

    fm_lines.extend(
        [
            "components:",
            "  button-primary:",
            '    backgroundColor: "{colors.primary}"',
            '    textColor: "{colors.on-primary}"',
            '    typography: "{typography.ui-label}"',
            '    rounded: "{rounded.sm}"',
            '    padding: "{spacing.sm} {spacing.md}"',
            "  surface-panel:",
            '    backgroundColor: "{colors.surface-sheet}"',
            '    textColor: "{colors.on-surface}"',
            '    borderColor: "{colors.rule}"',
            '    rounded: "{rounded.none}"',
            '    padding: "{spacing.lg}"',
            "  interactive-row:",
            '    backgroundColor: "{colors.surface-low}"',
            '    textColor: "{colors.on-surface}"',
            '    borderColor: "{colors.rule-strong}"',
            '    rounded: "{rounded.none}"',
            '    padding: "{spacing.md}"',
            "---",
        ]
    )

    explore_banner = ""
    if status == "exploring" and explore_protos:
        proto_bullets = "\n".join(
            f'- **Route `{p["route"]}` (`[data-proto="{p["index"]}"]`):** '
            f"**{p['archetype_name']}** (`{p['archetype']}`, `{p['triple']}`) × "
            f"**{p['macrostructure_name']}** (`{p['macrostructure']}`, grid `{p['grid']}`). "
            + (
                f"Scoped stylesheet: `{p['tokens_css']}`."
                if p.get("tokens_css")
                else f"Native theme: `{p['native_themes']['swiftui']}`."
            )
            for p in explore_protos
        )
        explore_banner = (
            f"\n\n### Active Evolutionary Exploration (Round {round_num})\n\n"
            f"Status is currently `exploring`. Build live routes wired to real application state and real copy:\n\n"
            f"{proto_bullets}\n\n"
            f"Narrow with `agent-do design init --branch <IDX>` or promote survivor with `agent-do design init --lock <IDX>`."
        )

    color_docs = "\n".join(
        f"- `{c_key}` (`{c_val}`): bound to `var(--color-{c_key})`."
        for c_key, c_val in colors.items()
    )

    typo_docs = "\n".join(
        f"- `{role}`: `{t_spec['fontFamily']}` at `{t_spec['fontSize']}` "
        f"(weight `{t_spec.get('fontWeight', 400)}`, leading `{t_spec.get('lineHeight', 1.5)}`"
        + (
            f", tracking `{t_spec['letterSpacing']}`"
            if "letterSpacing" in t_spec
            else ""
        )
        + (
            f", variation `{t_spec['fontVariation']}`"
            if "fontVariation" in t_spec
            else ""
        )
        + (f", feature `{t_spec['fontFeature']}`" if "fontFeature" in t_spec else "")
        + ")."
        for role, t_spec in typography.items()
    )

    section_seq_docs = "\n".join(
        f"{idx}. **{slot['slot']}** — {slot['layout']}. *{slot['rule']}*"
        for idx, slot in enumerate(macrostructure["section_sequence"], start=1)
    )

    spacing_docs = ", ".join(
        f"`{s_key}` (`{s_val}`)" for s_key, s_val in spacing.items()
    )
    rounded_docs = ", ".join(
        f"`{r_key}` (`{r_val}`)" for r_key, r_val in rounded.items()
    )
    motion_docs = "\n".join(
        f"- `{m_key}`: duration `{m_spec['duration']}`, delay `{m_spec['delay']}`, curve `{m_spec['timingFunction']}`."
        for m_key, m_spec in motion.items()
    )

    nav_arch = macrostructure["nav_archetype"]
    foot_arch = macrostructure["footer_archetype"]

    markdown_body = f"""
# {project_name} — Design System Contract

## Overview

**Material Archetype:** `{archetype["slug"]}` — *{archetype["name"]}* (`{archetype["genre"]}`, `{archetype["posture"]}` posture, axes `{archetype["triple"]}`).

{archetype["rationale"]}

**Domain Focus:** {project_summary}{explore_banner}

## Colors

All colors use perceptual OKLCH coordinates compiled into `.design/tokens.css`. Never write raw hex literals in components.

- **Measured Contrast:** `on-surface` against `surface` achieves **{cr_surface:.2f}:1** (`surface-sheet` **{cr_sheet:.2f}:1**); `on-primary` against `primary` achieves **{cr_primary:.2f}:1** (WCAG AA floor 4.50:1).
{color_docs}

## Typography

Optical hierarchy pairs `{typography["headline-display"]["fontFamily"]}` with `{typography["body-md"]["fontFamily"]}` and tabular `{typography["data-numeral"]["fontFamily"]}` figures (`'tnum' 1`). Display-to-body ratio exceeds 2.4x at desktop viewports.

{typo_docs}

## Layout

**Macrostructure:** `{macrostructure["id"]}` (*{macrostructure["name"]}*) on `{grid}` architecture.
- **Navigation Chrome (`{nav_arch["id"]}`):** {nav_arch["description"]}
- **Footer Chrome (`{foot_arch["id"]}`):** {foot_arch["description"]}
- **Spacing Scale:** {spacing_docs}.
- **Anti-Collapse Law:** {macrostructure["anti_collapse_law"]}

### Section Blueprint

{section_seq_docs}

## Elevation & Depth

Hierarchy relies on tonal OKLCH stock shifts (`surface` to `surface-low` and `surface-sheet`) separated by `1px` `rule` and `2px` `rule-strong` hairlines. Drop-shadow card stacks, radial background glows, and blurred glass panels are prohibited.

## Shapes

Corner geometry follows physical substrate cuts: {rounded_docs}. Static reading and data regions remain flush (`none`); interactive controls use `sm` or `md`, reserving `pill` strictly for compact filter toggles or status tags.

## Motion & Micro-interaction

State feedback executes within `150ms` to `200ms` on specific properties (`background-color`, `border-color`, `color`, `opacity`, `transform`). Route and tab swaps invoke `document.startViewTransition` when supported. Scroll-triggered fade-ins (`scroll_fade_ins: forbidden`) and non-gesture springs (`springs: gesture-only`) are banned.

{motion_docs}

## Voice & Content Strategy

- **Category & Buyer Anchor:** {project_summary} Screen 1 names the exact product category, target operator or buyer, and one concrete verifiable operational fact above the `1280x800` fold.
- **Heading & Control Grammar:** Write concrete noun headings describing the artifact or state on screen. Label action buttons with direct `Verb + Object` imperatives (for example, `Export Ledger`, `Run Audit`, `Inspect Schema`).
- **Evidence Discipline:** Present counts, latencies, prices, and dates using `data-numeral` tabular figures with explicit units. Mark any illustrative schedule or sample rate with `data-assumed="true"` rather than inventing customer quotes or vanity percentages. Keep screen-1 prose under 75 words outside live product UI.

## Components

- `button-primary`: High-contrast primary commitment trigger (`primary` ground, `on-primary` label, `ui-label` type, `sm` corner cut).
- `surface-panel`: Flush structural sheet (`surface-sheet` ground, `1px` `rule` border, `lg` internal rhythm).
- `interactive-row`: Focusable and clickable list or ledger row (`surface-low` active state, `rule-strong` focus indicator).
- **Interactive-Only Card Policy:** Under `cards_policy: interactive-only`, boxed containers with borders and padding are reserved exclusively for interactive `<button>`, `<a>`, `[role="tab"]`, `[role="option"]`, or draggable targets.

## Do's and Don'ts

- **Do** import `.design/tokens.css` and reference `var(--color-*)`, `var(--font-*)`, `var(--space-*)`, and `var(--radius-*)` everywhere.
- **Do** separate static sections with `1px solid var(--color-rule)`, `70/30` or 12-column grid asymmetry, and `.surface-shift` tonal bands.
- **Do** verify responsive geometry across `375px`, `768px`, and `1440px` (`100dvh` instead of `100vh`, `overflow-x: clip`, max container `1920px`).
- **Don't** render three equal static feature boxes, eyebrow pill badges above `<h1>`, or a single italic word inside a roman display heading.
- **Don't** write `transition: all`, animate `width`/`height`/`top`/`left`, or hide content at rest behind `IntersectionObserver` scroll reveals.
"""
    return "\n".join(fm_lines) + "\n" + markdown_body.lstrip("\n")


def _build_proto_record(
    *,
    index: int,
    round_num: int,
    project_name: str,
    project_summary: str,
    archetype: dict[str, Any],
    macrostructure: dict[str, Any],
    mutation_note: str | None = None,
) -> tuple[dict[str, Any], str]:
    md_text = build_design_md_content(
        project_name=project_name,
        project_summary=project_summary,
        archetype=archetype,
        macrostructure=macrostructure,
        status="locked",
        round_num=round_num,
    )
    parsed_spec = parse_design_md(md_text)
    scoped_css = compile_tokens_css(
        parsed_spec,
        scope=f'[data-proto="{index}"]',
        include_theme=False,
        include_helpers=(index == 1),
    )
    rel_css = f".design/protos/proto-{index}.tokens.css"
    record: dict[str, Any] = {
        "index": index,
        "round": round_num,
        "route": f"/proto-{index}",
        "scope_selector": f'[data-proto="{index}"]',
        "project_name": project_name,
        "project_summary": project_summary,
        "archetype": archetype["slug"],
        "archetype_name": archetype["name"],
        "genre": archetype["genre"],
        "posture": archetype["posture"],
        "paper_band": archetype["paper_band"],
        "display_class": archetype["display_class"],
        "accent_band": archetype["accent_band"],
        "triple": archetype["triple"],
        "macrostructure": macrostructure["id"],
        "macrostructure_name": macrostructure["name"],
        "grid": macrostructure.get("grid") or archetype["grid"],
        "nav_archetype": macrostructure["nav_archetype"],
        "footer_archetype": macrostructure["footer_archetype"],
        "section_sequence": macrostructure["section_sequence"],
        "anti_collapse_law": macrostructure["anti_collapse_law"],
        "tokens_css": rel_css,
        "archetype_data": archetype,
        "macrostructure_data": macrostructure,
    }
    if mutation_note:
        record["mutation"] = mutation_note
    return record, scoped_css


def _mutate_survivor_for_branch(
    survivor: dict[str, Any],
    catalog: dict[str, Any],
) -> list[tuple[dict[str, Any], dict[str, Any], str]]:
    """Create 3 fine-grained structural & typographic-proportion mutations preserving survivor material."""
    base_arch = copy.deepcopy(survivor["archetype_data"])
    base_macro = copy.deepcopy(survivor["macrostructure_data"])
    macrostructures: list[dict[str, Any]] = catalog["macrostructures"]
    macro_by_id = {m["id"]: m for m in macrostructures}

    used_macros: set[str] = {base_macro["id"]}

    # Pick 2 distinct sibling macrostructures compatible with the survivor's craft mode
    sibling_macros: list[dict[str, Any]] = []
    for pref_id in base_arch.get("preferred_macrostructures", []):
        if pref_id in macro_by_id and pref_id not in used_macros:
            sibling_macros.append(copy.deepcopy(macro_by_id[pref_id]))
            used_macros.add(pref_id)
            if len(sibling_macros) == 2:
                break
    for macro in macrostructures:
        if len(sibling_macros) == 2:
            break
        if macro["id"] not in used_macros and base_arch["mode"] in macro.get(
            "modes", []
        ):
            sibling_macros.append(copy.deepcopy(macro))
            used_macros.add(macro["id"])
    for macro in macrostructures:
        if len(sibling_macros) == 2:
            break
        if macro["id"] not in used_macros:
            sibling_macros.append(copy.deepcopy(macro))
            used_macros.add(macro["id"])

    all_grids = [
        "12-col-swiss",
        "70-30-asymmetric",
        "split-diptych",
        "index-rail",
        "workbench-panes",
    ]
    g1 = base_macro.get("grid") or base_arch["grid"]
    other_grids = [g for g in all_grids if g != g1]

    # Branch 1: Anchor material + tightened monumental display scale
    arch_1 = copy.deepcopy(base_arch)
    macro_1 = copy.deepcopy(base_macro)
    macro_1["grid"] = g1
    arch_1["grid"] = g1
    arch_1["typography"]["headline-display"]["fontSize"] = (
        "clamp(2.75rem, 5.4vw, 5.0rem)"
    )
    arch_1["typography"]["headline-display"]["lineHeight"] = 0.94

    # Branch 2: Compact density + orthogonal asymmetric grid + sibling macrostructure #1
    arch_2 = copy.deepcopy(base_arch)
    macro_2 = sibling_macros[0]
    g2 = macro_2.get("grid") if macro_2.get("grid") != g1 else other_grids[0]
    macro_2["grid"] = g2
    arch_2["grid"] = g2
    arch_2["spacing"] = {
        "xs": "4px",
        "sm": "8px",
        "md": "14px",
        "lg": "24px",
        "xl": "48px",
        "2xl": "80px",
    }
    arch_2["typography"]["headline-display"]["fontSize"] = (
        "clamp(2.15rem, 4.1vw, 3.8rem)"
    )
    arch_2["typography"]["headline-section"]["fontSize"] = (
        "clamp(1.55rem, 2.5vw, 2.3rem)"
    )

    # Branch 3: Sheet-elevated surface hierarchy + airy editorial rhythm + sibling macrostructure #2
    arch_3 = copy.deepcopy(base_arch)
    macro_3 = sibling_macros[1]
    g3_candidates = [g for g in all_grids if g not in {g1, g2}]
    g3 = (
        macro_3.get("grid") if macro_3.get("grid") not in {g1, g2} else g3_candidates[0]
    )
    macro_3["grid"] = g3
    arch_3["grid"] = g3
    # Swap surface <-> surface-sheet when contrast remains >= 4.5:1 (all 50 archetypes verify >= 7.9:1!)
    orig_surface = arch_3["colors"]["surface"]
    orig_sheet = arch_3["colors"]["surface-sheet"]
    if contrast_ratio(arch_3["colors"]["on-surface"], orig_sheet) >= 4.5:
        arch_3["colors"]["surface"] = orig_sheet
        arch_3["colors"]["surface-sheet"] = orig_surface
    arch_3["spacing"] = {
        "xs": "4px",
        "sm": "10px",
        "md": "18px",
        "lg": "36px",
        "xl": "72px",
        "2xl": "112px",
    }
    arch_3["typography"]["body-md"]["lineHeight"] = 1.64

    return [
        (arch_1, macro_1, f"Monumental display scale on {g1} ({macro_1['id']})"),
        (arch_2, macro_2, f"Compact operational density on {g2} ({macro_2['id']})"),
        (
            arch_3,
            macro_3,
            f"Elevated sheet ground & airy rhythm on {g3} ({macro_3['id']})",
        ),
    ]


def _assert_contained_non_symlink(resolved_root: Path, candidate: Path) -> Path:
    """Ensure `candidate` and every path component beneath `resolved_root` is a non-symlink strictly inside `resolved_root`."""
    try:
        rel_parts = candidate.relative_to(resolved_root).parts
    except ValueError as exc:
        raise DesignError(
            f"Refusing prototype cleanup outside target directory: {candidate}"
        ) from exc
    if not rel_parts:
        raise DesignError(f"Refusing to delete target root directory: {candidate}")

    cursor = resolved_root
    for part in rel_parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise DesignError(
                f"Refusing to delete symlinked prototype path '{cursor.relative_to(resolved_root).as_posix()}'"
            )

    resolved_candidate = candidate.resolve()
    if resolved_candidate == resolved_root or not resolved_candidate.is_relative_to(
        resolved_root
    ):
        raise DesignError(
            f"Refusing prototype cleanup outside target directory: {candidate}"
        )
    return resolved_candidate


def _is_safe_proto_artifact(file_path: Path) -> bool:
    name = file_path.name
    if name.startswith("."):
        return False
    return file_path.suffix.lower() in SAFE_PROTO_TREE_EXTENSIONS


def _check_git_dirty_non_proto(resolved_root: Path, dir_candidate: Path) -> None:
    """If inside a git worktree, refuse deleting `dir_candidate` when git reports dirty/untracked non-prototype files."""
    if shutil.which("git") is None:
        return
    try:
        top_proc = subprocess.run(
            ["git", "-C", str(resolved_root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if top_proc.returncode != 0:
        return

    try:
        status_proc = subprocess.run(
            [
                "git",
                "-C",
                str(resolved_root),
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                str(dir_candidate),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if status_proc.returncode != 0:
        return

    git_top = Path(top_proc.stdout.strip()).resolve()
    for raw_line in status_proc.stdout.splitlines():
        if len(raw_line) < 4:
            continue
        rel_git_path = raw_line[3:].strip()
        if " -> " in rel_git_path:
            rel_git_path = rel_git_path.split(" -> ", 1)[1].strip()
        rel_git_path = rel_git_path.strip('"')
        reported = git_top / rel_git_path
        if not _is_safe_proto_artifact(reported):
            raise DesignError(
                f"Refusing to delete '{dir_candidate.relative_to(resolved_root).as_posix()}': "
                f"git reports untracked or modified non-prototype file '{rel_git_path}'"
            )


def _plan_losing_proto_cleanup(
    target_dir: Path,
    winner_idx: int,
    candidate_indices: set[int],
) -> list[tuple[str, Path, bool]]:
    """Validate and plan losing prototype deletions (`(rel_posix, path, is_dir)`) before any state mutation."""
    resolved_root = target_dir.resolve()
    discovered_indices = set(candidate_indices)

    for rel_root in ROUTE_ROOT_CANDIDATES:
        route_root = resolved_root / rel_root
        if route_root.is_symlink() or not route_root.is_dir():
            continue
        for child in route_root.iterdir():
            m_dir = re.fullmatch(r"proto-(\d+)", child.name)
            if m_dir:
                discovered_indices.add(int(m_dir.group(1)))
                continue
            for ext in ROUTE_FILE_EXTENSIONS:
                if child.name.endswith(ext):
                    stem = child.name[: -len(ext)]
                    m_file = re.fullmatch(r"proto-(\d+)", stem)
                    if m_file:
                        discovered_indices.add(int(m_file.group(1)))

    for rel_root in SWIFT_PROTO_ROOTS:
        route_root = resolved_root / rel_root
        if route_root.is_symlink() or not route_root.is_dir():
            continue
        for child in route_root.iterdir():
            match = re.fullmatch(r"Proto([1-9]\d*)View\.swift", child.name)
            if match:
                discovered_indices.add(int(match.group(1)))

    losers = sorted(k for k in discovered_indices if k != winner_idx)
    plan: list[tuple[str, Path, bool]] = []
    seen_rels: set[str] = set()

    for k in losers:
        for rel_root in SWIFT_PROTO_ROOTS:
            candidate = resolved_root / rel_root / f"Proto{k}View.swift"
            if candidate.exists() or candidate.is_symlink():
                _assert_contained_non_symlink(resolved_root, candidate)
                if candidate.is_file():
                    plan.append(
                        (
                            candidate.relative_to(resolved_root).as_posix(),
                            candidate,
                            False,
                        )
                    )
        for rel_root in ROUTE_ROOT_CANDIDATES:
            route_root = resolved_root / rel_root
            if not route_root.exists() and not route_root.is_symlink():
                continue
            dir_candidate = route_root / f"proto-{k}"
            if dir_candidate.exists() or dir_candidate.is_symlink():
                _assert_contained_non_symlink(resolved_root, dir_candidate)
                if dir_candidate.is_dir():
                    for walk_root, subdirs, files in os.walk(
                        dir_candidate, followlinks=False
                    ):
                        walk_path = Path(walk_root)
                        for dname in subdirs:
                            sub_p = walk_path / dname
                            _assert_contained_non_symlink(resolved_root, sub_p)
                        for fname in files:
                            file_p = walk_path / fname
                            _assert_contained_non_symlink(resolved_root, file_p)
                            if not _is_safe_proto_artifact(file_p):
                                rel_bad = file_p.relative_to(resolved_root).as_posix()
                                raise DesignError(
                                    f"Refusing to delete '{dir_candidate.relative_to(resolved_root).as_posix()}': "
                                    f"contains non-prototype file '{rel_bad}'"
                                )
                    _check_git_dirty_non_proto(resolved_root, dir_candidate)
                    rel_str = dir_candidate.relative_to(resolved_root).as_posix()
                    if rel_str not in seen_rels:
                        seen_rels.add(rel_str)
                        plan.append((rel_str, dir_candidate, True))

            for ext in ROUTE_FILE_EXTENSIONS:
                file_candidate = route_root / f"proto-{k}{ext}"
                if file_candidate.exists() or file_candidate.is_symlink():
                    _assert_contained_non_symlink(resolved_root, file_candidate)
                    if file_candidate.is_file():
                        rel_str = file_candidate.relative_to(resolved_root).as_posix()
                        if rel_str not in seen_rels:
                            seen_rels.add(rel_str)
                            plan.append((rel_str, file_candidate, False))

    protos_meta_dir = resolved_root / ".design" / "protos"
    if protos_meta_dir.exists() or protos_meta_dir.is_symlink():
        _assert_contained_non_symlink(resolved_root, protos_meta_dir)
        if protos_meta_dir.is_dir():
            for walk_root, subdirs, files in os.walk(
                protos_meta_dir, followlinks=False
            ):
                walk_path = Path(walk_root)
                for dname in subdirs:
                    _assert_contained_non_symlink(resolved_root, walk_path / dname)
                for fname in files:
                    file_p = walk_path / fname
                    _assert_contained_non_symlink(resolved_root, file_p)
                    if not re.fullmatch(r"proto-\d+\.(?:json|tokens\.css)", fname):
                        rel_bad = file_p.relative_to(resolved_root).as_posix()
                        raise DesignError(
                            f"Refusing to delete '.design/protos': unexpected non-prototype file '{rel_bad}'"
                        )
            plan.append((".design/protos", protos_meta_dir, True))

    return plan


def _cleanup_losing_proto_routes(
    target_dir: Path,
    winner_idx: int,
    candidate_indices: set[int],
    *,
    prevalidated_plan: list[tuple[str, Path, bool]] | None = None,
) -> list[str]:
    """Delete validated losing prototype route directories and files inside target_dir while keeping winner_idx intact."""
    plan = (
        prevalidated_plan
        if prevalidated_plan is not None
        else _plan_losing_proto_cleanup(target_dir, winner_idx, candidate_indices)
    )
    deleted: list[str] = []
    for rel_str, candidate_path, is_dir in plan:
        if is_dir and candidate_path.is_dir():
            shutil.rmtree(candidate_path)
            deleted.append(rel_str)
        elif not is_dir and candidate_path.is_file():
            candidate_path.unlink()
            deleted.append(rel_str)
    return deleted


def _run_lint_mode(target_dir: Path, as_json: bool) -> int:
    design_path = target_dir / "DESIGN.md"
    findings = lint_design_md(design_path)
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    valid = len(errors) == 0

    if as_json:
        print(
            json.dumps(
                {
                    "success": valid,
                    "mode": "lint",
                    "path": str(design_path),
                    "valid": valid,
                    "error_count": len(errors),
                    "warning_count": len(warnings),
                    "findings": findings,
                },
                indent=2,
            )
        )
    else:
        status_word = "PASS" if valid else "FAIL"
        print(
            f"DESIGN.md lint {status_word} ({design_path}) — "
            f"{len(errors)} error(s), {len(warnings)} warning(s)"
        )
        for item in findings:
            loc = f" [{item['path']}]" if item.get("path") else ""
            print(
                f"  - [{item['severity'].upper()}] {item['rule']}{loc}: {item['message']}"
            )

    return 0 if valid else 1


def _compile_token_artifacts(
    target_dir: Path,
    spec: dict[str, Any],
    targets: list[str],
    *,
    proto_tokens: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Compile all requested formats before writing any token artifact."""
    if proto_tokens is None and spec.get("status") == "exploring":
        proto_tokens = []
        records = sorted(
            (target_dir / ".design" / "protos").glob("proto-*.json"),
            key=lambda path: int(path.stem.split("-")[-1]),
        )
        for path in records:
            record = json.loads(path.read_text(encoding="utf-8"))
            proto_tokens.append(record["archetype_data"])
        if not proto_tokens:
            raise DesignError(
                "Exploring DESIGN.md requires its prototype records before compilation"
            )
    artifacts: dict[str, str] = {}
    if "web" in targets or "rn" in targets:
        artifacts["tokens.css"] = compile_tokens_css(spec)
    if "rn" in targets:
        artifacts["tokens.ts"] = compile_tokens_rn(spec, proto_tokens=proto_tokens)
    if "swiftui" in targets:
        artifacts["DesignTokens.swift"] = compile_tokens_swiftui(
            spec, proto_tokens=proto_tokens
        )
    output_dir = target_dir / ".design"
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, content in artifacts.items():
        (output_dir / name).write_text(content, encoding="utf-8")
    return [str(output_dir / name) for name in artifacts]


def _token_result_fields(
    target_dir: Path, targets: list[str], compiled_files: list[str]
) -> dict[str, Any]:
    return {
        "targets": targets,
        "compiled_files": compiled_files,
        "tokens_css": str(target_dir / ".design" / "tokens.css")
        if {"web", "rn"}.intersection(targets)
        else None,
    }


def _write_explore_bundle(
    *,
    target_dir: Path,
    project_name: str,
    project_summary: str,
    proto_tuples: list[tuple[dict[str, Any], dict[str, Any], str | None]],
    round_num: int,
    targets: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    protos_dir = target_dir / ".design" / "protos"
    if protos_dir.is_dir():
        shutil.rmtree(protos_dir)
    protos_dir.mkdir(parents=True, exist_ok=True)

    proto_summaries: list[dict[str, Any]] = []
    scoped_files: list[str] = []
    for idx, (arch, macro, mutation_note) in enumerate(proto_tuples, start=1):
        record, scoped_css = _build_proto_record(
            index=idx,
            round_num=round_num,
            project_name=project_name,
            project_summary=project_summary,
            archetype=arch,
            macrostructure=macro,
            mutation_note=mutation_note,
        )
        record["native_themes"] = {}
        if "rn" in targets:
            record["native_themes"]["rn"] = f"protoThemes[{idx}]"
        if "swiftui" in targets:
            record["native_themes"]["swiftui"] = f"DesignTokens.ProtoThemes.Proto{idx}"
        if not {"web", "rn"}.intersection(targets):
            record["tokens_css"] = None
        (protos_dir / f"proto-{idx}.json").write_text(
            json.dumps(record, indent=2) + "\n",
            encoding="utf-8",
        )
        if "web" in targets or "rn" in targets:
            scoped_path = protos_dir / f"proto-{idx}.tokens.css"
            scoped_path.write_text(scoped_css, encoding="utf-8")
            scoped_files.append(str(scoped_path))
        summary_entry = {
            k: v
            for k, v in record.items()
            if k not in ("archetype_data", "macrostructure_data")
        }
        proto_summaries.append(summary_entry)

    lead_arch, lead_macro, _ = proto_tuples[0]
    root_md = build_design_md_content(
        project_name=project_name,
        project_summary=project_summary,
        archetype=lead_arch,
        macrostructure=lead_macro,
        status="exploring",
        explore_protos=proto_summaries,
        round_num=round_num,
    )
    design_path = target_dir / "DESIGN.md"
    design_path.write_text(root_md, encoding="utf-8")

    spec = load_design_md(design_path)
    compiled_files = _compile_token_artifacts(
        target_dir, spec, targets, proto_tokens=[arch for arch, _, _ in proto_tuples]
    )

    errors = [f for f in lint_design_md(design_path) if f["severity"] == "error"]
    if errors:
        raise DesignError(
            f"Generated exploring DESIGN.md failed lint: {errors[0]['message']}"
        )

    return proto_summaries, compiled_files + scoped_files


def run_init(args: argparse.Namespace) -> int:
    """Execute `agent-do design init` across lint, default lock, explore, branch, and lock gears."""
    target_dir = Path(getattr(args, "dir", Path(".")))
    as_json = bool(getattr(args, "json", False))
    lint_only = bool(getattr(args, "lint", False))
    explore_n: int | None = getattr(args, "explore", None)
    branch_idx: int | None = getattr(args, "branch", None)
    lock_idx: int | None = getattr(args, "lock", None)
    explicit_archetype: str | None = getattr(args, "archetype", None)
    mode_override: str | None = getattr(args, "mode", None)
    brief_override: str | None = getattr(args, "brief", None)
    target = getattr(args, "target", None) or "auto"
    if target not in {"auto", "web", "rn", "swiftui", "all"}:
        raise DesignError(f"Unknown design target: {target!r}")
    targets = (
        detect_project_targets(target_dir)
        if target == "auto"
        else ["web", "rn", "swiftui"]
        if target == "all"
        else [target]
    )

    if lint_only:
        return _run_lint_mode(target_dir, as_json)

    if not target_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)
    if not target_dir.is_dir():
        raise DesignError(f"Target path is not a directory: {target_dir}")

    catalog = load_catalog()
    context = discover_project_context(
        target_dir,
        mode_override=mode_override,
        brief_override=brief_override,
    )

    # Gear 1a: --explore N
    if explore_n is not None:
        history = load_design_history()
        dealt = deal_orthogonal_briefs(
            catalog,
            context,
            history,
            explore_n,
            explicit_slug=explicit_archetype,
        )
        proto_tuples = [(arch, macro, None) for arch, macro in dealt]
        proto_summaries, compiled_files = _write_explore_bundle(
            target_dir=target_dir,
            project_name=context["name"],
            project_summary=context["summary"],
            proto_tuples=proto_tuples,
            round_num=1,
            targets=targets,
        )
        append_design_history(
            [
                {
                    "slug": p["archetype"],
                    "triple": p["triple"],
                    "paper_band": p["paper_band"],
                    "display_class": p["display_class"],
                    "accent_band": p["accent_band"],
                    "macrostructure": p["macrostructure"],
                    "mode": "explore",
                    "dir": str(target_dir.resolve()),
                }
                for p in proto_summaries
            ]
        )

        instructions = [
            f'1. Import `.design/tokens.css` globally and wrap each prototype route root with `data-proto="1..{explore_n}"` importing `.design/protos/proto-<K>.tokens.css`.',
            f"2. Build live routes {', '.join(p['route'] for p in proto_summaries)} in the app router using real domain copy and each brief's `section_sequence` + `grid`.",
            "3. Inspect side-by-side via `agent-do design canvas <url>`, then narrow with `agent-do design init --branch <IDX>` or lock winner with `agent-do design init --lock <IDX>`.",
        ]
        if "rn" in targets or "swiftui" in targets:
            imports = []
            if "rn" in targets:
                imports.append(
                    "Import protoThemes from `.design/tokens.ts` and use protoThemes[1..N] in each Expo Router screen"
                )
            if "swiftui" in targets:
                imports.append(
                    "Add `.design/DesignTokens.swift` to the app target and use DesignTokens.ProtoThemes.Proto1..N in each SwiftUI view"
                )
            if "web" in targets:
                imports.append(
                    "Use `.design/tokens.css` and scoped prototype stylesheets for web routes"
                )
            instructions[0] = "1. " + "; ".join(imports) + "."

        if as_json:
            print(
                json.dumps(
                    {
                        "success": True,
                        "mode": "explore",
                        "status": "exploring",
                        "round": 1,
                        "count": explore_n,
                        "design_md": str(target_dir / "DESIGN.md"),
                        **_token_result_fields(target_dir, targets, compiled_files),
                        "prototypes": proto_summaries,
                        "instructions": instructions,
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"Dealt {explore_n} mutually orthogonal prototype briefs (status: exploring):"
            )
            for p in proto_summaries:
                print(
                    f"  {p['route']} [{p['scope_selector']}]: {p['archetype']} ({p['triple']}) "
                    f"x {p['macrostructure']} [grid: {p['grid']}] -> {p['tokens_css'] or p['native_themes']}"
                )
            print("\nNext steps:")
            for step in instructions:
                print(f"  {step}")
        return 0

    # Gear 1b: --branch IDX
    if branch_idx is not None:
        survivor_path = target_dir / ".design" / "protos" / f"proto-{branch_idx}.json"
        if not survivor_path.is_file():
            raise DesignError(
                f"Cannot branch prototype {branch_idx}: missing {survivor_path}. "
                f"Run `agent-do design init --explore 3` first."
            )
        survivor = json.loads(survivor_path.read_text(encoding="utf-8"))
        next_round = int(survivor.get("round", 1)) + 1
        proj_name = survivor.get("project_name") or context["name"]
        proj_summary = survivor.get("project_summary") or context["summary"]

        mutations = _mutate_survivor_for_branch(survivor, catalog)
        proto_summaries, compiled_files = _write_explore_bundle(
            target_dir=target_dir,
            project_name=proj_name,
            project_summary=proj_summary,
            proto_tuples=[(a, m, note) for a, m, note in mutations],
            round_num=next_round,
            targets=targets,
        )
        instructions = [
            f"1. Update `/proto-1..3` to reflect Round {next_round} structural/proportion mutations around `{survivor['archetype']}`.",
            "2. Lock the final winner with `agent-do design init --lock <1..3>`.",
        ]
        if as_json:
            print(
                json.dumps(
                    {
                        "success": True,
                        "mode": "branch",
                        "status": "exploring",
                        "round": next_round,
                        "branched_from": branch_idx,
                        **_token_result_fields(target_dir, targets, compiled_files),
                        "archetype": survivor["archetype"],
                        "design_md": str(target_dir / "DESIGN.md"),
                        "prototypes": proto_summaries,
                        "instructions": instructions,
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"Branched Round {next_round} from /proto-{branch_idx} "
                f"(preserving material archetype '{survivor['archetype']}'):"
            )
            for p in proto_summaries:
                print(
                    f"  {p['route']}: {p['macrostructure']} [grid: {p['grid']}] — {p.get('mutation', '')}"
                )
        return 0

    # Gear 1c: --lock IDX
    if lock_idx is not None:
        protos_dir = target_dir / ".design" / "protos"
        survivor_path = protos_dir / f"proto-{lock_idx}.json"
        if not survivor_path.is_file():
            raise DesignError(
                f"Cannot lock prototype {lock_idx}: missing {survivor_path}. "
                f"Run `agent-do design init --explore 3` first."
            )
        candidate_indices: set[int] = set()
        for p_file in protos_dir.glob("proto-*.json"):
            m = re.fullmatch(r"proto-(\d+)\.json", p_file.name)
            if m:
                candidate_indices.add(int(m.group(1)))

        cleanup_plan = _plan_losing_proto_cleanup(
            target_dir, lock_idx, candidate_indices
        )

        survivor = json.loads(survivor_path.read_text(encoding="utf-8"))
        proj_name = survivor.get("project_name") or context["name"]
        proj_summary = survivor.get("project_summary") or context["summary"]
        win_arch = survivor["archetype_data"]
        win_macro = survivor["macrostructure_data"]

        locked_md = build_design_md_content(
            project_name=proj_name,
            project_summary=proj_summary,
            archetype=win_arch,
            macrostructure=win_macro,
            status="locked",
        )
        design_path = target_dir / "DESIGN.md"
        design_path.write_text(locked_md, encoding="utf-8")

        findings = lint_design_md(design_path)
        errors = [f for f in findings if f["severity"] == "error"]
        if errors:
            raise DesignError(
                f"Locked DESIGN.md failed lint validation ({len(errors)} errors): {errors[0]['message']}"
            )

        spec = load_design_md(design_path, strict_yaml=True)
        compiled_files = _compile_token_artifacts(target_dir, spec, targets)

        deleted_routes = _cleanup_losing_proto_routes(
            target_dir,
            lock_idx,
            candidate_indices,
            prevalidated_plan=cleanup_plan,
        )

        append_design_history(
            [
                {
                    "slug": win_arch["slug"],
                    "triple": win_arch["triple"],
                    "paper_band": win_arch["paper_band"],
                    "display_class": win_arch["display_class"],
                    "accent_band": win_arch["accent_band"],
                    "macrostructure": win_macro["id"],
                    "mode": "locked",
                    "dir": str(target_dir.resolve()),
                }
            ]
        )

        if as_json:
            print(
                json.dumps(
                    {
                        "success": True,
                        "mode": "lock",
                        "status": "locked",
                        "locked_proto": lock_idx,
                        "archetype": win_arch["slug"],
                        "triple": win_arch["triple"],
                        "macrostructure": win_macro["id"],
                        "grid": win_macro.get("grid") or win_arch["grid"],
                        "design_md": str(design_path),
                        **_token_result_fields(target_dir, targets, compiled_files),
                        "deleted": deleted_routes,
                        "lint_errors": 0,
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"Locked /proto-{lock_idx} -> DESIGN.md ({win_arch['slug']} / {win_macro['id']}, status: locked)"
            )
            print(f"  Tokens compiled: {', '.join(compiled_files)}")
            if deleted_routes:
                print(f"  Cleaned losing artifacts: {', '.join(deleted_routes)}")
        return 0

    # Gear 2: Default `agent-do design init [--archetype SLUG]`
    design_path = target_dir / "DESIGN.md"

    if (
        design_path.is_file()
        and explicit_archetype is None
        and mode_override is None
        and brief_override is None
    ):
        findings = lint_design_md(design_path)
        errors = [f for f in findings if f["severity"] == "error"]
        if errors:
            if as_json:
                print(
                    json.dumps(
                        {
                            "success": False,
                            "mode": "compile-existing",
                            "path": str(design_path),
                            "error_count": len(errors),
                            "findings": findings,
                        },
                        indent=2,
                    )
                )
            else:
                print(
                    f"Existing DESIGN.md has {len(errors)} lint error(s); fix before compiling tokens:",
                    file=sys.stderr,
                )
                for err in errors:
                    print(f"  - [{err['rule']}] {err['message']}", file=sys.stderr)
            return 1

        spec = load_design_md(design_path, strict_yaml=True)
        compiled_files = _compile_token_artifacts(target_dir, spec, targets)
        craft = spec.get("craft", {})
        if as_json:
            print(
                json.dumps(
                    {
                        "success": True,
                        "mode": "compile-existing",
                        "status": spec.get("status", "locked"),
                        "archetype": craft.get("archetype", "custom"),
                        "design_md": str(design_path),
                        **_token_result_fields(target_dir, targets, compiled_files),
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"Compiled tokens from existing DESIGN.md -> {', '.join(compiled_files)}"
            )
        return 0

    history = load_design_history()
    chosen_arch, chosen_macro = deal_single_brief(
        catalog,
        context,
        history,
        explicit_slug=explicit_archetype,
    )
    md_content = build_design_md_content(
        project_name=context["name"],
        project_summary=context["summary"],
        archetype=chosen_arch,
        macrostructure=chosen_macro,
        status="locked",
    )
    design_path.write_text(md_content, encoding="utf-8")

    findings = lint_design_md(design_path)
    errors = [f for f in findings if f["severity"] == "error"]
    if errors:
        raise DesignError(f"Generated DESIGN.md failed lint: {errors[0]['message']}")

    spec = load_design_md(design_path)
    compiled_files = _compile_token_artifacts(target_dir, spec, targets)

    append_design_history(
        [
            {
                "slug": chosen_arch["slug"],
                "triple": chosen_arch["triple"],
                "paper_band": chosen_arch["paper_band"],
                "display_class": chosen_arch["display_class"],
                "accent_band": chosen_arch["accent_band"],
                "macrostructure": chosen_macro["id"],
                "mode": "explicit" if explicit_archetype else "init",
                "dir": str(target_dir.resolve()),
            }
        ]
    )

    if as_json:
        print(
            json.dumps(
                {
                    "success": True,
                    "mode": "init",
                    "status": "locked",
                    "archetype": chosen_arch["slug"],
                    "archetype_name": chosen_arch["name"],
                    "triple": chosen_arch["triple"],
                    "genre": chosen_arch["genre"],
                    "posture": chosen_arch["posture"],
                    "macrostructure": chosen_macro["id"],
                    "grid": chosen_macro.get("grid") or chosen_arch["grid"],
                    "design_md": str(design_path),
                    **_token_result_fields(target_dir, targets, compiled_files),
                    "lint_errors": 0,
                    "lint_warnings": len(
                        [f for f in findings if f["severity"] == "warning"]
                    ),
                },
                indent=2,
            )
        )
    else:
        print(
            f"Initialized DESIGN.md ({chosen_arch['slug']} [{chosen_arch['triple']}] "
            f"x {chosen_macro['id']}) -> {design_path}"
        )
        print(f"Compiled tokens -> {', '.join(compiled_files)}")

    return 0

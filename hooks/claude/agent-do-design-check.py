#!/usr/bin/env python3
"""PostToolUse (<100ms, zero-browser) UI template-cliche & DESIGN.md token check.

Fires on file-edit tools across Claude Code (Edit|Write|MultiEdit), Codex
(apply_patch), Cursor (afterFileEdit), and Antigravity (write_file|edit_file).
Never blocks a completed edit; injects concise `additionalContext` surgical
directives the instant unapproved raw hex literals, non-interactive card grids, `transition-all`,
scroll-fade wrappers, `placehold.co`, or single-italic-word H1 cliches are written.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
LIB_DIR = REPO_ROOT / "lib"
DESIGN_DIR = REPO_ROOT / "tools" / "agent-design"

for _entry in (str(LIB_DIR), str(DESIGN_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

UI_EXTENSIONS = frozenset(
    {
        ".tsx",
        ".jsx",
        ".vue",
        ".svelte",
        ".astro",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".less",
    }
)
UI_NAME_HINT_BASENAMES = frozenset(
    {"theme", "tokens", "design-tokens", "design-system"}
)
UI_SKIP_RE = re.compile(
    r"(\.test\.|\.spec\.|^test_|_test\.py$|\.config\.|tailwind\.|postcss\.|vite\.|\.d\.ts$)",
    re.I,
)
NON_UI_HTML_BASENAMES = frozenset(
    {
        "offscreen.html",
        "background.html",
        "service-worker.html",
        "sw.html",
        "worker.html",
        "iframe.html",
        "inject.html",
        "sandbox.html",
        "capture.html",
        "relay.html",
    }
)
NON_UI_DIR_RE = re.compile(
    r"(?:^|/)(?:[a-z0-9_-]+-extension|chrome-extension|firefox-extension|"
    r"webextension|web-ext|browser-extension|extension)/",
    re.I,
)
NON_UI_DOC_DIR_RE = re.compile(
    r"(?:^|/)(?:\.handoff|\.dev|docs|fixtures|test|tests|__tests__|node_modules|dist|build|\.next|\.git)/",
    re.I,
)

# Match sibling PostToolUse prose/quantity hooks' six-row advisory cap so feedback stays scannable.
MAX_FINDINGS_REPORTED = 6


def is_ui_file(raw_path: str | Path, cwd: Path | None = None) -> bool:
    """Return True iff `raw_path` is a user-visible UI/style source file."""
    path = Path(raw_path)
    base_name = path.name
    lower_name = base_name.lower()
    suffix = path.suffix.lower()

    if UI_SKIP_RE.search(base_name):
        return False
    if lower_name in NON_UI_HTML_BASENAMES:
        return False

    check_posix = path.as_posix()
    if cwd is not None:
        try:
            check_posix = path.resolve().relative_to(cwd.resolve()).as_posix()
        except ValueError:
            check_posix = path.as_posix()

    framed = "/" + check_posix.lstrip("/")
    if NON_UI_DIR_RE.search(framed) or NON_UI_DOC_DIR_RE.search(framed):
        return False

    if suffix == ".swift":
        if (
            lower_name == "package.swift"
            or lower_name.endswith("tests.swift")
            or "/.design/" in framed
        ):
            return False
        absolute = (Path(cwd or Path.cwd()) / path).resolve()
        has_design = False
        for directory in (absolute.parent, *absolute.parent.parents):
            if (directory / "DESIGN.md").is_file():
                has_design = True
                break
            if (directory / ".git").exists():
                break
        if not has_design:
            return False
        if not absolute.exists():
            return base_name.endswith("View.swift")
        try:
            source = absolute.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        # Comments and string literals do not establish a UI framework dependency.
        source = re.sub(r'/\*[\s\S]*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', "", source)
        return bool(
            re.search(r"^\s*(?:@\w+\s+)?import\s+(?:SwiftUI|UIKit)\b", source, re.M)
        )

    if suffix in UI_EXTENSIONS:
        return True

    if suffix in {".ts", ".js", ".mjs"}:
        stem = path.stem.lower()
        if any(
            stem == hint or stem.startswith(hint + ".") or stem.startswith(hint + "-")
            for hint in UI_NAME_HINT_BASENAMES
        ):
            return True
    return False


def _render_advisory(rel_paths: list[str], defects: list[dict], cwd: Path) -> str:
    header = "Design check (--fast): template-cliche / token findings in " + ", ".join(
        rel_paths
    )
    lines = [header]
    shown = defects[:MAX_FINDINGS_REPORTED]
    for item in shown:
        try:
            rel_file = (
                Path(item["file"]).resolve().relative_to(cwd.resolve()).as_posix()
            )
        except Exception:
            rel_file = Path(str(item.get("file", ""))).name
        lines.append(
            f"  {rel_file}:{item['line']}:{item['column']} [{item['rule_id']}] {item['message']}"
        )
        lines.append(f"    Fix: {item['fix_hint']}")
    if len(defects) > len(shown):
        lines.append(f"  ...and {len(defects) - len(shown)} additional finding(s).")
    cmd = shlex.join(["agent-do", "design", "audit", "--fast", *rel_paths])
    lines.append(
        f"Fix these now before building more components (re-check: `{cmd}`; full Stop gate requires `agent-do design audit <url>`)."
    )
    return "\n".join(lines)


def _emit(event_name: str, message: str) -> None:
    if event_name == "afterFileEdit":
        print(json.dumps({"additional_context": message}))
        return
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": message,
                }
            }
        )
    )


def run(payload: object) -> None:
    if not isinstance(payload, dict):
        return
    event_name = str(payload.get("hook_event_name") or "PostToolUse")
    if event_name not in {"PostToolUse", "afterFileEdit"}:
        return

    response = payload.get("tool_response")
    if isinstance(response, dict) and (
        response.get("is_error") is True or response.get("success") is False
    ):
        return

    import touch_ledger
    import design_audit

    tool_name = payload.get("tool_name") or payload.get("tool") or ""
    tool_input = payload.get("tool_input")
    if tool_input is None:
        tool_input = payload.get("input") or payload.get("arguments")
    if not tool_name and event_name == "afterFileEdit":
        tool_name = "afterFileEdit"
        if tool_input is None:
            tool_input = payload
    if tool_input is None:
        return

    # Shell commands are excluded here so Read/test commands never run AST scans;
    # only explicit file-writing/patching tools trigger instant UI lint.
    if tool_name.strip().lower() in {
        "bash",
        "shell",
        "exec",
        "run_terminal_cmd",
        "terminal",
        "execute_command",
        "local_shell",
        "run_command",
    }:
        return

    raw_paths = touch_ledger.extract_paths(tool_name, tool_input)
    if not raw_paths:
        return

    raw_cwd = payload.get("cwd")
    if not isinstance(raw_cwd, str) or not raw_cwd.strip():
        roots = payload.get("workspace_roots") or payload.get("workspacePaths")
        raw_cwd = (
            roots[0]
            if isinstance(roots, list) and roots and isinstance(roots[0], str)
            else os.getcwd()
        )
    cwd = Path(raw_cwd).resolve()

    ui_files: list[Path] = []
    rel_labels: list[str] = []
    for raw in raw_paths:
        candidate = (
            Path(os.path.expanduser(raw)).resolve()
            if os.path.isabs(raw)
            else (cwd / os.path.expanduser(raw)).resolve()
        )
        if not candidate.is_file() or not is_ui_file(candidate, cwd=cwd):
            continue
        ui_files.append(candidate)
        try:
            rel_labels.append(candidate.relative_to(cwd).as_posix())
        except ValueError:
            rel_labels.append(candidate.name)

    if not ui_files:
        return

    report = design_audit.fast_audit_files(ui_files, cwd=cwd)
    defects = report.get("defects") or []
    if defects:
        _emit(event_name, _render_advisory(rel_labels, defects, cwd))


def main() -> None:
    if os.environ.get("AGENT_DO_DESIGN_CHECK", "").strip() == "0":
        return
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    try:
        run(payload)
    except Exception:
        # Advisory PostToolUse hook: never fail or block an already-completed file edit.
        return


if __name__ == "__main__":
    main()

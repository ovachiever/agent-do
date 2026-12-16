#!/usr/bin/env python3
"""Prose feedback through the canonical, offline deai CLI, plus the turn ledger.

Three events, one script, shared by Claude Code, Codex, Cursor and Antigravity:

* prompt (`UserPromptSubmit`, `PreInvocation`, `beforeSubmitPrompt`): stamp the
  turn start in `lib/prose_turn_ledger.py` and exit silently;
* after a tool (`PostToolUse`, `afterFileEdit`, `afterShellExecution`): record
  the documents, generator scripts and output directories the call touched,
  then lint any prose document it wrote directly and report every finding;
* anything else: nothing.

Lint the saved document, including after Edit: rates and code-fence masking
need the whole file. This hook never rewrites text or blocks a completed edit;
the turn-end decision belongs to `agent-do-prose-stop-gate.py`.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT_DO = REPO_ROOT / "agent-do"
LIB_DIR = REPO_ROOT / "lib"
DEAI_DIR = REPO_ROOT / "tools" / "agent-deai"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst"}
RENDERED_SUFFIXES = {".pdf", ".docx", ".pptx", ".rtf", ".odt"}
PROSE_SUFFIXES = TEXT_SUFFIXES | RENDERED_SUFFIXES
SKIP_PARTS = {".git", ".venv", "venv", "node_modules", "vendor", "dist", "build", "__pycache__"}
REGISTER_PATHS = {
    "drafts": "all", "essays": "all",
    "email": "email", "emails": "email",
    "product-answers": "product-answer", "product_answers": "product-answer",
}
PROMPT_EVENTS = {"UserPromptSubmit", "PreInvocation", "beforeSubmitPrompt"}
TOOL_EVENTS = {"PostToolUse", "afterFileEdit", "afterShellExecution"}
# Registered with ten seconds after a tool. Leave four for interpreter start,
# the ledger write, a fallback retry's process start and delivering the advisory.
DEAI_TIMEOUT_SECONDS = 6
# Tier-1 locations are itemized with their matched text up to this many per
# rule; beyond it every location is still printed, as one wrapped list.
LOCATIONS_ITEMIZED_UP_TO = 20
REPORT_WRAP_COLUMNS = 100
REWRITE_GUIDANCE = (
    "Read each 3-sentence context window and rewrite whole sentences or paragraphs before finishing. "
    "Trim 3-4 item lists to the 1-2 sharpest nouns. Split overloaded multi-clause sentences into "
    "plain standalone subject-verb sentences. Preserve the intended meaning. "
    "Do not patch a flagged word or list comma in place with filler glue: "
    "'as well as', 'alongside', 'along with', 'together with', or 'A and B and C'."
)


class AutoRegisterUnsupported(ValueError):
    """The installed deai predates `--register auto`; retry with a path register."""


def register_for(path: Path) -> str | None:
    if path.suffix.lower() not in PROSE_SUFFIXES:
        return None
    parents = [part.lower() for part in path.parts[:-1]]
    if any(part in SKIP_PARTS for part in parents):
        return None
    # The closest named directory wins for nested writing projects.
    return next((REGISTER_PATHS[part] for part in reversed(parents) if part in REGISTER_PATHS), "default")


def emit(message: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse", "additionalContext": message,
    }}))


# ── running deai ──────────────────────────────────────────────────────────


def _run_deai(paths: list[str], register: str, timeout: float, *, pool: bool = False) -> tuple[int, str]:
    command = [str(AGENT_DO), "deai", "lint", *paths, "--register", register, "--json"]
    if pool:
        command.append("--pool")
    # The dispatcher can have children. Own a process group so a timeout also
    # reaps its linter; never leave work running after the hook reports failure.
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, start_new_session=True) as process:
        try:
            stdout, _ = process.communicate(timeout=max(timeout, 0.1))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise ValueError("deai exceeded the hook time budget") from None
    return process.returncode, stdout


def _validate(returncode: int, stdout: str, paths: list[str], register: str) -> list[dict]:
    if returncode == 2 and register == "auto":
        try:
            failure = json.loads(stdout)
        except ValueError:
            failure = {}
        if isinstance(failure, dict) and failure.get("success") is False and "invalid choice" in str(failure.get("error", "")):
            raise AutoRegisterUnsupported("deai does not accept --register auto")
    if returncode not in (0, 1):
        raise ValueError("deai failed to run")
    result = json.loads(stdout)
    if (not isinstance(result, dict) or result.get("schema") != "deai-result-v1"
            or result.get("success") is not True or result.get("command") != "lint"
            or result.get("register") != register):
        raise ValueError("deai returned an invalid result")
    files = result.get("files")
    if not isinstance(files, list) or len(files) != len(paths):
        raise ValueError("deai returned a different file")
    any_findings = False
    for expected, item in zip(paths, files):
        if not isinstance(item, dict) or item.get("path") != expected:
            raise ValueError("deai returned a different file")
        findings = item.get("findings")
        if not isinstance(findings, list) or item.get("clean") is not (not findings):
            raise ValueError("deai returned inconsistent findings")
        any_findings = any_findings or bool(findings)
        resolved = item.get("resolved_register") or result.get("resolved_register")
        item["register_used"] = resolved if register == "auto" and isinstance(resolved, str) and resolved else register
    if result.get("clean") is not (not any_findings) or returncode != int(any_findings):
        raise ValueError("deai returned inconsistent findings")
    return files


def lint(path: Path, register: str, timeout: float = DEAI_TIMEOUT_SECONDS) -> dict:
    """Lint one saved file with one register; raises ValueError on any untrustworthy result."""
    returncode, stdout = _run_deai([str(path)], register, timeout)
    return _validate(returncode, stdout, [str(path)], register)[0]


def lint_paths(paths: list[Path], deadline: float, *, pool: bool = False) -> list[dict]:
    """Lint documents with `--register auto`, falling back to path registers.

    Returns one entry per path: the deai file result (with `register_used`),
    or `{"path": ..., "error": ...}` when that file could not be checked.
    """
    if not paths:
        return []
    if len(paths) == 1:
        path = paths[0]
        try:
            return [lint(path, "auto", deadline - time.monotonic())]
        except AutoRegisterUnsupported:
            register = register_for(path) or "default"
            try:
                return [lint(path, register, deadline - time.monotonic())]
            except (OSError, ValueError, KeyError, TypeError):
                return [{"path": str(path), "error": "deai could not check this file"}]
        except (OSError, ValueError, KeyError, TypeError):
            return [{"path": str(path), "error": "deai could not check this file"}]
    names = [str(path) for path in paths]
    try:
        returncode, stdout = _run_deai(names, "auto", deadline - time.monotonic(), pool=pool)
        if pool and returncode == 2:
            failure = json.loads(stdout)
            if (isinstance(failure, dict) and failure.get("success") is False
                    and str(failure.get("error", "")).strip() == "unrecognized arguments: --pool"):
                returncode, stdout = _run_deai(names, "auto", deadline - time.monotonic())
        return _validate(returncode, stdout, names, "auto")
    except AutoRegisterUnsupported:
        pass
    except (OSError, ValueError, KeyError, TypeError):
        if pool:
            return [{"path": name, "error": "deai could not check this file"} for name in names]
        pass
    results: list[dict] = []
    for path in paths:
        try:
            results.append(lint(path, "auto", deadline - time.monotonic()))
            continue
        except AutoRegisterUnsupported:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            results.append({"path": str(path), "error": "deai could not check this file"})
            continue
        register = register_for(path) or "default"
        try:
            results.append(lint(path, register, deadline - time.monotonic()))
        except (OSError, ValueError, KeyError, TypeError):
            results.append({"path": str(path), "error": "deai could not check this file"})
    return results


# ── cut deltas ────────────────────────────────────────────────────────────


def _deai_policy() -> tuple[dict, object] | None:
    """The rule catalog and the Poisson tail deai itself uses, or None."""
    try:
        catalog = json.loads((DEAI_DIR / "rules.json").read_text(encoding="utf-8"))
        if str(DEAI_DIR) not in sys.path:
            sys.path.insert(0, str(DEAI_DIR))
        from deai import poisson_tail  # type: ignore
        return catalog, poisson_tail
    except Exception:
        return None


def _largest_passing(upper: int, passes) -> int:
    best = 0
    for candidate in range(0, upper + 1):
        if passes(candidate):
            best = candidate
        else:
            break
    return best


def cuts_needed(finding: dict, policy) -> int | None:
    """Fewest hits to delete so the rate test stops firing (deai's own value wins)."""
    stated = finding.get("cuts_needed")
    if isinstance(stated, int):
        return stated
    if policy is None or finding.get("tier") == 1:
        return None
    catalog, poisson_tail = policy
    try:
        count = int(finding["count"])
        rate = float(finding["rate_per_10k"])
        effective = float(finding["effective_ceiling_per_10k"])
        basis = catalog["rate_basis_words"]
        alpha = catalog["test"]["alpha"]
    except (KeyError, TypeError, ValueError):
        return None
    if rate <= 0:
        return None
    words = count * basis / rate
    lam = effective * words / basis
    allowed = _largest_passing(count, lambda c: poisson_tail(c, lam) >= alpha)
    return max(count - allowed, 0)


def repeat_cuts_needed(finding: dict, policy) -> dict[str, int]:
    bank = finding.get("bank")
    if not isinstance(bank, dict):
        return {}
    stated = bank.get("repeat_cuts_needed")
    if isinstance(stated, dict):
        return {str(term): int(n) for term, n in stated.items() if isinstance(n, int) and n > 0}
    if policy is None or not isinstance(bank.get("repeat_p_value"), (int, float)):
        return {}
    catalog, poisson_tail = policy
    try:
        alpha = catalog["test"]["alpha"]
        if bank["repeat_p_value"] >= alpha:
            return {}
        basis = catalog["rate_basis_words"]
        measurement = catalog["measurements"][finding["ceiling"]["measurement"]]
        members = measurement["members"]
        words = int(finding["count"]) * basis / float(finding["rate_per_10k"])
        used = {str(term): int(n) for term, n in bank.get("members_used", {}).items()}
        top = int(bank.get("max_repeat") or max(used.values(), default=0))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return {}

    def family_p(repeat: int) -> float:
        log_none = sum(math.log1p(-min(poisson_tail(repeat, m["per_10k"] * words / basis), 1.0 - sys.float_info.epsilon))
                       for m in members)
        return -math.expm1(log_none)

    allowed = 1
    for candidate in range(1, top + 1):
        if family_p(candidate) >= alpha:
            allowed = candidate
        else:
            break
    return {term: n - allowed for term, n in used.items() if n > allowed}


# ── rendering ─────────────────────────────────────────────────────────────


def location(occurrence: dict) -> str:
    anchor = occurrence.get("anchor")
    if isinstance(anchor, str) and anchor.strip():
        return anchor.strip()
    return f"{occurrence.get('line')}:{occurrence.get('column')}"


def _wrapped(prefix: str, items: list[str]) -> list[str]:
    return textwrap.wrap(", ".join(items), width=REPORT_WRAP_COLUMNS,
                         initial_indent=prefix, subsequent_indent=" " * len(prefix)) or [prefix.rstrip()]


def _term_locations(term: str, finding: dict, policy) -> list[str]:
    pattern = None
    if policy is not None:
        catalog, _tail = policy
        try:
            measurement = catalog["measurements"][finding["ceiling"]["measurement"]]
            pattern = next((m["pattern"] for m in measurement["members"] if m["term"] == term), None)
        except (KeyError, TypeError):
            pattern = None
    found = []
    for occurrence in finding.get("occurrences", []):
        text = str(occurrence.get("text", ""))
        if (pattern and re.fullmatch(pattern, text, re.I)) or text.lower() == term.lower():
            found.append(location(occurrence))
    return found


def render_findings(findings: list[dict], policy=None) -> list[str]:
    lines: list[str] = []
    for finding in findings:
        occurrences = finding.get("occurrences") or []
        count = finding.get("count", len(occurrences))
        tier = finding.get("tier")
        lines.append(f"  [{finding.get('rule')}] {finding.get('label')} (tier {tier}; {count} hit{'s' if count != 1 else ''})")
        if tier != 1:
            cut = cuts_needed(finding, policy)
            if finding.get("pooled") is True:
                lines.append(
                    f"    Pool-wide: {finding.get('pool_count')} hits across {finding.get('pool_words')} words; "
                    f"cuts_needed={cut}: cut {cut} total across the turn's chapters, not per file."
                )
            elif cut:
                detail = f"    cut at least {cut} of {count} to fall inside the human ceiling"
                rate, effective = finding.get("rate_per_10k"), finding.get("effective_ceiling_per_10k")
                if isinstance(rate, (int, float)) and isinstance(effective, (int, float)):
                    detail += f" ({rate:.1f} per 10k words against {effective:.1f})"
                lines.append(detail)
            bank = finding.get("bank") if isinstance(finding.get("bank"), dict) else {}
            used = bank.get("members_used") or {}
            for term, n in sorted(repeat_cuts_needed(finding, policy).items(), key=lambda kv: (-kv[1], kv[0])):
                where = _term_locations(term, finding, policy)
                head = f"    reduce \"{term}\" ({used.get(term, '?')}x): cut {n}"
                lines.extend(_wrapped(head + (" at " if where else ""), where) if where else [head])
        if any(o.get("context") for o in occurrences):
            shown_contexts: set[str] = set()
            for occurrence in occurrences:
                lines.append(f"    {location(occurrence)} {str(occurrence.get('text', ''))!r}")
                context = occurrence.get("context")
                if isinstance(context, str) and context and context not in shown_contexts:
                    lines.append(f"    context: {context}")
                    shown_contexts.add(context)
        elif len(occurrences) <= LOCATIONS_ITEMIZED_UP_TO:
            lines.extend(f"    {location(o)} {str(o.get('text', ''))!r}" for o in occurrences)
        else:
            lines.extend(_wrapped("    at ", [location(o) for o in occurrences]))
    return lines


def render_waivers(waivers) -> list[str]:
    if not isinstance(waivers, list) or not waivers:
        return []
    lines = ["  Waived by inline deai-allow directives:"]
    for waiver in waivers:
        if isinstance(waiver, dict):
            lines.append(f"    [{waiver.get('rule')}] line {waiver.get('line')}: {waiver.get('reason')}")
    return lines


def render(path: str, register: str, findings: list[dict], command: str, waivers=None) -> str:
    policy = _deai_policy()
    lines = [f"Prose lint: deai flagged {path} (register: {register})."]
    lines += render_findings(findings, policy)
    lines += render_waivers(waivers)
    lines += [
        REWRITE_GUIDANCE,
        f"Complete findings: {command}",
        "AGENT_DO_PROSE_LINT=0 disables this advisory hook.",
    ]
    return "\n".join(lines)


def lint_command(path: Path) -> str:
    return shlex.join(["agent-do", "deai", "lint", str(path), "--register", "auto", "--json"])


# ── events ────────────────────────────────────────────────────────────────


def _root(payload: dict) -> Path:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        return Path(cwd).resolve()
    roots = payload.get("workspace_roots") or payload.get("workspacePaths")
    if isinstance(roots, list) and roots and isinstance(roots[0], str):
        return Path(roots[0]).resolve()
    return Path.cwd()


def _tool_failed(payload: dict) -> bool:
    response = payload.get("tool_response")
    return isinstance(response, dict) and (response.get("is_error") is True or response.get("success") is False)


def _prompt_text(payload: dict) -> str | None:
    for field in ("prompt", "user_prompt", "lastUserInput", "message"):
        value = payload.get(field)
        if isinstance(value, str):
            return value
    return None


def _report(path: Path, root: Path, deadline: float) -> None:
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = path
    command = lint_command(path)
    try:
        if not path.is_file():
            raise ValueError("the saved file is unavailable")
        result = lint_paths([path], deadline)[0]
        if result.get("error"):
            raise ValueError(result["error"])
        if result["findings"]:
            emit(render(relative.as_posix(), str(result.get("register_used") or "default"),
                        result["findings"], command, result.get("waivers")))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        # A failed check must never masquerade as a clean lint. Do not echo
        # subprocess output or source text into diagnostics or telemetry.
        emit(f"Prose lint could not check {relative.as_posix()}; the file remains unchecked. "
             f"Run {command} to diagnose and review it before finishing.")


def run(payload: object) -> None:
    if not isinstance(payload, dict):
        return
    event = payload.get("hook_event_name") or "PostToolUse"
    root = _root(payload)

    if event in PROMPT_EVENTS:
        try:
            import prose_turn_ledger as ledger
            ledger.mark_turn_start(ledger.session_key(payload), str(root), _prompt_text(payload))
        except Exception:
            pass
        return
    if event not in TOOL_EVENTS:
        return

    deadline = time.monotonic() + DEAI_TIMEOUT_SECONDS
    tool_name = payload.get("tool_name") or payload.get("tool") or ""
    tool_input = payload.get("tool_input")
    if tool_input is None and event in ("afterFileEdit", "afterShellExecution"):
        tool_input = payload
    if not isinstance(tool_name, str):
        return

    recorded: dict = {"kind": "", "documents": []}
    try:
        import prose_turn_ledger as ledger
        recorded = ledger.record_tool_activity(ledger.session_key(payload), str(root), tool_name,
                                               tool_input, event)
    except Exception:
        recorded = {"kind": "", "documents": []}

    if _tool_failed(payload):
        return

    kind = recorded.get("kind")
    if not kind:
        lowered = tool_name.strip().lower()
        if lowered in ("write", "edit", "multiedit"):
            kind = "file"
        elif not lowered and event == "afterFileEdit":
            kind = "file"
        else:
            return

    targets: list[Path] = []
    if kind == "file":
        if not isinstance(tool_input, dict):
            return
        raw_path = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("filePath")
        if isinstance(raw_path, str) and raw_path.strip():
            candidate = Path(raw_path)
            targets = [(candidate if candidate.is_absolute() else root / candidate).resolve()]
        else:
            targets = [Path(p) for p in recorded.get("documents", [])]
    else:
        documents = [Path(p) for p in recorded.get("documents", [])]
        # A command that wrote exactly one document gets the early report; a
        # generator that wrote several is left to the turn-end gate.
        targets = documents if len(documents) == 1 else []

    for path in targets:
        if register_for(path) is None:
            continue
        _report(path, root, deadline)


def main() -> None:
    if os.environ.get("AGENT_DO_PROSE_LINT", "").strip() == "0":
        return
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    try:
        run(payload)
    except (OSError, ValueError, TypeError, RuntimeError):
        # Malformed host input has no document to diagnose. This is advisory.
        return


if __name__ == "__main__":
    main()

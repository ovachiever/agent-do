#!/usr/bin/env python3
"""Machine-wide lessons: what may enter, and when one fires.

A global lesson rides into every session on the machine, so the bar for one is
the bar for interrupting every future piece of work. Before this module the bar
was nothing: `promote --to global` copied any row, and a transcript miner wrote
"try again" into the store as a ruling. After the prune of 2026-08-24 the store
held two lessons, establishing the rule that global lessons must earn their
place across multiple repositories.

Three things a global lesson has to carry, or `promote` refuses and writes
nothing (exit 2, the same refusal `position add` makes without a falsifier):

  rule   what to do, stated as an instruction a session can follow
  why    the reason, which is what lets a session tell when the rule does
         not apply
  when   the situation that summons it — words in a prompt, a command about
         to run, a file being edited — or `always` for the rare rule that
         belongs in every session's opening context

plus a receipt that it is really cross-project: seen in two or more projects,
or about this machine or this user rather than any codebase. A row a machine
generated (mined, auto-captured) is never eligible.

Delivery follows from `when`. Session start carries only the `always` rows and
a count; everything else waits for its trigger and is injected by the hook
that fires at that moment (`zpc inject --trigger <kind> <value>`), so the rule
arrives beside the situation it is about instead of an hour before it.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from contextlib import contextmanager
import fcntl
import hashlib
import subprocess
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import epistemics  # noqa: E402

# The trigger grammar. `kind:match` on the command line; a list of
# {"kind", "match"} on the row. The moments are the ones agent-do already has
# hooks for — nothing here invents a new place to fire from.
KINDS = ("prompt", "command", "path", "always")
TRIGGERED_KINDS = tuple(kind for kind in KINDS if kind != "always")

SCOPES = ("machine", "user")

# Rows nothing typed by a person. Tags the auto-capture and the (retired)
# transcript miner used, and the auto-lesson's own boilerplate takeaway.
MACHINE_TAGS = {"mined", "auto", "auto-captured"}
AUTO_TAKEAWAY_PREFIX = "Error resolved (review and enrich this auto-lesson)"

# How many projects a lesson has to have bitten in before "global" is a
# description and not a hope. One project is a project lesson.
CROSS_PROJECT_MINIMUM = 2


class TriggerError(ValueError):
    pass


def parse_when(spec: str) -> dict:
    """`prompt:<regex>` | `command:<regex>` | `path:<glob>` | `always`."""
    spec = (spec or "").strip()
    if spec == "always":
        return {"kind": "always", "match": ""}
    kind, sep, match = spec.partition(":")
    kind = kind.strip()
    if not sep or kind not in TRIGGERED_KINDS:
        raise TriggerError(
            f"a trigger is one of {', '.join(f'{k}:<match>' for k in TRIGGERED_KINDS)} or always; got '{spec}'"
        )
    match = match.strip()
    if not match:
        raise TriggerError(f"'{kind}:' needs something to match")
    if kind in ("prompt", "command"):
        try:
            re.compile(match, re.IGNORECASE)
        except re.error as exc:
            raise TriggerError(f"'{kind}:{match}' is not a valid regex: {exc}") from exc
    return {"kind": kind, "match": match}


def is_machine_generated(row: dict) -> bool:
    tags = {tag for tag in epistemics.tags_of(row) if isinstance(tag, str)}
    if tags & MACHINE_TAGS:
        return True
    takeaway = row.get("takeaway") or ""
    return isinstance(takeaway, str) and takeaway.startswith(AUTO_TAKEAWAY_PREFIX)


def gate(row: dict, *, rule: str, why: str, whens: list, seen_in: list, scope: str) -> list:
    """What a row is still missing before it may go machine-wide.

    Empty list means it passes. Each entry is one sentence a refusal prints.
    """
    missing = []
    if is_machine_generated(row):
        missing.append(
            "this row was written by a machine (mined or auto-captured); a global "
            "lesson is written by a person who can say why"
        )
    if not (rule or "").strip():
        missing.append("--rule: what to do, as an instruction a session can follow")
    if not (why or "").strip():
        missing.append("--why: the reason, so a session can tell when the rule does not apply")
    if not whens:
        missing.append(
            "--when: the situation that summons it "
            f"({', '.join(f'{k}:<match>' for k in TRIGGERED_KINDS)}, or always)"
        )
    projects = [p for p in seen_in if p]
    if scope and scope not in SCOPES:
        missing.append(f"--scope must be one of {', '.join(SCOPES)}; got '{scope}'")
    elif not scope and len(projects) < CROSS_PROJECT_MINIMUM:
        missing.append(
            f"a cross-project receipt: --seen-in with at least {CROSS_PROJECT_MINIMUM} "
            "project names, or --scope machine|user when it is about this machine or "
            "this user rather than any codebase"
        )
    return missing


def stamp(row: dict, *, rule: str, why: str, whens: list, seen_in: list, scope: str,
          promoted_from: str) -> dict:
    """The global copy: the project row plus the fields the gate demanded."""
    out = dict(row)
    out["rule"] = rule.strip()
    out["why"] = why.strip()
    out["when"] = list(whens)
    if scope:
        out["scope"] = scope
        out.pop("seen_in", None)
    else:
        out["seen_in"] = [p for p in seen_in if p]
        out.pop("scope", None)
    out["promoted_from"] = promoted_from
    out["promoted_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return out


def whens_of(row: dict) -> list:
    raw = row.get("when")
    if not isinstance(raw, list):
        return []
    result = []
    for w in raw:
        try:
            result.append(parse_when(w) if isinstance(w, str) else w)
        except TriggerError:
            continue
    return [w for w in result if isinstance(w, dict) and w.get("kind") in KINDS]


# Product limits ratified in docs/ZPC-V2.md section 4.1.
TRIPWIRE_CAP = 25
LEASES = {"codebase": 60, "workflow": 60, "model_vendor": 30}


def anchor_error(row: dict, root: Path) -> str:
    anchor = row.get("code_anchor")
    if not anchor:
        return "missing code_anchor" if row.get("category") == "codebase" else ""
    if not isinstance(anchor, dict):
        return "invalid code_anchor"
    name = anchor.get("file")
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        return "code_anchor.file must be repo-relative"
    path = (root / name).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return "code_anchor escapes repo"
    if not path.is_file():
        return "code_anchor.file missing"
    contains = anchor.get("contains")
    if contains is not None:
        if not isinstance(contains, str) or not contains:
            return "invalid code_anchor.contains"
        try:
            body = path.read_text(encoding="utf-8", errors="replace")
            if contains not in body and not re.search(contains, body):
                return "code_anchor.contains no longer matches"
        except (OSError, UnicodeError, re.error):
            return "unreadable or invalid code_anchor.contains"
    return ""


def tripwire_errors(row: dict, root: Path, today: date | None = None) -> list:
    today = today or date.today()
    if not isinstance(row, dict):
        return ["tripwire must be an object"]
    errors = []
    for key in ("rule", "why"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            errors.append(f"{key} required")
    raw = row.get("when")
    if not isinstance(raw, list) or not raw:
        errors.append("when required")
    else:
        for when in raw:
            try:
                spec = when if isinstance(when, str) else ("always" if when.get("kind") == "always" else f"{when['kind']}:{when['match']}")
                if parse_when(spec)["kind"] == "always":
                    errors.append("always shelf disabled (default 0)")
            except (TriggerError, KeyError, AttributeError, TypeError):
                errors.append("invalid when trigger")
    category = row.get("category")
    days = LEASES.get(category) if isinstance(category, str) else None
    if days is None or type(row.get("lease_days")) is not int or row["lease_days"] != days:
        errors.append("category and lease_days must be codebase/workflow:60 or model_vendor:30")
    try:
        verified = date.fromisoformat(row["verified_at"])
        expires = date.fromisoformat(row["expires_at"])
        if verified > today or expires != verified + timedelta(days=days or 0):
            errors.append("invalid lease dates")
    except (KeyError, ValueError, TypeError):
        errors.append("verified_at and expires_at ISO dates required")
    if row.get("category") == "codebase":
        anchor = row.get("code_anchor") or {}
        if not isinstance(anchor, dict) or not re.fullmatch(r"[a-f0-9]{7,40}", str(anchor.get("verified_commit", ""))):
            errors.append("code_anchor.verified_commit required")
    error = anchor_error(row, root)
    if error:
        errors.append(error)
    return errors


def delivery_error(row: dict, root: Path) -> str:
    # Legacy globals remain queryable but cannot bypass the v2 lease gate.
    errors = tripwire_errors(row, root)
    if errors:
        return "; ".join(errors)
    if date.today() > date.fromisoformat(row["expires_at"]):
        return "expired lease"
    return ""


@contextmanager
def store_lock(store: Path):
    state = store.parent.parent / ".state"
    state.mkdir(parents=True, exist_ok=True)
    with (state / "tripwires.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def atomic_bytes(path: Path, content: bytes):
    """Durably replace a store; a killed writer leaves old or complete new bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def append_tripwire(store: Path, row: dict, root: Path, *, idempotent=False) -> dict:
    # Approval retries use a stable identity and must survive a crash after the
    # active-store commit, even if HEAD/lease has changed before the retry.
    if idempotent:
        with store_lock(store):
            expected = dict(row, date=row.get("date", row.get("verified_at")),
                            takeaway=row.get("takeaway", row.get("rule")))
            for line in store.read_text(encoding="utf-8").split("\n") if store.exists() else []:
                prior = json.loads(line) if line.strip() else {}
                if prior.get("id") == row.get("id"):
                    if prior != expected:
                        raise TriggerError("approval identity collision")
                    return prior
    errors = tripwire_errors(row, root)
    if errors:
        raise TriggerError("; ".join(errors))
    if date.today() > date.fromisoformat(row["expires_at"]):
        raise TriggerError("cannot write an expired lease")
    if row.get("category") == "codebase":
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                capture_output=True, text=True, timeout=5)
        if result.returncode or not result.stdout.strip().startswith(row["code_anchor"]["verified_commit"]):
            raise TriggerError("code_anchor.verified_commit must identify the current HEAD")
    row = dict(row)
    row.setdefault("date", row["verified_at"])
    row.setdefault("takeaway", row["rule"])
    row.setdefault("id", "les-" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:16])
    if not re.fullmatch(r"les-[a-f0-9]+", row["id"]):
        raise TriggerError("id must be les-<hex>")
    with store_lock(store):
        live = _load_live(str(store))
        if any(r["id"] == row["id"] for r in live):
            raise TriggerError("tripwire id already exists")
        if sum(not delivery_error(r["row"], root) for r in live) >= TRIPWIRE_CAP:
            raise TriggerError("25-tripwire cap: retire or merge before adding")
        store.parent.mkdir(parents=True, exist_ok=True)
        original = store.read_bytes() if store.exists() else b""
        separator = b"\n" if original and not original.endswith(b"\n") else b""
        atomic_bytes(store, original + separator + (json.dumps(row, ensure_ascii=False) + "\n").encode())
    return row


def fires_at_startup(row: dict) -> bool:
    """`always` rows, and rows promoted before triggers existed (no `when`)."""
    whens = whens_of(row)
    return not whens or any(w["kind"] == "always" for w in whens)


def split_startup(records) -> tuple[list, list]:
    """(records for session start, records that wait for a trigger)."""
    startup, waiting = [], []
    for record in records:
        (startup if fires_at_startup(record["row"]) else waiting).append(record)
    return startup, waiting


def _matches(when: dict, kind: str, value: str) -> bool:
    if when.get("kind") != kind:
        return False
    match = when.get("match") or ""
    if kind in ("prompt", "command"):
        try:
            return re.search(match, value, re.IGNORECASE) is not None
        except re.error:
            return False
    if kind == "path":
        return fnmatch.fnmatch(value, match) or fnmatch.fnmatch(os.path.basename(value), match)
    return False


def matching(records, kind: str, value: str) -> list:
    """Live global records whose `when` fires for this moment."""
    if kind not in TRIGGERED_KINDS or not value:
        return []
    hits = []
    for record in records:
        if any(_matches(when, kind, value) for when in whens_of(record["row"])):
            hits.append(record)
    return hits


def render_fired(records, kind: str, value: str) -> str:
    """The lesson beside the situation: rule first, then why, then the handle.

    The takeaway is not repeated — the rule is the instruction form of it, and
    two sentences saying one thing is how a reader skims both.
    """
    lines = [f"--- ZPC tripwire ({kind}) ---"]
    for record in records:
        row = record["row"]
        note = f"  [challenged: {len(record['challenges'])}]" if record["challenges"] else ""
        verified = row.get("verified_at", "")
        age = (date.today() - date.fromisoformat(verified)).days
        anchor = row.get("code_anchor") or {}
        sha = anchor.get("verified_commit") or row.get("verified_commit") or "workflow review"
        lines.append(f"- [verified {verified} ({age}d ago) at {sha}] {row['rule']}{note}")
        if row.get("why"):
            lines.append(f"    why: {row['why']}")
        lines.append(
            f"    live code in front of you always wins: if {anchor.get('file', 'the current workflow')} no longer works this way, "
            f"ignore this note and retire it with `agent-do zpc retract {record['id']} --evidence \"<what changed>\"`"
        )
    return "\n".join(lines)


def startup_note(waiting_count: int) -> str:
    if waiting_count <= 0:
        return ""
    noun = "lesson carries a trigger and arrives" if waiting_count == 1 else "lessons carry triggers and arrive"
    return (
        f"({waiting_count} more machine-wide {noun} when the situation does: "
        "a matching prompt, command, or file.)"
    )


# ── CLI, for the shell wrappers ──────────────────────────────────────────────


def _load_live(path: str):
    if not path or not os.path.isfile(path) or os.path.getsize(path) == 0:
        return []
    return [r for r in epistemics.analyze(path, "les-")["claims"] if r["retraction"] is None]


def cmd_match(argv) -> int:
    """match <global-file> <kind> <value> → JSON {fired, text}."""
    if len(argv) < 3:
        sys.stderr.write("usage: triggers.py match <global-file> <kind> <value>\n")
        return 2
    path, kind, value = argv[0], argv[1], argv[2]
    project = argv[3] if len(argv) > 3 else ""
    root = Path(argv[4] if len(argv) > 4 else os.getcwd())
    sources = [(path, False), (project, True)]
    hits, stale, ids = [], [], set()
    if kind == "path" and os.path.isabs(value):
        try:
            value = str(Path(value).relative_to(root))
        except ValueError:
            pass
    for source, local in sources:
        for record in matching(_load_live(source), kind, value):
            error = delivery_error(record["row"], root)
            if error:
                stale.append({"id": record["id"], "reason": error, "store": source})
            elif record["id"] not in ids:
                ids.add(record["id"])
                hits.append(record)
    if project and stale:
        state = Path(project).parent.parent / ".state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "stale-tripwires.json").write_text(json.dumps(stale))
    print(json.dumps({
        "kind": kind,
        "fired": [r["id"] for r in hits],
        "text": render_fired(hits, kind, value) if hits else "",
        "entries": [{"id": r["id"], "text": render_fired([r], kind, value)} for r in hits],
        "stale": stale,
    }, ensure_ascii=False))
    return 0


def cmd_counts(argv) -> int:
    """counts <global-file> → JSON {live, startup, waiting}."""
    if len(argv) < 1:
        sys.stderr.write("usage: triggers.py counts <global-file>\n")
        return 2
    live = _load_live(argv[0])
    startup, waiting = split_startup(live)
    print(json.dumps({"live": len(live), "startup": len(startup), "waiting": len(waiting)}))
    return 0


def main(argv) -> int:
    if not argv:
        sys.stderr.write("usage: triggers.py match|counts ...\n")
        return 2
    verb, rest = argv[0], argv[1:]
    if verb == "match":
        return cmd_match(rest)
    if verb == "counts":
        return cmd_counts(rest)
    if verb == "backfill":
        with store_lock(Path(rest[0])):
            return epistemics.cmd_backfill(rest)
    if verb == "add":
        try:
            row = json.load(sys.stdin)
            print(json.dumps(append_tripwire(Path(rest[0]), row, Path(rest[1]))))
            return 0
        except (TriggerError, ValueError, TypeError) as exc:
            print(f"Tripwire refused: {exc}", file=sys.stderr)
            return 2
    sys.stderr.write(f"unknown verb {verb}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

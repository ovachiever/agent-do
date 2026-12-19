"""Identity selection shared by the environment-based session hooks.

This does not resolve or transfer ownership. Manna remains the proof authority.
"""

from __future__ import annotations

import json
import os
import re
import runpy
import shlex
import subprocess
import sys
from pathlib import Path


RUNTIME_REGISTRY = json.loads((Path(__file__).resolve().parent / "runtimes.json").read_text())
if RUNTIME_REGISTRY["contract"] != "agent-do-runtimes/1":
    raise ValueError("Unsupported runtime registry")
IDENTITY_CANDIDATES = tuple(tuple(row) for row in RUNTIME_REGISTRY["identity_variables"])
# Runtimes whose sessions are named without help from these hooks.
SELF_NAMED_RUNTIMES = frozenset({"codex", "antigravity", "opencode"})
# Runtimes whose adapter says so; anything else is Claude.
ADAPTER_RUNTIMES = frozenset({"cursor", "antigravity", "opencode", "droid", "amp"})
# SessionIdentity::from_token in tools/agent-manna/src/issue.rs checks bytes.
MANNA_TOKEN_MIN_BYTES = 32


def session_id(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def complete_pin(env: dict[str, str]) -> bool:
    return bool(env.get("MANNA_SESSION_ID", "").strip()) and len(
        env.get("MANNA_SESSION_TOKEN", "").strip().encode("utf-8")
    ) >= MANNA_TOKEN_MIN_BYTES


def cursor_session(payload: dict) -> str:
    return session_id(payload.get("conversation_id")) or session_id(payload.get("session_id"))


def session_updates(value: object, env: dict[str, str], runtime: str = "claude") -> dict[str, str]:
    """Only changed exports, including blanks that neutralize inherited names."""
    if runtime in SELF_NAMED_RUNTIMES:
        # Codex hooks cannot change command environments. Antigravity is
        # process-bound with a mandatory root-matching conversation marker.
        # OpenCode names its session in every shell, and its adapter already
        # runs the hooks under that name. None may acquire a Claude identity
        # here.
        return {}
    own = session_id(value)
    pinned = complete_pin(env)
    coord = own
    if runtime in {"cursor", "droid", "amp"} and pinned:
        coord = env.get("AGENT_DO_COORD_SESSION", "").strip() or env["MANNA_SESSION_ID"].strip()
    updates = {"AGENT_DO_COORD_SESSION": coord}
    if not pinned:
        for name in ("MANNA_SESSION_ID", "MANNA_SESSION_TOKEN", "AGENT_DO_COORD_PID",
                     "AGENT_DO_COORD_PID_START", *(key for key, _ in IDENTITY_CANDIDATES)):
            if name in env:
                updates[name] = ""
        updates[{"cursor": "CURSOR_SESSION_ID", "droid": "DROID_SESSION_ID",
                 "amp": "AMP_THREAD_ID"}.get(runtime, "CLAUDE_SESSION_ID")] = own
    # This is an adapter marker, never a command's inherited runtime override.
    if "AGENT_DO_HOOK_RUNTIME" in env:
        updates["AGENT_DO_HOOK_RUNTIME"] = ""
    return updates


def session_environment(value: object, env: dict[str, str], runtime: str = "claude") -> dict[str, str]:
    return dict(env, **session_updates(value, env, runtime))


def compact(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", value).lower()


def identity_notice(payload: dict, env: dict[str, str], runtime: str) -> str:
    """Read the session's pre-touch binding and the canonical board, never mutate."""
    own = session_id(payload.get("session_id"))
    if not own or runtime in SELF_NAMED_RUNTIMES or complete_pin(env):
        return ""
    inherited = next((f"{prefix}-{compact(env[key])[:16]}" for key, prefix in IDENTITY_CANDIDATES
                      if env.get(key, "").strip() and compact(env[key])), "")
    own_label = f"{runtime}-{compact(own)[:16]}"
    if not inherited or inherited == own_label:
        return ""
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return ""
    try:
        # Use the same read-only authority validation and storage selection as
        # Coord. A promoted legacy directory is a fence, not a record store.
        coord = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/agent-coord"))
        try:
            paths = coord["resolve_project_paths"](Path(cwd))
        except coord["CoordinationRefused"]:
            return ""
        if not paths.get("common_dir"):
            return ""
        common = Path(paths["common_dir"])
        store = json.loads((Path(paths["coord_root"]) / "agents.json").read_text())
        record = store.get("agents", store).get("session-" + re.sub(r"[^A-Za-z0-9]", "", own)[:12], {})
        # The complete native id must agree, not only the shortened key.
        if record.get("session") != own or (record.get("manna") or {}).get("session") != inherited:
            return ""
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return ""

    board = common.parent / ".manna/issues.jsonl"
    try:
        rows = [json.loads(line) for line in board.read_text().splitlines() if line.strip()]
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError("non-object board row")
    except (OSError, ValueError):
        return ("Session identity changed from `" + inherited + "` to `" + own_label
                + "`, but the canonical Manna board could not be read completely. "
                "No claim list is available. Inspect `agent-do manna show <id>` in `"
                + str(common.parent) + "` before relying on an inherited claim.")

    def one_line(value: object) -> str:
        # Escape Markdown as well as newlines: titles are data, not headings.
        text = " ".join(str(value).split())
        return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", text)

    claims = ["- " + one_line(row.get("id", "")) + ": " + one_line(row.get("title", ""))
              for row in rows if row.get("status") in {"in_progress", "blocked"}
              and row.get("claimed_by") == inherited]
    if not claims:
        return ""
    return ("## Session identity: this session answers as itself\n\n"
            f"This session's own coord record carried the inherited Manna label `{inherited}`. "
            f"Its commands now answer as `{own_label}`.\n\n"
            f"Claims under the inherited label on the canonical board (`{common.parent}`):\n"
            + "\n".join(claims) + "\n\n"
            "A shared proof cannot say which session made each claim. Reconcile may release one "
            "without notifying you once every record still bound to its proof is dead or stopped. "
            "Run `agent-do manna show <id>` in the canonical checkout before relying on it.\n"
            "- Finished work with landed `Manna:` trailer commits: `agent-do manna done <id>`.\n"
            "- Still in progress: ask the operator to release it from their own terminal "
            "(`agent-do manna abandon <id>`), then `agent-do manna claim <id>` again.\n\n"
            "Never set the inherited id yourself to act on a claim.")


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if sys.argv[1:] == ["--pulse"]:
        if not session_id(payload.get("session_id")):
            # An unnamed event must not re-anchor an inherited actor.
            raise SystemExit(1)
        # Pulse is shared by Claude and Codex without a vendor adapter. Use
        # Coord's existing ancestry reader while still beneath the runtime,
        # before the shell backgrounds the actual telemetry write. Importing
        # this standalone tool does not register a record or resolve a proof.
        coord = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/agent-coord"))
        _, _, nearest, governed_by = coord["find_runtime_anchor"]()
        runtime = governed_by or nearest or "claude"
        # Match the event to the session named by a native adapter. A parent's
        # inherited marker must not relabel an unrelated event.
        for marker, adapter in IDENTITY_CANDIDATES:
            if adapter in {"opencode", "amp", "droid", "cursor"} and (
                session_id(payload["session_id"]) == os.environ.get(marker, "").strip()
            ):
                runtime = adapter
                break
        updates = session_updates(payload["session_id"], os.environ, runtime)
        updates["AGENT_DO_COORD_RUNTIME"] = runtime
        # A hook event observes the runtime, never a launcher's PID override.
        # If it detaches, Coord keeps an existing verified anchor rather than
        # replacing it with the transient telemetry process.
        for name in ("AGENT_DO_COORD_PID", "AGENT_DO_COORD_PID_START"):
            if name in os.environ:
                updates[name] = ""
        print("".join(f"export {name}={shlex.quote(value)}\n" for name, value in updates.items()), end="")
        return
    # This entry is Claude SessionStart or an explicit Cursor/Antigravity/
    # OpenCode adapter. A leaked Codex marker cannot turn Claude SessionStart into Codex.
    runtime = os.environ.get("AGENT_DO_HOOK_RUNTIME", "")
    if runtime not in ADAPTER_RUNTIMES:
        runtime = "claude"
    updates = session_updates(payload.get("session_id"), os.environ, runtime)
    exports = "".join(f"export {name}={shlex.quote(value)}\n" for name, value in updates.items())
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if env_file and exports:
        try:
            with open(env_file, "a") as handle:
                handle.write(exports)
        except OSError:
            print("agent-do: could not persist session identity to CLAUDE_ENV_FILE", file=sys.stderr)
    print("SESSION_ID=" + shlex.quote(session_id(payload.get("session_id"))))
    print("IDENTITY_NOTICE=" + shlex.quote(identity_notice(payload, os.environ, runtime)))
    print(exports, end="")


if __name__ == "__main__":
    main()

# Cursor hook bundle for agent-do

Cursor adapters that translate Cursor's hook JSON into the canonical Claude
hooks under `hooks/claude/`, then translate responses back into Cursor's
`additional_context` / `continue` / `permission` fields.

## Install

From the agent-do repo root:

```bash
./install.sh --cursor
```

Or manually:

```bash
mkdir -p ~/.cursor/hooks
cp hooks/cursor/*.py ~/.cursor/hooks/
chmod +x ~/.cursor/hooks/*.py
# If ~/.cursor/hooks.json does not exist yet:
cp -n hooks/cursor/hooks.json.example ~/.cursor/hooks.json
# If it exists, do NOT copy over it — merge the three agent-do entries from
# hooks.json.example into your existing file by hand.
```

Restart Cursor after installing. Open **Settings → Hooks** to confirm the
three agent-do entries appear under **User config**.

## Files

| File | Cursor event | Delegates to |
|------|--------------|--------------|
| `agent-do-session-start.py` | `sessionStart` | `hooks/claude/agent-do-session-start.sh` |
| `agent-do-prompt-router.py` | `beforeSubmitPrompt` | `hooks/claude/agent-do-prompt-router.py` |
| `agent-do-pretooluse-check.py` | `preToolUse` (matcher: `Shell`) | `hooks/claude/agent-do-pretooluse-check.py` |
| `cursor_compat.py` | shared | JSON translation + repo resolution |
| `hooks.json.example` | registration | copy/merge into `~/.cursor/hooks.json` |

The SessionStart adapter returns `AGENT_DO_COORD_SESSION` and persists Cursor's
conversation id as `CLAUDE_SESSION_ID`. Manna derives the ownership proof from
that stable id under the machine-local key, so separate shell calls and a
restarted Cursor process recover the same authenticated owner. A complete
explicit `MANNA_SESSION_ID` plus `MANNA_SESSION_TOKEN` pair still takes
precedence for scripted lanes.

The conversation id outranks an `AGENT_DO_COORD_SESSION` the Cursor process
inherited from whatever launched it, and is handed to the shared hook as its
`session_id` when Cursor's payload carries none, so the hook's own coord call
writes this conversation's record, not its launcher's, whenever the payload
names a conversation or a session. Only a lane with a
complete explicit Manna pin keeps a coord session it named. See
`docs/LAUNCH-IDENTITY.md`, "A session that inherits another's variables".

Not covered: the environment the adapter returns does not blank an inherited
`CODEX_THREAD_ID` or `CLAUDE_THREAD_ID`, and Manna reads both before
`CLAUDE_SESSION_ID`. A Cursor conversation started from a shell that carries
one is still that thread to Manna in its own commands. Whatever launches
Cursor must clear the `clear` list in `lib/launch-identity.json`.

## Upgrade model

The adapters resolve the repo via `AGENT_DO_REPO` or `~/.agent-do/install-path`,
then subprocess the canonical Claude hooks. After `git pull`, hook behavior
updates on the next event without reinstalling — unless the adapter files
themselves change, in which case re-run `./install.sh --cursor`.

## Composer / Agent

Cursor's **Agent** mode (the multi-step agent formerly called Composer) uses
the same hook events:

- starting a new Agent chat → `sessionStart`
- each user message → `beforeSubmitPrompt`
- each `Shell` tool call → `preToolUse`

Tab inline completions use different events (`beforeTabFileRead`, `afterTabFileEdit`).
agent-do does not register Tab hooks.

## Avoid duplicate hooks

Cursor loads **two** hook sources:

1. **User config** — `~/.cursor/hooks.json` (Cursor adapters)
2. **Claude user config** — `~/.claude/settings.json` (same file Claude Code uses)

If both register agent-do, every event fires twice — and the Claude-side
wrappers receive Cursor-schema payloads the canonical Claude hooks were never
written for. Register agent-do for Cursor in `~/.cursor/hooks.json` only.

## `sessionStart` and `~/.claude/settings.json`

**Do not register `SessionStart` in `~/.claude/settings.json` while using
Cursor.** Cursor reads that file as Claude user config and fires `sessionStart`
before `MainThreadShellExec` is ready, producing:

```text
Error: MainThreadShellExec not initialized
```

Remove `SessionStart` from `settings.json` for Cursor. Keep `beforeSubmitPrompt`
and `preToolUse` in `~/.cursor/hooks.json`. Restore `SessionStart` in
`settings.json` only when using the Claude Code app.

See `docs/INTEGRATION.md` → "sessionStart startup race" for the full timeline.

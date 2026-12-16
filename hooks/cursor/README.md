# Cursor hook bundle for agent-do

Cursor adapters and wrappers that translate Cursor's hook JSON into the
canonical hooks under `hooks/claude/`, then translate responses back into
Cursor's `additional_context` / `continue` / `permission` fields.

## Install

From the `agent-do` repo root:

```bash
./install.sh --cursor
```

`install.sh --cursor` stages and installs 4 adapter files (`agent-do-session-start.py`,
`agent-do-prompt-router.py`, `agent-do-pretooluse-check.py`, `cursor_compat.py`)
plus 6 generated wrappers (`agent-do-touch-ledger.py`, `agent-do-design-check.py`,
`agent-do-design-stop-gate.py`, `agent-do-prose-lint.py`, `agent-do-prose-stop-gate.py`, `agent-do-hygiene-stop-gate.py`)
into `~/.cursor/hooks/`, then prints the
`hooks/cursor/hooks.json.example` snippet to merge into `~/.cursor/hooks.json`.

If `~/.cursor/hooks.json` does not exist yet:

```bash
cp -n hooks/cursor/hooks.json.example ~/.cursor/hooks.json
```

If `~/.cursor/hooks.json` already exists, merge the fourteen hook registrations from
`hooks/cursor/hooks.json.example` into your existing configuration rather than
overwriting the file. Restart Cursor after changes and open **Settings → Hooks**
to confirm all fourteen `agent-do` entries appear under **User config**.

## Files (10 installed files, 14 active hook registrations)

| File | Cursor event | Delegates to |
|------|--------------|--------------|
| `agent-do-session-start.py` | `sessionStart` | `hooks/claude/agent-do-session-start.sh` |
| `agent-do-prompt-router.py` | `beforeSubmitPrompt` | `hooks/claude/agent-do-prompt-router.py` |
| `agent-do-pretooluse-check.py` | `preToolUse` (matcher: `Shell`) | `hooks/claude/agent-do-pretooluse-check.py` |
| `agent-do-touch-ledger.py` | `beforeSubmitPrompt`, `preToolUse`, `afterFileEdit`, `afterShellExecution` | `hooks/claude/agent-do-touch-ledger.py` |
| `agent-do-design-check.py` | `afterFileEdit` | `hooks/claude/agent-do-design-check.py` |
| `agent-do-design-stop-gate.py` | `stop` | `hooks/claude/agent-do-design-stop-gate.py` |
| `agent-do-prose-lint.py` | `beforeSubmitPrompt`, `afterFileEdit`, `afterShellExecution` | `hooks/claude/agent-do-prose-lint.py` |
| `agent-do-prose-stop-gate.py` | `stop` | `hooks/claude/agent-do-prose-stop-gate.py` |
| `agent-do-hygiene-stop-gate.py` | `stop` | `hooks/claude/agent-do-hygiene-stop-gate.py` |
| `cursor_compat.py` | shared helper | JSON translation + repo resolution |
| `hooks.json.example` | registration template | copy/merge into `~/.cursor/hooks.json` |

The `sessionStart` adapter returns `AGENT_DO_COORD_SESSION` and persists Cursor's
conversation id as `CLAUDE_SESSION_ID`. Manna derives the ownership proof from
that stable id under the machine-local key, so separate shell calls and a
restarted Cursor process recover the same authenticated owner. A complete
explicit `MANNA_SESSION_ID` plus `MANNA_SESSION_TOKEN` pair still takes
precedence for scripted lanes.

The conversation id outranks an `AGENT_DO_COORD_SESSION` the Cursor process
inherited from whatever launched it, and is handed to the shared hook as its
`session_id` when Cursor's payload carries none, so the hook's own coord call
writes this conversation's record, not its launcher's, whenever the payload
names a conversation or a session. Only a lane with a complete explicit Manna
pin keeps a coord session it named. See `docs/LAUNCH-IDENTITY.md` ("A session
that inherits another's variables").

Whatever launches Cursor from inside another agent session should clear the
`clear` list in `lib/launch-identity.json` so inherited `CODEX_THREAD_ID` or
`CLAUDE_THREAD_ID` variables do not leak into Cursor child shells.

## Upgrade model

The adapters and wrappers resolve the repo via `AGENT_DO_REPO` or
`~/.agent-do/install-path`, then invoke the canonical `hooks/claude/` scripts.
After `git pull`, hook behavior updates on the next event without reinstalling
(re-run `./install.sh --cursor` only if the adapter files in `hooks/cursor/`
themselves change).

## Composer / Agent

Cursor's **Agent** mode uses the registered lifecycle events:

- starting a new Agent chat → `sessionStart`
- each user message → `beforeSubmitPrompt`
- each `Shell` tool call → `preToolUse`, then `afterShellExecution` (`agent-do-prose-lint.py` records documents and generator scripts the command touched)
- each file edit → `afterFileEdit` (`agent-do-touch-ledger.py`, `agent-do-design-check.py`, `agent-do-prose-lint.py`)
- turn completion → `stop` (`agent-do-design-stop-gate.py`, `agent-do-prose-stop-gate.py`, `agent-do-hygiene-stop-gate.py`)

Tab inline completions use separate events (`beforeTabFileRead`, `afterTabFileEdit`);
`agent-do` does not register Tab hooks.

## Avoid duplicate hooks

Cursor loads two hook sources:

1. **User config** (`~/.cursor/hooks.json`, Cursor adapters and wrappers)
2. **Claude user config** (`~/.claude/settings.json`, shared with Claude Code)

If both register `agent-do`, events fire twice and Claude-side wrappers receive
Cursor-schema payloads. Register `agent-do` for Cursor in `~/.cursor/hooks.json`
only.

## `sessionStart` and `~/.claude/settings.json`

Do not leave `SessionStart` active in `~/.claude/settings.json` while running
Cursor if Cursor reads Claude user hooks on your version: Cursor can fire
Claude's `SessionStart` before `MainThreadShellExec` is initialized (`Error:
MainThreadShellExec not initialized`). Keep Cursor's hooks registered in
`~/.cursor/hooks.json`, or disable Claude hook importing in Cursor's settings.
See [docs/INTEGRATION.md](../../docs/INTEGRATION.md) for overall multi-runtime
hook registration.

## Repository hygiene

The shared touch recorder also records hygiene baselines at prompt entry and
before tools, then attributes edits and shell output after tools. The Stop
gate checks this session's turn manifest with `agent-do hygiene lint` and
checks documentation links after canonical document edits or tracked file
moves and deletions. Overlapping shell output without a clear owner stays
unattributed; Git guards still check staged content.

The gate blocks at most twice, with the second block requiring fewer findings.
A clean result clears the ledger. A waiver receipt or residual-findings
receipt adds context without continuing the turn. `AGENT_DO_HYGIENE=0` opts out.
SessionStart installs the Git guard idempotently and preserves existing hooks.

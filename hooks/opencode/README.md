# OpenCode plugin for agent-do

Gives an OpenCode session what Claude Code and Codex sessions get from agent-do's hooks: its identity in Manna and coord, the session-start context, prompt and command guidance, the edit ledger, the `deai` prose ledger and its Stop gate, the Stop bell, and clean retirement when the session is deleted.

OpenCode 2.0.0 or later. Version 1's plugin interface is not supported. Behavior below was measured on OpenCode 2.5.1.

## Install

```bash
./install.sh --opencode-only   # the adapter and the plugin, nothing else
./install.sh --opencode        # with the full install, even when OpenCode is not found
./install.sh --no-opencode     # never
```

The full install finds OpenCode by itself, and writes the plugin with your consent (`--register-hooks`, or yes at the prompt): OpenCode loads every file in that folder, so writing it is registering it.

| Written | Where |
|---|---|
| Plugin | `plugins/agent-do.ts` in OpenCode's config directory: `$OPENCODE_CONFIG_DIR`, else `$XDG_CONFIG_HOME/opencode`, else `~/.config/opencode` |
| Adapter | `~/.agent-do/hooks/opencode/agent-do-opencode-hook.py`, a wrapper that runs this checkout's copy |

Running it again updates both. A file at the plugin's path that agent-do did not write is refused, never overwritten, and `--uninstall` leaves it alone. Restart OpenCode after an install. The plugin is a copy, so a `git pull` that changes `agent-do.ts` needs another install; the adapter follows the checkout.

## Files

| File | Purpose |
|---|---|
| `agent-do.ts` | The plugin. Translates OpenCode's events, and nothing more. |
| `agent-do-opencode-hook.py` | The adapter. Runs agent-do's hook scripts (`hooks/claude/`, through `lib/hook_runner.py`) as the session and answers `{context}`, `{deny}` or `{continue}`. |

## What happens when

| OpenCode | agent-do | The answer |
|---|---|---|
| first prompt or model step of a session | SessionStart | added to the system text of every step |
| `session` hook `prompt` | UserPromptSubmit | added to the system text until the next prompt |
| `tool` hook `execute.before` | PreToolUse, for `shell` and `read` | guidance on the next step, or a refusal: the tool call fails with the reason |
| `tool` hook `execute.after` | PostToolUse, for `edit`, `write` and `patch` (edit hooks), and `shell` (the prose ledger records documents the command wrote) | guidance on the next step |
| `session.execution.succeeded` | Stop (coord bell, design gate, prose gate) | at most one continuation, and only when a hook answers `decision: "block"`; a receipt alone never continues the turn |
| `session.execution.failed`, `interrupted` | pulse only | none |
| `session.deleted` | SessionEnd, which retires the coord presence | none |

OpenCode rebuilds the system text for each step and does not store it. The conversation's history stays the user's own.

Subagents are sessions with a parent. They get no hooks, and the parent's presence stays one row.

An adapter that is missing, slow or broken answers nothing and the session goes on. The only error thrown into OpenCode is a refusal.

## Identity

OpenCode sets `OPENCODE_SESSION_ID` in every shell its model runs. Manna and coord both name that session `opencode-` plus the first sixteen letters and digits of the id. It is the last variable they consider, so a Claude or Codex session started from an OpenCode shell is itself.

That order means an id OpenCode inherited from its own launcher would win. Before each shell starts, the plugin removes the variables on the [launch contract](../../docs/LAUNCH-IDENTITY.md)'s `clear` list, keeps a Manna pin only when both halves are usable, and passes the tmux pane on only when the process tree and tmux agree that it is this session's.

## Limits

- A subagent's shells carry the subagent's own id, set by OpenCode after the plugin runs. Claim and close Manna items from the main session.
- A command the user runs with `!` is named only while this OpenCode has exactly one main session; otherwise it has no identity.
- Quitting OpenCode sends no event. Coord finds the process gone instead.
- `agent-do manna dispatch --runtime opencode` refuses to start when OpenCode remembers another effort for the model (`model.json` in its state directory): OpenCode would use the remembered one. An effort the model does not offer is dropped by OpenCode without a word.

## Test

```bash
python3 tests/test_opencode_hooks.py
```

The suite writes only to temporary directories and does not start OpenCode. The plugin part needs Node.

## Repository hygiene

The shared touch recorder pins HEAD at prompt entry and exports it as
`baseline_head` in this session's turn manifest. Source deltas stay relative to
that commit even after a mid-turn commit. Legacy manifests without the field
use HEAD; `null` denotes an unborn baseline. Pre/post tool snapshots attribute
edits and shell output; overlapping output without a clear owner stays
unattributed.

The canonical Stop gate runs `agent-do hygiene lint` on those paths and checks
deep docs and CLI parity after canonical doc changes, public module additions,
CLI/manifest edits, moves and deletions. Deterministic findings allow at most
two blocks, with the second requiring fewer findings. Git guards inspect staged
content and outgoing trees, including branch-horizon coupled-doc review.

After deterministic lint passes, substantive interactive code can receive
first-principles review with a rival model lab preferred. Manna worker sessions
are exempt. Inline review has at most 22 seconds within the hook's 26-second
internal budget and 30-second runner limit. `agent-do hygiene lint --review
--json` permits 120 seconds. Clean receipts bind the root, baseline, source and
touched tests. Architectural review allows one block; an unchanged retry or an
unavailable review releases with a residual or unavailable receipt, never a
clean review claim. Receipts alone do not continue the turn.

`AGENT_DO_HYGIENE=0` opts out. SessionStart installs Git guards idempotently and
preserves existing hooks. The [hygiene contract](../../tools/agent-hygiene/README.md#interactive-architectural-review)
details eligibility, AI configuration and receipt reuse.

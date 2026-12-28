# Codex hook bundle for agent-do

This directory ships the Codex-specific install bundle that mirrors what
`install.sh` does for Claude Code. Installed wrappers in `~/.codex/hooks/` use
`runpy.run_path` (Python) or `exec` (Bash) to delegate to the canonical hooks in
`<repo>/hooks/codex/` and `<repo>/hooks/claude/`, keeping one source of truth
across runtimes. Codex supports `hookSpecificOutput.additionalContext` on
`SessionStart`, `UserPromptSubmit`, `PreToolUse`, and `PostToolUse`, plus
single-bounce `decision: "block"` continuations on `Stop`.

The coordination doorbell shares `hooks/claude/agent-do-coord-doorbell.py`,
registered on `UserPromptSubmit` and `Stop` by `hooks.json.example`. It emits
only a fixed request to read Coord, never a need or drop payload. Prompt
submission adds context; `Stop` requests at most one continuation and respects
`stop_hook_active`. Existing Codex `notify` configuration is untouched. See
[coordination doorbell](../../docs/INTEGRATION.md#coordination-doorbell) for
delivery details.

## Install

```bash
./install.sh --codex --register-hooks
```

`install.sh` installs all 12 wrappers into `~/.codex/hooks/` automatically when
`~/.codex/` is present (or when `--codex` is passed) and merges
`hooks/codex/hooks.json.example` into `~/.codex/hooks.json` idempotently when
`--register-hooks` or interactive confirmation is given (`--uninstall` removes
only the entries `install.sh` owns).

## Installed hook wrappers (12)

Only hooks that route agents toward `agent-do` tools, manage `agent-do` state,
or enforce `agent-do` contracts ship here. Personal productivity hooks (git
auto-commit, custom notifications, or personal shell shortcuts) belong in your
own dotfiles, not in this repository.

| Installed wrapper (`~/.codex/hooks/`) | Event(s) | Canonical source | Role |
|---|---|---|---|
| `agent-do-session-start.py` | `SessionStart` (`startup\|resume`) | `hooks/codex/agent-do-session-start.py` | Injects Manna board context, drift greeting, Coord status, tooling suggestions, and design contract state (0 bytes of ZPC memory dumped at startup). |
| `agent-do-prompt-router.py` | `UserPromptSubmit` | `hooks/codex/agent-do-prompt-router.py` | Emits high-confidence tool routing and Coord focus reminders. |
| `agent-do-now-stamp.py` | `UserPromptSubmit` | `hooks/claude/agent-do-now-stamp.py` | Emits current local timestamp, turn gap, and elapsed session duration. |
| `agent-do-coord-doorbell.py` | `UserPromptSubmit`, `Stop` | `hooks/claude/agent-do-coord-doorbell.py` | Surfaces pending Coord bells on prompt entry and requests a single continuation on `Stop` when unread bells exist. |
| `agent-do-pretooluse-check.py` | `PreToolUse` (`Bash`) | `hooks/codex/agent-do-pretooluse-check.py` | Nudges raw shell commands toward structured `agent-do` equivalents and warns on destructive/sensitive verbs. |
| `agent-do-zpc-trigger.py` | `UserPromptSubmit`, `PreToolUse` | `hooks/claude/agent-do-zpc-trigger.py` | Fires leased, code-anchored ZPC v2 sensor tripwires (`prompt`, `command`, `path`) right before matching actions. |
| `agent-do-touch-ledger.py` | `PostToolUse` | `hooks/codex/agent-do-touch-ledger.py` | Appends edited file paths to the flock-synchronized per-session touch ledger (`lib/touch_ledger.py`). |
| `agent-do-design-check.py` | `PostToolUse` | `hooks/claude/agent-do-design-check.py` | Runs sub-100ms offline `agent-do design audit --fast` checks on edited UI files in `DESIGN.md` repositories. |
| `agent-do-design-stop-gate.py` | `Stop` | `hooks/claude/agent-do-design-stop-gate.py` | Holds turn completion once (`decision: "block"`) when modified UI files in the session touch ledger lack a fresh `design audit` receipt. |
| `agent-do-prose-lint.py` | `UserPromptSubmit` (5s), `PostToolUse` (10s) | `hooks/claude/agent-do-prose-lint.py` | Marks the turn watermark at prompt entry; after each tool call records touched documents, generator scripts, and output directories, and reports every `deai` finding for a directly written document with anchors and `cuts_needed`. |
| `agent-do-prose-stop-gate.py` | `Stop` (30s) | `hooks/claude/agent-do-prose-stop-gate.py` | Lints every document the turn produced (`--register auto`), blocks with the full report while findings remain and hits keep falling, and releases after at most two blocks. |
| `agent-do-hygiene-stop-gate.py` | `Stop` (30s) | `hooks/claude/agent-do-hygiene-stop-gate.py` | Checks the session turn manifest, with at most two blocks and visible waiver or residual receipts. |
| `agent-do-pulse-record.sh` | `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop` | `hooks/claude/agent-do-pulse-record.sh` | Records non-blocking six-state session pulse telemetry into Coord. |

`hooks.json.example` in this directory is the canonical Codex registration
template consumed by `install.sh`.

## Repo resolution

Generated wrappers and Codex adapter scripts resolve the repository root in this
order:

1. `AGENT_DO_REPO` environment variable
2. `~/.agent-do/install-path` breadcrumb (written by `install.sh`)
3. Dynamic relative path / `PATH` resolution from the canonical checkout (falling back to exiting `0` cleanly if the repository was moved without re-running `install.sh`)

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

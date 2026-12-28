# Factory Droid hooks

These adapters give Factory Droid 1.38+ the agent-do session, routing,
file tracking, and completion checks implemented in [the canonical hooks](../claude/).
They use [hook_runner.py](../../lib/hook_runner.py) for execution and time limits.

## Configuration

[settings.hooks.example.json](settings.hooks.example.json) is a reference for
the `hooks` member of `~/.factory/settings.json`. Replace each absolute path
with the location of this checkout. Merge those entries with existing settings.
The template does not install anything; installer integration is a separate change.

Factory also reads standalone `hooks.json` files, where event names live at
the top level. Do not paste this wrapped settings template into that file.
An event in `hooks.json` overrides the same event in `settings.json` in the
same directory. See the [Factory hook reference](https://docs.factory.com/harness/hooks).

| Event | Adapter | Canonical work |
| --- | --- | --- |
| SessionStart | agent-do-session-start.py | Session identity exports and session context |
| UserPromptSubmit | agent-do-prompt-router.py | Routing, prose turn start, hygiene baseline |
| PreToolUse | agent-do-pretooluse-check.py | Shell guidance and hygiene snapshot |
| PostToolUse | agent-do-posttooluse.py | Touch ledger, design check, prose check |
| Stop | agent-do-stop-gate.py | Design, prose, and hygiene completion gates |
| SessionEnd | agent-do-session-start.py | Coord retirement and existing-board reconciliation |

The session adapter distinguishes start from end using `hook_event_name`.
PreToolUse observes all tools so file edits have a baseline before they run.
`Execute` becomes `Bash`, `Create` becomes `Write`, and `ApplyPatch` becomes
`apply_patch`. `Edit`, `Write`, and `MultiEdit` keep their names. Shell results
reach the prose and hygiene ledgers; edits also reach the design check.

## Identity and output

Identity comes from `session_id`, `sessionId`, or `conversation_id`, in that
order, then `DROID_SESSION_ID` or `FACTORY_SESSION_ID`. An unnamed event does
no work. Every event sanitizes inherited runtime markers using the shared
launch contract and calls `hook_identity.session_updates(..., "droid")`.
Unpinned sessions use their native Droid identity for Coord. A complete
explicit Manna pin keeps its existing Coord identity, or its Manna name when
no Coord name was supplied. The native `DROID_SESSION_ID` remains available.

SessionStart appends shell-quoted exports to `FACTORY_ENV_FILE` and/or
`CLAUDE_ENV_FILE` when supplied. Factory documents the latter as its persistence
path. Pin values stay in the inherited child environment: they are never
printed or copied into export files. JSON carries context and decisions;
Factory does not document a JSON `env` return field, so the adapter does not
emit one. Without an export file, hook children still receive the sanitized
identity, but this adapter cannot update later command shells.

Repo discovery uses `AGENT_DO_REPO`, the `~/.agent-do/install-path` breadcrumb,
then the adapter's checkout. An explicit missing repo stays unavailable.
Missing hooks, malformed input, subprocess timeouts, and unwritable export
files are silent. The adapters return exit zero. Each canonical hook keeps
its own timeout; template timeouts allow for the sum of sequential checks.

Explicit JSON denials and blocks survive translation. The current canonical
shell preflight emits advisory guidance, so a routing nudge does not become
a refusal. Stop blocks include each gate's reason; informational receipts
alone do not continue the turn. Continuation flags reach the canonical gates,
which own their retry limits. No model routing or desktop bootstrap dialog is
enabled by default. Inherited explicit hook settings remain effective.

## Verification

From the checkout root:

```bash
python3 tests/test_droid_hooks.py
```

The suite executes adapters against recorder fixtures and real canonical hooks
in isolated homes and projects. Fixtures cover explicit deny/allow replies;
real checks cover shell guidance, file ledgers, design gating, prose checks,
and non-repository lifecycle events. It does not start Droid, install hooks,
make model requests, or exercise a live Factory session.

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

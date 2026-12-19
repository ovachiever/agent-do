# Cursor hook bundle for agent-do

These adapters support Cursor IDE Agent and terminal `cursor-agent` / `agent`.
They normalize Cursor events before invoking the canonical owners in
`hooks/claude/`, then return the response fields for that Cursor event.

## Registration

`hooks.json.example` is the version 1 user-hook configuration. Its commands run
from `~/.cursor/`, with all six Python files in `~/.cursor/hooks/`:

| File | Cursor event | Canonical work |
|------|--------------|----------------|
| `agent-do-session-start.py` | `sessionStart` | Session bootstrap and identity |
| `agent-do-prompt-router.py` | `beforeSubmitPrompt` | Touch baseline, prose turn, prompt routing |
| `agent-do-pretooluse-check.py` | `preToolUse` | Touch snapshot for every tool, shell checks for `Shell` |
| `agent-do-posttooluse.py` | `afterFileEdit`, `afterShellExecution` | Touch attribution, file design checks, prose lint |
| `agent-do-stop-gate.py` | `stop` | Design, prose, and hygiene gates |
| `cursor_compat.py` | Shared | Event normalization, child environment, response translation |

Installer migration is owned by `mn-48a083`. It must copy these six files and
replace the older agent-do registrations and generated Claude passthrough
wrappers. This bundle's six registrations replace the previous fourteen;
appending them would run gates twice. Unrelated user hooks must be preserved.
Do not treat the older installer in this branch as acceptance of that migration.

The adapters resolve the checkout through `AGENT_DO_REPO` or
`~/.agent-do/install-path`. Canonical hooks run from the event's project
`cwd`, or its first usable `workspace_roots` entry. Their paths are absolute.

## Session identity

The native id comes from `conversation_id`, then `session_id`, then the
pre-exported `CURSOR_SESSION_ID`. The last form supports a dispatch that minted
its id with `cursor-agent create-chat` before launching the worker.

An unpinned session exports `CURSOR_SESSION_ID` and `AGENT_DO_COORD_SESSION`
with the same native id. The shared identity helper blanks inherited runtime
identity candidates and incomplete Manna pins. Each hook's child processes
receive the same environment, even if Cursor has not propagated the
`sessionStart` exports yet. A launcher's `CLAUDE_ENV_FILE` is never written.
An event with no native identity cannot start a session or submit a prompt.

A complete explicit `MANNA_SESSION_ID` and `MANNA_SESSION_TOKEN` pair retains
its ownership proof and coordination identity. `CURSOR_SESSION_ID` remains
available beside the pin. No adapter prints pin values to diagnostics.

## Event and response contracts

- Prompt events become `UserPromptSubmit` and initialize both turn ledgers.
- `Shell` inputs become canonical `Bash` inputs. File events become `Edit`
  inputs with `tool_input.file_path`. Shell completion carries its command,
  output, and supplied exit status into `PostToolUse`.
- Session and prompt gates return `continue`; tool gates return `permission`
  and any explanation. Context uses `additional_context`.
- Stop gates aggregate all blocking reasons into one `followup_message`.
  Clean completion returns `{}`. Nonblocking receipts go to stderr, without
  scheduling another turn. `loop_count` preserves the design gate's bounded
  continuation behavior; prose and hygiene retain their own progress limits.
- Missing hooks, crashes, timeouts, and invalid canonical JSON block session,
  prompt, and tool admission or request a Stop follow-up. An unavailable gate
  is never reported as passing.

The template budgets the whole event pipeline. Stop allows 65 seconds for
three sequential gates, including the prose and hygiene checks' longer budgets.
Tab inline completions are outside this bundle.

## Verification

From the checkout, build the local Manna prerequisite if needed, then run:

```bash
cargo build --offline --locked --manifest-path tools/agent-manna/Cargo.toml
python3 tests/test_cursor_cli_hooks.py
```

The suite executes copied adapters from a temporary `~/.cursor/` directory
against real canonical hooks, ledgers, Manna identity, and Coord identity.
Runtime ancestry is a process fixture, not a launched desktop app or a model
session. Transport fault and response tests explicitly inject canonical
failures. These receipts do not establish installed IDE or live chat acceptance.

For overall registration, see [Integration](../../docs/INTEGRATION.md).
For launch environment rules, see [Launch identity](../../docs/LAUNCH-IDENTITY.md).

# Amp plugin for agent-do

The Amp plugin routes thread lifecycle events through agent-do's canonical Python hooks. It provides session context, prompt routing, command refusals, file attribution, and prose, design and hygiene Stop gates.

The event contract was read from `amp plugins show-docs` on Amp `0.0.1797681644-gfa46c7`, released December 19, 2026. `amp tools show shell_command` confirms that its input has `command`, `workdir` and `timeout_ms`, with no environment field.

## Files and installation boundary

`agent-do.ts` exports the `@ampcode/plugin` entry point and a static description. Its managed header and `STAMPED_ADAPTER` slot are consumed by the installer. The intended destinations are `~/.config/amp/plugins/agent-do.ts` and `~/.agent-do/hooks/amp/agent-do-amp-hook.py`. Installer integration belongs to `mn-48a083`; this package does not install itself.

`agent-do-amp-hook.py` delegates to `lib/hook_runner.py` and the existing scripts in `hooks/claude/`. Its `Contract` response supplies the launch identity clear list, explicit Manna pin requirements and event budgets. Hooks run with AI disabled unless the environment explicitly enables it.

## Event mapping

| Amp event | Hook | Result |
|---|---|---|
| `session.start` | SessionStart | Context saved for the next `agent.start` on that thread |
| `agent.start` | UserPromptSubmit | Hidden context appended through `AgentStartResult.message` |
| `tool.call` | PreToolUse | Explicit refusal becomes `reject-and-continue`; allowed shell input receives identity exports |
| `tool.result` | PostToolUse | File and shell completions update the canonical ledgers, including failed completions |
| `agent.end` | Stop | Explicit block requests a bounded continuation; errors and cancellations never continue |

Callbacks serialize within each thread, so a completed tool's ledger update precedes its Stop gate. Original tool inputs are retained until their results arrive, keeping the identity prefix out of file attribution. Context from tool hooks is delivered on the next `agent.start`.

## Shell identity

Amp's shell helper recognizes `Bash` and `shell_command`. The plugin modifies only the input field that exactly matches the helper's command, preserving other input fields. It prepends POSIX shell exports, without wrapping the original command or consuming its stdin. Its exit status remains the original command's status.

Unpinned shells clear foreign launch identities and export `AMP_THREAD_ID` and `AGENT_DO_COORD_SESSION` as the event's thread ID. Manna and Coord resolve `amp-` followed by the first sixteen alphanumeric characters of that ID. A complete explicit `MANNA_SESSION_ID` and `MANNA_SESSION_TOKEN` pin stays intact and owns the Coord identity. Secret values are read inside the shell and never inserted into tool arguments.

Shells clear inherited tmux markers. The Python adapter independently asks the canonical pane verifier before passing pane metadata to hooks. The shared runtime registry and pulse-attribution extensions belong to Wave 2, `mn-48a083`.

## Bounds and verification

The contract handshake has a ten-second deadline. Each event uses its validated adapter budget, capped at 120 seconds. Missing adapters, invalid replies and timeouts fail open. Timeouts kill the detached adapter process group, including its children. Output is limited to one MiB.

A turn can receive one ordinary gate continuation and at most two hygiene continuations. A new user message resets these counters. Amp receives a total continuation ceiling of three. A receipt without an explicit block does not continue the turn. Amp exposes no session-end event in this API, so this plugin does not invent one.

```bash
cargo build --manifest-path tools/agent-manna/Cargo.toml --bin manna-core
python3 tests/test_amp_plugin_hooks.py
```

The tests execute the TypeScript plugin in Node, run the adapter over fixture hooks, exercise real Manna and Coord identity in an isolated repository, and verify process-group timeout cleanup. They require a Node release that supports TypeScript stripping and a built Manna binary. They do not run inference or launch desktop apps.

The isolated native `amp plugins exec` smoke loaded the candidate and handled a `tool.call` fixture with exit zero. The `amp plugins list` attempt could not load global plugins because it could not connect to ampcode.com. Full discovery and installed lifecycle acceptance remain separate gates.

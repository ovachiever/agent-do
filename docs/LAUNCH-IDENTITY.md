# Launch identity (`launch-identity/1`)

What a launcher must do so that the agent it starts is itself in Manna and coord, and never the session that started it. Holy is the first consumer; anything that starts `claude`, `codex` or `agy` from inside another agent's environment is bound by the same rules.

The machine-readable form is [`lib/launch-identity.json`](../lib/launch-identity.json). This page explains it. `tests/test_antigravity_identity.py` builds its leaked environment from that file's `clear` list, so the list is exercised, not just declared.

## Who a session is

| Runtime | Executable | The session is | It reaches agent-do through |
|---|---|---|---|
| Claude Code | `claude` | the hook payload's `session_id` | the environment: the session-start hook exports `CLAUDE_SESSION_ID` and `AGENT_DO_COORD_SESSION` |
| Codex | `codex` | the thread id | the environment: Codex exports `CODEX_THREAD_ID` to every shell |
| Antigravity CLI | `agy` | the hook payload's `conversationId` | the process tree: the conversation is bound to the `agy` process, and calls beneath it resolve it by ancestry |

Manna derives the ownership proof the same way for all three: an HMAC of the runtime name and that opaque id under the machine-local key (`$AGENT_DO_HOME/manna/session-identity.key`). The board stores a label (`claude-…`, `codex-…`, `antigravity-…` plus the first sixteen alphanumerics of the id) and a digest of the proof. The label is for people. Only the proof holds a claim.

**The nearest runtime decides.** Every Manna and coord call walks its own ancestry to the nearest process named `claude`, `codex` or `agy`. An `agy` started inside a Claude session is Antigravity. A Claude session started inside `agy` is Claude.

## What a launcher does

1. **Clear the inherited identity.** Remove every variable in `clear` from the environment of the process you start. They are how one session's identity reaches another:

   `MANNA_SESSION_ID` `MANNA_SESSION_TOKEN` `CODEX_THREAD_ID` `CLAUDE_THREAD_ID` `CLAUDE_SESSION_ID` `CLAUDE_AGENT_ID` `AGENT_DO_COORD_SESSION` `AGENT_DO_COORD_PID` `AGENT_DO_COORD_PID_START` `AGENT_DO_COORD_RUNTIME` `AGENT_DO_COORD_MODEL` `AGENT_DO_COORD_ANCHOR_NAMES` `CLAUDECODE` `ANTIGRAVITY_CONVERSATION_ID`

   A tmux server keeps the environment it was started with and hands it to every pane. Clearing must happen in the command that starts the runtime (or in the server's global environment), not only in the process that asks for the pane.

2. **Supply nothing.** `launcher_supplies` is empty. No token, session id or label goes on the command line, into the prompt, or into the environment. Each runtime names its own session, and the proof is derived on the machine from that.

3. **Let agent-do run outside `agy`'s terminal sandbox.** Inside it, commands cannot execute an agent-do installed under your home directory and cannot read the process table. Give the session a `command(agent-do)` allow rule in Antigravity's permissions ([sandbox reference](https://antigravity.google/docs/sandbox?tab=cli): a `command` allow rule lets a matching command run without prompting, inside or outside the sandbox).

4. **Read the participant back.** After the session's first hook has run, `agent-do coord peers --json` carries its row: `runtime`, `session` (the native id, spelled exactly), and `manna.session` / `manna.proof`. Find the row by `session` equality. A claim belongs to the row whose `manna.proof` equals the board's `claim_token_hash`. Match on equality and on nothing shorter.

5. **Resume by the native id.** For Antigravity that is `agy --conversation <conversation id>`. The resumed process is new; its hook names the same conversation; the label and proof are the same, so its claims are still its own.

A launcher that wants a scripted lane with a fixed identity sets `MANNA_SESSION_ID` and a secret `MANNA_SESSION_TOKEN` on purpose. That pair is a bearer credential under every runtime: whoever holds both is that session. It is on the `clear` list for exactly that reason.

## Antigravity in detail

`agy` gives its conversation id to its hooks as `conversationId` on stdin ([hooks reference](https://antigravity.google/docs/hooks/)). So the identity is bound to the process:

- The agent-do hook (`hooks/antigravity/agent-do-antigravity-hook.py`) hands the payload to `manna identity --bind-hook antigravity`. Manna finds the `agy` process above the hook and records the conversation against that pid and its start time, under `$AGENT_DO_HOME/manna/host-sessions/antigravity/` (mode 0600).
- Every later call beneath that `agy` process is that conversation. Coord asks Manna for it, so there is one owner of the binding.
- Beneath `agy`, nothing in the environment names the session. The `clear` variables are ignored there even when a launcher left them set, a model label in the environment is ignored, and a terminal on stdin does not make the caller the operator. That last point matters: `agy` gives every command it runs a terminal on stdin.

`agy` also sets `ANTIGRAVITY_CONVERSATION_ID` in the environment of its hooks and commands. agent-do never reads it as an identity, because a command line can set it to anything. It reads it as a marker for the one case the ancestry cannot settle (next table, last row).

Four states, visible in `agent-do coord whoami --json` as `native_identity.status` and in `agent-do manna identity --json`:

| State | When | Manna | Coord |
|---|---|---|---|
| `bound` | the hook has run for this `agy` process | `antigravity-<16>` with its proof; a `host` block names the conversation and the `agy` pid | `session-<12>`, `runtime: antigravity`, anchored to the `agy` process |
| `unbound` | `agy` is the nearest runtime and no hook has run for it | refuses, exit 2, naming the hook | a session keyed to the `agy` process, holding no Manna identity, with the reason |
| `pinned` | a complete explicit Manna pin is set | the pinned lane | that lane's own coord pins, as under any runtime |
| unverified | the shell carries `agy`'s marker and no runtime is visible above it: inside the terminal sandbox, or a job detached from `agy` | refuses, exit 2, naming the sandbox | refuses, exit 2, the same way |

What follows from binding to pid and start time:

- **Repeated tools** in one conversation are one actor.
- **A second conversation** is a second actor, in the same pane or another.
- **A recycled pane or pid** inherits nothing: a different process has no binding until its own hook runs, and a binding left by an earlier process with the same pid carries another start time and is ignored.
- **Resume** keeps the actor, because the proof comes from the conversation id and not from the process.

### Hooks

`./install.sh --antigravity` installs one wrapper under `~/.agent-do/hooks/antigravity/` and registers one named entry, `agent-do`, in `~/.gemini/config/hooks.json` (with `--register-hooks`, or after asking; otherwise it prints the entry). That file is shared by the Antigravity CLI, app and IDE, so the installer leaves every other entry alone and refuses a file it cannot parse. The entry registers `SessionStart`, `PreInvocation`, `PreToolUse` for `run_command`, and `Stop`.

The hook binds, registers coord presence, and forwards pulse telemetry. It never gates a tool and never injects context. Where no `agy` process is above it (the app, the IDE) the bind is refused and the hook does nothing. What Antigravity does and does not offer, stated plainly:

- **`SessionStart` fires for a new conversation only.** A resumed one is first seen at `PreInvocation`, so every registered event binds.
- **No session-end event.** A session is retired when its `agy` process ends, which coord verifies from the anchor. There is no `coord stop` on exit.
- **No prompt-submit or notification event.** A turn is counted from `PreInvocation` when the prompt changes, and coord's `needs-user` pulse state is never set by this hook.
- **No hook, no identity.** A session whose hook is not registered, is switched off, or has not run yet is `unbound`. `install.sh` reports which of the CLI, the wrapper and the registration is missing; `agy -p "/hooks"` lists what is loaded. A session started before the hook was registered stays unbound until it is restarted or resumed.

Registering a hook signs nobody in and starts nothing. `agy` uses its own sign-in.

## What this is not

- **Not a defense against a hostile process running as you.** The binding file and the machine-local key are yours, and so is anything you run. This contract prevents inheritance and mix-ups between sessions.
- **Not per-subagent.** A binding is per `agy` process. If one process runs several conversations at once (subagents running commands in parallel), a command can resolve to whichever of them bound last. Ordinary single-conversation sessions are unaffected.
- **Not the desktop app.** Only a process named `agy` is recognized. The Antigravity app and IDE resolve as before.
- **Not a fix for sessions already running.** A Claude session that inherited another session's `CLAUDE_SESSION_ID` keeps it until a launcher clears the variable; the Claude session-start hook still leaves an inherited value in place.

## What has been run against the real CLI

`agy` 1.5.9 on macOS, consumer Google sign-in, 2026-11-16, in a disposable repository with the hook registered in that repository's own `.agents/hooks.json`, started from inside a Claude session whose environment carried another session's `CLAUDE_SESSION_ID` and `AGENT_DO_COORD_SESSION`:

- **Hooks.** Every event's payload carried `conversationId`, equal to the `conversation_id` in `agy`'s own result. Hooks ran as direct children of the `agy` process, outside its sandbox, with a pipe on stdin. The adapter bound the conversation on `SessionStart` for a new conversation and on `PreInvocation` for each resume.
- **Beneath the real `agy` process**, with the inherited Claude variables present: `manna identity` answered `antigravity-<16>` bound to that process's pid and start time; `coord whoami` answered `session-<12>`, `runtime: antigravity`, a verified runtime anchor and the same proof; claim, list, show, a drop addressed to the item, release and re-claim all ran as that actor. Four processes resumed one conversation and derived one label.
- **A second conversation** was a second actor, and its attempts to release and close the first one's item were refused by name.
- **A tool call** (`run_command`) was a direct child of the `agy` process, seen from outside. Inside, it ran in the terminal sandbox with a terminal on stdin and `ps` not permitted. There the base build answered with the launching Claude session's label; this build refused, in Manna and in coord.

Not run against the real CLI: a tool call outside the sandbox resolving the bound identity (the pieces above are each observed, their combination is covered only by the stand-in suite), the global `~/.gemini/config/hooks.json` registration, an interactive session, subagents, and Linux. The receipts are indexed in the `mn-9c9959` handoff.

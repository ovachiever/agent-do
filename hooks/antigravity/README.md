# Antigravity CLI hook bundle for agent-do

One hook, registered for four events, gives an Antigravity CLI (`agy`) session its agent-do identity. Without it the session has none: `agent-do manna` refuses with exit 2 and `agent-do coord whoami` reports `native_identity.status: "unbound"`.

## Why Antigravity needs a hook for this

Claude Code and Codex put a session id in the environment of every shell they run. `agy` does not. Its conversation id reaches a command only as `conversationId` in the JSON it writes to its hooks' stdin ([hooks reference](https://antigravity.google/docs/hooks/)). The hook hands that payload to `manna identity --bind-hook antigravity`, which binds the conversation to the `agy` process above it; every later `agent-do` call beneath that process resolves the conversation by walking its ancestry. Nothing in the environment is read for identity there, so an `agy` started from inside a Claude or Codex session is never that session.

The contract, including what a launcher must clear, is in [docs/LAUNCH-IDENTITY.md](../../docs/LAUNCH-IDENTITY.md).

## Install

```bash
./install.sh --antigravity --register-hooks   # wrapper + the one entry in ~/.gemini/config/hooks.json
./install.sh --antigravity --print-only       # wrapper only; prints the entry to merge by hand
```

`install.sh` picks the Antigravity bundle up on its own when `agy` or `~/.gemini/antigravity-cli/` is present. It writes a wrapper to `~/.agent-do/hooks/antigravity/` that delegates to this directory, so a `git pull` updates the hook without reinstalling.

`~/.gemini/config/hooks.json` is shared by the Antigravity CLI, app and IDE. The installer adds or updates the entry named `agent-do` and leaves everything else in the file alone. It backs the file up before writing, writes nothing when nothing changed, keeps an `"enabled": false` you set, and refuses a file it cannot parse. `./install.sh --uninstall` removes that entry and the wrapper.

Inside `agy`, `/hooks` lists what is loaded. A session that was already running when the hook was registered stays unbound until you restart or resume it.

## What each file does

| File | Role |
|---|---|
| `agent-do-antigravity-hook.py` | The adapter. Binds the conversation, registers coord presence the first time a process is bound, forwards pulse telemetry. Replies with the neutral answer for every event and exits 0 whatever happens. |
| `agent-do-antigravity-register.py` | `print`, `apply`, `remove`, `status` for the `agent-do` entry in `hooks.json`. `install.sh` calls it. |
| `hooks.json.example` | The entry as `print` emits it, with a placeholder path. |

## Events

| Event | What the hook does |
|---|---|
| `SessionStart` | bind; `coord touch`; presence carries the model `agy` reports. Fires for a new conversation only |
| `PreInvocation` | bind (this is the first event of a resumed conversation); pulse `working`, and a new turn when the prompt changed |
| `PreToolUse` (`run_command`) | bind, just before the shell that may run `agent-do`; pulse activity |
| `Stop` | bind; pulse `finished` (`failed` when the payload's `error` is set) |

Every event binds, and presence and pulse are written only after a bind succeeded. `hooks.json` is shared with the Antigravity app and IDE; there no `agy` process is above the hook, the bind is refused, and the hook does nothing.

`PreToolUse` is scoped to `run_command` so no other tool call pays for the hook. The handlers set no timeout and take Antigravity's default.

Antigravity has no session-end, prompt-submit or notification event. So there is no `coord stop` when a session exits (coord verifies the `agy` process gone instead), and this hook never sets coord's `needs-user` pulse state.

## The terminal sandbox

`agy` can run commands inside a terminal sandbox, and did so by default in the headless runs this bundle was checked against (agy 1.5.9). Inside it a command cannot execute an agent-do installed under your home directory, and cannot read the process table, which is how agent-do finds the `agy` process. Hooks are not sandboxed, so binding still works; it is the agent's own `agent-do` commands that need to leave the sandbox. Allow them in Antigravity's permissions:

```json
{ "permissions": { "allow": ["command(agent-do)"] } }
```

A shell that carries `agy`'s `ANTIGRAVITY_CONVERSATION_ID` and has no runtime visible above it (the sandbox, or a job detached from `agy`) is refused an identity by both Manna and coord, exit 2. It is never given the environment's or the terminal's.

## Checking it

```bash
agent-do coord whoami --json    # runtime, native_identity.status, the bound Manna proof
agent-do manna identity --json  # label, proof, and a host block naming the conversation and the agy pid
AGENT_DO_ANTIGRAVITY_HOOK_LOG=/tmp/agy-hook.log agy   # one line per hook run: event, conversation, bound or why not
```

The trace records event names, the conversation id and outcomes. It never records the prompt or a tool's arguments.

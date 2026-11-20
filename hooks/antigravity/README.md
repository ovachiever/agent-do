# Antigravity CLI hook bundle for agent-do

One hook, registered for four events, gives an Antigravity CLI (`agy`) session its agent-do identity. Without it the session has none: `agent-do manna` refuses with exit 2 and `agent-do coord whoami` reports `native_identity.status: "unbound"`.

## Why Antigravity needs a hook for this

Claude Code and Codex put a session id in the environment of every shell they run, and agent-do trusts it. `agy` names its conversation to its hooks, as `conversationId` in the JSON it writes to their stdin ([hooks reference](https://antigravity.google/docs/hooks/)). The hook hands that payload to `manna identity --bind-hook antigravity`, which binds the conversation to the `agy` process above it; every later `agent-do` call beneath that process resolves the conversation by walking its ancestry. Nothing in the environment is read for identity there, so an `agy` started from inside a Claude or Codex session is never that session.

## What makes a bind count

The hook only nominates a conversation. Manna takes it when these hold, and refuses otherwise:

1. The caller is a hook: it runs in the `agy` process's own session. `agy` starts every tool command in a session of its own, so running this hook (or the bind) as a command binds nothing.
2. The process above it is the signed Antigravity CLI, not merely something named `agy`.
3. That process holds Antigravity's presence lock for the named conversation, so it is really running it. A hook cannot name a conversation its own process is not running.
4. It is the only conversation that process's hooks have named. The first one named is the only one the process can be. Any other, of whatever kind, marks the process conflicted, and nobody is identified beneath it until the conversation is resumed in a process of its own.
5. No other running `agy` process is bound to the conversation, and the `agy` process was not itself started beneath another one. A resume takes a conversation once the earlier process has ended; an `agy` an agent starts from its own tools binds nothing.

What a hook names is put on the process's record before any of this is checked. A conversation that fails a check is on record as named and not taken: nobody is identified, and its next event asks again.

## Subagents cost the session its identity

A subagent's conversation runs inside its parent's `agy` process. Its hooks fire there under its own `conversationId`, its commands are started by that same process, and they interleave with the parent's. Nothing the kernel records tells a subagent's command from its parent's, and `ANTIGRAVITY_CONVERSATION_ID` is the command's own to change, so the marker cannot keep them apart either.

So from a subagent's first hook event, the process is conflicted and neither the subagent nor its parent is identified beneath it: `agent-do manna` and `agent-do coord` refuse with exit 2 and name both conversations. The parent's claims are still held by its proof. It acts on them again once that `agy` process has ended and the conversation is resumed in one of its own (`agy --conversation <id>`).

A session that needs its agent-do identity does not start subagents. This is why every event that comes before a command is registered: the hook is the only thing that sees a second conversation coming, and it must reach Manna before that conversation's first command runs.

The contract, including what a launcher must clear and how `agy` must be started, is in [docs/LAUNCH-IDENTITY.md](../../docs/LAUNCH-IDENTITY.md).

## Install

```bash
./install.sh --antigravity --register-hooks   # wrapper + the one entry in ~/.gemini/config/hooks.json
./install.sh --antigravity --print-only       # wrapper only; prints the entry to merge by hand
```

`install.sh` picks the Antigravity bundle up on its own when `agy` or `~/.gemini/antigravity-cli/` is present. It writes a wrapper to `~/.agent-do/hooks/antigravity/` that delegates to this directory, so a `git pull` updates the hook without reinstalling.

It also writes agent-do's own trust record, `~/.agent-do/manna/host-runtimes.json`, saying where the Antigravity CLI keeps its state (that is where the presence locks are). The record sits beside the session identity key and nothing of Antigravity's is written for it. The installer then says whether the installed `agy` is the signed code a bind requires. It checks the file's signature and never runs `agy`.

`~/.gemini/config/hooks.json` is shared by the Antigravity CLI, app and IDE. The installer adds or updates the entry named `agent-do` and leaves everything else in the file alone. It backs the file up before writing, writes nothing when nothing changed, keeps an `"enabled": false` you set, and refuses a file it cannot parse. `./install.sh --uninstall` removes that entry and the wrapper.

Inside `agy`, `/hooks` lists what is loaded. A session that was already running when the hook was registered stays unbound until you restart or resume it.

## What each file does

| File | Role |
|---|---|
| `agent-do-antigravity-hook.py` | The adapter. Binds the conversation, registers coord presence the first time a process is bound, forwards pulse telemetry. Replies with the neutral answer for every event and exits 0 whatever happens. |
| `agent-do-antigravity-register.py` | `print`, `apply`, `remove`, `status` for the `agent-do` entry in `hooks.json`; `trust` and `trust-status` for the trust record in agent-do's home. `install.sh` calls it. |
| `hooks.json.example` | The entry as `print` emits it, with a placeholder path. |

## Events

| Event | What the hook does |
|---|---|
| `SessionStart` | bind; `coord touch`; presence carries the model `agy` reports. Fires for a new conversation only |
| `PreInvocation` | bind (this is the first event of a resumed conversation); pulse `working`, and a new turn when the prompt changed |
| `PreToolUse` (`run_command`) | bind, just before the shell that may run `agent-do`; pulse activity |
| `Stop` | bind; pulse `finished` (`failed` when the payload's `error` is set) |

Every event binds (the same conversation again changes nothing and checks nothing), and presence and pulse are written only after a bind succeeded. `hooks.json` is shared with the Antigravity app and IDE; there no `agy` process is above the hook, the bind is refused, and the hook does nothing.

`PreToolUse` is scoped to `run_command` so no other tool call pays for the hook. The handlers set no timeout and take Antigravity's default. Keep all four events: an entry trimmed to fewer can let a second conversation's command run before anything has marked the process.

Antigravity has no session-end, prompt-submit or notification event. So there is no `coord stop` when a session exits (coord verifies the `agy` process gone instead), and this hook never sets coord's `needs-user` pulse state.

## The terminal sandbox

`agy` can run the agent's commands inside a terminal sandbox, and does so in `auto` mode, which is the mode a session with no saved mode starts in. Inside the sandbox a command cannot execute an agent-do installed under your home directory, cannot read the process table, and cannot see agent-do's store. Hooks are not sandboxed, so binding still happens. The agent's own `agent-do` commands are refused: by the sandbox itself, or by agent-do with exit 2 where it can run at all. Nobody is identified there, and in particular not the session that launched `agy`.

The sandbox is a setting of the session, not of a command. An allow rule such as `command(agent-do)` decides whether `agy` asks before it runs the command. It does not decide where the command runs. For a session whose agent should take part in agent-do, start `agy` with the sandbox off, for example for that session only:

```bash
agy --settings '{"agentMode": "", "enableTerminalSandbox": false, "permissions": {"allow": ["command(agent-do)"]}}'
```

Every command of that session then runs unsandboxed, not only agent-do. That is a choice to make knowingly; [docs/LAUNCH-IDENTITY.md](../../docs/LAUNCH-IDENTITY.md) says what was run against the real CLI in each mode.

A shell that carries `agy`'s `ANTIGRAVITY_CONVERSATION_ID` and has no runtime visible above it (the sandbox, or a job detached from `agy`) is refused an identity by both Manna and coord, exit 2. It is never given the environment's or the terminal's.

## Checking it

```bash
agent-do coord whoami --json    # runtime, native_identity.status, the bound Manna proof
agent-do manna identity --json  # label, proof, how it was resolved, and a host block naming the conversation and the agy pid
AGENT_DO_ANTIGRAVITY_HOOK_LOG=/tmp/agy-hook.log agy   # one line per hook run: event, conversation, bound or why not
```

The trace records event names, the conversation id and outcomes. When a bind is refused it records which refusal it was (`bind_state`: `not-a-hook`, `nested`, `not-genuine`, `not-this-process`, `elsewhere`, `conflict`, `unavailable`, `payload`). A subagent's events show as `conflict`, and so does every event of its parent after the subagent's first. It never records the prompt or a tool's arguments.

# Antigravity CLI hook bundle for agent-do

One hook, registered for five events, gives an Antigravity CLI (`agy`) session its agent-do identity and, once it has one, everything else agent-do does for a session: its context, its prompt and tool hooks, and Holy's pane state. Without it the session has none: `agent-do manna` refuses with exit 2 and `agent-do coord whoami` reports `native_identity.status: "unbound"`.

It is the only entry that may speak for an Antigravity session. An older bridge (`holy-and-agent-do`) did the second half by handing agent-do's Claude hooks the conversation as a Claude session id and writing to whatever pane its environment named; see [One voice per session](#one-voice-per-session).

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

On a machine whose other agent-do hooks are installed and in use, `./install.sh --antigravity-only` does the Antigravity part alone, by the same code: the wrapper, the trust record and, with `--register-hooks`, the entry. It writes nothing of Claude's, Codex's or Cursor's, installs no package and builds nothing. It needs `~/.agent-do/install-path` to name this checkout already, and exits 1 when a step did not do what was asked.

`install.sh` picks the Antigravity bundle up on its own when `agy` or `~/.gemini/antigravity-cli/` is present. It writes a wrapper to `~/.agent-do/hooks/antigravity/` that delegates to this directory, so a `git pull` updates the hook without reinstalling.

It also writes agent-do's own trust record, `~/.agent-do/manna/host-runtimes.json`, saying where the Antigravity CLI keeps its state (that is where the presence locks are). The record sits beside the session identity key and nothing of Antigravity's is written for it. The installer then says whether the installed `agy` is the signed code a bind requires. It checks the file's signature and never runs `agy`.

`~/.gemini/config/hooks.json` is shared by the Antigravity CLI, app and IDE. The installer adds or updates the entry named `agent-do` and leaves everything else in the file alone. It backs the file up before writing, writes nothing when nothing changed, keeps an `"enabled": false` you set, and refuses a file it cannot parse. `./install.sh --uninstall` removes that entry and the wrapper.

Inside `agy`, `/hooks` lists what is loaded. A session that was already running when the hook was registered stays unbound until you restart or resume it.

## What each file does

| File | Role |
|---|---|
| `agent-do-antigravity-hook.py` | The adapter. Binds the conversation, registers coord presence the first time a process is bound, forwards pulse telemetry, then hands a bound event to the lifecycle module. Exits 0 whatever happens. |
| `agent_do_antigravity_lifecycle.py` | What a bound session gets besides its identity: agent-do's own hook scripts, and Holy's pane state for a pane verified to be the session's. Loaded by the adapter; if it cannot load, identity is unaffected. |
| `agent-do-antigravity-register.py` | `print`, `apply`, `remove`, `status` for the `agent-do` entry in `hooks.json`; `retire-legacy` to switch off the older bridge entry; `trust` and `trust-status` for the trust record in agent-do's home. `install.sh` calls it. |
| `hooks.json.example` | The entry as `print` emits it, with a placeholder path. |

## Events

Every event binds first (the same conversation again changes nothing and checks nothing). Everything after the bind happens only when it succeeded: presence, pulse, scripts and pane state are all for a conversation bound to the `agy` process above the hook. `hooks.json` is shared with the Antigravity app and IDE; there no `agy` process is above the hook, the bind is refused, and the hook does nothing.

| Event | After the bind |
|---|---|
| `SessionStart` | `coord touch`; agent-do's session-start context, injected; Holy state `idle`, and the model `agy` reports. Fires for a new conversation only |
| `PreInvocation` | pulse `working` (this is the first event of a resumed conversation). Once per prompt: the coord doorbell, the prompt router and the zpc trigger, their context injected; Holy state `working` |
| `PreToolUse` (`run_command`) | pulse activity; agent-do's command check and zpc trigger. Advice rides on `allow`; a refusal is `deny` |
| `PostToolUse` (every tool) | pulse activity; Holy state `working`; for an edit, the touch ledger and the zpc trigger; for a scheduled wake-up, Holy's watcher |
| `Stop` | pulse `finished` (`failed` when the payload's `error` is set). A turn the model ended itself may be continued by a waiting coord drop or by the zpc write nudge; Holy state `finished`, `failed` or `idle` |

The scripts are the files Claude Code runs (`hooks/claude/`), fed the same payload shape with the conversation id as `session_id`, each with the timeout it is registered with for Claude. They run with every variable a launcher must clear removed, so a script beneath `agy` is the bound conversation by ancestry and one that has lost that ancestry is nobody. Nothing gives them the conversation as `CLAUDE_SESSION_ID`.

`PreToolUse` is scoped to `run_command` so no other tool call waits on the hook before it runs. A handler sets a timeout of its own only where the hook may need longer than Antigravity's default: the prompt, which runs three scripts, and the session start and a finished tool, which each write a state and a field to the pane behind a fresh look at who owns it. The gate before a command and the stop take the default. Keep all five events: an entry trimmed to fewer can let a second conversation's command run before anything has marked the process.

Antigravity has no session-end, prompt-submit or notification event. So there is no `coord stop` when a session exits (coord verifies the `agy` process gone instead), and this hook never sets coord's `needs-user` pulse state.

`AGENT_DO_ANTIGRAVITY_LIFECYCLE=off` in a session's environment keeps the hook to identity alone: the bind, coord presence and the pulse. No script runs, no context is injected and no pane is written.

### Permissions

**In the 2026-11-23 headless comparison, `allow` left the native permission policy in force.** The hook replies `allow` to say it has no objection, as it has since it only bound identity, and `deny` when agent-do's own command check refuses a command. It never sends `auto_approve`, and a script it runs cannot make it send anything else.

The Antigravity sources read before that comparison disagreed about `allow`:

| Source | What it says `allow` does |
|---|---|
| The hooks documentation bundled with the CLI (`~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs/hooks.md`, dated 2026-11-15) | "Automatically allow the tool execution." Its values are `allow`, `deny`, `ask` and `force_ask` |
| The public hooks reference (https://antigravity.google/docs/hooks/, read 2026-11-20) | "Allows the tool call to proceed, delegating to the next hook or default policy." It names a separate `auto_approve` for approving a call that would otherwise prompt |
| The CLI's changelog | mentions a `PreToolUse` hook "returning `auto_approve`" |

The [permission comparison, revision 4](../../.handoff/ANTIGRAVITY-ALLOW-COMPARISON-2026-11-20.md) recorded the installed `holy-and-agent-do` bridge answering exactly `allow` on CLI 1.5.15. Under the session's `request-review` policy, the headless `run_command` attempt was refused for lack of permission. With the same bridge reply and a separate fixture hook answering `auto_approve`, the command ran. Thus `allow` did not approve that command; the native policy remained in force, and the positive control showed that `auto_approve` could approve it.

That result is limited to the measured command, tool, policy and CLI build in headless mode. It does not show how an interactive session treats the reply, or establish other tools, policies or builds. Interactive policy preservation remains the installed field check's to show (`mn-bd79e4`).

### Holy's pane

Holy shows a session's state from options on its tmux pane, written by Holy's own helper (`~/Library/Application Support/Holy Ghostty/agent-state-hook.sh`). The helper writes to the pane `TMUX_PANE` names, on the server `TMUX` names, and does not ask whose pane that is. An `agy` started from an agent's pane inherits that agent's `TMUX_PANE`.

So the hook runs the helper, and writes the model label and watcher, only for a pane shown to be the session's own:

1. `TMUX` and `TMUX_PANE` both name something, and the socket exists and is the user's.
2. The server on that socket is the one `TMUX` names (the same server pid) and knows the pane.
3. The `agy` process above the hook runs on that pane's terminal.
4. The pane's own process is `agy` or is above it, and no other agent runtime (`claude`, `codex`, another `agy`) is the pane's process or stands between them.

Anything else writes nothing, and the trace says which check failed. The same verified pane, or none, is what the hook's children and coord's record are given. Every tmux command names the socket; the default server is never asked.

**A pane number is not the binding.** tmux gives the same number to whatever runs in the pane next. So what was verified is kept with it (the server's pid, the pane's own process and terminal, the `agy` process by pid and start time) and looked at again at each write, however long the hook's scripts took in between:

- before Holy's helper runs, the `agy` process must still be that process on that terminal, and tmux must still report that server, pane process and terminal;
- the model label and the watcher are set by one tmux command that compares the server, pane process and terminal with the ones verified and writes only if all three hold, so the comparison and the write are a single step on the server.

A pane whose process was replaced, or whose `agy` has exited, is left exactly as it is; the trace line carries `withheld:` and the reason, and nothing more is written through that binding. One gap is Holy's to close: the helper writes by pane number, so between this hook's look and the helper's own write there is the time the helper takes to start.

## One voice per session

`status` gives two answers and keeps them apart.

**The registration** is the narrower one: this hook is registered once and is on, its file is in place, and no other enabled entry that was read speaks for the session. `REGISTRATION_OK` or `REGISTRATION_NOT_OK`; `registration.ok` under `--json`.

**Ready** is the gate a launcher reads, and it is a session's: the registration is in order, and every place a hook can be loaded from for a session in `--project <dir>` was read or is not there, with nothing in them left open. `READY` or `NOTREADY`; `ready` under `--json`, in one object under the contract `antigravity-hooks-status/1`. With no `--project` the answer is `NOPROJECT` and `ready` is false: nothing was asked about a session.

The places read are the ones the CLI's bundled documentation names (`builtin/skills/agy-customizations/`, read on `agy` 1.5.14):

| Source | Where |
|---|---|
| The global file | `~/.gemini/config/hooks.json` |
| A workspace's own | `hooks.json` in `.agents`, `.agent`, `_agents` or `_agent`, in the project and in every directory above it. The walk does not stop at the repository root: the documentation says the CLI's does, that is not measured, and reading further can only find more |
| A plugin's | `hooks.json` at the root of each plugin in a `plugins` folder of any of those, and of the built-in plugins under `~/.gemini/antigravity-cli/builtin/plugins/` |

In what it reads, `status` reports:

- `DUPLICATE`: this same hook registered in a second place. That is a fact about the configuration. Which of the two the CLI runs is not claimed: on 1.5.14 a workspace entry carrying a global entry's name was listed as not loaded;
- `CONFLICT`: an entry whose command, or a script that command names, names the session in its environment, runs agent-do's own hooks, or writes Holy's pane state. The `holy-and-agent-do` registration is one by its name or its script's even when the script is not there to read;
- `INVALID`: a hooks file that applies to the session and could not be inspected (unreadable, not JSON, not an object, not a regular file);
- `UNVERIFIED`: an enabled entry that showed none of the above and whose behaviour could not be established: a script it names is missing or unreadable, or it runs a program that is not a script. It is named, and is neither called a second voice nor called clear;
- `UNCOVERED`: a source that exists and is not read here. A `plugins.json`, which names plugins kept elsewhere and is not followed; a `hooks.json` deeper inside a plugin than its root; a plugin that `~/.gemini/config/config.json` names and that is in no folder read here; a place that could not be examined.

`INVALID`, `UNVERIFIED` and `UNCOVERED` are gaps. One gap and the session is not ready, with the gap named, while the registration can still be in order. Ready never follows from a source that was left out. The object carries the reading as `effective_chain`: `covered`, the `sources` found with what became of each, the `gaps`, the `basis`, and `outside_this_reading`. It keeps `inspected`, `uninspected`, `unverified` and `others` (the conflicts and duplicates) beside it.

It reads files and runs nothing. It reads every script a command names (each word ending `.py` or `.sh`, and a program named by path that opens with `#!`) and the command's own text; it does not interpret shell. Two things are outside any reading of the disk, and the object says so: what the installed CLI itself lists under `/hooks`, which is the only thing that shows which sources it loads and in what order, and customization paths named in an agent's own discovery configuration.

### Migrating from the `holy-and-agent-do` bridge

That bridge is a script under `~/.gemini/config/hooks/` registered for the same events. Beside this hook it is a second voice: it gives agent-do's Claude hooks the conversation as `CLAUDE_SESSION_ID`, so a writer that outlives it records a Claude label for an Antigravity conversation, and it writes Holy's state to an inherited pane.

```bash
./install.sh --antigravity-only --register-hooks --antigravity-retire-legacy
```

For an existing agent-do installation, this registers the Antigravity hook and then switches the bridge's entry off (`"enabled": false`), without running the full installer. It deletes nothing, leaves the script where it is, and backs the file up first; setting `enabled` back to `true` undoes it. Without the last flag nothing of the bridge is touched and `status` says `NOTREADY`.

Two things the bridge did are not agent-do's and are not carried over. `retire-legacy` names them when it runs:

- **Personal hooks** it called from `~/.claude/hooks/` (a snapshot at the end of a turn, a formatter after an edit, a screenshot hint). Register them under an entry of your own.
- **Its `allow` reply to every tool call.** The bridge's own comment calls it a blanket auto-allow, but the measured headless command was refused despite that reply, as described under [Permissions](#permissions). This hook replies `allow` only before a command, not before every tool. The comparison establishes neither other tools nor interactive handling; this migration does not change the user's native permission policy.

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

The trace records event names, the conversation id and outcomes, and for a bound event the pane check: the pane taken as the session's, or the check that failed (`pane_check`). When a bind is refused it records which refusal it was (`bind_state`: `not-a-hook`, `nested`, `not-genuine`, `not-this-process`, `elsewhere`, `conflict`, `unavailable`, `payload`). A subagent's events show as `conflict`, and so does every event of its parent after the subagent's first. It never records the prompt or a tool's arguments.

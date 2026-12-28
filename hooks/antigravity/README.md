# Antigravity CLI hook bundle for agent-do

One hook, registered for five events, gives an Antigravity CLI (`agy`) session its agent-do identity and, once it has one, everything else agent-do does for a session: its context and its prompt and tool hooks. Without it the session has none: `agent-do manna` refuses with exit 2 and `agent-do coord whoami` reports `native_identity.status: "unbound"`.

It is the only entry that may speak for an Antigravity session. Older bridges have done the second half by handing agent-do's Claude hooks the conversation as a Claude session id and writing to whatever pane its environment named; see [One voice per session](#one-voice-per-session).

## Why Antigravity needs a hook for this

Claude Code and Codex put a session id in the environment of every shell they run, and agent-do trusts it. `agy` names its conversation to its hooks, as `conversationId` in the JSON it writes to their stdin ([hooks reference](https://antigravity.google/docs/hooks/)). The hook hands that payload to `manna identity --bind-hook antigravity`, which binds the conversation to the `agy` process above it; every later `agent-do` call beneath that process resolves the conversation by walking its ancestry. The command must also carry a valid `ANTIGRAVITY_CONVERSATION_ID` matching that root. Inherited Claude or Codex variables never name the actor there.

## What makes a bind count

The hook only nominates a conversation. Manna takes it when these hold, and refuses otherwise:

1. The caller is a hook: it runs in the `agy` process's own session. `agy` starts every tool command in a session of its own, so running this hook (or the bind) as a command binds nothing.
2. The process above it is the signed Antigravity CLI, not merely something named `agy`.
3. That process holds Antigravity's presence lock for the named conversation, so it is really running it. A hook cannot name a conversation its own process is not running.
4. It is the first verified root conversation for this PID and start time. Subsequent subagent hooks cannot overwrite or invalidate it.
5. No other running `agy` process is bound to the conversation, and the `agy` process was not itself started beneath another one. A resume takes a conversation once the earlier process has ended; an `agy` an agent starts from its own tools binds nothing.

A failed nomination may retain pending diagnostics but does not reserve the root. The first conversation passing all checks binds atomically.

## Subagents preserve the root session

The parent keeps its root PID binding, Manna proof, claims, Coord presence and terminal identity when subagent hooks fire. Different conversation hooks return `subagent` and write none of that state.

Every command must carry `ANTIGRAVITY_CONVERSATION_ID` matching the verified root UUID after trimming whitespace and normalizing letter case. Unset, empty, malformed or different values give no root Manna/Coord identity and refuse with exit 2. Ordinary shell commands remain unrestricted. The verified adapter supplies the root marker to its foreground hooks; new runtime launches still scrub inherited markers.

Legacy conflict records require a verified root hook to recover. This is same-user runtime attribution, not protection against hostile code deliberately supplying a known root marker. No `CommandLine` rewriting or per-command tokens are used.

The full contract is in [docs/LAUNCH-IDENTITY.md](../../docs/LAUNCH-IDENTITY.md).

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
| `agent_do_antigravity_lifecycle.py` | What a bound session gets besides its identity: agent-do's own hook scripts and host-neutral wake guidance. Loaded by the adapter; if it cannot load, identity is unaffected. |
| `agent-do-antigravity-register.py` | `print`, `apply`, `remove`, `status` for the `agent-do` entry in `hooks.json`; `retire-legacy` to switch off the older bridge entry; `trust` and `trust-status` for the trust record in agent-do's home. `install.sh` calls it. |
| `hooks.json.example` | The entry as `print` emits it, with a placeholder path. |

## Events

Every event binds first (the same conversation again changes nothing and checks nothing). Everything after the bind happens only when it succeeded: presence, pulse and scripts are all for a conversation bound to the `agy` process above the hook. `hooks.json` is shared with the Antigravity app and IDE; there no `agy` process is above the hook, the bind is refused, and the hook does nothing.

| Event | After the bind |
|---|---|
| `SessionStart` | `coord touch`; agent-do's session-start context, injected. Fires for a new conversation only |
| `PreInvocation` | pulse `working` (this is the first event of a resumed conversation). Once per prompt: the prose turn watermark (`agent-do-prose-lint.py`), the coord doorbell, the prompt router and the zpc trigger, their context injected; current wake mode and builder question/return grammar |
| `PreToolUse` | pulse activity and hygiene snapshot; command check for shell tools and zpc trigger for named files. Advice rides on `allow`; a refusal is `deny` |
| `PostToolUse` (every tool) | pulse activity; current wake mode and builder question/return grammar; for file edits (`write_file`, `edit_file`), `agent-do-touch-ledger.py` and `agent-do-design-check.py` (`design audit --fast`); for file reads/edits, `agent-do-zpc-trigger.py`; for `run_command`, `write_file` and `edit_file`, `agent-do-prose-lint.py` records the documents, generator scripts and output directories the call touched |
| `Stop` | pulse `finished` (`failed` when the payload's `error` is set). A turn the model ended itself may be continued by `agent-do-coord-doorbell.py` (unread coord bell), `agent-do-design-stop-gate.py` (unaudited UI edits in the session touch ledger) or `agent-do-prose-stop-gate.py` (documents this turn wrote that still carry `deai` findings; at most two blocks) |

The scripts are the files Claude Code runs (`hooks/claude/`), fed the same payload shape with the conversation id as `session_id`, each with the timeout it is registered with for Claude. They run with every variable a launcher must clear removed, so a script beneath `agy` is the bound conversation by ancestry and one that has lost that ancestry is nobody. Nothing gives them the conversation as `CLAUDE_SESSION_ID`.

`PreToolUse` records file and shell tool boundaries for session attribution. A handler sets a timeout of its own only where the hook may need longer than Antigravity's default: prompt entry (`PreInvocation`), which runs five scripts and a bounded Coord wake-context read, and `Stop`, which runs the four Stop gates including the prose and hygiene gates. The other events take the default. Keep all five events: an entry trimmed to fewer can let a second conversation's command run before anything has marked the process.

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

The 2026-11-23 headless permission comparison (revision 4) recorded the previously installed bridge answering `allow` on CLI 1.5.15. Under the session's `request-review` policy, the headless `run_command` attempt was refused for lack of permission. With the same bridge reply and a separate fixture hook answering `auto_approve`, the command ran. Thus `allow` did not approve that command; the native policy remained in force, and the positive control showed that `auto_approve` could approve it.

That result is limited to the measured command, tool, policy and CLI build in headless mode. It does not show how an interactive session treats the reply, or establish other tools, policies or builds. Interactive policy preservation remains the installed field check's to show (`mn-bd79e4`).

### Wake mode and terminal identity

The lifecycle hook reads the host-neutral `coord-wake/1` consumer lease through `coord touch`. With no active consumer it reports standalone turn-boundary delivery and names `agent-do coord watch` for peer waits. An active consumer switches the guidance to host-pushed delivery: the receiver must be idle with zero background tasks. Supervised builders ask scope questions with `coord work ask` and return verified reports with `manna submit`.

`PreInvocation` refreshes this guidance once per prompt, including resumed conversations. Duplicate invocations in the same prompt do not inject it again. `coord status` shows the live mode, Manna responsibility, assignments and bound workers.

The adapter may verify an inherited tmux pane before passing its identity to child hooks. It never writes terminal presentation options or calls an external host's helper. Presentation and wake transport are the host's responsibility.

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
- `CONFLICT`: an entry whose command, or a script that command names, names the session in its environment or runs agent-do's own hooks. Detection follows the command and script content, independent of entry names or terminal applications;
- `INVALID`: a hooks file that applies to the session and could not be inspected (unreadable, not JSON, not an object, not a regular file);
- `UNVERIFIED`: an enabled entry that showed none of the above and whose behaviour could not be established: a script it names is missing or unreadable, or it runs a program that is not a script. It is named, and is neither called a second voice nor called clear;
- `UNCOVERED`: a source that exists and is not read here. A `plugins.json`, which names plugins kept elsewhere and is not followed; a `hooks.json` deeper inside a plugin than its root; a plugin that `~/.gemini/config/config.json` names and that is in no folder read here; a place that could not be examined.

`INVALID`, `UNVERIFIED` and `UNCOVERED` are gaps. One gap and the session is not ready, with the gap named, while the registration can still be in order. Ready never follows from a source that was left out. The object carries the reading as `effective_chain`: `covered`, the `sources` found with what became of each, the `gaps`, the `basis`, and `outside_this_reading`. It keeps `inspected`, `uninspected`, `unverified` and `others` (the conflicts and duplicates) beside it.

It reads files and runs nothing. It reads every script a command names (each word ending `.py` or `.sh`, and a program named by path that opens with `#!`) and the command's own text; it does not interpret shell. Two things are outside any reading of the disk, and the object says so: what the installed CLI itself lists under `/hooks`, which is the only thing that shows which sources it loads and in what order, and customization paths named in an agent's own discovery configuration.

### Migrating from a duplicate bridge

That bridge is a script under `~/.gemini/config/hooks/` registered for the same events. Beside this hook it is a second voice: it gives agent-do's Claude hooks the conversation as `CLAUDE_SESSION_ID`, so a writer that outlives it records a Claude label for an Antigravity conversation, and may write to an inherited pane.

```bash
./install.sh --antigravity-only --register-hooks --antigravity-retire-legacy
```

For an existing agent-do installation, this registers the Antigravity hook and then switches the single known conflicting bridge's entry off (`"enabled": false`), without running the full installer. It deletes nothing, leaves the script where it is, and backs the file up first; setting `enabled` back to `true` undoes it. With multiple conflicting entries, select one using `agent-do-antigravity-register.py retire-legacy --entry <name>`. Missing or unreadable scripts are reported as unverified; inspect them before changing their registration. Without the last flag nothing of the bridge is touched and `status` says `NOTREADY`.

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

The trace records event names, the conversation id and outcomes, and for a bound event the pane check: the pane taken as the session's, or the check that failed (`pane_check`). When a bind is refused it records which refusal it was (`bind_state`: `not-a-hook`, `nested`, `not-genuine`, `not-this-process`, `elsewhere`, `subagent`, legacy `conflict`, `unavailable`, `payload`). A subagent's events show as `subagent`; the parent remains bound. It never records the prompt or a tool's arguments.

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

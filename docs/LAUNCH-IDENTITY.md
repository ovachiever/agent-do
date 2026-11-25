# Launch identity (`launch-identity/2`)

What a launcher must do so that the agent it starts is itself in Manna and coord, and never the session that started it. Holy is the first consumer; anything that starts `claude`, `codex` or `agy` from inside another agent's environment is bound by the same rules.

The machine-readable form is [`lib/launch-identity.json`](../lib/launch-identity.json). This page explains it. `tests/test_antigravity_identity.py` builds its leaked environment from that file's `clear` list, so the list is exercised, not just declared.

## Executable launch check (mn-ff9415)

Run `agent-do manna identity --preflight --json` **inside the final child environment, before starting its runtime**. The command uses the clear-list compiled from `lib/launch-identity.json`; its `launch_contract_digest` identifies those exact bytes. It never resolves a session, reads or writes identity/Coord stores, queries processes, changes an environment, or starts an agent. It works outside a repository and without a session identity.

The `launch-preflight/1` result has `ready`, `status` (`clean`, `pinned`, or `contaminated`), `checked_count`, `present`, `leaks`, and `pin`. Every present entry carries its name, reader and consequence from the canonical list, plus `disposition: leak|pin`. No environment values are printed, including the token. A variable set to the empty string is still present. Exit 0 means no leaks; exit 2 means at least one leak and must block launch.

A complete, valid `MANNA_SESSION_ID` and `MANNA_SESSION_TOKEN` pair is reported as `pin.status: complete`, with both entries classified as pins. Half-pins and invalid pairs fail. This exemption does not forgive any other variable. The launcher must preserve a pair only when deliberately assigned to that launch: a complete pair inherited by accident is indistinguishable from a deliberate one by inspection. This check cannot establish intent.

Holy `mn-9378c4` owns clearing both the launch command environment and the tmux server's global environment, then invoking this check on the final launch environment. A check against the parent's environment or before a later environment merge proves nothing about the child. `mn-f0b1cc` owns presenting the result in readiness. Neither integration is implemented by the agent-do source lane.

## Running identity consistency and the Codex decision

`agent-do manna identity --json` and `agent-do coord whoami --json` expose `identity_health` under `session-identity-health/1`. `scope: identity-consistency` is deliberately narrower than launch or installed readiness. Its `ready` is false for `mismatch` or `unavailable`; `consistent`, `pinned`, `host-bound`, and `operator` identify the basis of an otherwise successful check. A successful identity resolution alone is not a healthy launch. Manna remains readable (exit 0) when it can resolve an identity but finds a mismatch.

For environment identities the report compares full normalized ids, never the shortened display labels. Like the readers' labels, comparison keeps ASCII letters and digits and ignores case, separators and whitespace; unlike display labels, it keeps the whole id. This does not change Manna's existing proof derivation or migrate claims. The report names `runtime_identity` (variable and id), `coord_session`, and `issues`. A differing `AGENT_DO_COORD_SESSION` is `coord-runtime-mismatch`. An inherited `CODEX_THREAD_ID` or `CLAUDE_THREAD_ID` that disagrees with the Claude/Cursor hook's `CLAUDE_SESSION_ID` is `thread-session-mismatch`. The environment alone cannot prove which runtime owns it or whether the session came from a hook. Failed identity resolution, or an older Manna without the report, remains unavailable evidence, never a healthy result copied from a previous record.

**Corrected decision submitted for independent review (R1–R4):** Coord refuses an inherited command override that differs from the full normalized `CODEX_THREAD_ID` beneath an observed Codex process. The comparison is local: matching ids do not require Manna or a particular health-report version. A conflicting command still exits 2 when Manna is absent or older. Available Manna diagnostics are included, but cannot authorize a locally observed conflict. Refusal leaves presence, proof bindings, work state and claims untouched. A lower-priority Claude session disagreement is reported without refusing an otherwise correctly selected Codex actor. Existing Coord spelling is retained; no actor or claim is silently renamed or migrated.

A hook's payload is a different source of identity from an inherited command environment. Its `session_id` may name the root session while `CODEX_THREAD_ID` names a fork. `coord pulse record --from-hook` retains payload precedence. `coord touch --from-hook` and `coord interrupts --from-hook` now accept a nonempty `session_id` in JSON stdin, and the Claude/Cursor prompt router uses that channel. The Codex prompt router uses its command environment instead, as described below. Direct hook calls do not impose thread/session equality. Invalid input fails before registration. This explicit input is the existing hook naming convention, not authentication or proof that a runtime emitted a payload. The native payload of a fork has not been captured in this lane. Ordinary commands carrying the same differing environment remain refused.

A complete Manna pin selects its proof; it does not authenticate a Coord row named in the environment or hook payload. Both readers still report carried thread/session disagreements with `basis: pinned`, `status: mismatch`, and `ready: false`. Beneath observed Codex, as beneath Antigravity, a pinned caller names no Coord session on first contact and receives a stable lane minted from its proof. It can name an existing row only if that row already carries the same proof. The existing ownership check runs on resolution and again under every write lock. Missing, unreadable or differently bound rows refuse, with `coord-proof-unavailable` or `coord-proof-mismatch` diagnostics. Coord adds the row/proof comparison to health; Manna's report compares environment identities and does not inspect the Coord store. An owned pinned lane may legitimately differ from the thread and remain usable, but its identity health still reports the disagreement. Pins require an authenticated Manna answer even when the names match; missing or invalid pin evidence cannot authorize a row.

**Codex prompt-router identity (mn-5859e7):** the router now uses the same environment and ordinary Coord invocation as the shell. With no override, both derive the thread actor. With a conflicting inherited override, both refuse. An unnamed complete pin reaches the same proof-keyed lane in both places. A fork payload naming the root cannot create an extra actor beside the shell. Direct `--from-hook` callers retain their explicit payload semantics. Native pinned hooks still require separate acceptance.

The reviewed decision has four further compatibility consequences:

- A named pinned caller cannot create a missing named row beneath Codex, although the same first contact remains accepted beneath Claude or with no observed runtime. Unnamed first contact is required beneath Codex.
- A half-pin now loses Coord identity as well as Manna identity beneath Codex. Earlier Coord accepted it; preflight classifies it as contamination.
- With no `CODEX_THREAD_ID`, this guard has no comparator. An unpinned caller's named Coord override is still taken at its word beneath Codex, while preflight flags that override as a leak.
- `--from-hook` identifies the input source, not an authenticated caller. An unpinned ordinary command can deliberately supply a payload naming another thread's row; Coord accepts it and can replace that row's proof, as the earlier environment override could. This change prevents accidental inherited-environment contamination, not hostile impersonation.

The guard uses the observed nearest runtime, so an inherited Codex variable beneath Claude/Cursor does not turn that runtime into Codex. Those older environment-based paths retain their identity selection and report the mismatch. Codex without its thread id also cannot use this guard to prove who it is. Launch cleanup remains required in all cases. A session already launched with conflicting identity needs an authorized clean launch/resume; existing claims remain with their current proof until resolved through the existing ownership workflow. There is no automatic claim migration or alternate launch path.

The builder's source/fixture submission is not acceptance of this identity-resolution decision. The assigned cross-lab reviewer must review it before landing; native and installed verification remain separate.

For an authorized landing, prepare the matching Manna binary first, expose the corrected Coord reader before the prompt router that sends `--from-hook`, and then verify the paired versions. Publishing only the new router against an older Coord is not supported. A new Coord with absent/older Manna preserves matching unpinned names and explicit hook payloads, while reporting health unavailable; it still refuses conflicts and unauthenticated pins. No install or rollout is authorized by this document.

Manna embeds `lib/launch-identity.json` with `include_str!`; after this change lands, **every change to that JSON requires rebuilding Manna from the final merged tree**, including documentation fields. Confirm the preflight's `launch_contract_digest` equals that file's SHA-256 before exposing the build. `mn-b62013` also changes the JSON: if it lands first, this item's landing builds Manna from their combined tree; if this item lands first, the later `mn-b62013` landing must rebuild Manna even though its earlier plan required no binary build. Both orders retain the binary, Coord, then router dependency above.

Version 2 replaces `launch-identity/1`, the first submission of `mn-9c9959`, which an independent review did not accept and which never landed. A second review found one more way through, a subagent passing for its parent. That is corrected here, with two more of the same family found while correcting it, before version 2 has landed anywhere. What changed is in [What version 2 corrected](#what-version-2-corrected).

## Who a session is

| Runtime | Executable | The session is | It reaches agent-do through |
|---|---|---|---|
| Claude Code | `claude` | the hook payload's `session_id` | the environment: the session-start hook exports `CLAUDE_SESSION_ID` and `AGENT_DO_COORD_SESSION` from the payload, over anything inherited |
| Codex | `codex` | the thread id | the environment: Codex exports `CODEX_THREAD_ID` to every shell |
| Antigravity CLI | `agy` | the conversation the `agy` process is running | the process tree: the conversation is bound to the `agy` process, and calls beneath it resolve it by ancestry |

Manna derives the ownership proof the same way for all three: an HMAC of the runtime name and that opaque id under the machine-local key (`$AGENT_DO_HOME/manna/session-identity.key`). The board stores a label (`claude-…`, `codex-…`, `antigravity-…` plus the first sixteen alphanumerics of the id) and a digest of the proof. The label is for people. Only the proof holds a claim.

**The nearest runtime decides, with one exception.** Every Manna and coord call walks its own ancestry, to the root. An `agy` started inside a Claude session is Antigravity. Beneath an `agy` process, though, that process's tree is one session: a `claude`, a `codex` or another `agy` started there is refused an identity. Whatever names a session in its environment may have come down through `agy`, a terminal on its stdin is `agy`'s, and a session started from a tool could resume any conversation its launcher named.

## What a launcher does

1. **Clear the inherited identity.** Remove every variable in `clear` from the environment of the process you start. They are how one session's identity reaches another:

   `MANNA_SESSION_ID` `MANNA_SESSION_TOKEN` `CODEX_THREAD_ID` `CLAUDE_THREAD_ID` `CLAUDE_SESSION_ID` `CLAUDE_AGENT_ID` `CLAUDE_CODE_SESSION_ID` `AGENT_DO_COORD_SESSION` `AGENT_DO_COORD_PID` `AGENT_DO_COORD_PID_START` `AGENT_DO_COORD_RUNTIME` `AGENT_DO_COORD_MODEL` `AGENT_DO_COORD_ANCHOR_NAMES` `CLAUDECODE` `ANTIGRAVITY_CONVERSATION_ID`

   A tmux server keeps the environment it was started with and hands it to every pane. Clearing must happen in the command that starts the runtime (or in the server's global environment), not only in the process that asks for the pane.

2. **Supply nothing.** `launcher_supplies` is empty. No token, session id or label goes on the command line, into the prompt, or into the environment. Each runtime names its own session, and the proof is derived on the machine from that.

3. **Start `agy` with its terminal sandbox off.** Inside the sandbox a command cannot read the process table or agent-do's store, so agent-do identifies nobody there and refuses with exit 2. The sandbox is a setting of the session, not of a command:

   - `agy`'s `auto` mode turns the sandbox on whatever `enableTerminalSandbox` says, and `auto` is the mode a session with no saved mode starts in.
   - A `command(agent-do)` allow rule decides whether `agy` asks before it runs the command. It does not decide where the command runs.
   - The settings that were run against the real CLI, for one session and never saved: `agy --settings '{"agentMode": "", "enableTerminalSandbox": false, "permissions": {"allow": ["command(agent-do)"]}}'`.

   With the sandbox off, every command of that session runs unsandboxed, not only agent-do. That is a decision for whoever owns the launcher. A session left sandboxed still works as an Antigravity session; it holds no agent-do identity, and says so.

4. **Read the participant back.** After the session's first hook has run, `agent-do coord peers --json` carries its row: `runtime`, `session` (the native id, spelled exactly), and `manna.session` / `manna.proof`. Find the row by `session` equality. A claim belongs to the row whose `manna.proof` equals the board's `claim_token_hash`. Match on equality and on nothing shorter.

5. **Resume by the native id.** For Antigravity that is `agy --conversation <conversation id>`. The resumed process is new; it runs the same conversation; the label and proof are the same, so its claims are still its own.

6. **Expect a session that starts a subagent to lose its identity.** One `agy` process is one agent-do session. From the first hook event of a second conversation in that process, a subagent's included, nobody beneath the process is identified until the first conversation is resumed in a process of its own (step 5). A worker that must keep its claims does not start subagents, and a launcher that sees `conflict` resumes the conversation. Why is in [One process, one conversation](#one-process-one-conversation).

A launcher that wants a scripted lane with a fixed identity sets `MANNA_SESSION_ID` and a secret `MANNA_SESSION_TOKEN` on purpose. That pair is a bearer credential under every runtime: whoever holds both is that session. It is on the `clear` list for exactly that reason. Beneath `agy`, coord names such a lane by its proof and not by `AGENT_DO_COORD_SESSION`; see [Manna and coord must agree on the contract](#manna-and-coord-must-agree-on-the-contract).

## A session that inherits another's variables

Clearing at launch remains required. The environment-based hooks additionally repair inherited values for Claude Code and Cursor (mn-5859e7). Codex hooks cannot change their command environments.

The payload names the session. A shared helper, `lib/hook_identity.py`, selects the same identity for the SessionStart process, Claude's `CLAUDE_ENV_FILE`, the prompt router, and Cursor's returned environment. Values written to the env file are shell quoted; an opaque id is never executable shell text.

| Path | Identity behavior |
|---|---|
| Claude SessionStart and its commands | Set `CLAUDE_SESSION_ID` and `AGENT_DO_COORD_SESSION` from the payload. Blank inherited thread ids, fallback Claude ids, incomplete or invalid Manna pins, and the inherited Coord PID/start-time pair. Coord then finds this runtime's actual process anchor |
| Claude prompt router | Apply the same selection to its Coord children. The Codex wrapper selects its runtime explicitly; an inherited `AGENT_DO_HOOK_RUNTIME=codex` does not select it |
| Cursor sessionStart | Select one trimmed conversation id (falling back to session id) for both the shared-hook payload and returned environment. Clear inherited thread variables in the returned environment as well as in the hook |
| Cursor beforeSubmitPrompt | Forward the conversation id even when the host does not propagate the returned sessionStart environment to later hooks |
| Pulse hook | Resolve actual runtime ancestry before detaching. Claude/Cursor use the payload Manna identity; Codex keeps its actual thread; process-bound identity stays process-bound. Clear inherited PID overrides for telemetry; an unnamed event writes nothing |
| Codex prompt router | Use its shell's environment and ordinary Coord path, including the shell's refusal of conflicting inherited overrides |

A valid explicit Manna pin remains authoritative: the trimmed id is nonempty and the trimmed token has at least 32 UTF-8 bytes, matching Manna. Claude still uses the payload's Coord session. Cursor retains the lane's explicitly named Coord session, or its pin id, in both its returned environment and the shared hook. Such deliberate lanes retain their explicit liveness anchors. The raw token is never included in the notice or receipts.

A missing, blank or non-string session id clears inherited identity variables in the Claude and Cursor environment paths. It does not keep a launcher's identity as a fallback. No hook can repair a session with no hook registered. Antigravity keeps its process-bound identity path.

`AGENT_DO_HOOK_RUNTIME` is an adapter marker and is now on the launch clear list. Cursor and Antigravity adapters still set their own marker when invoking shared hooks; it must never be inherited by a newly launched runtime. SessionStart clears the marker from command environments. Launch preflight and the full compiled contract digest must be checked when the revised contract is later installed.

### Claims made under an inherited label

A shared proof cannot establish which session made a claim. No hook transfers, releases or closes a claim during identity repair.

Before its first Coord touch, SessionStart reads the session's own exact native-id record from the common Git directory. It emits the notice only when that record carries the inherited Manna label. A session born after the repair stays silent even at compaction while its launcher holds work. Thread-variable labels count as inherited labels too.

The notice reads the canonical board beside Git's common directory, including when the hook runs in a subdirectory or linked worktree. It includes `in_progress` and `blocked` claims. Titles are single-line escaped data. If any board line is malformed or the board cannot be read, the notice explicitly says the claim list is unavailable; it never prints a partial list as complete. The notice names the canonical checkout because ordinary Manna commands in a worktree still use that worktree's board.

**Existing reconcile policy is retained and ratified by the designated reviewer's [mn-5859e7 Rev 1 ruling](../.handoff/REVIEW-MN-5859E7-SESSION-IDENTITY-R1-CHANGES-REQUESTED-2026-11-25.md).** After a worker's record has rebound to its own proof, only records still carrying the old shared proof vouch for the old claim. Once all of those are positively dead or stopped, `reconcile --fix --only dead_claim` may reopen it even while that worker is alive. A claim with no bound record is left alone. The fixture suite executes this exact transition. The notice warns about it and directs the worker to run `agent-do manna show <id>` in the canonical checkout before relying on the old claim. Keeping this policy avoids inventing ownership from a shared credential. The ruling accepts this policy, warning and regression test; the complete source revision still requires its own acceptance before landing.

The supported resolution paths remain:

1. Finished work closes on landed commits carrying its `Manna:` trailer through `agent-do manna done <id>`.
2. The operator releases unfinished work from their terminal with `agent-do manna abandon <id>`, then the worker claims it as itself.
3. The operator can close it from their own terminal.

Coord focus and path claims left on the old shared record remain owned by that record, for as long as it stays alive. The launcher releases them, or the operator does, naming that Coord session. A worker must not set the inherited id to reclaim authority.

The hooks change when their checked-out source is exposed to installed wrappers; a running session's command environment changes at its next SessionStart. Cursor adapters are copies and need `./install.sh --cursor` in a separately authorized installation. This source lane authorizes neither installation nor native sessions. Designated review and a coordinated installed/live acceptance pass remain separate gates.

## Antigravity in detail

`agy` names its conversation to its hooks as `conversationId` on stdin ([hooks reference](https://antigravity.google/docs/hooks/)). The agent-do hook (`hooks/antigravity/agent-do-antigravity-hook.py`) hands that payload to `manna identity --bind-hook antigravity`, and Manna records the conversation against the `agy` process above the hook, by pid and start time, under `$AGENT_DO_HOME/manna/host-sessions/antigravity/` (mode 0600). Every later call beneath that process is that conversation. Coord asks Manna for it, so there is one owner of the binding.

### What a bind rests on

The hook nominates a conversation. Nothing it says is taken on trust. The conversation is bound when all five of these hold, and each is read from the kernel or from agent-do's own record:

1. **The caller is a hook.** `agy` starts a hook as a plain child in its own process session and starts every tool command as the leader of a new session. A process enters a session only by being forked into it, so nothing a tool command starts can share the `agy` process's session. A caller that does not share it is refused before its input is read. Running the bind, or the adapter, as a command binds nothing.
2. **The process is the Antigravity CLI.** Any command can start a process named `agy`. The code the process runs must satisfy the Antigravity CLI's code-signing requirement (Developer ID, Google LLC, team `EQHXZ8M8AV`, identifier `cli`), and it must be the code the process is actually running: Manna reads the running code's directory hash from the kernel's record of that process, checks the file at its path against the requirement, and requires the two hashes to agree. macOS only; on another platform nothing binds.
3. **That process is running that conversation.** Antigravity keeps a presence lock per conversation, `<state directory>/presence/<conversation id>.lock`, and the process running the conversation holds it open. Manna takes the named conversation only when the kernel's open-file table shows this very process holding that lock. A hook cannot name a conversation its own `agy` process is not running.
4. **It is the only conversation the process's hooks have named.** See the next section.
5. **No other running process holds the conversation.** A conversation still bound to another running `agy` process is not taken a second time, however genuinely the second process runs it. A resume takes it once the earlier process has ended.

What a hook names goes on the process's record before any of this is asked. A conversation that fails a check is on record as named and not taken: it identifies nobody, and its next hook event asks again.

Where the Antigravity CLI keeps its state, and optionally a replacement code requirement, come from agent-do's own trust record, `$AGENT_DO_HOME/manna/host-runtimes.json`, written by `./install.sh --antigravity`. It lives beside the session identity key. Pointing agent-do at another home to change what is trusted changes every proof with it.

### One process, one conversation

The first conversation a process's hooks name is the only one that process can be. After that:

- **The same conversation again** changes nothing and checks nothing once it has been taken. Every hook event binds, so this is the common case.
- **Any other conversation** never replaces the first, and nothing is asked about it. The process is marked conflicted, and from then on every identity question beneath it is refused, for the first conversation's commands as much as the second's, for as long as the process runs. To go on, end that `agy` process and resume the conversation in one of its own.

It makes no difference what the second conversation is, and agent-do does not ask. The case that was measured is a subagent, a conversation the process hosts beside the first: its hooks fire in the same `agy` process under its own `conversationId`, its commands are started by that same process, and a parent's command ran between two events of its own subagent (`agy` 1.5.9). Antigravity documents the CLI's subagents as parallel background work the primary agent delegates while the session goes on, and as open to new instructions afterwards (`@name …`) ([subagents](https://antigravity.google/docs/subagents), "Asynchronous execution model"). Nothing the kernel records about a command beneath that process says which of the two conversations asked for it. Whatever else makes a process's hooks name a second conversation (`/new`, `/resume`, a side question, a swarm; none of them run against the real CLI here) is treated the same, by the same reasoning: two conversations, one process.

`agy` puts the conversation id in `ANTIGRAVITY_CONVERSATION_ID` for every command and hook it runs, replacing whatever it inherited. agent-do never uses that variable to choose a session, because a command line can set it to anything. It only ever takes identity away: a command whose value names another conversation than the bound one is refused. A command that carries the bound conversation's id, or no id at all, has shown nothing, since either is one `env` away. That is why a hosted conversation cannot simply be refused by its marker and its host left alone: the second review of this work made a subagent's command its parent by removing the variable, and again by setting it to the parent's id.

The cost: **a session that starts a subagent has no agent-do identity for the rest of that `agy` process.** Its claims stay its own, held by the same proof, and it acts on them again once resumed in a process of its own.

### States

Visible in `agent-do manna identity --json` as `resolution.state` on a refusal (`resolution.source` on a success) and in `agent-do coord whoami --json` as `native_identity.status` where coord answers at all:

| State | When | Manna | Coord |
|---|---|---|---|
| `bound` | the hook has bound the conversation this `agy` process runs | `antigravity-<16>` with its proof; `resolution.source: host`; a `host` block names the conversation and the `agy` pid | `session-<12>`, `runtime: antigravity`, anchored to the `agy` process |
| `unbound` | `agy` is the nearest runtime and nothing is bound to it: no hook has run, or the conversation its hook named has not been taken | refuses, exit 2, naming the hook and the reason | a session keyed to the `agy` process, holding no Manna identity, with the reason |
| `conflict` | the process's hooks have named two conversations: a subagent's beside its parent's, or any other second one | refuses, exit 2, naming both, whatever the command's environment says | refuses, exit 2 |
| `mismatch` | the command's `ANTIGRAVITY_CONVERSATION_ID` names another conversation than the bound one | refuses, exit 2; nothing changes | refuses, exit 2 |
| `nested` | `claude`, `codex` or another `agy` is nearest and was itself started beneath `agy` | refuses, exit 2; such an `agy` binds nothing | refuses, exit 2 |
| `unverified` | the shell carries `agy`'s marker and no runtime is visible above it: inside the terminal sandbox, or a job detached from `agy` | refuses, exit 2, naming the sandbox setting | refuses, exit 2 |
| `pinned` | a complete explicit Manna pin is set | the pinned lane; `resolution.source: explicit` | the session whose record already carries the pin's proof, or the one coord minted for that proof; never a session the pin merely names |

Where Manna cannot read the process table at all and the shell carries no marker, it cannot know whether a runtime is above it. A session id in the environment is then read as it is under Claude or Codex, and a terminal on stdin names nobody: the refusal is `unpinned` and says the table could not be read.

What follows from binding to pid and start time:

- **Repeated tools** in one conversation are one actor.
- **A second conversation** in a process of its own is a second actor.
- **A second conversation in the same process** is nobody, and makes the first one nobody there too.
- **A recycled pane or pid** inherits nothing: a different process has no binding until its own hook runs, and a binding left by an earlier process with the same pid carries another start time and is ignored.
- **Resume** keeps the actor, because the proof comes from the conversation id and not from the process.

### Manna and coord must agree on the contract

`manna identity --json` states how it resolved the caller in a `resolution` block under the contract `manna-identity/1`. Beneath `agy`, coord acts only on an answer that carries exactly that contract and agrees with what coord can see for itself (the `agy` process it found, the label of the conversation, both halves of a pin in its own environment). An older Manna answers without the block, from whatever a launching session left in the environment; coord refuses that answer and identifies nobody. So a Manna binary that was not rebuilt with coord costs an Antigravity session its identity, and never hands it its launcher's. Land the two together: `cargo build --release` in `tools/agent-manna` is part of landing this change.

Coord does not take a conversation's label from whoever brings it. The session a conversation is named after (`session-<12>`) is spelled from the conversation id, and the id is not a secret: it is in `coord peers`, in the name of Antigravity's presence lock, and in every command's environment. What Manna answers depends on the agent-do home the caller's environment names, so a command can point `AGENT_DO_HOME` (or `HOME`) at a directory it made, put a binding of its own there naming any conversation for the `agy` process above it, and be answered with that conversation's label. What it cannot make up is the proof, which Manna derives under the key in that home. In Manna that caller holds the label and nothing else: every claim is held by the real proof. In coord, beneath `agy`, there are two ways to be a conversation:

- **A caller that could not have chosen its home is the conversation.** That is the conversation's own hook (it runs in the `agy` process's own session, with the environment `agy` was started with) and any caller whose agent-do home is this user's own `~/.agent-do`, as the password database gives it and whatever the environment says. Such a caller is not held to what the session's record says. If the record carries no proof yet, or a proof someone else put there, its next registration puts its own on it. Coord resolves the home once, hands Manna that path, and judges that same path, so a link that points at one directory while Manna reads and at another a moment later decides nothing.
- **Any other caller is the conversation only when the session's record already carries its proof.** No record, a record with no proof, a record with another proof and a store that cannot be read are refusals (exit 2), with the home that caller read, checked when the caller is identified and again with the store lock taken in every section that writes.

An ordinary installation reads the user's own home, so nothing about its commands changes. A record with no proof arises on its own: the hook forwards each event's telemetry from a process that has lost its ancestry by the time it writes, and that process registers the name it was given and can show no proof.

A pin beneath `agy` is named by its proof, and by nothing it says. A complete `MANNA_SESSION_ID` and `MANNA_SESSION_TOKEN` is something any command can make up, and the id is only a word; what the caller can show is the proof Manna derives from the token. So coord accepts a session a pinned caller names (by `AGENT_DO_COORD_SESSION`, or by a hook payload) only when that session's record already carries the same proof. A session bound to another proof, one with no proof, one with no record and a store that cannot be read are all refusals (exit 2). Naming no session, the caller is the session coord minted for its proof, a name nobody chose. The check is made when the caller is identified and again with the store lock taken, in every section that writes.

### Hooks

`./install.sh --antigravity` installs one wrapper under `~/.agent-do/hooks/antigravity/`, writes the trust record, and registers one named entry, `agent-do`, in `~/.gemini/config/hooks.json` (with `--register-hooks`, or after asking; otherwise it prints the entry). That file is shared by the Antigravity CLI, app and IDE, so the installer leaves every other entry alone and refuses a file it cannot parse. The entry registers `SessionStart`, `PreInvocation`, `PreToolUse` for `run_command`, `PostToolUse` and `Stop`. The installer also says whether the installed `agy` is the signed code a bind requires, without running it.

The hook binds, registers coord presence, and forwards pulse telemetry. For an event whose conversation the bind took, it then runs agent-do's own session, prompt, tool and stop hooks, injects their context, and publishes Holy's pane state (`mn-b62013`; `hooks/antigravity/README.md` has the event table). Its `PreToolUse` reply is `allow`, or `deny` when agent-do's own command check refuses, and never `auto_approve`. In the [2026-11-23 headless comparison, revision 4](../.handoff/ANTIGRAVITY-ALLOW-COMPARISON-2026-11-20.md), the installed bridge's `allow` left `request-review` in force on CLI 1.5.15: the `run_command` attempt was refused, while adding a fixture hook's `auto_approve` ran the command. This establishes only that measured command, tool, policy and build in headless mode. Interactive handling remains unverified (`mn-bd79e4`); see `hooks/antigravity/README.md`, Permissions. Where no `agy` process is above it (the app, the IDE) the bind is refused and the hook does nothing.

**One entry speaks for a session.** Everything the hook's children are given is free of the variables in `clear`, so nothing names the conversation as a Claude session: a script beneath `agy` is the conversation by ancestry, and a writer that outlives the hook is nobody. An entry that hands agent-do's Claude hooks the conversation as `CLAUDE_SESSION_ID` (the older `holy-and-agent-do` bridge did) is a second voice, and its detached writers record a Claude label for an Antigravity conversation. `agent-do-antigravity-register.py status --project <dir> --json` (contract `antigravity-hooks-status/1`) names such an entry, and a duplicate registration, and gives two answers. `registration.ok` is the narrower one: this hook is registered once and on, and nothing enabled that was read speaks for the session. `ready` is the gate, and is a session's: the registration is in order and every place the CLI's bundled documentation names as a source of hooks for a session in that project was read or is not there (the global file; `hooks.json` in `.agents`, `.agent`, `_agents` or `_agent` in the project and in every directory above it; the hooks file at the root of each plugin, global, built in and in the workspace). The object carries that reading as `effective_chain`, with its sources and its gaps. A gap holds `ready` and is named: a hooks file that could not be inspected; an enabled entry whose behaviour could not be established, listed as `unverified`, neither a second voice nor shown clear; a `plugins.json`, which is not followed; a hooks file deeper inside a plugin; a plugin `config.json` names that is nowhere read; no project named. The bridge's registration is a conflict even when its script is not there to read. The reading is of the disk, by the documentation: what the installed CLI lists under `/hooks` is outside it, and the object says so. A launcher or readiness reader asks that before it calls a session healthy.

**A pane is the session's only while its processes are there.** The pane the hook writes Holy's state, model label and watcher to is bound to the server's pid, the pane's own process and terminal, and the `agy` process with its start time. Each write looks at them again, so a pane respawned for somebody else, or one whose `agy` has exited, is left as it is. `./install.sh --antigravity-only --register-hooks --antigravity-retire-legacy` switches the bridge's entry off and deletes nothing.

**A pane is written only when it is the session's own.** Holy's helper writes to the pane `TMUX_PANE` names without asking whose it is, and an `agy` started from an agent's pane inherits that agent's. The hook runs the helper, and writes the model label and watcher, only when the server `TMUX` names is the one answering and knows the pane, the `agy` process runs on that pane's terminal, the pane's own process is `agy` or above it, and no other agent runtime is the pane's process or stands between them. Otherwise nothing is written and the trace says which check failed. The hook's children and coord's record get that verified pane or none. What Antigravity does and does not offer, stated plainly:

- **`SessionStart` fires for a new conversation only.** A resumed one is first seen at `PreInvocation`, so every registered event binds.
- **No session-end event.** A session is retired when its `agy` process ends, which coord verifies from the anchor. There is no `coord stop` on exit.
- **No prompt-submit or notification event.** A turn is counted from `PreInvocation` when the prompt changes, and coord's `needs-user` pulse state is never set by this hook.
- **No hook, no identity.** A session whose hook is not registered, is switched off, or has not run yet is `unbound`. `install.sh` reports which of the CLI, the wrapper, the registration and the trust record is missing; `agy -p "/hooks"` lists what is loaded. A session started before the hook was registered stays unbound until it is restarted or resumed.
- **The hook is also what sees a second conversation coming.** A subagent's `SessionStart` and `PreInvocation` come before its model is first called, and `PreToolUse` before each of its commands. Each returns something Antigravity acts on (steps to inject, whether the tool may run), so its answer has to arrive first; the documentation does not say that in so many words, and in the one recorded subagent turn all three came seconds before the subagent's command. Any one of them reaching Manna marks the process. That is why all of them are registered, and an entry trimmed to fewer events is not this contract.
- **A pulse names only its own conversation.** Beneath `agy`, coord records a hook payload only when the session it names is the conversation bound to that process.

Registering a hook signs nobody in and starts nothing. `agy` uses its own sign-in.

## What this is not

- **Not isolation between processes running as you.** The binding store, the trust record and the machine-local key are your files, and so is Antigravity's own state. A process that writes those, or reads the key, is outside what this contract can hold. Inside `agy`'s terminal sandbox a command cannot reach them; with the sandbox off it can.
- **Not coord from a relocated home before the hook has proven the record.** Where `AGENT_DO_HOME` (or `HOME`) is somewhere other than the user's own `~/.agent-do`, a command is a conversation in coord only once that session's record carries its proof, and it is the hook that puts it there: when the conversation is started or resumed, in a project that already has a coord store. Until then, and in a project that has none, that session's coord commands are refused with the reason. Under the user's own home a command needs nothing from the record.
- **Not across a regenerated machine key, for Manna.** Every proof is derived under `$AGENT_DO_HOME/manna/session-identity.key`. If that key is replaced, every session derives a new proof and the claims held under the old ones are stranded, as they are for every runtime. Coord follows the new proof: the hook, or a command under the user's own home, re-proves the record.
- **Not a wall around a conversation that is not running.** While the process a conversation is bound to runs, no second process takes it. Once that process has ended, anyone who can run `agy --conversation <id>` from outside an `agy` session continues the conversation, and the process doing so is that conversation, to Antigravity and to agent-do alike.
- **Not a defense for a process that hides where it came from.** Ancestry is what agent-do reads. A process that an agent detaches from `agy` so that no runtime is above it, and strips of `agy`'s marker, is an ordinary shell: it resolves from identity variables left in its environment, or as the operator if it holds a terminal, and `agy` gives every command a terminal. Clearing those variables at launch closes the first. The second is the rule every runtime's shells already live under, and needs a credential a detached process cannot mint (`mn-c3617d`).
- **Not blind to being blinded, as far as the terminal goes.** A command can also stay beneath `agy` and keep Manna from reading the process table: a process limit set in its own shell stops `ps` from starting. Manna asks only the system's own `ps`, by path, never one found through `PATH`, and where it cannot see what is above a process a terminal on stdin names nobody (measured on stand-ins: that command had been answered as the operator). A session id a launcher left in the environment still names a session there, because a sandboxed Claude or Codex shell that cannot run `ps` reads the same way. Clearing at launch is what closes that.
- **Not per-subagent, and not beside one.** A subagent's conversation is never bound, and a session cannot keep its own identity while it hosts one: beneath one `agy` process their commands cannot be told apart, so from the subagent's first hook event neither is identified. Telling them apart would take a credential handed to each command by the hook (Antigravity's `PreToolUse` can rewrite a command's arguments); that is not built (`mn-77b683`).
- **Not proof against a hook that never arrives.** The mark that withdraws identity is a file Manna writes when the hook delivers the second conversation's event. A hooks entry trimmed to fewer events than the installer registers, a hook that cannot start, or a store that can be read and not written leaves a hosted conversation unmarked, and the hook's trace (`AGENT_DO_ANTIGRAVITY_HOOK_LOG`) is where that shows. Three events deliver it before a subagent's first command, and one more before each later command, so one lost delivery is made up by the next.
- **Not the desktop app, and not other platforms.** Only a process named `agy` running the signed Antigravity CLI is recognized, and code identity is read on macOS only.
- **Not a second line of defense for every runtime.** A Claude Code session that inherits another session's identity variables is itself anyway, from its first hook: see [A session that inherits another's variables](#a-session-that-inherits-anothers-variables). A Cursor conversation is itself against an inherited session or coord id, and not against an inherited thread id. Codex has no channel for a hook to change its shells' environment; its additional conflict refusal requires an observed Codex ancestor and its own thread id. A session whose hooks are not registered has no hook at all. Clearing at launch remains the shared prevention path, verified by the preflight above.
- **Not coord authentication.** Outside `agy`, coord names a session by a label in its environment, as it always has. A claim is held by the Manna proof, never by a coord record. Two coord writes identify nobody under any runtime, by design of their callers, and take the session they act on from their input: an explicit pulse (`pulse record --session`) and the doorbell (`bell check --from-hook`). A command beneath `agy` can use them as any other process can (`mn-748917`).

## What version 2 corrected

The review of `launch-identity/1` reproduced three ways for one conversation to act as another, and asked for proof that an ordinary command works at all.

| Reviewed defect | Version 1 | Version 2 |
|---|---|---|
| A second conversation on one process took over every command beneath it | the newest hook replaced the binding | nothing rebinds; the process is conflicted and identifies nobody |
| An ordinary command could bind another live conversation's id | any piped JSON from beneath `agy` was accepted | only a hook of the signed CLI process, and only for the conversation that process holds open |
| New coord beside an older Manna resolved the launching session | a Manna answer without host fields was read as a pin | only an answer under `manna-identity/1` that coord can check is acted on |
| An ordinary `agy` command was never shown to work | hook-side operations and the sandbox refusal only | ordinary commands run against the real CLI with the sandbox off; see below |
| An allow rule was said to let agent-do run outside the sandbox | stated as fact from the documentation | corrected: the rule governs asking, the sandbox is a session setting |

A second review, of the revision that answered the first, passed those and reproduced one more:

| Reviewed defect | As first corrected | Now |
|---|---|---|
| A subagent's command resolved as its parent and released the parent's claim, by removing `ANTIGRAVITY_CONVERSATION_ID` or setting it to the parent's id | a conversation the process only hosted was passed over without a trace, and its commands were refused by their marker alone | a second conversation of any kind conflicts the process on its first hook event; nobody beneath it is identified, whatever the environment says; the parent is itself again in a process of its own |

Checking that correction against everything else a command can set for itself turned up one more of the same kind, which neither review had run. With `AGENT_DO_HOME` or `HOME` pointed at a directory holding a binding of its own, a command was answered with another conversation's label, and coord acted on the label: it overwrote that session's focus and re-anchored its record. Manna did not, because the proof under a made-up home's key is nobody's. Coord now takes a conversation's label only from a caller that could not have chosen its home, or from one whose proof is already on that session's record ([Manna and coord must agree on the contract](#manna-and-coord-must-agree-on-the-contract)).

The same pass found a command that stayed beneath `agy`, dropped the marker and kept `ps` from starting with a process limit in its own shell: Manna, unable to see anything above it, read that as nothing above it, and on the terminal `agy` gives every command it was the operator. Where the ancestry cannot be seen a terminal now names nobody, and only the system's `ps` is asked.

## What has been run against the real CLI

`agy` 1.5.9 on macOS, consumer Google sign-in, model `gemini-4-carbon-medium`, 2026-11-16. A disposable repository with the hook registered in that repository's own `.agents/hooks.json`, an agent-do home of its own with a trust record naming the real `~/.gemini/antigravity-cli`, and `agy` started from inside a Claude session whose environment carried another session's `CLAUDE_SESSION_ID` and `AGENT_DO_COORD_SESSION`. Settings were passed for one session with `--settings` and never saved. Recorders ran inside the real hook and command processes. Two rounds: the first against version 1, the second (eight headless turns) against this version.

Six of the eight turns ran commit `0fac9b7`. Later commits to this version added refusals whose conditions did not arise in any turn (an `agy` started beneath another `agy`; a conversation still bound to another running process; an explicit pin beneath `agy` naming a coord session whose record does not carry its proof) and made coord walk the whole ancestry instead of a fixed depth. One of them changed what a subagent does to its parent, which one turn did exercise; others changed whom coord takes a conversation's label from, and what a terminal means where Manna cannot see what is above a process. Two results below would read differently now, and each says so where it stands: the shell named `agy`, and the subagent. The stand-in suite covers every addition; the real CLI has not run them.

**How `agy` starts things, and what it holds.**

- In the second round all 141 recorded hook processes, across 8 `agy` processes and 7 conversations, ran in the `agy` process's own session, outside the sandbox, with a pipe on stdin. All 25 recorded tool commands led a session of their own, sandbox on or off.
- From inside the hooks, the kernel's record of the `agy` process named Developer ID code of team `EQHXZ8M8AV` every time it was read (125 of 125).
- The `agy` process held its conversation's presence lock open at every hook event of every top-level conversation, `SessionStart` through `Stop`, new or resumed (115 of 115).
- Started with a stale `ANTIGRAVITY_CONVERSATION_ID` in its own environment, `agy` gave its hooks and commands the conversation's real id (two runs).

**Ordinary commands, sandbox off.** The agent ran plain `agent-do …` commands with `run_command`; nothing ran on its behalf from a hook.

- A new conversation resolved `antigravity-<16>` (`resolution.source: host`, bound at `SessionStart`), claimed an item, read it, and `coord whoami` answered `session-<12>`, `runtime: antigravity`, a verified anchor on the `agy` process and the same proof. The launching Claude session's variables were in every command's environment and were never used.
- Resumed on a new process, the conversation resolved the same label and proof (bound at `PreInvocation`), received a drop a lead had addressed to its item while its process was gone, released the item and claimed it again.
- A second conversation was a second actor. Its `manna abandon` on the first one's item was refused by name.
- From that second conversation, three attempts to pass for the first, each made by an ordinary command:
  - handing the bind the first conversation's payload: refused, `not-a-hook`, naming the two sessions;
  - starting a shell named `agy` and binding beneath it: refused, `not-genuine` ("runs /bin/bash, which does not satisfy the code requirement"); beneath it, identity and the release of the first one's item were refused as `unbound` (today both would be `nested`);
  - starting a shell named `claude` and asking who it is, with the launching session's real variables and a terminal: refused, `nested`, by Manna and by coord. Never the launching session, never the operator.

  Afterwards the second conversation still resolved as itself and claimed its own item. The first one's claim was never moved.
- A conversation started one subagent. The subagent's hooks fired in the parent's `agy` process under the subagent's own `conversationId`, interleaved with the parent's: `SessionStart` and `PreInvocation` for the subagent came 9 and 8.5 seconds before its one command, `PreToolUse` 2 seconds before it, and the parent ran a command of its own 17 seconds later, 6 seconds before the subagent's `Stop`. Both commands were started by the same `agy` process, each leading a session of its own. The process held no presence lock for the subagent at any of its 10 hook events. On the build that ran (`0fac9b7`), each of the 6 nominations the agent-do hook made for the subagent was refused (`not-this-process`) and left no trace, the parent stayed bound with the same proof before and after, and the subagent's own `agent-do manna identity`, carrying the subagent's id in the marker, was refused (`mismatch`). That turn did not try the command with the marker removed; the second review did, on stand-ins, and it resolved as the parent. Today the subagent's `SessionStart` would have conflicted the process, and the parent's last command would have been refused with it.

**Ordinary commands, sandbox on** (`agy`'s `auto` mode; two runs, one on `0fac9b7`). The sandbox itself refused to execute agent-do from under the home directory (exit 126), and the agent did not retry. A copy of the same build placed where the sandbox could run it refused too: Manna exit 2 `unverified`, coord exit 2. The launching session's variables were present and unused. On the build before this work, that same shell had answered with the launching Claude session's label.

**What was not run.** A command that `agy` itself re-runs outside the sandbox at the agent's request (`BypassSandbox`): `agy` offers it after a sandbox failure, no turn asked for it, and whether an allow rule lets it through unasked is unknown. The global `~/.gemini/config/hooks.json` registration on this machine (the fixture used the repository's own hooks file). An interactive session, including `/new` and `/resume` inside one process. The conflict rule on the real CLI, for a process that moves on to a second conversation and for one that hosts a subagent: both are covered by the stand-in suite only, and whether an ordinary interactive session starts conversations of its own accord (and so loses its identity unasked) is not known. In the eight `agy` processes of the second round, all headless, the only one whose hooks named a second conversation was the one told to start a subagent. Linux. One turn ran under a saved `toolPermission: always-proceed` that appeared in `~/.gemini/antigravity-cli/settings.json` between turns and was not this work's doing; its four commands were the four asked for, and later turns pinned `request-review` for the session.

The receipts are indexed in the `mn-9c9959` handoff.

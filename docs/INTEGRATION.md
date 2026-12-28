# Integrating agent-do with an Agent Harness

agent-do works with any coding agent that can execute shell commands. Two integration depths exist:

1. **Instructions only**: document the CLI in the harness's instruction file (CLAUDE.md, .cursorrules, AGENTS.md). No hooks, no state; the agent simply knows the tools exist.
2. **The ambient loop**: install the shipped Claude Code, Codex, Cursor, Factory Droid, Amp, Antigravity CLI, and OpenCode 2.x hooks. Sessions then start with the project's work board and drift report injected (with zero bulk ZPC memory dumped at startup), prompts get high-confidence tool routing, raw commands get nudged toward native equivalents, mid-session ZPC sensor tripwires fire before matching actions, UI edits and written documents are tracked and verified against `DESIGN.md` and `deai`, and session teardown retires coordination presence and writes the reconcile report the next session greets with.

Everything below is presence-gated: repos without a `.manna/` board or a coord board see none of the board machinery, and the hooks degrade to the plain tooling reminder.

## Coordination doorbell

Coord remains a public ledger, not a mailbox. An addressed dependency
(`coord need add <key> --why <text> --from <agent>`, also spelled `--for`) or
file drop (`coord drop add <path> --for <agent>`) sets a pending bit for a live
named session. Exact IDs and existing aliases route the bell; role/`any` drops
remain ordinary ledger entries, and a direct `--for` that names no registered
session, alias, or role is refused rather than written to nobody. A drop for
the worker on an item (`coord drop add <path> --for-item <mn-id>`) rings the
session whose bound Manna proof equals the board's claim proof, exactly; with
no such live session the drop is recorded as pending, no bell is set, and the
worker's next `coord touch` resolves and rings it. The drop's `delivery` view
says which of these happened; a queued bell is never an acknowledgment.
Repeated rings coalesce. An explicit
`agent-do coord bell ring --for <agent>` can repeat the nudge after a ledger
write, but accepts no content, message, note, or file payload.

`bells.json` in the existing project-local coord store contains only recipient
IDs mapped to `true`. The shared coord lock serializes ledger writes, rings,
and consumption. Dead, stopped, stale, or unknown targets do not ring. Bell
I/O failure cannot fail a committed need/drop; a busy or unavailable hook
degrades silently to ordinary polling. Hook work has a two-second local
deadline inside the five-second harness timeout. A ring never renews target presence,
revives a session, changes a Manna claim, or edits a sealed work order.

The shared `hooks/claude/agent-do-coord-doorbell.py` hook is included in both
Claude and Codex install bundles. Register it on `UserPromptSubmit` and `Stop`:

- `UserPromptSubmit` adds the fixed context: "The ledger has entries concerning you; read coord."
- `Stop` requests one continuation with that same fixed sentence, only when
  `stop_hook_active` is explicitly false. Already-continuing turns retain any
  new ring for the next prompt, preventing a stop-hook loop.
- Other events produce no output and leave the pending bit untouched.

The hook resolves the payload's exact `session_id` and `cwd`, including legacy
thread identities, without trusting an inherited foreign session pin. It
never reads a transcript or forwards the prompt, need, drop, or bell sender.
Recipients read `agent-do coord interrupts`, `agent-do coord need list --all`,
and `agent-do coord drops --for-me`; observers can read the same ledger. An
informational drop is a notice: it leaves a reader's interrupts once that reader
acknowledges it (`agent-do coord drop ack <id>`, per reader, per revision) and
never blocks the prompt router. An action drop (`drop add --action`) is an
obligation: acknowledging it means "read", it stays listed as a dependency and
the router keeps reminding at work boundaries until an authorized party resolves
it (`agent-do coord drop resolve <id> --reason ...`). Both leave the record and
its history in place, and a changed drop resurfaces. The session-start and
prompt-router hooks read coord under the session id the shell was given, so an
acknowledgment from the shell quiets the hook.
Workers may request contract changes there, but cannot self-amend acceptance.
A bell exchange never closes an item: `done` still requires executed receipts.

Runtime capability check, 2026-09-22: current [Codex hook documentation](https://learn.chatgpt.com/docs/hooks#userpromptsubmit)
defines `hookSpecificOutput.additionalContext` for prompt submission and
[one-shot Stop continuation](https://learn.chatgpt.com/docs/hooks#stop) via
`decision: "block"` and `reason`. [Claude's hook reference](https://code.claude.com/docs/en/hooks#stop)
documents the same continuation fields and loop guard. This implementation
uses those lifecycle hooks, not Codex's separate `notify` command, so existing
notification chains are unchanged. Features/hooks and the registrations must
be enabled in the host; editing this repo does not install or enable them.

OpenCode 2.x receives the bell through its plugin ([OpenCode](#opencode)).
Other unintegrated harnesses retain poll-at-pause behavior; no automatic
delivery is claimed for them. A notification-only host can surface only the
same fixed nudge through its supported adapter; no alternative message path
is part of this implementation. The bell does not launch, resume, or wake an
idle agent process. A ring after its last hook waits for its next supported
boundary.

Focused verification is `python3 tests/test_coord_v2.py` (offline ledger,
hook-protocol, failure, concurrency, and registration fixtures), alongside
`python3 tests/test_coord.py` and `python3 tests/test_install_specs.py`.
These are executed CLI/hook tests, not live harness acceptance. Closing this
lane also requires a coordinated worker/coordinator exchange on a
real mid-claim blocker with a third session able to read all substance on
Coord, without human relay.

## Host-driven wakeups

The bell reaches a worker only at its next hook boundary, so an idle worker
sitting at an empty composer never hears it. A host adapter that owns the worker's
terminal can close that gap through the `coord-wake/1`
contract in [COORD-WAKE.md](COORD-WAKE.md): `agent-do coord drops --wake`
lists the wake demands open action drops raise, `agent-do coord drop wake
<drop-id>` reserves one under the host's own coord identity (its presence is
the lease, so two hosts never duplicate one demand, and a host that dies
holding only a reservation lapses), `drop wake <drop-id> --request <id>
--dispatching <evidence>` is the durable dispatch-started mark the host writes
immediately before it touches the transport, and `--waiting|--outcome …
--evidence …` records what the transport did. The host submits only the fixed
content-free instruction the contract hands it; the substance stays on the
ledger. A request, a dispatch mark or a submission is a transport fact: the
delivery stage, the acknowledgment and the resolution still move only on the
recipient's own `drop ack` and `drop resolve`. A missing receipt proves
nothing: a host that dies after dispatch-started leaves the outcome unknown,
nobody may request or send again until a live consumer establishes it from
transport evidence, and a new revision or a changed assignment is a fresh
demand. With no host present nothing changes.

## Installation (install.sh)

GNU Bash 4.4 or newer is a runtime requirement. On macOS, install it with
`brew install bash`; the system Bash 3.2 is intentionally rejected. The
installer and public launcher share one runtime selector, so sparse agent
environments still execute the dispatcher and every child tool under the same
supported Bash.
Set `AGENT_DO_BASH=/absolute/path/to/bash` only when the supported interpreter
lives outside the standard paths searched by the selector.
Python-backed commands and hooks similarly bind to one verified Python 3.10+
interpreter with PyYAML (`install.sh` automatically creates `$REPO_DIR/.venv`
when no `--python` is passed, avoiding PEP 668 system-Python conflicts).
Installation records it at `~/.agent-do/python-path`; set
`AGENT_DO_PYTHON=/absolute/path/to/python` to select a different runtime deliberately.

```bash
./install.sh                           # Interactive install; auto-detects Codex, Cursor, Antigravity CLI, and OpenCode 2.x
./install.sh --yes --register-hooks    # Non-interactive install: builds runtimes, Playwright Chromium, and merges hooks
./install.sh --print-only              # Print references without writing configuration or installing dependencies
./install.sh --codex / --no-codex      # Force or skip Codex hook installation
./install.sh --droid-only              # Install and register only Factory Droid hooks
./install.sh --cursor-only             # Install and register only native Cursor hooks
./install.sh --amp-only                # Install only the Amp plugin and adapter
./install.sh --cursor / --no-cursor    # Force or skip native Cursor hook installation
./install.sh --antigravity / --no-antigravity  # Force or skip Antigravity CLI hook installation
./install.sh --antigravity-only        # Install/register only the Antigravity CLI hook without touching other runtimes
./install.sh --antigravity-retire-legacy  # Disable legacy duplicate Antigravity bridge entry during registration
./install.sh --opencode / --no-opencode  # Force or skip the OpenCode 2.x plugin and adapter
./install.sh --opencode-only           # Install only the OpenCode adapter and plugin
./install.sh --uninstall               # Remove symlink, breadcrumb, index, hook wrappers, and owned hook registrations
```

What the installer actually does, in order:

1. Symlinks `agent-do` into `~/.local/bin` (warns if that directory is not on `PATH`)
2. Writes the repo path to `~/.agent-do/install-path` (the breadcrumb wrappers and hooks resolve)
3. Generates the discovery index from `registry.yaml` via `bin/gen-index`
4. Writes the 17 Claude hook **wrappers** (`CLAUDE_HOOK_SPECS`) to `~/.claude/hooks/`
5. Optionally writes the 13 Codex hook wrappers (`CODEX_HOOK_SPECS`) to `~/.codex/hooks/`
5b. Installs six native Cursor hook files to `~/.cursor/hooks/` when Cursor is detected. Successful registration retires six old generated Claude passthrough wrappers; foreign files remain untouched.
5c. Optionally writes the Antigravity CLI hook wrapper to `~/.agent-do/hooks/antigravity/` (when `agy` or `~/.gemini/antigravity-cli/` is present, or with `--antigravity`)
5d. Optionally writes the OpenCode adapter to `~/.agent-do/hooks/opencode/` and its plugin to OpenCode's `plugins/agent-do.ts` (when OpenCode 2.x or its config directory is present and registration is consented to, or with `--opencode`)
5e. Installs and registers Droid hooks when `~/.factory` exists or `droid` is on PATH. Installs the Amp plugin when its config directory exists or `amp` is on PATH. Use `--no-droid` or `--no-amp` to skip either.
6. Provisions `$REPO_DIR/.venv` (when no explicit `--python` is passed), installs `requirements.txt`, and records the selected Python 3.10+ runtime at `~/.agent-do/python-path`
7. Builds Node.js packages (`npm ci` for browse/unbrowse + Playwright headless Chromium) and Rust `manna-core` (`cargo build --release`), prompting interactively unless `--yes` or `CI=true` is set
8. Runs `agent-do --health`
9. Registers Claude (`~/.claude/settings.json`), installed Codex (`~/.codex/hooks.json`), Cursor (`~/.cursor/hooks.json`), and installed Antigravity (`~/.gemini/config/hooks.json`) hooks when `--register-hooks` or interactive approval is given; saves reference snippets under `$AGENT_DO_HOME/snippets/`.

Claude registration is required: **Claude Code does not auto-discover hooks**.
The installer asks before merging `settings.json` in an interactive terminal;
`--register-hooks` authorizes that merge and `--print-only` leaves settings
untouched while printing the complete snippet. Both options still install
wrappers and dependencies. A wrapper does nothing until it is registered.

## Registering the Claude hooks (settings.json)

Merge into `~/.claude/settings.json` (into the existing arrays if you already have hooks for these events):

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "~/.claude/hooks/agent-do-session-start.sh",
            "timeout": 10
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "~/.claude/hooks/agent-do-prompt-router.py",
            "timeout": 5
          }
        ]
      }
    ],
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "~/.claude/hooks/agent-do-pretooluse-check.py",
            "timeout": 5
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|Bash",
        "hooks": [
          {
            "type": "command",
            "command": "~/.claude/hooks/agent-do-prose-lint.py",
            "timeout": 10
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "~/.claude/hooks/agent-do-coord-stop.sh",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

The example above shows selected registrations; `CLAUDE_SETTINGS_SPECS` in
`install.sh` generates the complete set. The prose hooks run the linter under a
budget shorter than their registered timeouts, leaving time to report a
failure before the host deadline.

Claude Code fires `Stop` every turn, so session retirement belongs on `SessionEnd`. On `Stop`, `install.sh` registers only bounded turn continuations (`agent-do-coord-doorbell.py` for pending coord bells, `agent-do-design-stop-gate.py` when UI files in `touch_ledger` lack a fresh clean `agent-do design audit` receipt, and `agent-do-prose-stop-gate.py` when documents the turn wrote still carry `deai` findings) plus the hygiene Stop gate and pulse recording. Auto-commit, formatters, notifications, and other turn-end behavior remain personal workflow for your own dotfiles.

## Repository hygiene at tool boundaries and Stop

`agent-do-touch-ledger.py` records hygiene state at prompt entry, before tools,
and after tools. It uses `lib/hygiene_turn_ledger.py`, with locked session files
under `$AGENT_DO_HOME/hooks/hygiene/`. The baseline includes untracked paths,
deleted paths, and HEAD. A nonempty manifest exports the starting commit as
`baseline_head`; mid-turn commits do not change it. Legacy manifests without
that field compare against HEAD, while `null` means no starting commit. No
commands or file contents are saved in the ledger.

Explicit edits, patches, redirects, and removal or move operands establish
ownership. Shell output is discovered between that call's pre/post snapshots.
When sibling calls overlap, unnamed output remains unattributed; a whole-turn
Git delta never assigns a peer's files to this session. Existing Git guards
still check staged content. A runtime without a session identity does not
share a ledger keyed only by directory.

`agent-do-hygiene-stop-gate.py` calls `agent-do hygiene lint --turn-manifest`
with the session's touched, created, and deleted paths. Deep canonical docs,
public module additions, CLI/manifest edits and tracked deletions or moves add
`--check-docs` for documentation, inventory and offline CLI parity. A quiet turn performs
no Git scan or linter invocation. Tool recorders never block or lint mid-turn.

The first dirty Stop blocks with every file:line finding. A second block
requires a lower finding count. No progress, or reaching two blocks, releases
the turn with a residual-findings receipt. Clean checks clear the ledger and
emit waiver context when an explicit `hygiene-allow` waiver was used. Linter
errors are reported through the same bounded gate, never described as clean.

After deterministic lint passes, `first_principles_review.py` checks eligible
substantive interactive source edits. The same canonical gate is wired across
all seven runtimes below. Manna worker checkouts and sessions with an active
Manna claim are exempt; documentation, tests and mechanical changes do not
trigger it. The review prefers a rival lab through `steward_board` and admits
complete evidence using `estimate_tokens` and model-record context limits.

The runner allows 30 seconds; the hook budgets 26 seconds internally, with
review capped at 22 seconds after lint. A timeout requests `agent-do hygiene
lint --review --json`, which gives review 120 seconds and reuses the live turn
manifest when available. Executed clean receipts under
`$AGENT_DO_HOME/hygiene/reviews/` bind the repository root, baseline, source and
touched tests. Changed contents invalidate reuse. Disabled or unconfigured AI
skips review without recording a clean receipt.

Architectural findings or timeout permit one review continuation. An unchanged
retry releases with residual context; unavailable reviews release with an
unavailable receipt. These releases do not certify a pass. See the
[hygiene review contract](../tools/agent-hygiene/README.md#interactive-architectural-review)
for packet contents, eligibility and receipt fields.

Claude and Codex register prompt, pre/post tool, and Stop events. Cursor uses
`beforeSubmitPrompt`, `preToolUse`, `afterFileEdit`, `afterShellExecution`, and
`stop`, including its `followup_message` continuation field. Antigravity uses
`PreInvocation`, both tool events, and `Stop`; its hygiene gate retains its
progress counter during continuations. OpenCode's plugin waits for queued
post-tool recording before the next pre-tool snapshot or Stop, including when
a tool reports failure after modifying files. Factory Droid and Sourcegraph Amp
use the same structural-change predicate and bounded Stop gate.

Bootstrap and SessionStart run `agent-do hygiene guard install` inside Git
repositories. Installation preserves existing pre-commit and pre-push hooks.
Both gates enforce `doc_rot`; pre-push reads outgoing trees and checks
branch-horizon coupled-document review with source-attributed waiver receipts.
SessionStart setup is silent best effort; explicit bootstrap reports failure.
`AGENT_DO_HYGIENE=0` opts out of automatic setup and turn checks. Verification:
`python3 tests/test_hygiene.py` and `python3 tests/test_hygiene_hooks.py`.

## Prose feedback and the prose Stop gate

Two hooks hold written prose to `agent-do deai`: `agent-do-prose-lint.py`
gives early feedback while a turn runs, and `agent-do-prose-stop-gate.py`
checks every document the turn produced before the turn may end. Both read and
write one per-session ledger, `lib/prose_turn_ledger.py`, keyed by the same
session key as the UI touch ledger (`lib/touch_ledger.session_key`) and guarded
by `fcntl.flock`, so sibling agents in the same checkout never see each other's
documents. Existing installations need the new wrappers and registrations;
adding source code alone does not activate a hook.

**Turn watermark.** On prompt entry (`UserPromptSubmit`, Cursor
`beforeSubmitPrompt`, Antigravity `PreInvocation`, OpenCode `chat.message`) the lint hook records the
turn's start time and a bounded snapshot of the modification time and size of
every document already in the working directory, then exits silently. Documents
are files ending in `.md`, `.markdown`, `.txt`, `.rst`, `.pdf`, `.docx`,
`.pptx`, `.rtf`, or `.odt`, outside `.git`, virtual environments,
`node_modules`, `.manna`, `.coord`, `.zpc`, `.dev`, build output, and
`tests/fixtures`. Nothing that existed and was unchanged before the prompt
belongs to the turn, so another session's dirty files are never picked up and
nothing depends on `git status` or Spotlight.

**During the turn.** After each tool call the lint hook records what the call
touched: documents and generator scripts named by a file-edit tool, and, for a
shell tool, documents, generator scripts, and output directories named in the
command line (redirection targets and flags such as `--out` or `-o`). When a
document was written directly, the hook runs
`agent-do deai lint <path> --register auto --json` and returns every flagged
rule as advisory `additionalContext`, with no truncation: each occurrence's
anchor (`page 4:line 12`, `slide 3:line 2`, `p14`, or `line:column`) and, for
rate and word-bank findings, the exact `cuts_needed` and per-term
`repeat_cuts_needed`. Declared waivers are listed with their reasons.

**At Stop.** The Stop gate collects the turn's documents: everything named
explicitly, plus any document in a watched directory whose modification time is
after the watermark and whose size or time differs from the snapshot. When a
rendered file (`.pdf`, `.docx`, `.pptx`, `.rtf`, `.odt`) and an editable source
(`.md`, `.markdown`, `.txt`, `.rst`) with the same stem both changed, only the
source is checked and the report says to revise the source and rebuild the
rendered file. A rendered file that changed alone is checked directly, and the
report names any generator script the turn wrote or ran. A clean set ends the
turn silently (or prints a one-line waiver receipt when waivers were applied). Remaining findings block the turn once with the full report; a
second block happens only if the previous round reduced the total number of
hits, and never more than twice. A round that fixes nothing, or a third round,
releases the turn with a non-blocking summary of what is left, so the gate can
never loop. With no documents in the turn the gate exits immediately.

**Registers.** `--register auto` picks the pack per file, first match wins:
a `deai_register:` frontmatter key or `<!-- deai-register: NAME -->` comment;
writing folders (`drafts`, `essays`, `readings`, `manuscript`, `chapters`,
`letters`, `substack`) select `all`, `email`/`emails` select `email`, and
`product-answers`/`product_answers` select `product-answer`; deliverable formats
(`.pdf`, `.docx`, `.pptx`, `.rtf`, `.odt`) select `briefing`; code-repository
documentation (`README`, `CHANGELOG`, `ARCHITECTURE`, `CONTRIBUTING`, `CLAUDE.md`,
`AGENTS.md`, `SECURITY.md`, `LICENSE`, anything under `docs/`, `.handoff/`,
`.manna/`, or `specs/`, or any file in a repository with a software manifest)
selects `default`; standalone prose anywhere else selects `briefing`. The
`briefing` pack keeps literal technical and physical nouns legal (`engine`,
`threshold`, `architecture`, `calibrate`) while still catching corporate filler,
triads, and the statistical word bank. `voice` and `essay` are aliases of `all`;
`technical` is an alias of `default`.

**Extraction.** `deai lint` reads `.docx`, `.pptx`, and `.odt` with the Python
standard library (`zipfile` and `xml.etree`), `.html` with `html.parser`
(scripts, styles, and SVG removed), `.rtf` with macOS `textutil` or a standard
library fallback, and `.pdf` with `pdftotext` (split on form feeds so every line
maps to a page). No third-party Python package is required; linting a PDF
without `pdftotext` installed reports a clear error.

**Quotes and waivers.** Text between `<!-- deai-quote: SOURCE -->` and
`<!-- /deai-quote -->` is masked when `SOURCE` names where it came from (three or
more non-space characters). `<!-- deai-allow RULE: REASON -->` exempts one rule
on its own line and the next; `<!-- deai-allow-doc RULE: REASON -->` exempts it
for the whole document. A reason needs at least eight characters, and every
waiver appears in the result's `waivers` list, so nothing is waived silently.

`AGENT_DO_PROSE_LINT=0` disables both hooks. Neither rewrites text. Focused
checks: `python3 tests/test_prose_lint_hook.py`, `python3 tests/test_deai.py`,
and `python3 tests/test_install_specs.py`. These exercise local CLI fixtures and
registration coherence without installing hooks or opening a host session.

## The wrapper upgrade model

Installed hooks are not copies. Each is a small version-tagged wrapper (`WRAPPER_VERSION` in install.sh, currently 2) that resolves the repo and delegates to the canonical hook at `<repo>/hooks/claude/<file>` or `<repo>/hooks/codex/<file>`:

- Python wrappers use `runpy.run_path` and insert `<repo>/lib/` into `sys.path` first, so hook imports (`from registry import ...`) resolve
- Bash wrappers `exec` the canonical file
- Repo resolution order: `AGENT_DO_REPO` env var, then the `~/.agent-do/install-path` breadcrumb; if neither resolves, the wrapper writes one stderr line and exits 0 (hooks fail open, never block a session)

Consequences:

- `git pull` updates flow through automatically; the next hook event runs the current repo code
- Re-run `install.sh` only when the wrapper format version bumps, a hook file is added, or the repo moves (rewriting the breadcrumb)

## Codex registration (hooks.json)

`./install.sh --codex --register-hooks` merges the Codex registrations
idempotently, preserving personal and host hooks and top-level settings. The
shipped `hooks/codex/hooks.json.example` is the canonical registration spec.
Existing files are backed up before atomic replacement; invalid JSON is refused.
`--uninstall` removes only owned registrations. `CODEX_HOOKS_JSON` relocates the
settings file and `CODEX_HOOKS_DIR` relocates installed wrappers. Without
registration approval, the installer prints the corresponding snippet.

Codex reads `~/.codex/hooks.json`. The full template lives at `hooks/codex/hooks.json.example` and registers SessionStart (`matcher: "startup|resume"`, 10s), UserPromptSubmit (5s; includes `agent-do-prose-lint.py` for the turn watermark), PreToolUse (`matcher: Bash`, 10s), PostToolUse (`agent-do-touch-ledger.py`, `agent-do-design-check.py`, `agent-do-pulse-record.sh` at 5s, and `agent-do-prose-lint.py` at 10s), and Stop (`agent-do-coord-doorbell.py`, `agent-do-design-stop-gate.py`, `agent-do-pulse-record.sh` at 5s, and `agent-do-prose-stop-gate.py` at 30s). The Codex wrappers under `~/.codex/hooks/` delegate to the canonical repo hooks just like the Claude wrappers.

Codex supports `hookSpecificOutput.additionalContext` on PreToolUse and PostToolUse, so the same tool-preference and sub-100ms `design audit --fast` hooks serve all runtimes. Codex parses but does not enforce `permissionDecision: "deny"` on PreToolUse, while `Stop` supports single-bounce `decision: "block"` continuations guarded by `stop_hook_active`.

## Antigravity registration (hooks.json)

The Antigravity CLI (`agy`) reads its global hooks from `~/.gemini/config/hooks.json`, a JSON object of named hooks shared with the Antigravity app and IDE ([hooks reference](https://antigravity.google/docs/hooks/)). agent-do owns one name in it, `agent-do`:

```bash
./install.sh --antigravity --register-hooks   # install the wrapper and merge the entry
./install.sh --antigravity --print-only       # install the wrapper and print the entry to merge by hand
```

The merge (`hooks/antigravity/agent-do-antigravity-register.py`) adds or updates that one entry, backs the file up first, writes nothing when nothing changes, keeps an `"enabled": false` you set, and refuses a file that is not a JSON object rather than replace it. The entry registers `SessionStart`, `PreInvocation`, `PreToolUse` for tool snapshots, `PostToolUse`, and `Stop`, each running the one wrapper with the event name as its argument (setting explicit timeouts of derived timeouts on `PreInvocation` and `Stop` where the inner hook budgets exceed Antigravity's default timeout, and taking the default timeout on the remaining events).

This hook is how an Antigravity session gets an agent-do identity at all. `agy` names its conversation to its hooks, so the hook nominates that `conversationId` for the `agy` process above it, and every `agent-do manna` or `agent-do coord` call beneath that process resolves it by ancestry (requiring a valid `ANTIGRAVITY_CONVERSATION_ID` matching that bound root). Without the hook a session is unbound: Manna refuses with exit 2 and coord reports `native_identity.status: "unbound"`. [docs/LAUNCH-IDENTITY.md](LAUNCH-IDENTITY.md) has the full contract, including what a launcher must clear from the environment.

The nomination is taken only on the kernel's word: the caller runs in the `agy` process's own session (a hook, not a command the agent ran), that process runs the signed Antigravity CLI, and it holds Antigravity's presence lock for that conversation. One `agy` process holds one verified root conversation, the first its hooks name: subsequent subagent hooks naming child conversations return `subagent` and preserve the root binding without conflicting or invalidating the parent session (`mn-77b683`), while commands beneath `agy` must carry an `ANTIGRAVITY_CONVERSATION_ID` matching the bound root (mismatched markers fail closed with exit 2). One conversation is one process at a time, and an `agy` started beneath another `agy` binds nothing (`nested`). The installer writes the one fact this needs into agent-do's own home (`$AGENT_DO_HOME/manna/host-runtimes.json`: where the Antigravity CLI keeps its state) and writes nothing of Antigravity's for it.

`agy` can run the agent's commands inside a terminal sandbox, and does so in `auto` mode, the mode a session with no saved mode starts in. There an agent-do under your home directory cannot be executed and the process table cannot be read, so the agent's own `agent-do` commands identify nobody (exit 2 from agent-do where it can run at all; never the launching session). Hooks run outside the sandbox, so binding is unaffected. The sandbox is a setting of the session: an allow rule such as `command(agent-do)` decides whether `agy` asks before running a command, not where it runs. A session whose agent should take part in agent-do is started with the sandbox off; [docs/LAUNCH-IDENTITY.md](LAUNCH-IDENTITY.md) gives the settings that were run and what turning it off means for every other command.

The installer ends by saying what is in place: whether `agy` was found and whether it is the signed code a bind requires (its signature is checked; it is never run), whether the wrapper exists, whether the entry is registered, stale, or switched off, and what the trust record holds. Antigravity has no session-end, prompt-submit or notification event, so there is no `coord stop` on exit (the `agy` process ending retires the session) and no `needs-user` pulse from this hook. Registering it signs nobody in and starts nothing.

## Factory Droid, Cursor CLI, and Amp

```bash
./install.sh --droid-only
./install.sh --cursor-only
./install.sh --amp-only
```

Each command installs only its runtime integration and the repository breadcrumb,
without dependency builds or app launches. `AGENT_DO_HOME` selects agent-do's
state directory (default `~/.agent-do`). An existing breadcrumb must name this
checkout; a conflicting checkout is refused. Add `--print-only` to preview
without writing integration configuration. The shared Bash bootstrap can still
refresh its runtime symlink under `$AGENT_DO_HOME/runtime/bin/`.

Droid copies `hooks/droid/` to `$AGENT_DO_HOME/hooks/droid/` and merges its six
events into `~/.factory/settings.json`. Existing settings, custom models and
third-party lifecycle hooks, including Holy's state hook, stay intact. Changed
settings receive a backup; repeat installs produce no duplicate entries.

Cursor copies six native files to `~/.cursor/hooks/` and merges six event arrays
into `~/.cursor/hooks.json`. CLI commands `cursor-agent` and `agent`, or an
existing `~/.cursor` directory, enable detection during a full install. Full
installs register with `--register-hooks`; `--cursor-only` registers directly.
Upgrades replace old registrations and retire only generated agent-do wrappers.
Holy's `--observer` hook and other user hooks remain in place.

Amp copies its Python adapter to `$AGENT_DO_HOME/hooks/amp/` and stamps that
path into `${XDG_CONFIG_HOME:-$HOME/.config}/amp/plugins/agent-do.ts`. The
installer refuses an existing plugin without the `// agent-do-amp-plugin `
header. Restart Amp yourself to load the plugin. Re-running installation leaves
an unchanged plugin untouched.

Installed adapters resolve the canonical repository through `AGENT_DO_REPO`
or the installation breadcrumb. The shared runner recognizes executable names
from `lib/runtimes.json`; pulse events preserve complete Manna pins and attribute
Droid, Cursor, and Amp activity to the corresponding runtime.

## OpenCode

OpenCode 2.x loads every file in the `plugins/` folder of its config directory (`$OPENCODE_CONFIG_DIR`, else `$XDG_CONFIG_HOME/opencode`, else `~/.config/opencode`). agent-do owns one file there, `agent-do.ts`:

```bash
./install.sh --opencode-only   # the adapter and the plugin, nothing else
```

The plugin sends OpenCode's session, prompt, tool and turn-end events to an adapter under `~/.agent-do/hooks/opencode/`, which runs the same hook scripts the other runtimes use. The installer refuses OpenCode 1.x and refuses to replace a file it did not write. Events, identity and limits: [hooks/opencode/README.md](../hooks/opencode/README.md).

## Environment the hooks establish

SessionStart writes three exports to `CLAUDE_ENV_FILE`, which Claude Code sources for every subsequent Bash call in the session:

| Export | Purpose |
|--------|---------|
| `PATH=<agent-do dir>:$PATH` | Every Bash call can invoke `agent-do` without installation assumptions |
| `AGENT_DO_COORD_SESSION=<session_id>` | Coord identity anchors to the Claude session; every Bash call derives the same agent id, and SessionEnd retires exactly that identity |
| `CLAUDE_SESSION_ID=<session_id>` | Manna derives a stable private ownership proof under the machine-local key, so separate shell calls and restarted processes recover the same authority without storing a bearer token in the board |

The payload's `session_id` outranks anything the session inherited: both
exports are written every time the hook fires, and an inherited
`CODEX_THREAD_ID` or `CLAUDE_THREAD_ID`, which Manna and coord read first, is
blanked. A session started from another session's shell, or in a tmux server
whose environment carries one session's id, is therefore itself and not its
launcher (`docs/LAUNCH-IDENTITY.md`, "A session that inherits another's
variables"). A complete pre-existing Manna identity pair is respected.
An incomplete Manna pair is neutralized so derivation can take over. Cursor's
SessionStart adapter persists its conversation id as `CLAUDE_SESSION_ID`, using
the same proof path as Claude. An orchestrator that pins one identity per lane
must set both Manna variables. Codex has no hook environment export channel, so
Manna derives the same private proof on each invocation from `CODEX_THREAD_ID`
and a mode-0600 key under `$AGENT_DO_HOME/manna/`; plain shells without a host
identity fail closed. Antigravity is not read from the environment at all:
its hook binds the conversation to the `agy` process instead (previous
section), and beneath that process none of the variables above is read for
identity, so one a launcher left behind cannot name the session. A Claude,
Codex or second `agy` started beneath an `agy` process is refused an identity
for the same reason: its variables may have come down through `agy`, and an
`agy` process's tree is one session.

## Presence gating

The hooks decide what to inject by looking at the repo, not configuration:

| Signal | Effect |
|--------|--------|
| `$CWD/.manna/` exists | SessionStart injects the Manna board (`manna context --max-tokens 1500`) and, when `.manna/drift.yaml` contains findings, the drift greeting; SessionEnd runs `manna reconcile --fix --only dead_claim,blocker_desync --write-drift` (the only two repairs `--fix` has: claims coord positively verified dead or stopped abandoned, resolved blockers cleared; `landed_open` is advisory in every path, so a landed row is only ever reported with its next step; mn-880173) |
| `<git-dir>/agent-do/coord/` exists | SessionEnd runs `coord stop`; SessionStart injects coord interrupts or a focus reminder when active peers exist |
| `$CWD/.zpc/` exists | SessionStart injects zero bytes of ZPC memory (ZPC v2); mid-session sensor tripwires fire on `UserPromptSubmit` and `PreToolUse` |
| Frontend markers (`DESIGN.md`, package.json frameworks, `.tsx`/`.vue`/`.svelte` files, Flutter) | SessionStart injects the `agent-do design` invariant (`init`, `asset`, `audit`) and interactive `agent-do glass` surface and root `DESIGN.md` lock state |
| `bootstrap --recommend` reports pending setup | SessionStart raises the bootstrap prompt (native macOS dialog by default, context ask otherwise; `AGENT_DO_BOOTSTRAP_PROMPT_MODE=native|context|disabled` overrides). A nonempty board without strict identity/config surfaces `legacy board: run agent-do manna migrate` |

A repo with none of these gets the tooling reminder and project-scoped suggestions only.

## Output conventions an orchestrator can rely on

- **`--json` everywhere it matters**: tools built on `lib/json-output.sh` accept `--json` and emit a `{"success": true|false, ...}` envelope (`json_success` / `json_error` / `json_result` / `json_list`). Snapshot-style reads built on `lib/snapshot.sh` emit a JSON object opening with `tool` and `timestamp` fields; `AGENT_DO_SNAPSHOT_COMPACT=1` forces single-line output.
- **agent-manna** prints YAML by default (a `success:` envelope) and JSON with `--json`. Its own exit codes are 0 success, 1 user error, 2 system error; `lint` exits 1 on findings, and `reconcile` exits 0 on advisory findings (`landed_open`, `dead_claim`, `blocker_desync`, `stale_dream`, `dangling_track`, `doc_reference`) while exiting nonzero on structural integrity findings (`workflow_sprawl`, `orphan_handoff`, `prompt_pairing`, `handoff_presentation`) or when `--fix` fails.
- **agent-coord** emits JSON with `--json` on every verb.
- **Natural-language mode** (`agent-do --json "intent"`) returns structured status objects: `success`, `tool_error` (with `exit_code`, `stdout`, `stderr`), `needs_input` (with the question), or `error`, plus the resolved route's contract `beats` and `attributes`.

## Natural-language exit codes and the clarification loop

| Code | Meaning |
|------|---------|
| `0` | Routed and executed successfully |
| `1` | Error: no matching tool, tool failure, missing dependency |
| `2` | Needs input: ambiguous intent, or a destructive/sensitive route that requires confirmation |

On exit 2 the orchestrator answers the question and retries with context:

```bash
agent-do -n "restore the database"
# ? Which database session should I target? ... (exit 2)
agent-do --context "the staging postgres session" -n "restore the database"
```

Routes that resolve to a verb marked `destructive` or `sensitive` in its contract also return exit 2 with an explanatory question unless `AGENT_DO_AUTO_DESTRUCTIVE=1` is set. The structured API (`agent-do <tool> <verb>`) is never gated; the gate exists because natural language adds interpretation risk.

## Contracts surface for orchestrators

Before scheduling parallel agents, read the safety surface once:

```bash
agent-do harness contracts surface --json
```

Alongside the standard success envelope, the payload is bucket lists of `{tool, verb}` objects: `read_only` (beat union ⊆ {snapshot, verify}; safe to run concurrently), `write` (serialize), and one bucket per attribute (`destructive`, `sensitive`, `long_running`, `passthrough`, `polymorphic`, `composite`, `own_state`). Policy that follows directly:

- schedule `read_only` verbs freely in parallel; queue `write` verbs per shared resource
- treat `own_state` writes as parallel-safe (they touch only the tool's own cache)
- require confirmation or explicit intent for `destructive` and guard the output of `sensitive`
- expect `long_running` verbs not to return; run them detached
- classify `polymorphic`/`passthrough` calls by their payload, not their verb

The coarse per-tool `concurrency: read|write|mixed` field in `registry.yaml` summarizes the same data and is validated against it. `agent-do harness contracts validate --json` is the machine-readable gate result if you want to assert the declarations are intact before trusting them.

## Credential resolution

Tools declare their secrets in `registry.yaml` (`credentials: required/optional/one_of`). Resolution order everywhere (dispatcher, intent router, health checker):

1. the current process environment
2. the OS secure store via `agent-do creds` (macOS Keychain, Linux Secret Service, Windows per-user store)

```bash
agent-do creds store RENDER_API_KEY --stdin   # store once
agent-do creds check --tool render            # verify a tool's declared credentials
agent-do creds required namecheap             # list what a tool expects
```

Secrets never belong in command arguments, docs, or committed files; store them once and let resolution find them.

## Board conventions for agent teams

These are the conventions the manna tooling checks mechanically; teams that follow them get drift detection for free.

**The grammar.** Every issue is a **track** (a named grouping with intent), an **item** on a track, or a **dream** (raw intake, exempt from tracking, converted or closed with a written reason). Commits that advance an item cite it with a `Manna: mn-xxxxxx` trailer. The board is the only backlog.

**Commit trailers.** A trailer is a commit-body line that is exactly `Manna: mn-xxxxxx` (key case-sensitive, one id per line, multiple lines allowed). `manna reconcile` scans the last 500 commits for trailers and reports issues that landed but are still open (`landed_open`).

**Session identity.** Claude and Cursor SessionStart hooks persist stable host
session ids; Codex supplies its opaque thread id. Manna derives ownership from
those ids plus a machine-local secret. Scripted lanes set both explicit values,
for example:
`MANNA_SESSION_ID=lane6-internals MANNA_SESSION_TOKEN=<32+-character-secret> agent-do manna claim mn-133ad6`.
Claims made under an identity that coord later reports dead or stopped
surface as `dead_claim` findings (a stale record is an aged lease, not death;
an unbound claimant is unseen, not dead), and `reconcile --fix` releases only
when the complete inspected row still matches.

**Generated handoff pairing.** `agent-do bootstrap` runs `manna init` for new
boards and strict-scaffold repair, and `manna migrate` for a detected nonempty
legacy board. New boards receive `.manna/workflow.yaml` and a paired
`.handoff/` root (git-tracked on private repositories via `git_tracked: true`,
or local-only and gitignored on public repositories via `git_tracked: false`). `manna create` generates one initial work order for each
actionable item and stores the same repository-relative path in the issue's
`prompt` field. `.manna/handoff-order.yaml` owns priority. `manna sync`
transactionally derives dense `.handoff/<NN>[b<MM>]-<mn-id>-<slug>.md` names
and the README index from board state. A bare filename is safe to launch;
`bMM` names the highest-numbered still-open blocker. Dreams remain
board-only; tracks gain a dispatch work order when created or paired via `handoff attach`.

The handoff contains exactly one claim target for its item. `manna claim`
checks the file, pointer, claim command, canonical root, and (on `git_tracked: true`
boards) Git visibility before it writes any state; a broken pair exits 2. `manna lint` checks the same
contract as a board gate: on `git_tracked: true` private boards it reports `workflow_tracking` with
`git-tracked: no` for each canonical board file outside the Git index, while on
`git_tracked: false` public boards local gitignored board files pass cleanly (and warn if staged). `manna reconcile` checks both directions under
`.handoff/` and reports `workflow_sprawl` when active local work appears under
`.handoffs/`, `.dev/session-prompts/`, or nested `handoff-prompts/` roots. Bare
id mentions are data, not claims; only `manna claim <id>` command lines bind.
`manna lint` and `manna reconcile` also report filename/index drift with
`agent-do manna sync` as the repair. A live claimed handoff is never renamed;
its number stays reserved until release.

Nonempty boards created before workflow version 1 remain legacy until an
explicit `agent-do manna migrate`. The migration creates sealed handoffs for
active items, grandfathers done rows, exempts tracks and dreams, releases
claims without ownership proofs, and publishes strict identity last in one
recoverable transaction. Their absolute pointers, `PROMPT:` description fallback,
and `.dev/session-prompts/` reverse scan keep working. This compatibility path
prevents an agent-do upgrade from rearranging a live campaign silently.
An identityless nonempty board directs every caller to this migration command;
an empty identityless board and an authenticated pending init journal direct
the caller to `manna init`.

**The loop.** Claim before working, `done` only after verification (done requires the claim), file stray ideas with `agent-do manna dream "<spark>"` (routes to the nearest board walking up from cwd, else the global inbox under `~/.agent-do/inbox`), and let SessionEnd's reconcile write `.manna/drift.yaml` so the next session starts by reconciling the board against reality.

## CLAUDE.md snippet (hookless integration)

For harnesses without hooks, or as reinforcement alongside them, add to the project's instruction file:

```markdown
## agent-do (Universal Automation CLI)

BEFORE using raw commands (xcrun, adb, osascript, curl for APIs, etc.),
CHECK if agent-do has a tool:

    agent-do <tool> <command> [args...]   # Structured API (AI/scripts)
    agent-do -n "what you want"           # Natural language (humans)
    agent-do suggest "task"               # Likely tool/command for a task
    agent-do suggest --project            # Likely tools for this repo
    agent-do find <keyword>               # Keyword search across tools
    agent-do --list                       # List all registered tools
    agent-do <tool> --help                # Per-tool help
    agent-do --health                     # Dependency readiness
    agent-do creds check --tool <tool>    # Check declared credentials
```

Other harnesses follow the same pattern in their own config surface (`.cursorrules`, `.aider.conf.yml`, `.continue/config.json`): document the API, and enforce with hooks where the harness supports them.

## Nudge vs block mode

PreToolUse defaults to nudge mode: `additionalContext` reminders, command still runs. Nudges are session-state-gated (an observed `agent-do` invocation suppresses further nudges for that tool this session) and telemetry-recorded (`agent-do nudges stats`, `agent-do harness nudges effectiveness`). Safe commands are skipped entirely: git, npm, python and friends, file utilities, localhost curl, `--help`/`--version`, and agent-do invocations themselves (which instead get an advisory heads-up when the verb is contract-marked destructive or sensitive).

To block instead of nudge, edit `hooks/claude/agent-do-pretooluse-check.py` to emit `permissionDecision: "deny"`. Claude Code enforces it; Codex does not. Do not block coord focus reminders; the agent must see them to act on them.

## Uninstalling

```bash
./install.sh --uninstall
```

Removes the symlink, breadcrumb, generated index (only when it carries the generator marker), the agent-do hook wrappers, native adapters, and stamped plugins from `~/.claude/hooks/`, `~/.codex/hooks/`, `~/.cursor/hooks/`, `~/.agent-do/hooks/droid/`, `~/.agent-do/hooks/amp/`, `~/.agent-do/hooks/antigravity/`, `~/.agent-do/hooks/opencode/`, `~/.config/amp/plugins/agent-do.ts`, and `~/.config/opencode/plugins/agent-do.ts` (touching nothing else in those directories), and automatically removes owned hook entries from `~/.claude/settings.json`, `~/.codex/hooks.json`, `~/.cursor/hooks.json`, `~/.factory/settings.json`, and `~/.gemini/config/hooks.json`.

## Stateless Manna workers

`agent-do manna dispatch <id>...` (or `--ready`) validates canonical readiness,
sealed handoff contents and resolved staffing before launching native workers in
detached `manna-worker-<id>-<suffix>` tmux sessions. `--plan-only --json` emits the
validated command, brief, working directory and identity names to clear without
changing worktrees or tmux. Explicit `--runtime`, `--model`, `--level` and
`--isolation` override staffing. Items default to isolated `.dev/worktrees/manna-<id>`
checkouts; tracks default to the canonical checkout. `--socket` overrides
`AGENT_DO_TMUX_SOCKET`, otherwise the default tmux server is used.

Workers claim for themselves, use canonical sealed work orders and commit with
`Manna: <id>`. Dispatch never stores worker state or claims on their behalf. It
clears inherited runtime identity from both the launch environment and tmux server.
Antigravity also requires complete hook readiness and no enabled or
unreadable MCP configuration (empty 0-byte `mcp_config.json` files are accepted).

`agent-do manna reap <id>...` (or `--done`) removes only done workers whose
worktrees are clean and whose commits are merged into the canonical checkout's
HEAD. It discovers sessions from tmux, including extra local sockets, and refuses
unfinished work, dirty files or unmerged commits before killing sessions. No
worker daemon, receipt database or persistent worker registry is involved.

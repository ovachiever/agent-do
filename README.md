<p align="center"><img src="assets/agent-do-logo.png" alt="agent-do" width="360"></p>

`agent-do` is a command-line runtime and tool suite for fleets of AI coding agents. It puts 103 tools behind one dispatcher, `agent-do <tool> <command>`, alongside the coordination primitives multi-agent engineering requires: a work board with cryptographically authenticated claims (`manna`), an OS-verified session and file-ownership broker (`coord`), a sensor-driven project knowledge store (`zpc`), a curated external documentation index (`context`), and lifecycle hooks for five agent runtimes. Install it once on a workstation or build host, and every agent session operates through the same shell contract.

## Why it exists

A single coding agent inside a repository is capable: it reads source files, edits code, runs test suites, and inspects diffs. Two failure modes appear as soon as a team runs multiple sessions across real infrastructure.

First, every session starts cold. Even with instruction files in the repository, concurrent agents improvise incompatible workflows: two sessions start the same task, one overwrites files another is actively building, and neither can tell whether a peer session is alive or crashed an hour ago. Asking agents to be careful in prompt text does not hold across ten parallel terminals.

Second, the moment an agent reaches outside local files (to inspect a web application, check a database schema, verify DNS propagation, triage CI, or call a cloud API), it has no uniform contract. Left alone, it improvises brittle `curl` calls, ad hoc Playwright scripts, hardcoded token limits, or secrets pasted into shell commands.

`agent-do` replaces improvisation with executable contracts. Every agent interacts with tools, peers, credentials, and work orders through one CLI surface:

```bash
agent-do <tool> <command> [args...]
```

Behind that entrypoint sit **103 tools** and **973 declared commands**, backed by machine-readable safety contracts, OS-keychain credential injection, liveness-verified coordination, and hooks for **Claude Code**, **Codex**, **Cursor**, **Antigravity CLI**, and **OpenCode 2.x**.

## The tools on the bench

Every tool in `registry.yaml` follows a five-beat execution model: **Connect, Snapshot, Interact, Verify, Save**. Every command verb maps to those beats and declares explicit behavioral attributes so orchestrators know what a command can touch before running it.

### Snapshot: state as structured data

Text-native agents need structured state with addressable handles rather than opaque pixels. `browse snapshot -i` renders a live DOM into numbered interactive elements (`@e1`, `@e2`, ...) ready for deterministic clicks and fills. `db snapshot` and `psql snapshot` emit relational schemas as JSON. `macos` exposes the desktop accessibility tree. Every read surface supports `--json`.

### Interact: machine-readable safety surface

`agent-do harness contracts surface --json` classifies the entire command surface from `registry.yaml`:

- **550** read-only verbs (`snapshot` / `verify` beats only; safe to parallelize)
- **570** write verbs (`connect` / `interact` / `save` beats)
- **62** destructive verbs (irreversible state deletion; gated under natural-language routing unless explicitly authorized)
- **32** sensitive verbs (emit or persist secret material)
- **11** passthrough verbs (arbitrary-code or query escape hatches)

Three automated gates keep `registry.yaml` honest in `./test.sh` and CI:
1. `harness contracts validate` enforces 100% contract coverage across all 103 tools, concurrency consistency (`16` `read`, `17` `write`, `70` `mixed`), and declared provenance (`bounds:`) for output caps.
2. `harness contracts drift` diffs every tool's declared `commands` against its live `--help` output and fails the build on any unimplemented promise.
3. `harness contracts audit` executes safe read-only verbs inside an isolated scratch directory to verify they return structured output without stray mutations or hangs.

### Verify: check mutations against live state

Verification is built into tool workflows rather than left to caller discipline. `browse wait --stable` blocks until network and DOM layout settle. `namecheap` and `resend` read DNS records back from the provider after every write. `git commit` scans staged diffs for secret-shaped tokens and blocks accidental leaks before creating a commit.

Frontend engineering uses the same closed-loop verification through `agent-do design`, a stateless four-verb invariant engine (`init`, `asset`, `canvas`, `audit`) anchored on a root `DESIGN.md` specification:
- `design init` compiles and lints perceptual OKLCH tokens, typography scales, and WCAG contrast rules into CSS custom properties and Tailwind `@theme` blocks, or deals mode-aware orthogonal design archetypes across live `/proto-1..3` routes using monorepo and route-topology context (`--mode`, `--brief`; `--lock` prunes losing prototype routes once a direction is chosen).
- `design asset` generates token-bound layered SVGs, RGBA depth-decomposed parallax plates, and credited CC0/CC-BY photography.
- `design canvas` mounts a Shadow-DOM live canvas HUD over Chrome DevTools Protocol (defaulting to `Interact` passthrough so forms and navigation work natively) with React 18/19 V3 SourceMap resolution, Next.js frame filtering, context-aware token controls, and intentional `Alt+Drag` / `Alt+Click` gestures; with `--watch` it live-edits the resolved source file from each surgical note, token tweak, or sibling reorder via the `code` model role (atomic writes for Next.js and Vite Fast Refresh, in-browser `Undo`, or `--passive` for log-only capture).
- `design audit` runs sub-100ms offline AST template-cliche checks (`--fast`) or 63 rendered DOM line-box physics, quality, and template-cliche checks across 375/768/1440 viewports joined with per-route parallel spatial vision critique, writing turn receipts verified by runtime Stop gates.

Written prose gets the same treatment through `agent-do deai`, an offline linter with measured ceilings. `--register auto` routes each file to a pack: code-repository docs to `default` (technical terms stay legal), PDFs, Office files, memos, and standalone notes to `briefing` (literal nouns stay legal, corporate filler does not), and essays, drafts, and readings to `all`. It reads `.md`, `.txt`, `.rst`, `.html`, `.docx`, `.pptx`, `.odt`, and `.rtf` with the Python standard library and `.pdf` through `pdftotext`, anchors each finding to a page, slide, or paragraph, and states how many cuts a statistical finding needs to pass. Attributed quotes are masked, and every waiver must carry a visible reason. A per-session turn watermark lets the prose Stop gate check exactly the documents a turn wrote, including ones a shell command or generator script produced.

### Credentials (`creds`)

Tools declare required and optional secrets in `registry.yaml`. Secrets live in OS-level secure storage (macOS Keychain, Linux Secret Service or `0600` local store fallback, Windows Credential Manager). At dispatch time, `agent-do` resolves only the credentials declared by the target tool and injects them into the child process environment, keeping keys out of shell profiles, command arguments, logs, and commits.

`OPENAI_API_KEY` carries explicit-read protection uniformly across macOS, Linux, and Windows. Routine tool dispatch, status checks, and intent routing inspect credential metadata without reading or unlocking the secret value. Only an explicit `agent-do creds get OPENAI_API_KEY --reveal` or `agent-do creds export OPENAI_API_KEY` (or `AGENT_DO_ALLOW_OPENAI_KEY=1`) reads the key, and bulk `--tool` exports refuse tools listing it.

### Visible-desktop safety (`+live`)

Commands that drive the visible desktop, control a headed user browser, or send messages under a human account require an explicit `+live(scope=...,app=...,ttl=...)` modifier on the command line. Without an active grant, live- actuation verbs fail closed.

## Who is in the building (`coord`)

When several agents work in one repository at once, `coord` maintains shared presence, path ownership, and inter-agent interrupts under common-Git coordination storage (`.git/coord` across linked worktrees).

Presence is verified against the operating system kernel (`kill -0` plus exact process start-time matching), preventing recycled PIDs or reused `tmux` panes from impersonating finished sessions. Agents declare a role (`builder`, `auditor`, `researcher`, `overseer`), structured focus, target branch, and owned paths. Overlapping builders trigger immediate contention interrupts on both sessions naming the remedy: split file ownership first, or isolate in a git worktree when build artifacts collide. Agents exchange review artifacts and scoped approvals as durable file-pointer drops (`drp-*`) with explicit delivery, acknowledgment, resolution, and host-adapter wakeup (`coord-wake/1`) states.

<p align="center"><a href="assets/manna-serve-coord.png"><img src="assets/manna-serve-coord.png" alt="Coordination view: liveness-verified sessions, active focus and path claims, and worker inspection" width="900"></a></p>

## The work board (`manna`)

`manna` is the structured issue tracker and work-order engine stored in `.manna/` alongside paired `.handoff/` work orders:

- **Private vs. public repository tracking:** On private repositories (`git_tracked: true`), `.manna/` and `.handoff/` are git-tracked so board history and sealed work orders travel with the codebase, enforced by `manna lint` and `manna reconcile`. On public repositories (`git_tracked: false`, auto-detected via repository visibility or `.gitignore` by `agent-do bootstrap` and `manna init --git-tracked auto`), `.manna/` and `.handoff/` operate locally on disk while remaining cleanly gitignored so internal ticket state and drift reports never enter public commits.
- **Strict three-kind grammar:** Every entry is a **track** (a multi-item program), an **item** (claimable engineering work), or a **dream** (a parked idea that `manna claim` refuses with exit code `2` until the board operator converts it).
- **Authenticated claims and sealed work orders:** Claims store an HMAC proof derived from the host runtime's verified session identity under a machine-local key (`~/.agent-do/`), never trusting display names. Every claimable item pairs bidirectionally with a content-hashed `.handoff/` work order ordered by `.manna/handoff-order.yaml`; `claim` fails closed if the pair or content seal is broken.
- **Steward planning and native worker dispatch:** `manna plan` computes fail-closed parallel execution waves from dependency edges, touch-path footprints, and declarative model-tier routing (`staffing.yaml`). `manna dispatch` launches isolated `tmux` workers from ready sealed items, and `manna reap` cleans up completed workers once commits are merged and worktrees are clean.
- **Receipt-gated closure and drift reconciliation:** Commits advancing an item carry a `Manna: mn-xxxxxx` trailer. `manna done` verifies landed commit receipts (or Managed Integration coordinator acceptance on managed items) and atomically unblocks dependents. `manna reconcile` audits the board against git history and live `coord` liveness to surface landed-but-open items, dead-session claims, blocker desync, and orphan handoffs.

## Sensor-driven memory and reference docs (`zpc`, `context`)

`zpc` (`.zpc/`) and `context` (`~/.agent-do/context/`) separate experiential engineering rulings from external documentation:

- **ZPC v2 zero-startup-dump architecture:** Sessions start with zero bytes of bulk memory dumped into context, and turn-end hooks never nag workers to write diary entries. Instead, `zpc` operates on **leased, code-anchored sensor tripwires** (`--when prompt:...|command:...|path:...`). Right before a matching prompt, shell command, or file edit, `zpc` verifies that the tripwire's lease is active and its `code_anchor` still matches disk, then injects only that targeted warning. Architectural verdicts are recorded as `positions` carrying an explicit falsifier (`retract` appends evidence-backed tombstones, and evidence-free flips are refused and routed to a clean-context `zpc counsel` pass). An offline daily curator mines recurring cross-session friction as operator-reviewed proposals.
- **External reference library (`context`):** Fetches, caches, version-checks, and indexes external docs (`llms.txt`, HTML sites, Markdown URLs, GitHub repositories) into a local SQLite FTS5 store with trust-tier ranking and token-budgeted retrieval (`context retrieve` / `context budget`).

## Lifecycle hooks across five runtimes

`install.sh` ships native hook integrations for **five** agent harnesses so tool routing, identity binding, coordination, tripwires, and UI/prose quality gates run automatically without prompt reminders:

- **Claude Code:** **16** hook scripts across **26** event registrations (`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Notification`, `Stop`, `StopFailure`, `SessionEnd`).
- **Codex:** **12** hook wrappers wired into `~/.codex/hooks.json` covering session start, prompt routing, timestamping, coordination doorbells, `PreToolUse` command checks, ZPC sensor triggers, UI touch-ledger tracking, design checks, design Stop gating, prose linting, the prose Stop gate, and pulse telemetry.
- **Cursor:** **10** active hook registrations (`9` installed files in `~/.cursor/hooks/`: `3` self-contained protocol adapters, `cursor_compat.py`, and `5` wrappers for the UI touch ledger, design check, design Stop gate, prose lint, and prose Stop gate).
- **Antigravity CLI (`agy`):** **1** lifecycle hook wrapper (`agent-do-antigravity-hook.py`) registered across **5** events (`SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, `Stop`), binding the signed `agy` process to its root conversation while preserving parent identity across subagent calls.
- **OpenCode 2.x:** **1** TypeScript plugin (`agent-do.ts`) paired with `agent-do-opencode-hook.py` and the shared `lib/hook_runner.py` engine, executing session start, prompt routing, environment sanitization, `PreToolUse`, UI/prose `PostToolUse` ledgers, `Stop` gates, and session retirement across OpenCode 2.0+ sessions.

Session, prompt, and post-tool hooks are non-blocking context injectors; `PreToolUse` guards raw command equivalents and quantity literals; and `Stop` gates (`coord-doorbell`, `design-stop-gate` backed by the per-session `touch_ledger`, and `prose-stop-gate` backed by the per-session prose turn ledger) hold turn completion only when an agent has unacknowledged action drops, unaudited UI edits in a `DESIGN.md` project, or documents from this turn that still carry `deai` findings. The prose gate releases after at most two blocks, and repeats a block only while hits keep falling. Any shell-capable agent can also invoke `agent-do` directly without hooks.

## Local web console (`manna serve`)

`manna serve` runs a loopback-only HTTP + Server-Sent Events console (with `Host` and `Origin` checks against DNS rebinding, persisted on an auto-selected free local port). It renders every registered board on the machine from the same `manna state --json` model CLI clients consume: wave plans, issue inspector and receipts, one-click reconciliation actions, and live `coord` session health and path claims.

<p align="center"><a href="assets/manna-serve-board.png"><img src="assets/manna-serve-board.png" alt="Manna console: work board, wave status, selected work order summary, and verification receipts" width="900"></a></p>

## Install

```bash
git clone https://github.com/ovachiever/agent-do.git
cd agent-do
./install.sh --yes --register-hooks
```

Requirements:
- **GNU Bash 4.4+** (macOS ships Bash 3.2; install modern Bash first with `brew install bash`)
- **Python 3.10+** (`install.sh` automatically provisions `$REPO_DIR/.venv` and records `~/.agent-do/python-path`, avoiding PEP 668 system-Python conflicts on macOS Homebrew and Ubuntu 24.04+)
- **Node.js 18+** (builds `agent-browse` / `agent-unbrowse` and installs Playwright headless Chromium)
- **Rust stable toolchain** (builds the native `manna-core` binary)

Interactive `./install.sh` prompts before building optional runtimes or merging hook registrations into `~/.claude/settings.json`, `~/.codex/hooks.json`, `~/.gemini/config/hooks.json`, and OpenCode's `plugins/agent-do.ts` (and prints the merge snippet for `~/.cursor/hooks.json`). Run `./test.sh` to execute the full validation suite, including contract validation, `--help` drift checks, bounds provenance, Rust unit/integration suites, and Python tool tests.

## Internal model routing (`models`)

`models.yaml` centralizes `agent-do`'s own internal LLM calls across **8** capability roles (`fast`, `steward_intake`, `steward_board`, `vision`, `code`, `deep`, `corpus_audit`, `media`) and **4** providers (`anthropic`, `openai`, `openrouter`, `google`), with ordered fallback chains ending in generally available public models so fresh installations work out of the box with any configured provider key. Slow roles declare a per-request `timeout` (`vision` 150s, `code` 90s); every other role uses the 30s client default unless a caller passes an explicit timeout. Explicit user model selections outside `agent-do` internals are never overridden.

## Documentation

- System architecture and routing flow: [ARCHITECTURE.md](ARCHITECTURE.md)
- Hook installation and runtime contracts: [docs/INTEGRATION.md](docs/INTEGRATION.md)
- Session and launcher identity specification: [docs/LAUNCH-IDENTITY.md](docs/LAUNCH-IDENTITY.md)
- ZPC v2 sensor-tripwire architecture: [docs/ZPC-V2.md](docs/ZPC-V2.md)
- Generated 103-tool catalog and contract safety surface: [docs/TOOLS.md](docs/TOOLS.md)
- Contribution guide and gate checklist: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security policy and secret-handling boundaries: [SECURITY.md](SECURITY.md)

Licensed under the [MIT License](LICENSE).

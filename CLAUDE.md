# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

agent-do is a universal automation CLI for AI agents with 105 specialized tools. Two modes:
- **Structured API** (AI/scripts): `agent-do <tool> <command> [args...]` (instant, no LLM)
- **Natural Language** (humans): `agent-do -n "what you want"` (LLM-routed via Claude)

## Commands

```bash
./test.sh                              # Run all tests
./agent-do --list                      # List available tools
./agent-do suggest "task"              # Recommend a likely tool/command
./agent-do suggest "task" --ai on       # Require Sonnet-backed command selection
./agent-do suggest --project           # Recommend likely tools for this repo
./agent-do find playwright             # Search tools by keyword
./agent-do notify me "Build failed"    # Send a cross-provider notification
./agent-do +live(scope=desktop,app=Messenger,ttl=15m) notify me "Need approval" --via messenger  # Messenger provider requires live approval
./agent-do notify set-group ops me backup
./agent-do notify templates
./agent-do notify apply-template build_failed --recipient me
./agent-do notify history --limit 10
./agent-do notify set-rule build_failed --recipient me --event build --message "Build failed for {service}" --match status=failed --cooldown 30m
./agent-do notify emit build --fact service=api --fact status=failed
./agent-do notify reset-state build_failed
./agent-do notify delete-rule build_failed
./agent-do slack dm --as-user teammate@example.com "Deploy complete"  # Send a Slack DM as the authenticated user
./agent-do slack send --as-bot "#engineering" "Deploy complete"       # Send via bot/app token
./agent-do creds check --tool render   # Check a tool's declared credentials
./agent-do creds required namecheap    # Show which secrets a tool expects
./agent-do auth ensure github          # Reuse saved auth or import browser cookies/storage
./agent-do auth ensure cloudflare --strategy interactive --timeout 300  # Use the visible system browser, then import authenticated state
./agent-do resend status example.com   # Check Resend domain DNS/verification state
./agent-do spec init                   # Initialize repo-local spec storage
./agent-do spec status --change id     # Check one change package
./agent-do manna serve [--open]        # Human board view: prints http://127.0.0.1:<port>/<project>; / indexes every board
./agent-do harness inspect --json      # Inspect tools/hooks/docs/tests/state as one harness
./agent-do harness contracts validate  # Contracts gate: shape errors + full coverage + concurrency-from-contracts
./agent-do harness contracts propose --out .handoff/contracts-inventory-v2.md  # Regenerate lexicon-driven contracts draft
./agent-do harness contracts surface --json  # Safety buckets for orchestrators (read_only/destructive/sensitive/...)
./agent-do harness contracts drift     # Registry promises vs tool --help; fails on phantom verbs
./agent-do harness contracts audit --out .handoff/contracts-audit.md  # Behavioral probe of the read surface (scheduled weekly via launchd)
./agent-do harness quantity lookup anthropic.claude-sonnet-5.max_tokens  # Published ceiling + provenance; never a literal
./agent-do harness quantity keys --prefix anthropic  # Every authority key that can be looked up
./agent-do harness census lines registry.yaml       # How many exist right now; exact or exit 2, never estimated
./agent-do harness census entries tools --glob 'agent-*'
./agent-do harness census rows --via "manna list --json" --path issues
./agent-do harness nudges effectiveness --since 7d  # Review hook follow/ignore/expire telemetry
./agent-do harness evidence build <session-or-run>  # Build drill-down evidence bundle
./agent-do harness manifest new <change-id>         # Start falsifiable harness change manifest
AGENT_OBSIDIAN_VAULT_PATH=/path/to/vault ./agent-do obsidian refresh --full --json  # Build local vault index
./agent-do obsidian embed status --json                                             # Check semantic index freshness
./agent-do obsidian search "query" --mode hybrid --json                             # Hybrid keyword + semantic vault retrieval
./agent-do obsidian context build "query" --json                                    # Build cited agent context
./agent-do obsidian save --content "New idea" --related auto --json                 # Save through vault conventions
./agent-do obsidian tasks next --horizon today --json                               # Ranked Obsidian tasks
./agent-do nudges stats                # Local nudge telemetry summary
./agent-do <tool> --help               # Tool-specific help
./agent-do --status                    # Active sessions and state
./agent-do --health                    # Check tool dependencies
./agent-do bootstrap --recommend       # Detect pending context/zpc/manna setup
./agent-do bootstrap                   # Initialize pending project setup
./agent-do bootstrap --never           # Opt this root out: marker file, no more bootstrap offers (--allow undoes)
./agent-do --offline "intent"          # Offline pattern matching (no API key)
./agent-do --dry-run "intent"          # Show what would execute (uses LLM)
```

### Tool-Specific Build/Test

```bash
# agent-manna (Rust)
cd tools/agent-manna && cargo build --release
cd tools/agent-manna && cargo test

# agent-browse (Node.js)
cd tools/agent-browse && npm install
cd tools/agent-browse && npm test
cd tools/agent-browse && npm run test:protocol

# agent-unbrowse (Node.js)
cd tools/agent-unbrowse && npm install

# agent-context (Bash + Python)
bash tools/agent-context/test/integration.sh
```

## Architecture

### Routing Flow

The main `agent-do` script (bash) decides mode based on first argument:

1. **Structured API**: `agent-do ios screenshot` → `is_tool()` matches → `exec_tool()` dispatches to `tools/agent-ios`
2. **Natural Language** (`-n` flag): 3-tier fallback chain:
   - `lib/cache.py:check_cache()`: project-aware exact route memory (`~/.agent-do/cache/patterns.db`)
   - `lib/cache.py:fuzzy_match()`: Jaccard similarity weighted by project scope and past route success
   - `bin/intent-router`: Claude API call
3. **Offline** (`--offline`): `bin/pattern-matcher` (regex patterns + keyword matching, no LLM)

### Exit Codes (natural language mode)
- `0` = success
- `1` = error
- `2` = needs clarification (orchestrator should ask follow-up, then retry with `--context`)

### Tool Resolution

Tools live in `tools/agent-*`. The dispatcher checks (in order):
1. `tools/agent-<name>/agent-<name>` (directory with nested executable)
2. `tools/agent-<name>` (standalone executable)
3. `agent-<name>` in `$PATH` only when the tool name is registered in `registry.yaml`

Most tools are standalone bash scripts. Some are directory-based with Python or Node.js backends.

### Key Components

```
agent-do                    # Main entry (bash): mode selection + tool dispatch
├── bin/
│   ├── intent-router       # LLM router (Python): cache, fuzzy, model-role API
│   ├── pattern-matcher     # Offline router (Python): regex + keyword matching
│   ├── suggest             # Discovery CLI: task/project to likely tools/commands, optional AI rerank
│   ├── bootstrap           # Project setup recommender/executor (.manna, .handoff, .zpc, context)
│   ├── context7            # External documentation lookup helper
│   ├── gen-index           # Generated discovery index from registry.yaml
│   ├── gen-tools-doc       # Renders docs/TOOLS.md from bundled registry.yaml
│   ├── notify              # Root notification contract over sms/email/slack/messenger/pipe
│   ├── nudges              # Local telemetry summary for hook nudges
│   ├── health              # Tool dependency checker (bash)
│   └── status              # Session status display (bash + inline Python)
├── lib/
│   ├── registry.py         # Tool registry loader + contract validation
│   ├── contracts.py        # Lexicon-driven proposal engine + gate + safety surface
│   ├── contracts_drift.py  # Registry-vs---help command drift detection
│   ├── contracts_audit.py  # Bounded behavioral audit of the read surface
│   ├── bounds.py           # Output-cap provenance detector, drift check, and audit
│   ├── quantities.py       # Published ceiling lookups + exact live census
│   ├── models.py           # Internal capability-aware model role resolution + doctor
│   ├── ai_router.py        # LLM/media router over models.yaml chains + fallbacks
│   ├── touch_ledger.py     # Flock-synchronized per-session edited-file ledger for Stop gates
│   ├── prose_turn_ledger.py # Flock-synchronized per-session prose turn watermark and document ledger
│   ├── git_integration.py  # Managed Integration worktree queue and candidate integrator
│   ├── git_worktrees.py    # Canonical worktree creation, seeding, and binding helpers
│   ├── git_worktree_relocate.py # Safe worktree relocation helpers
│   ├── worktree_bindings.py # Primary-checkout board and ZPC binding resolution
│   ├── hook_identity.py    # Runtime session identity extraction for hooks
│   ├── hook_runner.py      # Shared hook execution engine for Antigravity, OpenCode, and Amp adapters
│   ├── runtimes.json       # Declarative runtime registry across all seven CLI harnesses
│   ├── launch-identity.json # Launcher environment-clearing and identity contract
│   ├── creds-helper.sh     # Cross-platform OS credential store helper
│   ├── bash-runtime.sh     # Bash 3.2-safe bootstrap enforcing GNU Bash 4.4+
│   ├── state.py            # Session state CRUD (~/.agent-do/state.yaml)
│   ├── cache.py            # Project-aware route memory + fuzzy matching
│   ├── telemetry.py        # JSONL telemetry for nudges/suggestions/tool calls
│   ├── snapshot.sh         # Shared JSON snapshot helpers for tools
│   ├── json-output.sh      # Shared --json flag and structured output for tools
│   ├── retry.sh            # Shared HTTP retry/backoff helper
│   ├── live/ + live.sh     # +live(...) visible-desktop runtime gating
│   └── capture/            # Shared capture pipeline (used by browse + unbrowse)
│       ├── capture.js      # CaptureSession: request/response correlation
│       ├── filter.js       # filterEntries: removes static assets, CDN, deduplicates
│       ├── auth.js         # extractAuth: identifies auth patterns in captured traffic
│       └── generator.js    # generateSkill: writes skill package to ~/.agent-do/skills/
├── hooks/
│   ├── claude/             # Canonical Claude Code hooks (17 scripts, 29 registrations)
│   ├── codex/              # Codex hook adapters and registration template (13 hooks)
│   ├── cursor/             # Cursor CLI native protocol adapters (6 files, 7 registrations)
│   ├── droid/              # Factory Droid lifecycle and guardrail adapters (6 files)
│   ├── amp/                # Sourcegraph Amp TypeScript plugin and Python adapter
│   ├── antigravity/        # Antigravity CLI lifecycle adapter (1 hook, 5 events)
│   └── opencode/           # OpenCode 2.x plugin and lifecycle adapter
├── tools/agent-*           # 105 tools (standalone scripts + directory-based tools)
├── models.yaml             # 9 internal model roles across 4 providers + published limits
├── registry.yaml           # Master tool catalog: descriptions, commands, contracts, bounds
└── test.sh                 # Root test runner and contract gates
```

### Registry Loading Order (registry.py)

Registries merge in reverse priority order (higher-priority wins):
1. `~/.agent-do/registry.yaml` (user overrides, highest priority)
2. `./registry.yaml` (bundled)
3. `~/.agent-do/plugins/*.yaml` (plugin extensions)

### Session State

`lib/state.py` manages `~/.agent-do/state.yaml`, tracking active TUI/REPL/iOS/Android/Docker/SSH/Tail sessions. The intent router includes state in LLM context so "my python session" resolves correctly.

### Key Bundled Tools

| Tool | Tech | Notes |
|------|------|-------|
| `agent-browse/` | Node.js (Playwright) | Headless browser, @ref element selection, daemon.js lifecycle. `login <url>` opens headed browser for SSO/MFA, `login done` transfers auth to headless. `session save/load` persists and restores full auth state, and `session import-browser` imports cookies plus Chromium localStorage/sessionStorage and best-effort IndexedDB when available. When `--session` and `AGENT_BROWSER_SESSION` are absent, browse derives a per-agent daemon session from the current agent/thread identity when available so multiple agents do not collide on the implicit daemon. Non-default agent daemons also fork writes away from existing shared saved-session names unless `--shared` is used on save. `capture start/stop` records API traffic, `api` replays captured skills. |
| `agent-design/` | Python + JS | Design specifications (`init`), token-bound artwork (`asset`), and Web/native visual verification (`audit`). |
| `agent-glass/` | Python + JS + Swift | 16 live surfaces: core PDF, Excel, Web, and iOS Simulator/macOS adapters plus auto-discovered `surfaces/` plugins for slides, Word/Pages, Obsidian/Canvas, SVG/raster assets, databases/SQL, Numbers, notebooks, LaTeX/Typst, media, comms drafts, Android/SwiftUI previews, and CAD. The Two-Act progress arena has 13 Reading + 13 Action scenes and 40 sprites. Five verbs (`open`, `inspect`, `ask`, `apply`, `undo`) share persistent marginalia and verified transaction history. Native AX/window capture is shared with Design audit. |
| `agent-deai/` | Python | Offline prose linter with 3-sentence context windows and `--pool` for shared rate allowances across files in each register. Stop pools multi-document turns and requests whole-sentence rewrites. Catalog: 352 rules across 5 packs: `all` with aliases `voice`/`essay`, `briefing`, `default` with alias `technical`, `email`, and `product-answer`, plus `--register auto` per-file routing. Extracts `.md`, `.markdown`, `.txt`, `.rst`, `.html`, `.docx`, `.pptx`, `.odt`, and `.rtf` with the Python standard library and `.pdf` via `pdftotext`, emits page/slide/paragraph anchors and raw-byte SHA-256 digests, masks attributed `deai-quote` blocks, records visible `deai-allow`/`deai-allow-doc` waivers, and computes exact Poisson `cuts_needed`/`repeat_cuts_needed`. Backed across Claude, Codex, Cursor, Droid, Amp, Antigravity, and OpenCode 2.x by `lib/prose_turn_ledger.py`, `agent-do-prose-lint.py`, and `agent-do-prose-stop-gate.py`. |
| `agent-hygiene/` | Python | Deterministic repository hygiene checker and enforcing Git guard (`init`, `lint`, `audit`, `guard`). Checks `leakage` (credentials, local machine user paths, and public-repo org/rig tokens, private LAN IPs, and git author identity), `sprawl` (scratch/backup/editor junk outside `.dev/` and public workflow tracking), `code_slop` (narrated ticket/elision comments, placeholder stubs, unquoted inline Python/Node shell interpolations, and disabled TLS checks), `doc_rot` (broken relative Markdown links, timeless present-tense evergreen prose checks via `changelog-voice-in-evergreen-doc`, deep canonical docs and active Unreleased notes, offline CLI help parity via `cli-help-doc-drift`, structural/declarative inventory sync via `stale-doc-inventory`, cross-doc contradictions, and branch-horizon `stale-coupled-doc` review on outgoing trees; doc checks auto-trigger on structural additions, CLI/manifest edits and deletions/renames), and unpushed commit `history`. Honors visible reasoned `hygiene-allow`/`hygiene-allow-file` waivers, installs chain-safe Git `pre-commit` and `pre-push` guards that enforce `doc_rot`, and enforces session-isolated turn deltas at `Stop` across Claude, Codex, Cursor, Droid, Amp, Antigravity, and OpenCode 2.x via `lib/hygiene_turn_ledger.py` and `agent-do-hygiene-stop-gate.py`. |
| `agent-auth` | Python | Site-level auth orchestrator over encrypted auth bundles, browser import, and secure credentials. Profiles live under `~/.agent-do/auth/`; `ensure` tries saved-session, browser-import, provider-refresh, then site-creds where configured. GitHub/Google profiles have provider-aware login handling, TOTP resolution through `agent-do creds`, recovery-code consumption from backup-code pools in secure storage, cross-site SSO reuse, account-chooser/consent checkpoint handling, mailbox-driven email or SMS continuation via `agent-do email` and `agent-do sms`, explicit passkey/security-key and device-approval action-required states, a `probe` command for classifying the live checkpoint branch plus frontmost macOS dialog state, and `advance` for executing one safe checkpoint step, preferring in-browser alternate methods before out-of-band waits when available. |
| `agent-email` | Bash + Python | Email sending plus structured mailbox querying. `snapshot`, `search`, `latest`, `wait`, `get`, `code`, `link`, and `mailboxes` support mailbox-driven auth workflows with account/mailbox scoping, exact message fetch by id, explicit metadata-only states, Apple Mail Envelope Index discovery, and fixture-backed testing. |
| `agent-sms` | Bash + Python | SMS sending plus message querying. `snapshot`, `latest`, `wait`, `code`, and `link` support phone-driven auth workflows, with macOS Messages.app live queries and fixture-backed testing. |
| `agent-unbrowse/` | Node.js (Playwright) | Standalone API traffic capture → reusable curl-based skills. Launches its own headed browser. 2 files: `daemon.js` + `protocol.js`. Capture pipeline shared via `lib/capture/`. |
| `agent-manna/` | Rust + Python | Structured issue tracking with authenticated session claims, paired `.handoff/` work orders, Steward wave planning, and public-vs-private git tracking mode (`git_tracked: true|false|auto`). Build with `cargo build --release`. |
| `agent-db/` | Bash + Python | Database client (PostgreSQL, MySQL, SQLite). Connection management, queries, schema inspection. |
| `agent-excel/` | Bash + Python | Excel workbook automation via openpyxl. Read/write cells, formulas, sheets, export. |
| `agent-macos/` | Bash + Python | Desktop GUI automation via macOS accessibility APIs. Click, type, UI tree inspection. |
| `agent-appleevents/` | Bash + Python | Scriptable macOS app automation via AppleEvents, AppleScript, and JXA. Dictionary inspection, compile checks, and live-gated execution. |
| `agent-screen/` | Bash + Python | Vision-based screen perception. Multi-display capture, OCR, element detection, mouse/keyboard control. |
| `agent-vision/` | Bash + Python | Visual perception with YOLO object detection, OCR, face detection, motion detection. |
| `agent-render` | Bash + curl | Render.com service management via REST API. Requires `RENDER_API_KEY`. |
| `agent-vercel` | Bash + curl | Vercel project/deployment management via REST API. Requires `VERCEL_ACCESS_TOKEN`. Optional `--team <id>`. |
| `agent-supabase` | Bash + curl | Supabase project management + data access. REST API queries (no password) and SQL via agent-db bridge. Requires `SUPABASE_ACCESS_TOKEN`. |
| `agent-gcp` | Bash + curl | Google Cloud Platform management via REST API + Console automation. Projects, APIs, secrets, service accounts, OAuth credential creation. |
| `agent-cloudflare` | Bash + curl | Cloudflare management: zones, analytics (GraphQL), DNS records, Workers, Pages, R2, firewall events. 23 commands. Requires `CLOUDFLARE_API_TOKEN`. |
| `agent-clerk` | Bash + curl | Clerk authentication platform: users, organizations, sessions, OAuth apps, enterprise SSO (SAML/OIDC), JWT templates, roles/permissions. 55 commands. Requires `CLERK_SECRET_KEY`. |
| `agent-okta` | Bash + curl | Okta tenant management: applications (OIDC/SAML), SSO configuration, users, groups, auth servers, system logs. 34 commands. Requires `OKTA_API_TOKEN` + `OKTA_DOMAIN`. |
| `agent-namecheap` | Bash + curl | Namecheap domain and DNS management. Safe GET→merge→SET writes with suspicious-value rejection, exact provider read-back verification, and optional public DNS checks. Requires `NAMECHEAP_API_USER` + `NAMECHEAP_API_KEY`. |
| `agent-resend` | Python | Resend domain management and DNS verification. Exact DKIM/SPF record retrieval, verification triggering, and public DNS comparison without UI truncation. Requires `RESEND_API_KEY`. |
| `agent-hardware` | Bash | Unified hardware family surface over serial, bluetooth, USB, printers, and MIDI. `snapshot` gives one combined view, and `hardware <serial|bluetooth|usb|printer|midi> ...` delegates through a stable family tool without breaking the legacy leaf commands. |
| `agent-meetings` | Bash | Unified enterprise meeting surface over Zoom, Google Meet, and Microsoft Teams. `snapshot` reports provider readiness and active meeting state, `join` auto-detects meeting URLs and codes, generic controls like `mute` and `share` route to the active provider, and provider passthroughs stay available under one family tool. |
| `agent-slack` | Python | Slack messaging over user tokens, bot tokens, and incoming webhooks. `dm --as-user` resolves people by name, email, user ID, or existing DM ID, opens one-to-one conversations, and posts as the authenticated Slack user. `send --as-bot` preserves channel/app delivery, while `resolve-user`, `channels`, `snapshot`, `upload`, and `webhook` keep the Slack surface scriptable. |
| `agent-brief` | Python | Estate briefing engine. Joins gh inbox rows ↔ manna items (`Manna:` trailers, title mn-ids) ↔ live coord sessions ↔ last commits ↔ claim state into ranked threads whose reasons ride with the score. `holy` emits the versioned full-shape JSON contract for composite workspace panels (honest degradations, never absent fields); `now`/`ask` speak through the model adapter when a credential is configured (receipts-only grounding, citations verified) and fall back to deterministic human prose, annotated. `pin`/`snooze`/`observe` feed the behavior journal; until-changed snoozes self-clear. Every source degrades to an annotation carrying its full reason; the GitHub sweep budget self-calibrates from its last measured duration. |
| `agent-gh` | Python | GitHub issues, pull requests, review, and merge work-state. Uses GitHub CLI transport and caches accessible repo inventory under `~/.agent-do/gh/`. `issue create/list/assign/unassign/label/close/comment` provides issue operations with read-back; `pr create --declare` preserves branch commits' provenance and supports a local `--dry-run`. Existing PR inspection/review commands remain separate from local `agent-git` and workflow-level `agent-ci`. See [docs/GITHUB.md](docs/GITHUB.md) for targeting, declarations, and publishing boundaries. |
| `agent-coord` | Python | Project-local state-and-interrupt broker for parallel agents (v2). Identity is a session UUID anchored to pid + process start time (a recycled tmux pane never inherits a dead session; thread-env identities keep their v1 form). Liveness is proven only by a verified anchor: the runtime process the ancestry walk finds (`claude`, `codex`, `agy`, `AGENT_DO_COORD_ANCHOR_NAMES`) or an explicit `AGENT_DO_COORD_PID` pin, with its start time. A coord call from an orphaned process (a hook that backgrounds and disowns it) falls back to a session leader gone in milliseconds; that anchor is recorded unverified, never replaces a verified one on the same record, and reads by lease, never dead; the owning session's next foreground call repairs it (mn-dd9be1). Presence is liveness-verified: `peers` renders active/idle/dead/stopped/stale with last_seen age (JSON rows carry the stored Manna binding, `manna.session`/`manna.proof`, so board readers match claims by exact facts), plus `--active-only`/`--writers` filters and `stop`/`bye` lifecycle verbs for Stop hooks. A coord call made as a session registers that session first (renews its lease; from a verified process the record does not carry, resumes a retired record), so `peers --observe` is the read for a program that is nobody's presence, Manna's lifecycle rulings included: no caller is identified, nothing is registered, renewed, revived or pruned, and no store is created (mn-1d4f4b). Roles (`role set builder\|auditor\|researcher\|overseer`) declare exclusive-writer territories: overlapping writers get a contention interrupt on both sides, auditors on a writer's paths emit a courtesy notice. Structured focus carries goal/phase/note/blocking_on/last_ship (v1 `focus set <goal> --path` still valid), and a writer entering `phase=building` beside another active building writer gets a warn-only worktree nudge even when their source paths are disjoint. `drop add`/`drops --for-me` hand file pointers between agents (board, not mailbox; each drop has a stable id and a kind: an info drop is a notice that `drop ack <id>` quiets for one reader, an `--action` drop is an obligation that stays listed after ack until `drop resolve <id> --reason` settles it for everyone; nothing is deleted), `guard install` drops a warn-only pre-commit hook over live claims/territories, and `history` reads the events journal. Assignment addressing (mn-ed4353): `drop add <path> --for-item <mn-id>` addresses the worker on an item without copying a session id; the recipient is the live coord record whose bound Manna proof (`touch` asks `manna identity`) equals the board's `claim_token_hash`, exactly, else the drop stays visibly pending (resolved on the worker's next touch) or `ambiguous`; a replacement claimant or revised work order marks it STALE, never forwards it; an unknown direct `--for` is refused while roles and `any` broadcast; every drop carries its delivery stage (recorded, recipient resolved, bell queued, acknowledged, completed; a write or bell is never an ack) and the owner keeps an awaiting notice until the exact recipient acks; `--allows/--excludes/--authorized-by` record an approval's scope and confer nothing; `worker <mn-id>` shows the exact session, assignment versus declared focus, liveness evidence and obligations. v1 records are read as-is and upgraded lazily on write. |
| `agent-obsidian` | Bash + Python | Obsidian vault surface with obsidian-cli fallback plus local SQLite FTS5, semantic chunk index, and JSON Canvas 1.0 (`canvas` creation, auto-layout, vault indexing, HTML/SVG export). With `AGENT_OBSIDIAN_VAULT_PATH` or `--vault /path/to/vault`, supports `refresh`, `embed status|refresh`, keyword/semantic/hybrid `search`, `context build`, `chat`, structured `read/query/relate/summarize`, conventions-backed `save/save-group`, unified tasks, graph/audit, templates, journaled move/delete, and `+live` eval/dev/plugin escape hatches. |
| `bin/notify` + `lib/notify.py` | Python | Root notification contract over `sms`, `email`, `slack`, `messenger`, and `pipe`. Supports recipient aliases and groups under `~/.agent-do/notify/recipients.json`, event rules under `~/.agent-do/notify/rules.json`, cooldown state under `~/.agent-do/notify/state.json`, append-only delivery history in `~/.agent-do/notify/history.jsonl`, built-in templates for common rule types, provider preference order, fallback routing, cooldown-aware `emit`, `history`, `reset-state`, `delete-rule`, dry-run planning, and live-gated Messenger delivery without adding another public registry tool. |
| `agent-context/` | Bash + Python | **Knowledge library.** Fetches external reference docs (URLs, HTML sites, llms.txt, GitHub repos, local skills). SQLite FTS5 index with BM25 + trust-tier and version-currency ranking. Token-budgeted retrieval (knapsack). Annotations, feedback-influenced scoring, bounded HTML crawl, version checks, and local HTML dashboard. Storage: `~/.agent-do/context/` (global, per-user). |
| `agent-zpc/` | Bash + Python | **Experience journal (ZPC v2).** Zero-startup-dump architecture (`docs/ZPC-V2.md`): `SessionStart` injects zero bytes of bulk memory and turn-end `Stop` write-nudges are retired. Instead, leased and code-anchored sensor tripwires (`--when prompt\|command\|path`) fire mid-session right before matching actions via `inject --trigger prompt\|command\|path <value>` (`hooks/claude/agent-do-zpc-trigger.py`, registered on UserPromptSubmit and PreToolUse). `position` holds a verdict with its falsifier and refuses (exit 2) any flip that names no evidence; `counsel` spawns a clean-context review on a receipts-only brief. Explicit `inject` calls (and counsel's auto-brief) fit themselves to a budget resolved at call time from the quantity authority (`min(max_tokens)`, one delivery's worth, held in bytes because no token is shorter than one byte), cut whole records in value order, and state the magnitude of everything they drop; `--max-tokens` hands the budget to the caller. Daily offline curation (`corpus_audit` role) mines recurring friction as operator-reviewed proposals. Storage: `.zpc/` (per-project) and `~/.agent-do/zpc/` (machine-wide). |
| `agent-pdf2md` | Bash | PDF-to-Markdown converter. Auto-detects tabular vs prose PDFs. Uses `pdftotext -layout` for tables, `markitdown` for prose. |
| `agent-tail` | Bash | Wraps dev commands, captures output to log files for AI agents. Multi-service, timestamped sessions, `latest` symlink. |
| `agent-sessions` | Bash + Python | AI coding session history search. FTS5 full-text search across transcripts and summaries. |

Other tools are standalone bash scripts.

**Managed Integration (`agent-do git integration`)** lands board work without branch shepherding once a repository opts in (`integration enable`, policy in the common git dir's config, never a branch): the claimant runs `integration workspace add <mn-id>` (one worktree + `integration/<mn-id>-a<N>` branch per attempt, bound by claim proof), commits with the `Manna:` trailer, and `integration submit`s; one integrator per repository (`integration run`) builds and checks the candidate in its own detached tree and advances the target only against the unchanged tested base, posting conflicts and failed checks as `--for-item` action drops; `integration status` names the next action. The integrator lands only what its checks validated: the candidate tree is verified unchanged after the checks, the policy digest and the assignment are re-read immediately before the ref update, recovery re-verifies both before re-landing (a ref that already moved only gets its record finished), and checks run without the integrator's identity or credentials. A submission authorizes under the exact claim it was made from (proof and `claimed_at`) and the work order it answered: a release and reclaim by the same worker, or a reseal, blocks it (`claim_changed`, `work_order_revised`) before the checks, before the ref update and in recovery, and missing binding evidence fails closed. Board commands still run at the canonical checkout. Full design: docs/MANAGED-INTEGRATION.md. Not enabled until the repository owner explicitly authorizes a repository.

Concurrent build lanes default to separate worktrees. Path ownership prevents
two writers from editing the same source, but it cannot isolate a compiler from
another lane's dirty files or shared build artifacts. A lone builder can use the
primary checkout; when another active writer is already building there, `coord`
warns the joining writer to create a worktree. Manna remains checkout-local, so
claim, done, and block operations stay on the primary board. New checkouts from
`agent-do git worktree add <branch>` default to the canonical project's
`.dev/worktrees/<branch-with-slashes-as-dashes>`, including calls from linked
checkouts and subdirectories. Managed Integration shares that policy: workers
use `integration-<mn-id>-a<N>` and new candidates use `integration-candidate`.
Existing records and explicit external paths remain authoritative; no directory
is moved. Storage uses local Git excludes, and seeds and ZPC bindings come from
the canonical checkout.

### Framework Libraries

| Library | Purpose |
|---------|---------|
| `lib/snapshot.sh` | JSON snapshot helpers: `snapshot_begin`, `snapshot_field`, `snapshot_end` |
| `lib/json-output.sh` | `--json` flag support: `json_success`, `json_error`, `json_result`, `json_list` |
| `lib/retry.sh` | Shared error recovery: `api_request()` with per-error-class retry (429→backoff, 401→refresh, 5xx→backoff), `with_retry()` for generic commands, `stall_detect()` for streaming. Persistent mode for CI/CD. |
| `lib/capture/` | Shared capture pipeline: `CaptureSession` (request/response correlation), `filterEntries` (noise removal), `extractAuth` (auth detection), `generateSkill` (skill package writer). Used by both `agent-browse` and `agent-unbrowse`. |
| `bin/health` | Per-tool dependency checking with status levels (OK, WARN, CONF, MISS) |

### Tool Concurrency Classification

Every tool in `registry.yaml` declares a `concurrency` field:

| Value | Meaning | Parallelism |
|-------|---------|-------------|
| `read` | All commands are read-only queries | Safe to run in parallel with any tool |
| `write` | Has state-mutating commands | Must run serially |
| `mixed` | Some commands read, some write | Orchestrator checks per-command |

16 read-only tools (ocr, vision, metrics, dns, etc.) can run concurrently. 17 write tools (render, vercel, namecheap, manna, etc.) must run serially. 70 mixed tools require per-command classification (screen, resend, and harness moved read → mixed once contracts review showed they carry write verbs). When spawning parallel agents, assign read-only tools freely; gate write tools behind sequential execution. Per-command read/write truth lives in `contracts:` blocks: snapshot/verify verbs are reads; connect/interact/save verbs are writes (verbs flagged `own_state` write only their own cache and stay parallel-safe). Orchestrators: `agent-do harness contracts surface --json` returns the full machine-readable safety surface (read_only/write/destructive/sensitive/long_running/passthrough/own_state verb lists).

### Universal Tool Pattern

All tools follow: **Connect → Snapshot → Interact → Verify → Save**

## Manna Board Conventions

The board (`.manna/`) is the single backlog; `.handoff/` is the single work-order root (git-tracked on private repositories via `git_tracked: true`, or local-only and gitignored on public repositories via `git_tracked: false`, auto-detected by `agent-do bootstrap` and `manna init --git-tracked auto`). The grammar is universal (track | item | dream); full doctrine and machinery: ARCHITECTURE.md's Manna Subsystem section. Schema: `type: track|item|dream` (default `item`), `track: <mn-id>` edge on items, `source: <citation>` for provenance, `prompt: <repo-relative .handoff path>` pairing an item with its generated work order. Set fields through the manna CLI (`--type/--track/--source/--prompt`); never hand-edit `.manna/issues.jsonl`, create a parallel prompt root, or repoint a strict item.

- **Dream gate:** dreams stay visible in `list` and `context`, every row marked `[DREAM: not claimable, needs conversion]`, and `claim` refuses one (exit 2, nothing written) until the board operator converts it with `agent-do manna update <id> --type item`; the refusal is the gate, not hiding.
- **Trailer rule:** any commit advancing an item carries a `Manna: mn-xxxxxx` trailer (same mechanic as `Co-Authored-By`).
- **Dependency release:** `manna done` removes the completed ID from every dependent's `blocked_by` in the same atomic board write. The last blocker clearing makes an unclaimed dependent `open` (a claimed dependent resumes `in_progress`); remaining blockers keep it `blocked`, and completed rows stay `done`. The success payload lists newly unblocked IDs in `released`. `reconcile --fix` remains the backstop for deleted blockers and stale boards from older binaries or manual edits.
- **Closing rule:** the claim-holder closes when the work order's verification steps pass and the trailer commit exists. `in_progress` means a live session is working, never a waiting room for human acceptance. A check only the board operator can perform (a manual UI pass, a hardware check, a field test) is filed as its own item (`field check: ...`, assigned to the operator) and the build item closes on its synthetic receipts. Nothing reopens: a failed field check is new work, a new item citing the closed id.
- **Single-truth rule:** memories and handoff docs point at mn- IDs; they never carry their own checklists.
- **Pairing gate:** `manna create` generates the item handoff and reverse pointer; `.manna/handoff-order.yaml` owns priority, and `manna sync` derives dense numbered names, blocker gates, and the README index. Never rename a handoff manually. `claim` refuses broken, ignored, or mismatched pairs (the item's own pointer is the exact gate). Shadow-workflow detection is a text heuristic and is advisory everywhere: `claim` and `done` report it under `warnings` and never refuse on it (2026-09-26, mn-4061c8: zpc counsel briefs under ignored `.zpc/.state` were refusing eleven claims on one board). The detector walks what Git would carry (`git ls-files` tracked plus untracked-not-ignored), never follows a symlink, and reports only a handoff-shaped symlink, without an item. Only `handoff seal` authorizes document edits. On `git_tracked: true` private boards, `manna lint` reports durable board files missing from the Git index as `workflow_tracking` with `git-tracked: no`; on `git_tracked: false` public boards, local-only `.manna/` and `.handoff/` files pass cleanly without false `workflow_tracking` errors. `manna reconcile` reports presentation drift and any live claim-bearing Markdown outside `.handoff/` as `workflow_sprawl`.
- **Track dispatch (mn-9b4359, 2026-11-04):** a track is a container and, once it carries a sealed handoff, an assignment: `create --type track` pairs it, `handoff attach <track-id>` supplies an older track's work order idempotently (adopting a document already at the canonical path, never overwriting it). The board operator picks the track (one agent works its items in dependency order through `show <track> --json`'s `children.next`, one individual child claim at a time, re-reading the board before every selection) or the items (ordinary dispatch); a paired track is `ready` in `state` only while an item is claimable and `waiting` otherwise, so the launch pointer never proposes an idle track. Holding a track reserves no item, blocks no independent worker, and confers no authority; `done <track>` refuses (exit 2) while any item is open, submitted-but-unaccepted included, and an empty track never closes; the store applies that gate under the board lock to every transition to done, the `reconcile --fix` cure's write included, so an item that reaches the track after inspection still refuses the close. Host-adapter worker dispatch guards `kind == "item"` separately.
- **Federation boundary:** every canonical board maintains `.manna/federation.yaml`; `manna init`, `manna migrate`, bootstrap repair, and inbox creation converge that public identity automatically. Cross-repo relations remain optional and are never issue fields or remote lifecycle gates. Use `manna federation init` only as an idempotent repair or manual backfill; add typed `counterpart|informed_by|depends_on|supersedes` declarations with `relate`; inspect locally with `relations` or derive `resolved|unavailable|missing|ambiguous` through `relations --resolve`. The serve registry is only a cache. Missing boards remain valid citations, `--check` fails only missing or ambiguous targets, and no relation changes claim, block, done, handoff, landed evidence, lint, or reconcile state. Normal clones and worktrees inherit one ID. Use `federation fork --reason <text>` only for an intentional project identity split; it archives inherited declarations and starts empty.
- **Steward catalog (mn-12737a, 2026-12-02):** `.manna/steward.json` (`steward-catalog/3`) records what each open row is: `work_kind` (`dream|track|build|verify|check|maintenance|serial_driver`), `display_title`, `summary`, `priority`, `circuit`, `footprint` (`paths` + `shared_surfaces`), `readiness` (`ready|needs_spec`), a per-row `content_hash` (title + description + handoff digest), and unified `staffing`; its `board` section holds the whole-board Steward's `circuits`, `missing_blockers`, and `findings`. One pipeline writes it (`tools/agent-manna/serve/steward.py`, using the `steward_intake` and `steward_board` roles) under `.manna/board.lock`, never touching `issues.jsonl`: per-ticket intake runs detached after `create`, `update`, `handoff seal`, and `handoff attach`; `manna sync` refreshes stale tickets, runs the whole-board Steward, waits, and reports under `steward`. Reads never start it. `manna state --json` and `manna plan` consume the catalog (per-row `steward`, top-level `steward`, staffing through `dispatch_resolved`); a row whose hash no longer matches its ticket is `fresh: false` and supplies no staffing. Never hand-edit `steward.json`. Full contract: `tools/agent-manna/SCHEMA.md` ("steward.json").
- **Human window:** `agent-do manna serve` runs one daemon on a stable loopback port (picked free on first run, kept in `$AGENT_DO_HOME/manna/serve/config.json`; override with `--port`/`MANNA_SERVE_PORT`); `/` indexes every registered board with effective counts that link to the section they count, `/<project>` is the cockpit (inbox of asks with verb buttons · board with digests, filters, and a timeline mode · coordination with pulse). It always prints the project URL, so when the user asks to see the board, run it and hand over the link. Agents never read from it; the board's own commands remain the contract. Its only writes are reconcile-by-click: a button POSTs one action and the daemon runs that one manna verb under its own pinned identity; the page never edits a file.
- **Ownership gate:** Claude hooks export `CLAUDE_SESSION_ID`, Cursor CLI binds `CURSOR_SESSION_ID` natively on `sessionStart` (falling back to persisted conversation input), Codex supplies `CODEX_THREAD_ID`, Factory Droid supplies `DROID_SESSION_ID` / `FACTORY_SESSION_ID`, Sourcegraph Amp supplies `AMP_THREAD_ID` / `AMP_CURRENT_THREAD_ID`, and OpenCode 2.x sets `OPENCODE_SESSION_ID` (evaluated in the precedence order declared in `lib/runtimes.json` and `lib/launch-identity.json`, so a nested runtime is itself); manna derives the ownership proof under the machine-local key (`~/.agent-do/manna/session-identity.key`), so a restarted process re-derives the same proof and keeps lifecycle authority over its claims. The Antigravity CLI names its conversation to its hooks, so its hook nominates that `conversationId` for the `agy` process above it (`manna identity --bind-hook antigravity`) and manna resolves it by ancestry: when `agy` is the nearest runtime above a call, the bound conversation is the session (`antigravity-<16>`), nothing inherited through the environment is read, a terminal on stdin is not the operator, and an unbound process fails closed. The bind rests on the kernel, never on the caller: only a process in the `agy` process's own session binds (a hook; a command the agent runs is refused before its input is read), only for a process running the signed Antigravity CLI, and only for the conversation whose presence lock that process holds. One `agy` process holds one verified root conversation, the first its hooks name: subsequent subagent hooks naming child conversations return `subagent` and preserve the root binding without conflicting the parent process (mn-77b683), while commands require a valid `ANTIGRAVITY_CONVERSATION_ID` matching that root (a command naming another conversation is refused), a runtime started beneath `agy`, another `agy` included, is refused (`nested`), and a conversation still bound to another running `agy` process is not taken a second time. `identity --json` states how it resolved the caller under `manna-identity/1`; beneath `agy` coord acts only on an answer under that contract, so an older manna binary costs an Antigravity session its identity and never hands it its launcher's, coord takes a conversation's label only from its own hook or a caller reading the user's own agent-do home, or from a caller whose Manna proof is already on that session's record (a label resolved under a home the command made up is refused), and a caller holding an explicit pin beneath `agy` is named in coord by its proof: a session it names must already carry that proof, and naming none it is the session coord minted for it (mn-9c9959, mn-77b683; launch contract and limits in docs/LAUNCH-IDENTITY.md). Scripted lanes may still pin `MANNA_SESSION_ID` plus secret `MANNA_SESSION_TOKEN` (explicit pins win). The board stores only the proof digest; a public owner label alone has no lifecycle authority. **Operator identity:** when no runtime pinned anything, stdin is a terminal and manna can see that no agent runtime is above the shell (a process table it cannot read names nobody), manna derives `operator-<login>` under the same machine key; that is the board operator's own shell, and the operator holds root lifecycle authority (`done` closes any live item over any claim). Agent hosts run on pipes and never reach it; `MANNA_OPERATOR=0` opts a terminal out. **Done closes on receipts:** a commit carrying `Manna: <id>` that touched a path outside `.manna/` and `.handoff/` authorizes `done` from any status and over any claimant (`authority: evidence`, the commits listed); a filing-chore trailer on board files alone proves nothing. Without evidence, the operator's word closes; without either, the claim-holder's proof and `in_progress` are required as before. Paperwork drift never holds a close: it rides along as `warnings`. `manna reconcile --fix` closes nothing: `landed_open` is advisory in every path, the explicit `--fix` and the serve `apply` button included (mn-880173), because a trailer identifies the work a commit advanced and does not approve completion. Its only repairs are releasing a claim coord has positively verified gone (every record bound to the claim, by proof or by label and never by respelling the label, dead or stopped; mn-4e7229) and clearing resolved blockers; a released claim reopens the row and never marks it done, and stale, unseen, ambiguous, or unreadable presence releases nothing. The SessionEnd hook runs `--fix --only dead_claim,blocker_desync` after `coord stop`; reconcile reads coord by observation (`coord peers --all --json --observe`), so it never renews or revives the session whose environment it runs in, the one the hook just retired included, and an agent-coord without the flag fails the check closed (`skipped`, nothing released; mn-1d4f4b). `claim` and `done` resolve the id before demanding an identity, and a missing id names the registered board that holds it. **Managed items (mn-59f1e4, 2026-10-30):** an item a coordinator put under `manna managed require <id> --check ...` closes on none of the paths above. The worker `submit`s (not acceptance, item stays in_progress); a coordinator holding an operator-issued, proof-bound grant (`manna identity` → `manna coordinator grant`) records each required check with `manna accept --check --target <ref> --evidence`, pinning the integration SHA; `manna assess <id>` is the read-only answer to "what still blocks this and who may close it" and hands `done --assessment <digest>` the guard against a stale look. Every acceptance names the exact submission and attempt the coordinator reviewed (`accept --submission --attempt`) and is refused under the lock when either moved; a resubmission needs a fresh verdict. `assess` hands out `assess:v2` tokens only for closable verdicts and `blocked:v2` otherwise, and `done --assessment` refuses a blocked token and recomputes a closable one's conditions under the lock. Each mutation is a recoverable transaction (intent first, then state, then audit); a failed write leaves the item refusing to move until `manna managed recover <id>` finishes it (recovery authorizes under the board lock against the grants and intents as they are then, replaying exactly the transactions it authorized; a grant revoked while recovery waited refuses with nothing written); a grant or revocation that did not fully land holds every managed item and every grant change until the operator runs `manna managed recover board`; a close whose row landed but whose audit did not exits nonzero with the durable row and the transaction named. Trailer commits never close a managed item, `reconcile --fix` never touches one, every mutation re-derives authority under the board lock, and `managed release` advances the attempt only on a coord-verified stop or death or a validated `--isolated-checkout` (a stale lease or unknown liveness refuses). `manna managed doctor --probe` says whether all of this is verified live on the machine; without `--probe` it reports registration only and `live: null`.
- **Typed structure over prefixes:** typed fields (`type`, `track`, `source`, `prompt`) carry board hierarchy directly; title prefixes in older items are display-only.

## Adding Tools

1. Create executable at `tools/agent-<name>` (must support `--help` flag)
2. Add entry to `registry.yaml` with `description`, `capabilities`, `commands`, `examples`
   - add `routing` metadata for discovery keywords, raw CLI equivalents, readiness hints, and project signals when the tool should participate in `suggest`, UserPromptSubmit AI catalog routing, or PreToolUse hard nudges
3. **Declare `contracts:` (mandatory).** Map each command verb to its beats (`connect`/`snapshot`/`interact`/`verify`/`save`) plus `attributes:` flags where they apply (`destructive`, `long_running`, `polymorphic`, `composite`, `sensitive`, `passthrough`, `own_state`). Draft it with `agent-do harness contracts propose --tool <name>`; the gate (`tests/test_contracts_gate.py`, run by `./test.sh` and CI) fails any registry tool without a contracts block. All 105 tools declare contracts; contract warnings must stay at zero.
4. `--list` auto-discovers tools via filesystem scan of `tools/agent-*`

### Quantity authority

Numbers come from an authority, never from a literal. `models.yaml` holds looked-up ceilings (`models:` records refreshed by `models doctor`; hand-maintained `limits:` entries each carrying `source` + `verified` in data, because `--fix` strips comments); `lib/quantities.py` resolves them by stable dotted key (`<namespace>.<subject>.<quantity>`); `harness quantity` and `harness census` are the read surface. A census never estimates: exact, or exit 2 with the reason and no total. An unknown key exits 1 naming the key, never a default and never zero. Full contract, output shapes, and refusal rules: ARCHITECTURE.md's Quantity Authority section.

### Contracts layer

- The five-beat mental model (Connect → Snapshot → Interact → Verify → Save) is machine-readable: tools declare `contracts:` blocks in `registry.yaml`; verbs that resist a single beat carry `attributes:` instead of inventing new beats.
- `lib/contracts-lexicon.yaml` is the canonical verb→beat/attribute mapping (with per-tool `overrides:`); `agent-do harness contracts propose` regenerates draft declarations from it; the inventory is a build product, never hand-edited.
- `agent-do harness contracts validate` is the gate: registry shape errors + full-coverage enforcement (the grandfather baseline emptied 2026-06-11 and was deleted; every tool declares) + bound provenance.
- Multi-word contract verbs ("embed status") match commands by first token (`lib/registry.py:_contract_command_exists`).

### Bounds layer (`lib/bounds.py`)

The second property the contracts machine holds: a command that caps its output declares where the cap came from, beside its `contracts:` block.

- **Declaration.** `bounds:` maps a verb (or `*` for caps in shared library code) to `{source: registry|derived|measured|none, ref, why}`. `registry` means the literal IS a published ceiling and must equal it; `derived` means an expression over authority keys, and the factor in the expression is the explanation; `measured` means counted at call time, so no literal may ship; `none` means no ceiling governs it (an explicit exemption from the capacity checks only, still held to carrying its totals).
- **Detection is evidence-based.** A command is bounding because a numeric literal sits in a bounding position in its implementation, at a file and line the gate prints. Never because a description sounded like it returns a lot of rows.
- **Gate reach = authority reach.** `contracts validate` demands a receipt only for units the authority can answer in (`bounds.mark_gate_eligible`), computed each run. Bounds in units it cannot answer are inventoried on every run, never suppressed; there is no grandfather list. When the authority learns a unit, those sites gate the same day with no code change.
- **Drift** (`agent-do harness bounds drift`) checks every declared bound against the value it cites, and fails a bound that resolves below the authority's own **delivery floor**: `min(max_tokens / max_input_tokens)` over every model record, recomputed each run and never stored. A bound below it is smaller than any delivery ceiling any provider in the authority published. Same command checks router coverage: every model a `roles.*.chain` can select must have an authority record (mn-b7cb18).
- **Audit** (`agent-do harness bounds audit`) probes declared read verbs and grades whether output carries its total, and whether a truncation marker carries magnitude (`[truncated: 30 of 197 shown]`, never a bare cut).
- **Outward scan** (`agent-do harness bounds scan <path>`) runs the same detector over any project and reports bare bounding literals near LLM/DB/HTTP calls with the published ceiling, or names the authority record that is owed. Report-only; it never rewrites a file.

## Dependencies

- **Python 3.10+**: `anthropic>=0.97.0`, `openai>=2.0.0`, `pyyaml>=6.0`, `browser-cookie3>=0.20.1`, `ccl_chromium_reader` (git-pinned)
- **agent-browse**: Node.js with `@anthropic-ai/sdk`, `playwright-core`, `ws`, `zod`
- **agent-unbrowse**: Node.js with `playwright-core`, `zod`
- **agent-manna**: Rust with clap, serde, serde_yaml, chrono, sha2, fs2
- **System**: tmux (for agent-tui), Xcode CLI Tools (for agent-ios)

## Environment

- `AGENT_DO_HOME`: Config/state directory (default: `~/.agent-do`)
- `AGENT_DO_PYTHON`: Explicit Python 3.10+ interpreter honored across `agent-do`, `test.sh`, hooks, and Python-backed tools; `install.sh` provisions `.venv` when needed and records the selected runtime at `$AGENT_DO_HOME/python-path`
- `ANTHROPIC_API_KEY`: Optional provider API key for natural-language mode and AI-backed suggest/UserPromptSubmit routing (any configured provider in `models.yaml` works)
- `AGENT_DO_SUGGEST_AI`: `auto|on|off` for AI-backed suggest command selection
- `AGENT_DO_HOOK_AI`: `auto|on|off` for AI-backed UserPromptSubmit full-catalog routing
- `AGENT_DO_AI_MODEL`: Model override for AI-backed routing (the `fast` role); defaults come from the `models.yaml` role chains
- `AGENT_DO_AI_EFFORT`: Defaults to `max`
- `AGENT_DO_AUTO_DESTRUCTIVE`: Set to `1` to let natural-language routing execute destructive/sensitive verbs without asking; default asks via exit 2 clarification
- `AGENT_DO_AI_MAX_TOKENS`: Defaults to `64000`, the API-required output ceiling
- `MANNA_SESSION_ID`: Override session ID for agent-manna
- `MANNA_SESSION_TOKEN`: Secret session bearer token for explicit agent-manna ownership pins (32+ characters; scripted lanes set it with `MANNA_SESSION_ID`)
- `RENDER_API_KEY`: API key for agent-render (Render.com), or store with `agent-do creds store RENDER_API_KEY --stdin`
- `VERCEL_ACCESS_TOKEN`: API token for agent-vercel (Vercel), or store with `agent-do creds store VERCEL_ACCESS_TOKEN --stdin`
- `SUPABASE_ACCESS_TOKEN`: API token for agent-supabase (Supabase), or store with `agent-do creds store SUPABASE_ACCESS_TOKEN --stdin`
- `GCP_SERVICE_ACCOUNT`: Path to service account JSON key for agent-gcp
- `GCP_ACCESS_TOKEN`: Bearer token for agent-gcp (alternative to service account)
- `GCP_PROJECT`: Default GCP project ID for agent-gcp
- `CLOUDFLARE_API_TOKEN`: API token for agent-cloudflare (recommended, scoped)
- `CLOUDFLARE_ACCOUNT_ID`: Account ID for agent-cloudflare (Workers, Pages, R2)
- `CLERK_SECRET_KEY`: Secret key for agent-clerk (Clerk, sk_test_... or sk_live_...)
- `OKTA_API_TOKEN`: SSWS API token for agent-okta (Okta)
- `OKTA_DOMAIN`: Okta domain for agent-okta (e.g., example.okta.com)
- `NAMECHEAP_API_USER`: API username for agent-namecheap
- `NAMECHEAP_API_KEY`: API key for agent-namecheap
- `NAMECHEAP_CLIENT_IP`: Whitelisted IP for agent-namecheap (auto-detected if not set)
- `RESEND_API_KEY`: API key for agent-resend (Resend), or store with `agent-do creds store RESEND_API_KEY --stdin`

Prefer `agent-do creds` for secret material when possible. The dispatcher, intent router, and health checker resolve declared tool secrets from the secure store automatically.

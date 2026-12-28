<div align="center">
  <img src="assets/agent-do-logo.png" alt="agent-do" width="340">
  <h3>The execution, coordination, and quality runtime for AI coding fleets.</h3>
  <p>
    <a href="#quickstart">Quickstart</a>
    ·
    <a href="#five-core-subsystems">Five Subsystems</a>
    ·
    <a href="#2-design-and-interactive-glass-agent-do-design--agent-do-glass">Glass: Ask &amp; Edit</a>
    ·
    <a href="#all-105-bundled-tools-by-domain">105 Tools</a>
    ·
    <a href="#native-hooks-across-seven-agent-runtimes">7 Runtimes</a>
  </p>
  <p>
    <kbd><strong>Companion App:</strong> <a href="#companion-macos-workspace-holy-ghostty"><strong>Holy Ghostty</strong></a> &nbsp;·&nbsp; Steer 50+ AI coding sessions from one native macOS window</kbd>
  </p>
</div>

`agent-do` is a standard library built for coding agents, turning individual AI coding sessions into a deterministic engineering system with almost nothing for a human to learn or manage. You keep working inside **Claude Code**, **Codex**, **Antigravity CLI**, **Cursor CLI**, **Factory Droid**, **Sourcegraph Amp**, or **OpenCode 2.x** as usual; native hooks and plugins route your agents to the right tool automatically so every session handles browsers, databases, cloud APIs, and parallel work orders the exact same way every time. One install gives every agent **105 production tools** (`981` commands), OS-keychain secret injection, kernel-verified file coordination, and closed-loop frontend design, anti-slop prose, and repository hygiene gates.

---

## Quickstart

```bash
# macOS & Linux via Homebrew (installs full agent-do; use --cask holy-ghostty for the macOS app + agent-do together)
brew install ovachiever/tap/agent-do
"$(brew --prefix agent-do)/libexec/install.sh" --lazy-browsers --register-hooks

# Or 1-line prebuilt release installer (macOS & Linux, SHA-256 verified, no Rust compiler required)
curl -fsSL https://raw.githubusercontent.com/ovachiever/agent-do/main/bootstrap.sh | bash

# Or install from a local Git checkout
git clone https://github.com/ovachiever/agent-do.git
cd agent-do
./install.sh --yes --register-hooks
```

Once installed, every agent (and human) on the machine uses one uniform command contract:

```bash
# Browser automation, API capture, databases, GitHub, and cloud infrastructure
agent-do browse open https://localhost:3000 && agent-do browse snapshot -i
agent-do psql snapshot --profile staging --json
agent-do gh inbox --json
agent-do cloudflare dns list example.com

# Multi-agent work orders, parallel wave planning, and file-collision prevention
agent-do manna plan
agent-do manna dispatch --ready
agent-do coord peers --active-only
agent-do manna serve --open

# Ask & Edit across 16 surfaces: documents, data, media, drafts, CAD and apps
agent-do glass binder.pdf
agent-do glass model.xlsx
agent-do glass deck.pptx
agent-do glass analysis.ipynb
agent-do glass warehouse.sqlite
agent-do glass interview.mp4
agent-do glass bracket.scad
agent-do glass --ios --metro
agent-do glass --app MyApp
agent-do glass http://localhost:3000 --watch --harness auto --model opus --effort high

# Frontend design specification and 3-viewport UI audit
agent-do design init --explore 3
agent-do design audit http://localhost:3000 --json

# Offline anti-slop prose linter (PDF/Office/Markdown, whole-manuscript --pool) & repo hygiene
agent-do deai lint quarterly-briefing.pdf --register auto
agent-do deai lint chapters/*.md --register essay --pool
agent-do hygiene audit --public

# Tool discovery (deterministic or natural-language)
agent-do suggest "check DKIM and SPF records for our mail domain"
agent-do find playwright
```

---

## Why My Teams Run `agent-do`

| What breaks with raw coding agents | What `agent-do` replaces it with |
| :--- | :--- |
| **Brittle one-off scripts:** Every session reinvents `curl` calls, throwaway Playwright scripts, and custom database connectors. | **105 verified tools (`agent-do <tool> <command>`):** Structured `--json` outputs, addressable `@e1` DOM snapshots, provider read-back verification, and CI-enforced `--help` drift checks. |
| **Leaked credentials:** API keys end up in `.env` files, shell history, command arguments, or model transcripts. | **OS-keychain injection (`creds`):** Secrets stay in macOS Keychain, Linux Secret Service (`0600` local fallback), or Windows Credential Manager and enter only the target tool's child process. |
| **Parallel agent collisions:** Two terminals pick up the same task, overwrite the same files, or stall behind a worker that crashed an hour ago. | **Authenticated work board + kernel-verified presence (`manna` + `coord`):** Cryptographic claims, live PID + start-time checks, path-contention interrupts, and isolated `tmux` worktree dispatch. |
| **Recognizable AI UI templates:** Prompt-to-CSS produces generic cards, weak contrast, broken mobile line wraps, and blind CSS guessing. | **Closed-loop frontend engine (`design`):** Root `DESIGN.md` OKLCH/WCAG tokens, 50 material archetypes, and a 63-rule DOM + spatial vision gate. |
| **Detached document and UI edits:** Copying screenshots, formulas, and page text into chat loses the live target and its change history. | **Ask & Edit companion (`glass`):** A smoked-glass blade across 16 document, data, media, draft, CAD and app surfaces. Target a region, cell, or element; ask questions, apply supported verified edits, and selectively Undo. |
| **AI filler in docs & repo mess:** Agents ship em-dash chains and buzzwords in docs/PDFs, or leave behind scratch files, broken doc links, and hardcoded local paths. | **Turn-end prose & repository hygiene gates (`deai` + `hygiene`):** `370` human-calibrated prose rules (with `--pool` manuscript pooling and 3-sentence rewrite context) across `.md`/`.pdf`/`.docx`/`.pptx`, plus local leak, scratch-sprawl, code-safety, deep doc/CLI parity, and branch-horizon Git guards. |
| **Context bloat from memory dumps:** Injecting thousands of tokens of old lessons at session start wastes context and gets ignored mid-turn. | **Zero-dump sensor tripwires (`zpc`):** Zero bytes injected at startup; leased, code-anchored warnings fire right before a matching command, file path, or prompt. |

---

## Five Core Subsystems

### 1. Multi-Agent Work Board & Live Coordination (`manna` + `coord`)

Running five or ten agents against one repository requires separating *what work exists* (`manna`) from *who is touching which files right now* (`coord`).

- **Structured work board (`manna`):** Stored in `.manna/` with paired `.handoff/` work orders. Every entry is a **track** (multi-item program), an **item** (claimable work order), or a **dream** (parked idea that `manna claim` refuses with exit code `2` until the operator promotes it).
- **Steward handoff review:** Dedicated high-effort intake and board roles review work against committed source. Intake strictly excludes the original author's model lab, retains direct caller evidence and records `codebase_hash` drift. Unclaimed handoff upgrades archive and reseal through the board transaction; enabled dispatch waits for current intake before launch. See [Manna](tools/agent-manna/README.md#steward-handoff-review).
- **Automatic private vs. public repo mode:** On private repositories (`git_tracked: true`), `.manna/` and `.handoff/` travel with git history. On public repositories (`git_tracked: false`, auto-detected by `agent-do bootstrap` and `manna init --git-tracked auto`), both directories stay local on disk and gitignored so internal ticket history never leaks into public commits.
- **Cryptographic session ownership & native dispatch:** Claims bind to an HMAC proof of the host runtime's verified session identity rather than a spoofable display name. `manna plan` computes parallel execution waves from dependency edges and file footprints; `manna dispatch` launches isolated `tmux` workers (recording Lead-to-worker spawn parentage so worker questions route straight back to the spawning Lead); `manna done` verifies landed `Manna: mn-xxxxxx` commit receipts and unblocks dependents atomically; and `manna reap` cleans up finished worktrees.
- **Kernel-verified live coordination (`coord`):** Stored in common-Git `.git/coord` across linked worktrees. `coord` verifies session liveness against the OS kernel (`kill -0` plus exact process start time, defeating recycled PIDs and reused `tmux` panes). Agents declare roles (`builder`, `auditor`, `researcher`, `overseer`) and owned paths; overlapping builders receive immediate contention interrupts, and review artifacts or approvals move via durable file-pointer drops (`drp-*`) with host wakeup support (`coord-wake/1`).
- **Bounded worker continuation:** `coord work continue <item> [--note <text>]` resumes the claimed worker. Codex capacity failures (`server_overloaded`) receive at most two automatic retries, after 15s and 45s; a third consecutive failure escalates to the Lead. Causal dispatch ownership takes precedence over a generic Lead appointment when routing questions and completion reports. Dispatch inherits the caller's `$TMUX` socket unless an explicit socket overrides it.
- **Loopback web cockpit (`manna serve`):** Local HTTP + Server-Sent Events console rendering every board on the machine, live wave progress, reconciliation actions, and real-time `coord` session health.

---

### 2. Design and Interactive Glass (`agent-do design` + `agent-do glass`)

`agent-do glass` puts one **Ask & Edit** companion blade across 16 live document, data, media, comms-draft, CAD and app surfaces. Ask a non-mutating question about the selection or request a supported edit that passes the target's verification gate. `agent-do design` supplies the frontend specification, assets, and audit through `init`, `asset`, and `audit`.

<table>
  <tr>
    <th width="50%">1. Flat standalone PDF + visual redesign ask</th>
    <th width="50%">2. In-place Print-CSS vector PDF redesign + Undo</th>
  </tr>
  <tr>
    <td><a href="assets/agent-do-glass-1-prompt.jpg"><img src="assets/agent-do-glass-1-prompt.jpg" alt="Standalone two-column 08 - Snickers Salad.pdf beside Glass while Gemini 4 Neon processes a full visual redesign request in the pixel-art progress arena" width="100%"></a></td>
    <td><a href="assets/agent-do-glass-2-redesign.jpg"><img src="assets/agent-do-glass-2-redesign.jpg" alt="08 - Snickers Salad.pdf redesigned on disk into an orchard-green editorial hero banner, warm parchment canvas, pantry checkboxes, and numbered step cards with an inline Undo receipt" width="100%"></a></td>
  </tr>
  <tr>
    <th colspan="2">3. Chained edit on the redesigned PDF (8 -&gt; 16 apples) + stacked Undo</th>
  </tr>
  <tr>
    <td colspan="2"><a href="assets/agent-do-glass-3-chained.jpg"><img src="assets/agent-do-glass-3-chained.jpg" alt="Chained recipe-doubling edit applied directly on top of the redesigned Snickers Salad PDF, updating 8 to 16 apples and Step 02 prose measurements with two independent Undo receipts in History (3)" width="100%"></a></td>
  </tr>
</table>

`08 - Snickers Salad.pdf` starts as a flat, standalone two-column print PDF with no external Markdown, HTML, or LaTeX source file. Glass uses two editing gears on the same file. Text or numeric requests such as `"double this entire recipe"` rewrite reading-order layout blocks in place, preserving original fonts, colored markers, inline bold spans, and hanging indents. A full layout and palette request, `"give this recipe a complete visual redesign; new layout, new colors, etc."`, compiles semantic HTML5 and `@page` Print CSS into a selectable vector PDF with page-count auto-fitting. Glass stores the editable HTML/CSS twin inside `~/.agent-do/glass/vault/`, adding no sidecar files to the user's folder. Follow-up edits use that twin to keep the new design while changing `8 -> 16` apples and Step `02` to *"using 4 cups milk instead of 8"*. Each edit has its own one-click **Undo** receipt; unwinding the sequence restores the original PDF bytes. Click any panel to inspect its full 2000px image.

```bash
# 1. Deal 3 orthogonal material archetypes across /proto-1..3, or compile locked DESIGN.md tokens
agent-do design init --explore 3 --mode operate --brief "Calm plant operations console"
agent-do design init --lock 2

# 2. Generate token-bound layered SVGs, RGBA parallax depth plates, or credited CC0/CC-BY photos
agent-do design asset svg "isometric cold-storage dock" --pure-vector
agent-do design asset layers "morning warehouse loading bay" --plates 4
agent-do design asset photo "industrial steel architecture"

# 3. Open the live browser HUD: talk to the whole page (Cmd+K), click elements, scrub tokens, or reorder siblings
agent-do glass http://localhost:3000 --watch

# 4. Run <100ms static checks (--fast) or 375/768/1440 rendered DOM physics + spatial vision audit
agent-do design audit http://localhost:3000 --json
```

- **`design init`:** Compiles and lints CSS Color 4 OKLCH palettes, WCAG contrast ratios, fluid typography, and DTCG `{token.path}` references into `.design/tokens.css` and Tailwind v4 `@theme` blocks. During exploration (`--explore 3`), it inspects monorepo manifests and route topology to deal orthogonal directions from 50 human material archetypes paired with 21 layout macrostructures; `--lock` promotes the winner and prunes unselected prototype routes cleanly.
- **`design asset`:** Produces editable `<svg>` vector groups bound to `var(--color-*)` and `var(--font-*)` tokens, pixel-registered RGBA foreground/midground/background depth plates (verifying `>= 99.9%` opaque Layer-0 background inpainting for zero-JS CSS scroll/pointer parallax), and `>= 1600px` Wikimedia Commons CC0/CC-BY photography with generated attribution components.
- **Native PDFKit binder (`agent-do glass binder.pdf`):** Target the whole PDF, highlight text, or Option-drag a rectangular region to ask or edit. Source-backed binders (`.glass-sources.json` or `--source`) reflow Markdown/HTML through Print CSS under the 370-rule `deai` prose delta gate; untouched pages splice losslessly with PDF splice compaction. Standalone orphan PDFs support two gears: in-place multi-run block surgery (`replace_rect_text`) and vault-backed Print-CSS visual redesign (`redesign_pages`). Block surgery preserves fonts, colored markers, inline bold spans, hanging indents, and custom vector graphics; `auto`, `single_line`, or `wrap` fitting shifts following blocks in the same column when text height changes. Visual redesign uses page-budget auto-fit, preserves embedded images for reuse, and stores an editable HTML/CSS twin in the vault with zero folder clutter. Follow-up edits iterate on that source, and snapshot **Undo** restores the exact prior PDF bytes. Reloads retain the page and scroll position.
- **Native Microsoft Excel companion (`agent-do glass model.xlsx`):** On macOS, `AGENT_DO_GLASS_EXCEL_BACKEND=auto` opens or reuses the workbook in **Microsoft Excel.app** through LaunchServices. Indexed AppleEvents resolve the workbook, read live cell selections, navigate formula citations, and flush unsaved edits. The magnetic native blade tracks active-space window geometry and keeps plain-English answers separate from an expandable **Formula Mechanics** drawer labeled **How it works**. If Excel is absent, or the backend is `web`, Glass serves a loopback workbook studio. The enterprise formula dependency graph and delta integrity gate admit safe edits with untouched, unchanged legacy sheet errors while refusing introduced `#REF!`, `#VALUE!`, and `#NAME?` errors; cycles always block admission.
- **Shadow-DOM Web HUD (`agent-do glass http://localhost:3000 --watch`):** Source maps connect element selections to source; `Cmd+K` opens whole-page chat. Scrub live design tokens or apply multi-file CSS/TSX patches with source verification and live reload.
- **iOS Simulator / macOS Accessibility HUD (`agent-do glass --ios --metro`, `agent-do glass --app MyApp`):** AX-tree selection connects the live app to its sources. CSS/TSX/Swift edits use the application's existing Fast Refresh, Metro, or Swift Inject setup for reload verification.

**16 live Glass surfaces, five verbs.** The four core surfaces above and 12 v3 plugins use `open`, `inspect`, `ask`, `apply`, and `undo`. The plugins share `GlassSurfaceAdapter` in `tools/agent-glass/surfaces/`, with domain-specific selections, citations and verification:

| v3 surface | Targets and behavior |
| :--- | :--- |
| Slide decks | `.pptx` / `.key`, PowerPoint/Keynote companions and a loopback slide studio. |
| Word processors | `.docx` / `.pages`, native companions and Word Tracked Changes (`<w:ins>` / `<w:del>`). |
| Knowledge and spatial canvases | Obsidian vault `.md` notes, JSON Canvas 1.0 `.canvas` files, an Obsidian companion and `[[WikiLink]]` citation pills. |
| Visual assets | `.svg` vector surgery/redesign and `.png` / `.jpg` / `.webp` region editing. |
| Databases and tabular files | SQLite, DuckDB, Parquet, SQL files and `sqlite://` / `duckdb://` / `postgres://` / `data://` targets. Verified SQLite, SQL-file and transactional PostgreSQL edits support Undo; DuckDB, Parquet, `:memory:` and `data://` stay read-only. |
| Apple Numbers | `.numbers` multi-table canvas companion with `[Sheet::Table!Range]` citations; writes require Numbers.app and a single-file package. |
| Computational notebooks | `.ipynb` nbformat v4, Python AST variable lineage and verified cell edits. |
| Typesetting split binder | `.tex` / `.ltx` LaTeX and `.typ` Typst, compiled PDF and SyncTeX navigation; LaTeX runs with `-no-shell-escape`. |
| Time-based media | MP4/MOV/M4V/WebM video and MP3/M4A/WAV audio, HTML5 timeline, supplied transcript citations and verified FFmpeg/WAV cuts. |
| Live comms drafts | `comms://mail`, `comms://outlook`, `comms://superhuman`, `comms://slack` and `.eml`; read-only thread Q&A and strictly unsent, `deai`-gated compose drafting. |
| Extended app UI | `android://` Emulator UIAutomator HUD and `xcode-preview://` SwiftUI Preview source bridge. |
| Parametric 3D and CAD | `.scad` / `.stl` / `.obj` / `.glb` / `.gltf` / `.step` / `.stp`, mesh/manifold/volume analysis, isometric viewer and verified OpenSCAD or supported mesh edits. GLB/glTF inspection is read-only. |

Native apps and compilers are required where the adapter uses them for verification. See the [Glass surface matrix](tools/agent-glass/README.md#surface-matrix) for format-specific write limits and ownership.

**Two-Act pixel-art progress arena: 13 Reading + 13 Action scenes, 40 sprite assets.** The arena appears at `3.0s`. While an interactive request is still being routed, Act I shows a surface-weighted Reading & Analysis vignette, excluding the session's four most recent reading scenes. Streamed `step_update` routing moves it into Act II as the operation becomes known. Explicit Ask/Apply modes and requests routed before the entrance can begin in Act II. Live turn telemetry drives contrast-safe text platters, fill/drain gauges and elapsed stage timers:

| Family | Scenes |
| :--- | :--- |
| Act I: Reading & Analysis | Candlelit Scriptorium, The Jeweler's Loupe, The Microfiche Reel, Ticker-Tape Telegraph, Drafting Light-Table, Apothecary's Balance, Observatory Telescope, Botanist's Field Journal, Clockmaker's Escapement, Darkroom Safelight Tray, Cartographer's Map, Phonograph Listening Horn, Archaeology Brush & Tablet |
| Act II: Discovery | The Arcane Archive, The Star Cartographer, The Truth Lantern, The Crystal Still |
| Act II: Craft | The Prism Atelier, The Arcane Architect, The Clockwork Ledger, The Rune Scribe |
| Act II: Boss Encounters | Line-Wrap Hydra, Slop Wyrm, Layout Golem, Formula Lich, Drift Specter |

**Cross-lab model selector and warm OAuth streams.** Switch between Gemini 4 Neon / Carbon (`agy`), Claude Opus / Sonnet (`claude`), GPT-6 Astra / Sol (`codex`), or direct API credentials. `--harness auto|claude|agy|codex|api`, `--model`, and `--effort` select the route. Opening PDF/workbook documents prewarms eligible `agy` workers in a persistent NDJSON/OAuth stream pool for multi-turn use; other harnesses retain their own transports. Provider caching and measured latency determine the speed benefit.

**Deterministic Undo, Original, checkpoints, and export.** Before the first mutation, Glass seals **Original (Before Glass)**. Transactions live in `.dev/glass/` for repository targets or `~/.agent-do/glass/vault/<doc_id>/` for standalone documents. Extended attributes plus a locked SHA-256 index preserve vault identity across file moves and renames. Selective Undo merges source edits, recalculates cell inverses, and rebuilds source-backed PDFs without asking a model to reinterpret edits. Conflicts name the later transactions and leave files untouched. Named checkpoints (`--checkpoint`, `--revert`) and clean standalone exports (`--export PATH --from current|original|cp-ID`) use saved bytes.

```bash
agent-do glass --ios --metro
agent-do glass ask binder.pdf "Do these figures support the conclusion?" --select p14
agent-do glass apply binder.pdf --from-thread THREAD_ID --source report.md
agent-do glass ask model.xlsx "What drives burn?" --select "Burn!F19"
agent-do glass undo model.xlsx --list
agent-do glass open binder.pdf --fresh
agent-do glass open model.xlsx --session forecast
agent-do glass undo model.xlsx --all --clear-threads
```

Glass resumes saved threads and changes by default. All five verbs accept `--session NAME` for separate history. `open --fresh` clears threads while keeping edits; `open --reset` reverts edits and clears threads and undo history (refused with `--passive`). `undo --lock-baseline` keeps the current files and clears undo history. PDF sidebar controls also dismiss individual threads, clear conversations, revert all edits, start over, or lock the current baseline.

- **`design audit`:** Runs sub-100ms AST token and template-cliche checks (`--fast`) on every file save, then runs a 3-pass headless browser audit across `375x812`, `768x1024`, and `1440x900` (`+ 320px` overflow walk) combining unanchored multimodal spatial vision critique with **63** rendered DOM physics, contrast, orphan-wrap, and template-cliche rules. Runtime `Stop` hooks hold turn completion whenever touched UI files lack a clean audit receipt.

---

### 3. Automatic Anti-slop Prose & Repository Hygiene Gates (`agent-do deai` + `agent-do hygiene`)

`agent-do deai` and `agent-do hygiene` keep both outward writing and repository state clean before a turn ends or a commit pushes:

```bash
# Lint exported deliverables or pool statistical rate budgets across a multi-chapter manuscript
agent-do deai lint quarterly-briefing.pdf --register auto
agent-do deai lint chapters/*.md --register essay --pool

# Audit a repository against public release rules and install chain-safe Git pre-commit/pre-push guards
agent-do hygiene audit --public
agent-do hygiene guard install
```

- **Context-aware prose registers & anti-evasion ceilings (`deai`):** `--register auto` routes repository documentation to `default` (keeping technical vocabulary legal), exported memos and slide decks to `briefing`, and long-form writing to `all` (`370` rules across `5` packs). Rate ceilings calibrated against a 96,697-word human reference corpus catch both classic AI cliches and lazy rewrite workarounds (such as padding 3-item lists to 4 items, substituting filler connectors like *"as well as"* or *"alongside"*, or stacking 45+-word comma chains).
- **3-sentence rewrite windows & `--pool` manuscript budgets (`deai`):** Every finding includes an exact location anchor plus a 3-sentence context window instructing the agent to rebuild whole sentences cleanly rather than patching single words in place. Passing `--pool` (enabled automatically at `Stop` whenever a turn touches two or more prose documents) pools word denominators and rate counts across all chapters in a register while reporting exact `file:line` locations.
- **Zero-pip PDF & Office extraction (`deai`):** Reads `.md`, `.txt`, `.rst`, `.html`, `.docx`, `.pptx`, `.odt`, and `.rtf` with the Python standard library and `.pdf` via `pdftotext`, identifying exact pages, slides, or paragraphs. Attributed `deai-quote` blocks are masked, and reasoned `deai-allow` / `deai-allow-doc` waivers remain visible in every output receipt.
- **Deterministic repository hygiene (`hygiene`):** Zero-dependency checks (`init`, `lint`, `audit`, `guard`) across five objective categories: credential/machine-path/public-identity `leakage` (`private` vs. `public` posture aware), scratch and root-clutter `sprawl` (`.dev/` stays open as the local scratch sandbox), unsafe inline shell-to-code interpolation and stub `code_slop`, `doc_rot` covering deep canonical docs, active Unreleased notes, offline CLI help, structural/declarative inventories and cross-doc contradictions, and unpushed commit `history`.
- **Interactive first-principles review (`hygiene lint --review`):** After deterministic checks, substantive interactive source edits can receive architectural review with a rival lab preferred. Inline Stop review has at most 22 seconds; explicit review has 120 seconds. Clean receipts bind source, touched tests and the turn baseline. Manna workers are exempt, and an unavailable or residual receipt does not certify a pass.
- **7-runtime `Stop` gates & enforcing Git guards:** Session-isolated prose and hygiene ledgers attribute files to each session. Hygiene compares source deltas with the turn-start `baseline_head`, retaining findings across mid-turn commits; structural additions, CLI/manifest edits and deletions trigger doc parity. `bootstrap` and `SessionStart` install chain-safe Git guards; `pre-push` checks outgoing trees and branch-horizon coupled-doc review.

---

### 4. Zero-Dump Project Memory & Reference Docs (`zpc` + `context`)

`agent-do` separates project-specific engineering lessons (`zpc`) from external library documentation (`context`):

- **Sensor-driven tripwires (`zpc`):** Sessions start with **0 bytes** of bulk memory injected into the prompt, and agents are never nagged to write end-of-turn diaries. Instead, `zpc` stores leased, code-anchored tripwires (`--when prompt:...|command:...|path:...`) that verify their on-disk `code_anchor` and fire right before an agent runs a matching command or edits a sensitive file. Architectural decisions live as `positions` carrying explicit falsifiers; flipping a position without new evidence is refused and routed to a clean-room `zpc counsel` review.
- **Local FTS5 documentation library (`context`):** Fetches, caches, version-checks, and indexes external `llms.txt` files, documentation sites, Markdown URLs, and GitHub repositories into `~/.agent-do/context/` (SQLite FTS5 with BM25 + trust-tier ranking and token-budgeted `context retrieve`).

---

### 5. Machine-Verified Tool Contracts, Keychain Secrets & `+live` Safety

Every tool in `registry.yaml` declares a machine-checked `contracts:` block mapping each verb to five execution beats (**Connect -> Snapshot -> Interact -> Verify -> Save**) and seven behavioral attributes (`destructive`, `long_running`, `polymorphic`, `composite`, `sensitive`, `passthrough`, `own_state`).

- **Quantified safety surface (`harness contracts surface --json`):** Across `105` tools and `981` declared commands, `554` verbs are read-only (safe for parallel fan-out), `577` perform writes, `63` are marked `destructive` (gated in natural-language mode unless authorized), `32` are `sensitive`, and `11` are `passthrough`.
- **Four continuous CI gates (`./test.sh`):**
  1. `harness contracts validate --strict`: Enforces 100% contract coverage (`105/105`, zero warnings), concurrency alignment (`16` `read`, `17` `write`, `71` `mixed`), and output-cap provenance (`bounds:`).
  2. `harness contracts drift`: Diffs every tool's declared commands against its live `--help` output so undocumented or unimplemented promises fail CI.
  3. `harness contracts audit`: Probes read-only verbs in an isolated sandbox to verify valid `--json` output and zero stray writes.
  4. `harness bounds drift`: Verifies that declared output and token limits match published model/API ceilings in `models.yaml`.
- **Scoped secret injection (`creds`):** Tools receive only the credentials they declare in `registry.yaml`. `OPENAI_API_KEY` carries explicit-read protection across all supported OS stores (macOS, Linux, Windows): routine dispatch, health probes, and routing check metadata without reading the key; only an explicit `agent-do creds get OPENAI_API_KEY --reveal` (or `AGENT_DO_ALLOW_OPENAI_KEY=1`) reveals the secret.
- **Visible-desktop gating (`+live`):** Verbs that move the user's mouse, drive a visible desktop app, or send messages under a personal account fail closed unless invoked with a time-bounded grant such as `agent-do +live(scope=desktop,app=Slack,ttl=10m) ...`.

---

## Companion macOS Workspace: [Holy Ghostty](https://github.com/ovachiever/holy-ghostty)

<table>
  <tr>
    <td colspan="2">
      <strong>FEATURED COMPANION APP</strong> &nbsp;·&nbsp; <a href="https://github.com/ovachiever/holy-ghostty"><strong>Holy Ghostty</strong></a> &nbsp;·&nbsp; Native macOS Terminal OS for AI Coding Fleets
    </td>
  </tr>
  <tr>
    <td width="136" valign="top">
      <a href="https://github.com/ovachiever/holy-ghostty">
        <img src="assets/holy-ghostty-logo.jpg" alt="Holy Ghostty" width="112">
      </a>
    </td>
    <td valign="top">
      <p>Once you run twenty to sixty AI sessions across repositories and machines, the bottleneck stops being model speed and becomes human attention. <strong><a href="https://github.com/ovachiever/holy-ghostty">Holy Ghostty</a></strong> is a native macOS terminal workspace built on <a href="https://github.com/ghostty-org/ghostty">Ghostty</a> and wired directly into <code>agent-do</code> so you can steer an entire fleet from one window:</p>
      <ol>
        <li><strong>Zero tab explosion, even with cross-lab worker swarms:</strong> Run Claude Code, Codex, Antigravity, Cursor CLI, Factory Droid, Sourcegraph Amp, OpenCode, or plain shells across local and SSH hosts in one sidebar. When a Lead dispatches workers (even across other labs and repos), they group automatically inside a collapsible drawer (<code>&gt; 2</code>, <code>&gt; 7</code>) under that Lead.</li>
        <li><strong>Instant clarity on what needs you next:</strong> Live lifecycle rings separate agents that are mid-turn from sessions with unread completions, sleeping background lanes (<code>z</code>), and threads blocked on your input, paired with a right-hand <code>YOUR MOVE</code> GitHub PR dock (<code>Command-I</code>) so you never hunt across windows for your next action.</li>
        <li><strong>Clickable <code>mn-xxxxxx</code> IDs &amp; one-click <code>Claim &amp; build</code> in the terminal:</strong> <code>Command-click</code> any Manna ticket ID in terminal output to jump straight into its board card (<code>Command-B</code>), view its AI summary and <code>coord</code> activity, and launch a worker pre-wired to its sealed handoff.</li>
        <li><strong>Multi-Mac conversation memory, Reboot Restore, and live quota bars:</strong> Search thousands of indexed sessions and subagent trees across eight coding tools and every connected Mac (<code>Command-L</code>, press <code>r</code> to resume), recover your entire session roster after a reboot (<code>Restore</code>), and watch live Claude / Codex / Gemini usage headroom plus shared-worktree warnings along the bottom strip.</li>
      </ol>
      <p><strong><a href="https://github.com/ovachiever/holy-ghostty">Explore Holy Ghostty on GitHub &rarr;</a></strong></p>
    </td>
  </tr>
</table>

---

## All 105 Bundled Tools by Domain

Full auto-generated command and safety reference: **[docs/TOOLS.md](docs/TOOLS.md)**.

| Domain | Tools |
| :--- | :--- |
| **Multi-Agent Core & Governance** (`12`) | `manna`, `coord`, `zpc`, `context`, `brief`, `harness`, `models`, `spec`, `swarm`, `agent`, `sessions`, `learn` |
| **Browser, Web & API Capture** (`4`) | `browse` (headless/headed Playwright + `@ref` snapshots + SSO login), `unbrowse` (traffic-to-skill capture), `api`, `auth` (encrypted SSO/TOTP/passkey/mailbox auth orchestrator) |
| **Design, Glass, Prose & Repository Quality** (`5`) | `design` (`init`, `asset`, `audit`), `glass` (`open`, `inspect`, `ask`, `apply`, `undo`), `deai` (370-rule prose/PDF/Office linter), `hygiene` (source leaks, scratch files, code checks, deep doc/CLI parity, branch-horizon Git guards), `figma` |
| **Git, GitHub, Reviews & CI** (`5`) | `git` (secret-scanned commits, worktrees, Managed Integration), `gh` (inbox, PRs, threads, checks, merge), `ci` (failure triage), `coderabbit`, `linear` |
| **Cloud, Hosting, DNS & Observability** (`12`) | `cloudflare`, `vercel`, `render`, `supabase`, `gcp`, `cloud`, `docker`, `k8s`, `vm`, `namecheap`, `dns`, `ssh` |
| **Monitoring, Logs & Incident Response** (`5`) | `sentry`, `betterstack`, `cronitor`, `logs`, `metrics` |
| **Identity & Enterprise Access** (`2`) | `clerk` (55 commands), `okta` (34 commands) |
| **Databases, Analytics & Notebooks** (`8`) | `psql`, `db` (PostgreSQL, MySQL, SQLite, MSSQL), `excel`, `sheets`, `jupyter`, `colab`, `repl`, `eval` |
| **Desktop, Mobile, TUI & Visual Perception** (`11`) | `macos`, `appleevents`, `ios`, `android`, `screen`, `vision`, `ocr`, `tui`, `ide`, `clipboard`, `tail` |
| **Messaging, Meetings, Email & Knowledge** (`16`) | `slack`, `discord`, `teams`, `email`, `resend`, `sms`, `meetings`, `zoom`, `meet`, `calendar`, `obsidian` (FTS5 + embeddings + JSON Canvas 1.0), `notion`, `substack`, `vector`, `memory`, `prompt` |
| **Media, Documents, Hardware & Security** (`25`) | `pdf`, `pdf2md`, `latex`, `image`, `video`, `audio`, `voice`, `transcribe`, `handbrake`, `3d`, `cad`, `hardware`, `serial`, `bluetooth`, `usb`, `printer`, `midi`, `homekit`, `lab`, `network`, `wireshark`, `burp`, `ghidra`, `debug`, `creds` |

---

## Native Hooks Across Seven Agent Runtimes

`./install.sh --register-hooks` wires `agent-do` into all seven supported coding runtimes so board context, tool routing, sensor tripwires, and quality `Stop` gates fire automatically without prompt reminders:

| Runtime | Installed Hook Surface | Lifecycle Coverage |
| :--- | :--- | :--- |
| **Claude Code** | `17` hook scripts across `29` registrations in `~/.claude/settings.json` | `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Notification`, `Stop`, `StopFailure`, `SessionEnd` |
| **Codex** | `13` hook wrappers in `~/.codex/hooks/` + `~/.codex/hooks.json` | `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse` (quality ledgers), `Stop` (doorbell + quality gates + pulse) |
| **Antigravity CLI (`agy`)** | `1` kernel-bound adapter (`~/.gemini/config/hooks.json`) | `SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, `Stop` (preserves root conversation identity across subagents) |
| **Cursor CLI (`cursor-agent`)** | `6` native adapters across `7` registrations (`~/.cursor/hooks/` + `~/.cursor/hooks.json`) | `sessionStart`, `beforeSubmitPrompt`, `beforeShellExecution`, `beforeMCPExecution`, `afterFileEdit`, `afterShellExecution`, `stop` |
| **Factory Droid (`droid`)** | `6` native adapters (`~/.agent-do/hooks/droid/` + `~/.factory/settings.json`) | `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`, `SessionEnd` |
| **Sourcegraph Amp (`amp`)** | TypeScript `@ampcode/plugin` (`~/.config/amp/plugins/agent-do.ts`) + `agent-do-amp-hook.py` | `session.start`, `agent.start`, `tool.call`, `tool.result`, `agent.end` (doorbell + design/prose/hygiene `Stop` gates) |
| **OpenCode 2.x** | TypeScript plugin (`plugins/agent-do.ts`) + `agent-do-opencode-hook.py` | Session/coord binding, shell env sanitization, `chat.message`, `PreToolUse`, quality tool ledgers, `Stop` gates, retirement |

All three turn-end quality gates (`design`, `deai`, and `hygiene`) use locked, session-attributed ledgers. Hygiene source checks compare owned files with the turn-start `baseline_head`, including after a mid-turn commit, and structural changes trigger deep doc/CLI parity. Deterministic hygiene allows two continuations with progress; its optional architectural review allows one. Residual receipts preserve unresolved findings when a bounded gate releases. `bootstrap` and `SessionStart` install idempotent Git guards that preserve existing hooks.

Any shell-capable agent or CI runner can also call `agent-do` directly with zero hooks installed.

---

## Internal Model Routing (`models.yaml`)

`agent-do` centralizes its own internal model calls (natural-language intent routing, `suggest` reranking, Manna Steward planning, ZPC offline curation, Nano Banana media generation, spatial vision audits, and live `glass` source patching) in [models.yaml](models.yaml):

- **9 capability roles across 4 providers** (`anthropic`, `openai`, `openrouter`, `google`): `fast`, `steward_intake`, `steward_board`, `vision` (`150s` timeout), `code` (`90s` timeout), `page_edit` (`150s` timeout), `deep`, `corpus_audit`, and `media` (`300s` timeout).
- **Provider fallbacks:** Role chains include public models and require credentials for an eligible candidate. Strict Steward intake excludes the author lab even when it is the only configured provider. Both Steward roles use high effort and 180-second requests. Complete payloads are sized by `estimate_tokens` and admitted against the selected model's declared input limit; output ceilings come from the same records.
- **Health & drift checks:** `agent-do models list`, `agent-do models resolve <role>`, and `agent-do models doctor` inspect live provider catalogs without retiring preview endpoints when probed with standard keys. User model choices in external coding clients are never overridden.

---

## Installation & Verification

### Requirements

- **GNU Bash 4.4+** (macOS ships Bash 3.2; run `brew install bash` first)
- **Python 3.10+** (`install.sh` automatically creates `$REPO_DIR/.venv` and records `~/.agent-do/python-path`, avoiding PEP 668 system-Python conflicts on macOS Homebrew and Ubuntu 24.04+)
- **Node.js 18+** (builds `agent-browse` and `agent-unbrowse` and installs Playwright headless Chromium)
- **Rust stable toolchain** (builds native `manna-core`)

### Installer Flags

```bash
./install.sh                           # Interactive install; auto-detects installed agent runtimes
./install.sh --yes --register-hooks    # Non-interactive full build + hook registration
./install.sh --print-only              # Build and install wrappers without editing hook config files
./install.sh --codex / --no-codex      # Force or skip Codex hooks
./install.sh --cursor / --no-cursor    # Force or skip Cursor CLI hooks (or --cursor-only)
./install.sh --droid / --no-droid      # Force or skip Factory Droid hooks (or --droid-only)
./install.sh --amp / --no-amp          # Force or skip the Sourcegraph Amp plugin (or --amp-only)
./install.sh --antigravity-only        # Install/register only the Antigravity CLI hook
./install.sh --opencode-only           # Install/register only the OpenCode 2.x plugin and adapter
./install.sh --uninstall               # Cleanly remove symlink, wrappers, plugins, and owned hook entries
```

### Running the Test Suite

```bash
./test.sh                                      # Full gate: smoke, contracts, drift, bounds, Rust, and Python suites
cd tools/agent-browse && npm test              # Browser daemon & CDP protocol tests (Vitest)
cd tools/agent-manna && cargo test             # Manna Rust unit tests (404 tests)
bash tools/agent-manna/test/integration.sh     # Manna + Coord end-to-end integration suite (784 assertions)
bash tools/agent-context/test/integration.sh   # Context FTS5 integration tests
```

---

## Documentation

- **[ARCHITECTURE.md](ARCHITECTURE.md)**: Dispatcher routing flow, contract/bounds enforcement math, Manna state machine, and runtime adapters
- **[docs/TOOLS.md](docs/TOOLS.md)**: Auto-generated catalog of all 105 tools, command verbs, and safety classifications
- **[docs/INTEGRATION.md](docs/INTEGRATION.md)**: Hook wiring, coordination doorbell protocol, and turn-end `Stop` gates across all seven runtimes
- **[docs/LAUNCH-IDENTITY.md](docs/LAUNCH-IDENTITY.md)**: Host-anchored session identity and launcher environment-clearing contract
- **[docs/ZPC-V2.md](docs/ZPC-V2.md)**: Sensor-tripwire memory design and offline curation workflow
- **[CONTRIBUTING.md](CONTRIBUTING.md)**: Taxonomy gate, contract/bounds checklist, and parallel lane conventions
- **[SECURITY.md](SECURITY.md)**: Vulnerability disclosure policy and credential isolation boundaries
- **[CHANGELOG.md](CHANGELOG.md)**: Release history

Licensed under the [MIT License](LICENSE).

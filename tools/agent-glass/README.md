# agent-do glass

The Ask & Edit companion blade covers 16 live surfaces: PDF, Excel, Web, iOS Simulator/macOS, slides, Word/Pages, Obsidian/Canvas, visual assets, databases, Numbers, notebooks, typesetting, media, comms drafts, Android/SwiftUI previews, and CAD. Challenge / Ask creates a discussion without changing the target. Apply as Edit makes a supported change after the domain checks pass. Changes supports selective Undo. The 12 v3 surface plugins share the `GlassSurfaceAdapter` contract in `surfaces/` and the same five CLI verbs as the four core surfaces.

<table>
  <tr>
    <th width="50%">1. Flat standalone PDF + visual redesign ask</th>
    <th width="50%">2. In-place Print-CSS vector PDF redesign + Undo</th>
  </tr>
  <tr>
    <td><a href="../../assets/agent-do-glass-1-prompt.jpg"><img src="../../assets/agent-do-glass-1-prompt.jpg" alt="Standalone two-column 08 - Snickers Salad.pdf beside Glass while Gemini 4 Neon processes a full visual redesign request in the pixel-art progress arena" width="100%"></a></td>
    <td><a href="../../assets/agent-do-glass-2-redesign.jpg"><img src="../../assets/agent-do-glass-2-redesign.jpg" alt="08 - Snickers Salad.pdf redesigned on disk into an orchard-green editorial hero banner, warm parchment canvas, pantry checkboxes, and numbered step cards with an inline Undo receipt" width="100%"></a></td>
  </tr>
  <tr>
    <th colspan="2">3. Chained edit on the redesigned PDF (8 -&gt; 16 apples) + stacked Undo</th>
  </tr>
  <tr>
    <td colspan="2"><a href="../../assets/agent-do-glass-3-chained.jpg"><img src="../../assets/agent-do-glass-3-chained.jpg" alt="Chained recipe-doubling edit applied directly on top of the redesigned Snickers Salad PDF, updating 8 to 16 apples and Step 02 prose measurements with two independent Undo receipts in History (3)" width="100%"></a></td>
  </tr>
</table>

Standalone two-column `08 - Snickers Salad.pdf` starts without a backing source file. A full visual redesign gives it an orchard-green header, parchment canvas, pantry checkboxes, and numbered step cards. The next request, `"double this entire recipe"`, updates `8 -> 16` apples and the prose quantities in Steps `02` and `05` while keeping the new design. History (3) shows separate one-click **Undo** receipts for the redesign and follow-up edit. Click any panel to inspect its full 2000px image.

## Commands

```bash
agent-do glass http://localhost:3000 --watch
agent-do glass --ios --metro
agent-do glass --app MyApp
agent-do glass open binder.pdf --page 14 --source report.md
agent-do glass open model.xlsx --sheet Burn
agent-do glass inspect binder.pdf --select p14 --json
agent-do glass ask binder.pdf "Where do these totals disagree?" --select p14
agent-do glass ask model.xlsx "What drives burn?" --select "Burn!F19"
agent-do glass ask model.xlsx "What would change that conclusion?" --thread THREAD_ID
agent-do glass apply model.xlsx "Set growth to 5 percent" --select "Assumptions!B6"
agent-do glass apply binder.pdf --from-thread THREAD_ID --source report.md
agent-do glass undo model.xlsx --list
agent-do glass undo model.xlsx TRANSACTION_ID
agent-do glass open binder.pdf --fresh
agent-do glass open binder.pdf --reset
agent-do glass open model.xlsx --session forecast
agent-do glass undo model.xlsx --all --clear-threads
agent-do glass undo model.xlsx --lock-baseline
agent-do glass undo model.xlsx --checkpoint "Forecast approved"
agent-do glass undo model.xlsx --revert original
agent-do glass undo model.xlsx --revert cp-12345678
agent-do glass undo model.xlsx --export shared.xlsx --from original
agent-do glass open deck.pptx
agent-do glass ask proposal.docx "Which claims need evidence?"
agent-do glass open ideas.canvas
agent-do glass inspect artwork.svg --json
agent-do glass ask warehouse.sqlite "Which tables reference orders?"
agent-do glass open budget.numbers
agent-do glass ask analysis.ipynb "Which variables feed the final plot?"
agent-do glass open paper.typ
agent-do glass ask interview.mp4 "Summarize the supplied transcript"
agent-do glass open comms://mail
agent-do glass open android://emulator-5554
agent-do glass inspect bracket.scad --json
```

The five verbs are `open`, `inspect`, `ask`, `apply`, and `undo`. A bare target, `--ios`, or `--app` selects `open`. Open, Ask and Apply accept `--harness auto|claude|agy|codex|api`, `--model opus|sonnet|neon|carbon|astra|sol`, and `--effort auto|low|medium|high|xhigh|max`. The default model is Gemini 4 Neon (`neon`), with `auto` routing through the installed `agy` OAuth CLI. Auto prefers the model's installed OAuth CLI; API uses protected credentials. An explicit harness rejects incompatible models; omitting the model selects that harness's flagship. Omitted effort uses adaptive `auto` selection for the request and target. Interactive hosts share these model controls. Native commands accept the question or instruction before `--ios` / `--app`. Select accepts PDF pages and rectangles (`p14:40,80,240,100`), quoted PDF lines (`p14:'Revenue'`), workbook ranges (`'Burn Plan'!B4:F19`), source locations (`src/App.tsx:42`), or DOM/AX selectors. Plugins supply their own selection and citation grammars.

## Surface matrix

The 16 entries below count iOS Simulator/macOS as one core surface and Android/SwiftUI previews as one v3 surface. A supported target does not imply every format supports writes. Adapters refuse operations outside their edit grammar or without the required native application, compiler, or verifier.

| Surface | Targets | Host and verified operations |
| :--- | :--- | :--- |
| PDF documents and binders | `.pdf`, `--source`, `.glass-sources.json` | Native PDFKit; source reflow, vector text edits and Print-CSS redesign with snapshot Undo. |
| Microsoft Excel | `.xlsx` | Native Excel companion or loopback studio; formula lineage and integrity-gated cell edits. |
| Web pages | `http://`, `https://`, `--watch` | Shadow-DOM HUD; source-mapped questions and verified source edits. |
| iOS Simulator / macOS | `--ios`, `--app` | Accessibility HUD; source edits verified through the app's existing reload setup. |
| Slide decks | `.pptx`, `.key` | PowerPoint/Keynote companions and loopback slide studio; shape text, notes and supported layout edits. Keynote directory packages are read-only. |
| Word processors | `.docx`, `.pages` | Word/Pages companions; Word Tracked Changes use native `<w:ins>` / `<w:del>` records. Offline Pages previews and directory bundles are read-only. |
| Knowledge and spatial canvases | `.canvas`, Obsidian vault `.md`, `obsidian://` | JSON Canvas 1.0, Obsidian companion and `[[WikiLink]]` citation pills; verified note and canvas edits. |
| Standalone visual assets | `.svg`, `.png`, `.jpg`, `.jpeg`, `.webp` | SVG vector surgery/redesign and raster region studio. |
| Databases and tabular files | `.sqlite`, `.sqlite3`, `.db`, `.duckdb`, `.parquet`, `.sql`; `sqlite://`, `duckdb://`, `postgres://`, `data://` | Schema and query inspection; inode-preserving SQLite, SQL-file and transactional PostgreSQL mutations with Undo. DuckDB, Parquet, `:memory:` and `data://` queries remain read-only. |
| Apple Numbers | `.numbers` | Numbers.app multi-table canvas companion and `[Sheet::Table!Range]` citations. Writes require Numbers and a single-file package; directory bundles are read-only. |
| Computational notebooks | `.ipynb` | nbformat v4 cell inspection, Python AST variable lineage and verified cell edits. |
| Typesetting split binder | `.tex`, `.ltx`, `.typ` | LaTeX/Typst source and compiled PDF with SyncTeX navigation; LaTeX compilation uses `-no-shell-escape`. |
| Time-based media | `.mp4`, `.mov`, `.m4v`, `.webm`, `.mp3`, `.m4a`, `.wav` | HTML5 audio/video timeline, supplied transcript citations (`[MM:SS]`, `[HH:MM:SS]`) and verified FFmpeg/WAV cuts. |
| Live comms drafts | `comms://mail`, `comms://outlook`, `comms://superhuman`, `comms://slack`, `.eml` | Read-only thread Q&A and strictly unsent compose drafting. Draft prose must pass `deai`; Glass does not send messages. |
| Extended app UI | `android://`, `xcode-preview://` | Android Emulator UIAutomator HUD and SwiftUI Preview source bridge. |
| Parametric 3D and CAD | `.scad`, `.stl`, `.obj`, `.glb`, `.gltf`, `.step`, `.stp` | Mesh, manifold and volume analysis with an isometric viewer; verified OpenSCAD and supported mesh edits. GLB/glTF metadata inspection is read-only. |

Web `--watch` processes interactive events; `--passive` permits questions while blocking edits. Native and PDF windows run until closed. Local files are required for PDF and workbook operations.

`--ios` and `--metro` attach to Xcode 27+ Device Hub or Xcode 26 and earlier Simulator windows. Device Hub inspection uses the device screen and excludes the host sidebar, toolbar and action bar.

Workbook `open` selects its host through `AGENT_DO_GLASS_EXCEL_BACKEND`:

| Backend | Behavior |
| :--- | :--- |
| `auto` (default) | Uses native Microsoft Excel on macOS when available; otherwise serves the loopback workbook studio. |
| `native` | Requires Microsoft Excel.app on macOS and refuses if unavailable. |
| `web` | Serves the loopback studio until interrupted, including on headless hosts. Prints its URL and opens a browser for interactive terminals unless `AGENT_DO_GLASS_NO_BROWSER=1`. |

The native `ExcelDesktopAdapter` opens or reuses the exact workbook through LaunchServices and indexed AppleEvents. Its magnetic smoked-glass companion panel follows the live Excel window's active-space geometry. It reads cell selections, navigates formula citations, and flushes unsaved workbook edits before interacting with the file. Plain-English answers stay in the conversation; an expandable **Formula Mechanics** drawer labeled **How it works** holds formulas and calculation details. Both native and loopback hosts share the workbook adapter and transaction journal.

Interactive PDF/workbook sessions share a warm persistent OAuth stream pool for eligible `agy` workers, keyed by model, effort, and explicit context directories. `agy` receives independent NDJSON requests with an inline JSON schema; every response is parsed and checked for required fields. Workers recycle after 12 turns or more than 48,000 input plus cached tokens. A dead idle worker can restart once before producing a response; timeouts and failed turns close and reap it. PNG evidence is staged only for its turn and removed immediately afterward. Other harnesses use their own transports.

Opening a document asynchronously warms its index and eligible OAuth worker. `AGENT_DO_GLASS_NO_PREWARM=1` disables model prewarming, as do fixture/callable/runner overrides. File stats invalidate cached PDF indexes, discovered sources, and workbook models; mutations and undo/revert clear them. Inline target/source context does not add workspace directories to a CLI's access list. Direct `GlassModelRouter(context_dirs=[...])` callers can still explicitly supply read-only directories. Closing the session releases its workers and staging directories. Prefix-cache use and end-to-end latency depend on the provider and require live measurement.

## Verification and persistence

PDF context includes full text for the selected page, its neighbors, and up to four retrieved cross-reference pages for questions or document-wide requests. Other pages carry metadata and a short preview. Coordinate arrays remain inside the Python index. Screenshots are included for raster/OCR evidence, region selections without quoted text, and visual or layout questions and edits; selectable-text wording and numeric questions skip rendering. Page edits include mapped source files and active stylesheets; whole-document edits include all sources. Backing-source edits pass the prose gate and reflow `.glass-sources.json` binders through Print CSS.

Standalone orphan PDFs support two editing gears. In-place `replace_rect_text` operations decompose pages into reading-order layout blocks (`block_id`), preserve vector content through the lossless PDF writer, and support `fit_mode` (`auto`, `single_line`, `wrap`). Block edits preserve multi-run prefix, body, and inline-bold typography (including colored markers, hanging indents, and line spacing) and apply single-pass column-flow vertical shift to following blocks in the same column when replacement text changes height. Explicit region fitting on OCR artwork backed only by raw Markdown notes uses visual region surgery to preserve custom graphics. Cover-and-redraw text replacement is not security redaction.

For full visual redesign, `redesign_pages` compiles semantic HTML5 and `@page` Print CSS into a selectable vector PDF with `printBackground` and `preferCSSPageSize` enabled. Page-budget auto-fitting reduces content scale when needed and refuses overflow after four fit passes. Embedded images are extracted for reuse in the new layout. Whole-document redesign stores the editable HTML/CSS twin and extracted assets inside `~/.agent-do/glass/vault/`, leaving no sibling files in the document's folder. Follow-up content and style edits iterate on the stored source. Each applied edit records a separate receipt, and snapshot **Undo** restores the exact prior PDF bytes.

Workbook questions include cross-sheet formula context; explicit visual styling questions also include a rendered selection. Workbook edits use semantic cell data without screenshots. An enterprise formula dependency graph evaluates cell mutations, and a delta integrity gate checks both the in-memory result and serialized workbook before publishing. Untouched, unchanged legacy errors remain visible in the full audit without blocking safe edits. Introduced errors such as `#REF!`, `#VALUE!`, and `#NAME?`, errors in mutated cells, and all cycles block admission. Cell-level Undo restores original rich text and formatting. Structural changes use artifact snapshots and refuse conflicting later changes.

Web and native edits use source resolution and exact search/replace matching. Multi-file plans check new CSS classes before publishing. Source changes and journal entries commit together; failed verification leaves targets unchanged. Native live reload requires the application's existing Metro/Fast Refresh or Swift Inject setup.

Marginalia and transaction history share one `.glass.json` sidecar per target under the repository's `.dev/glass/`. Standalone documents use `~/.agent-do/glass/vault/<doc_id>/`, overridden by `AGENT_DO_GLASS_HOME`. A document ID extended attribute preserves history across moves and renames; a locked SHA-256 index recovers identity when a filesystem strips attributes. macOS uses its native extended-attribute API because Python exposes `os.getxattr` only on supported platforms. Atomic edits preserve the ID. Named sessions share the document vault and its `blobs/` directory. Existing hidden sibling sidecars and referenced blobs migrate on the next write; read-only inspection creates no vault or attributes. Repository targets keep `.dev/glass/`, and explicit sidecar directories still take precedence. CLI and HUD sessions read the same records. Undo merges independent text edits, recalculates cell inverses, and rebuilds source-backed PDFs. Overlapping changes return conflict transaction IDs. Undo never asks a model to reinterpret a change.

Reopening without flags resumes the default workspace. All five verbs accept `--session NAME` to isolate threads and undo history for the same target. Named sessions share the actual files: edits in another session can cause undo conflicts.

`open --fresh` clears conversations while keeping file edits and undo history. `open --reset` reverts all active edits, clears conversations, and clears the transaction ledger before opening. Reset is refused with `--passive`. A failed revert leaves conversations and history intact. Linear PDF reset restores saved bytes. After selective source undo, PDF reset rebuilds from the validated backing sources because the prior snapshots no longer describe the document. In that case, reset treats the backing sources as authoritative and does not preserve PDF-only changes made outside Glass.

`undo --all` reverts active transactions in reverse order. Add `--clear-threads` to clear conversations after the revert, or use it alone to clear conversations without undoing an edit. `undo --lock-baseline` keeps current files and clears the visible transaction ledger while retaining Original and all checkpoints; it cannot be combined with a transaction ID or `--all`. It can be combined with `--clear-threads`.

The PDF Threads tab has per-thread dismiss buttons and Clear Threads, which also removes page badges. The Changes tab has Revert All, Revert & Start Over, and Lock Baseline. Revert & Start Over restores edits and clears conversations and history. Passive mode refuses these three Changes actions. Reverts preserve the current page and scroll position.

## Streaming progress arena

The Two-Act scene engine has **13 Reading + 13 Action scenes** backed by **40 sprite assets**. The arena appears at `3.0s`. While an interactive request is still being routed, Act I shows a Reading & Analysis vignette. Selection weights scenes by surface and excludes the session's four most recent reading scenes. As `step_update` events stream the operation's routing, the arena morphs into the corresponding Act II scene without waiting for the final answer. Explicit Ask/Apply modes and requests routed before `3.0s` can enter directly in Act II.

Live turn telemetry drives the shared masthead, contrast-safe text platters, elapsed stage timers and checklists. Reading, Discovery and Craft gauges fill; Boss Encounter gauges drain. Scene choice expresses the current operation, not a separate model call.

| Family | Scenes |
| :--- | :--- |
| Act I: Reading & Analysis | Candlelit Scriptorium, The Jeweler's Loupe, The Microfiche Reel, Ticker-Tape Telegraph, Drafting Light-Table, Apothecary's Balance, Observatory Telescope, Botanist's Field Journal, Clockmaker's Escapement, Darkroom Safelight Tray, Cartographer's Map, Phonograph Listening Horn, Archaeology Brush & Tablet |
| Act II: Discovery | The Arcane Archive, The Star Cartographer, The Truth Lantern, The Crystal Still |
| Act II: Craft | The Prism Atelier, The Arcane Architect, The Clockwork Ledger, The Rune Scribe |
| Act II: Boss Encounters | Line-Wrap Hydra, Slop Wyrm, Layout Golem, Formula Lich, Drift Specter |

`glass_session.py` owns reading selection, process routing and progress metadata; `glass_harness.py` forwards streamed routing updates. `glass_sprites.py` and `assets/sprites/sprites.json` own the scene catalog and assets. Native PDF/app, Web, workbook and plugin-studio renderers consume the shared progress state.

## Versions and the shared blade contract

Before the journal first changes each file, it seals full bytes (or absence) as **Original (Before Glass)**. `undo --checkpoint [LABEL]` saves current bytes of every tracked file. Without a label it uses the latest active edit summary or `Saved state`. `undo --revert original` and `undo --revert cp-ID` restore snapshots without deleting any saved version. New edits can branch from either state. Checkpoints retain transaction state, including partial cell undos, so selective Undo still applies after restoring a version. Restore validates all blobs before publishing and rolls files back on ordinary write failure; publication across several files is not power-loss atomic.

`undo --export PATH [--from current|original|cp-ID]` writes an exact standalone copy for PDF, workbook, or document targets. It refuses the target itself and writes a fresh file without a Glass document-ID attribute. The locked vault index reserves a fresh identity for each export destination, so reopening identical exported bytes starts independent history even if the source is later removed. Files moved across filesystems without attributes still recover their history by hash. Exporting Original from an unedited document copies the current bytes. Web and native-app targets cannot export. Source-backed PDF snapshots include the PDF artifact bytes as well as backing sources, so export does not recompile the PDF.

`GlassSession.interact(prompt, select=None, thread_id=None, anchor=None, passive=False)` uses one structured model response to select an answer or edit and its progress scene. An answer records a thread; an edit passes through the domain verifier before publication. Passive sessions always ask. `new_chat()` clears only conversations and inline edit receipts. It keeps edits, checkpoints, and Original.

`blade_state()` is the shared protocol-v2 payload:

- `chat_items`: chronological thread turns (`kind: thread`, `thread_id`, `turn_index`, one-element `turns`, anchor and status) interleaved with `kind: edit_receipt` records (`tx_id`, `summary`, `anchor_label`, `created_at`, `can_undo`). A thread with several turns appears once per turn to preserve its order around edits.
- `active_edit_count` and `transactions`: all edits with `tx_id`, `summary`, `anchor_label`, `created_at`, and `status` (`active` or `undone`). The count includes active edits only.
- `checkpoints`: chronological metadata (`checkpoint_id`, `number`, `label`, `created_at`). `original` contains `available`, `captured_at`, and `is_current`, verified against disk contents.
- `capabilities`: `can_export` and `passive`. `model_controls`: `model`, `harness`, and `effort`.

`history()` also includes checkpoints and Original. The PDF bridge emits `blade_state` only after a `ready` event declares `protocol: 2` or later. Version 1 still receives only `threads` and `changes`. Version 2 accepts `interact`, `new_chat`, `save_checkpoint`, `revert_to`, and `export_copy` events. File changes send `reload_pdf` with scroll preservation. The individual UI builders own rendering and sending these events.

PDF source edit paths are resolved against the selected source keys and the PDF directory before validation. Unique relative suffixes or basenames are accepted; traversal, ambiguous names, and absolute paths outside the selected context are refused.

Keys are loaded through the protected credential path only when a model call is needed. Help, Inspect and Undo do not hydrate model credentials. `AGENT_DO_GLASS_TEST_MODEL` supplies explicit JSON model fixtures for offline tests.

## Ownership

`glass.py` owns CLI parsing; `glass_session.py` connects domain adapters, threads and transactions. `glass_core.py` owns target/anchor parsing, model routing and the journal; `glass_harness.py` owns OAuth transports and their read-only context directories. `glass_pdf.py` / `pdf_glass.swift` own PDF operations; `glass_excel.py` / `excel_glass_ui.html` own workbook operations and the loopback studio. `glass_desktop_app.py` owns the native document host and `ExcelDesktopAdapter`; `glass_web_app.py` / `inspect-overlay.js` own Web and native editing. `app_glass.swift` is the single native AX/window inspector and HUD source, shared with Design audit through `agent-design/design_native_bridge.py`.

`surfaces/__init__.py` owns `GlassSurfaceAdapter`, plugin discovery and the shared loopback studio; `surfaces/_studio_ui.html` renders its blade. Each plugin owns target matching, context, selections, citation parsing, edit verification and host hooks for its domain:

| Plugin | Surface |
| :--- | :--- |
| `slides.py` | PowerPoint and Keynote |
| `word_docs.py` | Word and Pages |
| `obsidian_canvas.py` | Obsidian notes and JSON Canvas |
| `visual_assets.py` | SVG and raster images |
| `data_sql.py` | Databases and tabular files |
| `numbers.py` | Apple Numbers |
| `notebooks.py` | Jupyter notebooks |
| `typesetting.py` | LaTeX and Typst |
| `media_av.py` | Audio, video and transcripts |
| `live_comms.py` | Threads and unsent drafts |
| `extended_ui.py` | Android and SwiftUI previews |
| `spatial_cad.py` | Parametric models and meshes |

Plugins register through `SURFACE_ADAPTER` or `SURFACE_ADAPTERS`. Discovery rejects conflicting kinds, suffixes, schemes, anchor kinds and edit schemas. Importing a plugin opens no documents and calls no models; runtime hooks perform those operations through `GlassSession`.

[agent-do design](../agent-design/README.md) owns `init`, `asset`, and `audit`: generate the specification and assets, edit through Glass, then audit the result.

## Tests

Run `python3 tools/agent-glass/test/test_glass_e2e.py` for CLI workflows. Model responses are fixtures; Web and PDF checks use headless processes. The native CLI fixture isolates AX/window I/O. Swift typechecking and no-window self-tests do not establish live HUD, focus, click-through, or Simulator acceptance.

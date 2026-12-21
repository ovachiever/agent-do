# agent-do glass

The Ask & Edit companion blade opens an interactive surface over a Web page, iOS Simulator or macOS window, PDF binder, or workbook. Challenge / Ask creates a discussion without changing the target. Apply as Edit makes the requested change after the domain checks pass. Changes supports selective Undo.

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
```

The five verbs are `open`, `inspect`, `ask`, `apply`, and `undo`. A bare target, `--ios`, or `--app` selects `open`. Open, Ask and Apply accept `--harness auto|claude|agy|codex|api`, `--model opus|sonnet|neon|carbon|astra|sol`, and `--effort low|medium|high|xhigh|max`. The default is Gemini Neon (`neon`), high effort, with `auto` routing through the installed `agy` OAuth CLI. Auto prefers the model’s installed OAuth CLI; API uses protected credentials. An explicit harness rejects incompatible models; omitting the model selects that harness’s flagship. Omitted effort uses the model default (Sonnet medium, otherwise high). All four interactive surfaces expose the same controls. Native commands accept the question or instruction before `--ios` / `--app`. Select accepts PDF pages and rectangles (`p14:40,80,240,100`), quoted PDF lines (`p14:'Revenue'`), workbook ranges (`'Burn Plan'!B4:F19`), source locations (`src/App.tsx:42`), or DOM/AX selectors.

Web `--watch` processes interactive events; `--passive` permits questions while blocking edits. Native and PDF windows run until closed. Workbook open prints a loopback URL and serves until interrupted, without opening Excel or a browser. Local files are required for PDF and workbook operations.

Interactive PDF/workbook sessions share a warm persistent OAuth stream pool keyed by model, effort, and explicit context directories. `agy` receives independent NDJSON requests with an inline JSON schema; every response is parsed and checked for required fields. Workers recycle after 12 turns or more than 48,000 input plus cached tokens. A dead idle worker can restart once before producing a response; timeouts and failed turns close and reap it. PNG evidence is staged only for its turn and removed immediately afterward. Existing one-shot transports and injected test runners retain their contracts.

Opening a document asynchronously warms its index and eligible OAuth worker. `AGENT_DO_GLASS_NO_PREWARM=1` disables model prewarming, as do fixture/callable/runner overrides. File stats invalidate cached PDF indexes, discovered sources, and workbook models; mutations and undo/revert clear them. Inline target/source context does not add workspace directories to a CLI's access list. Direct `GlassModelRouter(context_dirs=[...])` callers can still explicitly supply read-only directories. Closing the session releases its workers and staging directories. Prefix-cache use and end-to-end latency depend on the provider and require live measurement.

## Verification and persistence

PDF context includes full text for the selected page, its neighbors, and up to four retrieved cross-reference pages for questions or document-wide requests. Other pages carry metadata and a short preview. Coordinate arrays remain inside the Python index. Screenshots are included for raster/OCR evidence, region selections without quoted text, and visual or layout questions and edits; selectable-text wording and numeric questions skip rendering. Page edits include mapped source files and active stylesheets; whole-document edits include all sources. Backing-source edits pass the prose gate and reflow `.glass-sources.json` binders through Print CSS. Orphan PDF operations preserve vector content through the lossless PDF writer and support `fit_mode` (`auto`, `single_line`, `wrap`). Explicit region fitting on OCR artwork backed only by raw Markdown notes uses visual region surgery to preserve custom graphics. Cover-and-redraw text replacement is not security redaction.

Workbook questions include cross-sheet formula context; explicit visual styling questions also include a rendered selection. Workbook edits use semantic cell data without screenshots. Cell mutations recalculate and verify the serialized workbook before publishing. Cell-level Undo restores original rich text and formatting. Structural changes use artifact snapshots and refuse conflicting later changes.

Web and native edits use source resolution and exact search/replace matching. Multi-file plans check new CSS classes before publishing. Source changes and journal entries commit together; failed verification leaves targets unchanged. Native live reload requires the application's existing Metro/Fast Refresh or Swift Inject setup.

Marginalia and transaction history share one `.glass.json` sidecar per target under the repository's `.dev/glass/`. Standalone documents use `~/.agent-do/glass/vault/<doc_id>/`, overridden by `AGENT_DO_GLASS_HOME`. A document ID extended attribute preserves history across moves and renames; a locked SHA-256 index recovers identity when a filesystem strips attributes. macOS uses its native extended-attribute API because Python exposes `os.getxattr` only on supported platforms. Atomic edits preserve the ID. Named sessions share the document vault and its `blobs/` directory. Existing hidden sibling sidecars and referenced blobs migrate on the next write; read-only inspection creates no vault or attributes. Repository targets keep `.dev/glass/`, and explicit sidecar directories still take precedence. CLI and HUD sessions read the same records. Undo merges independent text edits, recalculates cell inverses, and rebuilds source-backed PDFs. Overlapping changes return conflict transaction IDs. Undo never asks a model to reinterpret a change.

Reopening without flags resumes the default workspace. All five verbs accept `--session NAME` to isolate threads and undo history for the same target. Named sessions share the actual files: edits in another session can cause undo conflicts.

`open --fresh` clears conversations while keeping file edits and undo history. `open --reset` reverts all active edits, clears conversations, and clears the transaction ledger before opening. Reset is refused with `--passive`. A failed revert leaves conversations and history intact. Linear PDF reset restores saved bytes. After selective source undo, PDF reset rebuilds from the validated backing sources because the prior snapshots no longer describe the document. In that case, reset treats the backing sources as authoritative and does not preserve PDF-only changes made outside Glass.

`undo --all` reverts active transactions in reverse order. Add `--clear-threads` to clear conversations after the revert, or use it alone to clear conversations without undoing an edit. `undo --lock-baseline` keeps current files and clears the visible transaction ledger while retaining Original and all checkpoints; it cannot be combined with a transaction ID or `--all`. It can be combined with `--clear-threads`.

The PDF Threads tab has per-thread dismiss buttons and Clear Threads, which also removes page badges. The Changes tab has Revert All, Revert & Start Over, and Lock Baseline. Revert & Start Over restores edits and clears conversations and history. Passive mode refuses these three Changes actions. Reverts preserve the current page and scroll position.

## Versions and the shared blade contract

Before the journal first changes each file, it seals full bytes (or absence) as **Original (Before Glass)**. `undo --checkpoint [LABEL]` saves current bytes of every tracked file. Without a label it uses the latest active edit summary or `Saved state`. `undo --revert original` and `undo --revert cp-ID` restore snapshots without deleting any saved version. New edits can branch from either state. Checkpoints retain transaction state, including partial cell undos, so selective Undo still applies after restoring a version. Restore validates all blobs before publishing and rolls files back on ordinary write failure; publication across several files is not power-loss atomic.

`undo --export PATH [--from current|original|cp-ID]` writes an exact standalone copy for PDF, workbook, or document targets. It refuses the target itself and writes a fresh file without a Glass document-ID attribute. The locked vault index reserves a fresh identity for each export destination, so reopening identical exported bytes starts independent history even if the source is later removed. Files moved across filesystems without attributes still recover their history by hash. Exporting Original from an unedited document copies the current bytes. Web and native-app targets cannot export. Source-backed PDF snapshots include the PDF artifact bytes as well as backing sources, so export does not recompile the PDF.

`GlassSession.interact(prompt, select=None, thread_id=None, anchor=None, passive=False)` classifies intent locally without another model call. Questions, analysis, comparisons, and ambiguous observations ask; clear imperative edits apply. Passive sessions always ask. `new_chat()` clears only conversations and inline edit receipts. It keeps edits, checkpoints, and Original.

`blade_state()` is the shared protocol-v2 payload:

- `chat_items`: chronological thread turns (`kind: thread`, `thread_id`, `turn_index`, one-element `turns`, anchor and status) interleaved with `kind: edit_receipt` records (`tx_id`, `summary`, `anchor_label`, `created_at`, `can_undo`). A thread with several turns appears once per turn to preserve its order around edits.
- `active_edit_count` and `transactions`: all edits with `tx_id`, `summary`, `anchor_label`, `created_at`, and `status` (`active` or `undone`). The count includes active edits only.
- `checkpoints`: chronological metadata (`checkpoint_id`, `number`, `label`, `created_at`). `original` contains `available`, `captured_at`, and `is_current`, verified against disk contents.
- `capabilities`: `can_export` and `passive`. `model_controls`: `model`, `harness`, and `effort`.

`history()` also includes checkpoints and Original. The PDF bridge emits `blade_state` only after a `ready` event declares `protocol: 2` or later. Version 1 still receives only `threads` and `changes`. Version 2 accepts `interact`, `new_chat`, `save_checkpoint`, `revert_to`, and `export_copy` events. File changes send `reload_pdf` with scroll preservation. The individual UI builders own rendering and sending these events.

PDF source edit paths are resolved against the selected source keys and the PDF directory before validation. Unique relative suffixes or basenames are accepted; traversal, ambiguous names, and absolute paths outside the selected context are refused.

Keys are loaded through the protected credential path only when a model call is needed. Help, Inspect and Undo do not hydrate model credentials. `AGENT_DO_GLASS_TEST_MODEL` supplies explicit JSON model fixtures for offline tests.

## Ownership

`glass.py` owns CLI parsing; `glass_session.py` connects domain adapters, threads and transactions. `glass_core.py` owns target/anchor parsing, model routing and the journal; `glass_harness.py` owns OAuth transports and their read-only context directories. `glass_pdf.py` / `pdf_glass.swift` own PDF operations; `glass_excel.py` / `excel_glass_ui.html` own workbook operations; `glass_web_app.py` / `inspect-overlay.js` own Web and native editing. `app_glass.swift` is the single native AX/window inspector and HUD source, shared with Design audit through `agent-design/design_native_bridge.py`.

[agent-do design](../agent-design/README.md) owns `init`, `asset`, and `audit`: generate the specification and assets, edit through Glass, then audit the result.

## Tests

Run `python3 tools/agent-glass/test/test_glass_e2e.py` for CLI workflows. Model responses are fixtures; Web and PDF checks use headless processes. The native CLI fixture isolates AX/window I/O. Swift typechecking and no-window self-tests do not establish live HUD, focus, click-through, or Simulator acceptance.

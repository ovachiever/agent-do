# agent-do glass

Glass opens an interactive surface over a Web page, iOS Simulator or macOS window, PDF binder, or workbook. Challenge / Ask creates a discussion without changing the target. Apply as Edit makes the requested change after the domain checks pass. Changes supports selective Undo.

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
```

The five verbs are `open`, `inspect`, `ask`, `apply`, and `undo`. A bare target, `--ios`, or `--app` selects `open`. Open, Ask and Apply accept `--harness auto|claude|agy|codex|api`, `--model opus|sonnet|neon|carbon|astra|sol`, and `--effort low|medium|high|xhigh|max`. Auto prefers the model’s installed OAuth CLI; API uses protected credentials. An explicit harness rejects incompatible models; omitting the model selects that harness’s flagship. Omitted effort uses the model default (Sonnet medium, otherwise high). All four interactive surfaces expose the same controls. Native commands accept the question or instruction before `--ios` / `--app`. Select accepts PDF pages and rectangles (`p14:40,80,240,100`), quoted PDF lines (`p14:'Revenue'`), workbook ranges (`'Burn Plan'!B4:F19`), source locations (`src/App.tsx:42`), or DOM/AX selectors.

Web `--watch` processes interactive events; `--passive` permits questions while blocking edits. Native and PDF windows run until closed. Workbook open prints a loopback URL and serves until interrupted, without opening Excel or a browser. Local files are required for PDF and workbook operations.

## Verification and persistence

PDF questions include the selected Retina page/crop and full binder text. Only the focused page and its immediate neighbors carry detailed line coordinates. Page edits include mapped source files and active stylesheets; whole-document edits include all sources. Backing-source edits pass the prose gate and reflow `.glass-sources.json` binders through Print CSS. Orphan PDF operations preserve vector content through the lossless PDF writer and support `fit_mode` (`auto`, `single_line`, `wrap`). Explicit region fitting on OCR artwork backed only by raw Markdown notes uses visual region surgery to preserve custom graphics. Cover-and-redraw text replacement is not security redaction.

Workbook questions include a rendered selection and cross-sheet formula context. Cell mutations recalculate and verify the serialized workbook before publishing. Cell-level Undo restores original rich text and formatting. Structural changes use artifact snapshots and refuse conflicting later changes.

Web and native edits use source resolution and exact search/replace matching. Multi-file plans check new CSS classes before publishing. Source changes and journal entries commit together; failed verification leaves targets unchanged. Native live reload requires the application's existing Metro/Fast Refresh or Swift Inject setup.

Marginalia and transaction history share one `.glass.json` sidecar per target under the repository's `.dev/glass/`. Local documents outside a repository use a hidden sibling sidecar. CLI and HUD sessions read the same records. Undo merges independent text edits, recalculates cell inverses, and rebuilds source-backed PDFs. Overlapping changes return conflict transaction IDs. Undo never asks a model to reinterpret a change.

Keys are loaded through the protected credential path only when a model call is needed. Help, Inspect and Undo do not hydrate model credentials. `AGENT_DO_GLASS_TEST_MODEL` supplies explicit JSON model fixtures for offline tests.

## Ownership

`glass.py` owns CLI parsing; `glass_session.py` connects domain adapters, threads and transactions. `glass_core.py` owns target/anchor parsing, model routing and the journal; `glass_harness.py` owns OAuth transports and their read-only context directories. `glass_pdf.py` / `pdf_glass.swift` own PDF operations; `glass_excel.py` / `excel_glass_ui.html` own workbook operations; `glass_web_app.py` / `inspect-overlay.js` own Web and native editing. `app_glass.swift` is the single native AX/window inspector and HUD source, shared with Design audit through `agent-design/design_native_bridge.py`.

[agent-do design](../agent-design/README.md) owns `init`, `asset`, and `audit`: generate the specification and assets, edit through Glass, then audit the result.

## Tests

Run `python3 tools/agent-glass/test/test_glass_e2e.py` for CLI workflows. Model responses are fixtures; Web and PDF checks use headless processes. The native CLI fixture isolates AX/window I/O. Swift typechecking and no-window self-tests do not establish live HUD, focus, click-through, or Simulator acceptance.

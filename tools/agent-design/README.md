# agent-design (`agent-do design` v2.1)

Build interfaces in the repository against a root `DESIGN.md` contract. The four commands compile design tokens, produce visual assets, edit running interfaces through Canvas, and audit rendered results. Web and native apps share the source transaction history.

## The Design Invariant

`agent-do design` enforces four rules across every frontend build:

1. **One contract in the repo root (`DESIGN.md`).** A canonical Markdown + YAML specification defines 10 perceptual token blocks (OKLCH colors, variable typography, DTCG `{token.path}` references, fluid spacing, radii, elevation, layout, motion), a `craft:` budget (card ceilings, motion bounds, icon policy), `primitives:` Code-Connect mappings, and verbatim domain copy. It compiles deterministically into `:root` CSS custom properties and Tailwind v4 `@theme` tokens (`.design/tokens.css`).
2. **Real components, never detached mockups.** Prototype exploration and production UI run inside the application's real routes and framework components with real state; never static HTML throwaways or rasterized mockups pasted into templates.
3. **Composable physical media.** Generative illustrations decompose into token-bound layered `<svg>` groups or registered RGBA depth plates (`bg` >= 99.9% opaque inpainted canvas + alpha `mid`/`fg` plates driven by CSS scroll/pointer parallax with zero runtime JS), while photography comes from verified >= 1600px CC0/CC-BY Wikimedia Commons or local sources with automatic license credit components.
4. **Rendered physics + unanchored spatial vision before turn end.** Every edit passes a sub-100ms static token and template-cliche check (`--fast`), and turn completion requires a clean multi-viewport (`375x812`, `768x1024`, `1440x900` + `320px` narrow walk) live browser audit joining unanchored multimodal `[ymin, xmin, ymax, xmax]` spatial findings with 63 rendered DOM physics and template-cliche rules onto exact `file:line` source locations.

## Two Gears: Evolutionary Narrowing vs. Locked Build

### Gear 1: Blank-Canvas Exploration (`/proto-1..3`)

When aesthetic direction is open, deal orthogonal human material directions across three perceptual axes (`paper_band` x `display_class` x `accent_band`) from a catalog of 50 human archetypes paired with 21 non-template page macrostructures:

```bash
# Deal 3 orthogonal (archetype, macrostructure) briefs + .design/protos/proto-{1..3}.tokens.css
agent-do design init --explore 3 --json

# Optional Round 2: branch finer material/layout mutations around survivor prototype 2
agent-do design init --branch 2 --json

# Promote /proto-2, delete losing prototype routes/styles safely, and lock root DESIGN.md
agent-do design init --lock 2 --json
```

### Gear 2: Locked `DESIGN.md` Build

Once `DESIGN.md` is locked (or initialized directly via `agent-do design init --archetype <slug>`), every route builds against the root contract and `.design/tokens.css`, validated by `agent-do design init --lint`.

## The 4 Stateless Verbs

```bash
# 1. init: Scaffold or lint DESIGN.md, compile CSS/Tailwind @theme tokens, deal/lock /proto-1..3
agent-do design init [--target <auto|web|rn|swiftui|all>] [--explore <n>] [--branch <idx>] [--lock <idx>] [--archetype <slug>] [--mode <operate|persuade|read|experience>] [--brief <text>] [--lint] [--dir <path>] [--json]

# 2. asset: Composable layered SVGs, RGBA depth-decomposed plates, and credited photography
agent-do design asset <svg|layers|photo> <query> [--out <dir>] [--design <path>] [--aspect <ratio>] [--plates <n>] [--pure-vector] [--from <dir>] [--json]

# 3. canvas: Closed Shadow-DOM live canvas HUD, React 18/19 V3 SourceMap click-to-source, token-snapped drags
agent-do design canvas [<url>] [--ios [BUNDLE_ID]] [--metro [URL]] [--app <NAME_OR_PID>] [--watch] [--apply|--passive] [--cdp <port>] [--session <name>] [--design <path>] [--json]

# 4. audit: <100ms offline AST check (--fast) or 3-pass rendered DOM physics + spatial vision audit
agent-do design audit [<url>] [--ios [BUNDLE_ID]] [--app <NAME_OR_PID>] [--appearances <CSV>] [--fast <files...>] [--routes <csv>] [--bolder <selector>] [--design <path>] [--viewports <csv>] [--no-vision] [--json]
```

## Native apps

`init --target auto` detects the repository stack. Use `--target rn` for React Native / Expo (`.design/tokens.ts`), `--target swiftui` for SwiftUI (`.design/DesignTokens.swift`), or `--target all` to compile every format, including web CSS.

```bash
agent-do design init --target rn
agent-do design init --target swiftui
agent-do design canvas http://localhost:3000 --watch
agent-do design canvas --ios --metro
agent-do design canvas --ios com.example.app
agent-do design canvas --app MyApp
agent-do design audit --ios --appearances light,dark --json
agent-do design audit --app MyApp --json
agent-do design audit --fast screens/Home.tsx Sources/HomeView.swift
```

Native Canvas attaches a transparent Glass HUD to an existing Simulator or macOS window. `--metro` alone selects the booted Simulator; pass a Metro URL when it differs from `http://localhost:8081`. `--ios BUNDLE_ID` explicitly launches that bundle in the selected Simulator. Target selection must identify one window. Native capture requires macOS Screen Recording and Accessibility permission; a missing permission or ambiguous target is an error.

The native event loop stays attached until the HUD closes or Ctrl+C. It edits by default; `--passive` only logs events. Click and marquee notes use the `code` role (Sonnet 5.5); Ask Screen uses `page_edit` (Opus 5.5, high, 150 seconds) or the HUD's Opus, Neon, or Sonnet selection. Both receive a fresh PNG, AX landmarks, source files, and native token context. Unresolved AX elements use bounded workspace source candidates with screenshot context. Edits commit atomically and persist in the shared transaction history. Remove an individual change through the Changes drawer's `×` control. Metro Fast Refresh or an already configured Swift Inject setup handles reloads; Canvas does not install or configure Inject.

Native audit combines unanchored Neon vision, ten native geometry rules and PNG contrast sampling, then joins findings to AX source locations. Simulator appearance sweeps restore the original appearance even on failure. A failed audit prerequisite prevents a clean Stop receipt. `--no-vision` explicitly selects physics-only auditing. Offline `--fast` dispatches RN and SwiftUI files to the native scanner while retaining web checks for other files.

Swift PostToolUse and Stop checks share the existing UI classifier: a repository must contain `DESIGN.md`, and existing Swift files must import SwiftUI or UIKit. Generated native tokens and package manifests are excluded. Test files and fixtures also stay outside the UI gate. The touch ledger remains the shared record of edits.

## Automatic 5-Runtime Hook Loop

Frontend enforcement runs automatically across **Claude Code, Codex, Cursor, Antigravity CLI, and OpenCode 2.x** with zero user flags:

1. **`SessionStart`** (`hooks/claude/agent-do-session-start.sh`, `hooks/codex/agent-do-session-start.py`, `hooks/cursor/`, `hooks/antigravity/`, `hooks/opencode/`): Detects frontend frameworks and `DESIGN.md` status (`locked`, `exploring`, or `missing`) and injects the compact 4-verb contract.
2. **`UserPromptSubmit` / `PreInvocation`** (`hooks/claude/agent-do-prompt-router.py`): Classifies blank-canvas vs. locked UI prompts and injects Gear 1 or Gear 2 instructions.
3. **`PostToolUse` / `afterFileEdit`** (`hooks/claude/agent-do-design-check.py` + `agent-do-touch-ledger.py`): Records touched UI paths in `lib/touch_ledger.py` under `fcntl.flock` and runs `agent-do design audit --fast <file>` in under 100ms after every UI file write.
4. **`Stop`** (`hooks/claude/agent-do-design-stop-gate.py`): Reads `touch_ledger.peek(session_key)`. When UI files were modified without a fresh clean audit receipt (`~/.agent-do/design/receipts/<session_key>.json` newer than `latest_ui_touch_mtime`), issues a single-bounce continuation (`stop_hook_active` / `loop_count` guarded) instructing the agent to run `agent-do design audit <live_url> --json` and fix any findings before stopping.

## Live source editing

`design canvas --watch` edits the running app's source by default; `--apply` states that explicitly and `--passive` turns it off so the watcher only logs. The overlay receives `liveEdit` in its config.

- **What edits.** An annotation with a non-empty note, a `token_tweak`, a `layout_reorder` whose index changed, or a whole-page `page_prompt` sent from the HUD `Ask Page` bar (`Cmd+K` / `Ctrl+K`). `proto_action`, `animation_freeze`, and empty annotations never touch files, and the JSONL event stream is unchanged.
- **Which file(s).** For single-element events, `resolve_target_source_file` tries, in order: the packet's `sourceFile` (or `elements[*].sourceFile`; `:line:col` and bundler prefixes such as `(app-pages-browser)/./` are stripped), the Code-Connect `primitive` import resolved through `tsconfig.json`/`jsconfig.json` `baseUrl` + `paths` (with `@/` falling back to `src/`), the innermost PascalCase component in `reactComponents`, then the route file for `pathname`. For whole-page `page_prompt` turns, `collectPageBlueprint` gathers every mounted component and source path from the live DOM plus spatial landmark boxes, `DESIGN.md` tokens, and any attached `Multi`-selected elements so `resolve_page_source_files` loads the full set of mounted authoring files (plus optional new sibling component files inside the same project root). Every target must sit inside the project root, the working directory, or the git toplevel, and never under `node_modules/`, `.next/`, `dist/`, or a `webpack.js` runtime.
- **How it edits.** Single-element actions call `ai_router.llm_call("code", ..., json_schema=LIVE_EDIT_SCHEMA)` (`claude-sonnet-5-5` @ `medium`, `90s` role timeout); whole-page `Ask Page` turns capture a HUD-free live viewport PNG (`images=[...]`) and call `ai_router.llm_call("page_edit", ..., json_schema=PAGE_EDIT_SCHEMA)` (`claude-opus-5-5` @ `high` primary with `gemini-4-neon` @ `high` `#2` fallback and `150s` role timeout, or an explicit HUD model pill selection across `[Opus 5.5 | Neon | Sonnet]`) with rolling session turn history, returning multi-file `search`/`replace` pairs, optional `create_files`, and a summary. Before writing any byte to disk, `plan_page_writes` runs a CSS/JSX symbol linker check rejecting newly introduced non-Tailwind custom classes that lack a matching stylesheet rule in the project or transaction (triggering up to 1 bounded self-repair call so coupled `.tsx` + `.css` edits complete atomically). Every write is staged and committed transactionally with file modes preserved so Next.js and Vite Fast Refresh update cleanly without partial half-applied states. Rapid tweaks to the same element in one drain batch merge into a single call.
- **Feedback, non-linear Changes drawer, and undo.** The watcher prints `[live_edit] Updated <file(s)>: <summary>` (to stderr under `--json`), streams per-turn status into the `Ask Page` log (`onLiveApplied`), updates the HUD pill, and syncs the right-hand **`Changes` pullout drawer** (`setChangeHistory`, persisted in `.dev/design/canvas-history.json` while tracked on-disk files match). Clicking `Undo` reverts the latest active edit; inside the `Changes` drawer (`Cmd+Shift+H` or dock `Changes` button), each edit can be non-destructively muted/unmuted (`✓`), permanently dropped from the middle of the stack (`×`), or reset back to clean baseline (`Reset All`). Non-linear replays execute in an in-memory virtual filesystem starting from the `T0` baseline using exact fast-path matching and `git merge-file` 3-way merge (`<20ms`, zero model call on disjoint hunks), falling back automatically to Tier-2 intent re-synthesis when two edits modified the exact same lines, before committing the final verified diff to disk in a single atomic swap. A failed edit leaves disk untouched. The HUD shows the error while the watch loop remains available for another request.
- **Credentials.** Missing `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, and `OPENROUTER_API_KEY` are filled from `agent-do creds get <KEY> --reveal` on the first edit; `OPENAI_API_KEY` is never exported implicitly.
- **Test seam.** `AGENT_DO_CANVAS_TEST_PATCHER=<plan.json>` replaces the model with a fixed edit plan (one object, or a list consumed in order).

## Module Map

- `design.py` / `agent-design`: CLI router for `init`, `asset`, `canvas`, and `audit`.
- `design_init.py` + `design_spec.py` + `archetypes.json`: Canonical `DESIGN.md` specification parser, cycle-safe DTCG resolver, CSS Color 4 OKLCH WCAG 2.1 contrast calculations, 14-rule contract linter, Tailwind v4 `@theme` compiler, and 50-archetype x 21-macrostructure dealer.
- `design_asset.py`: Media-role multimodal vector/plate generator, RFC 2083 PNG RGBA inspector (`>= 99.9%` Layer 0 inpainting gate + tight `focal_bbox`), OKLab token-bound SVG optimizer, and Wikimedia Commons CC0/CC-BY importer.
- `design_canvas.py` + `inspect-overlay.js`: Closed Shadow-DOM `<agent-do-canvas data-agent-do-ignore="true">` live canvas HUD injected via CSP-immune `agent-browse` CDP `addInitScript` + `exposeBinding` (`Interact` passthrough default, 6-mode JSONL capture, 4-tier React 18/19 Base64-VLQ V3 SourceMap resolver with Next.js frame filtering, context-aware token controls, and intentional `Alt+Drag`/`Alt+Click` gestures). Under `--watch`, `design_canvas.py` live-edits source files on disk with atomic writes and in-browser `Undo` (see "Live source editing" above).
- `design_audit.py` + `audit-probe.js`: Sub-100ms `--fast` static checker + 3-pass live multi-viewport rendered DOM physics (29 template-cliche rules + 34 layout/typography/contrast/occlusion quality rules, `--bolder` focal hierarchy check) + per-route parallel chunked multimodal `box_2d` spatial vision join + atomic session receipt writer.
- `design_native_bridge.py` + `canvas_glass.swift`: Native window discovery, PNG capture, AX/Metro source resolution, and the Glass HUD JSON transport.
- `design_mobile_audit.py`: Native geometry, PNG contrast sampling, vision fusion, and offline RN/SwiftUI scanning.
- `design_browser.py` + `dom_line_math.js`: The `settle()` readiness check uses `agent-browse`. `Range.getClientRects()` supplies word geometry for layout measurements.

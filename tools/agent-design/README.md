# agent-design (`agent-do design` v2.1)

Build interfaces in the repository against a root `DESIGN.md` contract. The three commands compile design tokens, produce visual assets, and audit rendered results. Interactive editing and discussions belong to [agent-do glass](../agent-glass/README.md).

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

## The 3 Stateless Verbs

```bash
# 1. init: Scaffold or lint DESIGN.md, compile CSS/Tailwind @theme tokens, deal/lock /proto-1..3
agent-do design init [--target <auto|web|rn|swiftui|all>] [--explore <n>] [--branch <idx>] [--lock <idx>] [--archetype <slug>] [--mode <operate|persuade|read|experience>] [--brief <text>] [--lint] [--dir <path>] [--json]

# 2. asset: Composable layered SVGs, RGBA depth-decomposed plates, and credited photography
agent-do design asset <svg|layers|photo> <query> [--out <dir>] [--design <path>] [--aspect <ratio>] [--plates <n>] [--pure-vector] [--from <dir>] [--json]

# 3. audit: <100ms offline AST check (--fast) or 3-pass rendered DOM physics + spatial vision audit
agent-do design audit [<url>] [--ios [BUNDLE_ID]] [--app <NAME_OR_PID>] [--appearances <CSV>] [--fast <files...>] [--routes <csv>] [--bolder <selector>] [--design <path>] [--viewports <csv>] [--no-vision] [--json]
```

## Native apps

`init --target auto` detects the repository stack. Use `--target rn` for React Native / Expo (`.design/tokens.ts`), `--target swiftui` for SwiftUI (`.design/DesignTokens.swift`), or `--target all` to compile every format, including web CSS.

```bash
agent-do design init --target rn
agent-do design init --target swiftui
agent-do glass http://localhost:3000 --watch
agent-do glass --ios --metro
agent-do glass --ios com.example.app
agent-do glass --app MyApp
agent-do design audit --ios --appearances light,dark --json
agent-do design audit --app MyApp --json
agent-do design audit --fast screens/Home.tsx Sources/HomeView.swift
```

Native Canvas attaches a transparent Glass HUD to an existing Simulator or macOS window. `--ios` and `--metro` support Xcode 27+ Device Hub and Xcode 26 and earlier Simulator windows. Device Hub inspection excludes host controls outside the device screen. `--metro` alone selects the booted device; pass a Metro URL when it differs from `http://localhost:8081`. `--ios BUNDLE_ID` explicitly launches that bundle in the selected Simulator. Target selection must identify one window. Native capture requires macOS Screen Recording and Accessibility permission; a missing permission or ambiguous target is an error.

The native event loop stays attached until the HUD closes or Ctrl+C. It edits by default; `--passive` only logs events. Click and marquee notes use the `code` role (Sonnet 5.5); Ask Screen uses `page_edit` (Opus 5.5, high, 150 seconds) or the HUD's Opus, Neon, or Sonnet selection. Both receive a fresh PNG, AX landmarks, source files, and native token context. Unresolved AX elements use bounded workspace source candidates with screenshot context. Edits commit atomically and persist in the shared transaction history. Remove an individual change through the Changes drawer's `×` control. Metro Fast Refresh or an already configured Swift Inject setup handles reloads; Canvas does not install or configure Inject.

Native audit combines unanchored Neon vision, ten native geometry rules and PNG contrast sampling, then joins findings to AX source locations. Simulator appearance sweeps restore the original appearance even on failure. A failed audit prerequisite prevents a clean Stop receipt. `--no-vision` explicitly selects physics-only auditing. Offline `--fast` dispatches RN and SwiftUI files to the native scanner while retaining web checks for other files.

Swift PostToolUse and Stop checks share the existing UI classifier: a repository must contain `DESIGN.md`, and existing Swift files must import SwiftUI or UIKit. Generated native tokens and package manifests are excluded. Test files and fixtures also stay outside the UI gate. The touch ledger remains the shared record of edits.

## Automatic 7-Runtime Hook Loop

Frontend enforcement runs automatically across **Claude Code, Codex, Cursor, Antigravity CLI, OpenCode 2.x, Factory Droid, and Sourcegraph Amp** with zero user flags:

1. **`SessionStart`** (`hooks/claude/`, `hooks/codex/`, `hooks/cursor/`, `hooks/antigravity/`, `hooks/opencode/`, `hooks/droid/`, `hooks/amp/`): Detects frontend frameworks and `DESIGN.md` status (`locked`, `exploring`, or `missing`) and injects the compact design contract.
2. **`UserPromptSubmit` / `PreInvocation`** (`hooks/claude/agent-do-prompt-router.py`): Classifies blank-canvas vs. locked UI prompts and injects Gear 1 or Gear 2 instructions.
3. **`PostToolUse` / `afterFileEdit`** (`hooks/claude/agent-do-design-check.py` + `agent-do-touch-ledger.py`): Records touched UI paths in `lib/touch_ledger.py` under `fcntl.flock` and runs `agent-do design audit --fast <file>` in under 100ms after every UI file write.
4. **`Stop`** (`hooks/claude/agent-do-design-stop-gate.py`): Reads `touch_ledger.peek(session_key)`. When UI files were modified without a fresh clean audit receipt (`~/.agent-do/design/receipts/<session_key>.json` newer than `latest_ui_touch_mtime`), issues a single-bounce continuation (`stop_hook_active` / `loop_count` guarded) instructing the agent to run `agent-do design audit <live_url> --json` and fix any findings before stopping.

## Interactive editing

Use `agent-do glass <url> --watch`, `agent-do glass --ios`, or `agent-do glass --app NAME` for live source edits, Challenge threads, and selective Undo. See the [Glass commands and persistence contract](../agent-glass/README.md).

## Module Map

- `design.py` / `agent-design`: CLI router for `init`, `asset`, and `audit`.
- `design_init.py` + `design_spec.py` + `archetypes.json`: Canonical `DESIGN.md` specification parser, cycle-safe DTCG resolver, CSS Color 4 OKLCH WCAG 2.1 contrast calculations, 14-rule contract linter, Tailwind v4 `@theme` compiler, and 50-archetype x 21-macrostructure dealer.
- `design_asset.py`: Media-role multimodal vector/plate generator, RFC 2083 PNG RGBA inspector (`>= 99.9%` Layer 0 inpainting gate + tight `focal_bbox`), OKLab token-bound SVG optimizer, and Wikimedia Commons CC0/CC-BY importer.
- `design_audit.py` + `audit-probe.js`: Sub-100ms `--fast` static checker + 3-pass live multi-viewport rendered DOM physics (29 template-cliche rules + 34 layout/typography/contrast/occlusion quality rules, `--bolder` focal hierarchy check) + per-route parallel chunked multimodal `box_2d` spatial vision join + atomic session receipt writer.
- `design_native_bridge.py` + `../agent-glass/app_glass.swift`: Native window discovery, PNG capture, AX/Metro source resolution, and the Glass HUD JSON transport.
- `design_mobile_audit.py`: Native geometry, PNG contrast sampling, vision fusion, and offline RN/SwiftUI scanning.
- `design_browser.py` + `dom_line_math.js`: The `settle()` readiness check uses `agent-browse`. `Range.getClientRects()` supplies word geometry for layout measurements.

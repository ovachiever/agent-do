# agent-design (`agent-do design` v2)

Stateless design invariant engine for real frontend repositories. Every user interface is built directly in the repository's own router, components, and state against a root `DESIGN.md` token and craft contract, composable vector/depth/photo assets, a Shadow-DOM live canvas HUD, and a 3-pass rendered DOM physics + spatial vision audit.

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
agent-do design init [--explore <n>] [--branch <idx>] [--lock <idx>] [--archetype <slug>] [--mode <operate|persuade|read|experience>] [--brief <text>] [--lint] [--dir <path>] [--json]

# 2. asset: Composable layered SVGs, RGBA depth-decomposed plates, and credited photography
agent-do design asset <svg|layers|photo> <query> [--out <dir>] [--design <path>] [--aspect <ratio>] [--plates <n>] [--pure-vector] [--from <dir>] [--json]

# 3. canvas: Closed Shadow-DOM live canvas HUD, React 18/19 V3 SourceMap click-to-source, token-snapped drags
agent-do design canvas <url> [--watch] [--cdp <port>] [--session <name>] [--design <path>] [--json]

# 4. audit: <100ms offline AST check (--fast) or 3-pass rendered DOM physics + spatial vision audit
agent-do design audit [<url>] [--fast <files...>] [--routes <csv>] [--bolder <selector>] [--design <path>] [--viewports <csv>] [--no-vision] [--json]
```

## Automatic 4-Runtime Hook Loop

Frontend enforcement runs automatically across **Claude Code, Codex, Cursor, and Antigravity** with zero user flags:

1. **`SessionStart`** (`hooks/claude/agent-do-session-start.sh`, `hooks/codex/agent-do-session-start.py`, `hooks/cursor/`, `hooks/antigravity/`): Detects frontend frameworks and `DESIGN.md` status (`locked`, `exploring`, or `missing`) and injects the compact 4-verb contract.
2. **`UserPromptSubmit` / `PreInvocation`** (`hooks/claude/agent-do-prompt-router.py`): Classifies blank-canvas vs. locked UI prompts and injects Gear 1 or Gear 2 instructions.
3. **`PostToolUse` / `afterFileEdit`** (`hooks/claude/agent-do-design-check.py` + `agent-do-touch-ledger.py`): Records touched UI paths in `lib/touch_ledger.py` under `fcntl.flock` and runs `agent-do design audit --fast <file>` in under 100ms after every UI file write.
4. **`Stop`** (`hooks/claude/agent-do-design-stop-gate.py`): Reads `touch_ledger.peek(session_key)`. When UI files were modified without a fresh clean audit receipt (`~/.agent-do/design/receipts/<session_key>.json` newer than `latest_ui_touch_mtime`), issues a single-bounce continuation (`stop_hook_active` / `loop_count` guarded) instructing the agent to run `agent-do design audit <live_url> --json` and fix any findings before stopping.

## Module Map

- `design.py` / `agent-design`: CLI router for `init`, `asset`, `canvas`, and `audit`.
- `design_init.py` + `design_spec.py` + `archetypes.json`: Canonical `DESIGN.md` specification parser, cycle-safe DTCG resolver, CSS Color 4 OKLCH WCAG 2.1 contrast engine, 14-rule contract linter, Tailwind v4 `@theme` compiler, and 50-archetype x 21-macrostructure dealer.
- `design_asset.py`: Media-role multimodal vector/plate generator, RFC 2083 PNG RGBA inspector (`>= 99.9%` Layer 0 inpainting gate + tight `focal_bbox`), OKLab token-bound SVG optimizer, and Wikimedia Commons CC0/CC-BY importer.
- `design_canvas.py` + `inspect-overlay.js`: Closed Shadow-DOM `<agent-do-canvas data-agent-do-ignore="true">` live canvas HUD injected via CSP-immune `agent-browse` CDP `addInitScript` + `exposeBinding`, 6-mode forensic JSONL capture, 4-tier React 18/19 Base64-VLQ V3 SourceMap resolver, and token-snapped Alt+drag CSS tweaks.
- `design_audit.py` + `audit-probe.js`: Sub-100ms `--fast` static checker + 3-pass live multi-viewport rendered DOM physics (29 template-cliche rules + 34 layout/typography/contrast/occlusion quality rules, `--bolder` focal hierarchy check) + per-route parallel chunked multimodal `box_2d` spatial vision join + atomic session receipt writer.
- `design_browser.py` + `dom_line_math.js`: Bounded `agent-browse` readiness orchestration (`settle()`) and `Range.getClientRects()` word-box, orphan, clipping, alignment, and scrollport overflow geometry.

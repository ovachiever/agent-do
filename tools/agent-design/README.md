# agent-design (`agent-do design` v2)

Stateless design invariant engine for real frontend repositories. Every UI build runs directly in the repository's own router and components against a root `DESIGN.md` token/craft contract, composable vector/depth/photo assets, a zero-MCP live DOM canvas HUD, and a 3-pass rendered DOM physics + spatial vision audit.

## Commands

```bash
# 1. Scaffold or lint root DESIGN.md, export CSS/Tailwind tokens, or deal /proto-1..3 routes
agent-do design init [--explore <n>] [--branch <idx>] [--lock <idx>] [--archetype <slug>] [--lint] [--dir <path>] [--json]

# 2. Generate layered SVGs, RGBA depth-decomposed plates, or credited Wikimedia photography
agent-do design asset <svg|layers|photo> <query> [--out <dir>] [--design <path>] [--aspect <ratio>] [--plates <n>] [--pure-vector] [--from <dir>] [--json]

# 3. Open live Shadow-DOM HUD with React 18/19 source mapping and token-snapped CSS drags
agent-do design canvas <url> [--watch] [--cdp <port>] [--session <name>] [--design <path>] [--json]

# 4. Run <100ms offline AST check (--fast) or 375/768/1440 rendered DOM physics + spatial vision audit
agent-do design audit [<url>] [--fast <files...>] [--routes <csv>] [--bolder <selector>] [--design <path>] [--viewports <csv>] [--no-vision] [--json]
```

## Architecture

- `design.py` / `agent-design`: CLI router for the 4 stateless verbs (`init`, `asset`, `canvas`, `audit`).
- `design_init.py`: Stitch v0.5.0-superset `DESIGN.md` compiler/linter, CSS/Tailwind `@theme` exporter, and orthogonal human `(archetype, macrostructure)` dealer for `/proto-1..3`.
- `design_asset.py`: Composable asset foundry (`SVG_LAYERING`, `LAYER_DECOMPOSITION` RGBA plates, and CC0/CC-BY Wikimedia photography).
- `design_canvas.py`: Closed Shadow-DOM `<agent-do-canvas data-agent-do-ignore>` HUD injected over `agent-browse` CDP with React 18/19 V3 SourceMap resolution and token-snapped drags.
- `design_audit.py`: Sub-100ms `--fast` AST anti-slop check + 375/768/1440 (+ 320px walk) unanchored spatial vision + 63-rule rendered DOM physics + session receipt writer.
- `design_browser.py` + `dom_line_math.js`: Bounded `agent-browse` session readiness (`settle()`) and `Range.getClientRects()` word-box, orphan, SVG/scrollport clipping, paired control alignment, and overflow physics.

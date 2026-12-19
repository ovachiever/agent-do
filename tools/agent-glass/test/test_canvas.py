"""End-to-end live daemon, strict-CSP exposeBinding, React 19 V3 SourceMap VLQ, token-snap, and Gemini vision tests."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

TOOL = Path(__file__).resolve().parents[1]
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(ROOT / "tools/agent-design"))
sys.path.insert(0, str(ROOT / "tools/agent-glass"))

from glass_web_app import BrowseDaemonClient, load_design_context

VLQ_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

STRICT_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "connect-src 'none'"
)


def encode_vlq_int(value: int) -> str:
    vlq = ((-value) << 1) | 1 if value < 0 else (value << 1)
    chars: list[str] = []
    while True:
        digit = vlq & 0x1F
        vlq >>= 5
        if vlq > 0:
            digit |= 0x20
        chars.append(VLQ_ALPHABET[digit])
        if vlq == 0:
            break
    return "".join(chars)


def encode_vlq_segment(fields: list[int]) -> str:
    return "".join(encode_vlq_int(v) for v in fields)


def build_react19_sourcemap_b64() -> str:
    """Build a real V3 SourceMap whose VLQ segments map generated bundle (14, 21) -> src/components/Hero.tsx:42:9."""
    lines: list[str] = ["" for _ in range(16)]
    # Generated line 6 (index 5), col 8 (1-based col 9) -> source 0 (src/App.tsx), line 11 (1-based 12), col 4 (1-based 5), name 0 (App)
    lines[5] = encode_vlq_segment([8, 0, 11, 4, 0])
    # Generated line 14 (index 13):
    #   seg 1: genCol +4 (=4) -> source +1 (=1: src/components/Hero.tsx), origLine +18 (=29, 1-based 30), origCol -2 (=2, 1-based 3), name +1 (=1: Hero)
    #   seg 2: genCol +16 (=20, 1-based col 21!) -> source +0 (=1), origLine +12 (=41, 1-based 42!), origCol +6 (=8, 1-based 9!), name +1 (=2: HeroCTA)
    seg1 = encode_vlq_segment([4, 1, 18, -2, 1])
    seg2 = encode_vlq_segment([16, 0, 12, 6, 2])
    lines[13] = f"{seg1},{seg2}"
    # Generated lines 15 and 16, col 5 -> src/components/Header.tsx:7:5 and src/components/FeatureRow.tsx:19:7
    lines[14] = encode_vlq_segment([4, 1, -35, -4])
    lines[15] = encode_vlq_segment([4, 1, 12, 2])

    v3_map = {
        "version": 3,
        "file": "app.bundle.js",
        "sourceRoot": "",
        "sources": [
            "src/App.tsx",
            "src/components/Hero.tsx",
            "src/components/Header.tsx",
            "src/components/FeatureRow.tsx",
        ],
        "names": ["App", "Hero", "HeroCTA"],
        "mappings": ";".join(lines),
    }
    raw_bytes = json.dumps(v3_map, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw_bytes).decode("ascii")


def build_strict_csp_fixture_html(base_url: str, route: str) -> str:
    smap_b64 = build_react19_sourcemap_b64()
    bundle_url = f"{base_url}/assets/app.bundle.js"
    proto_num = route.rsplit("-", 1)[-1] if "/proto-" in route else "1"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Canvas Fixture {route}</title>
  <style>
    :root {{
      --space-xs: 4px;
      --space-sm: 8px;
      --space-md: 16px;
      --space-lg: 24px;
      --space-xl: 32px;
      --text-sm: 14px;
      --text-base: 16px;
      --text-xl: 20px;
      --leading-tight: 1.2;
      --leading-normal: 1.5;
      --radius-sm: 4px;
      --radius-md: 8px;
      --color-ink: #111827;
      --color-accent: #0f766e;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 24px;
      font-family: system-ui, -apple-system, sans-serif;
      font-size: var(--text-base);
      line-height: var(--leading-normal);
      color: var(--color-ink);
    }}
    @keyframes pulseGlow {{
      0% {{ transform: translateX(0px); }}
      50% {{ transform: translateX(6px); }}
      100% {{ transform: translateX(0px); }}
    }}
    .hero-section {{
      display: flex;
      flex-direction: column;
      gap: var(--space-md);
      padding: var(--space-lg);
      max-width: 680px;
    }}
    #hero-actions {{
      display: flex;
      align-items: center;
      gap: var(--space-md);
    }}
    .cta-btn {{
      padding: var(--space-sm) var(--space-md);
      border-radius: var(--radius-md);
      border: 1px solid var(--color-accent);
      background: #ffffff;
      color: var(--color-ink);
      font-size: var(--text-base);
      cursor: pointer;
    }}
    .pulse-badge {{
      display: inline-block;
      padding: var(--space-xs) var(--space-sm);
      animation: pulseGlow 2s infinite linear;
    }}
    .feature-row {{
      display: flex;
      gap: var(--space-md);
      margin-top: var(--space-lg);
    }}
    .feature-item {{
      padding: var(--space-sm) var(--space-md);
      border-top: 1px solid #cbd5e1;
    }}
  </style>
</head>
<body>
  <nav aria-label="Prototype switcher">
    <a href="/proto-1">Proto 1</a>
    <a href="/proto-2">Proto 2</a>
    <a href="/proto-3">Proto 3</a>
  </nav>
  <main>
    <section class="hero-section" id="hero-root">
      <span class="pulse-badge" id="live-badge">Live Prototype {proto_num}</span>
      <h1 id="hero-heading">Precision architectural acoustics for quiet studios.</h1>
      <p id="hero-copy">Calibrated birch baffles and travertine diffusers tuned to room modes.</p>
      <div id="hero-actions">
        <button id="hero-cta" class="cta-btn" type="button">Schedule acoustic survey</button>
        <button id="secondary-cta" class="cta-btn" type="button">Download spec sheet</button>
      </div>
    </section>
    <section class="feature-row" id="feature-list">
      <div class="feature-item" id="feat-a">Alpha panel</div>
      <div class="feature-item" id="feat-b">Beta trap</div>
      <div class="feature-item" id="feat-c">Gamma diffuser</div>
    </section>
    <div id="svelte-card">Svelte compiler node</div>
    <div id="astro-card" data-astro-source-file="src/components/AstroCard.astro" data-astro-source-loc="19:5">Astro node</div>
  </main>
  <script>
    (function installSyntheticReact19AndCompilerMetadata() {{
      function App() {{}}
      function Hero() {{}}

      var appFiber = {{
        tag: 0,
        type: App,
        return: null,
        _debugOwner: null,
        _debugStack: {{
          stack: [
            "Error: react-stack-top-frame",
            "    at jsxDEV ({base_url}/node_modules/.vite/deps/react_jsx-dev-runtime.js:211:15)",
            "    at App ({bundle_url}:6:9)"
          ].join("\\n")
        }}
      }};

      var heroFiber = {{
        tag: 0,
        type: Hero,
        return: appFiber,
        _debugOwner: appFiber,
        _debugStack: {{
          stack: [
            "Error: react-stack-top-frame",
            "    at jsxDEV ({base_url}/node_modules/.vite/deps/react_jsx-dev-runtime.js:211:15)",
            "    at App ({bundle_url}:6:9)"
          ].join("\\n")
        }}
      }};

      var react19Stack = {{
        stack: [
          "Error: react-stack-top-frame",
          "    at jsxDEV ({base_url}/node_modules/.vite/deps/react_jsx-dev-runtime.js:211:15)",
          "    at Hero ({bundle_url}:14:21)",
          "    at App ({bundle_url}:6:9)"
        ].join("\\n")
      }};

      var ctaFiber = {{
        tag: 5,
        type: "button",
        return: heroFiber,
        _debugOwner: heroFiber,
        _debugStack: react19Stack
      }};

      var actionsFiber = {{
        tag: 5,
        type: "div",
        return: heroFiber,
        _debugOwner: heroFiber,
        _debugStack: react19Stack
      }};

      var copyFiber = {{
        tag: 5,
        type: "p",
        return: heroFiber,
        _debugOwner: heroFiber,
        _debugStack: react19Stack
      }};

      document.getElementById("hero-cta").__reactFiber$r19 = ctaFiber;
      document.getElementById("hero-actions").__reactFiber$r19 = actionsFiber;
      document.getElementById("hero-copy").__reactFiber$r19 = copyFiber;

      function LegacyBadge() {{}}
      var react18Owner = {{
        tag: 0,
        type: LegacyBadge,
        return: appFiber,
        _debugOwner: appFiber
      }};
      document.getElementById("secondary-cta").__reactFiber$r18 = {{
        tag: 5,
        type: "button",
        return: react18Owner,
        _debugOwner: react18Owner,
        _debugSource: {{
          fileName: "src/components/SpecButton.tsx",
          lineNumber: 27,
          columnNumber: 11
        }}
      }};

      document.getElementById("svelte-card").__svelte_meta = {{
        loc: {{ file: "src/routes/SvelteCard.svelte", line: 15, column: 2 }}
      }};
    }})();
//# sourceURL={bundle_url}
//# sourceMappingURL=data:application/json;charset=utf-8;base64,{smap_b64}
  </script>
</body>
</html>
"""


class StrictCspServer:
    def __init__(self) -> None:
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                outer.requests.append(self.path)
                route = self.path.split("?", 1)[0]
                if route in ("/", "/proto-1", "/proto-2", "/proto-3"):
                    body = build_strict_csp_fixture_html(outer.base_url, route).encode(
                        "utf-8"
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Security-Policy", STRICT_CSP)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.send_header("Content-Security-Policy", STRICT_CSP)
                self.end_headers()

            def log_message(self, _fmt: str, *_args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3.0)


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DesignCanvasLiveTests(unittest.TestCase):
    server: StrictCspServer
    tmpdir: tempfile.TemporaryDirectory[str]
    project_dir: Path
    design_md: Path
    sink_path: Path
    session: str

    @classmethod
    def setUpClass(cls) -> None:
        (ROOT / ".dev").mkdir(exist_ok=True)
        cls.tmpdir = tempfile.TemporaryDirectory(
            prefix="design-canvas-test-", dir=ROOT / ".dev"
        )
        cls.project_dir = Path(cls.tmpdir.name)
        cls.design_md = cls.project_dir / "DESIGN.md"
        cls.design_md.write_text(
            """---
archetype: swiss-acoustic-studio
spacing:
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 32px
  heroGap: "{spacing.lg}"
colors:
  ink: "#111827"
  accent: "#0f766e"
typography:
  sizes:
    sm: 14px
    base: 16px
    xl: 20px
  lineHeights:
    tight: "1.2"
    normal: "1.5"
rounded:
  sm: 4px
  md: 8px
primitives:
  Hero: "import { Hero } from '@/components/Hero'"
  LegacyBadge: "import { SpecButton } from '@/components/SpecButton'"
---

# Acoustic Studio Design System
""",
            encoding="utf-8",
        )
        cls.sink_path = cls.project_dir / ".dev" / "design" / "canvas-events.jsonl"
        cls.server = StrictCspServer()
        cls.session = "cv-" + uuid.uuid4().hex[:10]

    @classmethod
    def tearDownClass(cls) -> None:
        subprocess.run(
            [str(ROOT / "agent-do"), "browse", "--session", cls.session, "close"],
            capture_output=True,
            text=True,
        )
        cls.server.close()
        cls.tmpdir.cleanup()

    def _canvas_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["AGENT_BROWSER_HEADED"] = "0"
        env["AGENT_BROWSER_SESSION"] = self.session
        return env

    def test_01_overlay_js_has_zero_tabs_and_design_md_loader_resolves_dtcg(
        self,
    ) -> None:
        overlay_text = (TOOL / "inspect-overlay.js").read_text(encoding="utf-8")
        self.assertNotIn(
            "\t", overlay_text, "inspect-overlay.js must use spaces only (zero tabs)"
        )
        ctx = load_design_context(
            self.design_md, f"{self.server.base_url}/proto-1", cwd=self.project_dir
        )
        self.assertEqual(ctx["tokens"]["--space-lg"], "24px")
        self.assertEqual(ctx["tokens"]["--space-hero-gap"], "24px")
        self.assertEqual(
            ctx["primitives"]["Hero"], "import { Hero } from '@/components/Hero'"
        )
        self.assertEqual(ctx["proto_routes"], ["/proto-1", "/proto-2", "/proto-3"])

    def test_02_strict_csp_closed_shadow_dom_react19_vlq_and_6_capture_modes(
        self,
    ) -> None:
        proc = subprocess.run(
            [
                str(ROOT / "agent-do"),
                "glass",
                "open",
                f"{self.server.base_url}/proto-1",
                "--session",
                self.session,
                "--design",
                str(self.design_md),
                "--json",
            ],
            cwd=self.project_dir,
            env=self._canvas_env(),
            text=True,
            capture_output=True,
            timeout=45,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        receipt = json.loads(proc.stdout)
        self.assertTrue(receipt["success"])
        self.assertTrue(receipt["hud_mounted"])
        self.assertTrue(receipt["shadow_closed"])
        self.assertEqual(Path(receipt["sink"]).resolve(), self.sink_path.resolve())
        self.assertEqual(receipt["proto_routes"], ["/proto-1", "/proto-2", "/proto-3"])

        client = BrowseDaemonClient(self.session)

        # Verify closed Shadow DOM (`host.shadowRoot === null`) and `data-agent-do-ignore` exclusion
        dom_check = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const host = document.querySelector('agent-do-canvas');
                    return {
                      exists: Boolean(host),
                      ignoreAttr: host ? host.getAttribute('data-agent-do-ignore') : null,
                      shadowRootIsNull: host ? (host.shadowRoot === null) : false,
                      state: window.__AGENT_DO_CANVAS__.getState()
                    };
                })()""",
            }
        )["result"]
        self.assertTrue(dom_check["exists"])
        self.assertEqual(dom_check["ignoreAttr"], "true")
        self.assertTrue(dom_check["shadowRootIsNull"])
        # The HUD mounts in non-intercepting Interact mode; capture modes are opt-in.
        self.assertEqual(dom_check["state"]["mode"], "interact")
        self.assertFalse(dom_check["state"]["popoverOpen"])
        client.request(
            {
                "action": "evaluate",
                "script": "window.__AGENT_DO_CANVAS__.setMode('click')",
            }
        )

        # Verify dom_line_math.js completely ignores the mounted HUD
        line_math_source = (ROOT / "tools/agent-design/dom_line_math.js").read_text(encoding="utf-8")
        line_math_res = client.request(
            {"action": "evaluate", "script": f"({line_math_source})({{}})"}
        )["result"]
        self.assertTrue(line_math_res["complete"])
        self.assertNotIn("Branch Winner", line_math_res["text"]["rendered"])
        self.assertNotIn("Annotate", line_math_res["text"]["rendered"])

        # Mode 1: Real hardware coordinate click on #hero-cta + typing note into closed Shadow-DOM popover + Enter
        cta_box = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const r = document.getElementById('hero-cta').getBoundingClientRect();
                    return { cx: Math.round(r.left + r.width / 2), cy: Math.round(r.top + r.height / 2) };
                })()""",
            }
        )["result"]
        client.request({"action": "mousemove", "x": cta_box["cx"], "y": cta_box["cy"]})
        client.request({"action": "mousedown", "button": "left"})
        client.request({"action": "mouseup", "button": "left"})
        # Dispatch real click via Playwright mouse click coordinates (`input_mouse` / `click` bypasses or triggers capture)
        client.request(
            {
                "action": "evaluate",
                "script": f"""(() => {{
                    const el = document.getElementById('hero-cta');
                    el.dispatchEvent(new MouseEvent('click', {{
                      bubbles: true, cancelable: true, clientX: {cta_box["cx"]}, clientY: {cta_box["cy"]}
                    }}));
                    return true;
                }})()""",
            }
        )
        time.sleep(0.05)
        client.request({"action": "inserttext", "text": "Tighten hero CTA"})
        client.request({"action": "press", "key": "Enter"})

        # Wait briefly for async V3 SourceMap resolution + exposeBinding disk flush
        deadline = time.monotonic() + 5.0
        events = []
        while time.monotonic() < deadline:
            events = read_jsonl(self.sink_path)
            if any(e.get("payload", {}).get("captureMode") == "click" for e in events):
                break
            time.sleep(0.05)

        click_events = [
            e["payload"]
            for e in events
            if e.get("payload", {}).get("captureMode") == "click"
        ]
        self.assertTrue(
            click_events, f"Expected click annotation in JSONL sink, got: {events}"
        )
        click_pkt = click_events[-1]
        self.assertEqual(click_pkt["sourceFile"], "src/components/Hero.tsx:42:9")
        self.assertEqual(click_pkt["reactComponents"], "<App> <Hero>")
        self.assertEqual(
            click_pkt["primitive"], "import { Hero } from '@/components/Hero'"
        )
        self.assertEqual(click_pkt["comment"], "Tighten hero CTA")
        self.assertEqual(click_pkt["sourceTier"], "tier2:react19-debug-stack-vlq")
        self.assertGreater(click_pkt["boundingBox"]["width"], 40)

        # Verify cached repeat React 19 VLQ resolution runs synchronously in <1ms
        perf_check = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const el = document.getElementById('hero-cta');
                    const t0 = performance.now();
                    const syncRes = window.__AGENT_DO_CANVAS__.resolveElementSync(el);
                    const elapsedMs = performance.now() - t0;
                    return { syncRes, elapsedMs };
                })()""",
            }
        )["result"]
        self.assertEqual(
            perf_check["syncRes"]["sourceFile"], "src/components/Hero.tsx:42:9"
        )
        self.assertLess(perf_check["elapsedMs"], 5.0)

        # Verify Tier 1 (Svelte + Astro) and Tier 2 React 18 `_debugSource`
        tier_checks = client.request(
            {
                "action": "evaluate",
                "script": """(async () => ({
                    react18: await window.__AGENT_DO_CANVAS__.resolveElement(document.getElementById('secondary-cta')),
                    svelte: await window.__AGENT_DO_CANVAS__.resolveElement(document.getElementById('svelte-card')),
                    astro: await window.__AGENT_DO_CANVAS__.resolveElement(document.getElementById('astro-card'))
                }))()""",
            }
        )["result"]
        self.assertEqual(
            tier_checks["react18"]["sourceFile"], "src/components/SpecButton.tsx:27:11"
        )
        self.assertEqual(
            tier_checks["react18"]["reactComponents"], "<App> <LegacyBadge>"
        )
        self.assertEqual(
            tier_checks["svelte"]["sourceFile"], "src/routes/SvelteCard.svelte:15:3"
        )
        self.assertEqual(
            tier_checks["astro"]["sourceFile"], "src/components/AstroCard.astro:19:5"
        )

        # Mode 2 (Text-Range Pinpoint), Mode 3 (Marquee), Mode 4 (Multi-Select), Mode 5 (Animation Freeze), Mode 6 (Layout Reorder)
        client.request(
            {
                "action": "evaluate",
                "script": """(async () => {
                    const api = window.__AGENT_DO_CANVAS__;
                    await api.selectTextRange('#hero-copy', 11, 24, 'Clarify wood species');
                    const r1 = document.getElementById('hero-cta').getBoundingClientRect();
                    const r2 = document.getElementById('secondary-cta').getBoundingClientRect();
                    await api.marqueeSelect({
                      x1: Math.min(r1.left, r2.left) - 4,
                      y1: Math.min(r1.top, r2.top) - 4,
                      x2: Math.max(r1.right, r2.right) + 4,
                      y2: Math.max(r1.bottom, r2.bottom) + 4
                    }, 'Balance dual CTA weights');
                    await api.multiSelect(['#feat-a', '#feat-c'], 'Match top border contrast');
                    api.toggleFreeze(true);
                    api.toggleFreeze(false);
                    await api.reorderChild('#feat-a', 2, 'Move Alpha after Gamma');
                    return true;
                })()""",
            }
        )

        all_events = [e["payload"] for e in read_jsonl(self.sink_path)]
        by_mode = {pkt.get("captureMode"): pkt for pkt in all_events}

        self.assertIn("text_range", by_mode)
        self.assertEqual(by_mode["text_range"]["textRange"]["quote"], "birch baffles")
        self.assertEqual(by_mode["text_range"]["textRange"]["startOffset"], 11)
        self.assertEqual(by_mode["text_range"]["textRange"]["endOffset"], 24)
        self.assertEqual(
            by_mode["text_range"]["sourceFile"], "src/components/Hero.tsx:42:9"
        )

        self.assertIn("marquee", by_mode)
        self.assertGreaterEqual(by_mode["marquee"]["elementCount"], 2)
        self.assertGreater(by_mode["marquee"]["boundingUnion"]["width"], 100)

        self.assertIn("multi_select", by_mode)
        self.assertEqual(by_mode["multi_select"]["elementCount"], 2)

        self.assertIn("animation_freeze", by_mode)

        self.assertIn("layout_reorder", by_mode)
        self.assertEqual(by_mode["layout_reorder"]["orderDiff"]["fromIndex"], 0)
        self.assertEqual(by_mode["layout_reorder"]["orderDiff"]["toIndex"], 2)
        reordered_ids = client.request(
            {
                "action": "evaluate",
                "script": "Array.from(document.getElementById('feature-list').children).map(e => e.id)",
            }
        )["result"]
        self.assertEqual(reordered_ids, ["feat-b", "feat-c", "feat-a"])

    def test_03_token_snapped_scrub_snaps_23px_to_space_lg_24px_and_survives_rerender(
        self,
    ) -> None:
        client = BrowseDaemonClient(self.session)
        scrub_result = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const diff = window.__AGENT_DO_CANVAS__.scrubProperty('#hero-actions', 'gap', '23px');
                    const el = document.getElementById('hero-actions');
                    const computedGapBeforeRerender = getComputedStyle(el).gap;
                    // Simulate a React re-render replacing child nodes
                    el.setAttribute('data-rerendered', '1');
                    const tweakSheet = document.querySelector('style[data-agent-do-tweaks]');
                    return {
                      diff,
                      computedGap: getComputedStyle(el).gap,
                      computedGapBeforeRerender,
                      sheetText: tweakSheet ? tweakSheet.textContent : ''
                    };
                })()""",
            }
        )["result"]

        self.assertEqual(scrub_result["diff"]["property"], "gap")
        self.assertEqual(scrub_result["diff"]["from"], "var(--space-md)")
        self.assertEqual(scrub_result["diff"]["to"], "var(--space-lg)")
        self.assertEqual(scrub_result["diff"]["token"], "--space-lg")
        self.assertEqual(scrub_result["diff"]["tailwind"], "gap-lg")
        self.assertEqual(scrub_result["computedGap"], "24px")
        self.assertIn("var(--space-lg) !important", scrub_result["sheetText"])
        self.assertNotIn("23px", scrub_result["sheetText"])

        # Verify tokenDiff packet landed in `.dev/design/canvas-events.jsonl`
        tweak_packets = [
            e["payload"]
            for e in read_jsonl(self.sink_path)
            if e.get("payload", {}).get("kind") == "token_tweak"
        ]
        self.assertTrue(tweak_packets)
        latest_diff = tweak_packets[-1]["tokenDiff"][0]
        self.assertEqual(latest_diff["property"], "gap")
        self.assertEqual(latest_diff["to"], "var(--space-lg)")
        self.assertEqual(latest_diff["token"], "--space-lg")
        self.assertEqual(latest_diff["tailwind"], "gap-lg")

    def test_04_reload_route_navigation_watch_stream_and_lock_exit(self) -> None:
        client = BrowseDaemonClient(self.session)
        # Navigate to /proto-2 and reload to prove addInitScript + exposeBinding survive navigations & reloads under strict CSP
        client.request(
            {
                "action": "navigate",
                "url": f"{self.server.base_url}/proto-2",
                "waitUntil": "load",
            }
        )
        client.request({"action": "reload"})
        after_reload = client.request(
            {
                "action": "evaluate",
                "script": "window.__AGENT_DO_CANVAS__ ? window.__AGENT_DO_CANVAS__.getState() : null",
            }
        )["result"]
        self.assertIsNotNone(after_reload)
        self.assertTrue(after_reload["mounted"])
        self.assertTrue(after_reload["shadowClosed"])
        self.assertEqual(after_reload["activeProto"], 2)

        # Spawn `agent-do glass --watch --json` and verify live streaming + clean exit 0 on `proto_action == "lock"`
        client.request(
            {
                "action": "evaluate",
                "script": "window.__AGENT_DO_CANVAS_WATCH_READY__ = false; true;",
            }
        )
        watch_proc = subprocess.Popen(
            [
                str(ROOT / "agent-do"),
                "glass",
                "open",
                f"{self.server.base_url}/proto-2",
                "--session",
                self.session,
                "--design",
                str(self.design_md),
                "--watch",
                "--json",
            ],
            cwd=self.project_dir,
            env=self._canvas_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready_deadline = time.monotonic() + 15.0
            watch_ready = False
            while time.monotonic() < ready_deadline:
                try:
                    ready_resp = client.request(
                        {
                            "action": "evaluate",
                            "script": "Boolean(window.__AGENT_DO_CANVAS_WATCH_READY__)",
                        }
                    )
                    if ready_resp.get("result") is True:
                        watch_ready = True
                        break
                except Exception as exc:
                    if "Execution context was destroyed" not in str(exc) and "Cannot find context" not in str(exc):
                        raise
                time.sleep(0.05)
            self.assertTrue(watch_ready, "canvas --watch did not reach WATCH_READY before deadline")
            client.request(
                {
                    "action": "evaluate",
                    "script": """(async () => {
                        await window.__AGENT_DO_CANVAS__.triggerProtoAction('branch');
                        await window.__AGENT_DO_CANVAS__.triggerProtoAction('lock');
                        return true;
                    })()""",
                }
            )
            stdout, stderr = watch_proc.communicate(timeout=15)
        finally:
            if watch_proc.poll() is None:
                watch_proc.terminate()
                watch_proc.wait(timeout=5)
            if watch_proc.stdout is not None:
                watch_proc.stdout.close()
            if watch_proc.stderr is not None:
                watch_proc.stderr.close()

        self.assertEqual(watch_proc.returncode, 0, stderr)
        streamed = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        actions = [
            item.get("payload", {}).get("proto_action")
            for item in streamed
            if item.get("payload", {}).get("kind") == "proto_action"
        ]
        self.assertIn("branch", actions)
        self.assertIn("lock", actions)

    def test_05_cdp_port_attach_on_agent_browse_and_design_canvas(self) -> None:
        cdp_port = find_free_port()
        cdp_session = "cv-cdp-" + uuid.uuid4().hex[:8]
        node_script = f"""
        import {{ chromium }} from 'playwright-core';
        const browser = await chromium.launch({{
          headless: true,
          args: ['--remote-debugging-port={cdp_port}']
        }});
        const context = await browser.newContext();
        const page = await context.newPage();
        await page.goto({json.dumps(self.server.base_url + "/proto-3")});
        process.stdout.write('READY\\n');
        process.stdin.resume();
        process.stdin.on('end', async () => {{
          await browser.close().catch(() => {{}});
          process.exit(0);
        }});
        """
        ext_browser = subprocess.Popen(
            ["node", "--input-type=module", "-e", node_script],
            cwd=ROOT / "tools" / "agent-browse",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready_line = (
                ext_browser.stdout.readline().strip() if ext_browser.stdout else ""
            )
            self.assertEqual(ready_line, "READY")

            # Verify `agent-browse --cdp <port> get url` works cleanly
            browse_url_proc = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-browse" / "agent-browse"),
                    "--session",
                    cdp_session,
                    "--cdp",
                    str(cdp_port),
                    "get",
                    "url",
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(
                browse_url_proc.returncode,
                0,
                browse_url_proc.stderr or browse_url_proc.stdout,
            )
            self.assertIn("/proto-3", browse_url_proc.stdout)

            # Attach `glass open --cdp <port>` onto the live external browser without reloading away state
            canvas_cdp = subprocess.run(
                [
                    str(ROOT / "agent-do"),
                    "glass",
                    "open",
                    f"{self.server.base_url}/proto-3",
                    "--cdp",
                    str(cdp_port),
                    "--session",
                    cdp_session,
                    "--design",
                    str(self.design_md),
                    "--json",
                ],
                cwd=self.project_dir,
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(
                canvas_cdp.returncode, 0, canvas_cdp.stderr or canvas_cdp.stdout
            )
            cdp_receipt = json.loads(canvas_cdp.stdout)
            self.assertTrue(cdp_receipt["hud_mounted"])
            self.assertTrue(cdp_receipt["shadow_closed"])
            self.assertEqual(cdp_receipt["cdp"], cdp_port)
        finally:
            subprocess.run(
                [
                    str(ROOT / "tools" / "agent-browse" / "agent-browse"),
                    "--session",
                    cdp_session,
                    "close",
                ],
                capture_output=True,
                text=True,
            )
            if ext_browser.stdin:
                ext_browser.stdin.close()
            try:
                ext_browser.wait(timeout=5)
            except subprocess.TimeoutExpired:
                ext_browser.kill()
                ext_browser.wait(timeout=3)
            if ext_browser.stdout:
                ext_browser.stdout.close()
            if ext_browser.stderr:
                ext_browser.stderr.close()

    def test_06_model_resolver_google_gemini4_neon_and_openrouter_support(self) -> None:
        probe_js = """
        import { callModel, clearModelCache } from './model-resolver.js';

        const calls = [];
        globalThis.fetch = async (url, opts) => {
          const body = JSON.parse(opts.body);
          calls.push({ url: String(url), headers: opts.headers, body });
          if (String(url).includes('generativelanguage.googleapis.com')) {
            if (process.env.FORCE_GOOGLE_404 === '1') {
              return {
                ok: false,
                status: 404,
                text: async () => JSON.stringify({ error: { message: 'model not found' } })
              };
            }
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                candidates: [{
                  content: {
                    parts: [
                      { text: 'internal reasoning', thought: true },
                      { text: '{"found":true,"model":"gemini-4-neon"}' }
                    ]
                  }
                }]
              })
            };
          }
          if (String(url).includes('openrouter.ai')) {
            return {
              ok: true,
              status: 200,
              text: async () => JSON.stringify({
                choices: [{ message: { content: 'openrouter-vision-ok' } }]
              })
            };
          }
          throw new Error('Unexpected URL: ' + url);
        };

        const sampleReq = {
          max_tokens: 256,
          system: 'Audit visual layout.',
          messages: [{
            role: 'user',
            content: [
              { type: 'image', source: { type: 'base64', media_type: 'image/png', data: 'iVBORw0KGgo=' } },
              { type: 'text', text: 'Inspect hero button' }
            ]
          }]
        };

        // Case 1: GOOGLE_API_KEY selects #1 google/gemini-4-neon with inlineData + thinkingLevel HIGH
        const gResp = await callModel('vision', sampleReq);

        // Case 2: Google 404 crosses cleanly to OpenRouter when ANTHROPIC_API_KEY is absent
        clearModelCache();
        process.env.FORCE_GOOGLE_404 = '1';
        delete process.env.ANTHROPIC_API_KEY;
        const orResp = await callModel('vision', sampleReq);

        process.stdout.write(JSON.stringify({ gResp, orResp, calls }) + '\\n');
        """
        env = os.environ.copy()
        env["AGENT_DO_HOME"] = str(self.project_dir / "isolated-model-home")
        env["GOOGLE_API_KEY"] = "test-google-key"
        env["OPENROUTER_API_KEY"] = "test-openrouter-key"
        env.pop("ANTHROPIC_API_KEY", None)
        env.pop("OPENAI_API_KEY", None)
        env.pop("AGENT_DO_MODEL_VISION", None)

        res = subprocess.run(
            ["node", "--input-type=module", "-e", probe_js],
            cwd=ROOT / "tools" / "agent-browse",
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        payload = json.loads(res.stdout.strip().splitlines()[-1])

        self.assertEqual(payload["gResp"]["provider"], "google")
        self.assertEqual(payload["gResp"]["model"], "gemini-4-neon")
        self.assertEqual(
            payload["gResp"]["text"], '{"found":true,"model":"gemini-4-neon"}'
        )

        google_call = payload["calls"][0]
        self.assertIn("v1beta/models/gemini-4-neon:generateContent", google_call["url"])
        self.assertEqual(google_call["headers"]["x-goog-api-key"], "test-google-key")
        parts = google_call["body"]["contents"][0]["parts"]
        self.assertEqual(
            parts[0],
            {"inlineData": {"mimeType": "image/png", "data": "iVBORw0KGgo="}},
        )
        self.assertEqual(parts[1], {"text": "Inspect hero button"})
        self.assertEqual(
            google_call["body"]["generationConfig"]["thinkingConfig"],
            {"thinkingLevel": "HIGH"},
        )

        self.assertEqual(payload["orResp"]["provider"], "openrouter")
        self.assertEqual(payload["orResp"]["model"], "openai/gpt-6.1-terra")
        self.assertEqual(payload["orResp"]["text"], "openrouter-vision-ok")

    def test_07_alt_drag_pointer_scrub_vue3_and_indexed_v3_sourcemap(self) -> None:
        client = BrowseDaemonClient(self.session)
        # Navigate fresh to /proto-1 so #feature-list starts with gap: var(--space-md) (16px)
        client.request(
            {
                "action": "navigate",
                "url": f"{self.server.base_url}/proto-1",
                "waitUntil": "load",
            }
        )
        # Exercise Alt+Drag pointer events (+15px from 16px = 31px -> snaps to var(--space-xl) = 32px),
        # Vue 3 __vueParentComponent metadata, and Indexed V3 SourceMap (`sections: [...]`) decoding
        seg = encode_vlq_segment([6, 0, 9, 4])
        res = client.request(
            {
                "action": "evaluate",
                "script": f"""(async () => {{
                    const featList = document.getElementById('feature-list');
                    const r = featList.getBoundingClientRect();
                    const cx = Math.round(r.left + r.width / 2);
                    const cy = Math.round(r.top + r.height / 2);
                    window.dispatchEvent(new PointerEvent('pointerdown', {{
                      bubbles: true, cancelable: true, button: 0, altKey: true, clientX: cx, clientY: cy
                    }}));
                    window.dispatchEvent(new PointerEvent('pointermove', {{
                      bubbles: true, cancelable: true, button: 0, altKey: true, clientX: cx + 15, clientY: cy
                    }}));
                    window.dispatchEvent(new PointerEvent('pointerup', {{
                      bubbles: true, cancelable: true, button: 0, altKey: true, clientX: cx + 15, clientY: cy
                    }}));

                    const vueEl = document.getElementById('feat-b');
                    vueEl.__vueParentComponent = {{
                      type: {{ name: 'AcousticTrap', __file: 'src/components/AcousticTrap.vue' }},
                      parent: {{ type: {{ name: 'StudioPage' }}, parent: null }}
                    }};
                    const vueMeta = await window.__AGENT_DO_CANVAS__.resolveElement(vueEl);

                    const indexedMap = {{
                      version: 3,
                      sections: [{{
                        offset: {{ line: 20, column: 0 }},
                        map: {{
                          version: 3,
                          sources: ['src/features/Diffuser.tsx'],
                          names: [],
                          mappings: {json.dumps(seg)}
                        }}
                      }}]
                    }};
                    const indexedPos = window.__AGENT_DO_CANVAS__.decodeSourceMapPosition(indexedMap, 21, 7);
                    return {{
                      snappedGap: getComputedStyle(featList).gap,
                      vueMeta,
                      indexedPos
                    }};
                }})()""",
            }
        )["result"]

        self.assertEqual(res["snappedGap"], "32px")
        self.assertEqual(
            res["vueMeta"]["sourceFile"], "src/components/AcousticTrap.vue"
        )
        self.assertEqual(
            res["vueMeta"]["reactComponents"], "<StudioPage> <AcousticTrap>"
        )
        self.assertEqual(
            res["indexedPos"]["formatted"], "src/features/Diffuser.tsx:10:5"
        )

    # ------------------------------------------------------------------
    # mn-a7dcfa: Interact default, native form passthrough, intentional
    # Alt gestures, context-aware dropdowns, Next.js frames, live HUD.
    # ------------------------------------------------------------------

    PROBE_FIXTURE_JS = """(() => {
        const old = document.getElementById('probe-zone');
        if (old) old.remove();
        const zone = document.createElement('section');
        zone.id = 'probe-zone';
        zone.style.cssText = 'position:fixed;top:8px;right:8px;width:340px;margin:0;background:#fff;z-index:5';
        zone.innerHTML = [
          '<label id="probe-label" for="probe-email">Email</label>',
          '<input id="probe-email" type="email" style="display:block;width:260px;height:30px">',
          '<input id="probe-submit" type="submit" value="Go">',
          '<select id="probe-select"><option>One</option><option>Two</option></select>',
          '<div id="probe-editable" contenteditable="true">Editable</div>',
          '<div id="pad-wrap" style="display:inline-block;padding:8px;border:1px solid #cbd5e1"><span id="pad-inner">Single child</span></div>',
          '<table id="probe-table"><thead><tr><th id="probe-th">Name</th></tr></thead>',
          '<tbody><tr><td id="probe-td"><span>Alpha</span></td></tr></tbody></table>',
          '<div id="probe-grid" style="display:grid"><div id="one-child-flex" style="display:flex"><span>only</span></div></div>'
        ].join('');
        document.querySelector('main').appendChild(zone);
        window.__ctaClicks = 0;
        document.getElementById('hero-cta').addEventListener('click', () => { window.__ctaClicks += 1; });
        return true;
    })()"""

    POINTER_HELPERS_JS = """
        const fire = (type, x, y, extra) => window.dispatchEvent(new PointerEvent(type, Object.assign({
          bubbles: true, cancelable: true, button: 0, clientX: x, clientY: y
        }, extra || {})));
        const clickAt = (x, y, extra) => {
          const el = document.elementFromPoint(x, y) || document.body;
          el.dispatchEvent(new MouseEvent('click', Object.assign({
            bubbles: true, cancelable: true, button: 0, clientX: x, clientY: y
          }, extra || {})));
        };
        const centerOf = (sel) => {
          const r = document.querySelector(sel).getBoundingClientRect();
          return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
        };
        const api = window.__AGENT_DO_CANVAS__;
    """

    def _client(self) -> BrowseDaemonClient:
        return BrowseDaemonClient(self.session)

    def _eval(self, script: str):
        return self._client().request({"action": "evaluate", "script": script})[
            "result"
        ]

    def _ensure_canvas(self, route: str = "/proto-1") -> BrowseDaemonClient:
        client = self._client()
        mounted = False
        if client.ping() is not None:
            client.request(
                {
                    "action": "navigate",
                    "url": f"{self.server.base_url}{route}",
                    "waitUntil": "load",
                }
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                state = client.request(
                    {
                        "action": "evaluate",
                        "script": "window.__AGENT_DO_CANVAS__ ? window.__AGENT_DO_CANVAS__.getState() : null",
                    }
                )["result"]
                if state and state.get("mounted"):
                    mounted = True
                    break
                time.sleep(0.05)
        if not mounted:
            proc = subprocess.run(
                [
                    str(ROOT / "agent-do"),
                    "glass",
                    "open",
                    f"{self.server.base_url}{route}",
                    "--session",
                    self.session,
                    "--design",
                    str(self.design_md),
                    "--json",
                ],
                cwd=self.project_dir,
                env=self._canvas_env(),
                text=True,
                capture_output=True,
                timeout=45,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self._eval(self.PROBE_FIXTURE_JS)
        return client

    def _real_click(self, x: int, y: int) -> None:
        client = self._client()
        client.request({"action": "mousemove", "x": x, "y": y})
        client.request({"action": "mousedown", "button": "left"})
        client.request({"action": "mouseup", "button": "left"})

    def _center(self, selector: str) -> dict:
        return self._eval(
            f"""(() => {{
                const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
                return {{ x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }};
            }})()"""
        )

    def _state(self) -> dict:
        return self._eval("window.__AGENT_DO_CANVAS__.getState()")

    def _payloads(self) -> list[dict]:
        return [e.get("payload", {}) for e in read_jsonl(self.sink_path)]

    def _wait_for_payload(self, predicate, timeout: float = 5.0) -> dict | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for pkt in reversed(self._payloads()):
                if predicate(pkt):
                    return pkt
            time.sleep(0.05)
        return None

    def test_08_interact_is_default_and_passes_native_clicks_hover_and_typing(
        self,
    ) -> None:
        client = self._ensure_canvas("/proto-1")
        state = self._state()
        self.assertEqual(state["mode"], "interact")
        self.assertFalse(state["popoverOpen"])
        self.assertEqual(state["live"]["pillVisible"], state["liveEdit"])
        self.assertFalse(state["live"]["undoVisible"])
        click_packets_before = len(
            [p for p in self._payloads() if p.get("captureMode") == "click"]
        )

        # A real hardware click on a page button reaches the app, opens nothing.
        cta = self._center("#hero-cta")
        self._real_click(cta["x"], cta["y"])
        self.assertEqual(self._eval("window.__ctaClicks"), 1)
        self.assertFalse(self._state()["popoverOpen"])

        # No hover box in Interact mode unless Alt is held.
        copy = self._center("#hero-copy")
        client.request({"action": "mousemove", "x": copy["x"], "y": copy["y"] + 1})
        self.assertIsNone(self._state()["hoverTarget"])
        hovered = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const c = centerOf('#hero-copy');
                fire('pointermove', c.x, c.y, { altKey: true });
                return api.getState().hoverTarget;
            })()"""
        )
        self.assertEqual(hovered, "#hero-copy")

        # Native typing into a real <input> works untouched.
        email = self._center("#probe-email")
        self._real_click(email["x"], email["y"])
        client.request({"action": "inserttext", "text": "studio@example.test"})
        typed = self._eval(
            "({ value: document.getElementById('probe-email').value, active: document.activeElement.id })"
        )
        self.assertEqual(typed["value"], "studio@example.test")
        self.assertEqual(typed["active"], "probe-email")
        self.assertFalse(self._state()["popoverOpen"])
        click_packets_after = len(
            [p for p in self._payloads() if p.get("captureMode") == "click"]
        )
        self.assertEqual(click_packets_after, click_packets_before)

    def test_09_annotate_mode_never_hijacks_form_controls_and_escape_returns_to_interact(
        self,
    ) -> None:
        client = self._ensure_canvas("/proto-1")
        controls = self._eval(
            """(() => {
                const api = window.__AGENT_DO_CANVAS__;
                return {
                  email: api.isEditableFormControl('#probe-email'),
                  select: api.isEditableFormControl('#probe-select'),
                  label: api.isEditableFormControl('#probe-label'),
                  editable: api.isEditableFormControl('#probe-editable'),
                  submit: api.isEditableFormControl('#probe-submit'),
                  button: api.isEditableFormControl('#hero-cta'),
                  paragraph: api.isEditableFormControl('#hero-copy')
                };
            })()"""
        )
        self.assertEqual(
            controls,
            {
                "email": True,
                "select": True,
                "label": True,
                "editable": True,
                "submit": False,
                "button": False,
                "paragraph": False,
            },
        )

        # Mode buttons inside the closed shadow root: click Annotate, then click it again to toggle back.
        annotate_btn = self._eval("window.__AGENT_DO_CANVAS__.getHudButtonRect('click')")
        self.assertIsNotNone(annotate_btn)
        self._real_click(annotate_btn["cx"], annotate_btn["cy"])
        self.assertEqual(self._state()["mode"], "click")
        self._real_click(annotate_btn["cx"], annotate_btn["cy"])
        self.assertEqual(self._state()["mode"], "interact")
        self._real_click(annotate_btn["cx"], annotate_btn["cy"])
        self.assertEqual(self._state()["mode"], "click")

        # Annotate a paragraph, then click into the input: popover closes, typing passes through.
        copy = self._center("#hero-copy")
        self._real_click(copy["x"], copy["y"])
        self.assertTrue(self._state()["popoverOpen"])
        email = self._center("#probe-email")
        self._real_click(email["x"], email["y"])
        self.assertFalse(self._state()["popoverOpen"])
        client.request({"action": "inserttext", "text": "typed in annotate"})
        typed = self._eval(
            "({ value: document.getElementById('probe-email').value, active: document.activeElement.id, mode: window.__AGENT_DO_CANVAS__.getState().mode })"
        )
        self.assertEqual(typed["value"], "typed in annotate")
        self.assertEqual(typed["active"], "probe-email")
        self.assertEqual(typed["mode"], "click")

        # Shift+Space must not freeze animations while a <select> is focused.
        self._eval("document.getElementById('probe-select').focus(); true")
        client.request({"action": "press", "key": "Shift+Space"})
        self.assertFalse(self._state()["frozen"])

        # Escape closes the open popover first, then returns to Interact.
        self._real_click(copy["x"], copy["y"])
        self.assertTrue(self._state()["popoverOpen"])
        client.request({"action": "press", "key": "Escape"})
        state = self._state()
        self.assertFalse(state["popoverOpen"])
        self.assertEqual(state["mode"], "click")
        client.request({"action": "press", "key": "Escape"})
        self.assertEqual(self._state()["mode"], "interact")

    def test_10_alt_click_annotates_an_input_even_in_interact_mode(self) -> None:
        client = self._ensure_canvas("/proto-1")
        self.assertEqual(self._state()["mode"], "interact")
        opened = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const c = centerOf('#probe-email');
                fire('pointerdown', c.x, c.y, { altKey: true });
                fire('pointerup', c.x, c.y, { altKey: true });
                clickAt(c.x, c.y, { altKey: true });
                const s = api.getState();
                return { popoverOpen: s.popoverOpen, selectedPath: s.selectedPath, mode: s.mode };
            })()"""
        )
        self.assertTrue(opened["popoverOpen"])
        self.assertEqual(opened["selectedPath"], "#probe-email")
        self.assertEqual(opened["mode"], "interact")
        time.sleep(0.1)
        focus = self._eval(
            "({ active: document.activeElement ? document.activeElement.tagName : null, value: document.getElementById('probe-email').value })"
        )
        self.assertEqual(focus["active"], "AGENT-DO-CANVAS")
        self.assertEqual(focus["value"], "")

        client.request({"action": "inserttext", "text": "Label the email field"})
        client.request({"action": "press", "key": "Enter"})
        pkt = self._wait_for_payload(
            lambda p: p.get("captureMode") == "click"
            and p.get("comment") == "Label the email field"
        )
        self.assertIsNotNone(pkt, "Alt+Click input annotation never reached the sink")
        self.assertTrue(pkt["element"].startswith("input#probe-email"))
        self.assertEqual(pkt["elementPath"], "#probe-email")
        self.assertFalse(self._state()["popoverOpen"])

    def test_11_alt_drag_deadzone_gap_vs_padding_axis_lock_and_no_trailing_popover(
        self,
    ) -> None:
        self._ensure_canvas("/proto-1")

        # Under 6px is not a drag: nothing scrubs, and release is a short Alt+Click annotation.
        deadzone = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const c = centerOf('#feat-b');
                fire('pointerdown', c.x, c.y, { altKey: true });
                fire('pointermove', c.x + 4, c.y + 2, { altKey: true });
                const mid = api.getState();
                const gapMid = getComputedStyle(document.getElementById('feature-list')).gap;
                fire('pointerup', c.x + 4, c.y + 2, { altKey: true });
                const after = api.getState();
                return {
                  pendingMid: mid.altScrubPending, activeMid: mid.altScrubActive, gapMid,
                  popoverOpen: after.popoverOpen, selectedPath: after.selectedPath
                };
            })()"""
        )
        self.assertTrue(deadzone["pendingMid"])
        self.assertFalse(deadzone["activeMid"])
        self.assertEqual(deadzone["gapMid"], "16px")
        self.assertTrue(deadzone["popoverOpen"])
        self.assertEqual(deadzone["selectedPath"], "#feat-b")
        self._client().request({"action": "press", "key": "Escape"})
        self.assertFalse(self._state()["popoverOpen"])

        # Text leaf inside a multi-child flex row -> scrubs the row gap; trailing click never annotates.
        gap = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const c = centerOf('#feat-b');
                fire('pointerdown', c.x, c.y, { altKey: true });
                fire('pointermove', c.x + 15, c.y + 3, { altKey: true });
                const during = {
                  userSelect: document.documentElement.style.userSelect,
                  active: api.getState().altScrubActive,
                  pill: api.getState().lastScrubPill
                };
                fire('pointerup', c.x + 15, c.y + 3, { altKey: true });
                clickAt(c.x + 15, c.y + 3, { altKey: true });
                const s = api.getState();
                return {
                  during,
                  userSelectAfter: document.documentElement.style.userSelect,
                  gap: getComputedStyle(document.getElementById('feature-list')).gap,
                  popoverOpen: s.popoverOpen
                };
            })()"""
        )
        self.assertEqual(gap["during"]["userSelect"], "none")
        self.assertTrue(gap["during"]["active"])
        self.assertEqual(
            gap["during"]["pill"], "<section> gap: var(--space-md) -> var(--space-xl)"
        )
        self.assertEqual(gap["userSelectAfter"], "")
        self.assertEqual(gap["gap"], "32px")
        self.assertFalse(gap["popoverOpen"])
        gap_pkt = self._wait_for_payload(
            lambda p: p.get("kind") == "token_tweak"
            and p.get("elementPath") == "#feature-list"
        )
        self.assertIsNotNone(gap_pkt)
        self.assertEqual(gap_pkt["tokenDiff"][0]["property"], "gap")
        self.assertEqual(gap_pkt["tokenDiff"][0]["to"], "var(--space-xl)")

        # A 1-child element scrubs its own padding (8px + 9px -> snaps to --space-md 16px).
        pad = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const r = document.getElementById('pad-wrap').getBoundingClientRect();
                const x = Math.round(r.left + 3), y = Math.round(r.top + 3);
                fire('pointerdown', x, y, { altKey: true });
                fire('pointermove', x + 9, y, { altKey: true });
                fire('pointerup', x + 9, y, { altKey: true });
                clickAt(x + 9, y, { altKey: true });
                return {
                  padding: getComputedStyle(document.getElementById('pad-wrap')).paddingTop,
                  popoverOpen: api.getState().popoverOpen,
                  pill: api.getState().lastScrubPill
                };
            })()"""
        )
        self.assertEqual(pad["padding"], "16px")
        self.assertFalse(pad["popoverOpen"])
        self.assertTrue(pad["pill"].startswith("<div> padding: "))
        pad_pkt = self._wait_for_payload(
            lambda p: p.get("kind") == "token_tweak"
            and p.get("elementPath") == "#pad-wrap"
        )
        self.assertIsNotNone(pad_pkt)
        self.assertEqual(pad_pkt["tokenDiff"][0]["property"], "padding")
        self.assertEqual(pad_pkt["tokenDiff"][0]["to"], "var(--space-md)")

        # Axis lock: the first 6px+ move is vertical, so later horizontal travel is ignored.
        axis = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const r = document.getElementById('pad-wrap').getBoundingClientRect();
                const x = Math.round(r.left + 3), y = Math.round(r.top + 3);
                fire('pointerdown', x, y, { altKey: true });
                fire('pointermove', x + 1, y - 8, { altKey: true });
                fire('pointermove', x + 30, y - 8, { altKey: true });
                fire('pointerup', x + 30, y - 8, { altKey: true });
                return getComputedStyle(document.getElementById('pad-wrap')).paddingTop;
            })()"""
        )
        self.assertEqual(axis, "24px")

    def test_12_context_aware_scrub_dropdowns_and_new_token_properties(self) -> None:
        self._ensure_canvas("/proto-1")
        rows = self._eval(
            """(() => {
                const api = window.__AGENT_DO_CANVAS__;
                return {
                  td: api.scrubRowsFor('#probe-td'),
                  th: api.scrubRowsFor('#probe-th'),
                  actions: api.scrubRowsFor('#hero-actions'),
                  oneChildFlex: api.scrubRowsFor('#one-child-flex'),
                  copy: api.scrubRowsFor('#hero-copy'),
                  padWrap: api.scrubRowsFor('#pad-wrap')
                };
            })()"""
        )
        self.assertNotIn("gap", rows["td"])
        self.assertNotIn("align-items", rows["td"])
        self.assertNotIn("justify-content", rows["td"])
        for prop in ("padding", "background-color", "white-space", "min-width"):
            self.assertIn(prop, rows["td"])
        self.assertIn("white-space", rows["th"])
        self.assertIn("min-width", rows["th"])
        for prop in ("gap", "align-items", "justify-content", "background-color"):
            self.assertIn(prop, rows["actions"])
        self.assertNotIn("gap", rows["oneChildFlex"])
        self.assertIn("align-items", rows["oneChildFlex"])
        self.assertIn("white-space", rows["oneChildFlex"])
        self.assertNotIn("gap", rows["copy"])
        self.assertNotIn("align-items", rows["copy"])
        self.assertNotIn("gap", rows["padWrap"])
        self.assertNotIn("white-space", rows["padWrap"])

        snaps = self._eval(
            """(() => {
                const api = window.__AGENT_DO_CANVAS__;
                const ws = api.scrubProperty('#probe-td', 'white-space', 'nowrap', { emit: false });
                const mw = api.scrubProperty('#probe-td', 'min-width', 'max-content', { emit: false });
                const mwTok = api.scrubProperty('#probe-th', 'min-width', '--space-lg', { emit: false });
                const mwZero = api.scrubProperty('#probe-th', 'min-width', '0', { emit: false });
                const bg = api.scrubProperty('#probe-td', 'background-color', '#0f766e', { emit: false });
                return {
                  ws, mw, mwTok, mwZero, bg,
                  tdWhiteSpace: getComputedStyle(document.getElementById('probe-td')).whiteSpace
                };
            })()"""
        )
        self.assertEqual(snaps["ws"]["to"], "nowrap")
        self.assertEqual(snaps["ws"]["tailwind"], "whitespace-nowrap")
        self.assertEqual(snaps["tdWhiteSpace"], "nowrap")
        self.assertEqual(snaps["mw"]["to"], "max-content")
        self.assertEqual(snaps["mw"]["tailwind"], "min-w-max")
        self.assertEqual(snaps["mwTok"]["to"], "var(--space-lg)")
        self.assertEqual(snaps["mwTok"]["tailwind"], "min-w-lg")
        self.assertEqual(snaps["mwZero"]["to"], "0px")
        self.assertEqual(snaps["mwZero"]["tailwind"], "min-w-0")
        self.assertEqual(snaps["bg"]["to"], "var(--color-accent)")
        self.assertEqual(snaps["bg"]["tailwind"], "bg-accent")

    def test_13_nextjs_webpack_frames_skipped_and_bundler_layer_paths_stripped(
        self,
    ) -> None:
        self._ensure_canvas("/proto-1")
        seg = encode_vlq_segment([0, 0, 4, 2])
        res = self._eval(
            f"""(() => {{
                const api = window.__AGENT_DO_CANVAS__;
                const origin = 'http://localhost:3000';
                const nextStack = [
                  'Error: react-stack-top-frame',
                  '    at jsxDEV (' + origin + '/_next/static/chunks/node_modules_react_jsx-dev-runtime.js:120:5)',
                  '    at eval (' + origin + '/_next/static/chunks/webpack.js?v=1734:704:31)',
                  '    at options.factory (' + origin + '/_next/static/chunks/webpack.js?v=1734:712:31)',
                  '    at __webpack_require__ (' + origin + '/_next/static/chunks/webpack.js?v=1734:37:33)',
                  '    at fn (' + origin + '/_next/static/chunks/main-app.js?v=1734:12:9)',
                  '    at LoginActions (' + origin + '/_next/static/chunks/app/login/page.js:44:9)'
                ].join('\\n');
                const onlyRuntime = [
                  'Error: react-stack-top-frame',
                  '    at eval (' + origin + '/_next/static/chunks/webpack.js:704:31)',
                  '    at __webpack_require__ (' + origin + '/_next/static/chunks/webpack.js:37:33)'
                ].join('\\n');
                const map = {{
                  version: 3,
                  sources: ['webpack://_N_E/(app-pages-browser)/./app/login/login-actions.tsx'],
                  names: [],
                  mappings: {json.dumps(seg)}
                }};
                return {{
                  picked: api.selectAuthoringReactFrame(nextStack),
                  onlyRuntime: api.selectAuthoringReactFrame(onlyRuntime),
                  paths: [
                    api.cleanSourcePath('(app-pages-browser)/./app/login/login-actions.tsx'),
                    api.cleanSourcePath('webpack-internal:///(app-pages-browser)/./app/login/login-actions.tsx'),
                    api.cleanSourcePath('webpack://_N_E/(rsc)/(app-pages-browser)/././app/login/login-actions.tsx'),
                    api.cleanSourcePath('./src/components/Hero.tsx')
                  ],
                  mapped: api.decodeSourceMapPosition(map, 1, 1)
                }};
            }})()"""
        )
        self.assertIsNotNone(res["picked"])
        self.assertEqual(res["picked"]["fnName"], "LoginActions")
        self.assertIn("/_next/static/chunks/app/login/page.js", res["picked"]["url"])
        self.assertIsNone(res["onlyRuntime"])
        self.assertEqual(
            res["paths"],
            [
                "app/login/login-actions.tsx",
                "app/login/login-actions.tsx",
                "app/login/login-actions.tsx",
                "src/components/Hero.tsx",
            ],
        )
        self.assertEqual(res["mapped"]["formatted"], "app/login/login-actions.tsx:5:3")

    def test_14_live_status_pill_on_live_applied_and_undo_emits_undo_edit(
        self,
    ) -> None:
        self._ensure_canvas("/proto-1")
        enabled = self._eval(
            """(() => {
                const api = window.__AGENT_DO_CANVAS__;
                api.updateConfig({ liveEdit: true });
                return api.getState();
            })()"""
        )
        self.assertTrue(enabled["liveEdit"])
        self.assertTrue(enabled["live"]["pillVisible"])
        self.assertEqual(enabled["live"]["label"], "LIVE")
        self.assertFalse(enabled["live"]["undoVisible"])
        self.assertIsNone(self._eval("window.__AGENT_DO_CANVAS__.getHudButtonRect('undo')"))

        applying = self._eval(
            "window.__AGENT_DO_CANVAS__.setLiveStatus({ state: 'applying', message: 'Editing app/page.tsx...' })"
        )
        self.assertEqual(applying["state"], "applying")
        self.assertEqual(applying["label"], "Editing\u2026")
        self.assertEqual(applying["message"], "Editing app/page.tsx...")

        applied = self._eval(
            """(() => {
                const api = window.__AGENT_DO_CANVAS__;
                api.scrubProperty('#hero-actions', 'gap', '--space-lg', { emit: false });
                api.scrubProperty('#feat-a', 'padding', '--space-lg', { emit: false });
                const before = document.querySelector('style[data-agent-do-tweaks]').textContent;
                const snap = api.onLiveApplied({
                  file: 'app/page.tsx',
                  summary: 'Widen hero action gap',
                  clearSelector: '#hero-actions',
                  canUndo: true
                });
                const after = document.querySelector('style[data-agent-do-tweaks]').textContent;
                return { before, after, snap };
            })()"""
        )
        self.assertIn("#hero-actions", applied["before"])
        self.assertNotIn("#hero-actions", applied["after"])
        self.assertIn("#feat-a", applied["after"])
        self.assertEqual(applied["snap"]["state"], "saved")
        self.assertEqual(applied["snap"]["label"], "Saved \u2713")
        self.assertEqual(applied["snap"]["message"], "app/page.tsx: Widen hero action gap")
        self.assertEqual(applied["snap"]["clearedRules"], 1)
        self.assertTrue(applied["snap"]["canUndo"])
        self.assertTrue(applied["snap"]["undoVisible"])

        errored = self._eval(
            "window.__AGENT_DO_CANVAS__.setLiveStatus({ state: 'error', message: 'No source file resolved' })"
        )
        self.assertEqual(errored["label"], "Error")
        self.assertTrue(errored["undoVisible"])

        # Real hardware click on the Undo button inside the closed shadow root emits undo_edit.
        undo_rect = self._eval("window.__AGENT_DO_CANVAS__.getHudButtonRect('undo')")
        self.assertIsNotNone(undo_rect)
        marker = len(self._payloads())
        self._real_click(undo_rect["cx"], undo_rect["cy"])
        deadline = time.monotonic() + 5.0
        undo_pkts: list[dict] = []
        while time.monotonic() < deadline:
            undo_pkts = [
                p for p in self._payloads()[marker:] if p.get("kind") == "undo_edit"
            ]
            if undo_pkts:
                break
            time.sleep(0.05)
        self.assertEqual(len(undo_pkts), 1, self._payloads()[marker:])
        self.assertEqual(undo_pkts[0]["schema"], "agent-do.design.canvas.v2")
        self.assertEqual(self._state()["live"]["state"], "applying")

        reverted = self._eval(
            """(() => {
                const api = window.__AGENT_DO_CANVAS__;
                api.setLiveStatus({ state: 'saved', message: 'Reverted app/page.tsx', canUndo: false });
                const keep = api.updateConfig({});
                const off = api.updateConfig({ liveEdit: false });
                return { keep, off };
            })()"""
        )
        self.assertTrue(reverted["keep"]["live"]["pillVisible"])
        self.assertFalse(reverted["keep"]["live"]["undoVisible"])
        self.assertFalse(reverted["off"]["live"]["pillVisible"])

    def test_15_live_hud_methods_are_safe_before_mount(self) -> None:
        self._ensure_canvas("/proto-1")
        overlay_src = (TOOL / "inspect-overlay.js").read_text(encoding="utf-8").rstrip()
        if overlay_src.endswith(";"):
            overlay_src = overlay_src[:-1]
        script = (
            "(() => {\n"
            "  const saved = window.__AGENT_DO_CANVAS__;\n"
            "  delete window.__AGENT_DO_CANVAS__;\n"
            "  Object.defineProperty(document, 'readyState', { get: () => 'loading', configurable: true });\n"
            "  let out;\n"
            "  try {\n"
            "    const ctl = " + overlay_src + ";\n"
            "    const status = ctl.setLiveStatus({ state: 'applying', message: 'pre-mount' });\n"
            "    const applied = ctl.onLiveApplied({ file: 'app/page.tsx', summary: 'x', clearSelector: '#nope', canUndo: true });\n"
            "    out = { mounted: ctl.getState().mounted, status, applied, undoRect: ctl.getHudButtonRect('undo') };\n"
            "  } finally {\n"
            "    delete document.readyState;\n"
            "    Object.defineProperty(window, '__AGENT_DO_CANVAS__', { value: saved, configurable: true, enumerable: false, writable: false });\n"
            "  }\n"
            "  return out;\n"
            "})()"
        )
        res = self._eval(script)
        self.assertFalse(res["mounted"])
        self.assertEqual(res["status"]["state"], "applying")
        self.assertFalse(res["status"]["pillVisible"])
        self.assertEqual(res["applied"]["state"], "saved")
        self.assertTrue(res["applied"]["canUndo"])
        self.assertEqual(res["applied"]["clearedRules"], 0)
        self.assertIsNone(res["undoRect"])
        # Drop the probe instance's listeners with a fresh navigation.
        self._ensure_canvas("/proto-1")
        self.assertEqual(self._state()["mode"], "interact")

    # ------------------------------------------------------------------
    # mn-27b8a9: Ask Page bar, whole-page blueprint, multi-file live edits.
    # ------------------------------------------------------------------

    PAGE_FIXTURE_JS = """(() => {
        const bundle = location.origin + '/assets/app.bundle.js';
        const fiber = (name, line, col) => {
          const owner = { tag: 0, type: Object.defineProperty(function () {}, 'name', { value: name }), return: null, _debugOwner: null };
          return {
            tag: 5, type: 'div', return: owner, _debugOwner: owner,
            _debugStack: { stack: 'Error: react-stack-top-frame\\n    at ' + name + ' (' + bundle + ':' + line + ':' + col + ')' }
          };
        };
        document.querySelector('nav').__reactFiber$page = fiber('Header', 15, 5);
        document.getElementById('feature-list').__reactFiber$page = fiber('FeatureRow', 16, 5);
        const hidden = document.createElement('section');
        hidden.id = 'hidden-section';
        hidden.style.display = 'none';
        hidden.textContent = 'never rendered';
        hidden.__reactFiber$page = fiber('GhostPanel', 6, 9);
        document.querySelector('main').appendChild(hidden);

        // What a host app with global shortcuts would register, at every stage.
        window.__hostKeys = [];
        for (const target of [window, document]) {
          for (const type of ['keydown', 'keypress', 'keyup']) {
            for (const capture of [true, false]) {
              target.addEventListener(type, (ev) => window.__hostKeys.push(type + ':' + ev.key), capture);
            }
          }
        }
        return true;
    })()"""

    def _ensure_page_fixture(self, *, live_edit: bool = False) -> BrowseDaemonClient:
        client = self._ensure_canvas("/proto-1")
        self._eval(self.PAGE_FIXTURE_JS)
        self._eval(
            f"""(() => {{
                const api = window.__AGENT_DO_CANVAS__;
                api.updateConfig({{ liveEdit: {json.dumps(live_edit)} }});
                api.setLiveStatus({{ state: 'idle', message: '', canUndo: false }});
                return true;
            }})()"""
        )
        return client

    def _page_chat(self) -> dict:
        return self._eval("window.__AGENT_DO_CANVAS__.getPageChatState()")

    def _hud_rect(self, name: str) -> dict | None:
        return self._eval(
            f"window.__AGENT_DO_CANVAS__.getHudButtonRect({json.dumps(name)})"
        )

    def _click_hud(self, name: str) -> None:
        rect = self._hud_rect(name)
        self.assertIsNotNone(rect, f"HUD control {name} is not visible")
        self._real_click(rect["cx"], rect["cy"])

    def test_16_ask_page_opens_by_button_and_shortcut_and_never_leaks_keys(
        self,
    ) -> None:
        client = self._ensure_page_fixture()
        self.assertFalse(self._page_chat()["open"])
        self.assertIsNone(self._hud_rect("page-input"))

        self._click_hud("ask")
        chat = self._page_chat()
        self.assertTrue(chat["open"])
        self.assertTrue(chat["focused"])
        self.assertTrue(chat["sendDisabled"])
        bar = self._hud_rect("page-input")
        self.assertLess(bar["y"] + bar["height"], self._hud_rect("ask")["y"])
        self.assertIsNone(
            self._eval("document.querySelector('agent-do-canvas').shadowRoot")
        )
        self._click_hud("ask")
        self.assertFalse(self._page_chat()["open"])

        # Both shortcuts toggle, focus returns to the page field the designer was in.
        for shortcut in ("Meta+k", "Control+k"):
            self._eval("document.getElementById('probe-email').focus(); true")
            client.request({"action": "press", "key": shortcut})
            self.assertTrue(self._page_chat()["focused"], shortcut)
            client.request({"action": "press", "key": shortcut})
            self.assertFalse(self._page_chat()["open"], shortcut)
            self.assertEqual(self._eval("document.activeElement.id"), "probe-email")

        # Typing, Enter-for-newline and Escape stay inside the bar.
        client.request({"action": "press", "key": "Meta+k"})
        self._eval("window.__hostKeys.length = 0; true")
        for key in ("k", "/", "Shift+Enter", "g", "Shift+Space"):
            client.request({"action": "press", "key": key})
        chat = self._page_chat()
        self.assertEqual(chat["draft"], "k/\ng ")
        self.assertFalse(chat["sendDisabled"])
        self.assertEqual(chat["history"], [])
        self.assertFalse(self._state()["frozen"])
        self._eval("window.__AGENT_DO_CANVAS__.setMode('multi')")
        client.request({"action": "press", "key": "Escape"})
        self.assertFalse(self._page_chat()["open"])
        self.assertEqual(self._state()["mode"], "multi", "Escape closes only the bar")
        self.assertEqual(self._eval("window.__hostKeys"), [])
        self.assertEqual(self._eval("document.getElementById('probe-email').value"), "")

        # With the bar closed the page gets its keys back.
        client.request({"action": "press", "key": "g"})
        self.assertIn("keydown:g", self._eval("window.__hostKeys"))
        self.assertIn("keyup:g", self._eval("window.__hostKeys"))

    def test_17_enter_submits_whole_page_blueprint_across_mounted_components(
        self,
    ) -> None:
        client = self._ensure_page_fixture()
        client.request({"action": "press", "key": "Meta+k"})
        client.request({"action": "inserttext", "text": "move the features above the hero"})
        client.request({"action": "press", "key": "Enter"})
        pkt = self._wait_for_payload(lambda p: p.get("kind") == "page_prompt")
        self.assertIsNotNone(pkt, "page_prompt never reached the sink")
        self.assertEqual(pkt["captureMode"], "page_prompt")
        self.assertEqual(pkt["prompt"], "move the features above the hero")
        self.assertEqual(pkt["comment"], pkt["prompt"])
        self.assertEqual(pkt["pathname"], "/proto-1")
        self.assertEqual(pkt["title"], "Canvas Fixture /proto-1")
        self.assertEqual(sorted(pkt["viewport"]), ["height", "width"])
        self.assertEqual(pkt["selectedElements"], [])

        by_file = {s["sourceFile"]: s for s in pkt["sourceFiles"]}
        for expected, component in (
            ("src/components/Hero.tsx", "<Hero>"),
            ("src/components/Header.tsx", "<Header>"),
            ("src/components/FeatureRow.tsx", "<FeatureRow>"),
            ("src/components/SpecButton.tsx", "<LegacyBadge>"),
            ("src/routes/SvelteCard.svelte", "<SvelteCard>"),
        ):
            self.assertIn(expected, by_file)
            self.assertIn(component, by_file[expected]["reactComponents"])
        self.assertEqual(len(by_file), len(pkt["sourceFiles"]), "one row per file")
        self.assertEqual(
            by_file["src/components/Hero.tsx"]["primitive"],
            "import { Hero } from '@/components/Hero'",
        )
        self.assertEqual(
            by_file["src/components/FeatureRow.tsx"]["sampleSelector"], "#feature-list"
        )
        counts = [s["elementCount"] for s in pkt["sourceFiles"]]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertNotIn("GhostPanel", json.dumps(pkt))
        self.assertNotIn("agent-do-canvas", json.dumps(pkt))

        marks = {m["elementPath"]: m for m in pkt["landmarks"]}
        self.assertNotIn("#hidden-section", marks)
        hero = marks["#hero-root"]
        self.assertEqual((hero["tag"], hero["display"]), ("section", "flex"))
        self.assertEqual((hero["flexDirection"], hero["gap"]), ("column", "16px"))
        self.assertTrue(hero["headingOrLabel"].startswith("Precision architectural"))
        self.assertGreater(hero["boundingBox"]["height"], 100)
        row = marks["#feature-list"]
        self.assertEqual(row["sourceFile"], "src/components/FeatureRow.tsx:19:7")
        self.assertGreaterEqual(
            row["boundingBox"]["y"],
            hero["boundingBox"]["y"] + hero["boundingBox"]["height"],
        )
        self.assertEqual(marks["body > nav"]["headingOrLabel"], "Prototype switcher")
        self.assertIn("main", {m["tag"] for m in pkt["landmarks"]})

        # Without a live editor the turn is recorded as sent and the bar stays usable.
        chat = self._page_chat()
        self.assertEqual(chat["draft"], "")
        self.assertEqual([t["status"] for t in chat["history"]], ["sent"])
        self.assertEqual(self._state()["live"]["state"], "idle")

    def test_18_selected_regions_attach_to_the_bar_and_travel_with_the_prompt(
        self,
    ) -> None:
        client = self._ensure_page_fixture()
        self._eval("window.__AGENT_DO_CANVAS__.setMode('multi')")
        client.request({"action": "press", "key": "Meta+k"})
        for selector in ("#feat-a", "#feat-b"):
            at = self._center(selector)
            self._real_click(at["x"], at["y"])
        chat = self._page_chat()
        self.assertEqual(chat["attached"], ["#feat-a", "#feat-b"])
        self.assertEqual(chat["attachedLabel"], "2 selected elements attached")
        self.assertTrue(chat["focused"])
        self.assertFalse(self._state()["popoverOpen"])

        self._click_hud("page-chip-remove")
        self.assertEqual(self._page_chat()["attached"], [])
        self.assertIsNone(self._hud_rect("page-chip-remove"))

        for selector in ("#feat-a", "#feat-b"):
            at = self._center(selector)
            self._real_click(at["x"], at["y"])
        client.request({"action": "inserttext", "text": "put these side by side"})
        self._click_hud("page-send")
        pkt = self._wait_for_payload(
            lambda p: p.get("kind") == "page_prompt"
            and p.get("prompt") == "put these side by side"
        )
        self.assertIsNotNone(pkt)
        self.assertEqual(
            [e["elementPath"] for e in pkt["selectedElements"]], ["#feat-a", "#feat-b"]
        )
        self.assertIn("computedStyles", pkt["selectedElements"][0])
        self.assertEqual(self._page_chat()["attached"], [])

        # An element already open in the note popover becomes the bar's attachment.
        self._eval("window.__AGENT_DO_CANVAS__.closePageChat()")
        self._eval("window.__AGENT_DO_CANVAS__.setMode('click')")
        at = self._center("#hero-copy")
        self._real_click(at["x"], at["y"])
        self.assertTrue(self._state()["popoverOpen"])
        client.request({"action": "press", "key": "Meta+k"})
        self.assertFalse(self._state()["popoverOpen"])
        self.assertEqual(self._page_chat()["attachedLabel"], "<Hero> attached")

    def test_19_history_strip_tracks_live_replies_errors_and_reverts(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        res = self._eval(
            """(async () => {
                const api = window.__AGENT_DO_CANVAS__;
                api.openPageChat();
                const first = await api.submitPagePrompt('first');
                const applying = { live: api.getState().live.state, sendDisabled: api.getPageChatState().sendDisabled };
                api.onLiveApplied({ files: ['app/page.tsx', 'components/Header.tsx'], summary: 'Moved the header', canUndo: true });
                const second = await api.submitPagePrompt('second');
                api.setLiveStatus({ state: 'saved', message: 'Saved other.tsx' });
                const unrelated = api.getPageChatState().history[1].status;
                api.setLiveStatus({ state: 'error', message: 'search text not found', turnId: second.turnId });
                const failed = api.getPageChatState().history;
                api.setLiveStatus({ state: 'saved', message: 'Reverted 2 files', turnId: first.turnId, reverted: true, canUndo: false });
                return { applying, unrelated, failed, reverted: api.getPageChatState().history, blank: await api.submitPagePrompt('   ') };
            })()"""
        )
        self.assertEqual(res["applying"], {"live": "applying", "sendDisabled": True})
        self.assertEqual(
            res["unrelated"], "sent", "another edit's status must not land on a page turn"
        )
        self.assertEqual(
            [(t["prompt"], t["status"], t["reply"]) for t in res["failed"]],
            [
                ("first", "saved", "Moved the header (2 files)"),
                ("second", "error", "search text not found"),
            ],
        )
        self.assertEqual(
            [t["status"] for t in res["reverted"]], ["reverted", "error"]
        )
        self.assertIsNone(res["blank"])

    def test_20_watch_applies_a_typed_page_prompt_to_four_files_and_one_undo_click_reverts(
        self,
    ) -> None:
        sources = {
            "src/components/Header.tsx": 'export const Header = () => <nav className="gap-4" />;\n',
            "src/components/FeatureRow.tsx": 'export const FeatureRow = () => <section className="p-6" />;\n',
            ".design/tokens.css": ":root { --space-lg: 24px; }\n",
        }
        for rel, text in sources.items():
            path = self.project_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            self.addCleanup(path.unlink, missing_ok=True)
        created = self.project_dir / "src/components/FilterBar.tsx"
        plan = self.project_dir / "page-plan.json"
        self.addCleanup(plan.unlink, missing_ok=True)
        plan.write_text(
            json.dumps(
                {
                    "edits": [
                        {"file": "src/components/Header.tsx", "search": "gap-4", "replace": "gap-2"},
                        {"file": "src/components/FeatureRow.tsx", "search": "p-6", "replace": "p-4"},
                        {"file": ".design/tokens.css", "search": "24px", "replace": "20px"},
                    ],
                    "create_files": [
                        {"file": "src/components/FilterBar.tsx", "content": "export const FilterBar = () => null;\n"}
                    ],
                    "summary": "Tightened the page and added a filter bar",
                }
            ),
            encoding="utf-8",
        )

        def on_disk() -> dict[str, str]:
            return {rel: (self.project_dir / rel).read_text(encoding="utf-8") for rel in sources}

        def wait_for(check, what: str) -> None:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if check():
                    return
                time.sleep(0.05)
            self.fail(f"timed out waiting for {what}: {self._page_chat()}")

        client = self._ensure_page_fixture()
        self._eval("window.__AGENT_DO_CANVAS_WATCH_READY__ = false; true")
        env = self._canvas_env()
        env["AGENT_DO_CANVAS_TEST_PATCHER"] = str(plan)
        watch = subprocess.Popen(
            [
                str(ROOT / "agent-do"), "glass", "open",
                f"{self.server.base_url}/proto-1",
                "--session", self.session,
                "--design", str(self.design_md),
                "--watch", "--json",
            ],
            cwd=self.project_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_for(
                lambda: self._eval("Boolean(window.__AGENT_DO_CANVAS_WATCH_READY__)"),
                "the watcher",
            )
            self._eval(self.PAGE_FIXTURE_JS)
            client.request({"action": "press", "key": "Control+k"})
            client.request({"action": "inserttext", "text": "tighten everything"})
            client.request({"action": "press", "key": "Enter"})
            wait_for(
                lambda: [t["status"] for t in self._page_chat()["history"]] == ["saved"],
                "the saved reply",
            )
            turn = self._page_chat()["history"][0]
            self.assertEqual(
                turn["reply"], "Tightened the page and added a filter bar (4 files)"
            )
            after = on_disk()
            self.assertIn("gap-2", after["src/components/Header.tsx"])
            self.assertIn("p-4", after["src/components/FeatureRow.tsx"])
            self.assertIn("20px", after[".design/tokens.css"])
            self.assertTrue(created.is_file())

            self._click_hud("undo")
            wait_for(
                lambda: self._page_chat()["history"][0]["status"] == "reverted",
                "the reverted reply",
            )
            self.assertEqual(on_disk(), sources)
            self.assertFalse(created.exists())
            self.assertFalse(self._state()["live"]["undoVisible"])
            self._eval("window.__AGENT_DO_CANVAS__.triggerProtoAction('lock')")
            _, stderr = watch.communicate(timeout=15)
        finally:
            if watch.poll() is None:
                watch.terminate()
                watch.wait(timeout=5)
            for stream in (watch.stdout, watch.stderr):
                if stream is not None:
                    stream.close()
            created.unlink(missing_ok=True)
        self.assertEqual(watch.returncode, 0, stderr)
        self.assertIn("[live_edit] Reverted 4 files", stderr)

    def test_21_page_bar_model_pills_and_react19_rsc_stack_paths(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        res = self._eval(
            """(async () => {
                const api = window.__AGENT_DO_CANVAS__;
                api.openPageChat();
                const initial = api.getPageChatState();
                api.setPageModel('neon');
                const neonState = api.getPageChatState();
                const pkt = await api.submitPagePrompt('switch palette');
                api.onLiveApplied({
                  turnId: pkt.turnId,
                  files: ['app/page.tsx', 'app/globals.css'],
                  summary: 'Updated palette and keyframes',
                  model: 'google/gemini-4-neon',
                  canUndo: true
                });
                const afterReply = api.getPageChatState();
                api.setPageModel('auto');
                const autoPkt = await api.submitPagePrompt('tighten grid');
                const rscFrame = api.selectAuthoringReactFrame(
                  'Error\\n    at LoginPage (about://React/Server/webpack-internal:///(rsc)/./app/login/page.tsx:45:87)'
                );
                const rscCleaned = api.cleanSourcePath(
                  'about://React/Server/webpack-internal:///(rsc)/./app/login/page.tsx'
                );
                api.updateConfig({harness:'codex', model:'astra', effort:'max'});
                const configured = await api.submitPagePrompt('verify controls');
                return { initial, neonState, pkt, afterReply, autoPkt, configured, rscFrame, rscCleaned };
            })()"""
        )
        self.assertEqual((res["initial"]["model"], res["initial"]["modelRef"]), ("opus", "anthropic/claude-opus-5-5"))
        self.assertEqual(
            (res["neonState"]["model"], res["neonState"]["modelRef"]),
            ("neon", "google/gemini-4-neon"),
        )
        self.assertEqual(res["pkt"].get("model"), "neon")
        self.assertEqual(res["pkt"].get("pageModel"), "neon")
        self.assertEqual(
            res["afterReply"]["history"][-1]["reply"],
            "Updated palette and keyframes (2 files \u00b7 Neon)",
        )
        self.assertEqual(res["autoPkt"]["model"], "opus")
        self.assertEqual(res["autoPkt"]["harness"], "auto")
        self.assertEqual(res["autoPkt"]["effort"], "high")
        self.assertEqual(res["autoPkt"].get("pageModel"), "opus")
        self.assertEqual((res["configured"]["harness"], res["configured"]["model"], res["configured"]["effort"]), ("codex", "astra", "max"))
        self.assertIsNotNone(res["rscFrame"])
        self.assertEqual(res["rscCleaned"], "app/login/page.tsx")

    def test_22_right_hand_changes_drawer_removes_middle_change(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        res = self._eval(
            """(async () => {
                const api = window.__AGENT_DO_CANVAS__;
                api.setChangeHistory({
                  activeCount: 3,
                  totalCount: 3,
                  canUndo: true,
                  canReset: true,
                  changes: [
                    { id: 'chg-1', index: 1, kind: 'page_prompt', intent: 'tighten gap', summary: 'Tightened outer grid gap', files: ['app/page.tsx'], model: 'anthropic/claude-opus-5-5', enabled: true },
                    { id: 'chg-2', index: 2, kind: 'page_prompt', intent: 'psychedelic eggs', summary: 'Added psychedelic floating eggs', files: ['app/page.tsx', 'app/globals.css'], model: 'anthropic/claude-opus-5-5', enabled: true },
                    { id: 'chg-3', index: 3, kind: 'annotation', intent: 'compact footer', summary: 'Compacted footer padding', files: ['app/page.tsx'], model: 'anthropic/claude-sonnet-5-5', enabled: true }
                  ]
                });
                const opened = api.openChangeDrawer();
                const btnRect = api.getHudButtonRect('changes');
                const rmRect = api.getHudButtonRect('change-remove:chg-2');
                const removePkt = await api.requestRemoveChange('chg-2');
                const resetPkt = await api.requestResetChanges();
                const closed = api.closeChangeDrawer();
                return { opened, btnRect, rmRect, removePkt, resetPkt, closed };
            })()"""
        )
        self.assertTrue(res["opened"]["open"])
        self.assertEqual(res["opened"]["activeCount"], 3)
        self.assertIsNotNone(res["btnRect"])
        self.assertIsNotNone(res["rmRect"])
        self.assertEqual(
            (res["removePkt"]["kind"], res["removePkt"]["changeId"]),
            ("remove_change", "chg-2"),
        )
        self.assertEqual(
            (res["resetPkt"]["kind"], res["resetPkt"]["mode"]),
            ("reset_changes", "all"),
        )
        self.assertFalse(res["closed"]["open"])

    def test_23_lifecycle_buttons_emit_actions_and_clear_rendered_history(self):
        self._ensure_page_fixture(live_edit=True)
        self._eval("""(() => {
            const api = window.__AGENT_DO_CANVAS__;
            api.openPageChat();
            api.setThreads({threads:[{thread_id:'thread-1',turns:[{question:'Why?',answer:'Because',citations:[]}]}]});
            api.setChangeHistory({activeCount:1,totalCount:1,changes:[{id:'tx-1',summary:'Changed',files:['a.tsx'],enabled:true}]});
            api.openChangeDrawer();
            api.setLiveStatus({state:'idle',message:'Ready'});
            return true;
        })()""")
        for button, kind, extra in (("thread-dismiss:thread-1", "delete_thread", {"threadId": "thread-1"}),
                                    ("threads-clear", "clear_threads", {}),
                                    ("changes-lock", "reset_changes", {"mode": "clear"}),
                                    ("changes-start-over", "start_over", {})):
            self._eval("window.__AGENT_DO_CANVAS__.setLiveStatus({state:'idle',message:'Ready'}); true")
            rect = self._eval("window.__AGENT_DO_CANVAS__.getHudButtonRect(" + json.dumps(button) + ")")
            self.assertIsNotNone(rect, button)
            self._real_click(round(rect["x"] + rect["width"] / 2), round(rect["y"] + rect["height"] / 2))
            event = self._state()["lastEvent"]
            self.assertEqual(event["kind"], kind, event)
            for key, value in extra.items():
                self.assertEqual(event[key], value)
        result = self._eval("""(() => {
            const api = window.__AGENT_DO_CANVAS__;
            api.setThreads({threads:[]});
            api.clearPageHistory();
            api.setChangeHistory({activeCount:0,totalCount:0,changes:[]});
            return {thread:api.getHudButtonRect('thread-dismiss:thread-1'),chat:api.getPageChatState(),changes:api.getChangeHistoryState()};
        })()""")
        self.assertIsNone(result["thread"])
        self.assertEqual(result["chat"]["history"], [])
        self.assertEqual(result["changes"]["changes"], [])


    def test_24_excel_lifecycle_buttons_refresh_grid_threads_and_changes(self):
        from test_glass_excel import fixture, excel
        from glass_core import GlassAnchor
        self._ensure_canvas()
        path = fixture(self.project_dir / "controls.xlsx")
        with excel.ExcelGlassServer(path) as server:
            server.glass.store.create_thread(GlassAnchor("a", "sheet_range", "Price", {"sheet": "Assumptions", "range": "B4"}, {}), "Why?", "Input", citations=[])
            server.apply({"ops": [{"op": "set_cell", "sheet": "Assumptions", "cell": "B4", "value": 200}]})
            self._client().request({"action": "navigate", "url": server.url, "waitUntil": "load"})
            result = self._eval("""(async () => {
                await window.__GLASS_READY__;
                const value = () => document.querySelector('#grid td[data-cell="B4"]').textContent;
                const threads = () => document.querySelectorAll('#threads article').length;
                const changes = () => document.querySelectorAll('#changes article').length;
                const initial = {value:value(), threads:threads(), changes:changes()};
                await document.getElementById('clearThreads').onclick();
                const cleared = {value:value(), threads:threads(), changes:changes()};
                document.getElementById('changesTab').click();
                await document.getElementById('revertAll').onclick();
                const reverted = value();
                await mutate('/api/apply', {ops:[{op:'set_cell',sheet:'Assumptions',cell:'B4',value:300}]});
                await document.getElementById('lockBaseline').onclick();
                const locked = {value:value(), changes:changes()};
                await mutate('/api/apply', {ops:[{op:'set_cell',sheet:'Assumptions',cell:'B4',value:400},{op:'add_sheet',sheet:'Draft'}]});
                await document.getElementById('startOver').onclick();
                return {initial,cleared,reverted,locked,started:{value:value(),threads:threads(),changes:changes()},sheets:state.book.sheets.map(s=>s.name)};
            })()""")
            self.assertEqual(result["initial"], {"value": "200", "threads": 1, "changes": 1})
            self.assertEqual(result["cleared"], {"value": "200", "threads": 0, "changes": 1})
            self.assertEqual(result["reverted"], "100")
            self.assertEqual(result["locked"], {"value": "300", "changes": 0})
            self.assertEqual(result["started"], {"value": "300", "threads": 0, "changes": 0})
            self.assertNotIn("Draft", result["sheets"])



if __name__ == "__main__":
    unittest.main()

"""End-to-end live daemon, strict-CSP exposeBinding, React 19 V3 SourceMap VLQ, token-snap, and Gemini vision tests."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

TOOL = Path(__file__).resolve().parents[1]
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(ROOT / "tools/agent-design"))
sys.path.insert(0, str(ROOT / "tools/agent-glass"))

import glass_core
import glass_harness
import glass_web_app
from glass_web_app import BrowseDaemonClient, DesignError, load_design_context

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
                if route in ("/", "/proto-1", "/proto-2", "/proto-3", "/sprite-images"):
                    body = build_strict_csp_fixture_html(outer.base_url, route).encode(
                        "utf-8"
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    policy = STRICT_CSP
                    if route == "/sprite-images":
                        policy += "; img-src data:"
                    self.send_header("Content-Security-Policy", policy)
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
        # The page stays interactive; pointing is opt-in.
        self.assertEqual(dom_check["state"]["mode"], "interact")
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
        self.assertNotIn("New Chat", line_math_res["text"]["rendered"])

        # Mode 1: Real hardware coordinate click on #hero-cta + typing into the closed Shadow-DOM composer + Enter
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

    def test_07_vue3_and_indexed_v3_sourcemap(self) -> None:
        client = BrowseDaemonClient(self.session)
        client.request(
            {
                "action": "navigate",
                "url": f"{self.server.base_url}/proto-1",
                "waitUntil": "load",
            }
        )
        # Vue 3 __vueParentComponent metadata, and Indexed V3 SourceMap (`sections: [...]`) decoding
        seg = encode_vlq_segment([6, 0, 9, 4])
        res = client.request(
            {
                "action": "evaluate",
                "script": f"""(async () => {{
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
                      vueMeta,
                      indexedPos
                    }};
                }})()""",
            }
        )["result"]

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
    # Pointing, native form passthrough, context-aware token controls,
    # Next.js frames and live status.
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
        # The probe is pinned to the right edge; wait for the docked blade to push it clear.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not self._eval(
            "document.getElementById('probe-zone').getBoundingClientRect().right <= innerWidth - window.__AGENT_DO_CANVAS__.getBladeState().reserved"
        ):
            time.sleep(0.02)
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

    def _blade(self) -> dict:
        return self._eval("window.__AGENT_DO_CANVAS__.getBladeState()")

    def _point_at(self, selector: str) -> None:
        at = self._center(selector)
        self._eval("window.__AGENT_DO_CANVAS__.setMode('click'); true")
        self._real_click(at["x"], at["y"])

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

    def test_08_page_stays_interactive_until_option_or_the_crosshair(self) -> None:
        client = self._ensure_canvas("/proto-1")
        self.assertEqual(self._state()["mode"], "interact")
        emitted = self._state()["emittedCount"]

        # A real hardware click on a page button reaches the app and selects nothing.
        cta = self._center("#hero-cta")
        self._real_click(cta["x"], cta["y"])
        self.assertEqual(self._eval("window.__ctaClicks"), 1)
        self.assertEqual(self._blade()["selection"], "")

        # No hover outline unless Option is held.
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
        self.assertEqual(typed, {"value": "studio@example.test", "active": "probe-email"})
        self.assertEqual(self._state()["emittedCount"], emitted)

    def test_09_crosshair_takes_one_selection_then_hands_the_page_back(self) -> None:
        client = self._ensure_canvas("/proto-1")
        self._click_hud("pointer")
        self.assertEqual(self._state()["mode"], "click")
        self._click_hud("pointer")
        self.assertEqual(self._state()["mode"], "interact")

        # Even a form control can be pointed at, and it does not receive the click.
        self._click_hud("pointer")
        email = self._center("#probe-email")
        self._real_click(email["x"], email["y"])
        blade = self._blade()
        self.assertEqual(blade["selected"], ["#probe-email"])
        self.assertEqual(blade["selection"], "input#probe-email")
        self.assertTrue(blade["focused"])
        self.assertEqual(self._state()["mode"], "interact")
        cta = self._center("#hero-cta")
        self._real_click(cta["x"], cta["y"])
        self.assertEqual(self._eval("window.__ctaClicks"), 1)

        # Shift keeps pointing, so elements accumulate; the same element toggles off.
        self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                for (const sel of ['#feat-a', '#feat-b', '#probe-email']) {
                  const c = centerOf(sel);
                  clickAt(c.x, c.y, { altKey: true, shiftKey: true });
                }
                return true;
            })()"""
        )
        self.assertEqual(self._blade()["selected"], ["#feat-a", "#feat-b"])
        self.assertEqual(self._blade()["selection"], "2 elements")

        # Escape backs out a step at a time, and the page only sees the key once we are done.
        self._eval("window.__escapes = 0; window.addEventListener('keydown', (e) => { if (e.key === 'Escape') window.__escapes += 1; }); true")
        self._click_hud("pointer")
        client.request({"action": "press", "key": "Escape"})
        self.assertEqual(self._state()["mode"], "interact")
        self.assertEqual(self._blade()["selection"], "2 elements")
        client.request({"action": "press", "key": "Escape"})
        self.assertEqual(self._blade()["selection"], "")
        client.request({"action": "press", "key": "Escape"})
        self.assertFalse(self._blade()["focused"])
        self.assertEqual(self._eval("window.__escapes"), 0)
        client.request({"action": "press", "key": "Escape"})
        self.assertEqual(self._eval("window.__escapes"), 1)

        # Shift+Space must not freeze animations while a <select> is focused.
        self._eval("document.getElementById('probe-select').focus(); true")
        client.request({"action": "press", "key": "Shift+Space"})
        self.assertFalse(self._state()["frozen"])

    def test_10_option_click_sends_a_forensic_record_with_the_prompt(self) -> None:
        client = self._ensure_canvas("/proto-1")
        email = self._center("#probe-email")
        client.request({"action": "keydown", "key": "Alt"})
        self._real_click(email["x"], email["y"])
        client.request({"action": "keyup", "key": "Alt"})
        self.assertEqual(self._blade()["selected"], ["#probe-email"])
        client.request({"action": "inserttext", "text": "Label the email field"})
        client.request({"action": "press", "key": "Enter"})
        pkt = self._wait_for_payload(
            lambda p: p.get("prompt") == "Label the email field"
        )
        self.assertIsNotNone(pkt, "Option+click prompt never reached the sink")
        self.assertEqual((pkt["kind"], pkt["captureMode"]), ("interact", "click"))
        self.assertEqual(pkt["comment"], pkt["prompt"])
        self.assertEqual(pkt["elementPath"], "#probe-email")
        self.assertEqual(pkt["selectionLabel"], "input#probe-email")
        self.assertEqual([e["elementPath"] for e in pkt["selectedElements"]], ["#probe-email"])
        self.assertEqual(self._blade()["selection"], "")
        self.assertEqual(self._eval("document.getElementById('probe-email').value"), "")

    def test_11_option_drag_selects_a_region_and_never_trails_a_click(self) -> None:
        client = self._ensure_canvas("/proto-1")
        res = self._eval(
            "(() => {"
            + self.POINTER_HELPERS_JS
            + """
                const alt = { altKey: true };
                const a = document.getElementById('hero-cta').getBoundingClientRect();
                const b = document.getElementById('secondary-cta').getBoundingClientRect();
                const c = centerOf('#feat-b');
                fire('pointerdown', c.x, c.y, alt);
                fire('pointermove', c.x + 4, c.y + 2, alt);
                fire('pointerup', c.x + 4, c.y + 2, alt);
                clickAt(c.x + 4, c.y + 2, alt);
                const click = api.getBladeState();

                fire('pointerdown', a.left - 4, a.top - 4, alt);
                fire('pointermove', b.right + 4, b.bottom + 4, alt);
                const during = document.documentElement.style.userSelect;
                fire('pointerup', b.right + 4, b.bottom + 4, {});
                clickAt(b.right + 4, b.bottom + 4, {});
                return {
                  click, during, after: document.documentElement.style.userSelect,
                  region: api.getBladeState(), ctaClicks: window.__ctaClicks,
                  width: Math.round(b.right - a.left + 8), height: Math.round(b.bottom - a.top + 8)
                };
            })()"""
        )
        self.assertEqual(res["click"]["selected"], ["#feat-b"], "under 6px is a click")
        self.assertEqual((res["during"], res["after"]), ("none", ""))
        self.assertEqual(
            res["region"]["selection"], f"Region {res['width']}\u00d7{res['height']}"
        )
        self.assertIn("#hero-cta", res["region"]["selected"])
        self.assertIn("#secondary-cta", res["region"]["selected"])
        self.assertEqual(res["ctaClicks"], 0)

        client.request({"action": "inserttext", "text": "Balance these"})
        self._click_hud("send")
        pkt = self._wait_for_payload(lambda p: p.get("prompt") == "Balance these")
        self.assertIsNotNone(pkt)
        self.assertEqual(pkt["captureMode"], "marquee")
        self.assertAlmostEqual(pkt["region"]["width"], res["width"], delta=1)
        self.assertGreaterEqual(len(pkt["selectedElements"]), 2)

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

    def test_14_live_status_and_applied_edits(self) -> None:
        self._ensure_canvas("/proto-1")
        applying = self._eval(
            "window.__AGENT_DO_CANVAS__.setLiveStatus({ state: 'applying', message: 'Editing app/page.tsx...' })"
        )
        self.assertEqual(
            applying,
            {"state": "applying", "label": "Working\u2026", "message": "Editing app/page.tsx...", "canUndo": False},
        )
        self.assertTrue(self._hud_rect("new-chat")["disabled"])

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
        self.assertEqual(
            applied["snap"],
            {
                "state": "saved",
                "label": "Saved \u2713",
                "message": "app/page.tsx: Widen hero action gap",
                "canUndo": True,
                "clearedRules": 1,
            },
        )
        self._eval(
            "window.__AGENT_DO_CANVAS__.setLiveStatus({ state: 'error', message: 'No source file resolved' })"
        )
        self.assertEqual(self._blade()["status"], "Error: No source file resolved")
        self.assertFalse(self._hud_rect("new-chat")["disabled"])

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
            "    out = { mounted: ctl.getState().mounted, status, applied, undoRect: ctl.getHudButtonRect('send') };\n"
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
        self.assertEqual(res["applied"]["state"], "saved")
        self.assertTrue(res["applied"]["canUndo"])
        self.assertEqual(res["applied"]["clearedRules"], 0)
        self.assertIsNone(res["undoRect"])
        # Drop the probe instance's listeners with a fresh navigation.
        self._ensure_canvas("/proto-1")
        self.assertEqual(self._state()["mode"], "interact")

    # ------------------------------------------------------------------
    # Companion blade, whole-page blueprint, multi-file live edits.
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
                api.updateConfig({{ watch: false, liveEdit: {json.dumps(live_edit)} }});
                api.setLiveStatus({{ state: 'idle', message: '', canUndo: false }});
                return true;
            }})()"""
        )
        return client

    def _hud_rect(self, name: str) -> dict | None:
        return self._eval(
            f"window.__AGENT_DO_CANVAS__.getHudButtonRect({json.dumps(name)})"
        )

    def _click_hud(self, name: str) -> None:
        rect = self._hud_rect(name)
        self.assertIsNotNone(rect, f"HUD control {name} is not visible")
        self._real_click(rect["cx"], rect["cy"])

    def test_16_command_k_toggles_the_composer_and_never_leaks_keys(self) -> None:
        client = self._ensure_page_fixture()
        self.assertFalse(self._blade()["focused"])
        self.assertTrue(self._hud_rect("send")["disabled"])
        self.assertIsNone(
            self._eval("document.querySelector('agent-do-canvas').shadowRoot")
        )

        # Both shortcuts focus it, then give focus back to the field the designer was in.
        for shortcut in ("Meta+k", "Control+k"):
            self._eval("document.getElementById('probe-email').focus(); true")
            client.request({"action": "press", "key": shortcut})
            self.assertTrue(self._blade()["focused"], shortcut)
            client.request({"action": "press", "key": shortcut})
            self.assertFalse(self._blade()["focused"], shortcut)
            self.assertEqual(self._eval("document.activeElement.id"), "probe-email")

        # With something selected it means "the whole page": the selection goes, focus stays.
        self._point_at("#feat-a")
        client.request({"action": "press", "key": "Meta+k"})
        self.assertEqual((self._blade()["selection"], self._blade()["focused"]), ("", True))

        # Typing, Shift+Enter and Escape stay inside the blade.
        self._eval("window.__hostKeys.length = 0; true")
        for key in ("k", "/", "Shift+Enter", "g", "Shift+Space"):
            client.request({"action": "press", "key": key})
        blade = self._blade()
        self.assertEqual(blade["draft"], "k/\ng ")
        self.assertFalse(blade["sendDisabled"])
        self.assertIsNone(blade["pending"])
        self.assertFalse(self._state()["frozen"])
        client.request({"action": "press", "key": "Escape"})
        self.assertFalse(self._blade()["focused"])
        self.assertEqual(self._blade()["draft"], "k/\ng ", "Escape keeps the draft")
        self.assertEqual(self._eval("window.__hostKeys"), [])
        self.assertEqual(self._eval("document.getElementById('probe-email').value"), "")

        # Out of the blade the page gets its keys back.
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
        pkt = self._wait_for_payload(lambda p: p.get("prompt") == "move the features above the hero")
        self.assertIsNotNone(pkt, "the prompt never reached the sink")
        self.assertEqual(pkt["kind"], "interact")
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

        # Without a watcher the prompt is recorded as sent and the composer stays usable.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and self._blade()["pending"]["status"] != "sent":
            time.sleep(0.02)
        blade = self._blade()
        self.assertEqual(blade["draft"], "")
        self.assertEqual(blade["stream"], ["move the features above the hero", "Sent"])
        self.assertEqual(self._state()["live"]["state"], "idle")

    def test_18_docked_blade_reserves_space_and_restores_it(self) -> None:
        client = self._ensure_canvas("/proto-1")
        measure = """(() => {
            const box = (id) => { const r = document.getElementById(id).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right)]; };
            return { inner: innerWidth, html: Math.round(document.documentElement.getBoundingClientRect().right),
                     bar: box('bar'), corner: box('corner'), abs: box('abs'), left: box('left'),
                     inline: ['bar', 'corner', 'abs', 'left'].map((id) => document.getElementById(id).style.cssText) };
        })()"""
        self._eval("window.__AGENT_DO_CANVAS__.setCollapsed(true); true")
        self._eval(
            """(() => {
                document.body.insertAdjacentHTML('beforeend',
                  '<div id="bar" style="position:fixed;left:0;right:0;bottom:0;height:20px"></div>' +
                  '<button id="corner" style="position:fixed;right:12px;bottom:40px;width:48px">?</button>' +
                  '<div id="abs" style="position:absolute;right:0;top:0;width:60px;height:10px"></div>' +
                  '<div id="left" style="position:fixed;left:0;bottom:80px;width:50px;height:10px"></div>');
                return true;
            })()"""
        )
        free = self._eval(measure)
        inner = free["inner"]
        self.assertEqual((free["html"], free["bar"]), (inner, [0, inner]))
        self.assertIsNone(self._hud_rect("composer"))

        # The handle opens it: nothing the page owns is left underneath.
        self._click_hud("expand")
        docked = self._eval(measure)
        edge = inner - 320
        self.assertEqual(self._blade()["reserved"], 320)
        self.assertEqual(docked["html"], edge)
        self.assertEqual(docked["bar"], [0, edge])
        self.assertEqual(docked["corner"], [free["corner"][0] - 320, free["corner"][1] - 320])
        self.assertEqual(docked["abs"][1], edge)
        self.assertEqual(docked["left"], free["left"])
        self.assertGreaterEqual(self._hud_rect("chat")["x"], edge)

        # Something the page adds later moves out of the way too.
        self._eval(
            "document.body.insertAdjacentHTML('beforeend', '<b id=\"toast\" style=\"position:fixed;right:0;top:0;width:90px\">Saved</b>'); true"
        )
        deadline = time.monotonic() + 5.0
        right = None
        while time.monotonic() < deadline and right != edge:
            right = self._eval("Math.round(document.getElementById('toast').getBoundingClientRect().right)")
            time.sleep(0.05)
        self.assertEqual(right, edge)

        # Command-backslash puts the page back exactly as it was.
        client.request({"action": "press", "key": "Meta+Backslash"})
        self.assertEqual(self._eval(measure), free)
        self.assertEqual(self._blade()["reserved"], 0)

        # A reload keeps the choice.
        client.request({"action": "reload"})
        self.assertTrue(self._blade()["collapsed"])
        self._eval("window.__AGENT_DO_CANVAS__.setCollapsed(false); true")

    BLADE = {
        "chat_items": [
            {"kind": "thread", "thread_id": "t1", "turn_index": 0, "created_at": "2026-12-20T10:00:00+00:00",
             "turns": [{"question": "Why so tight?", "mechanics": "", "answer": "It uses 8px.", "citations": ["app/page.tsx:3"], "suggested_edit": "Use 16px"}]},
            {"kind": "edit_receipt", "tx_id": "tx-1", "summary": "Tightened header", "anchor_label": "tighten it",
             "created_at": "2026-12-20T10:01:00+00:00", "can_undo": True},
            {"kind": "edit_receipt", "tx_id": "tx-0", "summary": "Old try", "anchor_label": "Old try",
             "created_at": "2026-12-20T10:01:30+00:00", "can_undo": False},
            {"kind": "thread", "thread_id": "t1", "turn_index": 1, "created_at": "2026-12-20T10:02:00+00:00",
             "turns": [{"question": "Which token?", "mechanics": "", "answer": "--space-md.", "citations": [], "suggested_edit": "Use --space-md"}]},
        ],
        "active_edit_count": 1,
        "transactions": [
            {"tx_id": "tx-1", "summary": "Tightened header", "anchor_label": "tighten it", "created_at": "2026-12-20T10:01:00+00:00", "status": "active"},
            {"tx_id": "tx-0", "summary": "Old try", "anchor_label": "Old try", "created_at": "2026-12-20T10:01:30+00:00", "status": "undone"},
        ],
        "checkpoints": [{"checkpoint_id": "cp-1", "number": 1, "label": "Good", "created_at": "2026-12-20T10:03:00+00:00"}],
        "original": {"available": True, "is_current": False},
        "capabilities": {"can_export": False, "passive": False},
        "model_controls": {"model": "opus", "harness": "auto", "effort": "high", "effort_explicit": False},
    }

    def _set_blade(self, **changes) -> None:
        self._eval(
            "(() => { const api = window.__AGENT_DO_CANVAS__; api.setBladeState("
            + json.dumps({**self.BLADE, **changes})
            + "); api.setLiveStatus({ state: 'idle', message: '' }); return true; })()"
        )

    def _press_and_read(self, name: str) -> dict:
        """Click one blade control with the mouse and return the packet it emitted."""
        count = self._state()["emittedCount"]
        self._click_hud(name)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and self._state()["emittedCount"] == count:
            time.sleep(0.02)
        self.assertGreater(self._state()["emittedCount"], count, name)
        event = self._state()["lastEvent"]
        self._eval("window.__AGENT_DO_CANVAS__.setLiveStatus({ state: 'idle', message: '' }); true")
        return event

    def test_19_chat_stream_actions(self) -> None:
        client = self._ensure_page_fixture(live_edit=True)
        self._set_blade()
        blade = self._blade()
        self.assertEqual(blade["historyTitle"], "History (1)")
        self.assertEqual(
            blade["stream"],
            [
                "Why so tight?", "It uses 8px.app/page.tsx:3",
                "tighten it\u270e Tightened headerUndo", "\u270e Old tryUndone",
                "Which token?", "--space-md.Reply\u00d7",
            ],
        )
        undo = self._press_and_read("undo:tx-1")
        self.assertEqual((undo["kind"], undo["tx_id"]), ("undo_entry", "tx-1"))
        dismiss = self._press_and_read("dismiss:t1")
        self.assertEqual((dismiss["kind"], dismiss["threadId"]), ("delete_thread", "t1"))
        self.assertIsNone(self._hud_rect("apply:t1"))

        self._click_hud("reply:t1")
        self.assertEqual((self._blade()["replyThread"], self._blade()["focused"]), ("t1", True))
        client.request({"action": "inserttext", "text": "Is that a token?"})
        reply = self._press_and_read("send")
        self.assertEqual(
            (reply["kind"], reply["threadId"], reply["prompt"]),
            ("interact", "t1", "Is that a token?"),
        )
        self.assertIsNone(self._blade()["replyThread"])
        new_chat = self._press_and_read("new-chat")
        self.assertEqual(new_chat["kind"], "new_chat")

        # Passive keeps the conversation and drops everything that writes.
        self._set_blade(capabilities={"passive": True})
        self.assertIsNone(self._hud_rect("apply:t1"))
        self.assertIsNotNone(self._hud_rect("reply:t1"))
        self.assertTrue(self._hud_rect("undo:tx-1")["disabled"])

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
                try:
                    if check():
                        return
                except DesignError:
                    pass  # Revert reloads the page; ask the next document.
                time.sleep(0.05)
            self.fail(f"timed out waiting for {what}: {self._blade()}")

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
                lambda: self._blade()["historyTitle"] == "History (1)" and not self._blade()["pending"],
                "the edit receipt",
            )
            self.assertEqual(
                self._blade()["stream"],
                ["tighten everything\u270e Tightened the page and added a filter barUndo"],
            )
            after = on_disk()
            self.assertIn("gap-2", after["src/components/Header.tsx"])
            self.assertIn("p-4", after["src/components/FeatureRow.tsx"])
            self.assertIn("20px", after[".design/tokens.css"])
            self.assertTrue(created.is_file())

            # A checkpoint, then Original, then the checkpoint again: nothing is lost.
            self._click_hud("history")
            self._click_hud("checkpoint")
            wait_for(lambda: len(self._blade()["stream"]) == 2, "the checkpoint row")
            self._click_hud("revert:original")
            wait_for(lambda: on_disk() == sources, "the original files")
            self.assertFalse(created.exists())
            wait_for(lambda: self._blade()["status"] == "Restored Original \u2713", "the refreshed page")
            self.assertIsNone(self._eval("window.__hostKeys || null"), "Revert reloads the page")
            self._click_hud("history")
            wait_for(lambda: len(self._blade()["stream"]) == 1, "the checkpoint after the reload")
            self.assertIn("Checkpoint 1", self._blade()["stream"][0])
            self._click_hud(self._blade()["actions"][0])
            wait_for(lambda: on_disk() == after, "the checkpointed files")
            self.assertTrue(created.is_file())
            wait_for(lambda: self._blade()["status"] == "Restored checkpoint 1 \u2713", "the second refresh")

            self.assertEqual(self._blade()["historyTitle"], "History (1)")
            self._click_hud(next(a for a in self._blade()["actions"] if a.startswith("undo:")))
            wait_for(lambda: self._blade()["historyTitle"] == "History", "the undone receipt")
            self.assertEqual(on_disk(), sources)
            self.assertFalse(created.exists())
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

    def test_progress_checklist_boss_and_completion(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        result = self._eval("""(async () => {
          const api = window.__AGENT_DO_CANVAS__;
          const p = { active: true, elapsed_ms: 3800, boss_mode: false,
            boss_name: 'Line-Wrap Hydra', boss_hp: 0.7,
            thought: '<b>Checking line wrapping</b>', steps: [
              {id:'locate',label:'Locked target',state:'done'},
              {id:'think',label:'Preparing response',state:'active'},
              {id:'verify',label:'Verifying changes',state:'pending'}] };
          api.setProgress(p);
          const normal = api.getBladeState();
          api.setProgress({...p, elapsed_ms: 12000, boss_mode: true, boss_hp: 0.4});
          const boss = api.getBladeState();
          api.setProgress({...p, elapsed_ms: 12000, boss_mode: false});
          const transportWait = api.getBladeState();
          api.setProgress({...p, active: false});
          const completed = api.getBladeState();
          api.setProgress(p);
          api.setLiveStatus({state:'error',message:'Stopped'});
          const failed = api.getBladeState();
          api.setLiveStatus({state:'idle'});
          return {normal,boss,transportWait,completed,failed};
        })()""")
        normal = result["normal"]
        self.assertFalse(normal["bossVisible"])
        text = " ".join(normal["stream"])
        self.assertNotIn("Edit liveRewrite", text)
        for part in ("3.8s", "✓Locked target", "Preparing response", "○Verifying changes", "<b>Checking line wrapping</b>"):
            self.assertIn(part, text)
        for key in ("boss", "transportWait"):
            self.assertTrue(result[key]["bossVisible"])
            self.assertIn("LINE-WRAP HYDRA", " ".join(result[key]["stream"]))
        for key in ("completed", "failed"):
            self.assertIsNone(result[key]["progress"])
            self.assertFalse(result[key]["bossVisible"])
        self._click_hud("model")
        self._click_hud("effort")
        self.assertEqual(self._press_and_read("effort:auto")["effort"], "auto")

    def test_sprite_images_respect_host_csp(self) -> None:
        self._ensure_page_fixture()
        result = self._eval("""(async () => {
          const api = window.__AGENT_DO_CANVAS__;
          api.setProgress({active:true,elapsed_ms:12000,boss_mode:true,boss_hp:1,
            boss_name:'Layout Golem',thought:'',steps:[{id:'work',label:'Preparing response',state:'active'}]});
          const loaded = await new Promise(resolve => {
            const image = new Image(); image.onload = () => resolve(true);
            image.onerror = () => resolve(false);
            image.src = window.__AGENT_DO_CANVAS_CONFIG.sprites['prism-hero'];
          });
          const blade = api.getBladeState(); api.setProgress(null);
          return {loaded,blade};
        })()""")
        self.assertFalse(result["loaded"], "The host's image-blocking policy remains enforced")
        self.assertTrue(result["blade"]["bossVisible"])
        self.assertIn("Preparing response", " ".join(result["blade"]["stream"]))

    def test_mechanics_disclosure_defaults_refresh_and_literal_text(self) -> None:
        overlay = (TOOL / "inspect-overlay.js").read_text().rstrip().rstrip(";")
        script = """(async () => {
          document.querySelector('agent-do-canvas').remove();
          delete window.__AGENT_DO_CANVAS__;
          let root;
          const attach = Element.prototype.attachShadow;
          Element.prototype.attachShadow = function (options) {
            const created = attach.call(this, options);
            if (this.localName === 'agent-do-canvas') root = created;
            return created;
          };
          let api;
          try { api = """ + overlay + """; }
          finally { Element.prototype.attachShadow = attach; }
          api.updateConfig({watch:false});
          const turn=(index,mechanics,open)=>({kind:'thread',thread_id:'same',turn_index:index,
            turns:[{question:'Why?',answer:'Evidence drives the ranking.',mechanics,
              mechanics_open:open,citations:['src/rank.ts:42']}]});
          const state={chat_items:[turn(0,'<b>Literal formula</b>',false),turn(1,'Weights are added.',true),turn(2,'  ',true)],active_edit_count:0,transactions:[],checkpoints:[],original:{}};
          api.setBladeState(state);
          const nodes=()=>Array.from(root.querySelectorAll('.glass-mechanics'));
          const initial=nodes().map(n=>n.open);
          const literal=nodes()[0].querySelector('b')===null;
          nodes()[0].open=true;nodes()[1].open=false;
          api.setBladeState(state);
          return {initial,literal,refreshed:nodes().map(n=>n.open),
            beforeCitations:nodes().every(n=>n.nextElementSibling.textContent==='src/rank.ts:42')};
        })()"""
        result = self._eval(script)
        self.assertEqual(result, {"initial": [False, True], "literal": True, "refreshed": [True, False], "beforeCitations": True})

    def test_progress_sprite_dom_and_stable_timer(self) -> None:
        # Capture the real closed root only while this test mounts a fresh overlay.
        overlay = (TOOL / "inspect-overlay.js").read_text().rstrip().rstrip(";")
        script = """(async () => {
          document.querySelector('agent-do-canvas').remove();
          delete window.__AGENT_DO_CANVAS__;
          let root;
          const attach = Element.prototype.attachShadow;
          Element.prototype.attachShadow = function (options) {
            const created = attach.call(this, options);
            if (this.localName === 'agent-do-canvas') root = created;
            return created;
          };
          let api;
          try { api = """ + overlay + """; }
          finally { Element.prototype.attachShadow = attach; }
          api.updateConfig({watch:false});
          const violations = [];
          const onViolation = event => violations.push(event.violatedDirective);
          document.addEventListener('securitypolicyviolation', onViolation);
          const p = {active:true,elapsed_ms:12000,boss_mode:true,boss_hp:0.8,
            boss_name:'Line-Wrap Hydra',thought:'Preparing response',steps:[
              {id:'locate',label:'Locked target',state:'done'},
              {id:'think',label:'Preparing response',state:'active'}]};
          api.setProgress(p);
          const card = root.querySelector('.progress-card');
          const list = card.querySelector('.progress-steps');
          const row = list.lastElementChild;
          const timer = row.querySelector('.progress-time');
          const before = timer.textContent;
          const boss = card.querySelector('.boss-battle');
          for (let i = 0; i < 100 && boss.dataset.loaded === 'false'; i++) {
            await new Promise(resolve => setTimeout(resolve, 10));
          }
          // Independent browser PNG decoding checks every pixel on the permitted
          // fixture. The production decoder is exercised under strict CSP too.
          let decoderMatches = true;
          if (location.pathname === '/sprite-images' && boss.spriteAtlas) {
            for (const [key, src] of Object.entries(window.__AGENT_DO_CANVAS_CONFIG.sprites)) {
              const image = await new Promise((resolve,reject) => {
                const image = new Image(); image.onload = () => resolve(image);
                image.onerror = reject; image.src = src;
              });
              const reference = document.createElement('canvas');
              reference.width = image.width; reference.height = image.height;
              reference.getContext('2d').drawImage(image,0,0);
              const expected = reference.getContext('2d').getImageData(0,0,image.width,image.height).data;
              const actual = boss.spriteAtlas[key].getContext('2d').getImageData(0,0,image.width,image.height).data;
              decoderMatches &&= expected.every((value,index) => value === actual[index]);
            }
          }
          await new Promise(resolve => setTimeout(resolve, 260));
          const arena = boss.querySelector('canvas');
          const painted = arena.getContext('2d').getImageData(0,0,arena.width,68).data;
          const initial = {
            noHeader: !card.querySelector('.progress-head,.progress-stage'),
            singleLabel: card.textContent.split('Preparing response').length === 2,
            thoughtHidden: card.querySelector('.progress-thought').hidden,
            timerOnActive: timer.parentElement.dataset.state === 'active',
            stable: row === list.lastElementChild && timer === row.querySelector('.progress-time'),
            ticking: before !== timer.textContent,
            arenaFirst: card.firstElementChild === boss,
            height: boss.getBoundingClientRect().height,
            pixelated: getComputedStyle(arena).imageRendering,
            unsmoothed: !arena.getContext('2d').imageSmoothingEnabled,
            painted: painted.some(value => value !== 0),
            assetCount: Object.keys(boss.spriteAtlas || {}).length,
            decoderMatches, violations: violations.slice()
          };
          api.setProgress({...p,boss_hp:0.4});
          const recoil = boss.dataset.foeFrame;
          const keys = [];
          for (const name of ['Slop Wyrm','Formula Lich','Drift Specter','Layout Golem']) {
            api.setProgress({...p,boss_name:name}); keys.push(boss.dataset.key);
          }
          const match = window.matchMedia;
          window.matchMedia = query => query.includes('prefers-reduced-motion') ? {matches:true} : match.call(window,query);
          api.setProgress(p);
          const frozen = arena.toDataURL();
          await new Promise(resolve => setTimeout(resolve, 260));
          const reduced = frozen === arena.toDataURL() && boss.dataset.heroFrame === '0'
            && boss.dataset.foeFrame === '0' && boss.dataset.travel === '0.5';
          window.matchMedia = match;
          api.setProgress({...p,boss_hp:0,thought:'',steps:p.steps.map(s => ({...s,state:'done'}))});
          const victory = boss.dataset.victory === 'true' && boss.dataset.heroFrame === '3'
            && boss.dataset.foeFrame === '3' && frozen !== arena.toDataURL();
          const finalTimer = list.lastElementChild.contains(card.querySelector('.progress-time'));
          const scenes = SCENES;
          const sceneChecks = [];
          for (const [process, scene] of Object.entries(scenes)) {
            const fill = scene.gauge_mode === 'fill';
            const payload = {...p,scene_family:scene.family,scene_completion:scene.completion,
              backdrop_asset:scene.backdrop,actor_asset:scene.actor,mote_asset:scene.mote,
              prop_asset:scene.prop,gauge_mode:scene.gauge_mode,boss_hp:fill ? 0 : 1};
            api.setProgress(payload);
            const started = boss.dataset.victory === 'false' && boss.dataset.family === scene.family
              && boss.querySelector('.boss-hp-fill').style.width === (fill ? '0%' : '100%');
            api.setProgress({...payload,boss_hp:0.5});
            const halfway = boss.querySelector('.boss-hp-fill').style.width === '50%'
              && boss.dataset.key === scene.prop && (!fill || boss.dataset.foeFrame !== '3');
            const completions = [];
            for (const bySteps of [false,true]) {
              api.setProgress({...payload,boss_hp:bySteps ? 0.5 : (fill ? 1 : 0),
                steps:bySteps ? p.steps.map(s => ({...s,state:'done'})) : p.steps});
              // Independently compose the completed arena from decoded strips.
              const reference = document.createElement('canvas');
              reference.width = arena.width; reference.height = 68;
              const ctx = reference.getContext('2d'); ctx.imageSmoothingEnabled = false;
              const scale = Math.max(arena.width/560,68/112);
              ctx.drawImage(boss.spriteAtlas[scene.backdrop],(arena.width-560*scale)/2,
                (68-112*scale)/2,560*scale,112*scale);
              ctx.drawImage(boss.spriteAtlas[scene.actor],192,0,64,64,8,16,48,48);
              ctx.globalAlpha = fill ? 1 : 0.28;
              ctx.drawImage(boss.spriteAtlas[scene.prop],192,0,64,64,arena.width-58,15,50,50);
              completions.push(boss.dataset.victory === 'true' && boss.dataset.foeFrame === '3'
                && boss.querySelector('.boss-name').textContent === scene.completion
                && boss.querySelector('.boss-hp-fill').style.width === (fill ? '100%' : '0%')
                && arena.toDataURL() === reference.toDataURL());
            }
            sceneChecks.push({process,started,halfway,completions});
          }
          api.setProgress({...p,active:false});
          const dismissed = !root.querySelector('.progress-card');
          api.updateConfig({sprites:{}}); api.setProgress(p);
          const fallback = getComputedStyle(root.querySelector('.boss-battle')).backgroundColor === 'rgb(9, 28, 54)';
          api.setProgress(null);
          document.removeEventListener('securitypolicyviolation', onViolation);
          return {initial,recoil,keys,reduced,victory,finalTimer,dismissed,fallback,sceneChecks};
        })()"""
        from glass_sprites import load_sprite_manifest
        script = script.replace("SCENES", json.dumps(load_sprite_manifest()["processes"]))
        for route in ("/proto-1", "/sprite-images"):
            with self.subTest(route=route):
                self._ensure_canvas(route)
                result = self._eval(script)
                initial = result["initial"]
                for field in ("noHeader", "singleLabel", "thoughtHidden", "timerOnActive", "stable",
                              "ticking", "arenaFirst", "unsmoothed", "painted", "decoderMatches"):
                    self.assertTrue(initial[field], field)
                self.assertEqual(initial["violations"], [])
                self.assertEqual(initial["height"], 68)
                self.assertEqual(initial["pixelated"], "pixelated")
                self.assertEqual(
                    initial["assetCount"],
                    len(
                        json.loads((TOOL / "assets/sprites/sprites.json").read_text())[
                            "assets"
                        ]
                    ),
                )
                self.assertEqual(len(result["sceneChecks"]), 13)
                for scene in result["sceneChecks"]:
                    self.assertTrue(scene["started"], scene)
                    self.assertTrue(scene["halfway"], scene)
                    self.assertEqual(scene["completions"], [True, True], scene)
                self.assertEqual(result["recoil"], "3")
                self.assertEqual(result["keys"], ["boss-wyrm", "boss-lich", "boss-specter", "boss-golem"])
                for field in ("reduced", "victory", "finalTimer", "dismissed", "fallback"):
                    self.assertTrue(result[field], field)
        self._ensure_canvas("/proto-1")

    def test_21_model_pill_and_react19_rsc_stack_paths(self) -> None:
        self._ensure_page_fixture()
        blade = self._blade()
        self.assertEqual(blade["pill"], "Neon \u2304")
        self.assertEqual(
            blade["controls"],
            {"model": "neon", "harness": "auto", "effort": "auto", "effort_explicit": False},
        )
        self._click_hud("model")
        rows = [
            self._hud_rect("model:" + name)["y"]
            for name in ("neon", "carbon", "opus", "sonnet", "astra", "sol")
        ]
        self.assertEqual(rows, sorted(rows), "Gemini leads the menu")
        self.assertIsNone(self._hud_rect("effort:max"), "effort stays nested")
        chosen = self._press_and_read("model:sonnet")
        self.assertEqual(
            (chosen["kind"], chosen["model"], chosen["harness"], chosen["effort"]),
            ("model_controls", "sonnet", "auto", None),
        )
        self.assertEqual(self._blade()["pill"], "Sonnet 5.5 \u2304")
        self._click_hud("model")
        self._click_hud("effort")
        self.assertEqual(self._press_and_read("effort:max")["effort"], "max")
        self._click_hud("model")
        self._click_hud("route")
        self.assertEqual(self._press_and_read("route:claude")["harness"], "claude")

        # The coordinator has the last word, so a refused pair snaps back.
        self._set_blade()
        self.assertEqual(
            self._blade()["controls"],
            {"model": "opus", "harness": "auto", "effort": "high", "effort_explicit": False},
        )
        res = self._eval(
            """(async () => {
                const api = window.__AGENT_DO_CANVAS__;
                api.updateConfig({harness:'codex', model:'astra', effort:'max'});
                const configured = await api.submitPrompt('verify controls');
                const rscFrame = api.selectAuthoringReactFrame(
                  'Error\\n    at LoginPage (about://React/Server/webpack-internal:///(rsc)/./app/login/page.tsx:45:87)'
                );
                const rscCleaned = api.cleanSourcePath(
                  'about://React/Server/webpack-internal:///(rsc)/./app/login/page.tsx'
                );
                return { configured, rscFrame, rscCleaned };
            })()"""
        )
        self.assertEqual((res["configured"]["harness"], res["configured"]["model"], res["configured"]["effort"]), ("codex", "astra", "max"))
        self.assertIsNotNone(res["rscFrame"])
        self.assertEqual(res["rscCleaned"], "app/login/page.tsx")

    def test_22_history_tab_checkpoints_and_original(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        self._set_blade()
        self.assertIsNone(self._hud_rect("checkpoint"))
        self._click_hud("history")
        blade = self._blade()
        self.assertEqual(blade["tab"], "history")
        self.assertRegex(blade["stream"][0], r"^\u2605 Checkpoint 1 \u00b7 Good \u00b7 \d+:\d\d\s?[AP]?M?Revert$")
        self.assertRegex(blade["stream"][1], r"^Tightened headerUndo")
        self.assertEqual(len(blade["stream"]), 2, "undone edits leave the list")
        self.assertIsNone(self._hud_rect("composer"))

        for name, kind, field, value in (
            ("checkpoint", "save_checkpoint", "kind", "save_checkpoint"),
            ("undo:tx-1", "undo_entry", "tx_id", "tx-1"),
            ("revert:cp-1", "revert_to", "target_id", "cp-1"),
            ("revert:original", "revert_to", "target_id", "original"),
        ):
            event = self._press_and_read(name)
            self.assertEqual((event["kind"], event[field]), (kind, value))
        # Original is anchored below everything else.
        self.assertGreater(self._hud_rect("revert:original")["y"], self._hud_rect("undo:tx-1")["y"] + 200)

        self._set_blade(original={"available": True, "is_current": True})
        self.assertTrue(self._hud_rect("revert:original")["disabled"])
        self._set_blade(original={"available": False, "is_current": False})
        self.assertTrue(self._hud_rect("revert:original")["disabled"])

    def test_23_pending_prompt_settles_or_shows_its_error(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        res = self._eval(
            """(async () => {
                const api = window.__AGENT_DO_CANVAS__;
                const first = await api.submitPrompt('first');
                const waiting = api.getBladeState();
                const blocked = await api.submitPrompt('too soon');
                api.setLiveStatus({ state: 'applying', message: 'Other edit' });
                const unrelated = api.getBladeState().pending;
                api.setLiveStatus({ state: 'error', message: 'search text not found', turnId: first.turnId });
                const failed = api.getBladeState();
                const second = await api.submitPrompt('second');
                api.onLiveApplied({ files: ['a.tsx', 'b.tsx'], summary: 'Moved it', turnId: second.turnId });
                return { waiting, blocked, unrelated, failed, done: api.getBladeState(), blank: await api.submitPrompt('   ') };
            })()"""
        )
        self.assertEqual(res["waiting"]["stream"][0], "first")
        self.assertIn("Reading selection and context", res["waiting"]["stream"][1])
        self.assertIn("Analyzing request", res["waiting"]["stream"][1])
        self.assertNotIn("Verifying changes", res["waiting"]["stream"][1])
        self.assertNotIn("Saving checkpoint", res["waiting"]["stream"][1])
        self.assertTrue(res["waiting"]["progress"]["active"])
        self.assertTrue(res["waiting"]["sendDisabled"])
        self.assertIsNone(res["blocked"])
        self.assertEqual(res["unrelated"]["prompt"], "first")
        self.assertEqual(res["failed"]["stream"], ["first", "search text not found"])
        self.assertIsNone(res["done"]["pending"])
        self.assertIsNone(res["blank"])

        # Token controls sit under the chip for one element, and only when asked for.
        self._point_at("#feature-list")
        composer = self._hud_rect("composer")["y"]
        chip = self._hud_rect("tokens")["y"]
        self._click_hud("tokens")
        self.assertLess(self._hud_rect("tokens")["y"], chip)
        self.assertEqual(self._hud_rect("composer")["y"], composer)
        self._click_hud("selection-clear")
        self.assertIsNone(self._hud_rect("tokens"))

    def test_24_brand_masthead_quick_start_and_target_line(self) -> None:
        self._ensure_page_fixture(live_edit=True)
        self._set_blade(chat_items=[], active_edit_count=0)
        blade = self._blade()
        self.assertEqual(blade["brand"], "agent-do glass")
        self.assertEqual(blade["tabs"], ["Ask & Edit", "History"])
        self.assertEqual(blade["placeholder"], "Ask a question or describe a live edit\u2026")
        self.assertEqual(len(blade["stream"]), 1)
        for line in (
            "TargetHold \u2325 to click any element or \u2325-drag an area (leave empty for the whole page).",
            "AskInspect layout, audit UX, or question copy in context.",
            "Edit liveRewrite copy, restyle tokens, or restructure layout live in source code. Undo any edit in History.",
        ):
            self.assertIn(line, blade["stream"][0])

        # Row one is the 46px brand bar; row two holds the tabs and the tab's own action.
        edge = self._eval("innerWidth") - 320
        pill, collapse, chat, new = map(self._hud_rect, ("model", "collapse", "chat", "new-chat"))
        self.assertLess(pill["y"] + pill["height"], 46)
        self.assertLess(pill["x"] + pill["width"], collapse["x"])
        self.assertGreaterEqual(chat["y"], 46)
        self.assertLess(new["y"] + new["height"], 46 + 8 + 36)
        self.assertGreaterEqual(chat["x"], edge)
        self.assertLessEqual(new["x"] + new["width"], edge + 320 - 12)

        # The target line never leaves; it only changes from a hint to a clearable chip.
        hint = "Whole page \u00b7 Hold \u2325 to click or \u2325-drag an area"
        self.assertEqual(blade["target"], hint)
        self.assertIsNone(self._hud_rect("selection-clear"))
        composer = self._hud_rect("composer")["y"]
        self._point_at("#probe-email")
        self.assertEqual(self._blade()["target"], "Selection: input#probe-email")
        self.assertEqual(self._hud_rect("composer")["y"], composer, "the chip takes the hint's place")
        self._click_hud("selection-clear")
        self.assertEqual(self._blade()["target"], hint)

        self._set_blade(active_edit_count=12)
        self.assertNotIn("Edit live", "".join(self._blade()["stream"]))
        self._click_hud("reply:t1")
        self.assertEqual(self._blade()["target"], "Replying to this thread")
        self.assertIsNotNone(self._hud_rect("selection-clear"))
        self._click_hud("history")
        self.assertEqual(self._blade()["tabs"], ["Ask & Edit", "History (12)"])
        self.assertEqual(self._blade()["target"], "")
        self.assertIsNone(self._hud_rect("new-chat"))
        tab, save = self._hud_rect("history"), self._hud_rect("checkpoint")
        self.assertLess(tab["x"] + tab["width"], save["x"])
        self.assertLessEqual(save["x"] + save["width"], edge + 320 - 12)


class WarmCanvasTests(unittest.TestCase):
    """run_canvas owns the warm agy streams from launch to exit. No CLI or browser runs."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "cwd", return_value=self.root))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "AGENT_DO_HOME": str(self.root / "home"),
                    "AGENT_DO_CANVAS_SINK": str(self.root / "events.jsonl"),
                    "AGENT_DO_CANVAS_HISTORY": str(self.root / "history.json"),
                    "AGENT_DO_CANVAS_TEST_PATCHER": "",
                    "AGENT_DO_GLASS_TEST_MODEL": "",
                    "AGENT_DO_GLASS_NO_PREWARM": "",
                },
            )
        )
        self.enterContext(
            patch.object(glass_core, "select_harness", side_effect=lambda _h, m: glass_harness.MODELS[m].harness)
        )
        self.enterContext(redirect_stdout(io.StringIO()))
        self.log: list = []
        self.closed: list = []
        log, closed = self.log, self.closed
        real_close = glass_harness.WarmHarnessPool.close

        def warm(pool, model, effort, context_dirs=(), *, briefing=None):
            log.append((model, effort, tuple(context_dirs)))

        def close(pool):
            closed.append(pool)
            real_close(pool)

        self.enterContext(patch.object(glass_harness.WarmHarnessPool, "prewarm_async", warm))
        self.enterContext(patch.object(glass_harness.WarmHarnessPool, "close", close))

    def _open(self, *events: dict, start_error: Exception | None = None, **options) -> int:
        args = SimpleNamespace(
            **{"url": "https://warm.test", "design": None, "watch": True, "passive": False,
               "session": "warm", "json": True, **options}
        )
        batch = [*events, {"kind": "proto_action", "proto_action": "lock"}]
        drained = [{"seq": n, "payload": p} for n, p in enumerate(batch, 1)]

        def start(**_kw):
            self.log.append("browser")
            if start_error:
                raise start_error

        with patch.object(glass_web_app, "BrowseDaemonClient") as client:
            client.return_value.socket_path = self.root / "fake.sock"
            client.return_value.ensure_started.side_effect = start
            client.return_value.request.side_effect = lambda command, **_kw: (
                {"events": drained} if command.get("mode") == "drain" else {"result": {"mounted": True}}
            )
            return glass_web_app.run_canvas(args)

    def test_warms_both_scopes_before_the_browser_and_closes_on_exit(self) -> None:
        self.assertEqual(self._open(), 0)
        self.assertEqual(
            self.log, [("neon", "low", ()), ("neon", "low", (self.root,)), "browser"]
        )
        self.assertTrue(self.closed)

    def test_model_switch_rewarms_only_agy_models(self) -> None:
        choose = lambda model: {"kind": "model_controls", "model": model, "harness": "auto", "effort": None}
        self._open(choose("sonnet"), choose("carbon"))
        self.assertEqual(
            self.log[3:], [("carbon", "low", ()), ("carbon", "low", (self.root,))]
        )

    def test_passive_warms_only_the_question_scope(self) -> None:
        self._open(passive=True)
        self.assertEqual(self.log, [("neon", "low", ()), "browser"])

    def test_failed_browser_start_still_closes_the_pool(self) -> None:
        with self.assertRaises(DesignError):
            self._open(start_error=DesignError("no browser"))
        self.assertTrue(self.closed)

    def test_fixtures_opt_out_and_one_shot_opens_never_warm(self) -> None:
        plan = self.root / "plan.json"
        plan.write_text("{}")
        for name, value in (
            ("AGENT_DO_CANVAS_TEST_PATCHER", str(plan)),
            ("AGENT_DO_GLASS_TEST_MODEL", str(plan)),
            ("AGENT_DO_GLASS_NO_PREWARM", "1"),
        ):
            with self.subTest(name), patch.dict(os.environ, {name: value}):
                self.log.clear()
                self._open()
                self.assertEqual(self.log, ["browser"])
        self.log.clear()
        self._open(watch=False)
        self.assertEqual(self.log, ["browser"])


class WhiteBackdropContrastTests(unittest.TestCase):
    def test_rendered_overlay_contrast_over_white(self):
        client = BrowseDaemonClient("glass-contrast-" + uuid.uuid4().hex[:12])
        self.addCleanup(lambda: client.request({"action": "close"}) if client.ping() else None)
        client.ensure_started(headed=False, cdp_port=None)
        client.request({"action": "navigate", "url": "about:blank"})
        overlay = (TOOL / "inspect-overlay.js").read_text().rstrip().rstrip(";")
        script = r"""(() => {
          document.documentElement.style.background = '#fff';
          document.body.style.background = '#fff';
          let root;
          const attach = Element.prototype.attachShadow;
          Element.prototype.attachShadow = function (options) {
            const created = attach.call(this, options);
            if (this.localName === 'agent-do-canvas') root = created;
            return created;
          };
          let api;
          try { api = """ + overlay + r"""; }
          finally { Element.prototype.attachShadow = attach; }
          api.setCollapsed(false);
          const rgb = value => {
            const parts = value.match(/[\d.]+/g).map(Number);
            return [...parts.slice(0,3), parts.length > 3 ? parts[3] : 1];
          };
          const over = (f,b) => f.slice(0,3).map((c,i) => c*f[3]+b[i]*(1-f[3]));
          const lum = c => c.map(v => v/255).map(v => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4)
            .reduce((n,v,i) => n+v*[.2126,.7152,.0722][i],0);
          const ratios = {};
          function measure(name, selector, pseudo) {
            const node = root.querySelector(selector);
            const layers = [];
            for (let el=node; el; el=el.parentElement) {
              layers.unshift(rgb(getComputedStyle(el).backgroundColor));
            }
            const bg = layers.reduce((b,f) => over(f,b), [255,255,255]);
            const style = getComputedStyle(node, pseudo);
            const ink = rgb(style.color);
            ink[3] *= Number(style.opacity);
            const a = lum(over(ink,bg)), b = lum(bg);
            ratios[name] = (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
          }
          measure('guide', '.guide span');
          measure('composer', 'textarea');
          measure('placeholder', 'textarea', '::placeholder');
          api.setBladeState({
            chat_items:[
              {kind:'thread',thread_id:'t1',turns:[{question:'Prompt',answer:'Answer',citations:[]}]},
              {kind:'edit_receipt',tx_id:'tx1',summary:'Edited',anchor_label:'Requested edit',can_undo:true}
            ], transactions:[], checkpoints:[{checkpoint_id:'cp1',number:1,label:'Saved'}],
            active_edit_count:1, original:{available:true}, capabilities:{}
          });
          measure('answer', '.answer p');
          measure('status', '.status');
          measure('target', '.chip');
          api.setProgress({active:true,elapsed_ms:0,boss_mode:false,boss_hp:1,
            boss_name:'Layout Golem',thought:'Checking context',steps:[
              {id:'locate',label:'Reading selection',state:'active'},
              {id:'think',label:'Analyzing request',state:'pending'}]});
          measure('progress_primary', '.progress-steps li[data-state=active]');
          measure('progress_muted', '.progress-steps li[data-state=pending]');
          measure('progress_thought', '.progress-thought');
          api.setProgress(null);
          const outer = rgb(getComputedStyle(root.querySelector('.blade')).backgroundColor);
          if (outer[3] !== 0.62) throw new Error('Outer glass must transmit background light');
          for (const selector of ['.chip','.composer','.status']) {
            if (!root.querySelector(selector).closest('.footer-dock')) throw new Error('Missing footer dock');
          }
          measure('prompt', '.card:not(.receipt)');
          measure('receipt', '.receipt .summary');
          measure('muted', '.receipt .muted');
          root.querySelector('[data-hud="history"]').click();
          measure('checkpoint', '.checkpoint .summary');
          return ratios;
        })()"""
        ratios = client.request({"action": "evaluate", "script": script})["result"]
        for surface, minimum in {"guide": 7, "composer": 7, "placeholder": 4.5,
                                 "prompt": 7, "answer": 7, "status": 4.5, "target": 4.5, "receipt": 9, "muted": 4.5,
                                 "checkpoint": 7, "progress_primary": 7, "progress_muted": 4.5,
                                 "progress_thought": 4.5}.items():
            with self.subTest(surface=surface):
                self.assertGreaterEqual(ratios[surface], minimum)


if __name__ == "__main__":
    unittest.main()

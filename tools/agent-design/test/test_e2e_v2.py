#!/usr/bin/env python3
"""Permanent end-to-end cross-verb dogfood suite for `agent-do design` v2 (`init`, `asset`, `audit` plus Glass, and 4-runtime hooks)."""

from __future__ import annotations

import base64
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mimetypes
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable
import unittest
from unittest.mock import patch
import urllib.parse
import uuid
import zlib

TOOL_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = TOOL_DIR.parents[1]
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))
if str(ROOT_DIR / "lib") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "lib"))

sys.path.insert(0, str(ROOT_DIR / "tools/agent-glass"))

import design  # noqa: E402
from glass_web_app import BrowseDaemonClient  # noqa: E402

TOUCH_LEDGER_HOOK = ROOT_DIR / "hooks" / "claude" / "agent-do-touch-ledger.py"
DESIGN_CHECK_HOOK = ROOT_DIR / "hooks" / "claude" / "agent-do-design-check.py"
STOP_GATE_HOOK = ROOT_DIR / "hooks" / "claude" / "agent-do-design-stop-gate.py"

VLQ_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _encode_vlq_int(value: int) -> str:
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


def _encode_vlq_segment(fields: list[int]) -> str:
    return "".join(_encode_vlq_int(v) for v in fields)


def _build_react19_sourcemap_b64() -> str:
    """Build a V3 SourceMap mapping generated bundle (14, 21) -> src/components/Hero.tsx:42:9."""
    lines: list[str] = ["" for _ in range(16)]
    lines[5] = _encode_vlq_segment([8, 0, 11, 4, 0])
    seg1 = _encode_vlq_segment([4, 1, 18, -2, 1])
    seg2 = _encode_vlq_segment([16, 0, 12, 6, 2])
    lines[13] = f"{seg1},{seg2}"
    v3_map = {
        "version": 3,
        "file": "app.bundle.js",
        "sourceRoot": "",
        "sources": ["src/App.tsx", "src/components/Hero.tsx"],
        "names": ["App", "Hero", "HeroCTA"],
        "mappings": ";".join(lines),
    }
    raw_bytes = json.dumps(v3_map, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw_bytes).decode("ascii")


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return (
        struct.pack(">I4s", len(payload), chunk_type) + payload + struct.pack(">I", crc)
    )


def _synthesize_png(
    width: int,
    height: int,
    pixel_fn: Callable[[int, int], tuple[int, int, int, int]],
) -> bytes:
    stride = width * 4
    stream = bytearray()
    for y in range(height):
        row = bytearray(stride)
        for x in range(width):
            r, g, b, a = pixel_fn(x, y)
            pos = x * 4
            row[pos : pos + 4] = bytes((r, g, b, a))
        stream.append(0)
        stream.extend(row)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(stream), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _make_inpainted_three_plates(w: int = 160, h: int = 90) -> list[bytes]:
    bg = _synthesize_png(w, h, lambda x, y: (212, 206, 196, 255))
    mid = _synthesize_png(
        w,
        h,
        lambda x, y: (86, 104, 122, 255 if (24 <= x < 92 and 18 <= y < 72) else 0),
    )
    fg = _synthesize_png(
        w,
        h,
        lambda x, y: (34, 40, 48, 255 if (88 <= x < 132 and 22 <= y < 68) else 0),
    )
    return [bg, mid, fg]


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


class DogfoodAppServer:
    """Local HTTP server serving /proto-1..3 (built from compiled DESIGN.md tokens + generated assets) and /slop."""

    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir
        self.smap_b64 = _build_react19_sourcemap_b64()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:  # noqa: D401
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                route = parsed.path
                if route == "/assets/app.bundle.js":
                    body = (
                        "// Compiled React 19 bundle\n"
                        + "\n" * 14
                        + f"//# sourceMappingURL=data:application/json;base64,{parent.smap_b64}\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if route.startswith("/visuals/"):
                    disk_path = parent.project_dir / "public" / route.lstrip("/")
                    if disk_path.is_file():
                        data = disk_path.read_bytes()
                        mime, _ = mimetypes.guess_type(str(disk_path))
                        self.send_response(200)
                        self.send_header(
                            "Content-Type", mime or "application/octet-stream"
                        )
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return

                if route == "/slop":
                    html = parent.build_slop_html()
                elif route in ("/proto-1", "/proto-2", "/proto-3"):
                    idx = int(route.rsplit("-", 1)[1])
                    html = parent.build_proto_html(idx)
                else:
                    html = parent.build_proto_html(2)

                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3.0)

    def build_slop_html(self) -> str:
        return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Template Cliche Fixture</title>
  <style>
    body { margin: 0; background: #FAF8F5; color: #1a1a1a; font-family: Inter, sans-serif; padding: 32px; }
    .eyebrow { display: inline-block; border-radius: 9999px; border: 1px solid #d4cfc7; padding: 4px 14px; text-transform: uppercase; letter-spacing: 0.14em; font-size: 11px; color: #C96442; }
    h1 { font-size: 44px; line-height: 1.1; margin: 16px 0; }
    .slop-cta { display: inline-block; background: #D97757; color: #ffffff; padding: 12px 20px; border-radius: 9999px; text-decoration: none; }
    .cards { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; margin-top: 28px; }
    .rounded-xl { border-radius: 16px; border: 1px solid #e5e0d8; background: #ffffff; padding: 24px; }
    .dead-fade { opacity: 0; margin-top: 24px; padding: 16px; }
  </style>
</head>
<body>
  <main>
    <span class="eyebrow">AI-Powered Platform</span>
    <h1>Orchestrate freight <em>effortlessly</em> today</h1>
    <p>Not a spreadsheet. Just pure logistics clarity.</p>
    <a class="slop-cta" href="#start">Get Started Free</a>
    <section class="cards">
      <div class="rounded-xl"><h3>Fast</h3><p>Seamlessly supercharge berth scheduling workflows.</p></div>
      <div class="rounded-xl"><h3>Smart</h3><p>Unlock real-time container visibility instantly.</p></div>
      <div class="rounded-xl"><h3>Secure</h3><p>Enterprise-grade compliance out of the box.</p></div>
    </section>
    <section class="dead-fade" data-aos="fade-up">
      <h2>Hidden Scroll Reveal Block</h2>
      <p>In-flow operational schedule trapped at opacity zero before scroll scripts load.</p>
    </section>
  </main>
</body>
</html>"""

    def build_proto_html(self, proto_idx: int) -> str:
        root_css_path = self.project_dir / ".design" / "tokens.css"
        proto_css_path = (
            self.project_dir / ".design" / "protos" / f"proto-{proto_idx}.tokens.css"
        )
        root_css = (
            root_css_path.read_text(encoding="utf-8") if root_css_path.is_file() else ""
        )
        proto_css = (
            proto_css_path.read_text(encoding="utf-8")
            if proto_css_path.is_file()
            else ""
        )

        depth_dir = self.project_dir / "public" / "visuals" / "berth-stage"
        depth_css = (depth_dir / "depth-stage.css").read_text(encoding="utf-8")
        layers_manifest = json.loads(
            (depth_dir / "layers.json").read_text(encoding="utf-8")
        )

        svg_path = (
            self.project_dir
            / "public"
            / "visuals"
            / "berth-reticle"
            / "berth-reticle.svg"
        )
        inline_svg = svg_path.read_text(encoding="utf-8")

        plate_imgs: list[str] = []
        for idx, plate in enumerate(layers_manifest["plates"]):
            role = plate["role"]
            depth = plate["depth"]
            src = plate["src"]
            bbox_attr = (
                f' data-focal-bbox="{json.dumps(plate["focal_bbox"])}"'
                if plate.get("focal_bbox")
                else ""
            )
            alt_txt = "Harbor berth crane depth composition" if idx == 0 else ""
            aria = "" if idx == 0 else ' aria-hidden="true"'
            plate_imgs.append(
                f'<img class="nb-plate" data-plate-role="{role}"{bbox_attr} '
                f'style="--depth: {depth};" src="{src}" alt="{alt_txt}"{aria} />'
            )
        plates_markup = "\n        ".join(plate_imgs)
        bundle_url = f"{self.base_url}/assets/app.bundle.js"

        titles = {
            1: "Rotterdam Berth Tariff Registry",
            2: "Antwerp Demurrage Settlement Desk",
            3: "Hamburg Quay Dispatch Ledger",
        }
        summaries = {
            1: "Verify container gate-out timestamps against terminal tariff clauses before releasing port disbursement vouchers.",
            2: "Reconcile vessel berth occupancy logs with crane telemetry and settle verified demurrage invoices directly.",
            3: "Inspect customs hold releases alongside quay crane cycle records before authorizing terminal settlement batches.",
        }

        return f"""<!doctype html>
<html lang="en" data-proto="{proto_idx}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{titles[proto_idx]}</title>
  <style>
{root_css}
{proto_css}
{depth_css}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background: var(--color-surface);
      color: var(--color-on-surface);
      font-family: var(--font-body-md, system-ui, sans-serif);
      font-size: var(--text-body-md, 1rem);
      line-height: 1.55;
    }}
    .shell {{
      max-width: 1120px;
      margin: 0 auto;
      padding: var(--space-lg, 24px) var(--space-md, 16px);
    }}
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-sm, 8px);
      padding-bottom: var(--space-md, 16px);
      border-bottom: 1px solid var(--color-rule);
    }}
    .brand {{
      display: inline-flex;
      align-items: center;
      gap: var(--space-sm, 8px);
      font-family: var(--font-ui-label, system-ui, sans-serif);
      font-size: var(--text-ui-label, 0.875rem);
      font-weight: 600;
      color: var(--color-on-surface);
      text-decoration: none;
      min-height: 44px;
    }}
    .reticle-wrap {{
      width: 36px;
      height: 36px;
      flex: 0 0 36px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}
    .reticle-wrap svg {{
      width: 36px;
      height: 36px;
      display: block;
    }}
    .proto-nav {{
      display: flex;
      flex-wrap: wrap;
      gap: var(--space-sm, 8px);
    }}
    .proto-nav a {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 44px;
      padding: 0 12px;
      font-family: var(--font-ui-label, system-ui, sans-serif);
      font-size: var(--text-ui-label, 0.875rem);
      color: var(--color-on-surface);
      text-decoration: none;
      border: 1px solid var(--color-rule);
      border-radius: var(--radius-sm, 0px);
    }}
    .workspace {{
      display: grid;
      grid-template-columns: 1fr;
      gap: var(--space-lg, 24px);
      padding-top: var(--space-lg, 24px);
    }}
    @media (min-width: 900px) {{
      .workspace {{
        grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr);
        align-items: start;
      }}
    }}
    h1 {{
      margin: 0 0 var(--space-md, 16px) 0;
      font-family: var(--font-headline-display, system-ui, sans-serif);
      font-size: var(--text-headline-display, 2.25rem);
      line-height: 1.12;
      letter-spacing: -0.02em;
      color: var(--color-on-surface);
      text-wrap: balance;
      overflow-wrap: break-word;
    }}
    .lede {{
      margin: 0 0 var(--space-md, 16px) 0;
      max-width: 60ch;
      color: var(--color-on-surface);
      text-wrap: pretty;
    }}
    #hero-actions {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: var(--space-md, 16px);
      margin-top: var(--space-md, 16px);
    }}
    .btn-primary {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 44px;
      padding: 10px 18px;
      background: var(--color-primary);
      color: var(--color-on-primary);
      border: 1px solid var(--color-primary);
      border-radius: var(--radius-sm, 0px);
      font-family: var(--font-ui-label, system-ui, sans-serif);
      font-size: var(--text-ui-label, 0.875rem);
      font-weight: 600;
      cursor: pointer;
    }}
    .btn-secondary {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 44px;
      padding: 10px 18px;
      background: var(--color-surface-sheet);
      color: var(--color-on-surface);
      border: 1px solid var(--color-rule-strong);
      border-radius: var(--radius-sm, 0px);
      font-family: var(--font-ui-label, system-ui, sans-serif);
      font-size: var(--text-ui-label, 0.875rem);
      font-weight: 500;
      text-decoration: none;
    }}
    .ledger-section {{
      margin-top: var(--space-lg, 24px);
      padding-top: var(--space-lg, 24px);
      border-top: 1px solid var(--color-rule);
    }}
    h2 {{
      margin: 0 0 var(--space-sm, 8px) 0;
      font-family: var(--font-headline-section, system-ui, sans-serif);
      font-size: var(--text-headline-section, 1.5rem);
      line-height: 1.2;
      color: var(--color-on-surface);
      text-wrap: balance;
      overflow-wrap: break-word;
    }}
    .ledger-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      border-top: 1px solid var(--color-rule);
    }}
    .ledger-row {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: var(--space-sm, 8px);
      padding: 12px 0;
      border-bottom: 1px solid var(--color-rule);
      font-family: var(--font-data-numeral, monospace);
      font-size: var(--text-data-numeral, 0.9375rem);
      font-variant-numeric: tabular-nums;
    }}
    footer {{
      margin-top: var(--space-lg, 24px);
      padding-top: var(--space-md, 16px);
      border-top: 1px solid var(--color-rule);
      font-family: var(--font-ui-label, system-ui, sans-serif);
      font-size: var(--text-ui-label, 0.8125rem);
      color: var(--color-muted);
    }}
  </style>
</head>
<body>
  <div class="shell" data-proto="{proto_idx}">
    <header class="topbar">
      <a class="brand" href="/proto-{proto_idx}">
        <span class="reticle-wrap" aria-hidden="true">{inline_svg}</span>
        <span>Harbor Settlement Desk</span>
      </a>
      <nav class="proto-nav" aria-label="Prototype switcher">
        <a href="/proto-1">Route One</a>
        <a href="/proto-2">Route Two</a>
        <a href="/proto-3">Route Three</a>
      </nav>
    </header>

    <main>
      <section class="workspace" id="hero">
        <div>
          <h1>{titles[proto_idx]}</h1>
          <p class="lede" id="hero-copy">{summaries[proto_idx]}</p>
          <div id="hero-actions">
            <button type="button" class="btn-primary" id="hero-cta">Settle Berth Voucher</button>
            <a class="btn-secondary" href="#schedule">Inspect Tariff Clauses</a>
          </div>
        </div>
        <div
          class="nb-depth-stage"
          data-asset-kind="depth-stage"
          style="--max-shift: {layers_manifest["max_shift_px"]}px; aspect-ratio: 16 / 9;"
        >
          {plates_markup}
        </div>
      </section>

      <section class="ledger-section" id="schedule">
        <h2>Active Quay Vouchers</h2>
        <ul class="ledger-list">
          <li class="ledger-row">
            <span>Berth 14 North · MV Scheldt Carrier</span>
            <span>42h 18m · EUR 18,420.00</span>
          </li>
          <li class="ledger-row">
            <span>Berth 09 East · MV Noordzee Trader</span>
            <span>19h 05m · EUR 7,910.00</span>
          </li>
          <li class="ledger-row">
            <span>Berth 22 West · MV Maas Express</span>
            <span>06h 40m · EUR 2,640.00</span>
          </li>
        </ul>
      </section>
    </main>

    <footer data-asset-credits="photo-credits">
      <span>Tariff verification timestamp 2026-12-15T04:00Z · Depth stage plates registered in local harbor registry.</span>
    </footer>
  </div>
  <script>
    (() => {{
      const appFiber = {{
        tag: 0,
        type: function App() {{}},
        return: null,
        _debugStack: {{ stack: "Error: react-stack-top-frame\\n    at App ({bundle_url}:6:9)" }}
      }};
      const heroFiber = {{
        tag: 0,
        type: function Hero() {{}},
        return: appFiber,
        _debugStack: {{ stack: "Error: react-stack-top-frame\\n    at HeroCTA ({bundle_url}:14:21)\\n    at App ({bundle_url}:6:9)" }}
      }};
      const cta = document.getElementById("hero-cta");
      if (cta) {{
        cta.__reactFiber$e2edogfood = heroFiber;
      }}
    }})();
  </script>
</body>
</html>"""


class DesignV2EndToEndDogfoodTests(unittest.TestCase):
    """Exercises all 4 design v2 verbs + 4-runtime hooks end-to-end on one cohesive temp project."""

    tmpdir: tempfile.TemporaryDirectory[str]
    project_dir: Path
    home_dir: Path
    history_file: Path
    server: DogfoodAppServer
    canvas_session: str

    @classmethod
    def setUpClass(cls) -> None:
        (ROOT_DIR / ".dev").mkdir(exist_ok=True)
        cls.tmpdir = tempfile.TemporaryDirectory(
            prefix="design-v2-e2e-", dir=ROOT_DIR / ".dev"
        )
        base = Path(cls.tmpdir.name)
        cls.project_dir = base / "harbor-app"
        cls.home_dir = base / "agent-do-home"
        cls.history_file = base / "design-history.json"
        cls.project_dir.mkdir(parents=True)
        cls.home_dir.mkdir(parents=True)
        (cls.project_dir / ".git").mkdir()
        (cls.project_dir / "package.json").write_text(
            json.dumps(
                {
                    "name": "harbor-settlement-desk",
                    "description": "Port berth demurrage settlement and crane telemetry workbench.",
                    "dependencies": {"next": "15.2.0", "react": "19.0.0"},
                }
            ),
            encoding="utf-8",
        )
        cls.canvas_session = "e2e-cv-" + uuid.uuid4().hex[:8]
        cls.server = DogfoodAppServer(cls.project_dir)

    @classmethod
    def tearDownClass(cls) -> None:
        subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "browse",
                "--session",
                cls.canvas_session,
                "close",
            ],
            capture_output=True,
            text=True,
        )
        cls.server.close()
        cls.tmpdir.cleanup()

    def _base_env(self, session_id: str = "e2e-dogfood-session") -> dict[str, str]:
        env = os.environ.copy()
        env["AGENT_DO_HOME"] = str(self.home_dir)
        env["AGENT_DO_DESIGN_HISTORY"] = str(self.history_file)
        env["CLAUDE_SESSION_ID"] = session_id
        env["AGENT_BROWSER_HEADED"] = "0"
        for k in (
            "CODEX_THREAD_ID",
            "CURSOR_TRACE_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
            "MANNA_SESSION_ID",
            "AGENT_DO_COORD_SESSION",
        ):
            env.pop(k, None)
        return env

    def _run_hook(self, hook_path: Path, payload: dict, env: dict[str, str]) -> dict:
        proc = subprocess.run(
            [sys.executable, str(hook_path)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.strip()
        return json.loads(out) if out else {}

    def test_01_full_five_stage_cross_verb_and_hook_lifecycle(self) -> None:
        env = self._base_env("e2e-dogfood-session")

        # Phase 1: `design init --explore 3` deals 3 orthogonal archetypes & `.tokens.css`
        init_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "init",
                "--explore",
                "3",
                "--dir",
                str(self.project_dir),
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(init_proc.returncode, 0, init_proc.stderr)
        explore = json.loads(init_proc.stdout)
        self.assertEqual(explore["status"], "exploring")
        protos = explore["prototypes"]
        self.assertEqual(len(protos), 3)
        self.assertEqual({p["paper_band"] for p in protos}, {"light", "mid", "dark"})
        self.assertEqual(len({p["display_class"] for p in protos}), 3)
        self.assertEqual(len({p["accent_band"] for p in protos}), 3)
        self.assertEqual(len({p["macrostructure"] for p in protos}), 3)

        for k in (1, 2, 3):
            proto_css = (
                self.project_dir / ".design" / "protos" / f"proto-{k}.tokens.css"
            )
            self.assertTrue(proto_css.is_file())
            route_dir = self.project_dir / "app" / f"proto-{k}"
            route_dir.mkdir(parents=True, exist_ok=True)
            (route_dir / "page.tsx").write_text(
                f"export default function Proto{k}Page() {{\n"
                f'  return <main data-proto="{k}"><h1>Harbor Route {k}</h1></main>;\n'
                f"}}\n",
                encoding="utf-8",
            )

        # Inject primitives mapping into DESIGN.md so Code-Connect resolves <Hero> during canvas click
        design_md = self.project_dir / "DESIGN.md"
        md_text = design_md.read_text(encoding="utf-8")
        if "primitives:" not in md_text:
            md_text = md_text.replace(
                "\n---\n",
                "\nprimitives:\n  Hero: \"import { Hero } from '@/components/Hero'\"\n---\n",
                1,
            )
            design_md.write_text(md_text, encoding="utf-8")

        # Phase 2: `design asset layers` & `design asset svg` through real pipeline
        plates = _make_inpainted_three_plates(160, 90)
        fake_layers_resp = {
            "provider": "google",
            "model": "gemini-nano-banana-3",
            "text": "Decomposed 3 depth plates",
            "inline_data": [{"mime_type": "image/png", "data": p} for p in plates],
            "usage": {"totalTokenCount": 640},
            "elapsed_ms": 820,
        }
        layers_out = self.project_dir / "public" / "visuals" / "berth-stage"
        buf_layers = io.StringIO()
        with (
            patch("design_asset.media_call", return_value=fake_layers_resp),
            contextlib.redirect_stdout(buf_layers),
        ):
            rc_layers = design.main(
                [
                    "asset",
                    "layers",
                    "harbor berth gantry crane",
                    "--design",
                    str(design_md),
                    "--out",
                    str(layers_out),
                    "--plates",
                    "3",
                    "--aspect",
                    "16:9",
                    "--json",
                ]
            )
        self.assertEqual(rc_layers, 0)
        layers_res = json.loads(buf_layers.getvalue())
        self.assertEqual(layers_res["kind"], "depth-stage")
        self.assertEqual(layers_res["plate_count"], 3)
        self.assertTrue((layers_out / "depth-stage.css").is_file())
        self.assertTrue((layers_out / "layers.json").is_file())

        raw_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <g id="background">
    <rect x="4" y="4" width="56" height="56" fill="#e8e4dc" stroke="#181b20" stroke-width="2"/>
  </g>
  <g id="reticle">
    <circle cx="32" cy="32" r="16" fill="none" stroke="#b8336a" stroke-width="3"/>
    <path d="M32 10 L32 54 M10 32 L54 32" stroke="#181b20" stroke-width="2"/>
  </g>
</svg>"""
        fake_svg_resp = {
            "provider": "google",
            "model": "gemini-nano-banana-3",
            "text": raw_svg,
            "inline_data": [],
            "usage": {"totalTokenCount": 310},
            "elapsed_ms": 410,
        }
        svg_out = self.project_dir / "public" / "visuals" / "berth-reticle"
        buf_svg = io.StringIO()
        with (
            patch("design_asset.media_call", return_value=fake_svg_resp),
            contextlib.redirect_stdout(buf_svg),
        ):
            rc_svg = design.main(
                [
                    "asset",
                    "svg",
                    "harbor compass reticle",
                    "--pure-vector",
                    "--design",
                    str(design_md),
                    "--out",
                    str(svg_out),
                    "--json",
                ]
            )
        self.assertEqual(rc_svg, 0)
        svg_res = json.loads(buf_svg.getvalue())
        self.assertEqual(svg_res["kind"], "svg-layered")
        svg_file = svg_out / "berth-reticle.svg"
        self.assertTrue(svg_file.is_file())
        self.assertIn("var(--color-", svg_file.read_text(encoding="utf-8"))

        # Phase 3: Live `design audit` catches `/slop` (exit 1) & passes `/proto-1..3` (exit 0 + receipt)
        slop_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "audit",
                f"{self.server.base_url}/slop",
                "--design",
                str(design_md),
                "--viewports",
                "1440x900",
                "--no-vision",
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(
            slop_proc.returncode,
            1,
            f"Expected /slop to fail audit with exit 1, got {slop_proc.returncode}: {slop_proc.stdout}",
        )
        slop_report = json.loads(slop_proc.stdout)
        self.assertFalse(slop_report["clean"])
        slop_rules = {d["rule_id"] for d in slop_report["defects"]}
        for expected_slop_rule in (
            "cream-palette",
            "italic-word-in-h1",
            "hero-eyebrow-chip",
            "static-card-grid",
            "content-hidden-at-rest",
        ):
            self.assertIn(
                expected_slop_rule,
                slop_rules,
                f"Expected /slop audit to flag {expected_slop_rule}, got {slop_rules}",
            )

        clean_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "audit",
                self.server.base_url,
                "--routes",
                "/proto-1,/proto-2,/proto-3",
                "--design",
                str(design_md),
                "--no-vision",
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=240,
        )
        self.assertEqual(
            clean_proc.returncode,
            0,
            f"Expected /proto-1..3 audit to exit 0, got {clean_proc.returncode}:\nSTDOUT: {clean_proc.stdout}\nSTDERR: {clean_proc.stderr}",
        )
        clean_report = json.loads(clean_proc.stdout)
        self.assertTrue(clean_report["clean"], clean_report.get("defects"))
        self.assertEqual(clean_report["error_count"], 0)
        receipt_path = (
            self.home_dir / "design" / "receipts" / "e2e-dogfood-session.json"
        )
        self.assertTrue(
            receipt_path.is_file(),
            f"Expected session receipt at {receipt_path}",
        )
        saved_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertTrue(saved_receipt["clean"])

        # Phase 4: `glass <url>/proto-2` HUD, React 19 VLQ click, token-snapped drag, AFS JSONL
        canvas_env = env.copy()
        canvas_env["AGENT_BROWSER_SESSION"] = self.canvas_session
        canvas_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "glass",
                "open",
                f"{self.server.base_url}/proto-2",
                "--session",
                self.canvas_session,
                "--design",
                str(design_md),
                "--json",
            ],
            cwd=self.project_dir,
            env=canvas_env,
            text=True,
            capture_output=True,
            timeout=45,
        )
        self.assertEqual(
            canvas_proc.returncode, 0, canvas_proc.stderr or canvas_proc.stdout
        )
        canvas_receipt = json.loads(canvas_proc.stdout)
        self.assertTrue(canvas_receipt["hud_mounted"])
        self.assertTrue(canvas_receipt["shadow_closed"])
        sink_path = Path(canvas_receipt["sink"])

        client = BrowseDaemonClient(self.canvas_session)
        hud_state = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const host = document.querySelector('agent-do-canvas');
                    return {
                      mounted: Boolean(host),
                      ignore: host ? host.getAttribute('data-agent-do-ignore') : null,
                      closed: host ? (host.shadowRoot === null) : false,
                      activeProto: window.__AGENT_DO_CANVAS__.getState().activeProto
                    };
                })()""",
            }
        )["result"]
        self.assertTrue(hud_state["mounted"])
        self.assertEqual(hud_state["ignore"], "true")
        self.assertTrue(hud_state["closed"])
        self.assertEqual(hud_state["activeProto"], 2)

        # Trigger React 19 `_debugStack` Base64-VLQ V3 SourceMap click capture
        cta_box = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const r = document.getElementById('hero-cta').getBoundingClientRect();
                    return { cx: Math.round(r.left + r.width / 2), cy: Math.round(r.top + r.height / 2) };
                })()""",
            }
        )["result"]
        client.request(
            {
                "action": "evaluate",
                "script": f"""(() => {{
                    window.__AGENT_DO_CANVAS__.setMode('click');
                    const el = document.getElementById('hero-cta');
                    el.dispatchEvent(new MouseEvent('click', {{
                      bubbles: true, cancelable: true, clientX: {cta_box["cx"]}, clientY: {cta_box["cy"]}
                    }}));
                    return true;
                }})()""",
            }
        )
        time.sleep(0.05)
        client.request(
            {"action": "inserttext", "text": "Promote primary settlement CTA"}
        )
        client.request({"action": "press", "key": "Enter"})

        # Snap `#hero-actions` gap drag ('30px') strictly to `.design/tokens.css` + `DESIGN.md` `--space-lg` (32px)
        scrub = client.request(
            {
                "action": "evaluate",
                "script": """(() => {
                    const diff = window.__AGENT_DO_CANVAS__.scrubProperty('#hero-actions', 'gap', '30px');
                    return {
                      diff,
                      computedGap: getComputedStyle(document.getElementById('hero-actions')).gap
                    };
                })()""",
            }
        )["result"]
        self.assertEqual(scrub["diff"]["property"], "gap")
        self.assertEqual(scrub["diff"]["token"], "--space-lg")
        self.assertEqual(scrub["diff"]["to"], "var(--space-lg)")
        self.assertEqual(scrub["computedGap"], "32px")

        deadline = time.monotonic() + 5.0
        afs_events: list[dict] = []
        while time.monotonic() < deadline:
            afs_events = _read_jsonl(sink_path)
            has_click = any(
                e.get("payload", {}).get("captureMode") == "click" for e in afs_events
            )
            has_tweak = any(
                e.get("payload", {}).get("kind") == "token_tweak" for e in afs_events
            )
            if has_click and has_tweak:
                break
            time.sleep(0.05)

        click_pkts = [
            e["payload"]
            for e in afs_events
            if e.get("payload", {}).get("captureMode") == "click"
        ]
        self.assertTrue(click_pkts, f"Expected click packet in {sink_path}")
        self.assertEqual(click_pkts[-1]["sourceFile"], "src/components/Hero.tsx:42:9")
        self.assertEqual(click_pkts[-1]["sourceTier"], "tier2:react19-debug-stack-vlq")
        self.assertEqual(click_pkts[-1]["comment"], "Promote primary settlement CTA")

        # Phase 5: `design init --lock 2`, `--lint`, and Hook Lifecycle Enforcement
        survivor_slug = protos[1]["archetype"]
        lock_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "init",
                "--lock",
                "2",
                "--dir",
                str(self.project_dir),
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(lock_proc.returncode, 0, lock_proc.stderr)
        locked = json.loads(lock_proc.stdout)
        self.assertEqual(locked["status"], "locked")
        self.assertEqual(locked["archetype"], survivor_slug)
        self.assertFalse((self.project_dir / "app" / "proto-1").exists())
        self.assertFalse((self.project_dir / "app" / "proto-3").exists())
        self.assertFalse((self.project_dir / ".design" / "protos").exists())

        lint_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "init",
                "--lint",
                "--dir",
                str(self.project_dir),
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(lint_proc.returncode, 0, lint_proc.stdout or lint_proc.stderr)
        self.assertTrue(json.loads(lint_proc.stdout)["valid"])

        # PostToolUse (`agent-do-design-check.py` + `agent-do-touch-ledger.py`) & Stop (`agent-do-design-stop-gate.py`)
        # 5a. Write a template-cliche UI file -> PostToolUse `design-check` flags defects in <1s & touch_ledger records it
        time.sleep(0.05)
        ui_component = self.project_dir / "src" / "components" / "BerthCard.tsx"
        ui_component.parent.mkdir(parents=True, exist_ok=True)
        ui_component.write_text(
            "export function BerthCard() {\n"
            '  return <div className="bg-[#FAF8F5] transition-all duration-700"><h1>Fast <em>AI</em></h1></div>;\n'
            "}\n",
            encoding="utf-8",
        )
        hook_event = {
            "hook_event_name": "PostToolUse",
            "session_id": "e2e-dogfood-session",
            "cwd": str(self.project_dir),
            "tool_name": "Write",
            "tool_input": {"file_path": str(ui_component)},
        }
        self._run_hook(TOUCH_LEDGER_HOOK, hook_event, env)
        check_out = self._run_hook(DESIGN_CHECK_HOOK, hook_event, env)
        check_ctx = check_out.get("hookSpecificOutput", {}).get("additionalContext", "")
        self.assertIn("cream-palette", check_ctx)

        # 5b. Stop gate blocks turn completion because `BerthCard.tsx` mtime is newer than the earlier receipt!
        stop_blocked = self._run_hook(
            STOP_GATE_HOOK,
            {
                "hook_event_name": "Stop",
                "session_id": "e2e-dogfood-session",
                "cwd": str(self.project_dir),
                "stop_hook_active": False,
            },
            env,
        )
        self.assertEqual(stop_blocked.get("decision"), "block")
        self.assertIn("BerthCard.tsx", stop_blocked.get("reason", ""))

        # 5c. Fix `BerthCard.tsx` to use DESIGN.md tokens, verify `design-check` is silent, re-run live `design audit`, and verify Stop gate passes!
        ui_component.write_text(
            "export function BerthCard() {\n"
            '  return <section className="bg-[var(--color-surface)] text-[var(--color-on-surface)]"><h2>Berth 14 Settlement</h2></section>;\n'
            "}\n",
            encoding="utf-8",
        )
        self._run_hook(TOUCH_LEDGER_HOOK, hook_event, env)
        clean_check_out = self._run_hook(DESIGN_CHECK_HOOK, hook_event, env)
        self.assertEqual(clean_check_out, {})

        reaudit_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "audit",
                f"{self.server.base_url}/proto-2",
                "--design",
                str(design_md),
                "--viewports",
                "375x812,1440x900",
                "--no-vision",
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=90,
        )
        self.assertEqual(reaudit_proc.returncode, 0, reaudit_proc.stdout)

        stop_passed = self._run_hook(
            STOP_GATE_HOOK,
            {
                "hook_event_name": "Stop",
                "session_id": "e2e-dogfood-session",
                "cwd": str(self.project_dir),
                "stop_hook_active": False,
            },
            env,
        )
        self.assertEqual(stop_passed, {})

    def test_02_live_gemini_vision_audit_when_google_api_key_available(self) -> None:
        if not os.environ.get("GOOGLE_API_KEY"):
            self.skipTest(
                "GOOGLE_API_KEY not set in environment; skipping live Gemini vision check"
            )

        env = self._base_env("e2e-live-vision-session")
        design_md = self.project_dir / "DESIGN.md"
        if not design_md.is_file():
            subprocess.run(
                [
                    str(ROOT_DIR / "agent-do"),
                    "design",
                    "init",
                    "--archetype",
                    "almanac",
                    "--dir",
                    str(self.project_dir),
                    "--json",
                ],
                cwd=self.project_dir,
                env=env,
                check=True,
                capture_output=True,
            )

        vision_proc = subprocess.run(
            [
                str(ROOT_DIR / "agent-do"),
                "design",
                "audit",
                f"{self.server.base_url}/proto-2",
                "--design",
                str(design_md),
                "--viewports",
                "1440x900",
                "--json",
            ],
            cwd=self.project_dir,
            env=env,
            text=True,
            capture_output=True,
            timeout=120,
        )
        self.assertIn(
            vision_proc.returncode,
            (0, 1),
            f"Live vision audit crashed unexpectedly: {vision_proc.stderr}",
        )
        report = json.loads(vision_proc.stdout)
        self.assertIn("vision", report)
        self.assertNotEqual(report["vision"].get("status"), "skipped_no_vision_flag")


if __name__ == "__main__":
    unittest.main()

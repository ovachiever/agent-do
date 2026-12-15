"""First-principles unit, live headless browser, spatial vision fusion, and 4-runtime hook tests for `agent-do design audit`."""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import zlib

TOOL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TOOL_DIR.parent.parent
LIB_DIR = REPO_ROOT / "lib"

for _p in (str(TOOL_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ai_router  # noqa: E402
import design_audit  # noqa: E402

DESIGN_CHECK_HOOK = REPO_ROOT / "hooks" / "claude" / "agent-do-design-check.py"
STOP_GATE_HOOK = REPO_ROOT / "hooks" / "claude" / "agent-do-design-stop-gate.py"
TOUCH_LEDGER_HOOK = REPO_ROOT / "hooks" / "claude" / "agent-do-touch-ledger.py"
PROMPT_ROUTER_HOOK = REPO_ROOT / "hooks" / "claude" / "agent-do-prompt-router.py"


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _make_rgba_data_uri(
    width: int,
    height: int,
    opaque_box: tuple[int, int, int, int],
    rgba: tuple[int, int, int, int] = (34, 48, 62, 240),
) -> str:
    """Build a genuine stdlib RGBA PNG data URI with opaque pixels inside `opaque_box` (x0, y0, x1, y1) and alpha=0 elsewhere."""
    x0, y0, x1, y1 = opaque_box
    rows = bytearray()
    r, g, b, a = rgba
    for y in range(height):
        rows.append(0)  # Filter 0 (None)
        in_y = y0 <= y < y1
        for x in range(width):
            if in_y and x0 <= x < x1:
                rows.extend((r, g, b, a))
            else:
                rows.extend((0, 0, 0, 0))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + _png_chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


AUTHENTIC_DESIGN_MD = """---
version: "1.0"
name: "Harbor Freight Settlement Ledger"
status: locked
description: "Maritime customs & demurrage settlement workbench on cool slate stock with 1px rules and tabular numerals."
craft:
  mode: operate
  archetype: almanac
  axes: mid/serif-editorial/chromatic-vermilion
  posture: restrained
  macrostructure: workbench
  grid: "70-30-asymmetric"
  cards_policy: interactive-only
  motion_budget:
    state_ms: [150, 220]
    view_transitions: native
    springs: gesture-only
    scroll_fade_ins: forbidden
colors:
  surface: "oklch(94% 0.008 245)"
  surface-sheet: "oklch(98% 0.004 245)"
  on-surface: "oklch(17% 0.020 245)"
  muted: "oklch(37% 0.016 245)"
  rule: "oklch(74% 0.013 245)"
  primary: "oklch(45% 0.165 28)"
  on-primary: "oklch(98% 0.004 245)"
typography:
  headline-display:
    fontFamily: "Georgia"
    fontSize: "clamp(1.75rem, 4.4vw, 3.5rem)"
    fontWeight: 700
    lineHeight: 1.06
    letterSpacing: "-0.025em"
  body-md:
    fontFamily: "Georgia"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.55
  data-numeral:
    fontFamily: "Menlo"
    fontSize: "0.875rem"
    fontWeight: 500
    lineHeight: 1.45
rounded:
  none: "0px"
  sm: "2px"
spacing:
  sm: "8px"
  md: "16px"
  lg: "32px"
motion:
  state-change:
    duration: "160ms"
    timingFunction: "cubic-bezier(0.2, 0, 0, 1)"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.sm}"
    padding: "12px"
---

## Overview
Harbor Ledger settles container demurrage invoices across port terminals.

## Voice & Content Strategy
Settle port demurrage vouchers against live berth timestamps before vessel departure.
"""


class ProbeHygieneTests(unittest.TestCase):
    def test_probe_is_space_indented_and_declares_all_63_rules(self) -> None:
        src = (TOOL_DIR / "audit-probe.js").read_text(encoding="utf-8")
        self.assertNotIn(
            "\t", src, "audit-probe.js must contain zero raw tab characters"
        )
        self.assertNotIn("\r", src, "audit-probe.js must contain zero carriage returns")
        self.assertNotIn(
            "`", src, "audit-probe.js must contain zero backticks for bash eval safety"
        )
        self.assertEqual(re.findall(r"\$[{(\w]", src), [])

        cliche_block = re.search(r"const CLICHE_RULE_IDS = \[(.*?)\];", src, re.S)
        qual_block = re.search(r"const QUALITY_RULE_IDS = \[(.*?)\];", src, re.S)
        self.assertIsNotNone(cliche_block)
        self.assertIsNotNone(qual_block)
        cliche_ids = re.findall(r'"([^"]+)"', cliche_block.group(1))
        qual_ids = re.findall(r'"([^"]+)"', qual_block.group(1))
        self.assertEqual(
            len(cliche_ids),
            29,
            f"Expected 29 template-cliche rules, got {len(cliche_ids)}",
        )
        self.assertEqual(
            len(qual_ids), 34, f"Expected 34 quality rules, got {len(qual_ids)}"
        )
        self.assertEqual(len(set(cliche_ids) | set(qual_ids)), 63)


class FastAuditTests(unittest.TestCase):
    def test_fast_audit_catches_slop_under_100ms_and_passes_clean_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / "DESIGN.md").write_text(AUTHENTIC_DESIGN_MD, encoding="utf-8")

            sloppy_tsx = root / "src" / "Landing.tsx"
            sloppy_tsx.parent.mkdir(parents=True)
            sloppy_tsx.write_text(
                """export function Landing() {
  return (
    <main className="bg-[#FAF8F5] text-[#1a1a1a]">
      <div className="rounded-full uppercase tracking-widest border px-3 py-1">AI Platform</div>
      <h1 className="bg-clip-text text-transparent bg-indigo-600">Build <em>faster</em> today</h1>
      <p>Not a spreadsheet. Just clarity. Seamlessly elevate your workflow.</p>
      <img src="https://placehold.co/600x400" alt="demo" />
      <section data-aos="fade-up" className="grid grid-cols-3 gap-6">
        <div className="rounded-xl border bg-card p-6 transition-all duration-500">One</div>
        <div className="rounded-xl border bg-card p-6 transition-all duration-500">Two</div>
        <div className="rounded-xl border bg-card p-6 transition-all duration-500">Three</div>
      </section>
    </main>
  );
}
""",
                encoding="utf-8",
            )

            t0 = time.perf_counter()
            report = design_audit.fast_audit_files([sloppy_tsx], cwd=root)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            self.assertLess(
                elapsed_ms, 100.0, f"--fast exceeded 100ms budget ({elapsed_ms:.1f}ms)"
            )
            self.assertFalse(report["clean"])
            rules = {d["rule_id"] for d in report["defects"]}
            expected = {
                "cream-palette",
                "ai-color-palette",
                "gradient-text",
                "hero-eyebrow-chip",
                "italic-word-in-h1",
                "gray-placeholder-box",
                "scroll-fade-spam",
                "static-card-grid",
                "transition-all",
                "motion-duration-bounds",
                "aphoristic-cadence",
                "marketing-buzzword",
            }
            self.assertTrue(
                expected.issubset(rules),
                f"Missing expected fast rules: {expected - rules} (got {rules})",
            )

            clean_tsx = root / "src" / "Workbench.tsx"
            clean_tsx.write_text(
                """export function Workbench() {
  return (
    <main className="bg-[var(--color-surface)] text-[var(--color-on-surface)]">
      <header className="border-b border-[var(--color-rule)] py-8">
        <h1>Berth Demurrage Settlement Ledger</h1>
        <p>Reconcile container gate-out timestamps against terminal tariff schedules.</p>
      </header>
      <button
        type="button"
        onClick={() => {}}
        className="bg-[var(--color-primary)] text-[var(--color-on-primary)] px-4 py-3 transition-colors duration-150"
      >
        Approve Tariff Voucher
      </button>
    </main>
  );
}
""",
                encoding="utf-8",
            )
            t1 = time.perf_counter()
            clean_report = design_audit.fast_audit_files([clean_tsx], cwd=root)
            clean_ms = (time.perf_counter() - t1) * 1000.0
            self.assertLess(clean_ms, 100.0)
            self.assertTrue(clean_report["clean"], clean_report["defects"])
            self.assertEqual(clean_report["defects"], [])

    def test_fast_audit_validates_design_md_broken_refs_and_contrast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            bad_design = root / "DESIGN.md"
            bad_design.write_text(
                """---
name: "Broken Tokens"
colors:
  primary: "#cccccc"
  on-primary: "#dddddd"
  broken: "{colors.does-not-exist}"
typography:
  body:
    fontFamily: "Georgia"
    fontSize: "1rem"
components:
  cta:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
---
""",
                encoding="utf-8",
            )
            report = design_audit.fast_audit_files([bad_design], cwd=root)
            self.assertFalse(report["clean"])
            rules = {d["rule_id"] for d in report["defects"]}
            self.assertIn("broken-ref", rules)
            self.assertIn("contrast-ratio", rules)


class LiveBrowserAuditTests(unittest.TestCase):
    def _run_cli_audit(
        self,
        html_path: Path,
        *,
        design_path: Path | None = None,
        no_vision: bool = True,
        bolder: str | None = None,
        agent_do_home: Path,
    ) -> tuple[int, dict]:
        args = argparse.Namespace(
            url=str(html_path),
            fast=None,
            routes=None,
            bolder=bolder,
            design=design_path,
            viewports="375x812,768x1024,1440x900",
            no_vision=no_vision,
            json=True,
        )
        buf = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {
                "AGENT_DO_HOME": str(agent_do_home),
                "CLAUDE_SESSION_ID": "audit-live-test-session",
            },
            clear=False,
        ):
            with mock.patch("sys.stdout", buf):
                code = design_audit.run_audit(args)
        return code, json.loads(buf.getvalue())

    def test_template_cliche_page_exits_1_and_flags_every_defect_class(self) -> None:
        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as tmp:
            # Place scratch dir under .dev so repo stays clean if inspected
            work = Path(tmp)
            home = work / "agent-do-home"
            # Opaque cutout pixels cover top-left (0..320, 0..220) right on top of the hero H1!
            occluding_fg_uri = _make_rgba_data_uri(400, 260, (0, 0, 360, 220))

            slop_html = work / "slop.html"
            slop_html.write_text(
                f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 32px;
    background: #FAF8F5;
    color: #241E1A;
    font-family: Georgia, serif;
  }}
  .hero-stage {{
    position: relative;
    padding: 24px 0 40px;
  }}
  .eyebrow-pill {{
    display: inline-block;
    border-radius: 999px;
    background: #C85A32;
    color: #FFF8F2;
    padding: 6px 14px;
    font-size: 12px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    margin-bottom: 12px;
  }}
  h1 {{
    position: relative;
    z-index: 1;
    margin: 0 0 16px;
    font-size: 44px;
    line-height: 1.1;
  }}
  .fg-cutout {{
    position: absolute;
    top: 20px;
    left: 0;
    width: 340px;
    height: 180px;
    z-index: 3;
    pointer-events: none;
  }}
  .orphan-copy {{
    width: 15ch;
    font-family: monospace;
    font-size: 16px;
    line-height: 1.5;
    margin: 16px 0;
  }}
  .low-contrast-copy {{
    color: #B8B0A4;
    font-size: 15px;
    line-height: 1.5;
  }}
  .card-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 20px;
    margin-top: 28px;
  }}
  .static-card {{
    border-radius: 16px;
    border: 1px solid #E2D9CE;
    background: #FFFFFF;
    padding: 24px;
    transition: all 500ms ease;
  }}
  .dead-scroll-reveal {{
    opacity: 0;
    margin-top: 24px;
    padding: 24px;
  }}
</style>
</head>
<body>
  <next-route-announcer id="announcer"></next-route-announcer>
  <script>
    const host = document.getElementById("announcer");
    if (host && !host.shadowRoot) {{
      const sr = host.attachShadow({{ mode: "open" }});
      const inner = document.createElement("div");
      inner.setAttribute("aria-live", "assertive");
      sr.appendChild(inner);
    }}
  </script>
  <main>
    <section class="hero-stage" data-asset-kind="depth-stage" style="--bleed: 24px; --max-shift: 12px;">
      <div class="eyebrow-pill">Introducing v2</div>
      <h1>Orchestrate <em>autonomous</em> freight settlements</h1>
      <img class="fg-cutout" data-depth-layer="fg" src="{occluding_fg_uri}" alt="Foreground crane cutout">
      <p class="orphan-copy">alpha beta gamma</p>
      <p class="low-contrast-copy">Muted pale copy failing WCAG contrast on cream paper stock.</p>
    </section>
    <section class="card-grid">
      <div class="static-card"><h3>Automated Ingestion</h3><p>Parses manifests.</p></div>
      <div class="static-card"><h3>Smart Matching</h3><p>Validates tariffs.</p></div>
      <div class="static-card"><h3>Instant Audit</h3><p>Exports ledgers.</p></div>
    </section>
    <section class="dead-scroll-reveal" data-aos="fade-up">
      <h2>Hidden Scroll Section</h2>
      <p>Users without JS scroll observer triggers never see this copy.</p>
    </section>
  </main>
</body>
</html>
""",
                encoding="utf-8",
            )

            code, report = self._run_cli_audit(slop_html, agent_do_home=home)
            self.assertEqual(code, 1)
            self.assertFalse(report["clean"])
            self.assertEqual(report["rules_checked"], 63)

            flagged = {d["rule_id"] for d in report["defects"]}
            must_flag = {
                "cream-palette",
                "hero-eyebrow-chip",
                "italic-word-in-h1",
                "static-card-grid",
                "transition-all",
                "motion-duration-bounds",
                "scroll-fade-spam",
                "content-hidden-at-rest",
                "straggler",
                "low-contrast",
                "foreground-plate-text-occlusion",
            }
            self.assertTrue(
                must_flag.issubset(flagged),
                f"Slop page missed defect classes: {must_flag - flagged} (flagged={flagged})",
            )

            receipt = json.loads(
                Path(report["receipt_path"]).read_text(encoding="utf-8")
            )
            self.assertFalse(receipt["clean"])
            self.assertGreater(receipt["error_count"], 0)

    def test_authentic_editorial_workbench_page_exits_0_and_writes_clean_receipt(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as tmp:
            work = Path(tmp)
            home = work / "agent-do-home"
            design_md = work / "DESIGN.md"
            design_md.write_text(AUTHENTIC_DESIGN_MD, encoding="utf-8")

            # Foreground plate has opaque pixels ONLY on far right (240..320), completely clear of left-column H1/CTA!
            clean_fg_uri = _make_rgba_data_uri(320, 200, (245, 20, 315, 190))

            clean_html = work / "authentic.html"
            clean_html.write_text(
                f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {{
    --color-surface: oklch(94% 0.008 245);
    --color-sheet: oklch(98% 0.004 245);
    --color-ink: oklch(17% 0.020 245);
    --color-muted: oklch(37% 0.016 245);
    --color-rule: oklch(74% 0.013 245);
    --color-primary: oklch(45% 0.165 28);
    --color-on-primary: oklch(98% 0.004 245);
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--color-surface);
    color: var(--color-ink);
    font-family: Georgia, serif;
    font-size: 16px;
    line-height: 1.55;
  }}
  .shell {{
    max-width: 1240px;
    margin: 0 auto;
    padding: 24px clamp(20px, 4vw, 48px) 64px;
  }}
  .topbar {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px 16px;
    justify-content: space-between;
    align-items: center;
    padding-bottom: 16px;
    border-bottom: 1px solid var(--color-rule);
    font-family: Menlo, monospace;
    font-size: 14px;
  }}
  .topbar span {{
    white-space: nowrap;
  }}
  .hero-grid {{
    display: grid;
    grid-template-columns: 7fr 3fr;
    gap: 32px;
    padding: 40px 0;
    border-bottom: 1px solid var(--color-rule);
    align-items: start;
  }}
  @media (max-width: 820px) {{
    .hero-grid {{
      grid-template-columns: minmax(0, 1fr);
    }}
  }}
  h1 {{
    margin: 0 0 16px;
    font-family: Georgia, serif;
    font-size: clamp(1.75rem, 4.4vw, 3.5rem);
    font-weight: 700;
    line-height: 1.08;
    letter-spacing: -0.025em;
    text-wrap: balance;
    max-width: 18ch;
  }}
  .lede {{
    margin: 0 0 24px;
    color: var(--color-muted);
    font-size: 16px;
    line-height: 1.55;
    max-width: 52ch;
  }}
  .cta {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: 48px;
    min-width: 196px;
    padding: 12px 22px;
    border: none;
    border-radius: 2px;
    background: var(--color-primary);
    color: var(--color-on-primary);
    font-family: Menlo, monospace;
    font-size: 14px;
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
    transition: background-color 160ms cubic-bezier(0.2, 0, 0, 1);
  }}
  .depth-stage {{
    position: relative;
    overflow: hidden;
    height: 180px;
    background: var(--color-sheet);
    border-top: 1px solid var(--color-rule);
    border-bottom: 1px solid var(--color-rule);
    --bleed: 28px;
    --max-shift: 14px;
  }}
  .depth-plate {{
    position: absolute;
    inset: -28px;
    width: calc(100% + 56px);
    height: calc(100% + 56px);
    object-fit: cover;
    animation-timeline: view();
  }}
  .ledger-rows {{
    padding-top: 28px;
  }}
  h2 {{
    margin: 0 0 16px;
    font-size: 24px;
    line-height: 1.25;
    text-wrap: balance;
  }}
  .row {{
    display: grid;
    grid-template-columns: 2fr 1fr 1fr;
    gap: 16px;
    padding: 14px 0;
    border-top: 1px solid var(--color-rule);
    font-family: Menlo, monospace;
    font-size: 14px;
  }}
  @media (max-width: 600px) {{
    .row {{
      grid-template-columns: 1fr;
      gap: 4px;
    }}
  }}
</style>
</head>
<body>
  <div class="shell">
    <header class="topbar">
      <span>OAKLAND // T-24</span>
      <span>14 CLEARED</span>
    </header>
    <main>
      <section class="hero-grid">
        <div>
          <h1>Berth Tariff &amp; Demurrage Settlement&nbsp;Ledger</h1>
          <p class="lede">Verify container gate-out timestamps against terminal tariff schedules before&nbsp;departure.</p>
          <button class="cta" type="button">Settle Tariff Batch</button>
        </div>
        <div class="depth-stage" data-asset-kind="depth-stage" data-focal-bbox="[100, 150, 900, 880]">
          <img class="depth-plate" data-depth-layer="fg" src="{clean_fg_uri}" alt="Vessel hull silhouette plate">
        </div>
      </section>
      <section class="ledger-rows">
        <h2>Open Container Tariff&nbsp;Variances</h2>
        <div class="row"><span>MSCU-849201-4</span><span>Berth 24</span><span>USD 1,420.00</span></div>
        <div class="row"><span>HLXU-330194-9</span><span>Berth 19</span><span>USD 640.00</span></div>
      </section>
    </main>
  </div>
</body>
</html>
""",
                encoding="utf-8",
            )

            code, report = self._run_cli_audit(
                clean_html, design_path=design_md, agent_do_home=home
            )
            self.assertEqual(
                code,
                0,
                f"Authentic page had unexpected defects: {json.dumps(report['defects'], indent=2)}",
            )
            self.assertTrue(report["clean"])
            self.assertEqual(report["error_count"], 0)

            receipt_file = Path(report["receipt_path"])
            self.assertTrue(receipt_file.is_file())
            receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
            self.assertTrue(receipt["clean"])
            self.assertEqual(receipt["error_count"], 0)
            self.assertEqual(receipt["session_key"], "audit-live-test-session")

    def test_mocked_pass1_unanchored_vision_fuses_box2d_to_react19_source(self) -> None:
        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as tmp:
            work = Path(tmp)
            home = work / "agent-do-home"
            html_path = work / "fusion.html"
            html_path.write_text(
                """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 32px; background: #14181D; color: #F2F5F8; font-family: Georgia, serif; }
  h1 { margin: 0 0 20px; font-size: 44px; line-height: 1.1; }
  p { font-size: 16px; line-height: 1.55; max-width: 50ch; }
  #cta-btn {
    margin-top: 20px;
    min-height: 48px;
    min-width: 180px;
    padding: 12px 24px;
    background: #C94A29;
    color: #FFFFFF;
    border: none;
    font-size: 15px;
    white-space: nowrap;
  }
</style>
</head>
<body>
  <main>
    <h1 id="hero-title">Customs Clearance Ledger</h1>
    <p>Match bill-of-lading manifests against live terminal crane discharge events.</p>
    <button id="cta-btn" type="button">Release Manifest</button>
  </main>
  <script>
    const btn = document.getElementById("cta-btn");
    const fakeFiber = {
      type: function ReleaseButton() {},
      _debugStack: {
        stack: "Error: react-stack-top-frame\\n    at button\\n    at ReleaseButton (http://localhost:3000/src/components/ReleaseButton.tsx:74:11)"
      },
      return: {
        type: { displayName: "HeroActions" },
        return: null
      }
    };
    btn["__reactFiber" + "$test19"] = fakeFiber;
  </script>
</body>
</html>
""",
                encoding="utf-8",
            )

            captured_calls: list[dict] = []

            def _fake_llm_call(
                role, messages, *, json_schema=None, images=None, **kwargs
            ):
                captured_calls.append(
                    {
                        "role": role,
                        "messages": messages,
                        "images": images,
                        "schema": json_schema,
                    }
                )
                # Button sits near left ~32..220px, top ~160..220px on 1440x900 => box_2d ~ [175, 22, 245, 160]
                vision_payload = {
                    "specificity_verdict": "authored",
                    "specificity_score": 84,
                    "holistic_critique": "Strong dark slate contrast, minor optical crowding near primary CTA.",
                    "findings": [
                        {
                            "viewport": "1440x900",
                            "defect_class": "optical-crowding",
                            "severity": "error",
                            "box_2d": [165, 22, 245, 155],
                            "visual_diagnosis": "Primary CTA visually crowds neighboring rule baseline.",
                            "fix_hint": "Increase top margin above ReleaseButton to var(--space-lg).",
                        }
                    ],
                }
                return ai_router.LLMResponse(
                    text=json.dumps(vision_payload),
                    provider="google",
                    model="gemini-4-neon",
                    raw=vision_payload,
                )

            with mock.patch.object(ai_router, "ai_requested", return_value=True):
                with mock.patch.object(
                    ai_router, "llm_call", side_effect=_fake_llm_call
                ):
                    code, report = self._run_cli_audit(
                        html_path, no_vision=False, agent_do_home=home
                    )

            self.assertEqual(len(captured_calls), 1)
            self.assertEqual(captured_calls[0]["role"], "vision")
            self.assertEqual(len(captured_calls[0]["images"]), 3)
            prompt_blob = json.dumps(captured_calls[0]["messages"])
            # Prove Pass 1 is unanchored: zero Pass 2 rule IDs leaked into the vision prompt!
            self.assertNotIn("straggler", prompt_blob)
            self.assertNotIn("static-card-grid", prompt_blob)

            self.assertEqual(code, 1)
            vision_defects = [d for d in report["defects"] if d["category"] == "vision"]
            self.assertEqual(len(vision_defects), 1)
            vd = vision_defects[0]
            self.assertEqual(vd["selector"], "#cta-btn")
            self.assertEqual(vd["source"], "src/components/ReleaseButton.tsx:74:11")
            self.assertEqual(vd["component"], "<HeroActions> > <ReleaseButton>")

    def test_bolder_skeleton_test_flags_flat_section_conviction_gaps(self) -> None:
        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as tmp:
            work = Path(tmp)
            home = work / "agent-do-home"
            flat_html = work / "flat.html"
            flat_html.write_text(
                """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  body { margin: 0; padding: 32px; background: #F4F5F7; color: #1A1D21; font-family: Georgia, serif; }
  h1 { font-size: 40px; line-height: 1.1; margin: 0 0 24px; }
  section { padding: 16px 0; background: #F4F5F7; }
  #flat-section { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
  #flat-section h2 { font-size: 18px; margin: 0 0 4px; }
  #flat-section p { font-size: 16px; line-height: 1.5; margin: 0; }
</style>
</head>
<body>
  <main>
    <h1> Freight Tariff Index </h1>
    <section id="flat-section">
      <div><h2>Berth Alpha</h2><p> Uniform density block one. </p></div>
      <div><h2>Berth Beta</h2><p> Uniform density block two. </p></div>
      <div><h2>Berth Gamma</h2><p> Uniform density block three. </p></div>
    </section>
  </main>
</body>
</html>
""",
                encoding="utf-8",
            )
            _code, report = self._run_cli_audit(
                flat_html, bolder="#flat-section", agent_do_home=home
            )
            self.assertIn("bolder_skeleton", report)
            bs = report["bolder_skeleton"]
            self.assertTrue(bs["found"])
            self.assertFalse(bs["passed"])
            self.assertGreaterEqual(len(bs["conviction_gaps"]), 1)
            self.assertIn("Scope is sovereign", bs["recommendation"])

    def test_per_route_chunked_vision_proto_context_and_fail_closed_gate(self) -> None:
        import threading

        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as tmp:
            work = Path(tmp)
            home = work / "agent-do-home"
            design_md = work / "DESIGN.md"
            design_md.write_text(AUTHENTIC_DESIGN_MD, encoding="utf-8")

            protos_dir = work / ".design" / "protos"
            protos_dir.mkdir(parents=True)
            proto_archetypes = {
                1: ("werkstatt", "05-workbench", "light/neo-grotesk/warm-vermilion"),
                2: ("ledger", "04-stat-led", "mid/monospace-technical/warm-amber"),
                3: ("oscilloscope", "19-map-diagram", "dark/geometric-sharp/cool-cyan"),
            }
            shot_list: list[dict] = []
            for k, (slug, macro, triple) in proto_archetypes.items():
                (protos_dir / f"proto-{k}.json").write_text(
                    json.dumps(
                        {
                            "round": 1,
                            "project_name": "Acme Dispatch",
                            "project_summary": "Warehouse parcel dispatch workbench.",
                            "archetype": slug,
                            "triple": triple,
                            "macrostructure": macro,
                            "grid": "12-column",
                            "section_sequence": ["toolbar", "ledger"],
                            "archetype_data": {
                                "slug": slug,
                                "mode": "operate",
                                "colors": {"surface": "oklch(94% 0.01 240)"},
                                "typography": {
                                    "body": {"fontFamily": "Georgia, serif"}
                                },
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                for vp in ("375x812", "768x1024", "1440x900"):
                    png_file = work / f"p{k}-{vp}.png"
                    png_file.write_bytes(b"\x89PNG\r\n\x1a\n")
                    shot_list.append(
                        {
                            "route": f"http://127.0.0.1:3000/proto-{k}",
                            "viewport": vp,
                            "size": tuple(int(x) for x in vp.split("x")),
                            "path": png_file,
                        }
                    )

            # 1. 3 routes x 3 viewports = 9 images -> 3 parallel calls of 3 images each (never 1 call of 9!),
            #    each receiving its own proto-K archetype summary, with 1 automatic retry on transient timeout.
            lock = threading.Lock()
            calls: list[dict] = []
            proto2_attempts = 0

            def _chunked_llm_call(
                role, messages, *, json_schema=None, images=None, **kwargs
            ):
                nonlocal proto2_attempts
                prompt_text = json.dumps(messages)
                with lock:
                    calls.append(
                        {
                            "role": role,
                            "image_count": len(images or []),
                            "prompt": prompt_text,
                        }
                    )
                    if "/proto-2" in prompt_text:
                        proto2_attempts += 1
                        if proto2_attempts == 1:
                            raise TimeoutError("transient 504 gateway timeout")
                payload = {
                    "specificity_verdict": "authored",
                    "specificity_score": 88,
                    "holistic_critique": "Crisp operational density.",
                    "findings": [],
                }
                return ai_router.LLMResponse(
                    text=json.dumps(payload),
                    provider="google",
                    model="gemini-4-neon",
                    raw=payload,
                )

            with mock.patch.object(ai_router, "ai_requested", return_value=True):
                with mock.patch.object(
                    ai_router, "llm_call", side_effect=_chunked_llm_call
                ):
                    vis = design_audit.run_spatial_vision_pass(
                        shot_list,
                        "Root DESIGN.md fallback summary",
                        located_design=design_md,
                    )

            self.assertEqual(vis["status"], "completed")
            # 3 routes + 1 retry on /proto-2 = 4 calls, every call <= 3 images!
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(c["image_count"] == 3 for c in calls), calls)
            self.assertEqual(len(vis["by_route"]), 3)
            for k, (slug, macro, _triple) in proto_archetypes.items():
                route_key = f"http://127.0.0.1:3000/proto-{k}"
                self.assertEqual(vis["by_route"][route_key]["status"], "completed")
                matching_prompts = [
                    c["prompt"] for c in calls if f"/proto-{k}" in c["prompt"]
                ]
                self.assertTrue(matching_prompts)
                self.assertIn(f"archetype={slug}", matching_prompts[0])
                self.assertIn(f"macrostructure={macro}", matching_prompts[0])

            # 2. Live audit: credentialed vision timeout after retry fails closed (clean == False, exit 1, P1 vision-pass-failed)
            clean_page = work / "clean_vision_gate.html"
            clean_page.write_text(
                """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {
    --c-bg: oklch(94% 0.008 245);
    --c-ink: oklch(17% 0.020 245);
    --c-primary: oklch(45% 0.165 28);
    --c-on-primary: oklch(98% 0.004 245);
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 28px; background: var(--c-bg); color: var(--c-ink); font-family: Georgia, serif; font-size: 16px; line-height: 1.55; }
  main { max-width: 960px; margin: 0 auto; }
  h1 { margin: 0 0 16px; font-size: clamp(1.8rem, 4vw, 3rem); line-height: 1.1; text-wrap: balance; }
  p { margin: 0 0 20px; max-width: 52ch; }
  button { min-height: 48px; min-width: 180px; padding: 12px 20px; border: none; border-radius: 2px; background: var(--c-primary); color: var(--c-on-primary); font-family: Menlo, monospace; font-size: 14px; white-space: nowrap; }
</style>
</head>
<body>
  <main>
    <h1>Harbor Tariff&nbsp;Ledger</h1>
    <p>Settle port demurrage vouchers against live berth timestamps before vessel&nbsp;departure.</p>
    <button type="button">Settle Voucher</button>
  </main>
</body>
</html>
""",
                encoding="utf-8",
            )

            timeout_calls = 0

            def _always_timeout(*_a, **_kw):
                nonlocal timeout_calls
                timeout_calls += 1
                raise TimeoutError("vision provider request timed out")

            with mock.patch.object(ai_router, "ai_requested", return_value=True):
                with mock.patch.object(
                    ai_router, "llm_call", side_effect=_always_timeout
                ):
                    code_fail, rep_fail = self._run_cli_audit(
                        clean_page,
                        design_path=design_md,
                        no_vision=False,
                        agent_do_home=home,
                    )

            self.assertEqual(timeout_calls, 2)  # initial attempt + 1 automatic retry
            self.assertEqual(code_fail, 1)
            self.assertFalse(rep_fail["clean"])
            v_defects = [
                d for d in rep_fail["defects"] if d["rule_id"] == "vision-pass-failed"
            ]
            self.assertEqual(len(v_defects), 1)
            self.assertEqual(v_defects[0]["severity"], "error")
            self.assertEqual(v_defects[0]["priority"], "P1")
            fail_receipt = json.loads(
                Path(rep_fail["receipt_path"]).read_text(encoding="utf-8")
            )
            self.assertFalse(fail_receipt["clean"])

            # 3. Missing credentials (`no_credentials`) stays non-blocking (`clean == True`, exit 0)
            def _no_creds(*_a, **_kw):
                raise RuntimeError("no configured provider credential for role vision")

            with mock.patch.object(ai_router, "ai_requested", return_value=True):
                with mock.patch.object(ai_router, "llm_call", side_effect=_no_creds):
                    code_skip, rep_skip = self._run_cli_audit(
                        clean_page,
                        design_path=design_md,
                        no_vision=False,
                        agent_do_home=home,
                    )

            self.assertEqual(code_skip, 0, rep_skip["defects"])
            self.assertTrue(rep_skip["clean"])
            self.assertEqual(rep_skip["vision"]["status"], "skipped")
            self.assertEqual(rep_skip["vision"]["reason"], "no_credentials")


class HookIntegrationTests(unittest.TestCase):
    def _clean_env(self, home: Path, session_id: str) -> dict[str, str]:
        env = dict(os.environ)
        for var in (
            "CLAUDE_SESSION_ID",
            "CODEX_THREAD_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_ROOT_CONVERSATION_ID",
            "CURSOR_SESSION_ID",
            "CURSOR_TRACE_ID",
            "AGENT_DO_COORD_SESSION",
        ):
            env.pop(var, None)
        env["AGENT_DO_HOME"] = str(home)
        env["CLAUDE_SESSION_ID"] = session_id
        return env

    def _run_hook(self, script: Path, payload: dict, env: dict[str, str]) -> dict:
        proc = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def test_posttooluse_design_check_flags_slop_and_skips_backend_or_tests(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            repo = root / "app"
            (repo / ".git").mkdir(parents=True)
            env = self._clean_env(home, "hook-check-sess")

            # 1. Backend .py edit -> zero stdout
            py_file = repo / "server" / "api.py"
            py_file.parent.mkdir(parents=True)
            py_file.write_text("x = '#FAF8F5'\n", encoding="utf-8")
            out_py = self._run_hook(
                DESIGN_CHECK_HOOK,
                {
                    "hook_event_name": "PostToolUse",
                    "session_id": "hook-check-sess",
                    "cwd": str(repo),
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(py_file)},
                },
                env,
            )
            self.assertEqual(out_py, {})

            # 2. UI test file Hero.test.tsx -> zero stdout
            test_tsx = repo / "src" / "Hero.test.tsx"
            test_tsx.parent.mkdir(parents=True)
            test_tsx.write_text(
                "<div className='bg-[#FAF8F5] transition-all' />\n", encoding="utf-8"
            )
            out_test = self._run_hook(
                DESIGN_CHECK_HOOK,
                {
                    "hook_event_name": "PostToolUse",
                    "session_id": "hook-check-sess",
                    "cwd": str(repo),
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(test_tsx)},
                },
                env,
            )
            self.assertEqual(out_test, {})

            # 3. Real UI component Hero.tsx with slop -> instant additionalContext!
            ui_tsx = repo / "src" / "Hero.tsx"
            ui_tsx.write_text(
                "export const Hero = () => <div className='bg-[#FAF8F5] transition-all duration-500'><img src='https://placehold.co/200'/></div>;\n",
                encoding="utf-8",
            )
            out_ui = self._run_hook(
                DESIGN_CHECK_HOOK,
                {
                    "hook_event_name": "PostToolUse",
                    "session_id": "hook-check-sess",
                    "cwd": str(repo),
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(ui_tsx)},
                },
                env,
            )
            ctx = out_ui["hookSpecificOutput"]["additionalContext"]
            self.assertIn("cream-palette", ctx)
            self.assertIn("transition-all", ctx)
            self.assertIn("gray-placeholder-box", ctx)
            self.assertIn("missing-design-md", ctx)

            # 4. Cursor native afterFileEdit payload -> additional_context
            out_cursor = self._run_hook(
                DESIGN_CHECK_HOOK,
                {
                    "hook_event_name": "afterFileEdit",
                    "conversation_id": "hook-check-sess",
                    "workspace_roots": [str(repo)],
                    "file_path": "src/Hero.tsx",
                },
                env,
            )
            self.assertIn("cream-palette", out_cursor["additional_context"])

    def test_stop_gate_noop_on_backend_blocks_missing_or_stale_passes_fresh_and_never_loops(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            repo = root / "app"
            (repo / "src").mkdir(parents=True)
            env = self._clean_env(home, "stop-gate-sess")

            # 1. Backend .py edit recorded in touch_ledger -> 0ms silent pass
            py_path = repo / "backend.py"
            py_path.write_text("print('ok')\n", encoding="utf-8")
            self._run_hook(
                TOUCH_LEDGER_HOOK,
                {
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(py_path)},
                },
                env,
            )
            t0 = time.perf_counter()
            res_backend = self._run_hook(
                STOP_GATE_HOOK,
                {
                    "hook_event_name": "Stop",
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "stop_hook_active": False,
                },
                env,
            )
            self.assertEqual(res_backend, {})
            self.assertLess((time.perf_counter() - t0) * 1000.0, 250.0)

            # 2. UI .tsx edit recorded with NO receipt -> blocks once!
            tsx_path = repo / "src" / "Page.tsx"
            tsx_path.write_text(
                "export default function Page() { return <main>Hi</main>; }\n",
                encoding="utf-8",
            )
            self._run_hook(
                TOUCH_LEDGER_HOOK,
                {
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "tool_name": "Edit",
                    "tool_input": {"file_path": str(tsx_path)},
                },
                env,
            )
            res_missing = self._run_hook(
                STOP_GATE_HOOK,
                {
                    "hook_event_name": "Stop",
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "stop_hook_active": False,
                },
                env,
            )
            self.assertEqual(res_missing["decision"], "block")
            self.assertIn("src/Page.tsx", res_missing["reason"])
            self.assertIn("agent-do design audit", res_missing["reason"])

            # 3. Stale clean receipt (audited_at < mtime) -> still blocks!
            receipt_dir = home / "design" / "receipts"
            receipt_dir.mkdir(parents=True, exist_ok=True)
            receipt_file = receipt_dir / "stop-gate-sess.json"
            receipt_file.write_text(
                json.dumps(
                    {
                        "clean": True,
                        "audited_at": tsx_path.stat().st_mtime - 30.0,
                        "error_count": 0,
                    }
                ),
                encoding="utf-8",
            )
            res_stale = self._run_hook(
                STOP_GATE_HOOK,
                {
                    "hook_event_name": "Stop",
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "stop_hook_active": False,
                },
                env,
            )
            self.assertEqual(res_stale["decision"], "block")
            self.assertIn("modified after the last design audit", res_stale["reason"])

            # 4. Fresh clean receipt (audited_at >= mtime) -> passes and consumes ledger!
            receipt_file.write_text(
                json.dumps(
                    {
                        "clean": True,
                        "audited_at": tsx_path.stat().st_mtime + 1.0,
                        "error_count": 0,
                    }
                ),
                encoding="utf-8",
            )
            res_fresh = self._run_hook(
                STOP_GATE_HOOK,
                {
                    "hook_event_name": "Stop",
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "stop_hook_active": False,
                },
                env,
            )
            self.assertEqual(res_fresh, {})
            ledger_file = home / "hooks" / "touched" / "stop-gate-sess.jsonl"
            self.assertEqual(ledger_file.read_text(encoding="utf-8").strip(), "")

            # 5. Infinite-loop guard: when stop_hook_active=True (or continuationActive=True), never blocks again and consumes ledger!
            receipt_file.unlink()
            self._run_hook(
                TOUCH_LEDGER_HOOK,
                {
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "tool_name": "Edit",
                    "tool_input": {"file_path": str(tsx_path)},
                },
                env,
            )
            res_active = self._run_hook(
                STOP_GATE_HOOK,
                {
                    "hook_event_name": "Stop",
                    "session_id": "stop-gate-sess",
                    "cwd": str(repo),
                    "stop_hook_active": True,
                },
                env,
            )
            self.assertEqual(res_active, {})
            self.assertEqual(ledger_file.read_text(encoding="utf-8").strip(), "")

    def test_prompt_router_design_context_adapts_to_design_md_presence(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "prompt_router_mod", PROMPT_ROUTER_HOOK
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".git").mkdir()
            missing_ctx = mod.build_design_toolkit_context(str(repo))
            self.assertIn("FIRST ACTION REQUIRED", missing_ctx)
            self.assertIn("agent-do design init", missing_ctx)

            (repo / "DESIGN.md").write_text(AUTHENTIC_DESIGN_MD, encoding="utf-8")
            present_ctx = mod.build_design_toolkit_context(str(repo))
            self.assertIn("Harbor Freight Settlement Ledger", present_ctx)
            self.assertIn("archetype=almanac", present_ctx)
            self.assertIn("agent-do design audit", present_ctx)


if __name__ == "__main__":
    unittest.main()

"""Live hot-reload source editing for `glass open --watch` plus the 150s vision role timeout."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1]
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(ROOT / "tools/agent-design"))
sys.path.insert(0, str(ROOT / "tools/agent-glass"))
sys.path.insert(0, str(ROOT / "lib"))

import glass as design  # noqa: E402
import glass_core  # noqa: E402
import glass_web_app as dc  # noqa: E402

HERO_TSX = """import React from "react";

export function Hero() {
  return (
    <section className="hero">
      <h1 className="text-xl">Acoustic Studio</h1>
      <div className="gap-4 flex">
        <a className="cta">Book</a>
      </div>
    </section>
  );
}
"""

TSCONFIG = """{
  // JSONC comments and trailing commas are legal in tsconfig.json
  "compilerOptions": {
    "baseUrl": ".",
    /* alias */
    "paths": {
      "@/*": ["./src/*"],
    },
  },
}
"""


def _plan(search: str, replace: str, summary: str = "Tightened hero gap") -> dict:
    return {"edits": [{"search": search, "replace": replace}], "summary": summary}


class LiveProject:
    """A throwaway project tree with DESIGN.md, tsconfig, and a few source files."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="canvas-live-")
        self.root = Path(self._tmp.name).resolve()
        (self.root / "DESIGN.md").write_text(
            "---\nspacing:\n  sm: 8px\n  lg: 24px\n---\n\n# Test system\n", encoding="utf-8"
        )
        (self.root / "tsconfig.json").write_text(TSCONFIG, encoding="utf-8")
        self.hero = self.write("src/components/Hero.tsx", HERO_TSX)
        self.write("src/components/Card/index.tsx", "export const Card = () => null;\n")
        self.write("src/components/pricing-card.tsx", "export default function X() { return null; }\n")
        self.write(
            "src/widgets/misc.tsx",
            "import React from 'react';\n\nexport function PlanBadge() {\n  return null;\n}\n",
        )
        self.write("app/login/page.tsx", "export default function Login() { return null; }\n")
        self.write("node_modules/pkg/index.js", "module.exports = 1;\n")
        self.write(".next/static/chunks/webpack.js", "/* runtime */\n")
        self.write("dist/bundle.js", "/* built */\n")

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def cleanup(self) -> None:
        self._tmp.cleanup()


class RecordingSession:
    """Builds a LiveEditSession that records HUD scripts, emitted lines, and patcher calls."""

    def __init__(self, project: LiveProject, plans: list | None = None, patcher=None) -> None:
        self.hud: list[str] = []
        self.lines: list[tuple[str, bool]] = []
        self.requests: list[dict] = []
        queue = list(plans or [])

        def _default_patcher(request: dict) -> dict:
            self.requests.append(request)
            if not queue:
                raise AssertionError("patcher called more often than planned")
            return queue.pop(0)

        self.session = dc.LiveEditSession(
            project_root=project.root,
            cwd=project.root,
            tokens={"--space-lg": "24px"},
            patcher=patcher or _default_patcher,
            browser_eval=self.hud.append,
            emit=lambda line, err: self.lines.append((line, err)),
        )

    def hud_calls(self, method: str) -> list[dict]:
        calls = []
        for script in self.hud:
            self_check = "window.__AGENT_DO_CANVAS__ && "
            assert script.startswith(self_check), script
            marker = "window.__AGENT_DO_CANVAS__." + method + "("
            if marker in script:
                calls.append(json.loads(script.split(marker, 1)[1].rsplit(");", 1)[0]))
        return calls


def undo_last(session) -> dict:
    """Press Undo on the newest active receipt, as the blade does."""
    active = [t for t in session.glass.blade_state()["transactions"] if t["status"] == "active"]
    return dc.apply_live_canvas_event({"kind": "undo_entry", "tx_id": active[-1]["tx_id"]}, session)


def tweak(prop: str, frm: str, to: str, *, element: str = "section.hero > div", source: str = "src/components/Hero.tsx:7:7") -> dict:
    return {
        "kind": "token_tweak",
        "captureMode": "token_scrub",
        "elementPath": element,
        "sourceFile": source,
        "reactComponents": "<App> <Hero>",
        "tokenDiff": [{"property": prop, "from": frm, "to": to, "token": "--space-lg", "tailwind": "gap-6"}],
    }


class ProgressTransportTests(unittest.TestCase):
    def setUp(self):
        self.project = LiveProject()
        self.addCleanup(self.project.cleanup)

    def test_elapsed_ticker_streaming_and_clear(self):
        rec = RecordingSession(self.project)
        ticked = threading.Event()
        snapshots = []
        def send(snapshot):
            snapshots.append(snapshot)
            if snapshot["elapsed_ms"] >= 700:
                ticked.set()
            dc.LiveEditSession.send_progress(rec.session, snapshot)
        rec.session.send_progress = send
        def answer(*args, on_progress, **kwargs):
            on_progress({"phase": "think", "thought": "Reading the selected component"})
            self.assertTrue(ticked.wait(2), "ticker must run while the model is blocked")
            return {"answer": "A component", "citations": [], "suggested_edit": None}
        with patch.object(dc.GlassModelRouter, "ask_socratic", side_effect=answer):
            result = dc.apply_live_canvas_event({"kind": "ask", "prompt": "What is this?"}, rec.session)
        self.assertTrue(result["ok"], result)
        self.assertTrue(any(p["thought"] == "Reading the selected component" for p in snapshots))
        self.assertFalse(snapshots[-1]["active"])
        self.assertIsNone(rec.session.progress)
        self.assertIsNone(rec.session.on_progress)
        dc._push_blade(rec.session)
        self.assertIsNone(rec.hud_calls("setBladeState")[-1]["progress"])
        self.assertFalse(rec.hud_calls("setProgress")[-1]["active"])

    def test_failure_clears_ticker_and_does_not_run_model(self):
        rec = RecordingSession(self.project)
        result = dc.apply_live_canvas_event({"kind": "page_prompt", "prompt": "Change it", "url": "http://test/missing"}, rec.session)
        self.assertFalse(result["ok"])
        states = rec.hud_calls("setProgress")
        self.assertTrue(states[0]["active"])
        self.assertFalse(states[-1]["active"])
        self.assertEqual(states[-1]["thought"], "Stopped before completion")
        self.assertIsNone(rec.session.progress)
        self.assertEqual(rec.requests, [])

    def test_native_writes_are_serialized(self):
        from types import SimpleNamespace
        rec = RecordingSession(self.project)
        sending = threading.Lock()
        commands, collisions = [], []
        def send(command):
            if not sending.acquire(blocking=False):
                collisions.append(command)
                return
            try:
                threading.Event().wait(0.002)
                commands.append(command)
            finally:
                sending.release()
        rec.session.native_hud = SimpleNamespace(send=send)
        def publish(method, packet):
            for _ in range(10):
                dc._push_hud(rec.session, method, packet)
        workers = [threading.Thread(target=publish, args=args) for args in (
            ("setProgress", {"active": True}),
            ("setBladeState", {"chat_items": []}),
            ("setLiveStatus", {"state": "applying"}))]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(collisions, [])
        self.assertEqual(len(commands), 30)
        self.assertEqual({c["type"] for c in commands}, {"progress", "blade_state", "status"})


class SourceResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = LiveProject()

    def tearDown(self) -> None:
        self.project.cleanup()

    def resolve(self, payload: dict):
        return dc.resolve_target_source_file(payload, self.project.root, self.project.root)

    def test_tsconfig_at_alias_primitive_resolution(self) -> None:
        hit = self.resolve({"primitive": "import { Hero } from '@/components/Hero'"})
        self.assertIsNotNone(hit)
        self.assertEqual(hit.path, self.project.hero)
        self.assertEqual(hit.tier, "primitive")
        card = self.resolve({"primitive": {"import": 'import { Card } from "@/components/Card"'}})
        self.assertEqual(card.path, self.project.root / "src/components/Card/index.tsx")
        # Without tsconfig, `@/` still falls back to src/ then the project root.
        (self.project.root / "tsconfig.json").unlink()
        again = self.resolve({"primitive": "import { Hero } from '@/components/Hero'"})
        self.assertEqual(again.path, self.project.hero)

    def test_source_file_line_col_stripping_and_bundler_prefixes(self) -> None:
        hit = self.resolve({"sourceFile": "src/components/Hero.tsx:42:9"})
        self.assertEqual((hit.path, hit.line, hit.tier), (self.project.hero, 42, "sourceFile"))
        nextjs = self.resolve({"sourceFile": "(app-pages-browser)/./app/login/page.tsx:3"})
        self.assertEqual(nextjs.path, self.project.root / "app/login/page.tsx")
        self.assertEqual(nextjs.line, 3)
        self.assertEqual(dc.split_source_location("webpack-internal:///./src/a.tsx:5:2"), ("src/a.tsx", 5))
        absolute = self.resolve({"sourceFile": str(self.project.hero) + ":7"})
        self.assertEqual((absolute.path, absolute.line), (self.project.hero, 7))
        marquee = self.resolve(
            {"sourceFile": None, "elements": [{"sourceFile": None}, {"sourceFile": "components/Hero.tsx:6:1"}]}
        )
        self.assertEqual(marquee.path, self.project.hero, "src/ base must resolve elements[*].sourceFile")

    def test_containment_and_build_output_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            stray = Path(outside) / "Stray.tsx"
            stray.write_text("export {}\n", encoding="utf-8")
            self.assertIsNone(self.resolve({"sourceFile": str(stray) + ":1:1"}))
            rel_escape = os.path.relpath(stray, self.project.root)
            self.assertIsNone(self.resolve({"sourceFile": rel_escape}))
        for rejected in (
            "node_modules/pkg/index.js:1",
            ".next/static/chunks/webpack.js:10:2",
            "dist/bundle.js",
        ):
            self.assertIsNone(self.resolve({"sourceFile": rejected}), rejected)
        self.assertIsNone(self.resolve({"primitive": "import x from 'pkg'"}))

    def test_component_and_route_fallbacks(self) -> None:
        kebab = self.resolve({"reactComponents": "<App> <Layout> <PricingCard>"})
        self.assertEqual(kebab.path, self.project.root / "src/components/pricing-card.tsx")
        defined = self.resolve({"reactComponents": "<App> <PlanBadge>"})
        self.assertEqual((defined.path.name, defined.line, defined.tier), ("misc.tsx", 3, "component-definition"))
        route = self.resolve({"reactComponents": "<Unknown>", "pathname": "/login"})
        self.assertEqual((route.path, route.tier), (self.project.root / "app/login/page.tsx", "route"))
        self.assertIsNone(self.resolve({"pathname": "/nowhere"}))


class LiveEditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = LiveProject()
        os.chmod(self.project.hero, 0o640)
        self.original = self.project.hero.read_bytes()

    def tearDown(self) -> None:
        self.project.cleanup()

    def test_live_patch_on_disk_via_env_test_patcher(self) -> None:
        plan_file = self.project.root / "plan.json"
        plan_file.write_text(json.dumps(_plan('className="gap-4 flex"', 'className="gap-6 flex"')), encoding="utf-8")
        rec = RecordingSession(self.project)
        rec.session.patcher = dc._env_test_patcher(str(plan_file))
        result = dc.apply_live_canvas_event(tweak("gap", "16px", "24px"), rec.session)
        self.assertEqual(result["ok"], True, result)
        self.assertEqual(result["file"], "src/components/Hero.tsx")
        text = self.project.hero.read_text(encoding="utf-8")
        self.assertIn('className="gap-6 flex"', text)
        self.assertNotIn('className="gap-4 flex"', text)
        self.assertEqual(stat.S_IMODE(self.project.hero.stat().st_mode), 0o640)
        self.assertEqual(len(rec.session.undo_stack), 1)
        self.assertEqual(rec.lines, [("[live_edit] Updated src/components/Hero.tsx: Tightened hero gap", False)])
        states = [c["state"] for c in rec.hud_calls("setLiveStatus")]
        self.assertEqual(states, ["applying", "saved"])
        self.assertEqual(rec.hud_calls("setLiveStatus")[0]["message"], "Editing src/components/Hero.tsx...")
        applied = rec.hud_calls("onLiveApplied")
        self.assertEqual(
            applied,
            [{"file": "src/components/Hero.tsx", "summary": "Tightened hero gap", "clearSelector": "section.hero > div", "canUndo": True}],
        )
        leftovers = [p.name for p in self.project.hero.parent.iterdir() if p.name.endswith(".agent-do-tmp")]
        self.assertEqual(leftovers, [])

    def test_prompt_carries_tokens_file_and_line(self) -> None:
        rec = RecordingSession(self.project, [_plan('<a className="cta">Book</a>', '<a className="cta px-6">Book</a>')])
        dc.apply_live_canvas_event(
            {"kind": "annotation", "comment": "  pad the CTA  ", "sourceFile": "src/components/Hero.tsx:8:9", "elementPath": "a.cta"},
            rec.session,
        )
        request = rec.requests[0]
        self.assertEqual((request["file"], request["line"]), ("src/components/Hero.tsx", 8))
        user = request["messages"][1]["content"]
        self.assertIn("--space-lg: 24px", user)
        self.assertIn("pad the CTA", user)
        self.assertIn("near line 8", user)
        self.assertIn(HERO_TSX, user)

    def test_verbatim_match_picks_occurrence_nearest_line(self) -> None:
        dup = "<p>x</p>\n<p>x</p>\n<p>x</p>\n"
        self.assertEqual(dc.apply_search_replace(dup, [{"search": "<p>x</p>", "replace": "<p>y</p>"}], 3), "<p>x</p>\n<p>x</p>\n<p>y</p>\n")
        self.assertEqual(dc.apply_search_replace(dup, [{"search": "<p>x</p>", "replace": "<p>y</p>"}], None), "<p>y</p>\n<p>x</p>\n<p>x</p>\n")
        with self.assertRaises(dc.LiveEditError):
            dc.apply_search_replace(dup, [{"search": "<p>z</p>", "replace": "q"}], 1)
        with self.assertRaises(dc.LiveEditError):
            dc.apply_search_replace(dup, [], 1)

    def test_token_tweak_coalescing(self) -> None:
        batch = [
            tweak("gap", "16px", "20px"),
            tweak("gap", "20px", "24px"),
            {"kind": "proto_action", "proto_action": "branch"},
            tweak("gap", "24px", "32px", element="h1.text-xl"),
            tweak("padding", "0px", "8px"),
        ]
        merged = dc.coalesce_live_events(batch)
        self.assertEqual(len(merged), 2)
        first = merged[0]
        self.assertEqual(first["coalesced"], 3)
        by_prop = {d["property"]: d for d in first["tokenDiff"]}
        self.assertEqual((by_prop["gap"]["from"], by_prop["gap"]["to"]), ("16px", "24px"))
        self.assertEqual((by_prop["padding"]["from"], by_prop["padding"]["to"]), ("0px", "8px"))
        self.assertEqual(merged[1]["elementPath"], "h1.text-xl")
        barrier = dc.coalesce_live_events([tweak("gap", "16px", "20px"), {"kind": "undo_entry"}, tweak("gap", "20px", "24px")])
        self.assertEqual([p["kind"] for p in barrier], ["token_tweak", "undo_entry", "token_tweak"])

        rec = RecordingSession(self.project, [_plan('className="gap-4 flex"', 'className="gap-6 flex"')])
        results = dc.apply_live_canvas_batch(
            [{"seq": i + 1, "payload": p} for i, p in enumerate(batch[:3])], rec.session
        )
        self.assertEqual(len(rec.requests), 1, "rapid tweaks on one element must cost one model call")
        self.assertEqual([r["ok"] for r in results], [True])

    def test_undo_restores_bytes_and_mode(self) -> None:
        rec = RecordingSession(
            self.project,
            [
                _plan('className="gap-4 flex"', 'className="gap-6 flex"'),
                _plan('className="text-xl"', 'className="text-2xl"', "Bigger title"),
            ],
        )
        os.chmod(self.project.hero, 0o751)
        dc.apply_live_canvas_event(tweak("gap", "16px", "24px"), rec.session)
        after_first = self.project.hero.read_bytes()
        dc.apply_live_canvas_event(
            {"kind": "annotation", "comment": "bigger", "sourceFile": "src/components/Hero.tsx:6"}, rec.session
        )
        self.assertEqual(len(rec.session.undo_stack), 2)
        undo1 = undo_last(rec.session)
        self.assertEqual((undo1["ok"], undo1["canUndo"]), (True, True))
        self.assertEqual(self.project.hero.read_bytes(), after_first)
        undo2 = undo_last(rec.session)
        self.assertEqual((undo2["ok"], undo2["canUndo"]), (True, False))
        self.assertEqual(self.project.hero.read_bytes(), self.original)
        self.assertEqual(stat.S_IMODE(self.project.hero.stat().st_mode), 0o751)
        last_status = rec.hud_calls("setLiveStatus")[-1]
        self.assertEqual(last_status, {"state": "saved", "message": "Reverted src/components/Hero.tsx", "canUndo": False})
        self.assertTrue(any("Reverted src/components/Hero.tsx" in line for line, _ in rec.lines))
        empty = dc.apply_live_canvas_event({"kind": "undo_entry", "tx_id": ""}, rec.session)
        self.assertEqual(empty["ok"], False)
        self.assertEqual(self.project.hero.read_bytes(), self.original)

    def test_challenge_and_reply_persist_without_source_mutation(self):
        rec = RecordingSession(self.project, [])
        before = self.project.hero.read_bytes()
        answer = {"answer": "Check the heading.", "citations": ["[src/components/Hero.tsx:7]"],
                  "contradictions": [], "suggested_edit": "Clarify the heading"}
        with patch.object(dc.GlassModelRouter, "ask_socratic", return_value=answer) as model:
            result = dc.apply_live_canvas_batch([{"payload": {"kind": "ask", "prompt": "Why?", "sourceFile": "src/components/Hero.tsx:7"}}], rec.session)[0]
            self.assertTrue(result["ok"], result)
            thread_id = result["thread"]["thread_id"]
            reply = dc.apply_live_canvas_event({"kind": "ask", "prompt": "What would disprove it?", "threadId": thread_id}, rec.session)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(len(model.call_args.kwargs["history"]), 1)
        self.assertEqual(self.project.hero.read_bytes(), before)
        self.assertEqual(rec.requests, [])
        self.assertEqual(rec.session.glass.journal.list_transactions(), [])
        self.assertEqual(len(rec.session.glass.store.list_threads()[0]["turns"]), 2)
        blade = rec.hud_calls("setBladeState")[-1]
        self.assertEqual([i["kind"] for i in blade["chat_items"]], ["thread", "thread"])
        self.assertEqual(blade["chat_items"][0]["turns"][0]["suggested_edit"], "Clarify the heading")

    def test_interact_routes_questions_to_ask_and_imperatives_to_edits(self):
        plan = {
            "edits": [{"file": "src/components/Hero.tsx", "search": 'className="text-xl"', "replace": 'className="text-2xl"'}],
            "create_files": [],
            "summary": "Bigger title",
        }
        rec = RecordingSession(self.project, [plan, {**plan, "edits": [{**plan["edits"][0], "search": 'className="text-2xl"', "replace": 'className="text-3xl"'}]}])
        picked = {
            "captureMode": "click", "elementPath": "h1", "sourceFile": "src/components/Hero.tsx:6",
            "selectionLabel": "<Hero> h1", "sourceFiles": [],
            "selectedElements": [{"elementPath": "h1", "sourceFile": "src/components/Hero.tsx:6"}],
        }
        answer = {"answer": "It is small.", "citations": [], "contradictions": [], "suggested_edit": "Raise the title to text-3xl"}
        with patch.object(dc.GlassModelRouter, "ask_socratic", return_value=answer) as model:
            asked = dc.apply_live_canvas_event({"kind": "interact", "prompt": "Why is this title small?", "turnId": "t1", **picked}, rec.session)
        self.assertEqual((asked["ok"], model.call_count, rec.requests), (True, 1, []))
        self.assertEqual(self.project.hero.read_bytes(), self.original)
        thread = rec.session.glass.store.list_threads()[0]
        self.assertEqual(thread["anchor"]["label"], "<Hero> h1")
        self.assertEqual(rec.hud_calls("setLiveStatus")[0], {"state": "applying", "message": "Thinking...", "canUndo": False, "turnId": "t1"})
        self.assertEqual(rec.hud_calls("setLiveStatus")[-1]["state"], "idle")

        # An imperative reply edits, carrying the discussion it answers.
        edited = dc.apply_live_canvas_event({"kind": "interact", "prompt": "Make it larger", "threadId": thread["thread_id"], "sourceFiles": []}, rec.session)
        self.assertTrue(edited["ok"], edited)
        self.assertIn("text-2xl", self.project.hero.read_text())
        self.assertIn("Make it larger", rec.requests[0]["messages"][1]["content"])
        self.assertIn("Raise the title to text-3xl", rec.requests[0]["messages"][1]["content"])

        # Apply Edit finds the file the question was about, with no help from the surface.
        applied = dc.apply_live_canvas_event({"kind": "apply_thread", "threadId": thread["thread_id"], "turnId": "t3"}, rec.session)
        self.assertTrue(applied["ok"], applied)
        self.assertIn("text-3xl", self.project.hero.read_text())
        blade = rec.hud_calls("setBladeState")[-1]
        self.assertEqual([i["kind"] for i in blade["chat_items"]], ["thread", "edit_receipt", "edit_receipt"])
        self.assertEqual([i.get("anchor_label") for i in blade["chat_items"][1:]], ["Make it larger", "Raise the title to text-3xl"])
        self.assertEqual(blade["active_edit_count"], 2)

        failed = dc.apply_live_canvas_event({"kind": "interact", "prompt": "Change it", "threadId": "gone", "turnId": "t4"}, rec.session)
        self.assertFalse(failed["ok"])
        self.assertEqual((rec.hud_calls("setLiveStatus")[-1]["state"], rec.hud_calls("setLiveStatus")[-1]["turnId"]), ("error", "t4"))

    def test_passive_interact_always_asks(self):
        rec = RecordingSession(self.project, [])
        rec.session.passive = True
        answer = {"answer": "I would raise it.", "citations": [], "contradictions": [], "suggested_edit": "Raise it"}
        with patch.object(dc.GlassModelRouter, "ask_socratic", return_value=answer):
            result = dc.apply_live_canvas_event({"kind": "interact", "prompt": "Change the title"}, rec.session)
        self.assertTrue(result["ok"], result)
        refused = dc.apply_live_canvas_event({"kind": "apply_thread", "threadId": result["thread"]["thread_id"]}, rec.session)
        self.assertFalse(refused["ok"])
        self.assertTrue(rec.hud_calls("setBladeState")[-1]["capabilities"]["passive"])
        self.assertEqual((self.project.hero.read_bytes(), rec.requests), (self.original, []))

    def test_reloaded_page_gets_its_state_back(self):
        rec = RecordingSession(self.project, [])
        self.assertIsNone(dc.apply_live_canvas_event({"kind": "request_state"}, rec.session))
        self.assertEqual(len(rec.hud_calls("setBladeState")), 1)
        self.assertEqual(rec.hud_calls("setLiveStatus"), [])

    def test_non_edit_packets_never_touch_files(self) -> None:
        rec = RecordingSession(self.project, [])
        before = self.project.hero.stat().st_mtime_ns
        packets = [
            {"kind": "proto_action", "proto_action": "lock", "sourceFile": "src/components/Hero.tsx"},
            {"kind": "animation_freeze", "frozen": True, "sourceFile": "src/components/Hero.tsx"},
            {"kind": "annotation", "comment": "   ", "sourceFile": "src/components/Hero.tsx"},
            {"kind": "annotation", "sourceFile": "src/components/Hero.tsx"},
            {"kind": "token_tweak", "tokenDiff": [], "sourceFile": "src/components/Hero.tsx"},
            {"kind": "layout_reorder", "orderDiff": {"fromIndex": 1, "toIndex": 1}, "sourceFile": "src/components/Hero.tsx"},
        ]
        for packet in packets:
            self.assertIsNone(dc.apply_live_canvas_event(packet, rec.session), packet)
        self.assertEqual(dc.apply_live_canvas_batch([{"seq": 1, "payload": p} for p in packets], rec.session), [])
        self.assertEqual(rec.requests, [])
        self.assertEqual(rec.hud, [])
        self.assertEqual(self.project.hero.read_bytes(), self.original)
        self.assertEqual(self.project.hero.stat().st_mtime_ns, before)

    def test_errors_never_raise_or_write(self) -> None:
        def boom(_request: dict) -> dict:
            raise RuntimeError("provider exploded")

        cases = [
            (tweak("gap", "16px", "24px"), boom, "provider exploded"),
            (tweak("gap", "16px", "24px"), lambda _r: _plan("not in file", "x"), "not found verbatim"),
            (tweak("gap", "16px", "24px"), lambda _r: "garbage", "JSON object"),
            ({"kind": "annotation", "comment": "x", "sourceFile": "nope/Missing.tsx"}, boom, "could not resolve"),
        ]
        for packet, patcher, needle in cases:
            rec = RecordingSession(self.project, patcher=patcher)
            result = dc.apply_live_canvas_event(packet, rec.session)
            self.assertEqual(result["ok"], False)
            self.assertIn(needle, result["error"])
            self.assertEqual(rec.hud_calls("setLiveStatus")[-1]["state"], "error")
            self.assertTrue(rec.lines[-1][0].startswith("[live_edit] Error: "))
            self.assertTrue(rec.lines[-1][1])
            self.assertEqual(rec.session.undo_stack, [])
            self.assertEqual(self.project.hero.read_bytes(), self.original)

    def test_default_patcher_calls_code_role_with_schema(self) -> None:
        import ai_router

        captured: dict = {}

        def fake_llm_call(role, messages, **kwargs):
            captured.update(role=role, messages=messages, **kwargs)
            text = json.dumps(_plan('className="gap-4 flex"', 'className="gap-6 flex"', "Gap to space-lg"))
            return ai_router.LLMResponse(text=text, provider="anthropic", model="test", raw=None)

        original = ai_router.llm_call
        ai_router.llm_call = fake_llm_call
        try:
            rec = RecordingSession(self.project)
            rec.session.patcher = None
            rec.session.harness = "api"
            hydration = patch.object(glass_core, "hydrate_credentials", return_value=[])
            hydration.start()
            self.addCleanup(hydration.stop)
            result = dc.apply_live_canvas_event(tweak("gap", "16px", "24px"), rec.session)
        finally:
            ai_router.llm_call = original
        self.assertEqual(result["ok"], True, result)
        self.assertEqual(captured["role"], "code")
        self.assertIs(captured["json_schema"], dc.LIVE_EDIT_SCHEMA)
        expected_model = glass_core.select_model(rec.session.model, rec.session.harness)
        self.assertEqual(
            captured["timeout_seconds"],
            glass_core.effective_timeout(glass_core.MODELS[expected_model]),
        )
        self.assertIn('className="gap-6 flex"', self.project.hero.read_text(encoding="utf-8"))

    def test_creds_hydration_skips_present_keys_and_never_openai(self) -> None:
        keys = ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")
        saved = {k: os.environ.get(k) for k in keys}
        asked: list[str] = []

        def runner(key: str):
            asked.append(key)
            return subprocess.CompletedProcess([key], 0, stdout=f"secret-{key}\n", stderr="")

        try:
            for k in keys:
                os.environ.pop(k, None)
            os.environ["GOOGLE_API_KEY"] = "already-set"
            hydrated = glass_core.hydrate_credentials(runner)
            self.assertEqual(asked, ["ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"])
            self.assertEqual(hydrated, asked)
            self.assertEqual(os.environ["GOOGLE_API_KEY"], "already-set")
            self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "secret-ANTHROPIC_API_KEY")
            self.assertNotIn("OPENAI_API_KEY", os.environ)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


PAGE_TSX = """import { Header } from "@/components/Header";

export default function Page() {
  return (
    <main className="grid gap-6">
      <Header />
      <section id="stats">Stats</section>
    </main>
  );
}
"""

HEADER_TSX = """export function Header() {
  return <header className="flex gap-4">Studio</header>;
}
"""

TOKENS_CSS = ":root {\n  --space-sm: 8px;\n  --space-lg: 24px;\n}\n"

PAGE_PLAN = {
    "edits": [
        {"file": "app/page.tsx", "search": '<main className="grid gap-6">', "replace": '<main className="grid gap-4">'},
        {"file": "app/page.tsx", "search": "      <Header />\n", "replace": "      <Header />\n      <FilterBar />\n"},
        {"file": "components/Header.tsx", "search": 'className="flex gap-4"', "replace": 'className="flex gap-2"'},
        {"file": ".design/tokens.css", "search": "--space-lg: 24px;", "replace": "--space-lg: 20px;"},
    ],
    "create_files": [
        {"file": "components/filters/FilterBar.tsx", "content": "export const FilterBar = () => <nav>All</nav>;\n"}
    ],
    "summary": "Added a filter bar and tightened spacing",
}


def page_prompt(prompt: str, **extra) -> dict:
    return {
        "kind": "page_prompt",
        "captureMode": "page_prompt",
        "turnId": "turn-1",
        "prompt": prompt,
        "comment": prompt,
        "pathname": "/",
        "url": "http://fake.test/",
        "title": "Studio",
        "viewport": {"width": 1280, "height": 800},
        "sourceFiles": [
            {"sourceFile": "app/page.tsx", "reactComponents": "<Page>", "elementCount": 4},
            {"sourceFile": "components/Header.tsx", "reactComponents": "<Page> <Header>", "elementCount": 1},
        ],
        "landmarks": [
            {"tag": "main", "elementPath": "main", "boundingBox": {"x": 0, "y": 0, "width": 1280, "height": 640}}
        ],
        "selectedElements": [],
        **extra,
    }


class PageEditTests(unittest.TestCase):
    """Whole-page `page_prompt` turns: resolution, transactional writes, memory, and undo."""

    def setUp(self) -> None:
        self.project = LiveProject()
        self.page = self.project.write("app/page.tsx", PAGE_TSX)
        self.layout = self.project.write("app/layout.tsx", "export default function L({ children }) { return children; }\n")
        self.header = self.project.write("components/Header.tsx", HEADER_TSX)
        self.css = self.project.write(".design/tokens.css", TOKENS_CSS)
        os.chmod(self.header, 0o640)
        self.created = self.project.root / "components/filters/FilterBar.tsx"
        self.before = self.snapshot()

    def tearDown(self) -> None:
        self.project.cleanup()

    def snapshot(self) -> dict[str, tuple[bytes, int]]:
        return {
            p.relative_to(self.project.root).as_posix(): (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
            for p in sorted(self.project.root.rglob("*"))
            if p.is_file()
        }

    def resolve(self, payload: dict) -> list[str]:
        paths = dc.resolve_page_source_files(payload, self.project.root, self.project.root)
        return [p.relative_to(self.project.root).as_posix() for p in paths]

    def test_packet_recognition_human_line_and_tweak_barrier(self) -> None:
        self.assertTrue(dc._is_edit_packet(page_prompt("tighten density")))
        self.assertTrue(dc._is_edit_packet({"kind": "page_prompt", "comment": "from comment"}))
        self.assertFalse(dc._is_edit_packet(page_prompt("   ")))
        self.assertEqual(
            dc.format_human_event({"seq": 1, "payload": page_prompt("tighten density")}),
            '[page_prompt] / (2 mounted files) - "tighten density"',
        )
        kinds = [
            p["kind"]
            for p in dc.coalesce_live_events(
                [tweak("gap", "16px", "20px"), page_prompt("restructure"), tweak("gap", "20px", "24px")]
            )
        ]
        self.assertEqual(kinds, ["token_tweak", "page_prompt", "token_tweak"])

    def test_resolves_every_mounted_file_route_layout_and_stylesheet(self) -> None:
        self.project.write("app/login/layout.tsx", "export default function A({ children }) { return children; }\n")
        self.project.write("src/index.css", "body { margin: 0 }\n")
        self.project.write("node_modules/ui/theme.css", "a {}\n")
        self.project.write("build/Out.tsx", "export {}\n")
        resolved = self.resolve(
            page_prompt(
                "x",
                pathname="/login",
                sourceFiles=[
                    {"sourceFile": "(app-pages-browser)/./components/Header.tsx:2:10"},
                    {"sourceFile": "components/Header.tsx"},
                    {"sourceFile": None, "reactComponents": "<App> <PlanBadge>"},
                    {"sourceFile": "node_modules/pkg/index.js", "reactComponents": "<Unknown>"},
                    {"sourceFile": "node_modules/ui/theme.css"},
                    {"sourceFile": "build/Out.tsx"},
                    {"sourceFile": "DESIGN.md"},
                    "garbage",
                ],
                selectedElements=[
                    {"sourceFile": "src/components/Hero.tsx:6:7", "primitive": "import { Card } from '@/components/Card'"}
                ],
            )
        )
        self.assertEqual(
            resolved,
            [
                "components/Header.tsx",
                "src/widgets/misc.tsx",
                "src/components/Hero.tsx",
                "src/components/Card/index.tsx",
                "app/login/page.tsx",
                "app/layout.tsx",
                "app/login/layout.tsx",
                ".design/tokens.css",
                "src/index.css",
            ],
        )

    def test_one_turn_edits_three_files_creates_one_and_one_undo_reverts_all(self) -> None:
        rec = RecordingSession(self.project, [PAGE_PLAN])
        result = dc.apply_live_canvas_event(page_prompt("add a filter bar, tighten"), rec.session)
        files = ["components/filters/FilterBar.tsx", ".design/tokens.css", "app/page.tsx", "components/Header.tsx"]
        self.assertEqual((result["ok"], result.get("files")), (True, files), result)
        page = self.page.read_text(encoding="utf-8")
        self.assertIn('<main className="grid gap-4">', page)
        self.assertIn("      <Header />\n      <FilterBar />\n", page)
        self.assertIn('className="flex gap-2"', self.header.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(self.header.stat().st_mode), 0o640)
        self.assertIn("--space-lg: 20px;", self.css.read_text(encoding="utf-8"))
        self.assertIn("FilterBar", self.created.read_text(encoding="utf-8"))
        self.assertEqual(len(rec.session.undo_stack), 1)
        self.assertEqual(
            rec.session.page_history,
            [{"prompt": "add a filter bar, tighten", "files": files, "summary": PAGE_PLAN["summary"]}],
        )
        self.assertEqual(
            rec.hud_calls("onLiveApplied"),
            [
                {
                    "files": files,
                    "summary": PAGE_PLAN["summary"],
                    "prompt": "add a filter bar, tighten",
                    "canUndo": True,
                    "turnId": "turn-1",
                }
            ],
        )

        undo = undo_last(rec.session)
        self.assertEqual((undo["ok"], undo["canUndo"], sorted(undo["files"])), (True, False, sorted(files)))
        self.assertFalse(self.created.exists())
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(rec.session.page_history, [])
        self.assertEqual(
            rec.hud_calls("setLiveStatus")[-1],
            {"state": "saved", "message": "Reverted 4 files", "canUndo": False},
        )
        for rel in files:
            self.assertIn(rel, rec.lines[-1][0])

    def test_one_failing_block_leaves_every_file_untouched(self) -> None:
        missing = {"file": ".design/tokens.css", "search": "--space-xxl: 99px;", "replace": "x"}
        bad_plans = {
            "not found verbatim": {**PAGE_PLAN, "edits": PAGE_PLAN["edits"][:3] + [missing]},
            "does not exist": {"edits": PAGE_PLAN["edits"][:1] + [{"file": "app/nope.tsx", "search": "a", "replace": "b"}], "summary": "s"},
            "already exists": {"edits": PAGE_PLAN["edits"][:1], "create_files": [{"file": "components/Header.tsx", "content": "x"}], "summary": "s"},
            "created twice": {"edits": [], "create_files": PAGE_PLAN["create_files"] * 2, "summary": "s"},
            "non-empty content": {"edits": PAGE_PLAN["edits"][:1], "create_files": [{"file": "a.tsx", "content": " "}], "summary": "s"},
            "no edits: Already centered": {"edits": [], "create_files": [], "summary": "Already centered"},
        }
        for needle, plan in bad_plans.items():
            with self.subTest(needle):
                rec = RecordingSession(self.project, [plan])
                result = dc.apply_live_canvas_event(page_prompt("go"), rec.session)
                self.assertEqual(result["ok"], False)
                self.assertIn(needle, result["error"])
                self.assertEqual(self.snapshot(), self.before)
                self.assertEqual((rec.session.undo_stack, rec.session.page_history), ([], []))
                status = rec.hud_calls("setLiveStatus")[-1]
                self.assertEqual((status["state"], status["turnId"]), ("error", "turn-1"))

    def test_plan_paths_never_leave_the_editable_project(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            stray = Path(outside).resolve() / "Stray.tsx"
            stray.write_text("secret\n", encoding="utf-8")
            (self.project.root / "components/link").symlink_to(Path(outside).resolve())
            targets = [
                os.path.relpath(stray, self.project.root),
                str(stray),
                "components/link/Stray.tsx",
                "node_modules/pkg/index.js",
                ".next/static/chunks/webpack.js",
                "dist/bundle.js",
                "build/New.tsx",
                "DESIGN.md",
                ".env",
                "",
            ]
            for target in targets:
                for plan in (
                    {"edits": [{"file": target, "search": "s", "replace": "x"}], "summary": "s"},
                    {"edits": [], "create_files": [{"file": target, "content": "x"}], "summary": "s"},
                ):
                    with self.subTest(target=target, create=bool(plan.get("create_files"))):
                        rec = RecordingSession(self.project, [plan])
                        result = dc.apply_live_canvas_event(page_prompt("go"), rec.session)
                        self.assertEqual(result["ok"], False)
                        self.assertIn("not an editable source file", result["error"])
            self.assertEqual(stray.read_text(encoding="utf-8"), "secret\n")
            self.assertEqual([p.name for p in Path(outside).iterdir()], ["Stray.tsx"])

    def test_disk_failure_midway_restores_files_already_replaced(self) -> None:
        real_replace = os.replace
        calls: list[str] = []

        targets = {p.resolve() for p in (self.page, self.header, self.css, self.created)}

        def flaky_replace(src, dst):
            if Path(dst).resolve() in targets:
                calls.append(str(dst))
                if len(calls) == 3:
                    raise OSError("disk full")
            return real_replace(src, dst)

        rec = RecordingSession(self.project, [PAGE_PLAN])
        dc.os.replace = flaky_replace
        try:
            result = dc.apply_live_canvas_event(page_prompt("go"), rec.session)
        finally:
            dc.os.replace = real_replace
        self.assertEqual((result["ok"], result["error"]), (False, "disk full"))
        self.assertGreater(len(calls), 3, "the files already replaced must be put back")
        self.assertEqual(self.snapshot(), self.before, "no partial write and no stray temp files")
        self.assertEqual(rec.session.undo_stack, [])

    def test_follow_up_turn_carries_history_blueprint_and_current_files(self) -> None:
        second = {
            "edits": [{"file": "components/Header.tsx", "search": 'className="flex gap-2"', "replace": 'className="flex gap-1"'}],
            "create_files": [],
            "summary": "Header gap down one step",
        }
        rec = RecordingSession(self.project, [PAGE_PLAN, second, second])
        dc.apply_live_canvas_event(page_prompt("add a filter bar"), rec.session)
        first_user = rec.requests[0]["messages"][1]["content"]
        self.assertNotIn("Earlier turns", first_user)
        for needle in (
            "Direction for the whole page: add a filter bar",
            '"landmarks"',
            '"viewport"',
            "--space-lg: 24px",
            f'<<<FILE path="app/page.tsx">>>\n{PAGE_TSX}\n<<<END_FILE>>>',
            f'<<<FILE path=".design/tokens.css">>>\n{TOKENS_CSS}\n<<<END_FILE>>>',
            '<<<FILE path="app/layout.tsx">>>',
        ):
            self.assertIn(needle, first_user)
        self.assertNotIn("attached the elements", first_user)

        picked = [{"element": "header", "elementPath": "header", "sourceFile": "components/Header.tsx:2:10"}]
        dc.apply_live_canvas_event(page_prompt("now tighten the header gap", selectedElements=picked), rec.session)
        follow_up = rec.requests[1]["messages"][1]["content"]
        self.assertIn('"prompt": "add a filter bar"', follow_up)
        self.assertIn(PAGE_PLAN["summary"], follow_up)
        self.assertIn('className="flex gap-2"', follow_up, "follow-ups read the files as the last turn left them")
        self.assertIn("attached the elements", follow_up)
        self.assertEqual(len(rec.session.page_history), 2)

        # An undone turn leaves the conversation as well as the disk.
        undo_last(rec.session)
        self.assertEqual([t["prompt"] for t in rec.session.page_history], ["add a filter bar"])
        dc.apply_live_canvas_event(page_prompt("try again"), rec.session)
        self.assertNotIn("now tighten the header gap", rec.requests[2]["messages"][1]["content"])

    def test_undo_of_a_single_edit_keeps_page_history(self) -> None:
        rec = RecordingSession(self.project, [PAGE_PLAN, _plan('className="gap-4 flex"', 'className="gap-6 flex"')])
        dc.apply_live_canvas_event(page_prompt("add a filter bar"), rec.session)
        after_page = self.snapshot()
        hero_before = self.project.hero.read_bytes()
        hero_mode = stat.S_IMODE(self.project.hero.stat().st_mode)
        dc.apply_live_canvas_event(tweak("gap", "16px", "24px"), rec.session)
        self.assertEqual(rec.session.undo_stack[-1], [(self.project.hero, hero_before, hero_mode)])
        undo = undo_last(rec.session)
        self.assertEqual(undo["files"], ["src/components/Hero.tsx"])
        self.assertEqual(self.snapshot(), after_page)
        self.assertEqual(len(rec.session.page_history), 1)
        undo_last(rec.session)
        self.assertEqual(self.snapshot(), self.before)

    def test_selected_line_picks_the_repeated_block_the_designer_meant(self) -> None:
        self.project.write("components/List.tsx", "<li>row</li>\n<li>row</li>\n<li>row</li>\n")
        plan = {"edits": [{"file": "components/List.tsx", "search": "<li>row</li>", "replace": "<li>new</li>"}], "create_files": [], "summary": "s"}
        rec = RecordingSession(self.project, [plan])
        result = dc.apply_live_canvas_event(
            page_prompt("change this", selectedElements=[{"sourceFile": "components/List.tsx:3:1"}]), rec.session
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            (self.project.root / "components/List.tsx").read_text(encoding="utf-8"),
            "<li>row</li>\n<li>row</li>\n<li>new</li>\n",
        )

    def test_default_patcher_sends_page_schema_every_strict_provider_accepts(self) -> None:
        import ai_router

        def assert_strict(node: dict) -> None:
            if node.get("type") == "object":
                self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
                self.assertIs(node["additionalProperties"], False)
                for child in node["properties"].values():
                    assert_strict(child)
            elif node.get("type") == "array":
                assert_strict(node["items"])

        assert_strict(dc.PAGE_EDIT_SCHEMA)
        captured: dict = {}

        def fake_llm_call(role, messages, **kwargs):
            captured.update(role=role, **kwargs)
            return ai_router.LLMResponse(text=json.dumps(PAGE_PLAN), provider="anthropic", model="test", raw=None)

        original = ai_router.llm_call
        ai_router.llm_call = fake_llm_call
        try:
            rec = RecordingSession(self.project)
            rec.session.patcher = None
            rec.session.harness = "api"
            hydration = patch.object(glass_core, "hydrate_credentials", return_value=[])
            hydration.start()
            self.addCleanup(hydration.stop)
            result = dc.apply_live_canvas_event(page_prompt("go"), rec.session)
        finally:
            ai_router.llm_call = original
        self.assertTrue(result["ok"], result)
        self.assertEqual(captured["role"], "code")
        self.assertIs(captured["json_schema"], dc.PAGE_EDIT_SCHEMA)
        expected_model = glass_core.select_model(rec.session.model, rec.session.harness)
        self.assertEqual(
            captured["timeout_seconds"],
            glass_core.effective_timeout(glass_core.MODELS[expected_model]),
        )
        self.assertEqual(result.get("model"), "anthropic/test")

    def test_page_prompt_passes_live_viewport_screenshot_and_hud_model_override(self) -> None:
        import ai_router

        calls: list[dict] = []

        def fake_llm_call(role, messages, **kwargs):
            calls.append({"role": role, **kwargs})
            return ai_router.LLMResponse(
                text=json.dumps(PAGE_PLAN),
                provider="google",
                model="gemini-4-neon",
                raw=None,
            )

        original = ai_router.llm_call
        ai_router.llm_call = fake_llm_call
        try:
            rec = RecordingSession(self.project)
            rec.session.patcher = None
            rec.session.harness = "api"
            hydration = patch.object(glass_core, "hydrate_credentials", return_value=[])
            hydration.start()
            self.addCleanup(hydration.stop)
            rec.session.browser_screenshot = lambda: {"mime_type": "image/png", "base64": "iVBORw0KGgo="}
            result = dc.apply_live_canvas_event(
                page_prompt("rebalance columns", model="google/gemini-4-neon"),
                rec.session,
            )
            # Invalid model strings fail before any provider call.
            undo_last(rec.session)
            dc.apply_live_canvas_event(
                page_prompt("rebalance columns", model="evil/untrusted-model"),
                rec.session,
            )
        finally:
            ai_router.llm_call = original
        self.assertTrue(result["ok"], result)
        self.assertEqual(result.get("model"), "google/gemini-4-neon")
        self.assertEqual(calls[0]["role"], "code")
        self.assertEqual(calls[0]["model_override"], "google/gemini-4-neon")
        self.assertEqual(calls[0]["images"], [b"\x89PNG\r\n\x1a\n"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(rec.hud_calls("onLiveApplied")[0].get("model"), "google/gemini-4-neon")

    def test_react19_flight_rsc_chained_source_locations_resolve_cleanly(self) -> None:
        self.project.write(
            "components/ServerBanner.tsx",
            "export function ServerBanner() { return <header>Run</header>; }\n",
        )
        loc, line = dc.split_source_location(
            "about://React/Server/webpack-internal:///(rsc)/./components/ServerBanner.tsx:45:87"
        )
        self.assertEqual((loc, line), ("components/ServerBanner.tsx", 45))
        resolved = self.resolve(
            page_prompt(
                "update banner",
                pathname="/login",
                sourceFiles=[
                    {
                        "sourceFile": "about://React/Server/webpack-internal:///(rsc)/./components/ServerBanner.tsx:12:4"
                    },
                    {
                        "sourceFile": "rsc://React/Server/webpack-internal:///(ssr)/./app/login/page.tsx:5:1"
                    },
                ],
            )
        )
        self.assertIn("components/ServerBanner.tsx", resolved)
        self.assertIn("app/login/page.tsx", resolved)

    def test_css_symbol_linker_blocks_orphan_jsx_classes_and_self_repairs_coupled_stylesheet(
        self,
    ) -> None:
        self.project.write("app/globals.css", ":root { --color-login-canvas: #faf8f5; }\n")
        before_with_css = self.snapshot()
        # Attempt 1 reproduces the exact failure mode: custom classes added to JSX while forgetting globals.css.
        orphan_plan = {
            "edits": [
                {
                    "file": "app/page.tsx",
                    "search": '<main className="grid gap-6">',
                    "replace": (
                        '<main className="login-psychedelic relative isolate min-h-[100dvh] '
                        'overflow-hidden lg:grid lg:grid-cols-[minmax(0,1.12fr)_minmax(440px,0.88fr)]">\n'
                        '      <div className="login-eggs" aria-hidden="true">'
                        '<span className="login-egg login-egg-1 animate-egg-float" /></div>'
                    ),
                }
            ],
            "create_files": [],
            "summary": "Swirling background without CSS rules",
        }
        # Single-plan failure leaves disk untouched and reports the exact unresolved classes.
        single_rec = RecordingSession(self.project, [orphan_plan])
        failed = dc.apply_live_canvas_event(
            page_prompt("make the background psychedelic with floating eggs"), single_rec.session
        )
        self.assertFalse(failed["ok"])
        for missing_cls in (".login-psychedelic", ".login-eggs", ".login-egg-1", ".animate-egg-float"):
            self.assertIn(missing_cls, failed["error"])
        self.assertEqual(self.snapshot(), before_with_css)

        # Two-attempt self-repair: Attempt 1 is rejected in memory; Attempt 2 supplies the coupled globals.css rules
        # plus valid Tailwind arbitrary/gradient/layout utilities and lands atomically.
        repaired_plan = {
            "edits": [
                {
                    "file": "app/page.tsx",
                    "search": '<main className="grid gap-6">',
                    "replace": (
                        '<main className="login-psychedelic relative isolate min-h-[100dvh] '
                        'overflow-hidden bg-gradient-to-br from-fuchsia-500/30 via-amber-300/25 to-cyan-400/30 '
                        '[text-wrap:balance] lg:grid lg:grid-cols-[minmax(0,1.12fr)_minmax(440px,0.88fr)]">\n'
                        '      <div className="login-eggs pointer-events-none absolute inset-0 overflow-hidden" aria-hidden="true">'
                        '<svg className="login-egg login-egg-1" viewBox="0 0 60 80"><ellipse cx="30" cy="44" rx="22" ry="30" /></svg></div>'
                    ),
                },
                {
                    "file": "app/globals.css",
                    "search": ":root { --color-login-canvas: #faf8f5; }",
                    "replace": (
                        ":root { --color-login-canvas: #faf8f5; }\n"
                        ".login-psychedelic { background-size: 200% 200%; }\n"
                        ".login-eggs { z-index: 0; }\n"
                        ".login-egg { position: absolute; }\n"
                        ".login-egg-1 { top: 12%; left: 18%; animation: eggFloat 9s ease-in-out infinite; }\n"
                        "@keyframes eggFloat { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-18px); } }"
                    ),
                },
            ],
            "create_files": [],
            "summary": "Added coupled psychedelic gradient and floating SVG egg keyframes",
        }
        repair_rec = RecordingSession(self.project, [orphan_plan, repaired_plan])
        repaired = dc.apply_live_canvas_event(
            page_prompt("make the background psychedelic with floating eggs"), repair_rec.session
        )
        self.assertTrue(repaired["ok"], repaired)
        self.assertEqual(len(repair_rec.requests), 2)
        self.assertIn(
            "Unresolved custom CSS classes",
            repair_rec.requests[1]["messages"][-1]["content"],
        )
        self.assertEqual(sorted(repaired["files"]), ["app/globals.css", "app/page.tsx"])
        self.assertIn("@keyframes eggFloat", (self.project.root / "app/globals.css").read_text(encoding="utf-8"))
        self.assertIn("pointer-events-none absolute inset-0", self.page.read_text(encoding="utf-8"))

    def test_nonlinear_cherry_pick_3way_merges_same_file_toggles_and_resets(self) -> None:
        tall_page = (
            'import { Header } from "@/components/Header";\n\n'
            "export default function Page() {\n"
            "  return (\n"
            '    <main className="grid gap-6">\n'
            "      <Header />\n"
            '      <section className="p-6">Line A</section>\n'
            '      <section className="p-6">Line B</section>\n'
            '      <section className="p-6">Line C</section>\n'
            '      <footer className="py-8">Standard Footer</footer>\n'
            "    </main>\n"
            "  );\n"
            "}\n"
        )
        self.page.write_text(tall_page, encoding="utf-8")
        baseline_snap = self.snapshot()

        plan1 = {
            "edits": [{"file": "app/page.tsx", "search": '<main className="grid gap-6">', "replace": '<main className="grid gap-3">'}],
            "create_files": [],
            "summary": "Tightened outer page grid gap",
        }
        plan2 = {
            "edits": [
                {"file": "app/page.tsx", "search": '<section className="p-6">Line B</section>', "replace": '<section className="p-6 bg-amber-100">Psychedelic Eggs</section>'},
                {"file": ".design/tokens.css", "search": "--space-lg: 24px;", "replace": "--space-lg: 32px;"},
            ],
            "create_files": [{"file": "components/Eggs.tsx", "content": "export const Eggs = () => <svg />;\n"}],
            "summary": "Added psychedelic eggs experiment",
        }
        plan3 = {
            "edits": [{"file": "app/page.tsx", "search": '<footer className="py-8">Standard Footer</footer>', "replace": '<footer className="py-3">Compact Footer</footer>'}],
            "create_files": [],
            "summary": "Compacted footer padding",
        }

        rec = RecordingSession(self.project, [plan1, plan2, plan3])
        dc.apply_live_canvas_event(page_prompt("tighten gap"), rec.session)
        dc.apply_live_canvas_event(page_prompt("psychedelic eggs"), rec.session)
        dc.apply_live_canvas_event(page_prompt("compact footer"), rec.session)
        ids = [c.id for c in rec.session.changes]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(len(rec.requests), 3)
        self.assertTrue((self.project.root / "components/Eggs.tsx").exists())

        # Remove middle change chg-2: pure 3-way merge (zero extra LLM calls!) drops chg-2 while keeping chg-1 and chg-3!
        removed = dc.apply_live_canvas_event({"kind": "undo_entry", "tx_id": ids[1]}, rec.session)
        self.assertTrue(removed["ok"], removed)
        self.assertEqual(len(rec.requests), 3, "disjoint hunks in the same file must merge via 3-way git merge-file without calling LLM")
        self.assertEqual([c.id for c in rec.session.changes], [ids[0], ids[2]])
        self.assertFalse((self.project.root / "components/Eggs.tsx").exists())
        self.assertIn("--space-lg: 24px;", self.css.read_text(encoding="utf-8"))
        after_remove = self.page.read_text(encoding="utf-8")
        self.assertIn('<main className="grid gap-3">', after_remove)
        self.assertNotIn("Psychedelic Eggs", after_remove)
        self.assertIn("Compact Footer", after_remove)

        # A second out-of-order inverse leaves the independent footer intact.
        removed_first = dc.apply_live_canvas_event({"kind": "undo_entry", "tx_id": ids[0]}, rec.session)
        self.assertTrue(removed_first["ok"], removed_first)
        self.assertIn('<main className="grid gap-6">', self.page.read_text())
        self.assertIn("Compact Footer", self.page.read_text())
        reset_res = dc.apply_live_canvas_event({"kind": "revert_to", "target_id": "original"}, rec.session)
        self.assertTrue(reset_res["ok"], reset_res)
        self.assertEqual(self.snapshot(), baseline_snap)
        self.assertEqual(rec.session.changes, [])

    def test_overlapping_hunk_refuses_without_model_or_disk_mutation(self) -> None:
        # chg-1 and chg-2 edit the exact same line; dropping chg-1 triggers Tier-2 re-synthesis of chg-2 atop clean T0.
        plan1 = {
            "edits": [{"file": "components/Header.tsx", "search": '<header className="flex gap-4">Studio</header>', "replace": '<header className="flex gap-8 bg-pink-200">Studio</header>'}],
            "create_files": [],
            "summary": "Added pink header experiment",
        }
        plan2_initial = {
            "edits": [{"file": "components/Header.tsx", "search": '<header className="flex gap-8 bg-pink-200">Studio</header>', "replace": '<header className="flex gap-8 bg-pink-200">Acoustic Studio</header>'}],
            "create_files": [],
            "summary": "Renamed header brand to Acoustic Studio",
        }
        plan2_rebased = {
            "edits": [{"file": "components/Header.tsx", "search": '<header className="flex gap-4">Studio</header>', "replace": '<header className="flex gap-4">Acoustic Studio</header>'}],
            "create_files": [],
            "summary": "Renamed header brand to Acoustic Studio",
        }
        rec = RecordingSession(self.project, [plan1, plan2_initial, plan2_rebased])
        dc.apply_live_canvas_event(page_prompt("pink header"), rec.session)
        dc.apply_live_canvas_event(page_prompt("rename brand to Acoustic Studio"), rec.session)
        self.assertEqual(len(rec.requests), 2)

        before = self.snapshot()
        first, second = [c.id for c in rec.session.changes]
        removed = dc.apply_live_canvas_event({"kind": "undo_entry", "tx_id": first}, rec.session)
        self.assertFalse(removed["ok"], removed)
        self.assertIn(second, removed["error"])
        self.assertEqual(len(rec.requests), 2)
        self.assertEqual(self.snapshot(), before)

    def test_persisted_history_restores_across_restart_and_invalidates_on_external_checkout(self) -> None:
        hist_file = self.project.root / ".dev/design/canvas-history.json"
        rec1 = RecordingSession(self.project, [PAGE_PLAN])
        rec1.session.history_path = hist_file
        dc.apply_live_canvas_event(page_prompt("add filter bar"), rec1.session)
        self.assertTrue(hist_file.is_file())

        # Restarting a new LiveEditSession restores baseline + changes when disk matches head.
        rec2 = RecordingSession(self.project, [])
        rec2.session.history_path = hist_file
        self.assertTrue(dc.load_session_history(rec2.session))
        self.assertEqual([c.id for c in rec2.session.changes], [c.id for c in rec1.session.changes])

        # External manual edit (e.g. `git checkout`) invalidates stale persisted history safely.
        self.page.write_text(PAGE_TSX, encoding="utf-8")
        rec3 = RecordingSession(self.project, [])
        rec3.session.history_path = hist_file
        self.assertTrue(dc.load_session_history(rec3.session))
        original = self.snapshot()
        refused = undo_last(rec3.session)
        self.assertFalse(refused["ok"])
        self.assertEqual(self.snapshot(), original)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.project = LiveProject()
        self.addCleanup(self.project.cleanup)
        self.rec = RecordingSession(self.project)
        self.session = self.rec.session
        self.session.target = glass_core.classify_target("https://lifecycle.test", session="alpha")
        self.session.history_path = self.project.root / "session.glass.json"
        self.original = self.project.hero.read_text()
        self.edited = self.original.replace("Acoustic Studio", "Edited Studio")
        self.session.glass.journal.apply("Change title", "Hero", [
            glass_core.TextPatchUnit(str(self.project.hero), self.original, self.edited)
        ])
        self.thread = self.session.glass.store.create_thread(
            glass_core.GlassAnchor("a", "dom", "Hero", {"selector": "h1"}, {}),
            "Why?", "Title", citations=[],
        )
        dc.load_session_history(self.session)

    def event(self, kind, **extra):
        result = dc.apply_live_canvas_batch([{"payload": {"kind": kind, **extra}}], self.session)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["ok"], result)
        return result[0]

    def blade(self):
        return self.rec.hud_calls("setBladeState")[-1]

    def test_dismiss_and_new_chat_clear_the_stream_and_keep_edits(self):
        self.event("delete_thread", threadId=self.thread["thread_id"])
        self.assertEqual([i["kind"] for i in self.blade()["chat_items"]], ["edit_receipt"])
        self.event("new_chat")
        self.assertEqual(self.blade()["chat_items"], [])
        self.assertEqual(self.blade()["active_edit_count"], 1)
        self.assertEqual(self.session.page_history, [], "a new chat is not told about the old one")
        self.assertEqual(self.project.hero.read_text(), self.edited)

    def test_revert_moves_between_versions_and_refreshes_the_page(self):
        reloads = []
        self.session.browser_reload = lambda: reloads.append(self.project.hero.read_text())
        self.event("save_checkpoint", label="Good title")
        checkpoint = self.blade()["checkpoints"][0]
        self.assertEqual((checkpoint["number"], checkpoint["label"]), (1, "Good title"))
        self.assertEqual(reloads, [], "saving a checkpoint does not touch the page")

        self.event("revert_to", target_id="original")
        self.assertEqual(self.project.hero.read_text(), self.original)
        self.assertEqual((self.session.changes, self.session.undo_stack), ([], []))
        self.assertTrue(self.blade()["original"]["is_current"])
        self.assertEqual(self.blade()["checkpoints"], [checkpoint])
        self.assertEqual(self.rec.hud_calls("setLiveStatus")[-1], {"state": "saved", "message": "Restored Original", "canUndo": False})

        self.event("revert_to", target_id=checkpoint["checkpoint_id"])
        self.assertEqual(self.project.hero.read_text(), self.edited)
        self.assertEqual(len(self.session.changes), 1)
        self.assertEqual(self.rec.hud_calls("setLiveStatus")[-1]["message"], "Restored checkpoint 1")
        self.assertEqual(reloads, [self.original, self.edited], "files land before the page reloads")
        self.assertEqual(len(self.session.glass.store.list_threads()), 1)

    def test_failed_page_refresh_still_reports_the_restore(self):
        def offline():
            raise dc.DesignError("daemon went away")

        self.session.browser_reload = offline
        self.event("revert_to", target_id="original")
        self.assertEqual(self.project.hero.read_text(), self.original)
        self.assertIn("Reload the page", self.rec.hud_calls("setLiveStatus")[-1]["message"])

    def test_revert_to_unknown_version_changes_nothing(self):
        sidecar = self.session.glass.store.path.read_bytes()
        result = dc.apply_live_canvas_event({"kind": "revert_to", "target_id": "cp-missing"}, self.session)
        self.assertFalse(result["ok"])
        self.assertEqual(self.project.hero.read_text(), self.edited)
        self.assertEqual(self.session.glass.store.path.read_bytes(), sidecar)
        self.assertEqual(self.rec.hud_calls("setLiveStatus")[-1]["state"], "error")

    def test_passive_permits_conversation_and_checkpoints_only(self):
        self.session.passive = True
        tx_id = self.session.changes[0].id
        for event in ({"kind": "revert_to", "target_id": "original"}, {"kind": "undo_entry", "tx_id": tx_id}):
            result = dc.apply_live_canvas_event(event, self.session)
            self.assertFalse(result["ok"], event)
        self.event("save_checkpoint")
        self.event("new_chat")
        self.assertEqual(self.project.hero.read_text(), self.edited)
        self.assertEqual(self.blade()["active_edit_count"], 1)

    def test_retired_wire_kinds_do_nothing(self):
        for kind in ("revert_all", "start_over", "lock_baseline", "clear_threads", "reset_changes", "remove_change", "undo_edit"):
            self.assertIsNone(dc.apply_live_canvas_event({"kind": kind}, self.session), kind)
        self.assertEqual(self.project.hero.read_text(), self.edited)
        self.assertEqual(len(self.session.glass.store.list_threads()), 1)

    def test_lifecycle_events_are_coalescing_barriers(self):
        for kind in dc.CONTROL_KINDS | dc.PROMPT_KINDS:
            result = dc.coalesce_live_events([tweak("gap", "1px", "2px"), {"kind": kind}, tweak("gap", "2px", "3px")])
            self.assertEqual([p["kind"] for p in result], ["token_tweak", kind, "token_tweak"])

    def test_web_launch_resume_fresh_reset_and_named_sidecar(self):
        from types import SimpleNamespace
        with patch.object(Path, "cwd", return_value=self.project.root), patch.dict(os.environ, {"AGENT_DO_CANVAS_HISTORY": "", "AGENT_DO_CANVAS_SINK": str(self.project.root / "events.jsonl"), "AGENT_DO_GLASS_NO_PREWARM": "1"}):
            args = SimpleNamespace(url="https://lifecycle.test", design=self.project.root / "DESIGN.md", watch=True,
                                   passive=False, session="alpha", fresh=False, reset=False, json=True)
            target = glass_core.classify_target(args.url, session="alpha")
            # Seed both namespaces through the actual persistence owners.
            for name in ("alpha", "beta"):
                store = glass_core.MarginaliaStore(glass_core.classify_target(args.url, session=name).sidecar_path)
                store.create_thread(glass_core.GlassAnchor("a", "dom", "Hero", {"selector": "h1"}, {}), "Why?", name, citations=[])
            journal = glass_core.TransactionJournal(target.sidecar_path)
            journal.apply("Second title", "Hero", [glass_core.TextPatchUnit(str(self.project.hero), self.edited, "new content")])

            def launch():
                with patch.object(dc, "BrowseDaemonClient") as client:
                    instance = client.return_value
                    instance.socket_path = self.project.root / "fake.sock"
                    instance.request.side_effect = lambda command, **kw: {"events": [{"seq": 1, "payload": {"kind": "proto_action", "proto_action": "lock"}}]} if command.get("mode") == "drain" else {"result": {"mounted": True}}
                    self.assertEqual(dc.run_canvas(args), 0)
                    scripts = [call.args[0].get("script", "") for call in instance.request.call_args_list]
                    return scripts

            scripts = launch()
            self.assertTrue(any("setBladeState(" in script and "alpha" in script for script in scripts))
            self.assertEqual(self.project.hero.read_text(), "new content")
            args.fresh = True
            launch()
            self.assertEqual(glass_core.MarginaliaStore(target.sidecar_path).list_threads(), [])
            self.assertEqual(self.project.hero.read_text(), "new content")
            self.assertEqual(len(journal.list_transactions()), 1)
            args.reset = True
            scripts = launch()
            self.assertTrue(any("setBladeState(" in script and '"transactions":[]' in script for script in scripts))
            self.assertEqual(self.project.hero.read_text(), self.edited)
            self.assertEqual(journal.list_transactions(), [])
            beta = glass_core.classify_target(args.url, session="beta").sidecar_path
            self.assertNotEqual(target.sidecar_path, beta)
            self.assertEqual(len(glass_core.MarginaliaStore(beta).list_threads()), 1)
            args.passive = True
            with patch.object(dc, "BrowseDaemonClient") as client, self.assertRaisesRegex(dc.DesignError, "--reset.*--passive"):
                dc.run_canvas(args)
            client.assert_not_called()


class RoleTimeoutAndCliTests(unittest.TestCase):
    def test_vision_role_timeout_resolves_to_150s(self) -> None:
        import ai_router

        saved = os.environ.pop("AGENT_DO_MODELS_FILE", None)
        try:
            self.assertEqual(ai_router.role_timeout_seconds("vision"), 150.0)
            self.assertEqual(ai_router.role_timeout_seconds("code"), 90.0)
            self.assertEqual(ai_router.role_timeout_seconds("page_edit"), 150.0)
            self.assertEqual(ai_router.role_timeout_seconds("fast"), ai_router.DEFAULT_CLIENT_TIMEOUT_SECONDS)
        finally:
            if saved is not None:
                os.environ["AGENT_DO_MODELS_FILE"] = saved

    def test_apply_and_passive_flags(self) -> None:
        parser = design.build_parser()
        args = parser.parse_args(["open", "http://x", "--watch"])
        self.assertEqual((args.watch, args.apply, args.passive), (True, False, False))
        args = parser.parse_args(["open", "http://x", "--watch", "--passive"])
        self.assertTrue(args.passive)
        with self.assertRaises(SystemExit):
            parser.parse_args(["open", "http://x", "--watch", "--apply", "--passive"])
        self.assertEqual(design.main(["open", "http://127.0.0.1:9", "--apply"]), 2)


class FakeBrowseDaemon:
    """Minimal agent-browse daemon speaking the newline-JSON Unix-socket protocol."""

    def __init__(self, session: str, drain_batches: list[list[dict]]) -> None:
        self.session = session
        self.path = Path(tempfile.gettempdir()) / f"agent-browser-{session}.sock"
        self.batches = list(drain_batches)
        self.requests: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        self.sock.listen(16)
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _reply(self, req: dict) -> dict:
        action = req.get("action")
        base = {"id": req.get("id"), "success": True}
        if action == "ping":
            return {**base, "session": self.session}
        if action == "expose" and req.get("mode") == "drain":
            events = self.batches.pop(0) if self.batches else []
            return {**base, "data": {"events": events}}
        if action == "expose":
            return {**base, "data": {"lastSeq": 0}}
        if action == "evaluate":
            return {**base, "data": {"result": {"mounted": True, "shadowClosed": True}}}
        if action in ("navigate", "url"):
            return {**base, "data": {"url": req.get("url") or "http://fake.test/"}}
        return {**base, "data": {}}

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                buf = b""
                while b"\n" not in buf:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                if not buf.strip():
                    continue
                req = json.loads(buf.split(b"\n", 1)[0])
                self.requests.append(req)
                conn.sendall((json.dumps(self._reply(req)) + "\n").encode("utf-8"))

    def scripts(self) -> list[str]:
        return [str(r.get("script") or "") for r in self.requests if r.get("action") in ("evaluate", "addinitscript")]

    def hud_pushes(self) -> list[str]:
        """Scripts the watcher sent to drive the HUD (not the overlay source itself)."""
        return [s for s in self.scripts() if s.startswith("window.__AGENT_DO_CANVAS__ && typeof")]

    def close(self) -> None:
        self._stop = True
        try:
            self.sock.close()
        finally:
            self.path.unlink(missing_ok=True)


class WatchLoopEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = LiveProject()
        self.original = self.project.hero.read_bytes()
        self.plan = self.project.root / "plan.json"
        self.plan.write_text(json.dumps(_plan('className="gap-4 flex"', 'className="gap-6 flex"')), encoding="utf-8")

    def tearDown(self) -> None:
        self.project.cleanup()

    def _run(self, *extra: str) -> tuple[subprocess.CompletedProcess, FakeBrowseDaemon]:
        session = "cvl-" + uuid.uuid4().hex[:8]
        batches = [
            [
                {"seq": 1, "payload": tweak("gap", "16px", "20px")},
                {"seq": 2, "payload": tweak("gap", "20px", "24px")},
            ],
            [{"seq": 3, "payload": {"kind": "proto_action", "proto_action": "lock"}}],
        ]
        daemon = FakeBrowseDaemon(session, batches)
        env = os.environ.copy()
        env.update(
            {
                "AGENT_BROWSER_HEADED": "0",
                "AGENT_DO_CANVAS_SINK": str(self.project.root / "events.jsonl"),
                dc.TEST_PATCHER_ENV: str(self.plan),
            }
        )
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(TOOL / "glass.py"),
                    "open",
                    "http://fake.test/",
                    "--session",
                    session,
                    "--design",
                    str(self.project.root / "DESIGN.md"),
                    "--watch",
                    "--json",
                    *extra,
                ],
                cwd=self.project.root,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
        finally:
            daemon.close()
        return proc, daemon

    def test_watch_json_live_patches_source_and_keeps_jsonl_intact(self) -> None:
        proc, daemon = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        streamed = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual([e["seq"] for e in streamed], [1, 2, 3])
        self.assertIn('className="gap-6 flex"', self.project.hero.read_text(encoding="utf-8"))
        self.assertIn("[live_edit] Updated src/components/Hero.tsx: Tightened hero gap", proc.stderr)
        scripts = daemon.scripts()
        self.assertTrue(any('"liveEdit":true' in s for s in scripts))
        pushes = daemon.hud_pushes()
        self.assertTrue(any("onLiveApplied(" in s for s in pushes))
        self.assertTrue(any('"state":"applying"' in s for s in pushes))

    def test_watch_passive_only_logs(self) -> None:
        proc, daemon = self._run("--passive")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len([line for line in proc.stdout.splitlines() if line.strip()]), 3)
        self.assertEqual(self.project.hero.read_bytes(), self.original)
        self.assertNotIn("[live_edit]", proc.stderr)
        scripts = daemon.scripts()
        self.assertTrue(any('"liveEdit":false' in s for s in scripts))
        self.assertTrue(any("setBladeState" in p for p in daemon.hud_pushes()))
        self.assertFalse(any("onLiveApplied" in p for p in daemon.hud_pushes()))


if __name__ == "__main__":
    unittest.main()

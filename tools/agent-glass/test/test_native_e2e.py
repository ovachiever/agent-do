"""Native CLI integration through real editor/audit owners, with GUI/provider I/O mocked."""

from __future__ import annotations

from contextlib import ExitStack, redirect_stdout, redirect_stderr
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1]
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(ROOT / "tools/agent-design"))
sys.path.insert(0, str(ROOT / "tools/agent-glass"))
sys.path.insert(0, str(TOOL.parents[1] / "lib"))
import ai_router
import design
import glass
import glass_core
import glass_harness
sys.path.insert(0, str(ROOT / "tools/agent-design/test"))
import glass_web_app as canvas
import design_audit as audit
import design_native_bridge
from design_native_bridge import NativeTarget, NativeBridgeError
from test_mobile_audit import png


class CanvasBinaryCacheTests(unittest.TestCase):
    def test_cache_separates_checkouts_and_invalidates_changed_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            binaries = []
            with patch.object(Path, "home", return_value=root / "home"), patch.object(
                design_native_bridge, "_run", return_value=""
            ) as compile_swift:
                for checkout in ("primary", "worktree"):
                    tools = root / checkout / "tools"
                    tool = tools / "agent-design"
                    tool.mkdir(parents=True)
                    source = tools / "agent-glass" / "app_glass.swift"
                    source.parent.mkdir()
                    source.write_text("print(#filePath)\n")
                    with patch.object(design_native_bridge, "TOOL", tool):
                        binary = design_native_bridge.ensure_canvas_glass_binary()
                        self.assertEqual(compile_swift.call_args.args[0][3], str(source))
                        self.assertTrue(os.access(binary, os.X_OK))
                        calls = compile_swift.call_count
                        self.assertEqual(design_native_bridge.ensure_canvas_glass_binary(), binary)
                        self.assertEqual(compile_swift.call_count, calls)
                        binaries.append(binary)
                self.assertNotEqual(*binaries)
                self.assertEqual(compile_swift.call_count, 2)
                source.write_text("print(#filePath, 2)\n")
                with patch.object(design_native_bridge, "TOOL", tool):
                    self.assertNotEqual(design_native_bridge.ensure_canvas_glass_binary(), binaries[-1])
                self.assertEqual(compile_swift.call_count, 3)

    def test_symlink_alias_reuses_resolved_source_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tool = root / "tools" / "agent-design"
            tool.mkdir(parents=True)
            source = tool.parent / "agent-glass" / "app_glass.swift"
            source.parent.mkdir()
            source.write_text("print(#filePath)\n")
            alias = root / "alias"
            alias.symlink_to(tool.parent, target_is_directory=True)
            with patch.object(Path, "home", return_value=root / "home"), patch.object(
                design_native_bridge, "_run", return_value=""
            ) as compile_swift:
                with patch.object(design_native_bridge, "TOOL", alias / "agent-design"):
                    binary = design_native_bridge.ensure_canvas_glass_binary()
                self.assertEqual(compile_swift.call_args.args[0][3], str(source))
                with patch.object(design_native_bridge, "TOOL", tool):
                    self.assertEqual(design_native_bridge.ensure_canvas_glass_binary(), binary)
                self.assertEqual(compile_swift.call_count, 1)


class NativeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(
            self.stack.enter_context(tempfile.TemporaryDirectory())
        ).resolve()
        self.stack.enter_context(patch.object(Path, "cwd", return_value=self.root))
        self.stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "AGENT_DO_HOME": str(self.root / "home"),
                    "AGENT_DO_CANVAS_SINK": str(
                        self.root / ".dev/design/canvas-events.jsonl"
                    ),
                    "AGENT_DO_CANVAS_HISTORY": str(
                        self.root / ".dev/design/canvas-history.json"
                    ),
                    "AGENT_DO_CANVAS_TEST_PATCHER": "",
                },
            )
        )
        self.output = self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.stack.enter_context(
            patch.object(glass_core, "hydrate_credentials", return_value=[])
        )
        self.stack.enter_context(patch.object(glass_core, "select_harness", return_value="api"))
        self.write(
            "DESIGN.md",
            '---\ncolors:\n  primary: "#223344"\nspacing:\n  sm: 8\n---\n# Native contract\n',
        )
        self.write(".design/tokens.ts", "export const spacing = { sm: 8 };\n")
        self.write(
            ".design/DesignTokens.swift", "enum DesignTokens { static let sm = 8 }\n"
        )
        self.target = NativeTarget(
            42,
            99,
            "Simulator",
            "Phone",
            {"width": 400, "height": 800},
            udid="device-1",
            name="iPhone",
        )
        self.hierarchy = {
            "content_bounds": {"x": 0, "y": 0, "width": 400, "height": 800},
            "elements": [
                {
                    "id": "screen",
                    "role": "AXGroup",
                    "label": "Screen",
                    "frame": {"x": 20, "y": 120, "width": 360, "height": 600},
                }
            ],
        }
        self.png = png(400, 800, lambda x, y: (255, 255, 255, 255))
        self.requests = []
        self.plans = []
        self.commands = []
        self.events = []
        self.observed = []
        self.closed = False
        self.stack.enter_context(
            patch.object(ai_router, "llm_call", side_effect=self.model)
        )
        for module in (canvas, audit):
            self.stack.enter_context(
                patch.object(module, "discover_native_target", return_value=self.target)
            )
            self.stack.enter_context(
                patch.object(
                    module,
                    "inspect_native_hierarchy",
                    side_effect=lambda *a, **kw: self.hierarchy,
                )
            )
            self.stack.enter_context(
                patch.object(
                    module, "capture_target_screenshot", side_effect=self.capture
                )
            )
        owner = self

        class Hud:
            def __init__(self, target):
                self.target = target

            def __enter__(self):
                return self

            def __exit__(self, *args):
                owner.closed = True

            def send(self, command):
                owner.commands.append(command)

            def receive(self):
                event = owner.events.pop(0)
                return event() if callable(event) else event

        self.stack.enter_context(patch.object(canvas, "GlassHudProcess", Hud))

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def capture(self, target, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(self.png)
        return {"path": str(out), "pixel_width": 400, "pixel_height": 800, "scale": 1}

    def model(self, role, messages, **kwargs):
        self.requests.append({"role": role, "messages": messages, **kwargs})
        return SimpleNamespace(
            text=json.dumps(self.plans.pop(0)), provider="test", model=role
        )

    def undo(self, index=0):
        def event():
            self.observed.append(
                {
                    p.name: p.read_text()
                    for p in self.root.rglob("*")
                    if p.suffix in {".tsx", ".swift"}
                }
            )
            active = [
                t for t in self.blade()["transactions"] if t["status"] == "active"
            ]
            return {"kind": "undo_entry", "tx_id": active[index]["tx_id"]}

        return event

    def blade(self):
        """The last state the native companion was sent."""
        return [c for c in self.commands if c["type"] == "blade_state"][-1]

    def statuses(self):
        return [c["state"] for c in self.commands if c["type"] == "status"]

    def test_exact_verbs_and_native_defaults(self):
        parser = design.build_parser()
        self.assertEqual(
            set(parser._subparsers._group_actions[0].choices),
            {"init", "asset", "audit"},
        )
        self.assertEqual(parser.parse_args(["init"]).target, "auto")
        args = glass.build_parser().parse_args(["open", "--ios", "--metro"])
        self.assertIs(args.ios, True)
        self.assertEqual(args.metro, "http://localhost:8081")
        self.assertIsNone(args.target)
        self.assertEqual(
            parser.parse_args(["audit", "--app", "Notes"]).appearances, "current"
        )

    def test_init_native_targets_reach_compilers(self):
        target = self.root / "new"
        target.mkdir()
        self.assertEqual(
            design.main(
                [
                    "init",
                    "--target",
                    "all",
                    "--archetype",
                    "almanac",
                    "--dir",
                    str(target),
                    "--json",
                ]
            ),
            0,
        )
        for name in ("tokens.css", "tokens.ts", "DesignTokens.swift"):
            self.assertTrue((target / ".design" / name).is_file())

    def test_native_cli_routing_and_conflicting_targets(self):
        for argv in (
            ["open", "--ios"],
            ["open", "--metro"],
            ["open", "--app", "Notes"],
        ):
            with patch.object(canvas, "run_native_canvas", return_value=0) as run:
                self.assertEqual((glass.main(argv) if argv[0] == "open" else design.main(argv)), 0)
                run.assert_called_once()
        for argv in (
            ["open"],
            ["open", "http://localhost", "--ios"],
            ["open", "--app", "Notes", "--ios"],
            ["open", "http://localhost", "--metro"],
            ["audit", "--ios", "--fast", "View.swift"],
            ["audit", "--app", "Notes", "--appearances", "dark"],
        ):
            with self.subTest(argv=argv):
                self.assertNotEqual((glass.main(argv) if argv[0] == "open" else design.main(argv)), 0)

    def test_simulator_and_device_hub_open_and_audit(self):
        for owner in ("Simulator", "Device Hub", "DeviceHub"):
            native = replace(self.target, owner_name=owner)
            with self.subTest(owner=owner), patch.object(
                canvas, "discover_native_target", return_value=native
            ), patch.object(audit, "discover_native_target", return_value=native):
                self.closed = False
                self.events = [{"kind": "closed"}]
                self.assertEqual(glass.main(["open", "--ios"]), 0)
                self.assertTrue(self.closed)
                self.output.seek(0)
                self.output.truncate()
                self.assertEqual(design.main(["audit", "--ios", "--no-vision", "--json"]), 0)
                report = json.loads(self.output.getvalue())
                receipt = json.loads(Path(report["receipt_path"]).read_text())
                self.assertTrue(receipt["clean"])
                self.assertEqual(receipt["rules_checked"], 10)

    def test_glass_annotations_edit_and_undo_tsx_and_swift(self):
        for ext, content in (
            ("tsx", "export const Screen = () => <Text>Before</Text>;\n"),
            (
                "swift",
                'import SwiftUI\nstruct Screen: View { var body: some View { Text("Before") } }\n',
            ),
        ):
            with self.subTest(ext=ext):
                path = self.write(f"Screens/Screen.{ext}", content)
                self.hierarchy["elements"][0]["source_file"] = str(path)
                self.plans = [
                    {
                        "edits": [{"search": "Before", "replace": "After"}],
                        "summary": "Update copy",
                    }
                ]
                self.events = [
                    {
                        "kind": "interact",
                        "capture_mode": "click",
                        "element": {"id": "screen"},
                        "prompt": "Update copy",
                    },
                    self.undo(),
                    {"kind": "closed"},
                ]
                self.assertEqual(glass.main(["open", "--ios", "--json"]), 0)
                self.assertEqual(path.read_text(), content)
                self.assertIn("After", self.observed[-1][path.name])
                self.assertEqual(self.requests[-1]["role"], "code")
                self.assertEqual(self.requests[-1]["images"], [self.png])
                self.assertIn(
                    "DesignTokens", self.requests[-1]["messages"][-1]["content"]
                )
                self.assertIn("tokens.ts", self.requests[-1]["messages"][-1]["content"])
                self.assertTrue(self.closed)
        log = (self.root / ".dev/design/canvas-events.jsonl").read_text().splitlines()
        self.assertEqual(len(log), 6)
        self.assertEqual(json.loads(log[1])["payload"]["kind"], "undo_entry")

    def test_page_edit_multifile_and_model_choices(self):
        first = self.write(
            "Screens/Screen.tsx", "export const Screen = () => <Text>Before</Text>;\n"
        )
        second = self.write(
            "Views/Details.swift",
            'import SwiftUI\nstruct Details: View { var body: some View { Text("Before") } }\n',
        )
        self.hierarchy["elements"][0]["source_file"] = str(first)
        self.hierarchy["elements"].append(
            {
                **self.hierarchy["elements"][0],
                "id": "details",
                "source_file": str(second),
            }
        )
        for choice, model in (
            ("opus", "anthropic/claude-opus-5-5"),
            ("neon", "google/gemini-4-neon"),
            ("sonnet", "anthropic/claude-sonnet-5-5"),
            ("carbon", "google/gemini-4-carbon"),
            ("astra", "openrouter/openai/gpt-6-astra"),
            ("sol", "openrouter/openai/gpt-6.2-sol"),
        ):
            self.plans = [
                {
                    "edits": [
                        {
                            "file": str(p.relative_to(self.root)),
                            "search": "Before",
                            "replace": "After",
                        }
                        for p in (first, second)
                    ],
                    "summary": "Both screens",
                    "create_files": [],
                }
            ]
            self.events = [
                {
                    "kind": "interact",
                    "prompt": "Change both",
                    "model_choice": choice,
                },
                self.undo(),
                {"kind": "closed"},
            ]
            self.assertEqual(glass.main(["open", "--app", "99", "--json"]), 0)
            self.assertIn("Before", first.read_text())
            self.assertIn("Before", second.read_text())
            self.assertEqual(self.requests[-1]["role"], "code")
            self.assertEqual(self.requests[-1]["model_override"], model)
            self.assertEqual(self.requests[-1]["images"], [self.png])
            self.assertIn('"landmarks"', self.requests[-1]["messages"][-1]["content"])

    def test_unresolved_annotation_uses_vision_candidates_without_guessing(self):
        a = self.write(
            "Views/Alpha.swift",
            'import SwiftUI\nstruct Alpha: View { var body: some View { Text("Before") } }\n',
        )
        b = self.write(
            "Views/Beta.swift",
            'import SwiftUI\nstruct Beta: View { var body: some View { Text("Other") } }\n',
        )
        self.plans = [
            {
                "edits": [
                    {
                        "file": "Views/Alpha.swift",
                        "search": "Before",
                        "replace": "After",
                    }
                ],
                "summary": "Alpha",
                "create_files": [],
            }
        ]
        self.events = [
            {"kind": "interact", "capture_mode": "click", "element": {"id": "screen"}, "prompt": "Change this"},
            {"kind": "closed"},
        ]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("After", a.read_text())
        self.assertIn("Other", b.read_text())
        self.assertEqual(self.requests[-1]["role"], "code")
        self.assertEqual(self.requests[-1]["images"], [self.png])
        self.assertIn("Views/Beta.swift", self.requests[-1]["messages"][-1]["content"])

    def test_marquee_uses_all_intersecting_sources(self):
        a = self.write("Screens/A.tsx", "export const A = () => <Text>A</Text>;\n")
        b = self.write("Screens/B.tsx", "export const B = () => <Text>B</Text>;\n")
        self.hierarchy["elements"] = [
            {**self.hierarchy["elements"][0], "id": p.stem, "source_file": str(p)}
            for p in (a, b)
        ]
        self.plans = [
            {
                "edits": [
                    {"file": "Screens/A.tsx", "search": ">A<", "replace": ">C<"},
                    {"file": "Screens/B.tsx", "search": ">B<", "replace": ">D<"},
                ],
                "summary": "Both",
                "create_files": [],
            }
        ]
        self.events = [
            {
                "kind": "interact",
                "capture_mode": "marquee",
                "rect": {"x": 0, "y": 0, "width": 400, "height": 800},
                "prompt": "Change both",
            },
            self.undo(),
            {"kind": "closed"},
        ]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn(">C<", self.observed[-1]["A.tsx"])
        self.assertIn(">D<", self.observed[-1]["B.tsx"])
        self.assertIn(">A<", a.read_text())
        self.assertIn(">B<", b.read_text())

    def test_remove_older_edit_preserves_later_disjoint_edit(self):
        path = self.write(
            "Views/Screen.swift", "import SwiftUI\n// First\n\n\n\n\n\n// Second\n"
        )
        self.hierarchy["elements"][0]["source_file"] = str(path)
        self.plans = [
            {"edits": [{"search": old, "replace": new}], "summary": old}
            for old, new in (("First", "One"), ("Second", "Two"))
        ]
        annotation = {"kind": "interact", "capture_mode": "click", "element": {"id": "screen"}, "prompt": "Change this"}
        self.events = [annotation, annotation, self.undo(0), {"kind": "closed"}]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("First", path.read_text())
        self.assertIn("Two", path.read_text())
        self.assertEqual(len(self.requests), 2)
        history = json.loads(
            (self.root / ".dev/design/canvas-history.json").read_text()
        )
        self.assertTrue(history)

    def test_native_multifile_annotation_conflict_refuses_without_model_replay(self):
        path = self.write("Views/Alpha.swift", "import SwiftUI\n// Before\n")
        other = self.write("Views/Beta.swift", "import SwiftUI\n// Other\n")
        self.plans = [
            {
                "edits": [
                    {"file": "Views/Alpha.swift", "search": "Before", "replace": "One"}
                ],
                "summary": "First",
                "create_files": [],
            },
            {
                "edits": [
                    {"file": "Views/Alpha.swift", "search": "One", "replace": "Two"}
                ],
                "summary": "Second",
                "create_files": [],
            },
            {
                "edits": [
                    {"file": "Views/Alpha.swift", "search": "Before", "replace": "Two"}
                ],
                "summary": "Replayed second",
                "create_files": [],
            },
        ]
        annotation = {
            "kind": "interact",
            "capture_mode": "click",
            "element": {"id": "screen"},
            "prompt": "Change this",
        }
        self.events = [annotation, annotation, self.undo(0), {"kind": "closed"}]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("Two", path.read_text())
        self.assertIn("Other", other.read_text())
        self.assertEqual(len(self.requests), 2)
        self.assertTrue(any(c.get("state") == "error" for c in self.commands))

    def test_native_challenge_is_read_only_and_persistent(self):
        path = self.write("Views/Alpha.swift", "import SwiftUI\n// Before\n")
        self.events = [{"kind": "interact", "prompt": "Why this layout?"}, {"kind": "closed"}]
        answer = {"answer": "Check the spacing.", "citations": ["[Views/Alpha.swift:2]"], "contradictions": [], "suggested_edit": None}
        with patch.object(canvas.GlassModelRouter, "ask_socratic", return_value=answer):
            self.assertEqual(glass.main(["open", "--ios", "--passive"]), 0)
        self.assertEqual(path.read_text(), "import SwiftUI\n// Before\n")
        self.assertFalse(self.requests)
        self.assertEqual([i["kind"] for i in self.blade()["chat_items"]], ["thread"])
        self.assertTrue(self.blade()["capabilities"]["passive"])

    ANSWER = {
        "answer": "The gap is 8 points.",
        "citations": [],
        "contradictions": [],
        "suggested_edit": "Use a 16 point gap",
    }

    def screen(self, ext="swift"):
        path = self.write(
            f"Views/Screen.{ext}",
            'import SwiftUI\nstruct Screen: View { var body: some View { Text("Before") } }\n',
        )
        self.hierarchy["elements"][0]["source_file"] = str(path)
        return path

    def test_interact_question_answers_without_editing_and_reply_can_apply(self):
        path = self.screen()
        before = path.read_text()
        self.plans = [
            {
                "edits": [{"file": "Views/Screen.swift", "search": "Before", "replace": "After"}],
                "summary": "Widened the gap",
                "create_files": [],
            }
        ]

        def thread(kind, **fields):
            def event():
                self.observed.append(path.read_text())
                item = next(i for i in self.blade()["chat_items"] if i["kind"] == "thread")
                return {"kind": kind, "threadId": item["thread_id"], **fields}

            return event

        self.events = [
            {
                "kind": "interact",
                "prompt": "Why is this gap so tight?",
                "capture_mode": "click",
                "element": {"id": "screen"},
                "selectionLabel": "Screen",
            },
            thread("interact", prompt="Is that a token?"),
            thread("apply_thread"),
            {"kind": "closed"},
        ]
        with patch.object(
            canvas.GlassModelRouter, "ask_socratic", return_value=self.ANSWER
        ) as ask:
            self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(len(ask.call_args.kwargs["history"]), 1)
        self.assertEqual(self.observed, [before, before], "a question never edits")
        self.assertIn("After", path.read_text())
        items = self.blade()["chat_items"]
        self.assertEqual([i["kind"] for i in items], ["thread", "thread", "edit_receipt"])
        self.assertEqual(items[0]["anchor"]["label"], "Screen")
        self.assertEqual(items[-1]["summary"], "Widened the gap")
        self.assertEqual(items[-1]["anchor_label"], "Use a 16 point gap")
        self.assertEqual(self.blade()["active_edit_count"], 1)
        self.assertNotIn("error", self.statuses())
        self.assertIn("Use a 16 point gap", self.requests[-1]["messages"][-1]["content"])

    def test_interact_imperative_edits_the_selection_or_the_whole_screen(self):
        for selected in (True, False):
            with self.subTest(selected=selected):
                path = self.screen()
                self.requests, self.commands = [], []
                edit = {"search": "Before", "replace": "After"}
                self.plans = [
                    {"edits": [edit], "summary": "Copy"}
                    if selected
                    else {
                        "edits": [{"file": "Views/Screen.swift", **edit}],
                        "summary": "Copy",
                        "create_files": [],
                    }
                ]
                event = {"kind": "interact", "prompt": "Change the copy", "model": "sonnet"}
                if selected:
                    event.update(capture_mode="click", element={"id": "screen"})
                self.events = [event, self.undo(), {"kind": "closed"}]
                self.assertEqual(glass.main(["open", "--ios"]), 0)
                self.assertIn("After", self.observed[-1]["Screen.swift"])
                self.assertIn("Before", path.read_text())
                self.assertEqual(
                    self.requests[0]["model_override"], "anthropic/claude-sonnet-5-5"
                )
                receipt = self.blade()["chat_items"][-1]
                self.assertEqual(
                    (receipt["kind"], receipt["can_undo"]), ("edit_receipt", False)
                )
                self.assertNotIn("error", self.statuses())

    def test_interact_question_needs_no_resolvable_source(self):
        self.hierarchy["elements"] = []
        self.events = [
            {"kind": "interact", "prompt": "Should we split this screen?"},
            {"kind": "closed"},
        ]
        with patch.object(
            canvas.GlassModelRouter, "ask_socratic", return_value=self.ANSWER
        ):
            self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertNotIn("error", self.statuses())
        self.assertEqual(len(self.blade()["chat_items"]), 1)

    def test_progress_stream_and_completion_reach_native_pipe(self):
        self.events = [
            {"kind": "model_controls", "model": "neon", "harness": "auto", "effort": "auto"},
            {"kind": "interact", "prompt": "Why this layout?"},
            {"kind": "closed"},
        ]
        def answer(*args, on_progress, **kwargs):
            on_progress({"phase": "think", "thought": "Checking the selected layout"})
            return self.ANSWER
        with patch.object(canvas.GlassModelRouter, "ask_socratic", side_effect=answer):
            self.assertEqual(glass.main(["open", "--ios"]), 0)
        progress = [c for c in self.commands if c["type"] == "progress"]
        self.assertTrue(progress[0]["active"])
        self.assertFalse(progress[0]["boss_mode"])
        for snapshot in progress:
            self.assertEqual(snapshot["scene_family"], "discovery")
            self.assertEqual(snapshot["gauge_mode"], "fill")
            self.assertEqual(snapshot["actor_asset"], "scene-explain")
            self.assertNotIn("verify", [step["id"] for step in snapshot["steps"]])
            self.assertNotIn("Saving checkpoint", [step["label"] for step in snapshot["steps"]])
        self.assertTrue(any(c["thought"] == "Checking the selected layout" for c in progress))
        self.assertFalse(progress[-1]["active"])
        self.assertTrue(all(step["state"] == "done" for step in progress[-1]["steps"]))
        self.assertEqual(self.blade()["model_controls"]["effort"], "auto")

    def test_checkpoints_and_original_restore_without_erasing_versions(self):
        path = self.screen()
        original = path.read_text()
        self.plans = [
            {"edits": [{"search": a, "replace": b}], "summary": b}
            for a, b in (("Before", "First"), ("First", "Second"))
        ]
        edit = {
            "kind": "interact",
            "prompt": "Change the copy",
            "capture_mode": "click",
            "element": {"id": "screen"},
        }
        seen = []

        def then(event):
            def run():
                seen.append((path.read_text(), self.blade()))
                return event(self.blade()) if callable(event) else event

            return run

        self.events = [
            edit,
            {"kind": "save_checkpoint"},
            edit,
            then({"kind": "revert_to", "target_id": "original"}),
            then(
                lambda blade: {
                    "kind": "revert_to",
                    "target_id": blade["checkpoints"][0]["checkpoint_id"],
                }
            ),
            then({"kind": "closed"}),
        ]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertNotIn("error", self.statuses())
        self.assertIn("Second", seen[0][0])
        self.assertEqual(seen[1][0], original)
        self.assertTrue(seen[1][1]["original"]["is_current"])
        self.assertEqual(seen[1][1]["active_edit_count"], 0)
        self.assertEqual(len(seen[1][1]["checkpoints"]), 1, "Original keeps checkpoints")
        self.assertIn("First", seen[2][0])
        self.assertEqual(seen[2][1]["active_edit_count"], 1)

    def test_model_pill_choice_persists_and_bad_pair_snaps_back(self):
        def controls():
            c = self.blade()["model_controls"]
            return c["model"], c["harness"], c["effort"], c["effort_explicit"]

        seen = []

        def then(event):
            return lambda: (seen.append(controls()), event)[1]

        self.events = [
            {"kind": "model_controls", "model": "sonnet", "harness": "auto", "effort": None},
            then({"kind": "model_controls", "model": "sonnet", "harness": "codex", "effort": None}),
            then({"kind": "model_controls", "model": "sol", "harness": "codex", "effort": "xhigh"}),
            then({"kind": "new_chat"}),
            then({"kind": "closed"}),
        ]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertEqual(seen[0], ("sonnet", "auto", "auto", False))
        self.assertEqual(seen[1], seen[0], "a refused pair keeps the working choice")
        self.assertEqual(seen[2], ("sol", "codex", "xhigh", True))
        self.assertEqual(seen[3], seen[2])
        self.assertEqual(self.statuses().count("error"), 1)

    def test_blade_defaults_to_neon_adaptive_auto(self):
        self.events = [{"kind": "closed"}]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertEqual(
            self.blade()["model_controls"],
            {"model": "neon", "harness": "auto", "effort": "auto", "effort_explicit": False},
        )

    @unittest.skipUnless(sys.platform == "darwin", "Apple SDK required")
    def test_native_blade_self_test(self):
        """Execute offscreen layout, all 13 scenes/21 strips, both gauges and contrast."""
        binary = design_native_bridge.ensure_canvas_glass_binary()
        done = subprocess.run(
            [str(binary), "--self-test"], capture_output=True, text=True,
            env={**os.environ, "AGENT_DO_GLASS_SPRITES_DIR": str(TOOL / "assets/sprites")},
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        receipt = json.loads(done.stdout)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["adherence"], {
            "initial": "visible", "minimized": "parked", "restored": "visible",
            "hidden": "parked", "unhidden": "visible", "other_space": "parked",
            "returned_space": "visible", "blade_occluded": "parked",
            "host_frontmost": "visible", "foreign_frontmost": "parked",
            "minimized_host_frontmost": "parked", "hidden_host_frontmost": "parked",
            "half_host_occluded": "parked", "side_by_side": "visible",
            "foreign_behind": "visible", "same_app": "visible", "own_panel": "visible",
            "offscreen_foreign": "visible", "interacting": "visible",
            "minimized_while_interacting": "parked", "closed": "closed", "terminated": "closed",
            "terminated_offscreen": "closed",
            "partial_overlap": "visible", "threshold_overlap": "parked",
            "adjacent_app": "visible", "blade_only_overlap": "parked",
        })
        mechanics = receipt["mechanics"]
        self.assertEqual(mechanics["collapsed_title"], "▸ How it works")
        self.assertEqual(mechanics["expanded_title"], "▾ How it works")
        for invariant in ("answer_selectable", "mechanics_selectable", "retained_after_update",
                          "collapse_overrides_default", "default_expanded"):
            self.assertTrue(mechanics[invariant], invariant)
        self.assertEqual(mechanics["empty_drawer_count"], 0)
        self.assertGreater(mechanics["detail_frame"]["width"], 100)
        self.assertGreater(mechanics["detail_frame"]["height"], 0)
        self.assertEqual(
            receipt["host_protocol"],
            ["tracking", "retarget", "host_selection", "hints", "citations", "export"],
        )
        events = receipt["host_protocol_events"]
        interactions = [event for event in events if event["kind"] == "interact"]
        self.assertEqual(len(interactions), 2)
        for event in interactions:
            self.assertEqual(event["host_selection"], {"sheet": "Change Log", "range": "B4:F18"})
            self.assertEqual(event["selectionLabel"], "Change Log · B4:F18")
            self.assertNotIn("capture_mode", event)
        self.assertEqual(events.count({"kind": "clear_host_selection"}), 2)
        citations = [event["citation"] for event in events if event["kind"] == "navigate_citation"]
        self.assertEqual(citations[:2], ["[Change Log!B4:F18]", "[Budget!A1]"])
        self.assertEqual(len(citations), 3)
        self.assertIn(
            {"kind": "export_copy", "path": "/a copy.xlsx", "source_id": "current"}, events
        )
        thresholds = {
            "panel_primary": 7, "panel_muted": 4.5, "guide_muted": 4.5,
            "composer": 7, "placeholder": 4.5, "selection": 4.5,
            "prompt": 7, "receipt": 9, "checkpoint": 7,
            "progress_primary": 7, "progress_muted": 4.5,
        }
        self.assertEqual(set(receipt["over_white_contrast"]), set(thresholds))
        for surface, minimum in thresholds.items():
            with self.subTest(surface=surface):
                self.assertGreaterEqual(receipt["over_white_contrast"][surface], minimum)

    @unittest.skipUnless(sys.platform == "darwin", "Apple SDK required")
    def test_native_composer_startup_and_retina_preview(self):
        """Attach at zero height, resize offscreen, and decode the production view snapshot."""
        from design_asset import decode_png

        preview = self.root / "native-panel.png"
        binary = design_native_bridge.ensure_canvas_glass_binary()
        done = subprocess.run(
            [str(binary), "--self-test"], capture_output=True, text=True,
            env={
                **os.environ,
                "AGENT_DO_GLASS_SPRITES_DIR": str(TOOL / "assets/sprites"),
                "AGENT_DO_APP_GLASS_PREVIEW_PNG": str(preview),
            },
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        layout = json.loads(done.stdout)["composer_layout"]
        self.assertGreaterEqual(layout["field"]["height"], 22)
        self.assertGreaterEqual(layout["field"]["width"], 200)
        self.assertGreaterEqual(layout["platter"]["height"], 38)
        self.assertGreaterEqual(layout["send"]["width"], 18)
        self.assertGreaterEqual(layout["send"]["height"], 18)
        snapshot = decode_png(preview.read_bytes())
        self.assertEqual((snapshot.width, snapshot.height), (640, 1200))
        self.assertEqual(snapshot.opaque_pixels, 640 * 1200)
        self.assertGreater(len(set(snapshot.rgba_bytes)), 32)
        collapsed, expanded = [
            decode_png(Path(str(preview) + suffix).read_bytes())
            for suffix in (".mechanics-collapsed.png", ".mechanics-expanded.png")
        ]
        for rendered in (collapsed, expanded):
            self.assertEqual((rendered.width, rendered.height), (640, 1200))
            self.assertEqual(rendered.opaque_pixels, 640 * 1200)
        self.assertNotEqual(collapsed.rgba_bytes, expanded.rgba_bytes,
                            "expanding mechanics changes the production @2x render")

    def test_prompts_reuse_the_warm_streams_and_closing_the_hud_ends_them(self):
        self.write("App.tsx", "export const App = () => <h1>Before</h1>;")
        warmed, prompted, pools = set(), [], set()

        def run(pool, model, effort, messages, schema, images=None, *, context_dirs=(), _warmup=False, briefing="", on_progress=None):
            pools.add(pool)
            key = (model, effort, tuple(context_dirs))
            if _warmup:
                warmed.add(key)
                return {"ready": True}
            prompted.append(key)
            return self.plans.pop(0)

        def after_warming(count, event):
            def ready():
                deadline = time.monotonic() + 5
                while len(warmed) < count and time.monotonic() < deadline:
                    time.sleep(0.01)
                return event
            return ready

        self.plans = [
            {"answer": "It is a heading.", "citations": [], "contradictions": [], "suggested_edit": None},
            {"summary": "Changed", "edits": [{"file": "App.tsx", "search": "Before", "replace": "After"}]},
        ]
        self.events = [
            after_warming(2, {"kind": "interact", "prompt": "What is this heading?"}),
            {"kind": "interact", "prompt": "Change the heading to After"},
            {"kind": "model_controls", "model": "carbon", "harness": "auto", "effort": None},
            after_warming(4, {"kind": "closed"}),
        ]
        with (
            patch.dict(os.environ, {"AGENT_DO_GLASS_NO_PREWARM": "", "AGENT_DO_GLASS_TEST_MODEL": ""}),
            patch.object(glass_core, "select_harness", side_effect=lambda _h, m: glass_harness.MODELS[m].harness),
            patch.object(glass_harness.WarmHarnessPool, "run", run),
        ):
            self.assertEqual(glass.main(["open", "--ios"]), 0)
        ask, edit = ("neon", "low", ()), ("neon", "high", (self.root,))
        self.assertEqual(prompted, [ask, edit], self.statuses())
        self.assertEqual(warmed, {ask, ("neon", "low", (self.root,)), ("carbon", "low", ()), ("carbon", "low", (self.root,))})
        self.assertEqual(len(pools), 1, "one pool serves the whole session")
        self.assertTrue(pools.pop()._closed)
        self.assertIn("After", (self.root / "App.tsx").read_text())

    def native_lifecycle_args(self, **overrides):
        args = glass.build_parser().parse_args(["open", "--ios", "--session", "alpha"])
        args.fresh, args.reset = False, False
        for key, value in overrides.items():
            setattr(args, key, value)
        return args

    def seed_native_lifecycle(self, name="alpha", app=None):
        target = glass_core.classify_target(ios=not app, app=app, session=name)
        store = glass_core.MarginaliaStore(target.sidecar_path)
        thread = store.create_thread(glass_core.GlassAnchor("a", "native_ax", "Screen", {"selector": "screen"}, {}), "Why?", "Layout", citations=[])
        return target, store, glass_core.TransactionJournal(target.sidecar_path), thread

    def test_native_session_resume_fresh_reset_isolate_ios_and_app(self):
        with patch.dict(os.environ, {"AGENT_DO_CANVAS_HISTORY": ""}):
            for app in (None, "Notes"):
                with self.subTest(app=app):
                    path = self.write("Views/Lifecycle.swift", "Before")
                    target, store, journal, _ = self.seed_native_lifecycle(app=app)
                    other, other_store, _, _ = self.seed_native_lifecycle("beta", app=app)
                    journal.apply("Change", "Screen", [glass_core.TextPatchUnit(str(path), "Before", "After")])
                    args = self.native_lifecycle_args(ios=not app, app=app)
                    for fresh, reset in ((False, False), (True, False), (False, True)):
                        args.fresh, args.reset = fresh, reset
                        self.events = [{"kind": "closed"}]
                        self.assertEqual(canvas.run_native_canvas(args), 0)
                        self.assertEqual(path.read_text(), "Before" if reset else "After")
                        self.assertEqual(len(store.list_threads()), 1 if not fresh and not reset else 0)
                        self.assertEqual(len(journal.list_transactions()), 0 if reset else 1)
                    self.assertNotEqual(target.sidecar_path, other.sidecar_path)
                    self.assertEqual(len(other_store.list_threads()), 1)
                    self.assertFalse(self.requests)

    def test_native_lifecycle_wire_controls_work_without_resolvable_sources(self):
        with patch.dict(os.environ, {"AGENT_DO_CANVAS_HISTORY": ""}):
            path = self.write("Views/Lifecycle.swift", "Before")
            _, store, journal, thread = self.seed_native_lifecycle()
            journal.apply("Change", "Screen", [glass_core.TextPatchUnit(str(path), "Before", "After")])
            self.hierarchy = {"elements": [], "content_bounds": {}}
            self.events = [{"kind": "delete_thread", "threadId": thread["thread_id"]}, {"kind": "new_chat"},
                           {"kind": "save_checkpoint", "label": "Good"}, {"kind": "revert_to", "target_id": "original"}, {"kind": "closed"}]
            self.assertEqual(canvas.run_native_canvas(self.native_lifecycle_args()), 0)
            self.assertEqual(path.read_text(), "Before")
            self.assertEqual(store.list_threads(), [])
            self.assertEqual([t["status"] for t in journal.list_transactions()], ["undone"])
            self.assertEqual(self.blade()["checkpoints"][0]["label"], "Good")
            self.assertFalse(any(c.get("state") == "error" for c in self.commands))
            self.assertFalse(self.requests)

    def test_native_reset_passive_and_cdp_refuse_before_discovery(self):
        for override, message in (({"reset": True, "passive": True}, "--reset.*--passive"), ({"cdp": 9222}, "--cdp")):
            with patch.object(canvas, "discover_native_target") as discover, self.assertRaisesRegex(canvas.DesignError, message):
                canvas.run_native_canvas(self.native_lifecycle_args(**override))
            discover.assert_not_called()

    def test_native_reset_conflict_stops_before_hud_launch(self):
        with patch.dict(os.environ, {"AGENT_DO_CANVAS_HISTORY": ""}):
            path = self.write("Views/Lifecycle.swift", "Before")
            _, store, journal, _ = self.seed_native_lifecycle()
            journal.apply("Change", "Screen", [glass_core.TextPatchUnit(str(path), "Before", "After")])
            path.write_text("Human change")
            sidecar = store.path.read_bytes()
            with patch.object(canvas, "GlassHudProcess") as hud, self.assertRaises(glass_core.GlassError):
                canvas.run_native_canvas(self.native_lifecycle_args(reset=True))
            hud.assert_not_called()
            self.assertEqual(path.read_text(), "Human change")
            self.assertEqual(store.path.read_bytes(), sidecar)

    def test_native_passive_clears_threads_without_reverting(self):
        with patch.dict(os.environ, {"AGENT_DO_CANVAS_HISTORY": ""}):
            path = self.write("Views/Lifecycle.swift", "Before")
            _, store, journal, _ = self.seed_native_lifecycle()
            journal.apply("Change", "Screen", [glass_core.TextPatchUnit(str(path), "Before", "After")])
            self.events = [{"kind": "revert_to", "target_id": "original"}, {"kind": "new_chat"}, {"kind": "closed"}]
            self.assertEqual(canvas.run_native_canvas(self.native_lifecycle_args(passive=True)), 0)
            self.assertEqual(path.read_text(), "After")
            self.assertEqual(len(journal.list_transactions()), 1)
            self.assertEqual(store.list_threads(), [])
            self.assertFalse(self.requests)

    def test_source_resolution_preserves_lines_and_root_entrypoints(self):
        path = self.write("App.tsx", "export const App = () => <Text>Before</Text>;\n")
        self.write("screens/Unused.tsx", "export const Unused = () => null;\n")
        self.hierarchy["elements"][0].update(
            source_file="App.tsx", source_line=1, component_name="App"
        )
        packet = canvas._native_packet(
            {"kind": "annotation", "element": {"id": "screen"}, "note": "Change"},
            self.hierarchy,
            self.root,
        )
        self.assertEqual(packet["sourceFile"], "App.tsx:1")
        self.assertEqual(packet["elements"][0]["reactComponents"], "App")
        self.assertIn(path, list(canvas._iter_source_files(self.root)))

    def test_native_history_survives_reattach_and_undo(self):
        path = self.write("Views/Screen.swift", "import SwiftUI\n// Before\n")
        self.hierarchy["elements"][0]["source_file"] = str(path)
        self.plans = [
            {"edits": [{"search": "Before", "replace": "After"}], "summary": "Copy"}
        ]
        self.events = [
            {"kind": "interact", "capture_mode": "click", "element": {"id": "screen"}, "prompt": "Change this"},
            {"kind": "closed"},
        ]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("After", path.read_text())
        self.events = [self.undo(), {"kind": "closed"}]
        self.commands = []
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("Before", path.read_text())
        self.assertEqual(len(self.requests), 1)

    def test_token_only_workspace_never_becomes_a_screen_edit(self):
        self.events = [{"kind": "interact", "prompt": "Change it"}, {"kind": "closed"}]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertFalse(self.requests)
        self.assertTrue(any(c.get("state") == "error" for c in self.commands))
        self.assertFalse(any(c.get("state") == "saved" for c in self.commands))

    def test_ambiguous_bridge_candidates_remain_available_to_vision(self):
        a = self.write("Views/A.swift", "import SwiftUI\n// A\n")
        b = self.write("Views/B.swift", "import SwiftUI\n// B\n")
        self.hierarchy["elements"][0].update(
            source_resolution="ambiguous",
            source_candidates=[
                {"source_file": "Views/A.swift"},
                {"source_file": "Views/B.swift"},
            ],
        )
        packet = canvas._native_packet(
            {"kind": "annotation", "element": {"id": "screen"}, "note": "Change"},
            self.hierarchy,
            self.root,
        )
        self.assertEqual(
            {e["sourceFile"] for e in packet["sourceFiles"]}, {str(a), str(b)}
        )
        self.assertNotIn("sourceFile", packet)

    def test_failed_multifile_edit_is_atomic_and_watch_continues(self):
        a = self.write("Views/A.swift", "import SwiftUI\n// Before\n")
        b = self.write("Views/B.swift", "import SwiftUI\n// Untouched\n")
        self.plans = [
            {
                "edits": [
                    {"file": "Views/A.swift", "search": "Before", "replace": "After"},
                    {"file": "Views/B.swift", "search": "Missing", "replace": "After"},
                ],
                "summary": "Bad",
                "create_files": [],
            }
        ] * 2
        self.events = [{"kind": "interact", "prompt": "Change both"}, {"kind": "closed"}]
        self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("Before", a.read_text())
        self.assertIn("Untouched", b.read_text())
        self.assertTrue(any(c.get("state") == "error" for c in self.commands))
        self.assertFalse(any(c.get("state") == "saved" for c in self.commands))

    def test_passive_never_captures_calls_models_or_edits(self):
        path = self.write("Views/Screen.swift", "import SwiftUI\n// Before\n")
        self.events = [
            {"kind": "annotation", "note": "Change"},
            {"kind": "page_prompt", "prompt": "Change"},
            {"kind": "undo_entry", "tx_id": "unknown"},
            {"kind": "apply_thread", "threadId": "unknown"},
            {"kind": "revert_to", "target_id": "original"},
            {"kind": "closed"},
        ]
        with patch.object(canvas, "capture_target_screenshot") as capture:
            self.assertEqual(glass.main(["open", "--ios", "--passive"]), 0)
            capture.assert_not_called()
        self.assertFalse(self.requests)
        self.assertIn("Before", path.read_text())

    def test_capture_failure_keeps_source_and_reports_error(self):
        path = self.write("Views/Screen.swift", "import SwiftUI\n// Before\n")
        self.hierarchy["elements"][0]["source_file"] = str(path)
        self.events = [
            {"kind": "interact", "capture_mode": "click", "element": {"id": "screen"}, "prompt": "Change this"},
            {"kind": "closed"},
        ]
        with patch.object(
            canvas, "capture_target_screenshot", side_effect=NativeBridgeError("denied")
        ):
            self.assertEqual(glass.main(["open", "--ios"]), 0)
        self.assertIn("Before", path.read_text())
        self.assertFalse(self.requests)
        self.assertTrue(any(c.get("state") == "error" for c in self.commands))

    def test_fast_mixed_native_web_and_generated_files(self):
        rn = self.write(
            "Screens/Small.tsx",
            'import { Pressable } from "react-native";\nexport const Small = () => <Pressable style={{width: 20, height: 20}} />;\n',
        )
        swift = self.write(
            "Views/Small.swift",
            'import SwiftUI\nText("Tap").frame(width: 20, height: 20).onTapGesture {}\n',
        )
        web = self.write(
            "src/page.tsx",
            'export const Page = () => <div className="transition-all">Hi</div>;\n',
        )
        self.assertEqual(
            design.main(["audit", "--fast", str(rn), str(swift), str(web), "--json"]), 1
        )
        report = json.loads(self.output.getvalue())
        native_files = {
            d["file"]
            for d in report["defects"]
            if d["rule_id"] == "tiny-native-hit-target"
        }
        self.assertEqual(native_files, {str(rn), str(swift)})
        self.assertTrue(any(d["file"] == str(web) for d in report["defects"]))
        generated = self.root / ".design/DesignTokens.swift"
        generated.write_text("let color = Color(red: 1, green: 0, blue: 0)\n")
        self.assertTrue(audit.fast_audit_files([generated])["clean"])

    def test_native_audit_sweeps_restores_and_writes_real_receipt(self):
        self.plans = [{"findings": []}, {"findings": []}]
        with patch.object(
            audit.subprocess, "run", return_value=SimpleNamespace(stdout="Dark\n")
        ) as run:
            self.assertEqual(
                design.main(
                    ["audit", "--ios", "--appearances", "light,dark", "--json"]
                ),
                0,
            )
        self.assertEqual(
            [c.args[0][-1] for c in run.call_args_list],
            ["appearance", "light", "dark", "dark"],
        )
        report = json.loads(self.output.getvalue())
        receipt = json.loads(Path(report["receipt_path"]).read_text())
        self.assertTrue(receipt["clean"])
        self.assertEqual(receipt["rules_checked"], 10)
        self.assertEqual(receipt["viewports"], ["light", "dark"])
        for request in self.requests:
            self.assertEqual(request["role"], "vision")
            self.assertEqual(request["model_override"], "google/gemini-4-neon")
            self.assertEqual(request["images"], [self.png])
            self.assertNotIn("element_index", request["messages"][0]["content"])

    def test_native_audit_failure_restores_and_invalidates_receipt(self):
        for failure in (
            RuntimeError("provider failed"),
            ValueError("invalid response"),
        ):
            with self.subTest(failure=failure), patch.object(
                ai_router, "llm_call", side_effect=failure
            ), patch.object(
                audit.subprocess, "run", return_value=SimpleNamespace(stdout="dark\n")
            ) as run:
                self.assertNotEqual(
                    design.main(
                        ["audit", "--ios", "--appearances", "light,dark", "--json"]
                    ),
                    0,
                )
                self.assertEqual(run.call_args_list[-1].args[0][-1], "dark")
                receipts = list((self.root / "home/design/receipts").glob("*.json"))
                self.assertEqual(len(receipts), 1)
                self.assertFalse(json.loads(receipts[0].read_text())["clean"])

    def test_native_vision_findings_and_physics_both_block_clean(self):
        self.hierarchy["elements"][0].update(
            role="AXButton",
            frame={"x": 20, "y": 120, "width": 20, "height": 20},
            source_file="Screens/Screen.tsx",
        )
        self.plans = [
            {
                "findings": [
                    {
                        "defect_class": "visual-hierarchy",
                        "severity": "P1",
                        "visual_diagnosis": "Tiny action",
                        "fix_hint": "Enlarge it",
                        "box_2d": [150, 50, 175, 100],
                    }
                ]
            }
        ]
        self.assertEqual(design.main(["audit", "--ios", "--json"]), 1)
        report = json.loads(self.output.getvalue())
        self.assertGreaterEqual(report["error_count"], 2)
        vision = next(f for f in report["findings"] if f["rule"] == "visual-hierarchy")
        self.assertEqual(vision["source_file"], "Screens/Screen.tsx")
        self.assertFalse(json.loads(Path(report["receipt_path"]).read_text())["clean"])

    def test_empty_hierarchy_and_malformed_vision_fail_closed(self):
        for hierarchy, plan in (
            ({**self.hierarchy, "elements": []}, {"findings": []}),
            (self.hierarchy, {"findings": [{}]}),
            ({**self.hierarchy, "truncated": True}, {"findings": []}),
        ):
            with self.subTest(plan=plan), patch.object(
                audit, "inspect_native_hierarchy", return_value=hierarchy
            ):
                self.plans = [plan]
                self.assertNotEqual(design.main(["audit", "--ios", "--json"]), 0)
                receipt = next((self.root / "home/design/receipts").glob("*.json"))
                self.assertFalse(json.loads(receipt.read_text())["clean"])


if __name__ == "__main__":
    unittest.main()

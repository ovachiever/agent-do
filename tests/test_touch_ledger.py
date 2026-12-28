"""The touch ledger and the Stop gate's use of it across Claude, Codex, Cursor, and Antigravity.

The contract under test: a Stop-time UI gate may fire only when THIS
agent's edit tools touched a design-classified file this turn — never because
the worktree drifted (another lane, a dropped-in document, untracked files).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import pytest
except ModuleNotFoundError:  # pragma: no cover - stdlib unittest fallback
    pytest = None  # type: ignore[assignment]

REPO = Path(__file__).resolve().parents[1]
LIB = REPO / "lib"
HOOK = REPO / "hooks" / "claude" / "agent-do-touch-ledger.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if pytest is not None:

    @pytest.fixture
    def ledger(tmp_path, monkeypatch):
        monkeypatch.setenv("AGENT_DO_HOME", str(tmp_path / "home"))
        for env in (
            "CLAUDE_SESSION_ID",
            "CODEX_THREAD_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_ROOT_CONVERSATION_ID",
            "CURSOR_SESSION_ID",
            "CURSOR_TRACE_ID",
            "AGENT_DO_COORD_SESSION",
        ):
            monkeypatch.delenv(env, raising=False)
        sys.modules.pop("touch_ledger", None)
        return _load("touch_ledger", LIB / "touch_ledger.py")


def test_claude_edit_payload_is_recorded(ledger, tmp_path):
    payload = {
        "session_id": "sess-A",
        "cwd": str(tmp_path),
        "tool_name": "Edit",
        "tool_input": {
            "file_path": str(tmp_path / "src/app/page.tsx"),
            "old_string": "a",
            "new_string": "b",
        },
    }
    recorded = ledger.record(payload)
    assert recorded == [str((tmp_path / "src/app/page.tsx").resolve())]
    entries = ledger.read_and_consume("sess-A")
    assert [e["path"] for e in entries] == recorded
    assert entries[0]["tool"] == "Edit"
    # Consumed: the next Stop sees nothing.
    assert ledger.read_and_consume("sess-A") == []


def test_codex_apply_patch_paths_are_parsed(ledger, tmp_path):
    patch = (
        "*** Begin Patch\n*** Update File: components/Hero.tsx\n@@\n-a\n+b\n"
        "*** Add File: styles/tokens.css\n+:root{}\n*** End Patch\n"
    )
    payload = {
        "session_id": "sess-B",
        "cwd": str(tmp_path),
        "tool_name": "apply_patch",
        "tool_input": {"patch": patch},
    }
    recorded = ledger.record(payload)
    assert recorded == [
        str((tmp_path / "components/Hero.tsx").resolve()),
        str((tmp_path / "styles/tokens.css").resolve()),
    ]


def test_shell_redirect_targets_are_recorded_but_devnull_is_not(ledger, tmp_path):
    payload = {
        "session_id": "sess-C",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {
            "command": "cat > index.html <<'EOF'\n<p>x</p>\nEOF\nls > /dev/null 2>&1"
        },
    }
    recorded = ledger.record(payload)
    assert recorded == [str((tmp_path / "index.html").resolve())]


def test_non_edit_tools_record_nothing(ledger, tmp_path):
    for tool in ("Read", "Glob", "Grep", "WebFetch"):
        payload = {
            "session_id": "sess-D",
            "cwd": str(tmp_path),
            "tool_name": tool,
            "tool_input": {"file_path": str(tmp_path / "src/app/page.tsx")},
        }
        assert ledger.record(payload) == []
    assert not ledger.ledger_path("sess-D").exists()


def test_session_key_degrades_identically_without_ids(ledger, tmp_path):
    writer = ledger.session_key({"cwd": str(tmp_path)})
    reader = ledger.session_key({"cwd": str(tmp_path)})
    assert writer == reader
    assert writer[1] == "cwd"
    assert ledger.session_key({"session_id": "abc/def"}) == ("abc-def", "session")


def test_hook_script_writes_ledger_end_to_end(ledger, tmp_path):
    env = dict(os.environ, AGENT_DO_HOME=str(tmp_path / "home"))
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
    payload = {
        "session_id": "sess-E",
        "cwd": str(tmp_path),
        "tool_name": "Write",
        "tool_input": {"file_path": "docs/guide.html", "content": "<p>"},
    }
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert proc.returncode == 0 and proc.stdout == ""
    entries = ledger.read_and_consume("sess-E")
    assert [e["path"] for e in entries] == [
        str((tmp_path / "docs/guide.html").resolve())
    ]


def test_peek_is_non_destructive_until_consumed(ledger, tmp_path):
    payload = {
        "session_id": "sess-peek",
        "cwd": str(tmp_path),
        "tool_name": "Write",
        "tool_input": {"file_path": "src/Card.tsx", "content": "<div/>"},
    }
    expected = [str((tmp_path / "src/Card.tsx").resolve())]
    assert ledger.record(payload) == expected

    first_peek = ledger.peek("sess-peek")
    second_peek = ledger.peek("sess-peek")
    assert [e["path"] for e in first_peek] == expected
    assert first_peek == second_peek

    consumed = ledger.read_and_consume("sess-peek")
    assert [e["path"] for e in consumed] == expected
    assert ledger.peek("sess-peek") == []


def test_antigravity_and_cursor_session_keys(ledger, tmp_path, monkeypatch):
    assert ledger.session_key({"conversationId": "agy-conv-99"}) == (
        "agy-conv-99",
        "session",
    )
    assert ledger.session_key({"conversation_id": "cursor-conv-42"}) == (
        "cursor-conv-42",
        "session",
    )

    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "agy-env-1")
    assert ledger.session_key({"cwd": str(tmp_path)}) == ("agy-env-1", "session")
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID")

    monkeypatch.setenv("ANTIGRAVITY_ROOT_CONVERSATION_ID", "agy-root-2")
    assert ledger.session_key({"cwd": str(tmp_path)}) == ("agy-root-2", "session")
    monkeypatch.delenv("ANTIGRAVITY_ROOT_CONVERSATION_ID")

    monkeypatch.setenv("CURSOR_SESSION_ID", "cursor-sess-3")
    assert ledger.session_key({"cwd": str(tmp_path)}) == ("cursor-sess-3", "session")
    monkeypatch.delenv("CURSOR_SESSION_ID")

    # Cursor workspace_roots fallback matches direct cwd degradation
    assert ledger.session_key(
        {"workspace_roots": [str(tmp_path)]}
    ) == ledger.session_key({"cwd": str(tmp_path)})


def test_cursor_after_file_edit_payload_records_top_level_path(ledger, tmp_path):
    payload = {
        "hook_event_name": "afterFileEdit",
        "conversation_id": "cursor-after-edit",
        "workspace_roots": [str(tmp_path)],
        "file_path": "src/components/Banner.tsx",
    }
    recorded = ledger.record(payload, runtime="cursor")
    assert recorded == [str((tmp_path / "src/components/Banner.tsx").resolve())]
    entries = ledger.peek("cursor-after-edit")
    assert len(entries) == 1
    assert entries[0]["runtime"] == "cursor"
    assert entries[0]["tool"] == "afterFileEdit"


def test_hook_registered_supports_all_four_runtimes(ledger, tmp_path, monkeypatch):
    agy_hooks = tmp_path / "gemini-hooks.json"
    cursor_hooks = tmp_path / "cursor-hooks.json"
    codex_hooks = tmp_path / "codex-hooks.json"
    claude_settings = tmp_path / "claude-settings.json"

    monkeypatch.setenv("AGENT_DO_ANTIGRAVITY_HOOKS_JSON", str(agy_hooks))
    monkeypatch.setenv("CURSOR_HOOKS_JSON", str(cursor_hooks))
    monkeypatch.setenv("CODEX_HOOKS_JSON", str(codex_hooks))
    monkeypatch.setenv("CLAUDE_SETTINGS_PATH", str(claude_settings))

    for rt in ("antigravity", "cursor", "codex", "claude"):
        assert ledger.hook_registered(rt) is False

    agy_hooks.write_text(
        '{"agent-do":{"PostToolUse":[{"command":"agent-do-antigravity-hook.py PostToolUse"}]}}'
    )
    cursor_hooks.write_text(
        '{"hooks":{"afterFileEdit":[{"command":"python3 ./hooks/agent-do-touch-ledger.py"}]}}'
    )
    codex_hooks.write_text(
        '{"hooks":{"PostToolUse":[{"hooks":[{"command":"python3 ~/.codex/hooks/agent-do-touch-ledger.py"}]}]}}'
    )
    claude_settings.write_text(
        '{"hooks":{"PostToolUse":[{"hooks":[{"command":"~/.claude/hooks/agent-do-touch-ledger.py"}]}]}}'
    )

    for rt in ("antigravity", "cursor", "codex", "claude"):
        assert ledger.hook_registered(rt) is True


def test_concurrent_flock_writers_and_consumers_lose_zero_entries(ledger, tmp_path):
    """Parallel subprocess workers sharing a cwd-<sha1> fallback key never corrupt JSONL or drop lines across consume."""
    home_dir = tmp_path / "home"
    shared_cwd = tmp_path / "shared-worktree"
    shared_cwd.mkdir(parents=True, exist_ok=True)
    key, scope = ledger.session_key({"cwd": str(shared_cwd)})
    assert scope == "cwd"

    worker_script = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(LIB)!r})\n"
        "import touch_ledger\n"
        "wid = int(sys.argv[1])\n"
        "count = int(sys.argv[2])\n"
        "cwd = sys.argv[3]\n"
        "for i in range(count):\n"
        "    touch_ledger.record({'cwd': cwd, 'tool_name': 'Edit', 'tool_input': {'file_path': f'src/w{wid}_{i}.tsx'}})\n"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "CLAUDE_SESSION_ID",
            "CODEX_THREAD_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_ROOT_CONVERSATION_ID",
            "CURSOR_SESSION_ID",
            "CURSOR_TRACE_ID",
            "AGENT_DO_COORD_SESSION",
        }
    }
    env["AGENT_DO_HOME"] = str(home_dir)

    num_workers = 6
    writes_per_worker = 25
    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                worker_script,
                str(w),
                str(writes_per_worker),
                str(shared_cwd),
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for w in range(num_workers)
    ]

    harvested: list[dict] = []
    while any(p.poll() is None for p in procs):
        _ = ledger.peek(key)
        harvested.extend(ledger.read_and_consume(key))

    for p in procs:
        _out, err = p.communicate(timeout=20)
        assert p.returncode == 0, err

    harvested.extend(ledger.read_and_consume(key))
    assert ledger.peek(key) == []
    assert ledger.lock_path(key).exists()

    expected_paths = {
        str((shared_cwd / f"src/w{w}_{i}.tsx").resolve())
        for w in range(num_workers)
        for i in range(writes_per_worker)
    }
    actual_paths = [entry["path"] for entry in harvested]
    assert len(actual_paths) == num_workers * writes_per_worker
    assert set(actual_paths) == expected_paths


class _MonkeyPatch:
    def __init__(self) -> None:
        self._saved: dict[str, str | None] = {}

    def setenv(self, key: str, value: str) -> None:
        if key not in self._saved:
            self._saved[key] = os.environ.get(key)
        os.environ[key] = value

    def delenv(self, key: str, raising: bool = False) -> None:
        if key not in self._saved:
            self._saved[key] = os.environ.get(key)
        if key in os.environ:
            del os.environ[key]
        elif raising:
            raise KeyError(key)

    def undo(self) -> None:
        for key, val in self._saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val


class TouchLedgerUnittestBridge(unittest.TestCase):
    """Allows `python3 tests/test_touch_ledger.py` and `python3 -m unittest` to run without pytest."""

    def _run_case(self, fn, needs_monkeypatch: bool = False) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mp = _MonkeyPatch()
            try:
                mp.setenv("AGENT_DO_HOME", str(tmp_path / "home"))
                for env in (
                    "CLAUDE_SESSION_ID",
                    "CODEX_THREAD_ID",
                    "ANTIGRAVITY_CONVERSATION_ID",
                    "ANTIGRAVITY_ROOT_CONVERSATION_ID",
                    "CURSOR_SESSION_ID",
                    "CURSOR_TRACE_ID",
                    "AGENT_DO_COORD_SESSION",
                ):
                    mp.delenv(env, raising=False)
                sys.modules.pop("touch_ledger", None)
                mod = _load("touch_ledger", LIB / "touch_ledger.py")
                if needs_monkeypatch:
                    fn(mod, tmp_path, mp)
                else:
                    fn(mod, tmp_path)
            finally:
                mp.undo()

    def test_01_claude_edit_payload(self) -> None:
        self._run_case(test_claude_edit_payload_is_recorded)

    def test_02_codex_apply_patch(self) -> None:
        self._run_case(test_codex_apply_patch_paths_are_parsed)

    def test_03_shell_redirect(self) -> None:
        self._run_case(test_shell_redirect_targets_are_recorded_but_devnull_is_not)

    def test_04_non_edit_tools(self) -> None:
        self._run_case(test_non_edit_tools_record_nothing)

    def test_05_session_key_degradation(self) -> None:
        self._run_case(test_session_key_degrades_identically_without_ids)

    def test_06_hook_script_end_to_end(self) -> None:
        self._run_case(test_hook_script_writes_ledger_end_to_end)

    def test_07_peek_non_destructive(self) -> None:
        self._run_case(test_peek_is_non_destructive_until_consumed)

    def test_08_antigravity_and_cursor_session_keys(self) -> None:
        self._run_case(test_antigravity_and_cursor_session_keys, True)

    def test_09_cursor_after_file_edit(self) -> None:
        self._run_case(test_cursor_after_file_edit_payload_records_top_level_path)

    def test_10_hook_registered_all_four_runtimes(self) -> None:
        self._run_case(test_hook_registered_supports_all_four_runtimes, True)

    def test_11_concurrent_flock_writers_and_consumers(self) -> None:
        self._run_case(test_concurrent_flock_writers_and_consumers_lose_zero_entries)


class NativeDesignHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.check = _load(
            "native_design_check", REPO / "hooks/claude/agent-do-design-check.py"
        )
        (self.root / ".git").mkdir()
        (self.root / "DESIGN.md").write_text("# Native design contract\n")

    def write(self, rel, text="import SwiftUI\nstruct Screen: View {}\n"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_swift_classification_requires_ui_import_and_local_contract(self):
        screen = self.write("Sources/Screen.swift")
        self.assertTrue(self.check.is_ui_file(screen, cwd=self.root))
        self.assertTrue(self.check.is_ui_file("Sources/Screen.swift", cwd=self.root))
        self.assertTrue(
            self.check.is_ui_file(
                self.write("Sources/Controller.swift", "import UIKit\n"), cwd=self.root
            )
        )
        for rel, content in (
            ("Package.swift", "import SwiftUI\n"),
            (".design/DesignTokens.swift", "import SwiftUI\n"),
            ("Tests/Screen.swift", "import SwiftUI\n"),
            ("Sources/ScreenTests.swift", "import SwiftUI\n"),
            ("fixtures/Screen.swift", "import SwiftUI\n"),
            ("Sources/Server.swift", "import Foundation\n"),
            ("Sources/Comments.swift", "/*\nimport SwiftUI\n*/\n"),
        ):
            with self.subTest(rel=rel):
                self.assertFalse(
                    self.check.is_ui_file(self.write(rel, content), cwd=self.root)
                )
        (self.root / "DESIGN.md").rename(self.root / "contract.saved")
        self.assertFalse(self.check.is_ui_file(screen, cwd=self.root))

    def test_missing_view_paths_and_nested_repo_boundary(self):
        self.assertTrue(
            self.check.is_ui_file(self.root / "Views/MissingView.swift", cwd=self.root)
        )
        self.assertFalse(
            self.check.is_ui_file(self.root / "Sources/Missing.swift", cwd=self.root)
        )
        nested = self.root / "nested"
        nested.mkdir()
        (nested / ".git").write_text("gitdir: elsewhere\n")
        path = self.write("nested/Screen.swift")
        self.assertFalse(self.check.is_ui_file(path, cwd=self.root))

    def test_real_posttooluse_and_stop_native_path(self):
        path = self.write(
            "Views/SmallView.swift",
            'import SwiftUI\nText("Tap").frame(width: 20, height: 20).onTapGesture {}\n',
        )
        env = dict(os.environ, AGENT_DO_HOME=str(self.root / "home"))
        payload = {
            "cwd": str(self.root),
            "session_id": "native-hook-test",
            "tool_name": "Edit",
            "tool_input": {"file_path": str(path)},
        }

        def run(script, data):
            result = subprocess.run(
                [sys.executable, str(REPO / "hooks/claude" / script)],
                input=json.dumps(data),
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            return json.loads(result.stdout) if result.stdout.strip() else None

        run("agent-do-touch-ledger.py", payload)
        advisory = run("agent-do-design-check.py", payload)
        self.assertIn("tiny-native-hit-target", json.dumps(advisory))
        blocked = run(
            "agent-do-design-stop-gate.py",
            {"cwd": str(self.root), "session_id": "native-hook-test"},
        )
        self.assertEqual(blocked["decision"], "block")
        self.assertIn("--ios", blocked["reason"])
        self.assertIn("--app", blocked["reason"])
        # Use the production receipt writer with the same session as both hooks.
        script = "import sys; sys.path.insert(0, sys.argv[1]); import design_audit; design_audit.write_audit_receipt(clean=True, target='Simulator', routes=['Simulator'], viewports=['current'], error_count=0, warning_count=0, rules_checked=10)"
        subprocess.run(
            [sys.executable, "-c", script, str(REPO / "tools/agent-design")],
            env={**env, "CLAUDE_SESSION_ID": "native-hook-test"},
            cwd=self.root,
            check=True,
        )
        self.assertIsNone(
            run(
                "agent-do-design-stop-gate.py",
                {"cwd": str(self.root), "session_id": "native-hook-test"},
            )
        )


class FirstEditWorkOrders(unittest.TestCase):
    def test_active_work_order_consumes_first_edit_once_and_metadata_does_not(self):
        from unittest.mock import patch
        hook = _load("first_edit_work_orders", HOOK)
        ledger = _load("first_edit_touch_ledger", LIB / "touch_ledger.py")
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"AGENT_DO_HOME": directory}):
            payload = {"session_id": "first-edit", "cwd": directory}
            hook._arm_turn(ledger, payload)
            for path in (".manna/issues.jsonl", ".handoff/README.md", ".handoff/.archive/old.md", ".handoff/config.py", "docs/guide.md"):
                self.assertFalse(hook._consume_first_code_edit(ledger, payload, [path]), path)
            self.assertTrue(hook._consume_first_code_edit(ledger, payload, [".handoff/mn-123456-example.md"]))
            self.assertFalse(hook._consume_first_code_edit(ledger, payload, ["source.py"]))
            hook._arm_turn(ledger, payload)
            self.assertTrue(hook._consume_first_code_edit(ledger, payload, ["source.py"]))


if __name__ == "__main__":
    unittest.main()

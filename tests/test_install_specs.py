#!/usr/bin/env python3
"""install.sh spec-array coherence.

The failure this pins down (found by Chris, 2026-08-31): a hook can be
REGISTERED in settings.json (CLAUDE_SETTINGS_SPECS) without its wrapper
ever being INSTALLED (CLAUDE_HOOK_SPECS). Nothing errors — Claude Code
silently skips the missing file — so the hook looks installed and never
runs. Registration and installation are two arrays edited by hand; this
test holds them coherent.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")


def array_lines(name: str) -> list[str]:
    match = re.search(rf"{name}=\(\n(.*?)\n\s*\)", INSTALL, re.DOTALL)
    if not match:
        raise AssertionError(f"install.sh no longer declares {name}")
    return re.findall(r'"([^"]+)"', match.group(1))


class InstallSpecCoherence(unittest.TestCase):
    def test_every_registered_claude_hook_has_an_installed_wrapper(self) -> None:
        registered = {line.split("|")[-2] for line in array_lines("CLAUDE_SETTINGS_SPECS")}
        installed = {line.split("|")[0] for line in array_lines("CLAUDE_HOOK_SPECS")}
        missing = sorted(registered - installed)
        self.assertEqual(
            missing, [],
            f"registered in settings.json but no wrapper is installed: {missing}",
        )

    def test_every_installed_wrapper_source_exists(self) -> None:
        for line in array_lines("CLAUDE_HOOK_SPECS"):
            _, rel, _, requirement = (line.split("|") + [""])[:4]
            if requirement != "optional":
                self.assertTrue((ROOT / rel).is_file(), f"wrapper source missing: {rel}")

    def test_uninstall_covers_every_installed_wrapper(self) -> None:
        installed = {line.split("|")[0] for line in array_lines("CLAUDE_HOOK_SPECS")}
        uninstall_match = re.search(
            r"# Remove Claude hooks[^\n]*\n\s*local hooks=\(\n(.*?)\n\s*\)", INSTALL, re.DOTALL
        )
        self.assertIsNotNone(uninstall_match, "Claude uninstall array not found in install.sh")
        removed = set(re.findall(r'"([^"]+)"', uninstall_match.group(1)))
        self.assertEqual(sorted(installed - removed), [],
                         "installed but never uninstalled")

    def test_python_dependencies_and_runtime_pin_share_one_interpreter(self) -> None:
        self.assertIn('"$PYTHON_BIN" -m pip install', INSTALL)
        self.assertIn('"$PYTHON_BIN" -c \'import yaml\'', INSTALL)
        self.assertIn("PYTHON_PIN_PATH=", INSTALL)
        self.assertIn('mv -f "$python_pin_pending" "$PYTHON_PIN_PATH"', INSTALL)

    def test_uninstall_removes_the_python_runtime_pin(self) -> None:
        uninstall = INSTALL[INSTALL.index("uninstall() {"):INSTALL.index("# 1. Symlink")]
        self.assertIn('rm "$PYTHON_PIN_PATH"', uninstall)

    def test_cursor_wrappers_exist_and_are_uninstalled(self) -> None:
        wrappers = array_lines("CURSOR_WRAPPER_SPECS")
        self.assertIn("agent-do-prose-lint.py|hooks/claude/agent-do-prose-lint.py", wrappers)
        self.assertIn("agent-do-prose-stop-gate.py|hooks/claude/agent-do-prose-stop-gate.py", wrappers)
        for line in wrappers:
            _, rel = line.split("|", 1)
            self.assertTrue((ROOT / rel).is_file(), f"Cursor wrapper source missing: {rel}")
        uninstall_match = re.search(
            r"# Remove Cursor adapters[^\n]*\n\s*local cursor_hooks=\(\n(.*?)\n\s*\)", INSTALL, re.DOTALL
        )
        self.assertIsNotNone(uninstall_match, "Cursor uninstall array not found in install.sh")
        removed = set(re.findall(r'"([^"]+)"', uninstall_match.group(1)))
        installed_names = {line.split("|", 1)[0] for line in wrappers}
        self.assertEqual(sorted(installed_names - removed), [], "Cursor wrapper installed but never uninstalled")


class CodexHooksMerge(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.target = self.home / ".codex/hooks.json"
        self.env = dict(os.environ, HOME=str(self.home),
                        CODEX_HOOKS_JSON=str(self.target),
                        CODEX_HOOKS_DIR=str(self.home / ".codex/hooks"),
                        CODEX_HOOKS_SRC=str(ROOT / "hooks/codex"))
        # Evaluate only these production functions, never run the installer.
        self.functions = "\n".join(re.search(
            rf"^{name}\(\) \{{\n.*?^\}}", INSTALL, re.M | re.S
        ).group(0) for name in ("codex_hooks_stream", "codex_hooks_merge", "settings_hooks_merge"))

    def merge(self, mode: str, expected: int = 0) -> str:
        result = subprocess.run(["bash", "-c", self.functions + '\ncodex_hooks_merge "$1"',
                                 "test", mode], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout

    def seed(self, value) -> None:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text(json.dumps(value))

    @staticmethod
    def entries(value):
        return {(event, group.get("matcher", ""), entry["command"], entry["timeout"])
                for event, groups in value["hooks"].items()
                for group in groups for entry in group["hooks"]}

    def test_print_matches_template_and_installed_sources(self) -> None:
        snippet = json.loads(self.merge("print"))
        template = json.loads((ROOT / "hooks/codex/hooks.json.example").read_text())
        self.assertEqual(self.entries(snippet), self.entries(template))
        installed = {line.split("|")[0] for line in array_lines("CODEX_HOOK_SPECS")}
        registered = {command.rsplit("/", 1)[-1] for _, _, command, _ in self.entries(snippet)}
        self.assertEqual(registered - installed, set())
        for line in array_lines("CODEX_HOOK_SPECS"):
            self.assertTrue((ROOT / line.split("|")[1]).is_file())
        self.assertFalse(self.target.exists())

    def test_apply_idempotence_backup_and_remove_preserve_personal_hooks(self) -> None:
        personal = {"theme": "mine", "hooks": {"Stop": [
            {"matcher": "", "hooks": [{"type": "command", "command": command} for command in (
                "~/.holy/agent-state-hook.sh", "~/.codex/hooks/auto-snapshot.sh",
                "~/.codex/hooks/screenshot-capture.sh", "python3 ~/.codex/hooks/annotate.py")]},
            {"matcher": "personal-empty", "hooks": []}],
            "PersonalEvent": [{"hooks": [{"command": "personal"}]}]}}
        self.seed(personal)
        before = self.target.read_bytes()
        self.assertIn("WROTE|", self.merge("apply"))
        backups = list(self.target.parent.glob("hooks.json.bak.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), before)
        applied = self.target.read_bytes()
        stamp = self.target.stat().st_mtime_ns
        self.assertIn("NOCHANGE|", self.merge("apply"))
        self.assertEqual(self.target.read_bytes(), applied)
        self.assertEqual(self.target.stat().st_mtime_ns, stamp)
        self.assertEqual(list(self.target.parent.glob("hooks.json.bak.*")), backups)
        self.assertFalse(list(self.target.parent.glob("*.tmp.*")))
        self.assertIn("WROTE|", self.merge("remove"))
        self.assertEqual(json.loads(self.target.read_text()), personal)
        self.assertIn("NOCHANGE|", self.merge("remove"))

    def test_deduplication_across_matcher_groups(self) -> None:
        command = "python3 ~/.codex/hooks/agent-do-coord-doorbell.py"
        self.seed({"hooks": {"Stop": [{"matcher": "personal-matcher", "hooks": [{"command": command}]}]}})
        self.merge("apply")
        groups = json.loads(self.target.read_text())["hooks"]["Stop"]
        self.assertEqual(sum(entry["command"] == command for g in groups for entry in g["hooks"]), 1)
        self.assertEqual(groups[0]["matcher"], "personal-matcher")

    def test_relocated_hooks(self) -> None:
        self.env["CODEX_HOOKS_DIR"] = str(self.home / "relocated")
        entries = self.entries(json.loads(self.merge("print")))
        for _, _, command, _ in entries:
            self.assertIn(self.env["CODEX_HOOKS_DIR"] + "/", command)
            self.assertEqual(command.startswith("python3 "), command.endswith(".py"))
        self.merge("apply")
        self.merge("remove")
        self.assertEqual(json.loads(self.target.read_text()), {"hooks": {}})

    def test_invalid_settings_refused_without_writes(self) -> None:
        for raw in ("{broken", "[]", "null", '{"hooks": []}', '{"hooks": {"Stop": false}}'):
            with self.subTest(raw=raw):
                self.target.parent.mkdir(parents=True, exist_ok=True)
                self.target.write_text(raw)
                self.merge("apply", expected=3)
                self.assertEqual(self.target.read_text(), raw)
                self.assertFalse(list(self.target.parent.glob("hooks.json.bak.*")))
        for raw in ("{broken", "[]", "null"):
            self.target.write_text(raw)
            self.merge("remove", expected=3)
            self.assertEqual(self.target.read_text(), raw)

    def test_shared_merger_preserves_claude_behavior(self) -> None:
        self.functions += "\n" + re.search(
            r"CLAUDE_SETTINGS_SPECS=\(\n.*?\n\)", INSTALL, re.S).group(0)
        for name in ("claude_settings_stream", "claude_settings_merge"):
            self.functions += "\n" + re.search(
                rf"^{name}\(\) \{{\n.*?^\}}", INSTALL, re.M | re.S).group(0)
        self.env.update(CLAUDE_SETTINGS_PATH=str(self.target),
                        CLAUDE_HOOKS_DIR=str(self.home / ".claude/hooks"))
        personal = {"theme": "mine", "hooks": {"Stop": [{"hooks": [{"command": "personal"}]}]}}
        self.seed(personal)
        for mode in ("print", "apply", "apply", "remove"):
            result = subprocess.run(["bash", "-c", self.functions + '\nclaude_settings_merge "$1"',
                                     "test", mode], env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            if mode == "print":
                registered = self.entries(json.loads(result.stdout))
                self.assertTrue(any(command == "~/.claude/hooks/agent-do-coord-doorbell.py"
                                    for _, _, command, _ in registered))
        self.assertEqual(json.loads(self.target.read_text()), personal)

    def test_installer_registers_and_uninstalls(self) -> None:
        step = INSTALL[INSTALL.index("# 9b."):INSTALL.index("# 9c.")]
        self.assertIn('if [ "$do_register" = "yes" ]', step)
        self.assertIn("codex_hooks_merge apply", step)
        self.assertIn("codex_hooks_merge print", step)
        uninstall = INSTALL[INSTALL.index("uninstall() {"):INSTALL.index("# 1. Symlink")]
        self.assertIn("codex_hooks_merge remove", uninstall)
        removed = set(re.findall(r'"([^"|]+)"', re.search(
            r"local codex_hooks=\(\n(.*?)\n\s*\)", uninstall, re.S).group(1)))
        self.assertEqual({line.split("|")[0] for line in array_lines("CODEX_HOOK_SPECS")} - removed, set())


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)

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
        rows = array_lines("CLAUDE_SETTINGS_SPECS")
        seen: set[tuple[str, str]] = set()
        duplicates: list[tuple[str, str]] = []
        for line in rows:
            key = (line.split("|", 1)[0], line.split("|")[-2])
            if key in seen:
                duplicates.append(key)
            seen.add(key)
        self.assertEqual(
            duplicates,
            [],
            f"CLAUDE_SETTINGS_SPECS splits one hook across multiple rows on an event: {duplicates}",
        )
        registered = {line.split("|")[-2] for line in rows}
        installed = {line.split("|")[0] for line in array_lines("CLAUDE_HOOK_SPECS")}
        missing = sorted(registered - installed)
        self.assertEqual(
            missing,
            [],
            f"registered in settings.json but no wrapper is installed: {missing}",
        )

    def test_every_installed_wrapper_source_exists(self) -> None:
        for line in array_lines("CLAUDE_HOOK_SPECS"):
            _, rel, _, requirement = (line.split("|") + [""])[:4]
            if requirement != "optional":
                self.assertTrue(
                    (ROOT / rel).is_file(), f"wrapper source missing: {rel}"
                )

    def test_uninstall_covers_every_installed_wrapper(self) -> None:
        installed = {line.split("|")[0] for line in array_lines("CLAUDE_HOOK_SPECS")}
        uninstall_match = re.search(
            r"# Remove Claude hooks[^\n]*\n\s*local hooks=\(\n(.*?)\n\s*\)",
            INSTALL,
            re.DOTALL,
        )
        self.assertIsNotNone(
            uninstall_match, "Claude uninstall array not found in install.sh"
        )
        removed = set(re.findall(r'"([^"]+)"', uninstall_match.group(1)))
        self.assertEqual(
            sorted(installed - removed), [], "installed but never uninstalled"
        )

    def test_python_dependencies_and_runtime_pin_share_one_interpreter(self) -> None:
        self.assertIn('"$PYTHON_BIN" -m pip install', INSTALL)
        self.assertIn("\"$PYTHON_BIN\" -c 'import yaml'", INSTALL)
        self.assertIn("PYTHON_PIN_PATH=", INSTALL)
        self.assertIn('mv -f "$python_pin_pending" "$PYTHON_PIN_PATH"', INSTALL)

    def test_uninstall_removes_the_python_runtime_pin(self) -> None:
        uninstall = INSTALL[
            INSTALL.index("uninstall() {") : INSTALL.index("# 1. Symlink")
        ]
        self.assertIn('rm "$PYTHON_PIN_PATH"', uninstall)

    def test_native_cursor_sources_and_uninstall_are_complete(self) -> None:
        installed = set(array_lines("CURSOR_HOOK_FILES"))
        self.assertEqual(len(installed), 6)
        self.assertNotIn("CURSOR_WRAPPER_SPECS", INSTALL)
        for name in installed:
            self.assertTrue((ROOT / "hooks/cursor" / name).is_file())
        uninstall = re.search(
            r"local cursor_hooks=\(\n(.*?)\n\s*\)", INSTALL, re.S
        ).group(1)
        removed = set(re.findall(r'"([^"]+)"', uninstall))
        self.assertFalse(installed - removed)


class CodexHooksMerge(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.target = self.home / ".codex/hooks.json"
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            CODEX_HOOKS_JSON=str(self.target),
            CODEX_HOOKS_DIR=str(self.home / ".codex/hooks"),
            CODEX_HOOKS_SRC=str(ROOT / "hooks/codex"),
        )
        # Evaluate only these production functions, never run the installer.
        self.functions = "\n".join(
            re.search(rf"^{name}\(\) \{{\n.*?^\}}", INSTALL, re.M | re.S).group(0)
            for name in (
                "codex_hooks_stream",
                "codex_hooks_merge",
                "settings_hooks_merge",
            )
        )

    def merge(self, mode: str, expected: int = 0) -> str:
        result = subprocess.run(
            ["bash", "-c", self.functions + '\ncodex_hooks_merge "$1"', "test", mode],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout

    def seed(self, value) -> None:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text(json.dumps(value))

    @staticmethod
    def entries(value):
        return {
            (event, group.get("matcher", ""), entry["command"], entry["timeout"])
            for event, groups in value["hooks"].items()
            for group in groups
            for entry in group["hooks"]
        }

    def test_print_matches_template_and_installed_sources(self) -> None:
        snippet = json.loads(self.merge("print"))
        template = json.loads((ROOT / "hooks/codex/hooks.json.example").read_text())
        self.assertEqual(self.entries(snippet), self.entries(template))
        installed = {line.split("|")[0] for line in array_lines("CODEX_HOOK_SPECS")}
        registered = {
            command.rsplit("/", 1)[-1] for _, _, command, _ in self.entries(snippet)
        }
        self.assertEqual(registered - installed, set())
        for line in array_lines("CODEX_HOOK_SPECS"):
            self.assertTrue((ROOT / line.split("|")[1]).is_file())
        self.assertFalse(self.target.exists())

    def test_apply_idempotence_backup_and_remove_preserve_personal_hooks(self) -> None:
        personal = {
            "theme": "mine",
            "hooks": {
                "Stop": [
                    {
                        "matcher": "",
                        "hooks": [
                            {"type": "command", "command": command}
                            for command in (
                                "~/.holy/agent-state-hook.sh",
                                "~/.codex/hooks/auto-snapshot.sh",
                                "~/.codex/hooks/screenshot-capture.sh",
                                "python3 ~/.codex/hooks/annotate.py",
                            )
                        ],
                    },
                    {"matcher": "personal-empty", "hooks": []},
                ],
                "PersonalEvent": [{"hooks": [{"command": "personal"}]}],
            },
        }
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
        self.seed(
            {
                "hooks": {
                    "Stop": [
                        {"matcher": "personal-matcher", "hooks": [{"command": command}]}
                    ]
                }
            }
        )
        self.merge("apply")
        groups = json.loads(self.target.read_text())["hooks"]["Stop"]
        self.assertEqual(
            sum(entry["command"] == command for g in groups for entry in g["hooks"]), 1
        )
        self.assertEqual(groups[0]["matcher"], "personal-matcher")

    def test_widened_matcher_migrates_stale_subset_and_cleans_emptied_group(
        self,
    ) -> None:
        codex_cmd = "python3 ~/.codex/hooks/agent-do-pretooluse-check.py"
        self.seed(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": codex_cmd,
                                    "timeout": 10,
                                    "statusMessage": "Checking agent-do tool preference",
                                }
                            ],
                        }
                    ]
                }
            }
        )
        out = self.merge("apply")
        self.assertIn(f"UPDATED|PreToolUse|{codex_cmd}", out)
        pre_groups = json.loads(self.target.read_text())["hooks"]["PreToolUse"]
        self.assertFalse(any(g.get("matcher") == "Bash" for g in pre_groups))
        widened = [
            g for g in pre_groups if g.get("matcher") == "Bash|Agent|Task|spawn_agent"
        ]
        self.assertEqual(len(widened), 1)
        self.assertEqual(widened[0]["hooks"][0]["command"], codex_cmd)
        self.assertEqual(
            widened[0]["hooks"][0]["statusMessage"],
            "Checking agent-do tool preference",
        )
        self.assertIn("NOCHANGE|", self.merge("apply"))

        claude_functions = (
            self.functions
            + "\n"
            + re.search(r"CLAUDE_SETTINGS_SPECS=\(\n.*?\n\)", INSTALL, re.S).group(0)
        )
        for name in ("claude_settings_stream", "claude_settings_merge"):
            claude_functions += "\n" + re.search(
                rf"^{name}\(\) \{{\n.*?^\}}", INSTALL, re.M | re.S
            ).group(0)
        claude_env = dict(
            self.env,
            CLAUDE_SETTINGS_PATH=str(self.target),
            CLAUDE_HOOKS_DIR=str(self.home / ".claude/hooks"),
        )
        self.seed(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "~/.claude/hooks/agent-do-pretooluse-check.py",
                                    "timeout": 10,
                                },
                                {
                                    "type": "command",
                                    "command": "~/.claude/hooks/agent-do-zpc-trigger.py",
                                    "timeout": 5,
                                },
                            ],
                        },
                        {
                            "matcher": "",
                            "hooks": [{"type": "command", "command": "personal-guard"}],
                        },
                    ]
                }
            }
        )
        res = subprocess.run(
            [
                "bash",
                "-c",
                claude_functions + '\nclaude_settings_merge "$1"',
                "test",
                "apply",
            ],
            env=claude_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(
            "UPDATED|PreToolUse|~/.claude/hooks/agent-do-pretooluse-check.py",
            res.stdout,
        )
        self.assertIn(
            "UPDATED|PreToolUse|~/.claude/hooks/agent-do-zpc-trigger.py", res.stdout
        )
        claude_groups = {
            g.get("matcher", ""): [h["command"] for h in g["hooks"]]
            for g in json.loads(self.target.read_text())["hooks"]["PreToolUse"]
        }
        self.assertNotIn("Bash", claude_groups)
        self.assertEqual(
            claude_groups["Bash|Agent|Task"],
            ["~/.claude/hooks/agent-do-pretooluse-check.py"],
        )
        self.assertEqual(
            claude_groups["Bash|Read|Edit|Write|MultiEdit"],
            ["~/.claude/hooks/agent-do-zpc-trigger.py"],
        )
        self.assertIn("personal-guard", claude_groups[""])
        res2 = subprocess.run(
            [
                "bash",
                "-c",
                claude_functions + '\nclaude_settings_merge "$1"',
                "test",
                "apply",
            ],
            env=claude_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertIn("NOCHANGE|", res2.stdout)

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
        for raw in (
            "{broken",
            "[]",
            "null",
            '{"hooks": []}',
            '{"hooks": {"Stop": false}}',
        ):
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
            r"CLAUDE_SETTINGS_SPECS=\(\n.*?\n\)", INSTALL, re.S
        ).group(0)
        for name in ("claude_settings_stream", "claude_settings_merge"):
            self.functions += "\n" + re.search(
                rf"^{name}\(\) \{{\n.*?^\}}", INSTALL, re.M | re.S
            ).group(0)
        self.env.update(
            CLAUDE_SETTINGS_PATH=str(self.target),
            CLAUDE_HOOKS_DIR=str(self.home / ".claude/hooks"),
        )
        personal = {
            "theme": "mine",
            "hooks": {"Stop": [{"hooks": [{"command": "personal"}]}]},
        }
        self.seed(personal)
        for mode in ("print", "apply", "apply", "remove"):
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    self.functions + '\nclaude_settings_merge "$1"',
                    "test",
                    mode,
                ],
                env=self.env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            if mode == "print":
                registered = self.entries(json.loads(result.stdout))
                self.assertTrue(
                    any(
                        command == "~/.claude/hooks/agent-do-coord-doorbell.py"
                        for _, _, command, _ in registered
                    )
                )
        self.assertEqual(json.loads(self.target.read_text()), personal)

    def test_installer_registers_and_uninstalls(self) -> None:
        step = INSTALL[INSTALL.index("# 9b.") : INSTALL.index("# 9c.")]
        self.assertIn('if [ "$do_register" = "yes" ]', step)
        self.assertIn("codex_hooks_merge apply", step)
        self.assertIn("codex_hooks_merge print", step)
        uninstall = INSTALL[
            INSTALL.index("uninstall() {") : INSTALL.index("# 1. Symlink")
        ]
        self.assertIn("codex_hooks_merge remove", uninstall)
        removed = set(
            re.findall(
                r'"([^"|]+)"',
                re.search(r"local codex_hooks=\(\n(.*?)\n\s*\)", uninstall, re.S).group(
                    1
                ),
            )
        )
        self.assertEqual(
            {line.split("|")[0] for line in array_lines("CODEX_HOOK_SPECS")} - removed,
            set(),
        )


class FirstRunParity(unittest.TestCase):
    """Execute installer-owned configuration steps in a disposable HOME.

    The normal-install harness runs the real setup and registration sections;
    dependency downloads/builds and the machine-wide health check are outside
    this suite. Preview and uninstall run the complete entry point unchanged.
    No hook or desktop application is launched.
    """

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="agent-do install ")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "home"
        self.home.mkdir()
        self.env = {
            "HOME": str(self.home),
            "ZDOTDIR": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "SHELL": "/bin/zsh",
            "REPO_DIR": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "en_US.UTF-8",
        }
        self.target = self.home / ".cursor/hooks.json"
        self.snippets = self.home / ".agent-do/snippets"
        self.prefix = INSTALL[
            INSTALL.index("SYMLINK_DIR=") : INSTALL.index("# ─── Uninstall")
        ]
        self.setup = INSTALL[
            INSTALL.index("# 1. Symlink") : INSTALL.index("# 5. Python dependencies")
        ]
        self.registration = INSTALL[INSTALL.index("# 9. Register the hooks") :]

    def run_install(self, *flags: str, expected: int = 0) -> str:
        args = [
            "--cursor",
            "--codex",
            "--no-antigravity",
            "--no-opencode",
            "--no-droid",
            "--no-amp",
            *flags,
        ]
        if "--uninstall" in flags or "--print-only" in flags:
            command = ["bash", str(ROOT / "install.sh"), *args]
        else:
            command = [
                "bash",
                "-c",
                "set -euo pipefail\n"
                + self.prefix
                + "\n"
                + self.setup
                + "\n"
                + self.registration,
                "install-configuration",
                *args,
            ]
        proc = subprocess.run(
            command,
            env=self.env,
            cwd=ROOT,
            text=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        return proc.stdout

    def seed(self, value) -> bytes:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text(json.dumps(value) + "\n")
        return self.target.read_bytes()

    def load(self):
        return json.loads(self.target.read_text())

    def test_full_install_detects_native_config_directories(self) -> None:
        xdg = self.home / "xdg"
        self.env["XDG_CONFIG_HOME"] = str(xdg)
        for directory in (self.home / ".cursor", self.home / ".factory", xdg / "amp"):
            directory.mkdir(parents=True)
        program = (
            "set -euo pipefail\n"
            + self.prefix
            + "\n"
            + self.setup
            + "\n"
            + self.registration
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                program,
                "install-configuration",
                "--register-hooks",
                "--no-antigravity",
                "--no-opencode",
            ],
            env=self.env,
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / ".factory/settings.json").is_file())
        self.assertTrue((xdg / "amp/plugins/agent-do.ts").is_file())
        self.assertTrue(self.target.is_file())

    def test_full_install_routes_to_native_installers(self) -> None:
        self.env["XDG_CONFIG_HOME"] = str(self.home / "xdg")
        self.run_install("--register-hooks", "--droid", "--amp")
        self.assertTrue((self.home / ".factory/settings.json").is_file())
        self.assertTrue((self.home / "xdg/amp/plugins/agent-do.ts").is_file())
        self.assertTrue((self.home / ".agent-do/hooks/droid/droid_compat.py").is_file())
        self.assertTrue((self.home / ".cursor/hooks/agent-do-stop-gate.py").is_file())

    def test_fresh_registration_snippets_and_wrapper_paths(self) -> None:
        output = self.run_install("--register-hooks")
        data = self.load()
        self.assertEqual(data["version"], 1)
        template = json.loads((ROOT / "hooks/cursor/hooks.json.example").read_text())
        self.assertEqual(set(data["hooks"]), set(template["hooks"]))
        import shlex

        for event, entries in data["hooks"].items():
            self.assertEqual(len(entries), len(template["hooks"][event]))
            for entry, stock in zip(entries, template["hooks"][event]):
                argv = shlex.split(entry["command"])
                self.assertEqual(argv[0], "python3")
                path = Path(argv[1])
                self.assertEqual(path.parent, self.home / ".cursor/hooks")
                self.assertTrue(path.is_file() and os.access(path, os.X_OK), path)
                self.assertEqual(entry["timeout"], stock["timeout"])
                self.assertEqual(entry.get("matcher"), stock.get("matcher"))
        self.assertEqual(
            json.loads((self.snippets / "cursor-hooks.json").read_text()), data
        )
        for name in ("claude-settings.json", "codex-hooks.json"):
            self.assertIn("hooks", json.loads((self.snippets / name).read_text()))
        self.assertIn("agent-do <tool>", (self.snippets / "CLAUDE.md").read_text())
        self.assertIn(
            "1b. Cursor hooks are registered in ~/.cursor/hooks.json (nothing to merge by hand)",
            output,
        )
        self.assertIn(
            "2. Optionally add ~/.agent-do/snippets/CLAUDE.md to your project's CLAUDE.md",
            output,
        )
        self.assertFalse(list(self.target.parent.glob("hooks.json.bak.*")))

    def test_upgrade_deduplication_idempotence_and_uninstall_preserve_users(
        self,
    ) -> None:
        events = (
            "sessionStart",
            "beforeSubmitPrompt",
            "beforeShellExecution",
            "beforeMCPExecution",
            "afterFileEdit",
            "stop",
            "customEvent",
        )
        personal = {
            "version": 1,
            "user-setting": {"keep": True},
            "hooks": {
                event: [
                    {"command": f"/personal/{event}", "timeout": 77, "custom": True}
                ]
                for event in events
            },
        }
        personal["hooks"]["emptyPersonalEvent"] = []
        self.seed(personal)
        dirty = json.loads(json.dumps(personal))
        # Old relative paths, interpreter paths, relocated absolute paths and
        # duplicate commands must converge to the canonical current template.
        dirty["hooks"]["beforeSubmitPrompt"] += [
            {"command": "python3 ./hooks/agent-do-prompt-router.py", "timeout": 99},
            {"command": "/usr/bin/python3 -u /old/hooks/agent-do-prompt-router.py"},
        ]
        dirty["hooks"]["beforeShellExecution"] += [
            {"command": "/old/hooks/agent-do-pretooluse-check.py"}
        ]
        original = self.seed(dirty)
        self.run_install("--register-hooks")
        backups = list(self.target.parent.glob("hooks.json.bak.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        applied = self.target.read_bytes()
        stamp = self.target.stat().st_mtime_ns
        self.run_install("--register-hooks")
        self.assertEqual(self.target.read_bytes(), applied)
        self.assertEqual(self.target.stat().st_mtime_ns, stamp)
        self.assertEqual(list(self.target.parent.glob("hooks.json.bak.*")), backups)
        for event in events:
            self.assertEqual(
                self.load()["hooks"][event][0], personal["hooks"][event][0]
            )
        self.run_install("--uninstall")
        self.assertEqual(self.load(), personal)
        self.assertFalse(list((self.home / ".cursor/hooks").glob("agent-do-*.py")))
        self.run_install("--uninstall")
        self.assertEqual(self.load(), personal)

    def test_declined_registration_and_custom_destinations_have_exact_references(
        self,
    ) -> None:
        self.target = self.home / "custom config/hooks.json"
        self.snippets = self.home / "agent state/snippets"
        self.env.update(
            CURSOR_HOOKS_JSON=str(self.target), AGENT_DO_HOME=str(self.snippets.parent)
        )
        original = self.seed(
            {"version": 1, "hooks": {"stop": [{"command": "personal"}]}}
        )
        output = self.run_install()
        self.assertEqual(self.target.read_bytes(), original)
        self.assertIn(
            "1b. Merge ~/agent state/snippets/cursor-hooks.json into ~/custom config/hooks.json (or re-run: ./install.sh --register-hooks)",
            output,
        )
        self.assertIn("1. Merge ~/agent state/snippets/claude-settings.json", output)
        self.assertIn("1c. Merge ~/agent state/snippets/codex-hooks.json", output)
        self.assertTrue((self.snippets / "CLAUDE.md").is_file())
        self.run_install("--register-hooks")
        self.assertEqual(self.load()["hooks"]["stop"][0]["command"], "personal")

    def test_preview_prints_cursor_without_configuration_writes_in_either_flag_order(
        self,
    ) -> None:
        for flags in (
            ("--register-hooks", "--print-only"),
            ("--print-only", "--register-hooks"),
        ):
            with self.subTest(flags=flags):
                output = self.run_install(*flags)
                self.assertIn('"version": 1', output)
                self.assertIn("agent-do-prompt-router.py", output)
                self.assertIn("Preview only", output)
                self.assertFalse(self.target.exists())
                self.assertFalse(self.snippets.exists())
                self.assertFalse((self.home / ".zprofile").exists())
                self.assertFalse((self.home / ".zshrc").exists())
                self.assertFalse((self.home / ".local/bin/agent-do").exists())
                # The shared Bash bootstrap may maintain its runtime/bin/bash
                # link, but no installer configuration is written.
                files = [p for p in self.home.rglob("*") if p.is_file()]
                self.assertTrue(
                    all(p == self.home / ".agent-do/runtime/bin/bash" for p in files),
                    files,
                )

    def test_shell_login_interactive_idempotence_and_clean_uninstall(self) -> None:
        original = "# personal shell setup\nexport KEEP_ME=yes\n"
        for name in (".zprofile", ".zshrc"):
            (self.home / name).write_text(original)
        self.run_install()
        first = {
            name: (self.home / name).read_bytes() for name in (".zprofile", ".zshrc")
        }
        self.run_install()
        for name, content in first.items():
            self.assertEqual((self.home / name).read_bytes(), content)
            self.assertEqual(content.count(b"# >>> agent-do PATH >>>"), 1)
        self.assertTrue(
            Path("/bin/zsh").exists(), "login-shell acceptance requires /bin/zsh"
        )
        for option in ("-lc", "-ic", "-lic"):
            result = subprocess.run(
                [
                    "/bin/zsh",
                    option,
                    'command -v agent-do; print -r -- "$PATH"; print -r -- "$KEEP_ME"',
                ],
                env={**self.env, "PATH": "/usr/bin:/bin"},
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual(lines[0], str(self.home / ".local/bin/agent-do"))
            self.assertEqual(
                lines[1].split(":").count(str(self.home / ".local/bin")), 1
            )
            self.assertEqual(lines[2], "yes")
        self.run_install("--uninstall")
        for name in first:
            self.assertEqual((self.home / name).read_text(), original)

    def test_shell_directory_override_and_opt_out(self) -> None:
        rc = self.home / "other rc"
        self.env.update(AGENT_DO_SHELL_RC_DIR=str(rc), SHELL="/bin/bash")
        self.run_install()
        self.assertTrue((rc / ".zprofile").is_file())
        self.assertFalse((rc / ".zshrc").exists())
        self.assertFalse((self.home / ".zprofile").exists())
        (rc / ".zshrc").write_text("# keep\n")
        self.run_install()
        self.assertIn("# >>> agent-do PATH >>>", (rc / ".zshrc").read_text())
        self.run_install("--uninstall")
        self.assertEqual((rc / ".zprofile").read_text(), "")
        self.assertEqual((rc / ".zshrc").read_text(), "# keep\n")
        self.env["AGENT_DO_NO_SHELL_RC"] = "1"
        self.run_install()
        self.assertEqual((rc / ".zprofile").read_text(), "")
        self.assertEqual((rc / ".zshrc").read_text(), "# keep\n")

    def test_invalid_cursor_configuration_fails_without_replacement(self) -> None:
        self.target.parent.mkdir(parents=True)
        for raw in (
            "{broken",
            "[]",
            '{"version": 2}',
            '{"hooks": []}',
            '{"hooks": {"customEvent": false}}',
        ):
            with self.subTest(raw=raw):
                self.target.write_text(raw)
                output = self.run_install("--register-hooks", expected=3)
                self.assertEqual(self.target.read_text(), raw)
                self.assertNotIn("Installation complete!", output)
                self.assertFalse(list(self.target.parent.glob("hooks.json.bak.*")))
        wrapper = self.home / ".cursor/hooks/agent-do-session-start.py"
        self.assertTrue(wrapper.is_file())
        self.run_install("--uninstall", expected=3)
        self.assertTrue(
            wrapper.is_file(), "failed unregistration must retain Cursor adapters"
        )

    def test_empty_cursor_file_and_unrelated_command_arguments(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_text("")
        self.run_install("--register-hooks")
        self.assertEqual(self.load()["version"], 1)
        personal = {
            "version": 1,
            "hooks": {
                "stop": [
                    {"command": "echo /old/agent-do-prose-stop-gate.py"},
                    {"command": "python3 /personal/not-agent-do.py"},
                ]
            },
        }
        self.seed(personal)
        self.run_install("--register-hooks")
        self.run_install("--uninstall")
        self.assertEqual(self.load(), personal)

    def test_malformed_shell_fence_refuses_both_rc_files(self) -> None:
        profile = self.home / ".zprofile"
        rc = self.home / ".zshrc"
        profile.write_text("# keep profile\n")
        rc.write_text("# >>> agent-do PATH >>>\n# unfinished\n")
        self.run_install(expected=1)
        self.assertEqual(profile.read_text(), "# keep profile\n")
        self.assertEqual(rc.read_text(), "# >>> agent-do PATH >>>\n# unfinished\n")


class NativeInstall(unittest.TestCase):
    def setUp(self):
        (ROOT / ".dev").mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(
            prefix="native install ", dir=ROOT / ".dev"
        )
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "agent state"
        self.xdg = self.root / "xdg config"
        self.env = {
            "HOME": str(self.home),
            "AGENT_DO_HOME": str(self.state),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def install(self, runtime, *flags, expected=0):
        result = subprocess.run(
            ["bash", str(ROOT / "install.sh"), f"--{runtime}-only", *flags],
            env=self.env,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_fresh_only_modes_and_idempotence(self):
        for runtime in ("droid", "cursor", "amp"):
            self.install(runtime)
            before = {
                p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.root.rglob("*")
                if p.is_file()
            }
            self.install(runtime)
            self.assertEqual(
                before,
                {
                    p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in self.root.rglob("*")
                    if p.is_file()
                },
            )
            for name in (".claude", ".codex", ".local", ".zprofile"):
                self.assertFalse((self.home / name).exists())
            if runtime == "droid":
                self.assertFalse((self.home / ".cursor").exists())
                self.assertFalse(self.xdg.exists())
            elif runtime == "cursor":
                self.assertFalse(self.xdg.exists())
        for p in (self.state / "hooks/droid").glob("*.py"):
            self.assertEqual(p.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.state / "install-path").read_text().strip(), str(ROOT))
        plugin = self.xdg / "amp/plugins/agent-do.ts"
        self.assertIn(
            "const STAMPED_ADAPTER = "
            + json.dumps(str(self.state / "hooks/amp/agent-do-amp-hook.py")),
            plugin.read_text(),
        )

    def test_preview_writes_no_integration_configuration(self):
        for runtime in ("droid", "cursor", "amp"):
            self.install(runtime, "--print-only", "--register-hooks")
            self.assertEqual(set(self.root.iterdir()), {self.home, self.state})
            self.assertEqual(list(self.home.iterdir()), [])
            # The canonical Bash bootstrap always provisions its runtime link,
            # even in preview mode. No integration configuration may be written.
            self.assertEqual(list(self.state.iterdir()), [self.state / "runtime"])
            self.assertTrue((self.state / "runtime/bin/bash").is_symlink())

    def test_droid_upgrade_preserves_settings_holy_and_backup(self):
        target = self.home / ".factory/settings.json"
        target.parent.mkdir()
        holy = {"command": "~/.holy/agent-state-hook.sh --observer", "timeout": 12}
        old = {
            "cloudSessionSync": False,
            "enableCustomDroids": True,
            "customModels": [{"name": "mine"}],
            "hooks": {
                "Stop": [
                    {
                        "matcher": "",
                        "hooks": [
                            holy,
                            {
                                "command": "python3 /old/agent-do-stop-gate.py",
                                "timeout": 99,
                            },
                        ],
                    }
                ],
                "Empty": [{"hooks": []}],
            },
        }
        original = json.dumps(old)
        target.write_text(original)
        target.chmod(0o600)
        self.install("droid")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        data = json.loads(target.read_text())
        for key in ("cloudSessionSync", "enableCustomDroids", "customModels"):
            self.assertEqual(data[key], old[key])
        self.assertEqual(data["hooks"]["Stop"][0]["hooks"][0], holy)
        commands = [
            e["command"]
            for groups in data["hooks"].values()
            for g in groups
            for e in g["hooks"]
        ]
        self.assertFalse(any("/old/" in cmd for cmd in commands))
        self.assertEqual(len(commands), 7)
        backups = list(target.parent.glob("settings.json.bak.*"))
        self.assertEqual([p.read_text() for p in backups], [original])
        self.install("droid")
        self.assertEqual(list(target.parent.glob("settings.json.bak.*")), backups)

    def test_cursor_upgrade_and_foreign_preservation(self):
        hooks = self.home / ".cursor/hooks"
        hooks.mkdir(parents=True)
        target = hooks.parent / "hooks.json"
        holy = {"command": "~/.holy/agent-state-hook.sh --observer"}
        target.write_text(
            json.dumps(
                {
                    "version": 1,
                    "hooks": {
                        "stop": [
                            holy,
                            {"command": "python3 ./hooks/agent-do-prose-stop-gate.py"},
                        ]
                    },
                }
            )
        )
        stale = hooks / "agent-do-prose-stop-gate.py"
        stale.write_text(
            "#!/usr/bin/env python3\n# agent-do hook wrapper v2 (managed by install.sh; do not edit).\n"
        )
        foreign = hooks / "agent-do-design-check.py"
        foreign.write_text("# user-owned, mentions agent-do but is not its wrapper\n")
        prior = hooks / "agent-do-session-start.py"
        prior.write_text(
            '#!/usr/bin/env python3\n"""Cursor sessionStart hook adapter for agent-do."""\n'
        )
        self.install("cursor")
        self.assertFalse(stale.exists())
        self.assertTrue(foreign.exists())
        self.assertEqual(json.loads(target.read_text())["hooks"]["stop"][0], holy)
        self.assertEqual(
            prior.read_bytes(), (ROOT / "hooks/cursor" / prior.name).read_bytes()
        )
        self.assertFalse(
            any(
                "prose-stop-gate" in e["command"]
                for values in json.loads(target.read_text())["hooks"].values()
                for e in values
            )
        )

    def test_foreign_plugin_and_hook_refused(self):
        plugin = self.xdg / "amp/plugins/agent-do.ts"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("// user plugin\n")
        self.install("amp", expected=1)
        self.assertEqual(plugin.read_text(), "// user plugin\n")
        self.assertFalse((self.state / "hooks").exists())
        self.assertFalse((self.state / "install-path").exists())
        hook = self.home / ".cursor/hooks/agent-do-stop-gate.py"
        hook.parent.mkdir(parents=True)
        hook.write_text("# user hook mentions agent-do\n")
        self.install("cursor", expected=1)
        self.assertEqual(hook.read_text(), "# user hook mentions agent-do\n")
        self.assertFalse((hook.parent / "cursor_compat.py").exists())

    def test_malformed_droid_config_refused(self):
        target = self.home / ".factory/settings.json"
        target.parent.mkdir()
        for raw in (
            "{broken",
            "[]",
            '{"hooks": []}',
            '{"hooks":{"Stop":false}}',
            '{"hooks":{"Stop":[{"hooks":false}]}}',
            '{"hooks":{"claudeHooksImported":1}}',
            '{"hooks":{"importedClaudeHooks":[1]}}',
        ):
            target.write_text(raw)
            self.install("droid", expected=3)
            self.assertEqual(target.read_text(), raw)
            self.assertFalse(list(target.parent.glob("*.bak.*")))

    def test_droid_claude_importer_metadata_and_legacy_scripts_upgrade_cleanly(self):
        target = self.home / ".factory/settings.json"
        target.parent.mkdir()
        imported = {
            "customModels": [{"id": "custom"}],
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "~/.factory/hooks/agent-do-session-start.sh",
                                "timeout": 10,
                            }
                        ]
                    }
                ],
                "UserPromptSubmit": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "~/.factory/hooks/agent-do-prompt-router.py",
                                "timeout": 5,
                            }
                        ]
                    }
                ],
                "PreCompact": [
                    {"hooks": [{"type": "command", "command": "echo keep-precompact"}]}
                ],
                "PostToolUse": [
                    {"matcher": "Write|Edit", "hooks": [{"type": "command"}]}
                ],
                "claudeHooksImported": True,
                "importedClaudeHooks": ["echo keep-precompact"],
            },
        }
        target.write_text(json.dumps(imported))
        self.install("droid")
        merged = json.loads(target.read_text())
        self.assertEqual(merged["customModels"], imported["customModels"])
        self.assertIs(merged["hooks"]["claudeHooksImported"], True)
        self.assertEqual(
            merged["hooks"]["importedClaudeHooks"], ["echo keep-precompact"]
        )
        self.assertEqual(merged["hooks"]["PreCompact"], imported["hooks"]["PreCompact"])
        self.assertIn({"type": "command"}, merged["hooks"]["PostToolUse"][0]["hooks"])
        session_cmds = [
            e.get("command", "")
            for g in merged["hooks"]["SessionStart"]
            for e in g["hooks"]
        ]
        self.assertFalse(any("agent-do-session-start.sh" in c for c in session_cmds))
        self.assertTrue(any("agent-do-session-start.py" in c for c in session_cmds))

    def test_installed_copies_execute_and_resolve(self):
        for runtime in ("droid", "cursor", "amp"):
            self.install(runtime)
        # Contract is a read-only adapter event, with no desktop app launch.
        adapter = self.state / "hooks/amp/agent-do-amp-hook.py"
        result = subprocess.run(
            [str(adapter), "Contract"],
            input="{}",
            text=True,
            capture_output=True,
            env=self.env,
            check=True,
        )
        self.assertEqual(json.loads(result.stdout)["contract"], "agent-do-amp/1")
        for path in (
            self.state / "hooks/droid/droid_compat.py",
            self.home / ".cursor/hooks/cursor_compat.py",
        ):
            script = (
                "import runpy; print(runpy.run_path("
                + repr(str(path))
                + ')["resolve_repo"]())'
            )
            for default in (False, True):
                env = dict(self.env)
                if default:
                    env.pop("AGENT_DO_HOME")
                    crumb = self.home / ".agent-do/install-path"
                    crumb.parent.mkdir(exist_ok=True)
                    crumb.write_text(str(ROOT))
                result = subprocess.run(
                    [sys.executable, "-c", script],
                    env=env,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                self.assertEqual(result.stdout.strip(), str(ROOT))

    def test_uninstall_preserves_foreign_runtime_content(self):
        for runtime in ("droid", "cursor", "amp"):
            self.install(runtime)
        config = self.home / ".factory/settings.json"
        data = json.loads(config.read_text())
        foreign = {"hooks": [{"command": "~/.holy/agent-state-hook.sh"}]}
        data["hooks"]["Stop"].append(foreign)
        config.write_text(json.dumps(data))
        personal = self.state / "hooks/droid/personal.py"
        personal.write_text("# personal hook\n")
        result = subprocess.run(
            ["bash", str(ROOT / "install.sh"), "--uninstall"],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(config.read_text()), {"hooks": {"Stop": [foreign]}})
        self.assertTrue(personal.exists())
        self.assertFalse((self.xdg / "amp/plugins/agent-do.ts").exists())
        self.assertFalse((self.state / "hooks/amp/agent-do-amp-hook.py").exists())
        self.assertFalse((self.home / ".cursor/hooks/agent-do-stop-gate.py").exists())

    def test_invalid_cursor_config_retains_legacy_wrappers(self):
        target = self.home / ".cursor/hooks.json"
        target.parent.mkdir()
        target.write_text("{broken")
        wrapper = target.parent / "hooks/agent-do-prose-stop-gate.py"
        wrapper.parent.mkdir()
        wrapper.write_text("#!/usr/bin/env python3\n# agent-do hook wrapper v2\n")
        self.install("cursor", expected=3)
        self.assertTrue(wrapper.exists())
        self.assertEqual(target.read_text(), "{broken")

    def test_conflicting_breadcrumb_refused(self):
        self.state.mkdir()
        (self.state / "install-path").write_text("/another/checkout\n")
        for runtime in ("droid", "cursor", "amp"):
            self.install(runtime, expected=1)
        self.assertEqual(
            (self.state / "install-path").read_text(), "/another/checkout\n"
        )
        self.assertFalse((self.state / "hooks").exists())


class RuntimeParity(unittest.TestCase):
    def test_nested_native_runtime_cannot_claim_parent_pane(self):
        import importlib.util
        from unittest.mock import patch

        spec = importlib.util.spec_from_file_location(
            "install_hook_runner", ROOT / "lib/hook_runner.py"
        )
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        for native in ("amp", "droid", "cursor-agent", "agent"):
            chain = [
                {
                    "pid": 100 - i,
                    "ppid": 99 - i,
                    "tty": "ttys001",
                    "lstart": "x",
                    "name": name,
                }
                for i, name in enumerate(("python3", "opencode", native, "zsh"))
            ]
            facts = {
                "pane_id": "%1",
                "pane_tty": "/dev/ttys001",
                "pane_pid": "97",
                "pid": "7",
            }
            with (
                tempfile.NamedTemporaryFile(dir=ROOT / ".dev") as socket,
                patch.object(runner, "ancestry", return_value=chain),
                patch.object(runner, "tmux_facts", return_value=facts),
            ):
                pane, reason = runner.verify_pane(
                    {"TMUX": f"{socket.name},7,0", "TMUX_PANE": "%1"}, 100, "opencode"
                )
            self.assertIsNone(pane)
            self.assertIn("beneath " + native, reason)

    def test_registry_executables(self):
        import runpy

        runner = runpy.run_path(str(ROOT / "lib/hook_runner.py"))
        registry = json.loads((ROOT / "lib/runtimes.json").read_text())
        self.assertEqual(
            runner["AGENT_RUNTIMES"],
            {
                name
                for row in registry["runtimes"].values()
                for name in row["executables"]
            },
        )

    def test_pulse_attribution_and_pins(self):
        import io
        import runpy
        from unittest.mock import patch

        identity = runpy.run_path(str(ROOT / "lib/hook_identity.py"))
        for runtime, marker in (
            ("amp", "AMP_THREAD_ID"),
            ("amp", "AMP_CURRENT_THREAD_ID"),
            ("droid", "DROID_SESSION_ID"),
            ("droid", "FACTORY_SESSION_ID"),
            ("cursor", "CURSOR_SESSION_ID"),
            ("opencode", "OPENCODE_SESSION_ID"),
        ):
            for pinned in (False, True):
                env = {
                    marker: "native-session",
                    "AGENT_DO_COORD_PID": "123",
                    "AGENT_DO_HOOK_RUNTIME": runtime,
                    "AGENT_DO_COORD_SESSION": "pinned-lane",
                }
                if pinned:
                    env.update(
                        MANNA_SESSION_ID="pinned-lane", MANNA_SESSION_TOKEN="x" * 40
                    )
                output = io.StringIO()
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(sys, "argv", ["identity", "--pulse"]),
                    patch.object(
                        sys, "stdin", io.StringIO('{"session_id":"native-session"}')
                    ),
                    patch.object(sys, "stdout", output),
                    patch(
                        "runpy.run_path",
                        return_value={
                            "find_runtime_anchor": lambda: (None, None, "codex", None)
                        },
                    ),
                ):
                    identity["main"]()
                exports = output.getvalue()
                self.assertIn(f"export AGENT_DO_COORD_RUNTIME={runtime}\n", exports)
                self.assertIn("export AGENT_DO_COORD_PID=''", exports)
                self.assertNotIn("MANNA_SESSION_TOKEN", exports)
                if runtime != "opencode":
                    expected = "pinned-lane" if pinned else "native-session"
                    self.assertIn(f"export AGENT_DO_COORD_SESSION={expected}", exports)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)

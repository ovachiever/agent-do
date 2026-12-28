"""Offline host resolution and command routing. No GUI commands reach the host."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools/agent-ios"


class SimulatorHostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dev = self.root / "Xcode Test.app/Contents/Developer"
        self.dev.mkdir(parents=True)
        self.env = {
            **os.environ,
            "PATH": "/usr/bin:/bin",
            "AGENT_DO_SIMULATOR_APP": "",
            "TEST_DEV": str(self.dev),
            "TEST_RUNNING": "",
            "TEST_LOG": str(self.root / "calls"),
            "TEST_SCRIPT": str(self.root / "script"),
            "TEST_SIMCTL_RESULT": "0",
            "TEST_IDB_RESULT": "0",
        }

    def bundle(self, hub=True):
        path = (
            (self.dev.parent if hub else self.dev)
            / "Applications"
            / ("DeviceHub.app" if hub else "Simulator.app")
        )
        path.mkdir(parents=True, exist_ok=True)
        return path

    def run_shell(self, command, **env):
        return subprocess.run(
            [
                "bash",
                "-c",
                """
source "$1" help >/dev/null
xcode-select() { printf '%s\n' "$TEST_DEV"; }
pgrep() { [[ " $TEST_RUNNING " == *" $2 "* ]]; }
open() { printf 'open %s\n' "$*" >> "$TEST_LOG"; }
osascript() {
    printf 'osascript %s\n' "$*" >> "$TEST_LOG"
    cat > "$TEST_SCRIPT"
}
require_booted() { printf 'UDID\n'; }
get_booted_udid() { printf 'UDID\n'; }
find_device() { printf 'UDID\n'; }
xcrun() {
    printf 'xcrun %s\n' "$*" >> "$TEST_LOG"
    if [[ "$*" == 'simctl list devices' ]]; then printf 'Phone UDID\n'; return; fi
    return "$TEST_SIMCTL_RESULT"
}
"""
                + command,
                "host-test",
                str(SCRIPT),
            ],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_selected_xcode_hub_precedes_legacy(self):
        hub = self.bundle()
        self.bundle(hub=False)
        result = self.run_shell(
            "resolve_simulator_app_path; resolve_simulator_process_name"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(hub), "Device Hub"])

    def test_selected_xcode_legacy(self):
        legacy = self.bundle(hub=False)
        result = self.run_shell(
            "resolve_simulator_app_path; resolve_simulator_process_name"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(legacy), "Simulator"])

    def test_override_wins_and_running_host_detection(self):
        self.bundle()
        override = self.root / 'An "alternate" Xcode/Simulator.app'
        override.mkdir(parents=True)
        for running, expected in (
            ("", "Simulator"),
            ("DeviceHub", "Device Hub"),
            ("DeviceHub Simulator", "Simulator"),
        ):
            with self.subTest(running=running):
                result = self.run_shell(
                    "resolve_simulator_app_path; resolve_simulator_process_name",
                    AGENT_DO_SIMULATOR_APP=str(override),
                    TEST_RUNNING=running,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [str(override), expected])

    def test_boot_opens_resolved_bundle(self):
        for hub in (True, False):
            bundle = self.bundle(hub)
            with self.subTest(hub=hub):
                result = self.run_shell(
                    "cmd_boot UDID", AGENT_DO_SIMULATOR_APP=str(bundle)
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"open -a {bundle}\n", (self.root / "calls").read_text())

    def test_tap_and_shake_route_path_and_process_as_data(self):
        for hub, process in ((True, "Device Hub"), (False, "Simulator")):
            bundle = self.bundle(hub)
            for command in ("cmd_tap 12 34", "cmd_shake"):
                with self.subTest(hub=hub, command=command):
                    result = self.run_shell(
                        command,
                        AGENT_DO_SIMULATOR_APP=str(bundle),
                        TEST_SIMCTL_RESULT="1",
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(
                        f"osascript - {bundle} {process}",
                        (self.root / "calls").read_text(),
                    )
                    script = (self.root / "script").read_text()
                    self.assertIn("tell application simApp to activate", script)
                    self.assertIn("tell process simProcess", script)
                    self.assertNotIn(str(bundle), script)

    def test_swipe_prefers_idb_then_simctl_and_fails_closed(self):
        idb = """idb() {
    printf 'idb %s\n' "$*" >> "$TEST_LOG"
    return "$TEST_IDB_RESULT"
}
"""
        for idb_result, simctl_result, expected in (
            ("0", "1", 0),
            ("1", "0", 0),
            ("1", "1", 1),
        ):
            with self.subTest(idb=idb_result, simctl=simctl_result):
                (self.root / "calls").write_text("")
                result = self.run_shell(
                    idb + "cmd_swipe 1 2 3 4 0.7",
                    TEST_IDB_RESULT=idb_result,
                    TEST_SIMCTL_RESULT=simctl_result,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                calls = (self.root / "calls").read_text().splitlines()
                self.assertEqual(
                    calls[0], "idb ui swipe --udid UDID --duration 0.7 1 2 3 4"
                )
                self.assertEqual(len(calls), 1 if idb_result == "0" else 2)
                self.assertFalse(any("osascript" in c or "open" in c for c in calls))
                if expected:
                    self.assertNotIn("Swiped", result.stdout)
                    self.assertIn("Swipe failed", result.stderr)
                else:
                    self.assertIn("Swiped", result.stdout)

    def test_swipe_without_idb_uses_simctl(self):
        result = self.run_shell("cmd_swipe 1 2 3 4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.root / "calls").read_text(),
            "xcrun simctl io UDID input swipe 1 2 3 4\n",
        )


if __name__ == "__main__":
    unittest.main()

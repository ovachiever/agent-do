#!/usr/bin/env python3
"""Unit and integration tests for Two-Tier CI planning and test.sh filtering."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

try:
    import yaml
except ImportError:  # pragma: no cover - stdlib-only interpreter fallback
    yaml = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.ci_plan import (
    FULL_SHARDS,
    TARGETED_SHARDS,
    discover_suites,
    main as ci_plan_main,
    plan_ci,
)


class TestCIPlan(unittest.TestCase):
    def test_all_top_level_test_files_are_registered_in_test_sh(self) -> None:
        suites, _ = discover_suites(REPO_ROOT)
        registered_relpaths = {s.relpath for s in suites if s.relpath}
        missing: list[str] = []
        for pattern in ("test_*.py", "test_*.sh"):
            for path in sorted((REPO_ROOT / "tests").glob(pattern)):
                rel = path.relative_to(REPO_ROOT).as_posix()
                if rel not in registered_relpaths:
                    missing.append(rel)
        self.assertEqual(
            missing,
            [],
            f"Unregistered test suites in tests/ (add them to test.sh): {missing}",
        )

    def test_suite_keys_are_unique(self) -> None:
        suites, _ = discover_suites(REPO_ROOT)
        keys = [s.key for s in suites]
        self.assertGreaterEqual(len(keys), 120)
        self.assertEqual(len(keys), len(set(keys)))

    def test_docs_and_metadata_only_skips_macos_runners(self) -> None:
        plan = plan_ci(
            REPO_ROOT,
            event_name="push",
            ref="refs/heads/main",
            changed_files=[
                "README.md",
                "CHANGELOG.md",
                "docs/TOOLS.md",
                "assets/hero.png",
                ".hygiene-waivers.yaml",
            ],
        )
        self.assertEqual(plan.tier, "none")
        self.assertEqual(plan.shards, [])
        self.assertEqual(plan.suites, [])
        self.assertFalse(plan.needs_browser)

    def test_focused_cli_tool_selects_targeted_non_browser_tier(self) -> None:
        deai_plan = plan_ci(
            REPO_ROOT,
            changed_files=["tools/agent-deai/deai.py", "tools/agent-deai/rules.json"],
        )
        self.assertEqual(deai_plan.tier, "targeted")
        self.assertEqual(deai_plan.shards, TARGETED_SHARDS)
        self.assertIn("tests/test_deai.py", deai_plan.suites)
        self.assertIn("tests/test_prose_lint_hook.py", deai_plan.suites)
        self.assertIn("tests/test_dispatch.py", deai_plan.suites)
        self.assertFalse(deai_plan.needs_browser)

        hygiene_plan = plan_ci(
            REPO_ROOT,
            changed_files=["tools/agent-hygiene/hygiene.py"],
        )
        self.assertEqual(hygiene_plan.tier, "targeted")
        self.assertIn("tests/test_hygiene.py", hygiene_plan.suites)
        self.assertIn("tests/test_hygiene_hooks.py", hygiene_plan.suites)
        self.assertIn("tests/test_hygiene_doc_parity.py", hygiene_plan.suites)
        self.assertFalse(hygiene_plan.needs_browser)

        zpc_hook_plan = plan_ci(
            REPO_ROOT,
            changed_files=["hooks/claude/agent-do-zpc-trigger.py"],
        )
        self.assertEqual(zpc_hook_plan.tier, "targeted")
        self.assertIn("tests/test_zpc_v2.py", zpc_hook_plan.suites)
        self.assertIn("tests/test_install_specs.py", zpc_hook_plan.suites)
        self.assertNotIn("tools/agent-design/test/test_audit.py", zpc_hook_plan.suites)
        self.assertNotIn("tests/test_coord_v2.py", zpc_hook_plan.suites)
        self.assertFalse(zpc_hook_plan.needs_browser)

    def test_hygiene_gate_and_inventory_authorities_select_parity_suite(self) -> None:
        for path in (
            "hooks/claude/agent-do-hygiene-stop-gate.py",
            ".hygiene.yaml",
            "lib/runtimes.json",
            "lib/launch-identity.json",
            "registry.yaml",
            "models.yaml",
        ):
            with self.subTest(path=path):
                plan = plan_ci(REPO_ROOT, changed_files=[path])
                self.assertIn("tests/test_hygiene.py", plan.suites)
                self.assertIn("tests/test_hygiene_hooks.py", plan.suites)
                self.assertIn("tests/test_hygiene_doc_parity.py", plan.suites)

    def test_browser_and_design_tools_enable_playwright(self) -> None:
        design_plan = plan_ci(
            REPO_ROOT,
            changed_files=["tools/agent-glass/glass_web_app.py"],
        )
        self.assertEqual(design_plan.tier, "targeted")
        self.assertTrue(design_plan.needs_browser)
        self.assertIn("tools/agent-glass/test/test_canvas.py", design_plan.suites)
        self.assertIn("tools/agent-glass/test/test_canvas_live.py", design_plan.suites)
        self.assertIn("tools/agent-design/test/test_e2e_v2.py", design_plan.suites)

        browse_plan = plan_ci(
            REPO_ROOT,
            changed_files=["tools/agent-browse/daemon.js"],
        )
        self.assertEqual(browse_plan.tier, "targeted")
        self.assertTrue(browse_plan.needs_browser)
        self.assertIn("tests/test_browse_daemon_isolation.py", browse_plan.suites)
        self.assertIn("tests/test_auth_advance.py", browse_plan.suites)

    def test_cross_tool_and_shared_lib_couplings(self) -> None:
        coord_plan = plan_ci(
            REPO_ROOT,
            changed_files=["tools/agent-coord"],
        )
        self.assertIn("tests/test_coord.py", coord_plan.suites)
        self.assertIn("tests/test_manna_serve.py", coord_plan.suites)
        self.assertIn("tests/test_git_integration.py", coord_plan.suites)
        self.assertIn("tests/test_antigravity_identity.py", coord_plan.suites)

        router_plan = plan_ci(
            REPO_ROOT,
            changed_files=["lib/ai_router.py"],
        )
        self.assertIn("tests/test_ai_router_media.py", router_plan.suites)
        self.assertIn("tests/test_models.py", router_plan.suites)
        self.assertIn("tools/agent-design/test/test_asset.py", router_plan.suites)

    def test_full_tier_triggers_and_fanout_promotion(self) -> None:
        tag_plan = plan_ci(
            REPO_ROOT,
            event_name="push",
            ref="refs/tags/v2",
            changed_files=["README.md"],
        )
        self.assertEqual(tag_plan.tier, "full")
        self.assertEqual(tag_plan.shards, FULL_SHARDS)

        sched_plan = plan_ci(
            REPO_ROOT,
            event_name="schedule",
            ref="refs/heads/main",
            changed_files=[],
        )
        self.assertEqual(sched_plan.tier, "full")
        self.assertEqual(sched_plan.shards, FULL_SHARDS)

        core_plan = plan_ci(
            REPO_ROOT,
            changed_files=["agent-do"],
        )
        self.assertEqual(core_plan.tier, "full")
        self.assertEqual(core_plan.shards, FULL_SHARDS)

        missing_diff_plan = plan_ci(
            REPO_ROOT,
            changed_files=None,
        )
        self.assertEqual(missing_diff_plan.tier, "full")

        promoted_plan = plan_ci(
            REPO_ROOT,
            changed_files=["tools/agent-coord"],
            full_threshold=5,
        )
        self.assertEqual(promoted_plan.tier, "full")
        self.assertEqual(promoted_plan.shards, FULL_SHARDS)

    def test_cli_github_output_and_base64_suites_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            gh_out = tmp_dir / "github_output.txt"
            only_list = tmp_dir / "suites.txt"
            rc = ci_plan_main(
                [
                    "--repo-root",
                    str(REPO_ROOT),
                    "--event",
                    "push",
                    "--ref",
                    "refs/heads/main",
                    "--changed-file",
                    "tools/agent-deai/deai.py",
                    "--write-only-list",
                    str(only_list),
                    "--github-output",
                    str(gh_out),
                ]
            )
            self.assertEqual(rc, 0)
            kv = dict(
                line.split("=", 1)
                for line in gh_out.read_text(encoding="utf-8").splitlines()
                if "=" in line
            )
            self.assertEqual(kv["tier"], "targeted")
            self.assertEqual(json.loads(kv["shards"]), ["1/1"])
            self.assertEqual(kv["needs_browser"], "false")
            decoded = base64.b64decode(kv["suites_b64"]).decode("utf-8")
            self.assertEqual(decoded, only_list.read_text(encoding="utf-8"))
            self.assertIn("tests/test_deai.py", decoded.splitlines())

    def test_test_sh_only_filter_fails_closed_on_zero_matches(self) -> None:
        proc = subprocess.run(
            [
                str(REPO_ROOT / "test.sh"),
                "--no-smoke",
                "--only",
                "tests/test_nonexistent_suite_xyz_999.py",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("no registered suites matched", proc.stdout + proc.stderr)

    def test_ci_workflow_yaml_is_valid_two_tier_graph(self) -> None:
        wf_path = REPO_ROOT / ".github/workflows/ci.yml"
        raw = wf_path.read_text(encoding="utf-8")
        if yaml is None:
            self.assertIn('tags: ["v*"]', raw)
            self.assertIn("preflight:", raw)
            self.assertIn("test-suite:", raw)
            self.assertIn("needs: preflight", raw)
            return
        wf = yaml.safe_load(raw)
        triggers = wf.get("on") or wf.get(True)
        self.assertIn("push", triggers)
        self.assertIn("v*", triggers["push"]["tags"])
        self.assertIn("schedule", triggers)
        self.assertIn("workflow_dispatch", triggers)
        jobs = wf["jobs"]
        self.assertIn("preflight", jobs)
        self.assertIn("test-suite", jobs)
        self.assertEqual(jobs["test-suite"]["needs"], "preflight")
        for job_id, job_spec in jobs.items():
            job_name = str(job_spec.get("name", ""))
            self.assertNotIn(
                "${{",
                job_name,
                f"Job {job_id!r} name {job_name!r} must stay static so skipped jobs never display raw GitHub expressions",
            )
        self.assertFalse(
            (REPO_ROOT / ".github/workflows/contracts-gate.yml").exists(),
            "contracts-gate.yml is consolidated into ci.yml preflight",
        )


if __name__ == "__main__":
    unittest.main()

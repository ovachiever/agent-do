#!/usr/bin/env python3
"""Offline parity, immutable tree and branch-delta contracts (stdlib only)."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/agent-hygiene"))
import doc_parity as parity  # noqa: E402
import profile as policy  # noqa: E402
import rules  # noqa: E402


def graph(files, profile=None):
    return rules.discover_inventory(set(files), files.__getitem__, profile)


def findings(files, profile=None):
    inventory = graph(files, profile)
    return [
        hit
        for path, text in files.items()
        if rules.canonical_doc(path)
        for hit in rules.scan_doc_inventory(path, text, inventory, profile)
    ]


def glass_fixture():
    files = {
        "README.md": "# Tools\n\n## Glass\n`glass` has 16 live surfaces.\nThe arena has 13 Reading + 13 Action scenes.\n",
        "tools/agent-glass/README.md": "# Glass\n16 live surfaces.\nTwo-Act (13 Reading + 13 Action scenes).\n",
        "ARCHITECTURE.md": "# Architecture\n`glass` has 4 live surfaces.\n",
        "CLAUDE.md": "# Guide\n| `agent-glass/` | 4 live surfaces |\n",
        "CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n- `glass` has a 13-scene arena.\n\n## [1.0.0] - 2026-01-01\n- `glass` had 2 surfaces.\n",
        "registry.yaml": "tools:\n  glass:\n    description: 16 Glass surfaces\n    commands:\n      open: open\n      inspect: inspect\n",
        "tools/agent-glass/glass.py": '"""Across 4 Glass surfaces."""\nimport argparse\nVERBS = ("open", "inspect")\np = argparse.ArgumentParser(description=__doc__)\ncommands = p.add_subparsers()\nfor verb in VERBS:\n    commands.add_parser(verb)\n',
    }
    files.update({f"tools/agent-glass/surfaces/surface_{i}.py": "" for i in range(16)})
    return files


class DiscoveryTests(unittest.TestCase):
    def test_cached_catalog_is_content_bound_and_returned_surfaces_are_owned(self):
        source = "tools:\n  widget:\n    description: 3 surfaces\n"
        first = parity.extract_cli_and_manifest_surfaces(
            ["registry.yaml"], lambda _: source
        )
        first[0]["summary_text"] = "changed by caller"
        again = parity.extract_cli_and_manifest_surfaces(
            ["registry.yaml"], lambda _: source
        )
        changed = parity.extract_cli_and_manifest_surfaces(
            ["registry.yaml"], lambda _: source.replace("3", "4")
        )
        self.assertEqual(again[0]["summary_text"], "3 surfaces")
        self.assertEqual(changed[0]["summary_text"], "4 surfaces")
        self.assertEqual(rules._mask_markdown("one `runtime`"), "one `runtime`")
        self.assertEqual(rules._mask_markdown("one `runtime`", True), "one xxxxxxxxx")

    def test_singular_inventory_heads_and_entity_qualified_counts(self):
        for entity, noun in (
            ("widget", "surface"),
            ("mailer", "route"),
            ("viewer", "plugin"),
        ):
            for number in ("1", "one"):
                with self.subTest(entity=entity, noun=noun, number=number):
                    claim = parity.count_claims(f"{number} {entity} {noun}", entity)
                    self.assertEqual(
                        [(q, n, v) for q, n, v, _ in claim], [("", noun, 1)]
                    )
                    files = {
                        f"tools/agent-{entity}/README.md": f"# {entity}\n{number} {entity} {noun}.\n",
                        **{
                            f"tools/agent-{entity}/{noun}s/{name}.py": ""
                            for name in ("a", "b")
                        },
                    }
                    self.assertIn(
                        "stale-doc-inventory", {h["rule"] for h in findings(files)}
                    )
                    files[f"tools/agent-{entity}/README.md"] = (
                        f"# {entity}\n2 {entity} {noun}s.\n"
                    )
                    self.assertEqual(findings(files), [])
        for prose in (
            "one of three surfaces",
            "1 or 3 surfaces",
            "one more surface",
            "one runtime selector",
            "one plugin factory",
            "one route handler",
            "count this item as one core surface",
            "at most one route",
        ):
            with self.subTest(prose=prose):
                self.assertEqual(parity.count_claims(prose), [])

    def test_deep_docs_and_segment_exclusions(self):
        for path in (
            "packages/web/README.md",
            "tools/agent-glass/README.md",
            "hooks/codex/README.md",
            "apps/api/AGENTS.md",
            "crates/core/docs/guide.md",
            "packages/web/docs/deep/guide.md",
        ):
            self.assertTrue(rules.canonical_doc(path), path)
        for segment in parity.EXCLUDED:
            self.assertFalse(
                rules.canonical_doc(f"packages/web/{segment}/README.md"), segment
            )
        self.assertFalse(rules.canonical_doc("notes/idea.md"))
        self.assertFalse(rules.evergreen_doc("packages/api/CHANGELOG.md"))

    def test_unreleased_offsets_and_frozen_history(self):
        files = {
            "README.md": "`api` has 4 routes.\n",
            "packages/api/README.md": "4 routes.\n",
            "CHANGELOG.md": "# Changes\n\n## [Unreleased]\n\n`api` has 2 routes.\n\n## [v1.0.0] - 2026-01-01\n`api` has 1 route.\n",
        }
        hits = findings(files)
        self.assertEqual([(h["path"], h["line"]) for h in hits], [("CHANGELOG.md", 5)])
        files["CHANGELOG.md"] = files["CHANGELOG.md"].replace("2 routes", "4 routes")
        self.assertEqual(findings(files), [])
        self.assertEqual(parity.changelog_unreleased_slice("## [1.0.0]\nOld"), "")
        self.assertIn("New", parity.changelog_unreleased_slice("## unreleased\nNew"))

    def test_python_constants_loops_and_no_execution(self):
        for desc in ('"four surfaces"', "__doc__", "DESCRIPTION"):
            text = (
                '"""four surfaces"""\nimport argparse\nDESCRIPTION = "four surfaces"\n'
                'VERBS = ["open", "inspect"]\np = argparse.ArgumentParser(prog="view", description='
                + desc
                + ")\n"
                "commands = p.add_subparsers()\nfor verb in VERBS:\n    commands.add_parser(verb)\n"
                'raise RuntimeError("must never execute")\n'
            )
            with patch(
                "subprocess.run", side_effect=AssertionError("execution forbidden")
            ):
                rows = parity.extract_cli_and_manifest_surfaces(
                    ["tools/view/view.py"], lambda _: text
                )
            self.assertIn("four surfaces", [r["summary_text"] for r in rows])
            commands = next(r for r in rows if r["surface_kind"] == "cli_commands")
            self.assertEqual(commands["subcommands"], ["inspect", "open"])
            self.assertTrue(commands["commands_complete"])

    def test_python_nested_and_dynamic_commands_are_not_complete_roots(self):
        text = 'import argparse\np=argparse.ArgumentParser()\ns=p.add_subparsers()\na=s.add_parser("open")\nn=a.add_subparsers()\nn.add_parser("nested")\ns.add_parser(dynamic)\n'
        row = next(
            s
            for s in parity.extract_cli_and_manifest_surfaces(
                ["tools/view/main.py"], lambda _: text
            )
            if s["surface_kind"] == "cli_commands"
        )
        self.assertEqual(row["subcommands"], ["open"])
        self.assertFalse(row["commands_complete"])

    def test_click_typer_summaries(self):
        for decorator in ("@click.command()", "@app.command()"):
            rows = parity.extract_cli_and_manifest_surfaces(
                ["tools/view/cli.py"],
                lambda _: decorator
                + '\ndef open_view():\n    """Open four surfaces."""\n',
            )
            self.assertTrue(
                any(s["summary_text"] == "Open four surfaces." for s in rows)
            )
            self.assertIn(
                "open-view",
                next(
                    s["subcommands"]
                    for s in rows
                    if s["surface_kind"] == "cli_commands"
                ),
            )

    def test_node_manifest_and_commander(self):
        files = {
            "package.json": json.dumps(
                {"name": "@sample/root", "workspaces": ["packages/*"]}
            ),
            "packages/view/package.json": json.dumps(
                {
                    "name": "@sample/view",
                    "description": "four surfaces",
                    "bin": {"view": "cli.js"},
                }
            ),
            "packages/view/cli.ts": 'import { Command } from "commander";\nconst program = new Command();\nprogram.name("view").description("four surfaces");\nprogram.command("open <file>");\nprogram.command("inspect");\n',
        }
        rows = parity.extract_cli_and_manifest_surfaces(files, files.__getitem__)
        self.assertTrue(any(s.get("workspaces") == ["packages/*"] for s in rows))
        commands = next(s for s in rows if s["surface_kind"] == "cli_commands")
        self.assertEqual(commands["subcommands"], ["inspect", "open"])
        self.assertTrue(any(s.get("name") == "@sample/view" for s in rows))

    def test_rust_manifest_and_clap(self):
        files = {
            "Cargo.toml": '[workspace]\nmembers = [\n "crates/view",\n]\n',
            "crates/view/Cargo.toml": '[package]\nname = "view"\ndescription = "four surfaces"\n',
            "crates/view/src/main.rs": '/// Across four surfaces.\n#[derive(Parser)]\n#[command(about = "four surfaces")]\nstruct Cli {\n #[command(subcommand)]\n command: Commands,\n}\n#[derive(Subcommand)]\nenum Commands {\n Open { file: String },\n Inspect,\n}\n',
        }
        rows = parity.extract_cli_and_manifest_surfaces(files, files.__getitem__)
        self.assertTrue(any(s.get("workspaces") == ["crates/view"] for s in rows))
        commands = next(s for s in rows if s["surface_kind"] == "cli_commands")
        self.assertEqual(commands["subcommands"], ["inspect", "open"])
        self.assertTrue(commands["commands_complete"])
        self.assertTrue(
            any(
                s["summary_text"] == "four surfaces" and s["path"].endswith(".rs")
                for s in rows
            )
        )

    def test_go_shell_and_catalog(self):
        files = {
            "tools/view/main.go": 'package main\nvar root = &cobra.Command{Use: "view", Short: "four surfaces", Long: `Across four surfaces`}\n',
            "bin/view": "#!/bin/sh\n# Description: Four surfaces\nusage() {\ncat <<EOF\nUse four surfaces.\nEOF\n}\n",
            "registry.yaml": "tools:\n  view:\n    description: four surfaces\n    capabilities:\n    - open files\n      safely offline\n    commands:\n      open: open <file>\n      inspect full: inspect full\n",
        }
        rows = parity.extract_cli_and_manifest_surfaces(files, files.__getitem__)
        self.assertTrue(
            any(
                s["summary_text"] == "Use four surfaces." and s["line"] == 5
                for s in rows
            )
        )
        self.assertTrue(
            any(s["summary_text"] == "open files safely offline" for s in rows)
        )
        self.assertEqual(
            next(
                s["subcommands"]
                for s in rows
                if s["surface_kind"] == "manifest_commands"
            ),
            ["inspect", "open"],
        )
        self.assertTrue(
            any(
                s["summary_text"] == "four surfaces" and s["path"].endswith(".go")
                for s in rows
            )
        )


class InventoryTests(unittest.TestCase):
    def test_portable_declarative_inventories(self):
        config = """inventories:
  - name: api_routes
    kind: glob
    source: src/routes/*.py
    exclude: ["src/routes/_*.py"]
    nouns: ["API routes", "route handlers"]
    require_members: false
  - name: plugins
    kind: json_keys
    source: plugins.json
    key: api.plugins
    nouns: ["plugins"]
    require_members: true
  - name: roles
    kind: yaml_keys
    source: roles.yaml
    key: roles
    nouns: ["roles"]
"""
        profile = policy.parse_config(config)
        self.assertEqual(profile, policy.minimal_yaml(config))
        files = {
            "src/routes/a.py": "",
            "src/routes/b.py": "",
            "src/routes/__init__.py": "",
            "src/routes/_private.py": "",
            "plugins.json": '{"api": {"plugins": {"red": {}, "blue": {}}}}',
            "roles.yaml": "roles:\n  reader: yes\n  writer: yes\n",
            "README.md": "There are 3 API routes.\nThe 2 plugins are `red`.\nThere are 3 roles.\n",
        }
        hits = findings(files, profile)
        self.assertEqual([h["line"] for h in hits], [1, 2, 3])
        self.assertTrue(all(h["rule"] == "stale-doc-inventory" for h in hits))
        files["README.md"] = (
            "There are 2 API routes.\nThe 2 plugins are `red`, `blue`.\nThere are 2 roles.\n"
        )
        self.assertEqual(findings(files, profile), [])

    def test_malformed_inventory_configs(self):
        valid = dict(name="api", kind="glob", source="api/*.py", nouns=["routes"])
        for change in (
            {"kind": "shell"},
            {"name": ""},
            {"source": "../routes"},
            {"exclude": [False]},
            {"nouns": "routes"},
            {"nouns": []},
            {"entity": False},
            {"key": 1},
            {"require_members": 1},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                policy.validate_config({"inventories": [dict(valid, **change)]})
        for inventories in ("wrong", [1], [valid, valid]):
            with self.assertRaises(ValueError):
                policy.validate_config({"inventories": inventories})

    def test_missing_mapping_fails_closed(self):
        with self.assertRaises(ValueError):
            graph(
                {"values.json": "{}"},
                {
                    "inventories": [
                        dict(
                            name="api",
                            kind="json_keys",
                            source="values.json",
                            key="missing",
                            nouns=["routes"],
                        )
                    ]
                },
            )

    def test_structural_modules_and_open_plugins(self):
        files = {
            "packages/api/routes/a.py": "",
            "packages/api/routes/b.py": "",
            "packages/api/routes/__init__.py": "",
            "packages/api/routes/test_routes.py": "",
            "packages/api/README.md": "3 routes.\n",
        }
        self.assertEqual(findings(files)[0]["rule"], "stale-doc-inventory")
        files = {
            "tools/view/surfaces/a.py": "",
            "tools/view/surfaces/b.py": "",
            "tools/view/core_adapter.py": "",
            "tools/view/README.md": "4 surfaces.\n2 plugin modules.\n",
        }
        self.assertEqual(findings(files), [])

    def test_glass_regression_all_four_secondary_surfaces(self):
        files = glass_fixture()
        hits = findings(files)
        locations = {(h["rule"], h["path"], h["line"]) for h in hits}
        self.assertIn(("cross-doc-contradiction", "ARCHITECTURE.md", 2), locations)
        self.assertIn(("cross-doc-contradiction", "CLAUDE.md", 2), locations)
        self.assertIn(("cross-doc-contradiction", "CHANGELOG.md", 5), locations)
        self.assertIn(
            ("cli-help-doc-drift", "tools/agent-glass/glass.py", 1), locations
        )
        self.assertFalse(
            any(h["path"] == "CHANGELOG.md" and h["line"] >= 7 for h in hits)
        )

    def test_qualifiers_partitions_noise_and_ranges(self):
        claims = parity.count_claims(
            "16 live Glass surfaces; 13 reading scenes; 12 action scenes.", "glass"
        )
        self.assertEqual(
            [c[:3] for c in claims],
            [("", "surface", 16), ("reading", "scene", 13), ("action", "scene", 12)],
        )
        self.assertIn(
            ("", "scene", 26),
            [c[:3] for c in parity.count_claims("13 Reading + 13 Action scenes")],
        )
        for text in (
            "at least 4 surfaces",
            "up to 4 surfaces",
            "top 4 surfaces",
            "first 4 surfaces",
            "4 of 16 surfaces",
            "1-2 surfaces",
            "3..8 surfaces",
            "3 to 8 surfaces",
            "`4 surfaces`",
            "> 4 surfaces",
            "<!-- 4 surfaces -->",
            "```\n4 surfaces\n```",
            "v1.2 Python 3.10 2.0 2026-12-24 300ms 10s 64KB 100% 2x 16-bit 0600 mn-db1980 #12",
        ):
            self.assertEqual(parity.count_claims(text), [], text)

    def test_ambiguous_entity_mentions_do_not_conflict(self):
        files = {
            "packages/red/README.md": "4 surfaces.\n",
            "packages/blue/README.md": "2 surfaces.\n",
            "README.md": "`red` and `blue` share 6 surfaces.\n",
        }
        self.assertEqual(findings(files), [])

    def test_cli_command_drift_reports_source(self):
        files = glass_fixture()
        files["tools/agent-glass/glass.py"] = files[
            "tools/agent-glass/glass.py"
        ].replace('"inspect"', '"close"')
        hits = parity.scan_cli_parity(graph(files))
        self.assertTrue(
            any(
                "missing" in h["message"]
                and "inspect" in h["message"]
                and "close" in h["message"]
                for h in hits
            )
        )
        self.assertTrue(all(h["path"] == "tools/agent-glass/glass.py" for h in hits))

    def test_snapshot_reader_called_once_per_file(self):
        files = glass_fixture()
        reads = Counter()

        def read(path):
            reads[path] += 1
            return files[path]

        rules.discover_inventory(files, read)
        self.assertTrue(reads)
        self.assertEqual(set(reads.values()), {1})


class CouplingTests(unittest.TestCase):
    def base(self):
        return {
            "tools/view/README.md": "# View\n2 surfaces.\n",
            "tools/view/surfaces/a.py": "value = 1\n",
            "tools/view/surfaces/b.py": "",
            "ARCHITECTURE.md": "`view` renders documents.\n",
            "CLAUDE.md": "`view` provides live previews.\n",
            "CHANGELOG.md": "# Changelog\n## Unreleased\n\n## 1.0.0\nOld.\n",
        }

    def scan(self, base, current, changed):
        return parity.scan_branch_coupling(
            current, current.__getitem__, changed, base, base.__getitem__
        )

    def test_documentation_only_repair_does_not_fan_out_review(self):
        base = self.base()
        base["tools/view/README.md"] = "# View\n1 surface.\n"
        current = dict(base, **{"tools/view/README.md": "# View\n2 surfaces.\n"})
        self.assertTrue(findings(base))
        self.assertEqual(findings(current), [])
        self.assertEqual(self.scan(base, current, {"tools/view/README.md"}), [])
        current["README.md"] = "`view` has 2 surfaces.\n"
        self.assertEqual(
            self.scan(base, current, {"tools/view/README.md", "README.md"}), []
        )

    def test_manifest_capability_changes_require_review_but_version_edits_do_not(self):
        base = self.base()
        base["registry.yaml"] = (
            "tools:\n  view:\n    description: Document previews\n    capabilities:\n    - render documents\n    commands:\n      open: open\n"
        )
        current = dict(
            base,
            **{
                "registry.yaml": base["registry.yaml"].replace(
                    "render documents", "render charts"
                )
            },
        )
        self.assertIn(
            "ARCHITECTURE.md",
            {h["path"] for h in self.scan(base, current, {"registry.yaml"})},
        )
        base["tools/view/package.json"] = (
            '{"name":"view","version":"1.0.0","description":"Document previews"}'
        )
        current = dict(
            base,
            **{
                "tools/view/package.json": base["tools/view/package.json"].replace(
                    "1.0.0", "1.0.1"
                )
            },
        )
        self.assertEqual(self.scan(base, current, {"tools/view/package.json"}), [])

    def test_generic_words_do_not_claim_tool_entities(self):
        for entity in ("git", "context", "spec", "live", "learn", "design"):
            with self.subTest(entity=entity):
                files = {
                    f"tools/agent-{entity}/README.md": f"# {entity}\n3 commands.\n",
                    "ARCHITECTURE.md": f"## Limits by {entity}\nThis {entity} has 8 commands.\nUse `{entity} helper` to proceed.\n",
                }
                inventory = graph(files)
                self.assertEqual(findings(files), [])
                units = parity.doc_units(
                    "ARCHITECTURE.md", files["ARCHITECTURE.md"], inventory["entities"]
                )
                self.assertTrue(all(unit["entity_id"] == "@repo" for unit in units))
                for identifier in (
                    f"`{entity}`",
                    f"`agent-{entity}`",
                    f"`agent-do {entity}`",
                    f"tools/agent-{entity}",
                ):
                    files["ARCHITECTURE.md"] = f"## {identifier}\n8 commands.\n"
                    self.assertTrue(
                        any(
                            h["rule"] == "cross-doc-contradiction"
                            for h in findings(files)
                        )
                    )

    def test_cli_count_change_and_removal_trigger_coupled_review(self):
        base = self.base()
        path = "tools/view/cli.py"
        base[path] = (
            'import argparse\np = argparse.ArgumentParser(description="2 surfaces")\n'
        )
        for current in (
            dict(base, **{path: base[path].replace("2", "3")}),
            {p: t for p, t in base.items() if p != path},
        ):
            with self.subTest(current=current):
                self.assertIn(
                    "ARCHITECTURE.md",
                    {h["path"] for h in self.scan(base, current, {path})},
                )

    def test_internal_fix_requires_no_document_churn(self):
        base = self.base()
        current = dict(base, **{"tools/view/surfaces/a.py": "value = 2\n"})
        self.assertEqual(self.scan(base, current, {"tools/view/surfaces/a.py"}), [])

    def test_expansion_qualitative_docs_and_unreleased(self):
        base = self.base()
        current = dict(
            base,
            **{
                "tools/view/surfaces/cad.py": "",
                "tools/view/README.md": "# View\n3 surfaces.\n",
            },
        )
        hits = self.scan(
            base, current, {"tools/view/surfaces/cad.py", "tools/view/README.md"}
        )
        self.assertEqual(
            {h["path"] for h in hits}, {"ARCHITECTURE.md", "CLAUDE.md", "CHANGELOG.md"}
        )
        self.assertEqual(
            next(h["line"] for h in hits if h["path"] == "CHANGELOG.md"), 2
        )

    def test_waiver_and_historical_only_changelog_change(self):
        base = self.base()
        base["ARCHITECTURE.md"] = (
            "<!-- hygiene-allow: stale-coupled-doc -- Qualitative architecture paragraph remains accurate. -->\n"
            + base["ARCHITECTURE.md"]
        )
        current = dict(
            base,
            **{
                "tools/view/surfaces/cad.py": "",
                "CHANGELOG.md": base["CHANGELOG.md"].replace("Old.", "Older."),
            },
        )
        hits = self.scan(base, current, {"tools/view/surfaces/cad.py", "CHANGELOG.md"})
        self.assertNotIn("ARCHITECTURE.md", {h["path"] for h in hits})
        self.assertIn("CHANGELOG.md", {h["path"] for h in hits})


class BoundaryTests(unittest.TestCase):
    def test_changelog_peer_headings_and_fences(self):
        text = "# Changelog\n## Unreleased\n```md\n## v0\n```\n`view` has 4 surfaces.\n### Added\nmore\n## v2 (2026-12-15)\n`view` had 2 surfaces.\n"
        active = parity.changelog_unreleased_slice(text)
        self.assertIn("4 surfaces", active)
        self.assertNotIn("2 surfaces", active)
        self.assertEqual(active.splitlines()[5], "`view` has 4 surfaces.")
        self.assertFalse(rules.scan_evergreen_voice("CHANGELOG.md", text))

    def test_elided_partition_head_and_primary_consensus(self):
        files = glass_fixture()
        for path in ("README.md", "tools/agent-glass/README.md"):
            files[path] = files[path].replace("13 Action scenes", "13 Action")
        hits = findings(files)
        self.assertTrue(
            any(
                h["path"] == "CHANGELOG.md" and h["rule"] == "cross-doc-contradiction"
                for h in hits
            )
        )
        for n in range(5):
            files[f"docs/stale{n}.md"] = "`glass` has 4 surfaces.\n"
        hits = findings(files)
        self.assertFalse(
            any(
                h["rule"] == "cross-doc-contradiction"
                and h["path"] in ("README.md", "tools/agent-glass/README.md")
                for h in hits
            )
        )

    def test_arbitrary_manifest_workspaces_and_scoped_names(self):
        files = {
            "package.json": '{"name":"@acme/root","workspaces":["components/*"]}',
            "components/painter/package.json": '{"name":"@acme/painter","description":"4 surfaces"}',
            "components/painter/README.md": "4 surfaces.\n",
            "components/painter/cli.ts": 'import { Command } from "commander";\nnew Command().description("2 surfaces");\n',
            "components/editor/package.json": '{"name":"@acme/editor"}',
            "README.md": "There are 3 workspace packages.\n`@acme/painter` has 4 surfaces.\n",
        }
        inventory = graph(files)
        self.assertTrue(
            any(h["path"].endswith("cli.ts") for h in parity.scan_cli_parity(inventory))
        )
        self.assertTrue(
            any(
                h["rule"] == "stale-doc-inventory" and h["line"] == 1
                for h in findings(files)
            )
        )

    def test_globs_are_segment_aware_and_enumerations_span_lines(self):
        profile = {
            "inventories": [
                dict(
                    name="handlers",
                    kind="glob",
                    source="src/*.py",
                    nouns=["handlers"],
                    require_members=True,
                )
            ]
        }
        files = {
            "src/a.py": "",
            "src/b.py": "",
            "src/nested/c.py": "",
            "README.md": "2 handlers:\n- `a`\n- `b`\n",
        }
        self.assertEqual(findings(files, profile), [])
        profile["inventories"][0]["source"] = "src/**/*.py"
        self.assertTrue(findings(files, profile))

    def test_curated_catalog_only_requires_promised_commands(self):
        files = glass_fixture()
        files["registry.yaml"] = files["registry.yaml"].replace(
            "      inspect: inspect\n", ""
        )
        self.assertFalse(
            any(
                "subcommands differ" in h["message"]
                for h in parity.scan_cli_parity(graph(files))
            )
        )

    def test_python_complete_parser_own_count(self):
        files = {
            "tools/view/cli.py": '"""A four-verb engine."""\nimport argparse\np=argparse.ArgumentParser(description=__doc__)\ns=p.add_subparsers()\ns.add_parser("open")\ns.add_parser("close")\n',
            "tools/view/README.md": "# View\nA two-verb engine.\n",
        }
        hits = parity.scan_cli_parity(graph(files))
        self.assertTrue(any(h["line"] == 1 for h in hits))

    def test_internal_new_helper_and_test_modules_do_not_couple(self):
        base = CouplingTests().base()
        current = dict(
            base,
            **{
                "tools/view/helper.py": "value=1",
                "tools/view/surfaces/test_cad.py": "",
            },
        )
        changed = set(current) - set(base)
        self.assertEqual(
            parity.scan_branch_coupling(
                current, current.__getitem__, changed, base, base.__getitem__
            ),
            [],
        )

    def test_removed_surface_and_cli_expansion_couple(self):
        base = CouplingTests().base()
        current = {p: t for p, t in base.items() if not p.endswith("surfaces/b.py")}
        hits = parity.scan_branch_coupling(
            current,
            current.__getitem__,
            {"tools/view/surfaces/b.py"},
            base,
            base.__getitem__,
        )
        self.assertEqual(
            {h["path"] for h in hits},
            {"tools/view/README.md", "ARCHITECTURE.md", "CLAUDE.md", "CHANGELOG.md"},
        )
        base["tools/view/cli.py"] = (
            'import argparse\np=argparse.ArgumentParser()\ns=p.add_subparsers()\ns.add_parser("open")\n'
        )
        current = dict(base)
        current["tools/view/cli.py"] += 's.add_parser("close")\n'
        hits = parity.scan_branch_coupling(
            current, current.__getitem__, {"tools/view/cli.py"}, base, base.__getitem__
        )
        self.assertIn("CLAUDE.md", {h["path"] for h in hits})

    def test_content_memo_invalidates_and_defends_results(self):
        import ast

        parity._python.cache_clear()
        text = 'import argparse\np=argparse.ArgumentParser(description="four surfaces")\ns=p.add_subparsers()\ns.add_parser("open")\n'
        path = "tools/view/cli.py"
        with patch.object(ast, "parse", wraps=ast.parse) as parse:
            first = parity.extract_cli_and_manifest_surfaces([path], lambda _: text)
            first[0]["summary_text"] = "caller mutation"
            first[-1]["subcommands"].append("caller mutation")
            second = parity.extract_cli_and_manifest_surfaces([path], lambda _: text)
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(second[0]["summary_text"], "four surfaces")
            self.assertEqual(second[-1]["subcommands"], ["open"])
            changed = parity.extract_cli_and_manifest_surfaces(
                [path], lambda _: text.replace("four surfaces", "six surfaces")
            )
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(changed[0]["summary_text"], "six surfaces")
        self.assertEqual(parity._python.cache_info().maxsize, 128)

    def test_rust_nested_commands_and_string_delimiters(self):
        text = '#[derive(Parser)]\nstruct Cli { #[command(subcommand)] command: Commands }\n#[derive(Subcommand)]\nenum Commands {\n /// Explain commas, braces { and quotes.\n Open { #[arg(help="x,y}")] file: String },\n Inspect,\n}\n#[derive(Subcommand)]\nenum Nested { Delete, Update }\n'
        rows = parity.extract_cli_and_manifest_surfaces(
            ["crates/view/src/main.rs"], lambda _: text
        )
        complete = [s for s in rows if s["commands_complete"]]
        self.assertEqual(len(complete), 1)
        self.assertEqual(complete[0]["subcommands"], ["inspect", "open"])


class LiveRepositoryTests(unittest.TestCase):
    def test_live_repository_parity_and_budget(self):
        paths = (
            subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
            .decode()
            .split("\0")[:-1]
        )
        parity._python.cache_clear()
        parity._rust.cache_clear()
        parity._catalog.cache_clear()
        rules._mask_markdown.cache_clear()
        elapsed_runs = []
        for _ in range(2):
            start = time.perf_counter()
            inventory = rules.discover_inventory(
                paths, lambda p: (ROOT / p).read_text(errors="replace")
            )
            hits = []
            for path in paths:
                if rules.canonical_doc(path):
                    text = (ROOT / path).read_text()
                    hits.extend(rules.scan_docs(path, text, lambda *_: True, inventory))
                    rules.scan_doc_inventory(path, text, inventory)
            parity.scan_cli_parity(inventory)
            elapsed_runs.append(time.perf_counter() - start)
        self.assertLess(
            elapsed_runs[0], 0.55, f"Cold full-repository scan: {elapsed_runs[0]:.3f}s"
        )
        self.assertLess(
            elapsed_runs[1], 0.25, f"Second-snapshot scan: {elapsed_runs[1]:.3f}s"
        )
        print(
            f"Live parity: cold={elapsed_runs[0]:.3f}s second_snapshot={elapsed_runs[1]:.3f}s docs={sum(rules.canonical_doc(p) for p in paths)}"
        )
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()

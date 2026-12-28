#!/usr/bin/env python3
"""Offline rule, Git snapshot, and real local hook integration tests."""

# hygiene-allow-file: secret-literal -- Synthetic credential fixtures exercise detection and redaction.
# hygiene-allow-file: private-network-ip -- Synthetic addresses exercise classification, waivers and Git gates.
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/agent-hygiene/agent-hygiene"
sys.path.insert(0, str(TOOL.parent))
import profile as policy  # noqa: E402
import rules  # noqa: E402


def fixture_profile(visibility="public"):
    return {
        "visibility": visibility,
        "org_tokens": ["ExampleWorks"],
        "rig_tokens": ["fixture-rig"],
        "deny_paths": ["/home/fixture-user/"],
        "public_emails": [],
        "waivers": [],
    }


class RuleTests(unittest.TestCase):
    def ids(self, text, path="src/app.py", visibility="public", added=None):
        return {
            x["rule"]
            for x in rules.scan_text(
                path, text, fixture_profile(visibility), added=added
            )
        }

    def test_secret_families_and_redaction(self):
        values = [
            "-----BEGIN RSA PRIVATE KEY-----",
            "-----BEGIN PRIVATE KEY-----",
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            "ghp_" + "A" * 36,
            "github_pat_" + "B" * 40,
            "xoxb-" + "1234567890" * 3,
            "AKIA" + "A" * 16,
            "sk-ant-" + "A" * 30,
            "sk-proj-" + "B" * 30,
            "sk-live-" + "C" * 30,
            "AIza" + "D" * 35,
            "sk_live_" + "E" * 24,
            "npm_" + "A" * 36,
            "pypi-AgEIcHlwaS5vcmc" + "B" * 50,
            "hf_" + "C" * 34,
            "gsk_" + "D" * 48,
            "r8_" + "E" * 36,
            "lin_api_" + "F" * 36,
            "https://fixture:credential@service.invalid",
        ]
        for value in values:
            with self.subTest(value=value[:8]):
                findings = rules.scan_text("app.py", value, fixture_profile())
                self.assertIn("secret-literal", {x["rule"] for x in findings})
                self.assertNotIn(value, json.dumps(findings))

    def test_vendor_token_length_boundaries(self):
        for prefix, minimum in (("npm_", 36), ("pypi-AgEIcHlwaS5vcmc", 50),
                                ("hf_", 34), ("gsk_", 48), ("r8_", 36), ("lin_api_", 36)):
            with self.subTest(prefix=prefix):
                self.assertNotIn("secret-literal", self.ids(prefix + "A" * (minimum - 1)))
                self.assertNotIn("secret-literal", self.ids("word" + prefix + "A" * minimum))
        self.assertNotIn("secret-literal", self.ids("npm_" + "A" * 37))

    def test_basic_auth_placeholders(self):
        for value in (
            "https://user:pass@host",
            "https://username:password@host",
            "https://demo:xxx@host",
            "https://YOUR_USER:YOUR_PASSWORD@host",
            "https://test:secret@example.com",
            "https://test:<token>@host",
        ):
            self.assertNotIn("secret-literal", self.ids(value))
        self.assertNotIn(
            "secret-literal",
            self.ids(r"https://example.org)\n[mail](mailto:a@example.org)"),
        )
        self.assertIn("secret-literal", self.ids("https://fixture:credential@[invalid"))

    def test_dynamic_tokens_and_private_posture(self):
        self.assertIn(
            "machine-user-path",
            self.ids("/home/fixture-user/project", visibility="private"),
        )
        self.assertIn("org-or-rig-token", self.ids("EXAMPLEWORKS_API = 1"))
        self.assertIn("org-or-rig-token", self.ids("https://fixture-rig.local"))
        self.assertNotIn(
            "org-or-rig-token",
            self.ids("ExampleWorks fixture-rig", visibility="private"),
        )
        self.assertNotIn("org-or-rig-token", self.ids("ExampleWorksExtra"))

    def test_network_classification(self):
        for value in (
            "10.1.2.3",
            "172.16.0.1",
            "172.31.2.3",
            "192.168.2.3",
            "100.64.0.1",
            "100.127.3.4",
        ):
            self.assertIn("private-network-ip", self.ids(value))
            self.assertNotIn(
                "private-network-ip", self.ids(value, visibility="private")
            )
        for value in (
            "127.0.0.1",
            "0.0.0.0",
            "192.0.2.4",
            "198.51.100.7",
            "203.0.113.9",
            "172.32.0.1",
            "100.128.0.1",
            "10.999.0.1",
        ):
            self.assertNotIn("private-network-ip", self.ids(value))
        self.assertNotIn(
            "private-network-ip", self.ids("10.0.0.0/8", "lib/network_validation.py")
        )
        self.assertIn("private-network-ip", self.ids("10.0.0.0/8", "src/app.py"))
        self.assertNotIn(
            "private-network-ip",
            self.ids(
                "network = ipaddress.ip_network('10.0.0.0/8')", "lib/validation.py"
            ),
        )
        self.assertIn(
            "private-network-ip", self.ids("10.0.0.0/8", "tests/test_network.py")
        )

    def test_sprawl_and_legitimate_identifiers(self):
        examples = {
            ".DS_Store": "os-or-editor-junk",
            "src/a.swp": "os-or-editor-junk",
            "src/a.bak": "backup-or-reject-artifact",
            "scratch_test.py": "root-scratch-clutter",
            "data.db": "root-scratch-clutter",
            ".env": "committed-env-or-build-dir",
            "node_modules/pkg/index.js": "committed-env-or-build-dir",
            ".manna/config.yaml": "public-workflow-tracking",
            ".handoff/work.md": "public-workflow-tracking",
            ".zpc": "public-workflow-tracking",
        }
        for path, expected in examples.items():
            self.assertIn(
                expected,
                {x["rule"] for x in rules.scan_path(path, fixture_profile(), True)},
            )
        for path in (
            "test_foo_v2.py",
            "foo_v2.py",
            ".env.example",
            ".env.sample",
            ".env.template",
        ):
            self.assertEqual(rules.scan_path(path, fixture_profile(), True), [])
        self.assertEqual(rules.scan_path(".dev/a.bak", fixture_profile(), False), [])
        self.assertTrue(rules.scan_path(".dev/a.bak", fixture_profile(), True))
        self.assertEqual(
            rules.scan_path(".manna/config.yaml", fixture_profile("private"), True), []
        )
        self.assertEqual(rules.scan_path(".env", fixture_profile(), False), [])

    def test_tracked_secret_and_runtime_paths(self):
        paths = ["config/.env.staging", "config/.env.production.local", "config/.env.secret"]
        paths += ["config/" + name for name in ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")]
        paths += ["config/signing" + suffix for suffix in (".pem", ".key", ".p12", ".pfx", ".keystore")]
        paths += ["data/live" + suffix for suffix in (
            ".db-wal", ".db-shm", ".sqlite-wal", ".sqlite-shm", ".sqlite3-wal", ".sqlite3-shm"
        )]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(
                    [hit["rule"] for hit in rules.scan_path(path, fixture_profile(), True)],
                    ["committed-env-or-build-dir"],
                )
                self.assertEqual(rules.scan_path(path, fixture_profile(), False), [])
        for name in (".env.example", ".env.sample", ".env.template", ".env.defaults",
                     ".env.dist", ".env.schema", ".env.staging.example", ".env.dev.sample",
                     ".env.prod.template", ".env.prod.dist", ".env.dev.schema"):
            self.assertEqual(rules.scan_path("config/" + name, fixture_profile(), True), [])
        for path in ("tests/cert.pem", "test/fixture.key", "__tests__/id_ed25519"):
            self.assertEqual(rules.scan_path(path, fixture_profile(), True), [])

    def test_complete_conflicts_and_added_marker_lines(self):
        opening, separator, closing = "<" * 7 + " HEAD", "=" * 7, ">" * 7 + " branch"
        text = "\n".join(("before", opening, "ours", separator, "theirs", closing))
        for path in ("src/app.py", "config.txt", "docs/conflict.md"):
            with self.subTest(path=path):
                hits = rules.scan_text(path, text, fixture_profile())
                self.assertEqual([(hit["rule"], hit["line"]) for hit in hits],
                                 [("unresolved-merge-conflict", 2)])
                for added in ({2}, {4}, {6}):
                    self.assertIn("unresolved-merge-conflict", self.ids(text, path, added=added))
                self.assertNotIn("unresolved-merge-conflict", self.ids(text, path, added={3, 5}))
        for invalid in (opening, "\n".join((opening, "ours", closing)),
                        text.replace(separator, "=" * 8), text.replace(closing, ">" * 7),
                        "\n".join(" " + line for line in text.splitlines())):
            self.assertNotIn("unresolved-merge-conflict", self.ids(invalid))
        self.assertNotIn("unresolved-merge-conflict", self.ids(text, "tests/fixture.py"))
        self.assertEqual(rules.scan_text("app.py", text, fixture_profile(), tracked=False), [])
        self.assertEqual(rules.scan_text("app.py", text, fixture_profile(), code=False), [])

    def test_conflict_diff3_and_fenced_markdown(self):
        markers = ["<" * 7 + " HEAD", "ours", "|" * 7 + " base", "ancestor",
                   "=" * 7, "theirs", ">" * 7 + " branch"]
        conflict = "\n".join(markers)
        self.assertIn("unresolved-merge-conflict", self.ids(conflict))
        for fence in ("```", "~~~"):
            text = fence + "text\n" + conflict + "\n" + fence + "\n"
            self.assertNotIn("unresolved-merge-conflict", self.ids(text, "docs/example.md"))
            hits = rules.scan_text("docs/example.md", text + conflict, fixture_profile())
            self.assertEqual([hit["line"] for hit in hits], [10])

    def test_gate_bypass_added_lines_and_waivers(self):
        for path in ("bin/check.sh", ".github/workflows/ci.yml",
                     ".github/workflows/ci.yaml", "Makefile", "Justfile"):
            for command in ("AGENT_DO_HYGIENE=0", "AGENT_DO_PROSE_LINT='0'",
                            'AGENT_DO_DESIGN_STOP_GATE="0"', "git commit -m change --no-verify",
                            "git push origin main --no-verify"):
                with self.subTest(path=path, command=command):
                    if path.endswith((".yml", ".yaml")):
                        command = "run: " + command
                    self.assertIn("gate-bypass-in-repo", self.ids(command, path, added={1}))
                    self.assertNotIn("gate-bypass-in-repo", self.ids(command, path, added={2}))
        for command in ("AGENT_DO_HYGIENE=1", "AGENT_DO_HYGIENE=01", "git commit -m change",
                        "OTHER_AGENT_DO_HYGIENE=0"):
            self.assertNotIn("gate-bypass-in-repo", self.ids(command))
        for path in ("tests/test_gate.py", "docs/gates.md", "config.yml"):
            self.assertNotIn("gate-bypass-in-repo", self.ids("AGENT_DO_HYGIENE=0", path))
        text = "# hygiene-allow: gate-bypass-in-repo -- Explicit isolated gate fixture.\nAGENT_DO_HYGIENE=0\n"
        remaining, waived = rules.apply_waivers(
            rules.scan_text("bin/check.sh", text, fixture_profile()), text, fixture_profile()
        )
        self.assertEqual(remaining, [])
        self.assertEqual([hit["rule"] for hit in waived], ["gate-bypass-in-repo"])

    def test_executable_gate_bypass_syntax(self):
        cases = {
            "build.py": [
                'os.environ["AGENT_DO_HYGIENE"] = "0"',
                'os.putenv("AGENT_DO_PROSE_LINT", "0")',
                'os.environ.update({"AGENT_DO_DESIGN_STOP_GATE": "0"})',
                'subprocess.run(["git", "commit", "--no-verify"])',
                'subprocess.run("git push --no-verify", shell=True)',
                'subprocess.run(["task"], env={"AGENT_DO_HYGIENE": "0"})',
                'from subprocess import run as launch\nlaunch(["git", "push", "--no-verify"])',
                'import os as system\nsystem.environ["AGENT_DO_HYGIENE"] = "0"',
                'os.system("env AGENT_DO_HYGIENE=0 task")',
            ],
            "build.js": [
                'process.env.AGENT_DO_HYGIENE = "0";',
                'process.env["AGENT_DO_PROSE_LINT"] = "0";',
                'child_process.execSync("git commit --no-verify");',
                'spawn("git", ["push", "--no-verify"]);',
                'execFile("task", [], {env: {AGENT_DO_HYGIENE: "0"}});',
            ],
            "build.ts": ['process.env.AGENT_DO_DESIGN_STOP_GATE = "0";'],
            "build.rs": [
                'std::env::set_var("AGENT_DO_HYGIENE", "0");',
                'Command::new("task").env("AGENT_DO_HYGIENE", "0").status();',
                'Command::new("git").args(["commit", "--no-verify"]).status();',
                'Command::new("git").arg("push").arg("--no-verify").status();',
            ],
            "build.go": [
                'os.Setenv("AGENT_DO_HYGIENE", "0")',
                'exec.Command("git", "push", "--no-verify").Run()',
            ],
            "build.sh": [
                'export AGENT_DO_HYGIENE=0',
                'env AGENT_DO_PROSE_LINT="0" task',
                'echo ready; git commit --no-verify',
                'task && AGENT_DO_DESIGN_STOP_GATE=0 next',
            ],
            "Makefile": ['build:\n\t@git commit --no-verify'],
            ".github/workflows/ci.yml": [
                'env:\n  AGENT_DO_HYGIENE: "0" # disabled',
                'steps:\n  - run: |\n      git push --no-verify',
                'steps:\n  - run: "AGENT_DO_HYGIENE=0 task"',
            ],
        }
        for path, examples in cases.items():
            for text in examples:
                with self.subTest(path=path, text=text):
                    self.assertIn("gate-bypass-in-repo", self.ids(text, path))

    def test_gate_bypass_prose_comments_and_reads_are_not_execution(self):
        cases = {
            "help.py": [
                '"""Respects AGENT_DO_PROSE_LINT=0 opt-out.\nNever run git commit --no-verify.\n"""',
                'messages = ["AGENT_DO_PROSE_LINT=0 disables this advisory hook."]',
                'print("emergency bypass AGENT_DO_HYGIENE=0; checks were not run.", file=sys.stderr)',
                '# Never run git commit --no-verify\nvalue = os.environ.get("AGENT_DO_HYGIENE")',
                'subprocess.run(["echo", "git commit --no-verify"])',
                'subprocess.run(["git", "commit", "--", "--no-verify"])',
                'os.environ["AGENT_DO_HYGIENE"] = "1"',
            ],
            "help.js": [
                '// process.env.AGENT_DO_HYGIENE = "0";\nconsole.log("git commit --no-verify");',
                '/* spawn("git", ["commit", "--no-verify"]) */',
                'const value = process.env.AGENT_DO_HYGIENE;',
                'console.log("exec ( ignored");',
                'spawn("echo", ["git", "commit", "--no-verify"]);',
            ],
            "help.rs": [
                '// Command::new("git").args(["commit", "--no-verify"]);',
                'println!("AGENT_DO_HYGIENE=0");',
                'std::env::var("AGENT_DO_HYGIENE");',
            ],
            "help.go": [
                'fmt.Println("git push --no-verify")',
                'os.Getenv("AGENT_DO_HYGIENE")',
            ],
            "help.sh": [
                '# Never run git commit --no-verify',
                'echo "AGENT_DO_HYGIENE=0 disables the gate"',
                'printf "%s" "git commit --no-verify"',
                'echo ";" git commit --no-verify',
                '"AGENT_DO_HYGIENE=0"',
                'git commit -- --no-verify',
            ],
            ".github/workflows/ci.yml": [
                '# run: git push --no-verify',
                'name: git commit --no-verify',
                'run: echo "AGENT_DO_HYGIENE=0"',
            ],
        }
        for path, examples in cases.items():
            for text in examples:
                with self.subTest(path=path, text=text):
                    self.assertNotIn("gate-bypass-in-repo", self.ids(text, path))

    def test_source_residue_and_added_lines(self):
        for text in (
            "// ... existing code ...",
            "# ... rest of code remains the same ...",
            "// rest of implementation unchanged",
            "# Added for mn-abcdef",
            "// Fix for ticket mn-123abc",
        ):
            self.assertIn("narrated-ticket-or-elision-comment", self.ids(text))
        for text in (
            "# TODO: implement cache",
            "# FIXME: implement",
            "pass  # placeholder",
            "pass # TODO",
        ):
            self.assertIn("unfinished-placeholder-stub", self.ids(text))
            self.assertEqual(self.ids(text, "tests/test_input.py"), set())
        self.assertEqual(self.ids("pass # TODO\nvalue = 1", added={2}), set())
        self.assertIn(
            "unfinished-placeholder-stub", self.ids("pass # TODO\nvalue = 1", added={1})
        )

    def test_shell_interpolation_positive_and_negative(self):
        for text in (
            "python3 -c \"print('$VALUE')\"",
            'node -e "console.log(${VALUE})"',
            'python - <<EOF\nprint("$VALUE")\nEOF\n',
            'cat <<EOF | python3\nprint("$VALUE")\nEOF\n',
        ):
            self.assertIn(
                "unquoted-inline-code-interpolation", self.ids(text, "bin/run.sh")
            )
        for text in (
            "python3 -c 'print(\"$VALUE\")'",
            'node -e "console.log(42)"',
            "python3 -c \"print('\\$VALUE')\"",
            "python3 - <<'EOF'\nprint('$VALUE')\nEOF\n",
            "python3 - <<EOF\nprint(42)\nEOF\n",
            "cat <<EOF\n$VALUE\nEOF\n",
        ):
            self.assertNotIn(
                "unquoted-inline-code-interpolation", self.ids(text, "bin/run.sh")
            )

    def test_tls(self):
        for text in (
            "requests.get(url, verify=False)",
            "context.verify_mode = ssl.CERT_NONE",
            "NODE_TLS_REJECT_UNAUTHORIZED='0'",
            "curl -k https://example.org",
            "curl --insecure https://example.org",
        ):
            self.assertIn("tls-verification-disabled", self.ids(text))
            self.assertNotIn(
                "tls-verification-disabled", self.ids(text, "tests/test_tls.py")
            )

    def test_waivers_visible_and_reasoned(self):
        for directive in (
            "# hygiene-allow: private-network-ip -- Classification fixture.",
            "// hygiene-allow: private-network-ip -- Classification fixture.",
            "/* hygiene-allow: private-network-ip -- Classification fixture. */",
            "<!-- hygiene-allow: private-network-ip -- Classification fixture. -->",
            "# hygiene-allow-file: private-network-ip -- Classification fixture.",
        ):
            text = directive + "\nendpoint = '10.1.2.3'\n"
            remaining, waivers = rules.apply_waivers(
                rules.scan_text("app.py", text, fixture_profile()),
                text,
                fixture_profile(),
            )
            self.assertEqual(remaining, [])
            self.assertEqual(len(waivers), 1)
            self.assertEqual(waivers[0]["rule"], "private-network-ip")
        for directive in (
            "# hygiene-allow: private-network-ip -- short",
            "# hygiene-allow: -- Missing rule here",
            "hygiene-allow: private-network-ip -- Not a comment directive",
            'text = "# hygiene-allow: private-network-ip -- Quoted example directive"',
            '"""\n# hygiene-allow-file: private-network-ip -- Docstring example directive\n"""',
        ):
            text = directive + "\nendpoint = '10.1.2.3'"
            remaining, waivers = rules.apply_waivers(
                rules.scan_text("app.py", text, fixture_profile()),
                text,
                fixture_profile(),
            )
            self.assertTrue(remaining)
            self.assertFalse(waivers)
        profile = fixture_profile()
        profile["waivers"] = [
            {
                "rule": "private-network-ip",
                "path": "tests/*",
                "reason": "Classification fixture",
            }
        ]
        remaining, waivers = rules.apply_waivers(
            rules.scan_text("tests/input.py", "10.1.2.3", profile), "10.1.2.3", profile
        )
        self.assertFalse(remaining)
        self.assertEqual(waivers[0]["scope"], "repo")

    def test_file_waivers_have_a_ten_line_boundary(self):
        for padding, waived in ((9, True), (10, False)):
            text = (
                "\n" * padding
                + "# hygiene-allow-file: private-network-ip -- Classification fixture.\n\n10.1.2.3\n"
            )
            remaining, waivers = rules.apply_waivers(
                rules.scan_text("app.py", text, fixture_profile()),
                text,
                fixture_profile(),
            )
            self.assertEqual(bool(waivers), waived)
            self.assertEqual(bool(remaining), not waived)

    def test_identity(self):
        self.assertEqual(
            rules.scan_identity(
                "abc",
                "fixture@users.noreply.github.com",
                "fixture@users.noreply.github.com",
                fixture_profile(),
            ),
            [],
        )
        self.assertEqual(
            len(
                rules.scan_identity(
                    "abc",
                    "fixture@example.invalid",
                    "fixture@users.noreply.github.com",
                    fixture_profile(),
                )
            ),
            1,
        )
        profile = fixture_profile()
        profile["public_emails"] = ["fixture@example.invalid"]
        self.assertFalse(
            rules.scan_identity(
                "abc", "fixture@example.invalid", "fixture@example.invalid", profile
            )
        )
        self.assertFalse(
            rules.scan_identity(
                "abc",
                "fixture@example.invalid",
                "fixture@example.invalid",
                fixture_profile("private"),
            )
        )

    def test_document_masking(self):
        text = "[valid](src/app.py#L10)\n[bad](absent.py)\n```md\n[example](missing)\n```\n~~~\n[example](also-missing)\n~~~\n<!-- [hidden](gone) -->\n[web](https://example.org)\n[mail](mailto:a@example.org)\n[chat](conversation://123)\n[local](#heading)\n[pattern](docs/*.md)\n[template](<path>)\n"
        hits = rules.scan_docs("README.md", text, lambda p, t: t == "src/app.py")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["line"], 2)


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hygiene-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "AGENT_DO_HOME": str(self.home / ".agent-do"),
            "AGENT_DO_HYGIENE_CONFIG": str(self.home / "hygiene.yaml"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig"),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Fixture Author",
            "GIT_COMMITTER_NAME": "Fixture Author",
            "GIT_AUTHOR_EMAIL": "fixture@users.noreply.github.com",
            "GIT_COMMITTER_EMAIL": "fixture@users.noreply.github.com",
        }
        for key in list(self.env):
            if (
                key.startswith(
                    (
                        "GIT_DIR",
                        "GIT_WORK_TREE",
                        "GIT_INDEX_FILE",
                        "GIT_CONFIG_COUNT",
                        "GIT_CONFIG_KEY_",
                        "GIT_CONFIG_VALUE_",
                    )
                )
                or key == "AGENT_DO_HYGIENE"
            ):
                self.env.pop(key)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture Author")
        self.git("config", "user.email", "fixture@users.noreply.github.com")
        self.git("config", "commit.gpgsign", "false")
        self.write(".gitignore", ".dev/\n")
        self.write(".hygiene.yaml", "visibility: public\nwaivers: []\n")
        self.commit("Initial fixture")

    def command(self, args, input=None, env=None, cwd=None):
        return subprocess.run(
            args,
            cwd=cwd or self.repo,
            env=env or self.env,
            input=input,
            capture_output=True,
            text=True,
        )

    def git(self, *args, ok=True, env=None):
        result = self.command(["git", *args], env=env)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def write(self, path, text):
        destination = self.repo / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
        return destination

    def commit(self, message="Fixture commit", env=None):
        self.git("add", "--all")
        return self.git("commit", "-qm", message, env=env)

    def cli(self, *args, code=None, input=None, env=None, dispatcher=False):
        command = (
            [str(ROOT / "agent-do"), "hygiene"]
            if dispatcher
            else [sys.executable, str(TOOL)]
        )
        result = self.command(command + list(args) + ["--json"], input=input, env=env)
        if code is not None:
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout), result

    def test_profile_init_and_precedence(self):
        result, _ = self.cli(
            "init",
            "--org-token",
            "FixtureOrg",
            "--rig-token",
            "fixture-node",
            "--public-email",
            "dev@example.invalid",
            "--write-repo",
            code=0,
        )
        path = Path(result["config"])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        config = json.loads(path.read_text())
        self.assertEqual(config["org_tokens"], ["FixtureOrg"])
        self.assertNotIn("discovered", config)
        self.cli("init", "--org-token", "SecondOrg", code=0)
        self.assertEqual(
            json.loads(path.read_text())["org_tokens"], ["FixtureOrg", "SecondOrg"]
        )
        self.assertEqual(
            self.cli("lint", "--private", code=0)[0]["visibility"], "private"
        )
        self.write(".hygiene.yaml", "{}")
        self.write(".manna/config.yaml", "git_tracked: false\n")
        self.assertEqual(self.cli("lint", code=0)[0]["visibility_source"], "manna")
        self.write(".manna/config.yaml", "git_tracked: true\n")
        self.git("remote", "add", "origin", "git@github.com:FixtureOrg/repo.git")
        cache = self.home / ".agent-do/hygiene/repo-visibility.json"
        cache.parent.mkdir(parents=True)
        cache.write_text(json.dumps({"github.com/fixtureorg/repo": "public"}))
        self.assertEqual(self.cli("lint", code=0)[0]["visibility_source"], "cache")
        cache.write_text("{}")
        self.assertEqual(self.cli("lint", code=0)[0]["visibility"], "private")

    def test_portable_yaml(self):
        text = "visibility: public\norg_tokens:\n  - FixtureOrg\nwaivers:\n  - rule: private-network-ip\n    path: tests/*\n    reason: Synthetic network fixture\nsettings:\n  active: true\n"
        expected = {
            "visibility": "public",
            "org_tokens": ["FixtureOrg"],
            "waivers": [
                {
                    "rule": "private-network-ip",
                    "path": "tests/*",
                    "reason": "Synthetic network fixture",
                }
            ],
            "settings": {"active": True},
        }
        self.assertEqual(policy.minimal_yaml(text), expected)
        path = self.base / "config.yaml"
        path.write_text(text)
        self.assertEqual(policy.load_config(path), expected)
        with patch.dict(sys.modules, {"yaml": None}):
            self.assertEqual(policy.load_config(path), expected)
        self.assertEqual(
            policy.minimal_yaml(
                "waivers: [{rule: private-network-ip, path: 'tests/*', reason: Synthetic fixture}]"
            ),
            {
                "waivers": [
                    {
                        "rule": "private-network-ip",
                        "path": "tests/*",
                        "reason": "Synthetic fixture",
                    }
                ]
            },
        )
        path.write_text("waivers: invalid")
        with self.assertRaises(ValueError):
            policy.load_config(path)

    def test_host_discovery(self):
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(policy.getpass, "getuser", return_value="synthetic-user"),
            patch.object(
                policy.socket, "gethostname", return_value="synthetic-host.local"
            ),
        ):
            profile = policy.resolve(self.repo)
        self.assertIn("/home/synthetic-user/", profile["deny_paths"])
        self.assertIn("synthetic-host", profile["rig_tokens"])

    def test_staged_blobs_are_not_worktree_content(self):
        secret = "ghp_" + "A" * 36
        self.write("src/app.py", "token = '" + secret + "'\n")
        self.git("add", "src/app.py")
        self.write("src/app.py", "token = None\n")
        result, _ = self.cli("lint", "--staged", code=1)
        self.assertEqual(result["checked_files"], 1)
        self.assertIn("secret-literal", {x["rule"] for x in result["findings"]})
        self.assertNotIn(secret, json.dumps(result))
        self.git("add", "src/app.py")
        self.write("src/app.py", secret)
        self.cli("lint", "--staged", code=0)

    def test_unstaged_policy_cannot_waive_staged_findings(self):
        self.write("app.py", "endpoint = '10.1.2.3'\n")
        self.git("add", "app.py")
        self.write(".hygiene.yaml", "visibility: private\n")
        self.cli("lint", "--staged", code=1)
        self.git("add", ".hygiene.yaml")
        self.cli("lint", "--staged", code=0)

    def test_audit_does_not_omit_missing_index_blob(self):
        self.write("app.py", "ghp_" + "Z" * 36)
        self.commit()
        (self.repo / "app.py").unlink()
        result, _ = self.cli("audit", code=1)
        self.assertEqual(result["checked_files"], 3)
        self.assertEqual(result["findings"][0]["rule"], "secret-literal")

    def test_incremental_code_slop(self):
        self.write("src/app.py", "pass # TODO\nvalue = 1\n")
        self.commit()
        self.write("src/app.py", "pass # TODO\nvalue = 2\n")
        self.git("add", "src/app.py")
        self.cli("lint", "--staged", code=0)
        self.cli("lint", "src/app.py", code=1)

    def test_default_and_audit_denominators(self):
        self.write("tracked.py", "value = 1\n")
        self.commit()
        self.write("scratch_new.py", "x = 1\n")
        self.write(".dev/local.bak", "local")
        result, _ = self.cli("lint", code=1)
        self.assertEqual(result["checked_files"], 1)
        result, _ = self.cli("audit", code=1)
        self.assertEqual(result["checked_files"], 4)
        self.assertEqual(result["total_findings"], 1)
        self.assertEqual(sum(result["summary_by_category"].values()), 1)
        self.assertTrue(result["success"])
        self.assertFalse(result["clean"])

    def test_turn_manifest_is_session_scoped(self):
        self.write("src/app.py", "value = 1\n")
        self.write("docs/guide.md", "[source](../src/app.py)\n")
        self.commit()
        self.write("sibling.bak", "not this turn")
        self.write("src/app.py", "value = 2\n")
        manifest = self.base / "turn.json"
        manifest.write_text(
            json.dumps(
                {
                    "touched": ["src/app.py"],
                    "created_untracked": [],
                    "deleted_or_moved": [],
                }
            )
        )
        result, _ = self.cli("lint", "--turn-manifest", str(manifest), code=0)
        self.assertEqual(result["checked_files"], 1)
        self.git("rm", "-f", "src/app.py")
        manifest.write_text(
            json.dumps(
                {
                    "touched": [],
                    "created_untracked": [],
                    "deleted_or_moved": ["src/app.py"],
                }
            )
        )
        result, _ = self.cli("lint", "--turn-manifest", str(manifest), code=1)
        self.assertEqual(result["checked_docs"], 1)
        self.assertEqual(result["findings"][0]["rule"], "broken-doc-reference")

    def test_turn_manifest_baseline_validation_and_missing_commit(self):
        self.write("src/app.py", "# TODO: implement\n")
        self.commit()
        manifest = self.base / "turn.json"
        body = {"touched": ["src/app.py"], "created_untracked": [], "deleted_or_moved": []}
        for baseline in (False, 42, [], {}):
            with self.subTest(baseline=baseline):
                manifest.write_text(json.dumps({**body, "baseline_head": baseline}))
                result, _ = self.cli("lint", "--turn-manifest", str(manifest), code=2)
                self.assertIn("baseline_head", str(result["errors"]))
        for baseline in (None, "missing-turn-start-ref"):
            with self.subTest(baseline=baseline):
                manifest.write_text(json.dumps({**body, "baseline_head": baseline}))
                result, _ = self.cli("lint", "--turn-manifest", str(manifest), code=1)
                self.assertEqual(result["checked_files"], 1)
                self.assertIn("unfinished-placeholder-stub", {hit["rule"] for hit in result["findings"]})
        # Legacy producers omit baseline_head and retain their HEAD comparison.
        manifest.write_text(json.dumps(body))
        result, _ = self.cli("lint", "--turn-manifest", str(manifest), code=0)
        self.assertEqual(result["checked_files"], 0)

    def test_staged_conflicts_and_gate_bypasses_use_index(self):
        conflict = "\n".join(("<" * 7 + " HEAD", "ours", "=" * 7, "theirs", ">" * 7 + " branch"))
        self.write("src/app.py", conflict)
        self.write(".github/workflows/ci.yml", "steps:\n  - run: git commit --no-verify\n")
        self.git("add", "src/app.py", ".github/workflows/ci.yml")
        self.write("src/app.py", "value = 1\n")
        self.write(".github/workflows/ci.yml", "steps: []\n")
        result, _ = self.cli("lint", "--staged", code=1)
        self.assertEqual(
            {hit["rule"] for hit in result["findings"]},
            {"unresolved-merge-conflict", "gate-bypass-in-repo"},
        )

    def test_staged_deletion_uses_index_doc_targets(self):
        self.write("target.txt", "target")
        self.write("README.md", "[target](target.txt#L10)\n")
        self.commit()
        self.git("rm", "--cached", "target.txt")
        self.assertTrue((self.repo / "target.txt").exists())
        result, _ = self.cli("lint", "--staged", code=1)
        self.assertEqual(result["checked_docs"], 1)
        self.assertEqual(result["findings"][0]["rule"], "broken-doc-reference")
        self.write("README.md", "No links now.\n")
        self.cli("lint", "--staged", code=1)

    def test_doc_scope_and_outside_target(self):
        self.write("docs/guide.md", "[escape](../../outside.txt)\n")
        (self.base / "outside.txt").write_text("outside")
        result, _ = self.cli("lint", "docs/guide.md", code=1)
        self.assertEqual(result["checked_docs"], 1)
        self.cli("lint", str(self.base / "outside.txt"), code=2)

    def test_unpushed_catches_removed_secret_and_messages(self):
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.write("src/app.py", "ghp_" + "A" * 36)
        self.commit("Introduce fixture")
        self.write("src/app.py", "value = 1")
        self.commit("Remove fixture")
        result, _ = self.cli(
            "lint", "--unpushed", "--rev-range", base + "..HEAD", code=1
        )
        self.assertEqual(result["checked_commits"], 2)
        self.assertIn("secret-literal", {x["rule"] for x in result["findings"]})
        result, _ = self.cli("audit", "--history", "--max-commits", "1", code=0)
        self.assertEqual(result["checked_commits"], 1)
        self.write("src/next.py", "value = 2")
        self.commit(
            "ghp_" + "B" * 36,
            env={**self.env, "GIT_COMMITTER_EMAIL": "private@example.invalid"},
        )
        result, _ = self.cli("lint", "--unpushed", code=1)
        self.assertIn("public-git-identity", {x["rule"] for x in result["findings"]})
        self.assertTrue(
            any(
                x["category"] == "history" and x["rule"] == "secret-literal"
                for x in result["findings"]
            )
        )

    def test_history_public_workflow_paths(self):
        self.write(".handoff/work.md", "fixture")
        self.commit()
        result, _ = self.cli("lint", "--unpushed", code=1)
        self.assertIn(
            "public-workflow-tracking", {x["rule"] for x in result["findings"]}
        )
        self.cli("lint", "--unpushed", "--private", code=0)

    def test_guard_chain_install_remove_and_enforcement(self):
        hook_dir = self.repo / ".git/hooks"
        original = "#!/bin/sh\n# >>> agent-do coord guard >>>\nprintf 'coord\\n' >> hook-receipt\n# <<< agent-do coord guard <<<\n# >>> agent-do deai guard >>>\nprintf 'deai\\n' >> hook-receipt\n# <<< agent-do deai guard <<<\nexit 0\n"
        for name in ("pre-commit", "pre-push"):
            (hook_dir / name).write_text(original)
        self.cli("guard", "install", code=0, dispatcher=True)
        content = (hook_dir / "pre-commit").read_text()
        self.cli("guard", "install", code=0)
        self.assertEqual(content, (hook_dir / "pre-commit").read_text())
        self.write("safe.py", "value = 1")
        self.commit()
        self.assertEqual((self.repo / "hook-receipt").read_text(), "coord\ndeai\n")
        self.write("bad.py", "ghp_" + "C" * 36)
        self.git("add", "bad.py")
        self.assertNotEqual(
            self.git("commit", "-qm", "Blocked fixture", ok=False).returncode, 0
        )
        self.assertEqual((self.repo / "hook-receipt").read_text(), "coord\ndeai\n")
        bypass = self.git(
            "commit",
            "-qm",
            "Bypassed fixture",
            env={**self.env, "AGENT_DO_HYGIENE": "0"},
        )
        self.assertIn("emergency bypass", bypass.stderr)
        status, _ = self.cli("guard", "status", code=0)
        self.assertTrue(all(x["installed"] for x in status["hooks"]))
        self.cli("guard", "remove", code=0)
        for name in ("pre-commit", "pre-push"):
            self.assertEqual((hook_dir / name).read_text(), original)

    def test_bare_remote_push_and_stdin_chaining(self):
        remote = self.base / "remote.git"
        self.git("init", "--bare", "-q", str(remote))
        self.git("remote", "add", "origin", str(remote))
        hook = self.repo / ".git/hooks/pre-push"
        hook.write_text(
            '#!/bin/sh\ncat > push-input\nprintf "%s\\n" "$@" > push-args\n'
        )
        self.cli("guard", "install", code=0)
        self.git("push", "-q", "-u", "origin", "HEAD:refs/heads/main")
        lines = (self.repo / "push-input").read_text().split()
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[2], "refs/heads/main")
        self.assertEqual(
            (self.repo / "push-args").read_text().splitlines()[0], "origin"
        )
        self.cli("lint", "--unpushed", code=0)
        self.cli("guard", "remove", "--hook", "pre-commit", code=0)
        self.write("src/app.py", "ghp_" + "D" * 36)
        self.commit()
        self.write("src/app.py", "value = 1")
        self.commit()
        pushed = self.git("push", "origin", "HEAD:refs/heads/main", ok=False)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("secret-literal", pushed.stdout)
        self.cli("guard", "remove", code=0)
        self.assertEqual(
            hook.read_text(),
            '#!/bin/sh\ncat > push-input\nprintf "%s\\n" "$@" > push-args\n',
        )

    def widget_fixture(self, waiver=""):
        self.write("tools/agent-widget/README.md", "# Widget\n1 widget surface.\n")
        self.write("tools/agent-widget/surfaces/alpha.py", "value = 1\n")
        self.write(
            "tools/agent-widget/widget.py",
            'import argparse\nparser = argparse.ArgumentParser(description="1 widget surface")\n',
        )
        self.write("ARCHITECTURE.md", "`agent-widget` provides 1 widget surface.\n")
        self.write(
            "CLAUDE.md",
            "# Guide\n"
            + waiver
            + "## agent-widget\nThe widget tool renders previews.\n",
        )
        self.write(
            "CHANGELOG.md",
            "# Changelog\n## Unreleased\nThe widget tool renders previews.\n",
        )
        self.commit()
        return self.git("rev-parse", "HEAD").stdout.strip()

    def expand_widget(self):
        self.write("tools/agent-widget/surfaces/beta.py", "value = 2\n")
        self.write("tools/agent-widget/README.md", "# Widget\n2 widget surfaces.\n")
        self.commit("Second surface")
        self.write("tools/agent-widget/surfaces/gamma.py", "value = 3\n")
        self.write("tools/agent-widget/README.md", "# Widget\n3 widget surfaces.\n")
        self.commit("Third surface")

    def test_branch_horizon_blocks_bare_remote_push_and_accepts_reviewed_docs(self):
        base = self.widget_fixture()
        remote = self.base / "remote.git"
        self.git("init", "--bare", "-q", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-qu", "origin", "HEAD:refs/heads/main")
        self.git("push", "-q", "origin", "HEAD:refs/heads/temp-branch")
        self.expand_widget()
        expected = {
            "cross-doc-contradiction",
            "cli-help-doc-drift",
            "stale-coupled-doc",
        }
        for extra in (
            (),
            ("--rev-range", base + "..HEAD"),
            ("--rev-range", base + "...HEAD"),
        ):
            with self.subTest(extra=extra):
                report, _ = self.cli("lint", "--unpushed", *extra, code=1)
                self.assertTrue(expected <= {h["rule"] for h in report["findings"]})
                self.assertEqual(report["checked_commits"], 2)
                self.assertEqual(report["checked_docs"], 4)
        self.cli("guard", "install", code=0)
        blocked = self.git("push", "origin", "HEAD:refs/heads/main", ok=False)
        self.assertNotEqual(blocked.returncode, 0)
        for rule in expected:
            self.assertIn(rule, blocked.stdout + blocked.stderr)
        self.assertEqual(self.git("rev-parse", "origin/main").stdout.strip(), base)
        # A deletion has no outgoing tree, even with a stale local HEAD.
        self.git("push", "-q", "origin", ":refs/heads/temp-branch")
        self.write("ARCHITECTURE.md", "`agent-widget` provides 3 widget surfaces.\n")
        self.write(
            "tools/agent-widget/widget.py",
            'import argparse\nparser = argparse.ArgumentParser(description="3 widget surfaces")\n',
        )
        self.write(
            "CLAUDE.md",
            "# Guide\n## agent-widget\n"
            "<!-- hygiene-allow: stale-coupled-doc -- Qualitative summary remains accurate. -->\n"
            "The widget tool renders previews.\n",
        )
        self.write(
            "CHANGELOG.md",
            "# Changelog\n## Unreleased\nThe widget tool provides 3 widget surfaces.\n",
        )
        self.commit("Review coupled summaries")
        self.cli("lint", "--unpushed", code=0)
        self.git("push", "-q", "origin", "HEAD:refs/heads/main")

    def test_snapshot_cli_and_declarative_inventory_waivers(self):
        self.write(
            ".hygiene.yaml",
            "visibility: public\ninventories:\n"
            "  - name: widgets\n    kind: json_keys\n    source: config/widgets.json\n"
            "    entity: widget\n    nouns: [surfaces]\n",
        )
        self.write("config/widgets.json", '{"alpha": {}, "beta": {}, "gamma": {}}')
        self.write("tools/agent-widget/README.md", "# Widget\n3 widget surfaces.\n")
        cli_path = "tools/agent-widget/widget.py"
        stale = (
            "import argparse\n"
            "# hygiene-allow: cli-help-doc-drift -- Intentional historical help fixture.\n"
            'parser = argparse.ArgumentParser(description="1 widget surface")\n'
        )
        self.write(cli_path, stale)
        self.git("add", ".")
        # Poison every working-tree input. Staged reads must use the index.
        self.write(cli_path, stale.replace("# hygiene-allow:", "# example:"))
        self.write("config/widgets.json", '{"alpha": {}}')
        self.write(".hygiene.yaml", "visibility: public\n")
        report, _ = self.cli("lint", "--staged", code=0)
        self.assertEqual(
            [(w["path"], w["rule"]) for w in report["waivers"]],
            [(cli_path, "cli-help-doc-drift")],
        )
        self.git("commit", "-qm", "Snapshot fixture")
        report, _ = self.cli("lint", "--unpushed", code=0)
        self.assertEqual(
            [(w["path"], w["rule"]) for w in report["waivers"]],
            [(cli_path, "cli-help-doc-drift")],
        )
        self.assertEqual(report["findings"], [])
        # A README directive cannot waive a CLI finding at the same line number.
        self.write(
            "tools/agent-widget/README.md",
            "# Widget\n"
            "<!-- hygiene-allow: cli-help-doc-drift -- Wrong source attribution fixture. -->\n"
            "3 widget surfaces.\n",
        )
        self.git("add", cli_path, "tools/agent-widget/README.md")
        report, _ = self.cli("lint", "--staged", code=1)
        self.assertEqual(
            sum(h["rule"] == "cli-help-doc-drift" for h in report["findings"]), 1
        )
        self.assertEqual(report["waivers"], [])

    def test_outgoing_refs_use_their_own_tree_and_record_coupling_waivers(self):
        waiver = "<!-- hygiene-allow: stale-coupled-doc -- Qualitative summary remains accurate. -->\n"
        base = self.widget_fixture(waiver)
        self.write(
            ".hygiene.yaml",
            "visibility: public\nwaivers:\n"
            "  - rule: stale-coupled-doc\n    path: CHANGELOG.md\n"
            "    reason: Release note belongs to the coordinated release.\n",
        )
        self.commit()
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.expand_widget()
        self.write("ARCHITECTURE.md", "`agent-widget` provides 3 widget surfaces.\n")
        self.write(
            "tools/agent-widget/widget.py",
            'import argparse\nparser = argparse.ArgumentParser(description="3 widget surfaces")\n',
        )
        self.commit()
        target = self.git("rev-parse", "HEAD").stdout.strip()
        self.write(".hygiene.yaml", "visibility: public\n")
        self.write("ARCHITECTURE.md", "`agent-widget` provides 8 widget surfaces.\n")
        self.commit("Different local HEAD")
        refs = (
            f"refs/heads/a {target} refs/heads/a {base}\n"
            f"refs/heads/b {target} refs/heads/b {base}\n"
        )
        report, _ = self.cli("guard", "check", "--hook", "pre-push", input=refs, code=0)
        self.assertEqual(report["checked_docs"], 4)
        self.assertEqual(
            {(w["path"], w["scope"]) for w in report["waivers"]},
            {("CLAUDE.md", "inline"), ("CHANGELOG.md", "repo")},
        )
        self.assertEqual(len(report["waivers"]), 2)
        self.cli("lint", "--unpushed", code=1)

    def test_new_branch_uses_local_remote_base_and_unborn_has_no_docs(self):
        base = self.widget_fixture()
        self.git("update-ref", "refs/remotes/origin/main", base)
        self.expand_widget()
        target = self.git("rev-parse", "HEAD").stdout.strip()
        for ref_lines in (None, f"refs/heads/new {target} refs/heads/new {'0' * 40}\n"):
            if ref_lines is None:
                report, _ = self.cli("lint", "--unpushed", code=1)
            else:
                report, _ = self.cli(
                    "guard", "check", "--hook", "pre-push", input=ref_lines, code=1
                )
            self.assertEqual(report["checked_commits"], 2)
            self.assertIn("stale-coupled-doc", {h["rule"] for h in report["findings"]})
        unborn = self.base / "unborn"
        self.git("init", "-q", str(unborn))
        result = self.command(
            [sys.executable, "-S", str(TOOL), "lint", "--unpushed", "--json"],
            cwd=unborn,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["checked_docs"], 0)
        self.assertEqual(report["checked_commits"], 0)

    def test_structural_additions_and_cli_edits_trigger_docs_without_deletions(self):
        self.widget_fixture()
        self.write("tools/agent-widget/surfaces/beta.py", "value = 2\n")
        for mode in ((), ("--staged",)):
            if mode:
                self.git("add", "tools/agent-widget/surfaces/beta.py")
            report, _ = self.cli("lint", *mode, code=1)
            self.assertGreater(report["checked_docs"], 0)
            self.assertIn(
                "stale-doc-inventory", {h["rule"] for h in report["findings"]}
            )
        self.write(
            "tools/agent-widget/widget.py",
            'import argparse\nparser = argparse.ArgumentParser(description="7 widget surfaces")\n',
        )
        manifest = self.base / "turn.json"
        manifest.write_text(
            json.dumps(
                {
                    "touched": ["tools/agent-widget/widget.py"],
                    "created_untracked": [],
                    "deleted_or_moved": [],
                }
            )
        )
        report, _ = self.cli("lint", "--turn-manifest", str(manifest), code=1)
        self.assertIn("cli-help-doc-drift", {h["rule"] for h in report["findings"]})

    def test_hook_custom_path_and_linked_worktree(self):
        self.git("config", "core.hooksPath", ".custom-hooks")
        self.cli("guard", "install", code=0)
        self.assertTrue((self.repo / ".custom-hooks/pre-push").exists())
        self.cli("guard", "remove", code=0)
        self.git("config", "--unset", "core.hooksPath")
        worktree = self.base / "linked"
        self.git("worktree", "add", "-q", "-b", "fixture-linked", str(worktree))
        result = self.command(
            [sys.executable, str(TOOL), "guard", "install", "--json"], cwd=worktree
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.repo / ".git/hooks/pre-commit").exists())

    def test_malformed_hook_and_pre_push_fail_closed(self):
        hooks = self.repo / ".git/hooks"
        (hooks / "pre-push").write_text("#!/usr/bin/env python3\nprint('fixture')\n")
        self.cli("guard", "install", code=2)
        self.assertFalse((hooks / "pre-commit").exists())
        self.cli(
            "guard", "check", "--hook", "pre-push", input="invalid ref input\n", code=2
        )
        self.cli("guard", "check", "--hook", "pre-push", input="", code=0)

    def test_stdlib_only_cli(self):
        result = self.command(
            [sys.executable, "-S", str(TOOL), "lint", "--staged", "--json"]
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["clean"])

    def test_usage_and_runtime_errors(self):
        self.cli("lint", "--rev-range", "HEAD~1..HEAD", code=2)
        self.cli("audit", "--history", "--max-commits", "0", code=2)
        self.write(".hygiene.yaml", "visibility: invalid\n")
        self.cli("lint", code=2)
        self.write(".hygiene.yaml", 'doc_facts:\n  - path: "README.md"\n')
        self.cli("lint", code=2)

    def test_evergreen_timeless_present_tense_and_historical_exemptions(self):
        violations = (
            "Holy Ghostty now supports Factory Droid and Sourcegraph Amp.",
            "The adapters `coord touch` and `coord interrupts` now accept JSON stdin.",
            "As of v1.1.0, seven CLI harnesses run in one workspace.",
            "New in 2.1: transparent Glass HUD.",
            "It dispatches newly supported CLI workers.",
            "The Workspace view (formerly Archive mode) indexes transcripts.",
            "Previously, only four coding harnesses were supported.",
        )
        for sentence in violations:
            with self.subTest(sentence=sentence):
                hits = rules.scan_docs("README.md", sentence + "\n", lambda *_: True)
                self.assertEqual(
                    [h["rule"] for h in hits], ["changelog-voice-in-evergreen-doc"]
                )
                self.assertEqual(
                    rules.scan_docs("CHANGELOG.md", sentence + "\n", lambda *_: True),
                    [],
                )
                self.assertEqual(
                    rules.scan_docs(
                        "docs/adr/0001-record.md", sentence + "\n", lambda *_: True
                    ),
                    [],
                )
                self.assertEqual(
                    rules.scan_docs(
                        "docs/2026-12-19-notes.md", sentence + "\n", lambda *_: True
                    ),
                    [],
                )

        clean_evergreen = (
            "Holy Ghostty supports Factory Droid, Cursor CLI, and Sourcegraph Amp.\n"
            "Now run `./install.sh --yes --register-hooks` to register hooks.\n"
            "The v1.0 baseline requires Ghostty 1.4.0 and OpenCode 2.0.0 or later.\n"
            "Explicitly reassessing newly added unfinished items keeps waves coherent.\n"
            "```markdown\nIt now supports everything inside fenced examples.\n```\n"
            "> Quoted user feedback: it now supports Droid!\n"
            "Inline code `now supports` is ignored.\n"
        )
        self.assertEqual(
            rules.scan_docs("README.md", clean_evergreen, lambda *_: True), []
        )

        waived = (
            "<!-- hygiene-allow: changelog-voice-in-evergreen-doc -- "
            "Intentional historical contrast in migration note. -->\n"
            "The router now uses the unified environment.\n"
        )
        remaining, honored = rules.apply_waivers(
            rules.scan_docs("docs/guide.md", waived, lambda *_: True),
            waived,
            fixture_profile(),
        )
        self.assertEqual(remaining, [])
        self.assertEqual(len(honored), 1)

    def test_stale_doc_inventory_auto_triggers_on_registry_and_hook_changes(self):
        self.write(
            "lib/runtimes.json",
            json.dumps(
                {
                    "contract": "agent-do-runtimes/1",
                    "runtimes": {
                        name: {"executables": [name]}
                        for name in ("claude", "codex", "cursor", "antigravity")
                    },
                }
            ),
        )
        self.write(
            "registry.yaml",
            "tools:\n"
            + "".join(f"  tool{i}:\n    description: x\n" for i in range(12)),
        )
        self.write(
            "models.yaml",
            "roles:\n" + "".join(f"  role{i}:\n    timeout: 30\n" for i in range(4)),
        )
        for rt in ("claude", "codex", "cursor", "antigravity"):
            self.write(f"hooks/{rt}/hook.py", "value = 1\n")
        self.write(
            ".hygiene.yaml",
            'visibility: public\ndoc_facts:\n  - path: "README.md"\n'
            '    must_contain: ["Required Fact"]\n    forbid: ["Superseded Fact"]\n',
        )
        self.write(
            "README.md",
            "# Fixture\n\nRequired Fact across 4 agent runtimes (claude, codex, cursor, antigravity) "
            "with 12 bundled tools and 4 internal model roles.\n"
            "Hooks live in hooks/claude/, hooks/codex/, hooks/cursor/, and hooks/antigravity/.\n",
        )
        self.commit()
        self.cli("audit", code=0)

        # Adding a 5th runtime + hook dir + 13th tool WITHOUT updating README.md
        # must auto-trigger check_docs on --staged, --turn-manifest, and pre-commit!
        self.write(
            "lib/runtimes.json",
            json.dumps(
                {
                    "contract": "agent-do-runtimes/1",
                    "runtimes": {
                        name: {"executables": [name]}
                        for name in (
                            "claude",
                            "codex",
                            "cursor",
                            "antigravity",
                            "droid",
                        )
                    },
                }
            ),
        )
        self.write("hooks/droid/hook.py", "value = 1\n")
        self.write(
            "registry.yaml",
            "tools:\n"
            + "".join(f"  tool{i}:\n    description: x\n" for i in range(13)),
        )
        self.write(
            "models.yaml",
            "roles:\n" + "".join(f"  role{i}:\n    timeout: 30\n" for i in range(5)),
        )
        manifest = self.base / "turn.json"
        manifest.write_text(
            json.dumps(
                {
                    "touched": ["lib/runtimes.json", "registry.yaml", "models.yaml"],
                    "created_untracked": ["hooks/droid/hook.py"],
                    "deleted_or_moved": [],
                }
            )
        )
        turn_report, _ = self.cli("lint", "--turn-manifest", str(manifest), code=1)
        turn_messages = "\n".join(f["message"] for f in turn_report["findings"])
        self.assertIn("contradicting lib/runtimes.json (5)", turn_messages)
        self.assertIn("omits registered runtime 'droid'", turn_messages)
        self.assertIn("omits 'hooks/droid/'", turn_messages)
        self.assertIn("contradicting registry.yaml (13)", turn_messages)
        self.assertIn("contradicting models.yaml (5)", turn_messages)

        self.git(
            "add",
            "lib/runtimes.json",
            "hooks/droid/hook.py",
            "registry.yaml",
            "models.yaml",
        )
        self.cli("guard", "install", code=0)
        blocked = self.git("commit", "-m", "Stale README inventory", ok=False)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("stale-doc-inventory", blocked.stdout + blocked.stderr)

        # Updating README.md with changelog voice ("now supports") is also caught by pre-commit.
        self.write(
            "README.md",
            "# Fixture\n\nRequired Fact across 5 agent runtimes and now supports droid "
            "(claude, codex, cursor, antigravity, droid) with 13 bundled tools and 5 internal model roles.\n"
            "Hooks live in hooks/claude/, hooks/codex/, hooks/cursor/, hooks/antigravity/, and hooks/droid/.\n",
        )
        self.git("add", "README.md")
        voice_blocked = self.git("commit", "-m", "Changelog voice in README", ok=False)
        self.assertNotEqual(voice_blocked.returncode, 0)
        self.assertIn(
            "changelog-voice-in-evergreen-doc",
            voice_blocked.stdout + voice_blocked.stderr,
        )

        # Rewriting README.md in timeless present tense passes cleanly; doc_facts also enforce must_contain/forbid.
        self.write(
            "README.md",
            "# Fixture\n\nSuperseded Fact across 5 agent runtimes "
            "(claude, codex, cursor, antigravity, droid) with 13 bundled tools and 5 internal model roles.\n"
            "Hooks live in hooks/claude/, hooks/codex/, hooks/cursor/, hooks/antigravity/, and hooks/droid/.\n",
        )
        self.git("add", "README.md")
        fact_report, _ = self.cli("lint", "--staged", code=1)
        fact_messages = "\n".join(f["message"] for f in fact_report["findings"])
        self.assertIn("missing required current fact 'Required Fact'", fact_messages)
        self.assertIn("contains superseded fact 'Superseded Fact'", fact_messages)

        self.write(
            "README.md",
            "# Fixture\n\nRequired Fact across 5 agent runtimes "
            "(claude, codex, cursor, antigravity, droid) with 13 bundled tools and 5 internal model roles.\n"
            "Hooks live in hooks/claude/, hooks/codex/, hooks/cursor/, hooks/antigravity/, and hooks/droid/.\n",
        )
        self.git("add", "README.md")
        self.git("commit", "-qm", "Clean timeless README")
        self.cli("audit", code=0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

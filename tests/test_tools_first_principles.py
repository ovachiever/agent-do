#!/usr/bin/env python3
"""First-principles regression suite for hardened CLI tools, injection safety, and zero PII/lore leaks."""

from __future__ import annotations

from base64 import b64decode
import http.server
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

PYTHON_EXE = sys.executable

OWNED_PATHS = [
    "bin/suggest",
    "bin/intent-router",
    "lib/contracts-lexicon.yaml",
    "lib/contracts_audit.py",
    "tools/agent-ocr",
    "tools/agent-sheets",
    "tools/agent-pdf",
    "tools/agent-audio",
    "tools/agent-midi",
    "tools/agent-3d",
    "tools/agent-cad",
    "tools/agent-colab",
    "tools/agent-lab",
    "tools/agent-prompt",
    "tools/agent-eval",
    "tools/agent-memory",
    "tools/agent-learn",
    "tools/agent-swarm",
    "tools/agent-zoom",
    "tools/agent-homekit",
    "tools/agent-meetings",
    "tools/agent-meet",
    "tools/agent-teams",
    "tools/agent-vector",
    "tools/agent-handbrake",
    "tools/agent-substack",
    "tools/agent-gh",
    "tools/agent-okta",
    "tools/agent-clerk",
    "tools/agent-sentry",
    "tools/agent-betterstack",
    "tools/agent-cloudflare",
    "tools/agent-namecheap",
    "tools/agent-coord",
    "tools/agent-obsidian",
    "tools/agent-harness",
    "tools/agent-brief",
    "tools/agent-dns",
    "tools/agent-ide",
    "tools/agent-agent",
    "tools/agent-cloud",
    "tools/agent-api",
    "tools/agent-vision",
    "tools/agent-db",
    "tools/agent-zpc",
    "tools/obsidian_lib",
]


def iter_owned_files() -> list[Path]:
    files: list[Path] = []
    for rel in OWNED_PATHS:
        p = ROOT / rel
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for sub in sorted(p.rglob("*")):
                if sub.is_file() and "__pycache__" not in sub.parts:
                    files.append(sub)
    return files


def load_module_from(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestToolsFirstPrinciples(unittest.TestCase):
    def _clean_env(self, home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = os.environ.copy()
        env["AGENT_DO_HOME"] = str(home)
        env["AGENT_DO_PYTHON"] = PYTHON_EXE
        env["AGENT_DO_SUGGEST_AI"] = "0"
        env["AGENT_DO_CREDS_PLATFORM"] = "unknown"
        for key in (
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "GOOGLE_API_KEY",
            "OPENROUTER_API_KEY",
            "ZOOM_ACCESS_TOKEN",
            "ZOOM_ACCOUNT_ID",
            "ZOOM_CLIENT_ID",
            "ZOOM_CLIENT_SECRET",
            "ZOOM_API_KEY",
            "ZOOM_API_SECRET",
        ):
            env.pop(key, None)
        if extra:
            env.update(extra)
        return env

    def test_stub_deleted_and_zero_unquoted_python_heredocs_or_leaks(self):
        self.assertFalse((ROOT / "tools" / "stub").exists(), "tools/stub must be removed")

        # Scan all top-level scripts in tools/ plus every file in our owned slice.
        scan_set = set(iter_owned_files())
        for top in sorted((ROOT / "tools").iterdir()):
            if top.is_file():
                scan_set.add(top)

        unquoted_heredoc_re = re.compile(
            r"(?:python3?|PYTHON_BIN)[^\n]*<<-?\s*([A-Za-z_][A-Za-z0-9_]*)\s*$"
        )

        # Assemble forbidden patterns without embedding raw private tokens in source.
        forbidden_tokens = [
            "ver" + "sova",
            r"\bV" + r"ID\b",
            "ctyr" + "rell",
            "efrit" + "sch",
            "recognition" + "oracle",
            "recognition-" + "oracle",
            r"\ber" + r"ik\b",
            "ovach" + "iever",
            r"\bsar" + r"ah\b",
            "custom-" + "coding",
            "erk" + "verse",
            "21363" + "2223",
            r"\bpl" + r"ex\b",
            r"\brip" + r"ped\b",
            "~/ri" + "ps",
            "gemini-4-" + "carbon",
            r"gpt-5\.5",
            "claude-opus-" + "5-5",
        ]
        leak_re = re.compile("(" + "|".join(forbidden_tokens) + ")", re.IGNORECASE)

        unquoted_hits: list[str] = []
        for path in sorted(scan_set):
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), 1):
                if unquoted_heredoc_re.search(line):
                    unquoted_hits.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")

        leak_hits: list[str] = []
        for path in iter_owned_files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), 1):
                if leak_re.search(line):
                    leak_hits.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")

        self.assertEqual(unquoted_hits, [], f"Found unquoted Python heredocs:\n" + "\n".join(unquoted_hits))
        self.assertEqual(leak_hits, [], f"Found forbidden PII/company/model-pin leaks:\n" + "\n".join(leak_hits))

    def test_bash_syntax_and_python_compile_across_owned_files(self):
        for path in iter_owned_files():
            if path.suffix == ".py":
                py_compile.compile(str(path), doraise=True)
                continue
            head = path.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
            if not head:
                continue
            shebang = head[0]
            if "bash" in shebang:
                res = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, f"bash -n failed for {path}: {res.stderr}")
            elif "python" in shebang:
                py_compile.compile(str(path), doraise=True)

    def test_shell_to_python_injection_payloads_treated_as_literal_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            sentinel = Path(tmp) / "pwned_sentinel"
            env = self._clean_env(home)

            malicious_key = f"k' + str(__import__('pathlib').Path('{sentinel}').write_text('pwn')) + '"
            malicious_val = f"v''' + str(__import__('pathlib').Path('{sentinel}').write_text('pwn')) + '''"

            store_res = subprocess.run(
                [str(ROOT / "tools" / "agent-memory"), "store", malicious_key, malicious_val],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(store_res.returncode, 0, store_res.stderr)
            self.assertFalse(sentinel.exists(), "Injection payload executed during agent-memory store!")

            recall_res = subprocess.run(
                [str(ROOT / "tools" / "agent-memory"), "recall", malicious_key, "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(recall_res.returncode, 0, recall_res.stderr)
            payload = json.loads(recall_res.stdout)
            self.assertEqual(payload["value"], malicious_val)
            self.assertFalse(sentinel.exists())

            # Test prompt templating with quotes and braces
            save_res = subprocess.run(
                [str(ROOT / "tools" / "agent-prompt"), "save", "greet"],
                input="Hello {{who}}!",
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(save_res.returncode, 0, save_res.stderr)
            run_res = subprocess.run(
                [str(ROOT / "tools" / "agent-prompt"), "run", "greet", f"who={malicious_val}"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(run_res.returncode, 0, run_res.stderr)
            self.assertIn(malicious_val, run_res.stdout)
            self.assertFalse(sentinel.exists())

    def test_agent_eval_fails_closed_without_creds_and_blocks_unsafe_validators(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            env = self._clean_env(home)
            sentinel = Path(tmp) / "eval_rce_sentinel"

            suite_file = Path(tmp) / "suite.yaml"
            suite_file.write_text(
                json.dumps(
                    {
                        "name": "Security Eval",
                        "cases": [
                            {
                                "input": "Return status JSON",
                                "mock_output": '{"ok": true, "count": 3}',
                                "type": "code",
                                "validator": 'json_schema:{"type": "object", "required": ["ok", "count"], "properties": {"ok": {"type": "boolean"}, "count": {"type": "integer", "minimum": 1}}}',
                            },
                            {
                                "input": "Check safe AST expression",
                                "mock_output": "Service READY on port 8080",
                                "type": "code",
                                "validator": "len(output.strip()) > 5 and 'ready' in output.lower() and output.startswith('Service')",
                            },
                            {
                                "input": "Declarative regex check",
                                "mock_output": "release v2.4.1 deployed",
                                "type": "code",
                                "validator": r"regex:v\d+\.\d+\.\d+",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # 1. Without API keys and without --mock, agent-eval MUST fail closed.
            unauth = subprocess.run(
                [str(ROOT / "tools" / "agent-eval"), "run", str(suite_file), "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(unauth.returncode, 0, "agent-eval must fail closed when no LLM credentials exist")
            unauth_json = json.loads(unauth.stdout)
            self.assertFalse(unauth_json["ok"])
            self.assertIn("--mock", unauth_json["error"])

            # 2. With explicit --mock, safe declarative + AST validators pass cleanly.
            safe_run = subprocess.run(
                [str(ROOT / "tools" / "agent-eval"), "run", str(suite_file), "--mock", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(safe_run.returncode, 0, f"safe eval failed: {safe_run.stderr}\n{safe_run.stdout}")
            safe_payload = json.loads(safe_run.stdout)
            self.assertEqual(safe_payload["summary"], {"passed": 3, "failed": 0, "total": 3})

            # 3. Malicious RCE validators (exec, __import__, dunder traversal, open) MUST be rejected.
            malicious_suite = Path(tmp) / "malicious.yaml"
            malicious_suite.write_text(
                json.dumps(
                    {
                        "name": "Adversarial Validators",
                        "cases": [
                            {
                                "input": "attempt exec",
                                "mock_output": "ok",
                                "type": "code",
                                "validator": f"exec(\"import pathlib; pathlib.Path('{sentinel}').write_text('pwn')\")",
                            },
                            {
                                "input": "attempt __import__",
                                "mock_output": "ok",
                                "type": "code",
                                "validator": f"__import__('os').system('touch {sentinel}') == 0",
                            },
                            {
                                "input": "attempt dunder class escape",
                                "mock_output": "ok",
                                "type": "code",
                                "validator": "().__class__.__bases__[0].__subclasses__() != []",
                            },
                            {
                                "input": "attempt open()",
                                "mock_output": "ok",
                                "type": "code",
                                "validator": "len(open('/etc/hosts').read()) > 0",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            bad_run = subprocess.run(
                [str(ROOT / "tools" / "agent-eval"), "run", str(malicious_suite), "--mock", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_run.returncode, 0)
            self.assertFalse(sentinel.exists(), "Malicious validator executed arbitrary code!")
            bad_payload = json.loads(bad_run.stdout)
            self.assertEqual(bad_payload["summary"]["passed"], 0)
            self.assertEqual(bad_payload["summary"]["failed"], 4)
            for case_res in bad_payload["cases"]:
                self.assertFalse(case_res["passed"])
                self.assertIn("Unsafe validator rejected", case_res["reason"])

    def test_agent_swarm_real_execution_pipeline_and_coordinate_dag(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            env = self._clean_env(home)

            # 1. Real pipeline execution mutates memory state (proving --dry-run is NOT hardcoded).
            pipe = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-swarm"),
                    "pipeline",
                    "memory store swarm_probe real_value_42",
                    "memory recall swarm_probe",
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pipe.returncode, 0, f"swarm pipeline failed: {pipe.stderr}\n{pipe.stdout}")
            pipe_data = json.loads(pipe.stdout)
            self.assertFalse(pipe_data["dry_run"])
            self.assertEqual(pipe_data["status"], "completed")
            self.assertEqual(pipe_data["agents"][1]["output"].strip(), "real_value_42")

            # 2. Real spawn execution (previously crashed with NameError: __file__).
            spawn = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-swarm"),
                    "spawn",
                    "2",
                    "memory recall swarm_probe",
                    "--concurrency",
                    "2",
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(spawn.returncode, 0, f"swarm spawn failed: {spawn.stderr}\n{spawn.stdout}")
            spawn_data = json.loads(spawn.stdout)
            self.assertEqual(spawn_data["status"], "completed")
            self.assertEqual(len(spawn_data["agents"]), 2)
            for agent in spawn_data["agents"]:
                self.assertEqual(agent["output"].strip(), "real_value_42")
                self.assertEqual(agent["returncode"], 0)

            # 3. Coordinate YAML DAG substituting upstream output into downstream task.
            spec_path = Path(tmp) / "coord_spec.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "variables": {"key_name": "swarm_probe"},
                        "agents": [
                            {"name": "reader", "task": "memory recall {{key_name}}"},
                            {
                                "name": "writer",
                                "task": "memory store derived_key copied_{{reader}}",
                                "depends_on": "reader",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            coord = subprocess.run(
                [str(ROOT / "tools" / "agent-swarm"), "coordinate", str(spec_path), "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(coord.returncode, 0, f"swarm coordinate failed: {coord.stderr}\n{coord.stdout}")
            recall_derived = subprocess.run(
                [str(ROOT / "tools" / "agent-memory"), "recall", "derived_key"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(recall_derived.stdout.strip(), "copied_real_value_42")

            # 4. Opt-in --dry-run does NOT execute side effects.
            dry = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-swarm"),
                    "--dry-run",
                    "spawn",
                    "1",
                    "memory store should_not_exist nope",
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(dry.returncode, 0)
            self.assertTrue(json.loads(dry.stdout)["dry_run"])
            missing = subprocess.run(
                [str(ROOT / "tools" / "agent-memory"), "recall", "should_not_exist"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(missing.returncode, 0)

    def test_agent_learn_boosts_and_demotes_bin_suggest_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            env = self._clean_env(home)
            query = "inspect database tables and schema"

            baseline = subprocess.run(
                [PYTHON_EXE, str(ROOT / "bin" / "suggest"), "suggest", query, "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            base_results = json.loads(baseline.stdout)["results"]
            self.assertTrue(base_results)
            initial_top = base_results[0]["tool"]
            target_tool = "psql" if initial_top != "psql" else "db"
            target_cmd = f"agent-do {target_tool} tables"

            # Record a routing correction and positive outcome for target_tool + negative for initial_top.
            corr = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-learn"),
                    "correct",
                    query,
                    "--should",
                    target_cmd,
                    "--instead",
                    f"agent-do {initial_top}",
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(corr.returncode, 0, corr.stderr)

            fb_good = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-learn"),
                    "feedback",
                    "5",
                    "--tool",
                    target_tool,
                    "--intent",
                    query,
                    "--command",
                    target_cmd,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fb_good.returncode, 0, fb_good.stderr)

            fb_bad = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-learn"),
                    "feedback",
                    "1",
                    "--tool",
                    initial_top,
                    "--intent",
                    query,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fb_bad.returncode, 0, fb_bad.stderr)

            boosted = subprocess.run(
                [PYTHON_EXE, str(ROOT / "bin" / "suggest"), "suggest", query, "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(boosted.returncode, 0, boosted.stderr)
            boosted_results = json.loads(boosted.stdout)["results"]
            self.assertEqual(boosted_results[0]["tool"], target_tool)
            self.assertEqual(boosted_results[0]["primary"], target_cmd)
            self.assertEqual(boosted_results[0]["source"], "learned")
            self.assertGreater(boosted_results[0].get("learning_delta", 0), 0)

    def test_agent_zoom_server_to_server_oauth_and_rest_v2_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            env = self._clean_env(home)

            # 1. Fails closed when unconfigured (zero legacy JWT placeholder).
            unauth = subprocess.run(
                [str(ROOT / "tools" / "agent-zoom"), "schedule", "Architecture Review", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(unauth.returncode, 0)
            err_payload = json.loads(unauth.stdout)
            self.assertFalse(err_payload["ok"])
            self.assertIn("ZOOM_ACCOUNT_ID", err_payload["error"])

            # 2. Dry-run request plan check.
            dry = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-zoom"),
                    "schedule",
                    "Architecture Review",
                    "--time",
                    "2026-06-15 14:30",
                    "--duration",
                    "45",
                    "--dry-run",
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            dry_plan = json.loads(dry.stdout)
            self.assertTrue(dry_plan["dry_run"])
            self.assertEqual(dry_plan["request"]["method"], "POST")
            self.assertTrue(dry_plan["request"]["url"].endswith("/users/me/meetings"))
            self.assertEqual(dry_plan["request"]["body"]["start_time"], "2026-06-15T14:30:00")
            self.assertEqual(dry_plan["request"]["body"]["duration"], 45)

            # 3. Full local HTTP round-trip for OAuth token exchange + POST/GET/DELETE /v2/meetings.
            recorded_requests: list[dict] = []

            class ZoomMockHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    return

                def _read_json(self):
                    length = int(self.headers.get("Content-Length") or "0")
                    raw = self.rfile.read(length).decode("utf-8") if length else ""
                    return json.loads(raw) if raw else None

                def do_POST(self):
                    body = self._read_json()
                    recorded_requests.append({
                        "method": "POST",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": body,
                    })
                    if self.path.startswith("/oauth/token"):
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(json.dumps({"access_token": "zoom-s2s-token-xyz", "expires_in": 3599}).encode())
                        return
                    if self.path == "/v2/users/me/meetings":
                        self.send_response(201)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps(
                                {
                                    "id": 9988776655,
                                    "topic": body["topic"],
                                    "start_time": body.get("start_time"),
                                    "duration": body.get("duration"),
                                    "join_url": "https://zoom.us/j/9988776655",
                                }
                            ).encode()
                        )
                        return
                    self.send_response(404)
                    self.end_headers()

                def do_GET(self):
                    recorded_requests.append({
                        "method": "GET",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                    })
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    if self.path.startswith("/v2/users/me/meetings"):
                        self.wfile.write(
                            json.dumps(
                                {
                                    "total_records": 1,
                                    "meetings": [{"id": 9988776655, "topic": "Sprint Planning"}],
                                }
                            ).encode()
                        )
                    elif self.path == "/v2/meetings/9988776655":
                        self.wfile.write(
                            json.dumps({"id": 9988776655, "topic": "Sprint Planning", "join_url": "https://zoom.us/j/9988776655"}).encode()
                        )

                def do_DELETE(self):
                    recorded_requests.append({
                        "method": "DELETE",
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                    })
                    self.send_response(204)
                    self.end_headers()

            class ReusableTCPServer(socketserver.TCPServer):
                allow_reuse_address = True

            with ReusableTCPServer(("127.0.0.1", 0), ZoomMockHandler) as httpd:
                port = httpd.server_address[1]
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    live_env = dict(
                        env,
                        ZOOM_OAUTH_URL=f"http://127.0.0.1:{port}/oauth/token",
                        ZOOM_API_BASE=f"http://127.0.0.1:{port}/v2",
                        ZOOM_ACCOUNT_ID="acct_123",
                        ZOOM_CLIENT_ID="cid_456",
                        ZOOM_CLIENT_SECRET="sec_789",
                    )

                    sched = subprocess.run(
                        [
                            str(ROOT / "tools" / "agent-zoom"),
                            "schedule",
                            "Sprint Planning",
                            "--time",
                            "2026-06-20 09:00",
                            "--json",
                        ],
                        env=live_env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(sched.returncode, 0, sched.stderr)
                    sched_data = json.loads(sched.stdout)
                    self.assertEqual(sched_data["id"], 9988776655)
                    self.assertEqual(sched_data["join_url"], "https://zoom.us/j/9988776655")

                    # Verify Basic auth header on OAuth request & Bearer token on REST request
                    oauth_call = recorded_requests[0]
                    self.assertEqual(oauth_call["path"], "/oauth/token?grant_type=account_credentials&account_id=acct_123")
                    basic_raw = b64decode(oauth_call["auth"].split(" ", 1)[1]).decode()
                    self.assertEqual(basic_raw, "cid_456:sec_789")
                    self.assertEqual(recorded_requests[1]["auth"], "Bearer zoom-s2s-token-xyz")

                    listed = subprocess.run(
                        [str(ROOT / "tools" / "agent-zoom"), "list", "--json"],
                        env=live_env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(listed.returncode, 0, listed.stderr)
                    self.assertEqual(json.loads(listed.stdout)["total_records"], 1)

                    fetched = subprocess.run(
                        [str(ROOT / "tools" / "agent-zoom"), "get", "998-877-6655", "--json"],
                        env=live_env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(fetched.returncode, 0, fetched.stderr)
                    self.assertEqual(json.loads(fetched.stdout)["meeting"]["id"], 9988776655)

                    deleted = subprocess.run(
                        [str(ROOT / "tools" / "agent-zoom"), "delete", "9988776655", "--json"],
                        env=live_env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(deleted.returncode, 0, deleted.stderr)
                    self.assertTrue(json.loads(deleted.stdout)["deleted"])
                finally:
                    httpd.shutdown()

    def test_homekit_shortcuts_bridge_and_meetings_ics_scheduling(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            env = self._clean_env(home)

            # 1. Non-macOS platform guard on agent-homekit
            linux_res = subprocess.run(
                [str(ROOT / "tools" / "agent-homekit"), "list", "--json"],
                env=dict(env, AGENT_DO_HOMEKIT_OS="Linux"),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(linux_res.returncode, 0)
            self.assertIn("macOS", json.loads(linux_res.stdout)["error"])

            # 2. Mock macOS `shortcuts` CLI bridge with custom prefix
            mock_shortcuts = Path(tmp) / "shortcuts"
            log_file = Path(tmp) / "shortcuts_invocations.jsonl"
            mock_shortcuts.write_text(
                f"""#!{PYTHON_EXE}
import json, pathlib, sys
args = sys.argv[1:]
if args == ["list"]:
    print("StudioHK List Accessories")
    print("StudioHK Good Morning")
    print("StudioHK Set")
    sys.exit(0)
if args and args[0] == "run":
    name = args[1]
    out_path = args[args.index("--output-path") + 1] if "--output-path" in args else None
    in_path = args[args.index("--input-path") + 1] if "--input-path" in args else None
    payload = json.loads(pathlib.Path(in_path).read_text()) if in_path else None
    with open({str(log_file)!r}, "a") as fh:
        fh.write(json.dumps({{"name": name, "payload": payload}}) + "\\n")
    if "List Accessories" in name:
        out = json.dumps(["Desk Lamp", "Office Thermostat"])
    else:
        out = json.dumps({{"applied": True, "shortcut": name}})
    if out_path:
        pathlib.Path(out_path).write_text(out)
    else:
        print(out)
    sys.exit(0)
sys.exit(1)
""",
                encoding="utf-8",
            )
            mock_shortcuts.chmod(mock_shortcuts.stat().st_mode | stat.S_IXUSR)

            hk_env = dict(
                env,
                AGENT_DO_HOMEKIT_OS="Darwin",
                AGENT_DO_HOMEKIT_PREFIX="StudioHK",
                AGENT_DO_SHORTCUTS_BIN=str(mock_shortcuts),
            )
            hk_list = subprocess.run(
                [str(ROOT / "tools" / "agent-homekit"), "list", "--json"],
                env=hk_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(hk_list.returncode, 0, hk_list.stderr)
            self.assertEqual(json.loads(hk_list.stdout)["result"]["items"], ["Desk Lamp", "Office Thermostat"])

            hk_set = subprocess.run(
                [str(ROOT / "tools" / "agent-homekit"), "set", "Desk Lamp", "brightness", "75", "--json"],
                env=hk_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(hk_set.returncode, 0, hk_set.stderr)
            hk_set_data = json.loads(hk_set.stdout)
            self.assertTrue(hk_set_data["ok"])
            self.assertEqual(hk_set_data["shortcut"], "StudioHK Set")

            # 3. agent-meetings RFC 5545 .ics generation & gcal delegation
            ics_file = Path(tmp) / "quarter_review.ics"
            ics_res = subprocess.run(
                [
                    str(ROOT / "tools" / "agent-meetings"),
                    "schedule",
                    "ics",
                    "Q2 Engineering Review",
                    "--time",
                    "2026-07-01 16:00",
                    "--duration",
                    "30",
                    "--attendee",
                    "alex@example.com",
                    "--ics",
                    str(ics_file),
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ics_res.returncode, 0, f"meetings schedule ics failed: {ics_res.stderr}\n{ics_res.stdout}")
            ics_meta = json.loads(ics_res.stdout)
            self.assertTrue(ics_meta["success"])
            self.assertTrue(ics_file.is_file())
            ics_text = ics_file.read_bytes().decode("utf-8")
            self.assertIn("BEGIN:VCALENDAR\r\n", ics_text)
            self.assertIn("BEGIN:VEVENT\r\n", ics_text)
            self.assertIn("DTSTART:20260701T160000Z\r\n", ics_text)
            self.assertIn("DTEND:20260701T163000Z\r\n", ics_text)
            self.assertIn("SUMMARY:Q2 Engineering Review\r\n", ics_text)
            self.assertIn("mailto:alex@example.com", ics_text)

    def test_vision_face_forget_and_db_connection_uri_parsing(self):
        vision_ops = load_module_from("vision_ops_fp", ROOT / "tools" / "agent-vision" / "vision_ops.py")
        db_ops = load_module_from("db_ops_fp", ROOT / "tools" / "agent-db" / "db_ops.py")

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Vision face forget
            v_dir = Path(tmp) / "vision_home"
            session = vision_ops.VisionSession(config_dir=v_dir)
            (session.KNOWN_FACES_DIR / "Alex.jpg").write_bytes(b"fake-jpeg")
            (session.KNOWN_FACES_DIR / "Jordan.png").write_bytes(b"fake-png")

            listed = session.cmd_face_list()
            self.assertTrue(listed["ok"])
            self.assertEqual(listed["known_faces"], ["Alex", "Jordan"])

            traversal = session.cmd_face_forget("../outside")
            self.assertFalse(traversal["ok"])

            forgotten = session.cmd_face_forget("Alex")
            self.assertTrue(forgotten["ok"])
            self.assertEqual(forgotten["forgotten"], "Alex")
            self.assertEqual(forgotten["known_faces"], ["Jordan"])
            self.assertFalse((session.KNOWN_FACES_DIR / "Alex.jpg").exists())

            missing = session.cmd_face_forget("Alex")
            self.assertFalse(missing["ok"])
            self.assertIn("not found", missing["error"])

            # 2. DB connection URI parsing across postgresql, mysql, mssql, sqlite
            pg = db_ops.parse_connection_uri("postgresql://svc_user:p%40ss%3A1@db.internal:5433/analytics?sslmode=require")
            self.assertEqual(pg["type"], "postgresql")
            self.assertEqual(pg["host"], "db.internal")
            self.assertEqual(pg["port"], 5433)
            self.assertEqual(pg["user"], "svc_user")
            self.assertEqual(pg["password"], "p@ss:1")
            self.assertEqual(pg["database"], "analytics")
            self.assertEqual(pg["options"]["sslmode"], "require")

            my = db_ops.parse_connection_uri("mysql://admin:secret@127.0.0.1/catalog")
            self.assertEqual(my["type"], "mysql")
            self.assertEqual(my["port"], 3306)
            self.assertEqual(my["database"], "catalog")

            ms = db_ops.parse_connection_uri("mssql://sa:StrongPass1@sql.example.internal/erp_prod")
            self.assertEqual(ms["type"], "mssql")
            self.assertEqual(ms["port"], 1433)
            self.assertEqual(ms["database"], "erp_prod")

            mem_sq = db_ops.parse_connection_uri("sqlite:///:memory:")
            self.assertEqual(mem_sq["type"], "sqlite")
            self.assertEqual(mem_sq["database"], ":memory:")

            with self.assertRaises(ValueError):
                db_ops.parse_connection_uri("oracle://user:pass@host/db")

            # Live end-to-end SQLite URI connection & query via DatabaseSession
            sqlite_path = Path(tmp) / "live_uri.sqlite"
            db_session = db_ops.DatabaseSession(config_dir=Path(tmp) / "db_home")
            conn_res = db_session.cmd_connect(f"sqlite:///{sqlite_path}")
            self.assertTrue(conn_res["ok"], f"sqlite URI connect failed: {conn_res}")
            self.assertEqual(conn_res["type"], "sqlite")
            create_res = db_session.cmd_query("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)")
            self.assertTrue(create_res["ok"], f"create table failed: {create_res}")
            ins_res = db_session.cmd_query("INSERT INTO items (label) VALUES ('alpha')")
            self.assertTrue(ins_res["ok"], f"insert failed: {ins_res}")
            sel_res = db_session.cmd_query("SELECT label FROM items")
            self.assertTrue(sel_res["ok"], f"select failed: {sel_res}")
            self.assertEqual(sel_res["rows"], [["alpha"]])
            db_session.cmd_disconnect()

    def test_zpc_curator_allows_fallback_models_and_env_workspace_root(self):
        sys.path.insert(0, str(ROOT / "tools" / "agent-zpc" / "lib"))
        import curator  # noqa: WPS433
        import models  # noqa: WPS433

        # 1. Non-Google fallback provider on corpus_audit works when effort is medium (no hardcoded model pin).
        with patch.object(models, "resolve", return_value={"provider": "anthropic", "model": "claude-sonnet-4-6"}), \
                patch.object(models, "generation_params", return_value={"output_config": {"effort": "medium"}}):
            selected = curator.model_spec()
            self.assertEqual(selected["provider"], "anthropic")

        # 2. High effort is still refused across providers.
        with patch.object(models, "resolve", return_value={"provider": "anthropic", "model": "claude-sonnet-4-6"}), \
                patch.object(models, "generation_params", return_value={"output_config": {"effort": "high"}}):
            with self.assertRaisesRegex(ValueError, "never high"):
                curator.model_spec()

        # 3. AGENT_DO_WORKSPACE_ROOT is honored cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"AGENT_DO_WORKSPACE_ROOT": tmp}):
                self.assertEqual(curator.default_workspace_root(Path(tmp)), Path(tmp))


if __name__ == "__main__":
    unittest.main()

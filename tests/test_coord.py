#!/usr/bin/env python3
"""Focused coverage for the coord state-and-interrupt broker."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENT_DO = ROOT / "agent-do"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def iso_ago(seconds: int) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(seconds=seconds)
    ).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        project = tmp_path / "project"
        project.mkdir()

        subprocess.run(["git", "init", "-q"], cwd=project, check=True)

        env_base = dict(os.environ)
        for variable, _ in json.loads((ROOT / "lib/runtimes.json").read_text())["identity_variables"]:
            env_base.pop(variable, None)
        # A real session's pinned or runtime-inherited identity would override fixture identities.
        for key in (
            "MANNA_SESSION_ID",
            "MANNA_SESSION_TOKEN",
            "CODEX_THREAD_ID",
            "CODEX_SESSION_ID",
            "CODEX_SANDBOX",
            "AGENT_DO_COORD_SESSION",
            "AGENT_DO_COORD_PID",
            "AGENT_DO_COORD_PID_START",
            "AGENT_DO_COORD_RUNTIME",
            "AGENT_DO_COORD_WAKE_RUNTIMES",
            "AGENT_DO_COORD_MODEL",
            "AGENT_DO_COORD_ISOLATION_NUDGE",
            "ANTIGRAVITY_CONVERSATION_ID",
            "AGY_SESSION_ID",
            "CLAUDE_THREAD_ID",
            "CLAUDE_SESSION_ID",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_AGENT_ID",
            "CLAUDECODE",
            "CLAUDE_ENV_FILE",
            "OPENCODE_SESSION_ID",
            "OPENCODE",
            "OPENCODE_CLIENT",
            "AGENT_DO_HOOK_RUNTIME",
            "TMUX",
            "TMUX_PANE",
        ):
            env_base.pop(key, None)
        # Isolate the test runner from any outer host-bound agent runtime (e.g. agy)
        # above this test process while preserving real ps output for children.
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        real_ps = "/bin/ps" if Path("/bin/ps").exists() else "/usr/bin/ps"
        ps_shim = fake_bin / "ps"
        ps_shim.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys\n"
            f"real_ps = {real_ps!r}\n"
            f"runner_pid = {os.getpid()}\n"
            "res = subprocess.run([real_ps, *sys.argv[1:]], text=True, capture_output=True)\n"
            "if sys.argv[1:] == ['-axo', 'pid=,ppid=,comm='] and res.returncode == 0:\n"
            "    out = []\n"
            "    for line in res.stdout.splitlines():\n"
            "        parts = line.split(None, 2)\n"
            "        if len(parts) == 3 and parts[0].isdigit() and int(parts[0]) == runner_pid:\n"
            "            out.append(f'{runner_pid} 1 {parts[2]}')\n"
            "        else:\n"
            "            out.append(line)\n"
            "    sys.stdout.write('\\n'.join(out) + ('\\n' if out else ''))\n"
            "else:\n"
            "    sys.stdout.write(res.stdout)\n"
            "sys.stderr.write(res.stderr)\n"
            "raise SystemExit(res.returncode)\n"
        )
        ps_shim.chmod(0o755)
        env_base["PATH"] = f"{fake_bin}:{env_base.get('PATH', '')}"
        lstart = subprocess.run(
            [real_ps, "-p", str(os.getpid()), "-o", "lstart="],
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        env_base["AGENT_DO_HOME"] = str(fake_home)
        env_base["AGENT_DO_COORD_PID"] = str(os.getpid())
        env_base["AGENT_DO_COORD_PID_START"] = lstart
        env_base["AGENT_DO_COORD_RUNTIME"] = "codex"

        env_a = dict(env_base)
        env_a["CODEX_THREAD_ID"] = "alpha-123"

        env_b = dict(env_base)
        env_b["CODEX_THREAD_ID"] = "beta-456"

        help_result = run([str(AGENT_DO), "coord", "--help"], cwd=project, env=env_a)
        require(help_result.returncode == 0, f"coord help failed: {help_result.stderr}")
        require("state and interrupt broker" in help_result.stdout.lower(), f"unexpected help: {help_result.stdout}")

        whoami = run([str(AGENT_DO), "coord", "whoami", "--json"], cwd=project, env=env_a)
        require(whoami.returncode == 0, f"coord whoami failed: {whoami.stderr}")
        whoami_payload = json.loads(whoami.stdout)
        require(whoami_payload["agent_id"] == "codex-alpha123", f"unexpected whoami payload: {whoami_payload}")
        require(whoami_payload["status"] == "active", f"unexpected whoami payload: {whoami_payload}")
        require(whoami_payload["active_window_seconds"] == 900, f"unexpected active window: {whoami_payload}")

        alias_a = run([str(AGENT_DO), "coord", "alias", "reviewer", "--json"], cwd=project, env=env_a)
        require(alias_a.returncode == 0, f"coord alias reviewer failed: {alias_a.stderr}")
        alias_b = run([str(AGENT_DO), "coord", "alias", "infra", "--json"], cwd=project, env=env_b)
        require(alias_b.returncode == 0, f"coord alias infra failed: {alias_b.stderr}")

        touch_a = run([str(AGENT_DO), "coord", "touch", "--json"], cwd=project, env=env_a)
        require(touch_a.returncode == 0, f"coord touch a failed: {touch_a.stderr}")
        touch_b = run([str(AGENT_DO), "coord", "touch", "--json"], cwd=project, env=env_b)
        require(touch_b.returncode == 0, f"coord touch b failed: {touch_b.stderr}")
        touch_b_payload = json.loads(touch_b.stdout)
        require(len(touch_b_payload["active_peers"]) == 1, f"expected one active peer: {touch_b_payload}")

        watch_args = [str(AGENT_DO), "coord", "watch", "--state-dir", str(tmp_path / "watch"), "--json"]
        watch_init = run([*watch_args, "--init-baseline"], cwd=project, env=env_a)
        require(watch_init.returncode == 0 and json.loads(watch_init.stdout)["initialized"], f"watch init: {watch_init.stdout} {watch_init.stderr}")
        watch_quiet = run([*watch_args, "--once"], cwd=project, env=env_a)
        require(watch_quiet.returncode == 1 and not json.loads(watch_quiet.stdout)["changed"], f"watch quiet: {watch_quiet.stdout} {watch_quiet.stderr}")
        bad_mode = run([*watch_args, "--init-baseline", "--once"], cwd=project, env=env_a)
        require(bad_mode.returncode == 2, "watch modes are mutually exclusive")

        aliases = run([str(AGENT_DO), "coord", "aliases", "--json"], cwd=project, env=env_a)
        require(aliases.returncode == 0, f"coord aliases failed: {aliases.stderr}")
        alias_names = sorted(item["alias"] for item in json.loads(aliases.stdout)["aliases"])
        require(alias_names == ["infra", "reviewer"], f"unexpected aliases payload: {aliases.stdout}")

        focus_a = run(
            [
                str(AGENT_DO),
                "coord",
                "focus",
                "set",
                "private Render networking",
                "--path",
                "acme-gateway/render.yaml",
                "--path",
                "acme-console/render.yaml",
                "--json",
            ],
            cwd=project,
            env=env_a,
        )
        require(focus_a.returncode == 0, f"coord focus set failed: {focus_a.stderr}")

        claim_a = run(
            [
                str(AGENT_DO),
                "coord",
                "claim",
                "acme-gateway/render.yaml",
                "--reason",
                "private Render blueprint wiring",
                "--strength",
                "strong",
                "--json",
            ],
            cwd=project,
            env=env_a,
        )
        require(claim_a.returncode == 0, f"coord claim failed: {claim_a.stderr}")
        claim_payload = json.loads(claim_a.stdout)
        require(claim_payload["claim"]["strength"] == "strong", f"unexpected claim payload: {claim_payload}")

        need_b = run(
            [
                str(AGENT_DO),
                "coord",
                "need",
                "add",
                "dm-sdk@1.2.2",
                "--why",
                "switch off tarball dependency",
                "--json",
            ],
            cwd=project,
            env=env_b,
        )
        require(need_b.returncode == 0, f"coord need add failed: {need_b.stderr}")

        interrupts_b_before = run([str(AGENT_DO), "coord", "interrupts", "--json"], cwd=project, env=env_b)
        require(interrupts_b_before.returncode == 0, f"coord interrupts before failed: {interrupts_b_before.stderr}")
        interrupts_before_payload = json.loads(interrupts_b_before.stdout)
        require(interrupts_before_payload["counts"]["dependency"] == 0, f"unexpected interrupts before publish: {interrupts_before_payload}")

        publish_a = run(
            [
                str(AGENT_DO),
                "coord",
                "publish",
                "add",
                "dm-sdk@1.2.2",
                "--status",
                "ready",
                "--summary",
                "private package published",
                "--ref",
                "commit:abc123",
                "--json",
            ],
            cwd=project,
            env=env_a,
        )
        require(publish_a.returncode == 0, f"coord publish failed: {publish_a.stderr}")

        interrupts_b_after = run([str(AGENT_DO), "coord", "interrupts", "--json", "--mark-seen"], cwd=project, env=env_b)
        require(interrupts_b_after.returncode == 0, f"coord interrupts after failed: {interrupts_b_after.stderr}")
        after_payload = json.loads(interrupts_b_after.stdout)
        dependency_interrupts = [item for item in after_payload["interrupts"] if item["kind"] == "dependency"]
        require(len(dependency_interrupts) == 1, f"expected dependency interrupt: {after_payload}")
        require(dependency_interrupts[0]["keys"] == ["dm-sdk@1.2.2"], f"unexpected dependency interrupt: {dependency_interrupts}")
        require(dependency_interrupts[0]["new"] is True, f"expected new dependency interrupt: {dependency_interrupts}")

        focus_b = run(
            [
                str(AGENT_DO),
                "coord",
                "focus",
                "set",
                "render blueprint review",
                "--path",
                "acme-gateway/render.yaml",
                "--json",
            ],
            cwd=project,
            env=env_b,
        )
        require(focus_b.returncode == 0, f"coord focus b failed: {focus_b.stderr}")

        interrupts_b_overlap = run([str(AGENT_DO), "coord", "interrupts", "--json"], cwd=project, env=env_b)
        require(interrupts_b_overlap.returncode == 0, f"coord interrupts overlap failed: {interrupts_b_overlap.stderr}")
        overlap_payload = json.loads(interrupts_b_overlap.stdout)
        contentions = [item for item in overlap_payload["interrupts"] if item["kind"] == "contention"]
        path_contentions = [item for item in contentions if item.get("peer") == "codex-alpha123"]
        build_nudges = [item for item in contentions if item.get("reason") == "concurrent_builders"]
        require(len(path_contentions) == 1, f"expected one path contention interrupt: {overlap_payload}")
        require(len(build_nudges) == 1, f"expected one concurrent-builder nudge: {overlap_payload}")
        require(
            "acme-gateway/render.yaml" in path_contentions[0]["paths"],
            f"unexpected contention payload: {contentions}",
        )

        _ = run([str(AGENT_DO), "coord", "interrupts", "--json", "--mark-seen"], cwd=project, env=env_b)

        release_a = run(
            [str(AGENT_DO), "coord", "release", "acme-gateway/render.yaml", "--json"],
            cwd=project,
            env=env_a,
        )
        require(release_a.returncode == 0, f"coord release failed: {release_a.stderr}")
        clear_focus_a = run([str(AGENT_DO), "coord", "focus", "clear", "--json"], cwd=project, env=env_a)
        require(clear_focus_a.returncode == 0, f"coord focus clear failed: {clear_focus_a.stderr}")

        interrupts_b_novelty = run([str(AGENT_DO), "coord", "interrupts", "--json"], cwd=project, env=env_b)
        require(interrupts_b_novelty.returncode == 0, f"coord interrupts novelty failed: {interrupts_b_novelty.stderr}")
        novelty_payload = json.loads(interrupts_b_novelty.stdout)
        novelty = [item for item in novelty_payload["interrupts"] if item["kind"] == "novelty"]
        require(novelty, f"expected novelty interrupt after release/clear: {novelty_payload}")

        status_b = run([str(AGENT_DO), "coord", "status", "--json"], cwd=project, env=env_b)
        require(status_b.returncode == 0, f"coord status failed: {status_b.stderr}")
        status_payload = json.loads(status_b.stdout)
        require(status_payload["focus"]["goal"] == "render blueprint review", f"unexpected status payload: {status_payload}")
        require(len(status_payload["needs"]) == 1, f"unexpected status needs: {status_payload}")

        claims = run([str(AGENT_DO), "coord", "claims", "--json"], cwd=project, env=env_b)
        require(claims.returncode == 0, f"coord claims failed: {claims.stderr}")
        claims_payload = json.loads(claims.stdout)
        require(claims_payload["claims"] == [], f"expected claims to be empty after release: {claims_payload}")

        agents_path = project / ".git" / "agent-do" / "coord" / "agents.json"
        agents_payload = json.loads(agents_path.read_text())
        agents_payload["agents"]["codex-alpha123"]["lease_expires_at"] = iso_ago(3600)
        agents_payload["agents"]["codex-alpha123"]["last_seen"] = iso_ago(3600)
        agents_path.write_text(json.dumps(agents_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        peers_idle = run([str(AGENT_DO), "coord", "peers", "--json", "--all"], cwd=project, env=env_b)
        require(peers_idle.returncode == 0, f"coord peers idle failed: {peers_idle.stderr}")
        peers_idle_payload = json.loads(peers_idle.stdout)
        alpha_peer = next(item for item in peers_idle_payload["peers"] if item["agent_id"] == "codex-alpha123")
        require(alpha_peer["status"] == "idle", f"expected idle peer: {peers_idle_payload}")

        agents_payload = json.loads(agents_path.read_text())
        agents_payload["agents"]["codex-alpha123"]["lease_expires_at"] = iso_ago(30 * 24 * 3600)
        agents_payload["agents"]["codex-alpha123"]["last_seen"] = iso_ago(30 * 24 * 3600)
        agents_path.write_text(json.dumps(agents_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        peers_default = run([str(AGENT_DO), "coord", "peers", "--json"], cwd=project, env=env_b)
        require(peers_default.returncode == 0, f"coord peers default failed: {peers_default.stderr}")
        peers_default_payload = json.loads(peers_default.stdout)
        require(
            all(item["agent_id"] != "codex-alpha123" for item in peers_default_payload["peers"]),
            f"expected stale peer to be hidden by default: {peers_default_payload}",
        )

    print("coord tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

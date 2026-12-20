#!/usr/bin/env python3
"""Verification suite for prebuilt full agent-do release bootstrap and workflow contracts."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parents[1]


class ReleaseBootstrapTests(unittest.TestCase):
    def _build_minimal_archive(
        self, stage_root: Path, version: str, platform: str
    ) -> tuple[Path, str]:
        pkg_dir = stage_root / "agent-do"
        (pkg_dir / "lib").mkdir(parents=True)
        (pkg_dir / "tools/agent-manna/target/release").mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "lib/bash-runtime.sh", pkg_dir / "lib/bash-runtime.sh")

        manna_bin = pkg_dir / "tools/agent-manna/target/release/manna-core"
        manna_bin.write_text("#!/bin/sh\necho 'manna-core stub'\n", encoding="utf-8")
        manna_bin.chmod(0o755)

        install_stub = pkg_dir / "install.sh"
        install_stub.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'mkdir -p "$AGENT_DO_HOME" "$HOME/.local/bin"\n'
            'printf "%s\\n" "$DIR" > "$AGENT_DO_HOME/install-path"\n'
            'printf "%s\\n" "$*" > "$AGENT_DO_HOME/install-args"\n'
            '[[ -x "$DIR/tools/agent-manna/target/release/manna-core" ]]\n'
            'ln -sf "$DIR/tools/agent-manna/target/release/manna-core" "$HOME/.local/bin/agent-do"\n',
            encoding="utf-8",
        )
        install_stub.chmod(0o755)

        rel_dir = stage_root / "ovachiever/agent-do/releases"
        dl_dir = rel_dir / "download" / version
        dl_dir.mkdir(parents=True)
        (rel_dir / "latest-tag").write_text(f"{version}\n", encoding="utf-8")

        archive_name = f"agent-do-{version}-{platform}.tar.gz"
        archive_path = dl_dir / archive_name
        with tarfile.open(archive_path, "w:gz") as tf:
            tf.add(pkg_dir, arcname="agent-do")
        digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        (dl_dir / "SHA256SUMS").write_text(
            f"{digest}  {archive_name}\n", encoding="utf-8"
        )
        return archive_path, digest

    def _detect_expected_platform(self) -> str:
        uname_s = os.uname().sysname
        uname_m = os.uname().machine
        if uname_s == "Darwin":
            return "macos-universal"
        if uname_s == "Linux" and uname_m == "x86_64":
            return "linux-x86_64"
        return "linux-arm64"

    def test_bootstrap_verifies_sha256_and_installs_without_cargo(self) -> None:
        platform = self._detect_expected_platform()
        with tempfile.TemporaryDirectory(prefix="agent-do-rel-test-") as tmp:
            root = Path(tmp)
            self._build_minimal_archive(root / "remote", "v2.1.0", platform)
            home = root / "home"
            home.mkdir()
            # Build a PATH without cargo to prove prebuilt installs require zero Rust toolchain.
            no_cargo_bin = root / "nocargo-bin"
            no_cargo_bin.mkdir()
            for tool in (
                "bash",
                "sh",
                "curl",
                "tar",
                "awk",
                "grep",
                "tr",
                "head",
                "ln",
                "mv",
                "rm",
                "mkdir",
                "mktemp",
                "chmod",
                "cp",
                "cat",
                "dirname",
                "uname",
                "sed",
                "shasum",
                "sha256sum",
                "python3",
            ):
                found = shutil.which(tool)
                if found:
                    (no_cargo_bin / tool).symlink_to(found)

            env = {
                "HOME": str(home),
                "AGENT_DO_HOME": str(home / ".agent-do"),
                "AGENT_DO_GITHUB_BASE": f"file://{root / 'remote'}",
                "PATH": str(no_cargo_bin),
            }
            proc = subprocess.run(
                [shutil.which("bash") or "/bin/bash", str(REPO_ROOT / "bootstrap.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(
                (home / ".agent-do/install-path").read_text(encoding="utf-8").strip(),
                str(home / ".agent-do/release"),
            )
            args = (home / ".agent-do/install-args").read_text(encoding="utf-8").strip()
            self.assertIn("--lazy-browsers", args)
            self.assertIn("--register-hooks", args)

    def test_bootstrap_refuses_tampered_sha256_before_unpacking(self) -> None:
        platform = self._detect_expected_platform()
        with tempfile.TemporaryDirectory(prefix="agent-do-tamper-test-") as tmp:
            root = Path(tmp)
            archive_path, _ = self._build_minimal_archive(
                root / "remote", "v2.1.0", platform
            )
            # Corrupt one byte in the archive after SHA256SUMS was written.
            archive_path.write_bytes(archive_path.read_bytes() + b"tampered")
            home = root / "home"
            home.mkdir()
            env = {
                **os.environ,
                "HOME": str(home),
                "AGENT_DO_HOME": str(home / ".agent-do"),
                "AGENT_DO_GITHUB_BASE": f"file://{root / 'remote'}",
            }
            proc = subprocess.run(
                [shutil.which("bash") or "/bin/bash", str(REPO_ROOT / "bootstrap.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("SHA-256 mismatch", proc.stderr)
            self.assertFalse((home / ".agent-do/release").exists())

    def test_bootstrap_preserves_existing_git_checkout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agent-do-git-preserve-") as tmp:
            root = Path(tmp)
            home = root / "home"
            checkout = root / "dev-checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "install.sh").write_text(
                "#!/usr/bin/env bash\n"
                'printf "preserved:%s\\n" "$*" > "$AGENT_DO_HOME/preserved-marker"\n',
                encoding="utf-8",
            )
            (checkout / "install.sh").chmod(0o755)
            (home / ".agent-do").mkdir(parents=True)
            (home / ".agent-do/install-path").write_text(
                f"{checkout}\n", encoding="utf-8"
            )

            env = {
                **os.environ,
                "HOME": str(home),
                "AGENT_DO_HOME": str(home / ".agent-do"),
                "AGENT_DO_GITHUB_BASE": "file:///nonexistent-should-not-download",
            }
            proc = subprocess.run(
                [shutil.which("bash") or "/bin/bash", str(REPO_ROOT / "bootstrap.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            marker = (home / ".agent-do/preserved-marker").read_text(encoding="utf-8")
            self.assertIn("preserved:--lazy-browsers --register-hooks", marker)

    def test_release_workflow_has_static_job_names(self) -> None:
        wf_path = REPO_ROOT / ".github/workflows/release.yml"
        raw = wf_path.read_text(encoding="utf-8")
        self.assertTrue((REPO_ROOT / "bin/package-release").is_file())
        self.assertTrue((REPO_ROOT / "bootstrap.sh").is_file())
        if yaml is not None:
            wf = yaml.safe_load(raw)
            for job_id, job in wf["jobs"].items():
                self.assertNotIn("${{", str(job.get("name", "")), job_id)


if __name__ == "__main__":
    unittest.main()

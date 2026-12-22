#!/usr/bin/env python3
"""Contract tests for bin/publish-release and .github/workflows/release.yml."""

from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess
import tempfile
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PUBLISHER = REPO_ROOT / "bin" / "publish-release"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"


SAMPLE_FORMULA = """class AgentDo < Formula
  desc "Execution, coordination, and quality runtime for AI coding fleets"
  homepage "https://github.com/ovachiever/agent-do"
  version "2.1.1"
  license "MIT"

  on_macos do
    url "https://github.com/ovachiever/agent-do/releases/download/v2.1.1/agent-do-v2.1.1-macos-universal.tar.gz"
    sha256 "cdf4e0a18ed035ee6a614ae38cb3e0cb8b443a4acb4cf5221854aab16733db65"
  end

  on_linux do
    on_arm do
      url "https://github.com/ovachiever/agent-do/releases/download/v2.1.1/agent-do-v2.1.1-linux-arm64.tar.gz"
      sha256 "55cdd16f5d9d1a82484b6a7415bbc665b9bceca1c1816c442bda9a7273db9111"
    end
    on_intel do
      url "https://github.com/ovachiever/agent-do/releases/download/v2.1.1/agent-do-v2.1.1-linux-x86_64.tar.gz"
      sha256 "fca0220218e196ee311be25f610cbde0913ba0515f5870b87aad0b76054ea4aa"
    end
  end
end
"""


class PublishReleaseContractTests(unittest.TestCase):
    def test_release_workflow_declares_tap_token_at_job_env_scope(self) -> None:
        text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        publish_idx = text.index("  publish:")
        steps_idx = text.index("    steps:", publish_idx)
        job_header = text[publish_idx:steps_idx]
        self.assertIn("TAP_TOKEN: ${{ secrets.HOMEBREW_TAP_TOKEN }}", job_header)
        self.assertIn("if: env.TAP_TOKEN != ''", text[steps_idx:])

    def test_publish_release_enforces_remote_ancestry_and_updates_homebrew_formula(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            bare_agent_do = ws / "ovachiever" / "agent-do.git"
            bare_agent_do.parent.mkdir(parents=True)
            subprocess.run(
                ["git", "init", "--bare", "--initial-branch=main", str(bare_agent_do)],
                check=True,
                stdout=subprocess.DEVNULL,
            )

            wrong_remote = ws / "someone-else" / "other.git"
            wrong_remote.parent.mkdir(parents=True)
            subprocess.run(
                ["git", "init", "--bare", "--initial-branch=main", str(wrong_remote)],
                check=True,
                stdout=subprocess.DEVNULL,
            )

            bare_tap = ws / "ovachiever" / "homebrew-tap.git"
            subprocess.run(
                ["git", "init", "--bare", "--initial-branch=main", str(bare_tap)],
                check=True,
                stdout=subprocess.DEVNULL,
            )

            tap_work = ws / "tap-work"
            subprocess.run(
                ["git", "init", "--initial-branch=main", str(tap_work)],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(tap_work),
                    "config",
                    "user.email",
                    "test@example.com",
                ],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(tap_work), "config", "user.name", "Test"], check=True
            )
            (tap_work / "Formula").mkdir()
            (tap_work / "Formula" / "agent-do.rb").write_text(
                SAMPLE_FORMULA, encoding="utf-8"
            )
            subprocess.run(
                ["git", "-C", str(tap_work), "add", "Formula/agent-do.rb"], check=True
            )
            subprocess.run(
                ["git", "-C", str(tap_work), "commit", "-m", "init tap"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ["git", "-C", str(tap_work), "remote", "add", "origin", str(bare_tap)],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(tap_work), "push", "-u", "origin", "main"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            repo = ws / "repo"
            subprocess.run(
                ["git", "init", "--initial-branch=main", str(repo)],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Test"], check=True
            )
            (repo / "README.md").write_text("agent-do\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "pushed commit"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ["git", "-C", str(repo), "remote", "add", "origin", str(bare_agent_do)],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "remote", "add", "wrong", str(wrong_remote)],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "push", "-u", "origin", "main"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # Create an unpushed local commit on a side branch to verify ancestry refusal.
            subprocess.run(
                ["git", "-C", str(repo), "checkout", "-b", "unpushed"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            (repo / "README.md").write_text("unpushed\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-am", "local only"],
                check=True,
                stdout=subprocess.DEVNULL,
            )

            mac_sha = hashlib.sha256(b"mac-tar").hexdigest()
            lx64_sha = hashlib.sha256(b"lx64-tar").hexdigest()
            larm_sha = hashlib.sha256(b"larm-tar").hexdigest()
            sums_file = ws / "SHA256SUMS"
            sums_file.write_text(
                f"{mac_sha}  agent-do-v2.1.2-macos-universal.tar.gz\n"
                f"{lx64_sha}  agent-do-v2.1.2-linux-x86_64.tar.gz\n"
                f"{larm_sha}  agent-do-v2.1.2-linux-arm64.tar.gz\n",
                encoding="utf-8",
            )

            log_path = ws / "calls.log"
            mock_curl = ws / "mock-curl"
            mock_curl.write_text(
                f'#!/usr/bin/env bash\necho "curl $*" >> "{log_path}"\n',
                encoding="utf-8",
            )
            mock_curl.chmod(0o755)

            mock_gh = ws / "mock-gh"
            mock_gh.write_text(
                f'''#!/usr/bin/env bash
set -euo pipefail
echo "gh $*" >> "{log_path}"
if [[ "${{1:-}}" == "run" && "${{2:-}}" == "list" ]]; then
  echo "999888777"
  exit 0
fi
if [[ "${{1:-}}" == "run" && "${{2:-}}" == "watch" ]]; then
  exit 0
fi
if [[ "${{1:-}}" == "release" && "${{2:-}}" == "download" ]]; then
  dest=""
  while [[ $# -gt 0 ]]; do
    if [[ "$1" == "--dir" ]]; then dest="$2"; shift 2; else shift; fi
  done
  cp "{sums_file}" "$dest/SHA256SUMS"
  exit 0
fi
exit 0
''',
                encoding="utf-8",
            )
            mock_gh.chmod(0o755)

            base_env = {
                **os.environ,
                "AGENT_DO_PUBLISH_REPO_DIR": str(repo),
                "AGENT_DO_PUBLISH_GH": str(mock_gh),
                "AGENT_DO_PUBLISH_CURL": str(mock_curl),
            }

            # 1. Refuses non-SemVer tag
            bad_ver = subprocess.run(
                ["bash", str(PUBLISHER), "2.1"],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad_ver.returncode, 0)
            self.assertIn("SemVer", bad_ver.stderr)

            # 2. Refuses wrong remote
            bad_remote = subprocess.run(
                ["bash", str(PUBLISHER), "v2.1.2"],
                env={**base_env, "AGENT_DO_RELEASE_REMOTE": "wrong"},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad_remote.returncode, 0)
            self.assertIn("is not ovachiever/agent-do", bad_remote.stderr)

            # 3. Refuses unpushed local commit
            unpushed = subprocess.run(
                ["bash", str(PUBLISHER), "v2.1.2", "--ref", "HEAD"],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(unpushed.returncode, 0)
            self.assertIn("is not pushed to origin/main", unpushed.stderr)

            # 4. Happy path from origin/main tags, watches run, probes URLs, and pushes Formula/agent-do.rb
            ok = subprocess.run(
                [
                    "bash",
                    str(PUBLISHER),
                    "v2.1.2",
                    "--ref",
                    "origin/main",
                    "--tap-dir",
                    str(tap_work),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)

            remote_tags = subprocess.check_output(
                ["git", "-C", str(bare_agent_do), "tag", "--list"], text=True
            )
            self.assertIn("v2.1.2", remote_tags.splitlines())

            updated_formula = (tap_work / "Formula" / "agent-do.rb").read_text(
                encoding="utf-8"
            )
            self.assertIn('version "2.1.2"', updated_formula)
            self.assertIn(
                "releases/download/v2.1.2/agent-do-v2.1.2-macos-universal.tar.gz",
                updated_formula,
            )
            self.assertIn(mac_sha, updated_formula)
            self.assertIn(lx64_sha, updated_formula)
            self.assertIn(larm_sha, updated_formula)


if __name__ == "__main__":
    unittest.main()

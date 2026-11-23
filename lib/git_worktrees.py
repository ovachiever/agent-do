"""Canonical checkout and placement policy shared by agent-git's creators."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path


class WorktreeError(Exception):
    pass


def git_output(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True)
    if result.returncode:
        raise WorktreeError(f"Cannot resolve the canonical checkout: {(result.stderr or result.stdout).strip()}. Run from an intact primary checkout or linked worktree.")
    return result.stdout.rstrip("\n")


class GitLayout:
    """Resolve the checkout owning the common Git directory, never a worker.

    Extracted from Managed Integration's Repo resolution. An absent, bare or
    unresolvable primary is not a placement authority and must not fall back
    to the invoking worker's parent.
    """

    def __init__(self, cwd: Path) -> None:
        facts = git_output(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--show-toplevel").splitlines()
        if len(facts) != 3:
            raise WorktreeError("Cannot resolve the canonical checkout: not inside a supported Git working tree.")
        self.git_dir, self.common_dir, self.toplevel = (Path(value).resolve() for value in facts)
        self.via_worktree = self.git_dir != self.common_dir
        # Git lists the primary first, including a bare primary. NUL porcelain
        # keeps spaces, quotes and non-ASCII paths literal instead of C-quoted.
        records = git_output(cwd, "worktree", "list", "--porcelain", "-z").split("\0\0")
        primary = records[0].split("\0")
        if not primary[0].startswith("worktree ") or "bare" in primary:
            raise WorktreeError("Cannot resolve a canonical working checkout from Git's worktree list; a bare repository needs a primary working checkout before automatic allocation.")
        self.canonical_root = Path(primary[0][len("worktree "):]).resolve()
        try:
            owner = git_output(self.canonical_root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--show-toplevel").splitlines()
        except (WorktreeError, OSError) as exc:
            raise WorktreeError(f"Git lists {self.canonical_root} as the primary checkout, but it cannot be verified as a working checkout. Repair the primary/worktree registration before creating a checkout; separate Git directories without a discoverable primary are unsupported.") from exc
        if len(owner) != 3 or [Path(value).resolve() for value in owner] != [self.common_dir, self.common_dir, self.canonical_root]:
            raise WorktreeError("Cannot resolve the primary checkout that owns the common Git directory; repair the Git worktree registration before creating a checkout.")
        self.linked_roots = [
            Path(record.split("\0", 1)[0][len("worktree "):]).resolve()
            for record in records[1:] if record.startswith("worktree ")
        ]

    @property
    def storage_root(self) -> Path:
        root = self.canonical_root / ".dev" / "worktrees"
        resolved = root.resolve()
        if not resolved.is_relative_to(self.canonical_root) or any(resolved.is_relative_to(worker) for worker in self.linked_roots):
            raise WorktreeError(f"Automatic worktree storage must stay inside the canonical project and outside worker checkouts: {root}. Repair its symlink placement or use an explicit external --path.")
        return root

    def default_path(self, branch: str) -> Path:
        # Preserve agent-git's established normalization and branch identity.
        safe_name = branch.replace("/", "-")
        if not safe_name or safe_name in {".", ".."} or any(c in safe_name for c in "\0\n\r\t"):
            raise WorktreeError(f"Cannot derive a safe worktree directory from {branch!r}")
        return self.storage_root / safe_name

    def ignore_destination(self, destination: Path) -> None:
        """Use local Git excludes, leaving tracked ignore policy unchanged."""
        path = destination.resolve()
        if not path.is_relative_to(self.canonical_root):
            return
        # One storage rule covers ordinary workers and detached candidates.
        storage = self.canonical_root / ".dev" / "worktrees"
        relative = storage.relative_to(self.canonical_root) if path.is_relative_to(storage) else path.relative_to(self.canonical_root)
        if not relative.parts:
            raise WorktreeError("A worktree destination cannot be the primary checkout")
        pattern = "/" + "".join("\\" + c if c in "\\*?[]#! " else c for c in relative.as_posix()) + "/"
        exclude = self.common_dir / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handle.seek(0)
            contents = handle.read()
            if pattern not in contents.splitlines():
                handle.write(("\n" if contents and not contents.endswith("\n") else "") + pattern + "\n")
        ignored = subprocess.run(["git", "check-ignore", "-q", "--", str(destination)], cwd=self.canonical_root)
        if ignored.returncode != 0:
            raise WorktreeError(f"Local Git excludes cannot keep {destination} ignored. Review conflicting tracked ignore rules or choose an explicit external path; no checkout was created.")


def main() -> int:
    try:
        layout = GitLayout(Path.cwd())
        branch, explicit = sys.argv[1:]
        destination = Path(os.path.abspath(os.path.expanduser(explicit))) if explicit else layout.default_path(branch)
        if os.path.lexists(destination):
            raise WorktreeError(f"destination already exists; refusing to overwrite: {destination}")
        layout.ignore_destination(destination)
        print(json.dumps({"canonical_root": str(layout.canonical_root), "path": str(destination)}))
        return 0
    except (WorktreeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

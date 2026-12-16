"""Bounded Git/ZPC relocation, with write-ahead receipts and explicit apply.

External session/restore records belong to their owning products. A campaign
must inspect and coordinate those before calling this primitive. No app state,
branch, worktree content, integration record or Coord ownership is rewritten.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

from git_worktrees import GitLayout, WorktreeError, git_output
from worktree_bindings import BindingError, locked_registry, read_registry, relocation, rows, target, write_registry


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def absolute(value: str) -> Path:
    path = Path(os.path.abspath(os.path.expanduser(value)))
    if any(c in str(path) for c in "\n\r\t\0"):
        raise WorktreeError("Relocation paths cannot contain line or field separators")
    if path.resolve() != path:
        raise WorktreeError(f"Relocation paths must be physical paths, not symlink aliases: {path}")
    return path


def git_bytes(path: Path, *args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=path, capture_output=True,
                            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if result.returncode:
        raise WorktreeError(f"Git inspection failed: {' '.join(args)}")
    return result.stdout


def cwd_holders(path: Path) -> list[int]:
    """A positive cwd handle blocks. Absence does not establish owner consent."""
    if sys.platform == "darwin":
        lsof_bin = shutil.which("lsof") or "/usr/sbin/lsof"
        result = subprocess.run([lsof_bin, "-nP", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True)
        if result.returncode not in (0, 1) or result.stderr:
            raise WorktreeError("Cannot establish local cwd handles; inspect the lsof failure before relocation")
        found = []; pid = None
        for line in result.stdout.splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and Path(line[1:]).is_relative_to(path):
                found.append(pid)
        return found
    if sys.platform.startswith("linux"):
        found = []
        for proc in Path("/proc").iterdir():
            if proc.name.isdigit():
                try:
                    if Path(os.readlink(proc / "cwd")).is_relative_to(path):
                        found.append(int(proc.name))
                except FileNotFoundError:
                    pass
                except PermissionError:
                    # Only this user's processes are in this command's scope.
                    if proc.stat().st_uid == os.getuid():
                        raise WorktreeError("Cannot inspect a same-user process cwd")
        return found
    raise WorktreeError("Local cwd inspection is unsupported on this platform")


def fingerprint(path: Path, destination: Path) -> dict:
    """Hash every regular file, including ignored data; never follow symlinks.

The root .git file is Git-owned and changes during a supported move. Its
registration identity is checked separately. Directory/file ownership and
modes, empty directories and symlink text are part of the content digest.
"""
    stream = hashlib.sha256(); count = 0; total_bytes = 0
    for root, dirs, files in os.walk(path, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
        for name in sorted(dirs + files):
            file = Path(root) / name
            rel = file.relative_to(path)
            if rel == Path(".git"):
                continue
            if name == ".git":
                raise WorktreeError(f"Nested Git checkout requires its own relocation procedure: {file.parent}")
            st = file.lstat()
            facts = [str(rel), st.st_mode, st.st_uid, st.st_gid]
            if stat.S_ISLNK(st.st_mode):
                link = os.readlink(file)
                before = file.resolve(strict=False)
                future = destination / rel
                after = Path(os.path.normpath(str(future.parent / link))) if not os.path.isabs(link) else Path(link)
                desired = destination / before.relative_to(path) if before.is_relative_to(path) else before
                # Compare lexical internal paths so an internal relative link
                # does not depend on the future checkout already existing.
                lexical_before = Path(os.path.normpath(str(file.parent / link))) if not os.path.isabs(link) else Path(link)
                lexical_expected = destination / lexical_before.relative_to(path) if lexical_before.is_relative_to(path) else lexical_before
                if after != lexical_expected or (not lexical_before.is_relative_to(path) and after.resolve(strict=False) != desired):
                    raise WorktreeError(f"Symlink would change target after relocation: {file}")
                facts.extend(["symlink", link])
            elif stat.S_ISREG(st.st_mode):
                content = hashlib.sha256()
                with file.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        content.update(block)
                after = file.stat()
                if (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise WorktreeError(f"File changed during integrity scan: {file}")
                facts.extend(["file", st.st_size, content.hexdigest()]); total_bytes += st.st_size
            elif stat.S_ISDIR(st.st_mode):
                facts.append("directory")
            else:
                raise WorktreeError(f"Special file requires an owning preservation procedure: {file}")
            stream.update(json.dumps(facts, ensure_ascii=True).encode() + b"\n")
            count += 1
        dirs.sort()
    return {"sha256": stream.hexdigest(), "entries": count, "file_bytes": total_bytes}


def git_facts(path: Path) -> dict:
    layout = GitLayout(path)
    return {
        "common_dir": str(layout.common_dir), "git_dir": str(layout.git_dir),
        "head": git_output(path, "rev-parse", "HEAD"),
        "symbolic_head": (layout.git_dir / "HEAD").read_text(),
        "index_sha256": digest((layout.git_dir / "index").read_bytes()) if (layout.git_dir / "index").exists() else None,
        "status_sha256": digest(git_bytes(path, "status", "--porcelain=v1", "-z", "--untracked-files=all")),
        "unstaged_sha256": digest(git_bytes(path, "diff", "--binary")),
        "staged_sha256": digest(git_bytes(path, "diff", "--cached", "--binary")),
    }


def external_git_guards(layout: GitLayout, path: Path) -> None:
    """Refuse managed consumers lacking a supported relocation boundary."""
    directory = layout.common_dir / "agent-do/integration"
    for name in ("workspaces.json", "candidate.json", "queue.json", "intent.json"):
        record = directory / name
        if record.exists() and str(path) in record.read_text():
            raise WorktreeError(f"Managed Integration reference requires its owner's relocation API: {record}")
    config = subprocess.run(["git", "config", "--local", "--get-regexp", r"^agent-do\.integration\."],
                            cwd=layout.canonical_root, capture_output=True, text=True)
    if config.returncode not in (0, 1):
        raise WorktreeError("Cannot inspect Managed Integration configuration")
    if str(path) in config.stdout:
        raise WorktreeError("Managed Integration policy references this path; reconcile through its owner first")


def validate_source(layout: GitLayout, source: Path, destination: Path) -> None:
    if source not in layout.linked_roots:
        raise WorktreeError("Source must be a registered linked worktree of this canonical repository")
    current = GitLayout(source)
    if current.toplevel != source or current.common_dir != layout.common_dir:
        raise WorktreeError("Source registration does not agree with its checkout")
    if (current.git_dir / "locked").exists():
        raise WorktreeError("Source is Git-locked; obtain its owner's unlock before moving")
    if (source / ".gitmodules").exists():
        raise WorktreeError("Submodule worktrees require a separate supported Git relocation procedure")
    if any(p != source and p.is_relative_to(source) for p in layout.linked_roots):
        raise WorktreeError("Source contains another registered worktree; coordinate both registrations before moving")
    if os.path.lexists(destination):
        raise WorktreeError(f"Destination already exists; nothing overwritten: {destination}")
    if destination == layout.canonical_root or destination.is_relative_to(source):
        raise WorktreeError("Destination cannot be the primary checkout or inside the source")
    if any(destination.is_relative_to(p) for p in layout.linked_roots):
        raise WorktreeError("Destination cannot be inside another linked checkout")
    storage_in_source = source / ".dev/worktrees"
    if storage_in_source.exists() and destination.is_relative_to(layout.storage_root):
        check = subprocess.run(["git", "check-ignore", "-q", "--", str(storage_in_source)], cwd=source)
        if check.returncode:
            raise WorktreeError("The destination's shared ignore rule would change source status; resolve its existing .dev/worktrees first")
    ancestor = destination.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if ancestor.stat().st_dev != source.stat().st_dev:
        raise WorktreeError("Cross-filesystem relocation is unsupported; a same-filesystem Git rename is required")
    if cwd_holders(source):
        raise WorktreeError("A live local process has its cwd inside this checkout; coordinate its move window first")
    external_git_guards(layout, source)


def save(path: Path, journal: dict, stage: str) -> None:
    journal["stage"] = stage
    journal.setdefault("events", []).append({"stage": stage, "at": now()})
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".relocation-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(journal, handle, indent=2)
            handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def fault(stage: str) -> None:
    if os.environ.get("AGENT_GIT_RELOCATE_FAULT") == stage:
        raise SystemExit(70)


def execute(layout: GitLayout, source: Path, destination: Path, receipt: Path) -> dict:
    # Also serializes add/remove binding writes across repositories. No binding
    # writer may clobber the registry while Git and the binding are reconciled.
    with locked_registry():
        registry = read_registry()
        if receipt.exists():
            journal = json.loads(receipt.read_text())
            if journal.get("schema") != "git-worktree-relocation/1" or any(journal.get(k) != v for k, v in {
                "source": str(source), "destination": str(destination), "canonical_root": str(layout.canonical_root)
            }.items()):
                raise WorktreeError("Receipt belongs to another mapping; nothing moved")
        else:
            validate_source(layout, source, destination)
            _, store = relocation(registry, str(source), str(destination))
            journal = {"schema": "git-worktree-relocation/1", "source": str(source), "destination": str(destination),
                       "canonical_root": str(layout.canonical_root), "zpc_store": store,
                       "root_identity": [source.stat().st_dev, source.stat().st_ino],
                       "before_git": git_facts(source), "before_contents": fingerprint(source, destination),
                       "external_acceptance": "not attested by this primitive; campaign receipt required"}
            save(receipt, journal, "prepared")
        if source.exists():
            if journal["stage"] not in ("prepared",):
                raise WorktreeError("Receipt says moved but source exists; inspect both paths before continuing")
            validate_source(layout, source, destination)
            new_registry, store = relocation(registry, str(source), str(destination))
            if [source.stat().st_dev, source.stat().st_ino] != journal["root_identity"] or store != journal["zpc_store"] or git_facts(source) != journal["before_git"] or fingerprint(source, destination) != journal["before_contents"]:
                raise WorktreeError("Source or memory binding changed since preparation; original checkout preserved")
            layout.ignore_destination(destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            fault("before_move")
            # Git owns its registration repair. No manual rename/repair fallback.
            result = subprocess.run(["git", "worktree", "move", str(source), str(destination)],
                                    cwd=layout.canonical_root, capture_output=True, text=True)
            if result.returncode:
                raise WorktreeError(f"git worktree move refused; receipt retained at {receipt}: {result.stderr.strip()}")
            fault("after_move")
        if source.exists() or not destination.is_dir():
            raise WorktreeError("Interrupted mapping has no unique destination; nothing replayed")
        fresh = GitLayout(layout.canonical_root)
        if destination not in fresh.linked_roots or source in fresh.linked_roots:
            raise WorktreeError("Git registration disagrees with moved paths; owning repair required")
        if [destination.stat().st_dev, destination.stat().st_ino] != journal["root_identity"]:
            raise WorktreeError("Destination is not the original checkout directory; nothing replayed")
        if cwd_holders(destination):
            raise WorktreeError("A live process entered the destination; stop and coordinate before recovery")
        external_git_guards(fresh, destination)
        after_git = git_facts(destination)
        after_contents = fingerprint(destination, destination)
        if after_git != journal["before_git"] or after_contents != journal["before_contents"]:
            raise WorktreeError("Moved checkout differs from the prepared receipt; preserved in place, completion withheld")
        if journal["stage"] == "verified":
            if any(k == str(source) for k, _ in rows(registry)) or target(registry, str(destination)) != journal["zpc_store"]:
                raise WorktreeError("Verified relocation's memory binding changed; completion withheld")
            return {**journal, "replayed": True, "receipt": str(receipt)}
        save(receipt, journal, "git_moved")
        # A crash may occur after atomic registry replace but before its receipt.
        if any(k == str(source) for k, _ in rows(registry)):
            new_registry, store = relocation(registry, str(source), str(destination))
            if store != journal["zpc_store"]:
                raise WorktreeError("Source memory binding changed; moved checkout preserved for recovery")
            write_registry(new_registry, registry)
        elif target(registry, str(destination)) != journal["zpc_store"]:
            raise WorktreeError("Memory binding does not match either side of the journal; completion withheld")
        fault("after_binding")
        final_registry = read_registry()
        if any(k == str(source) for k, _ in rows(final_registry)) or target(final_registry, str(destination)) != journal["zpc_store"]:
            raise WorktreeError("Memory binding read-back failed")
        journal.update(after_git=after_git, after_contents=after_contents)
        save(receipt, journal, "verified")
        return {**journal, "replayed": False, "receipt": str(receipt)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("--path", help="Explicit destination; defaults through the canonical placement resolver")
    parser.add_argument("--receipt", required=True, help="Durable JSON receipt outside both checkouts; reuse to recover")
    parser.add_argument("--apply", action="store_true", help="Execute a previously approved, coordinated mapping")
    args = parser.parse_args()
    try:
        layout = GitLayout(Path.cwd())
        source = absolute(args.source); receipt = absolute(args.receipt)
        if args.path:
            destination = absolute(args.path)
        elif receipt.exists():
            destination = absolute(json.loads(receipt.read_text())["destination"])
        else:
            branch = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=source, capture_output=True, text=True).stdout.strip()
            destination = absolute(str(layout.default_path(branch or source.name)))
        if any(receipt.is_relative_to(p) for p in (source, destination)):
            raise WorktreeError("Receipt must stay outside source and destination")
        if args.apply:
            result = execute(layout, source, destination, receipt)
        else:
            validate_source(layout, source, destination)
            _, store = relocation(read_registry(), str(source), str(destination))
            result = {"schema": "git-worktree-relocation/1", "stage": "preview", "source": str(source),
                      "destination": str(destination), "receipt": str(receipt), "zpc_store": store,
                      "git": git_facts(source), "contents": fingerprint(source, destination),
                      "external_acceptance": "must verify owners, Coord, Holy restore paths and inbound/build references before apply"}
        print(json.dumps({"ok": True, **result}, indent=2))
        return 0
    except (WorktreeError, BindingError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc), "receipt": args.receipt}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

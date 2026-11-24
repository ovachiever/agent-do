"""Owner-controlled ZPC bindings. All agent-git writers share this lock.

The registry stays outside repositories. Readers keep their existing format
and ownership checks; repository content cannot select a memory store.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sys
import tempfile


class BindingError(Exception):
    pass


def ours(path: Path) -> bool:
    try:
        return path.lstat().st_uid == os.getuid() == path.stat().st_uid
    except OSError:
        return False


def registry_path() -> Path:
    return Path(os.environ.get("AGENT_DO_HOME", str(Path.home() / ".agent-do"))) / "zpc/worktree-bindings.tsv"


def read_registry() -> str:
    path = registry_path()
    if not os.path.lexists(path):
        return ""
    if path.is_symlink() or not ours(path) or not path.is_file():
        raise BindingError("ZPC binding registry is not an owned regular file")
    return path.read_text(encoding="utf-8")


@contextmanager
def locked_registry():
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not ours(path.parent):
        raise BindingError("ZPC registry directory is not owned by this user")
    lock = path.with_suffix(".lock")
    if os.path.lexists(lock) and (lock.is_symlink() or not ours(lock)):
        raise BindingError("ZPC registry lock is not an owned regular file")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def rows(text: str):
    for line in text.splitlines():
        if line and not line.startswith("#"):
            key, sep, value = line.partition("\t")
            yield key.rstrip("/"), value.rstrip("\r/") if sep else ""


def target(text: str, key: str) -> str | None:
    matches = [v for k, v in rows(text) if k == key]
    if len(matches) > 1:
        raise BindingError(f"Duplicate ZPC bindings for {key}")
    if not matches:
        return None
    store = Path(matches[0])
    if not store.is_absolute() or store.name != ".zpc" or not store.is_dir() or not ours(store):
        raise BindingError(f"ZPC binding for {key} has no trusted, existing store")
    return str(store)


def write_registry(text: str, expected: str) -> None:
    path = registry_path()
    if path.is_symlink():
        raise BindingError("Refusing to replace a symlinked ZPC binding registry")
    if read_registry() != expected:
        raise BindingError("ZPC binding registry changed; re-plan before writing")
    fd, name = tempfile.mkstemp(prefix=".bindings-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        parent_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        temporary.unlink(missing_ok=True)


def without(text: str, key: str) -> str:
    return "".join(line for line in text.splitlines(keepends=True)
                   if line.startswith("#") or line.partition("\t")[0].rstrip("/\r\n") != key)


def relocation(text: str, source: str, destination: str) -> tuple[str, str | None]:
    if any(k == destination for k, _ in rows(text)):
        raise BindingError("Destination already has a ZPC binding; reconcile it before moving")
    if any(v == source or v.startswith(source + "/") for _, v in rows(text)):
        raise BindingError("A ZPC store inside this checkout is referenced by a binding; owner remapping is required")
    store = target(text, source)
    if store is None:
        return text, None
    result = without(text, source)
    return result + ("\n" if result and not result.endswith("\n") else "") + f"{destination}\t{store}\n", store


def main() -> int:
    try:
        command, *args = sys.argv[1:]
        if command == "bind":
            root, destination = (Path(a).absolute() for a in args)
            if os.path.lexists(destination / ".zpc"):
                return 1
            with locked_registry():
                old = read_registry()
                store = root / ".zpc"
                if not (store.is_dir() and ours(store)):
                    existing = target(old, str(root))
                    if existing is None:
                        return 1
                    store = Path(existing)
                if any(c in str(destination) + str(store) for c in "\t\n\r"):
                    return 1
                new = without(old, str(destination))
                new += ("\n" if new and not new.endswith("\n") else "") + f"{destination}\t{store}\n"
                write_registry(new, old)
            print(store, end="")
        elif command == "unbind":
            key = str(Path(args[0]).absolute())
            if not registry_path().exists():
                return 0
            with locked_registry():
                old = read_registry()
                new = without(old, key)
                if old != new:
                    write_registry(new, old)
        else:
            raise BindingError("Unknown binding operation")
        return 0
    except (BindingError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

"""Git snapshot selection and deterministic hygiene reports."""

from __future__ import annotations

import argparse
import difflib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys

import profile as policy
import rules

HERE = Path(__file__).resolve().parent


def root_path():
    return Path(
        os.fsdecode(policy.git(None, "rev-parse", "--show-toplevel")).rstrip("\n")
    )


def names(raw):
    return [os.fsdecode(x) for x in raw.split(b"\0") if x]


def index_entries(root):
    result = {}
    for row in policy.git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if row:
            header, path = row.split(b"\t", 1)
            mode, oid, stage = header.split()
            if stage != b"0":
                raise ValueError(
                    "Unmerged index entries must be resolved before scanning"
                )
            result[os.fsdecode(path)] = (mode.decode(), oid.decode())
    return result


def blobs(root, oids):
    oids = sorted({oid for oid in oids if oid and set(oid) != {"0"}})
    if not oids:
        return {}
    raw = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input=("\n".join(oids) + "\n").encode(),
        capture_output=True,
    )
    if raw.returncode:
        raise ValueError("Cannot read Git blobs")
    result, offset = {}, 0
    for expected in oids:
        end = raw.stdout.index(b"\n", offset)
        header = raw.stdout[offset:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise ValueError("Expected a readable Git blob: " + expected)
        size = int(header[2])
        result[expected] = raw.stdout[end + 1 : end + 1 + size]
        offset = end + size + 2
    return result


def decode(raw):
    return "" if b"\0" in raw else raw.decode("utf-8", "replace")


def changes(root, *args):
    fields = policy.git(
        root,
        *args,
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "-z",
        "--",
    ).split(b"\0")
    result = []
    for i in range(0, len(fields) - 1, 2):
        header = fields[i].split()
        if len(header) != 5:
            raise ValueError("Unexpected Git raw diff record")
        oldmode, mode, old, new, status = (x.decode() for x in header)
        result.append(
            {
                "path": os.fsdecode(fields[i + 1]),
                "mode": mode,
                "oldmode": oldmode.lstrip(":"),
                "old": old,
                "new": new,
                "status": status,
            }
        )
    return result


def added_lines(old, new):
    result = set()
    for tag, _, _, start, end in difflib.SequenceMatcher(
        None, old.splitlines(), new.splitlines(), autojunk=False
    ).get_opcodes():
        if tag in ("insert", "replace"):
            result.update(range(start + 1, end + 1))
    return result


def report(visibility="private", source="unresolved"):
    return {
        "schema": "hygiene-audit-v1",
        "success": True,
        "clean": True,
        "visibility": visibility,
        "visibility_source": source,
        "checked_files": 0,
        "checked_docs": 0,
        "checked_commits": 0,
        "summary_by_category": {key: 0 for key in rules.CATEGORIES},
        "total_findings": 0,
        "findings": [],
        "waivers": [],
        "errors": [],
    }


def finish(result):
    # Multiple selected snapshots may expose the same occurrence. Commit identity
    # stays part of a finding so distinct historical occurrences remain visible.
    for key in ("findings", "waivers"):
        seen, unique = set(), []
        for item in result[key]:
            encoded = json.dumps(item, sort_keys=True)
            if encoded not in seen:
                seen.add(encoded)
                unique.append(item)
        result[key] = unique
    result["summary_by_category"] = {
        key: sum(x["category"] == key for x in result["findings"])
        for key in rules.CATEGORIES
    }
    result["total_findings"] = len(result["findings"])
    result["success"] = not result["errors"]
    result["clean"] = result["success"] and not result["total_findings"]
    return result


def record(result, hits, text, profile, commit=None):
    findings, waivers = rules.apply_waivers(hits, text, profile)
    if commit:
        for item in findings + waivers:
            item["commit"] = commit
    result["findings"].extend(findings)
    result["waivers"].extend(waivers)


def local_path(root, name):
    path = Path(name)
    if not path.is_absolute():
        path = Path.cwd() / path
    # Normalize '..' without following symlinks into another repository.
    path = Path(os.path.abspath(path))
    try:
        relative = path.relative_to(root).as_posix()
        path.resolve().relative_to(root.resolve())
    except ValueError:
        raise ValueError("Input path is outside the repository") from None
    return relative


def doc_target(root, path, target, tree=None):
    if target.startswith("/"):
        return False
    normalized = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    if normalized == ".." or normalized.startswith("../"):
        return False
    if tree is not None:
        return (
            normalized == "."
            or normalized in tree
            or any(x.startswith(normalized.rstrip("/") + "/") for x in tree)
        )
    candidate = root / normalized
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return candidate.exists()


def check_docs(root, entries, profile, result, staged=False):
    docs = sorted(path for path in entries if rules.canonical_doc(path))
    inventory_files = [
        p
        for p in ("lib/runtimes.json", "registry.yaml", "models.yaml")
        if p in entries and entries[p][0] in ("100644", "100755")
    ]
    data = (
        blobs(
            root,
            [
                entries[p][1]
                for p in docs + inventory_files
                if entries[p][0] in ("100644", "100755")
            ],
        )
        if staged
        else {}
    )

    def read_inventory_text(rel_path):
        if staged:
            oid = entries.get(rel_path, ("", ""))[1]
            return decode(data.get(oid, b""))
        target = root / rel_path
        if not target.exists() or target.is_symlink():
            return ""
        return decode(target.read_bytes())

    visible_paths = (
        set(entries)
        if staged
        else {p for p in entries if (root / p).exists() and not (root / p).is_symlink()}
    )
    inventory = rules.discover_inventory(visible_paths, read_inventory_text)
    for path in docs:
        if entries[path][0] not in ("100644", "100755"):
            continue
        file = root / path
        if staged:
            text = decode(data[entries[path][1]])
        elif not file.exists():
            continue
        elif file.is_symlink():
            continue
        else:
            text = decode(file.read_bytes())
        result["checked_docs"] += 1
        record(
            result,
            rules.scan_docs(
                path,
                text,
                lambda p, t: doc_target(root, p, t, entries if staged else None),
                inventory=inventory,
                profile=profile,
            ),
            text,
            profile,
        )


def revisions(root, args, ref_lines=None):
    if args.history:
        options = ["rev-list"]
        if args.max_commits is not None:
            options.append("--max-count=" + str(args.max_commits))
        try:
            policy.git(root, "rev-parse", "--verify", "HEAD")
        except ValueError:
            return []
        return policy.git(root, *options, "HEAD", "--").decode().splitlines()
    if args.rev_range:
        if not re.fullmatch(
            r"[^\s]+\.\.[^\s]+", args.rev_range
        ) or args.rev_range.startswith("-"):
            raise ValueError("--rev-range requires A..B")
        return policy.git(root, "rev-list", args.rev_range, "--").decode().splitlines()
    if ref_lines is not None:
        commits = set()
        for line in ref_lines.splitlines():
            fields = line.split()
            if len(fields) != 4 or any(
                not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", fields[i])
                for i in (1, 3)
            ):
                raise ValueError("Malformed pre-push ref input")
            _, local, _, remote = fields
            if set(local) == {"0"}:
                continue
            if set(remote) == {"0"}:
                selected = policy.git(
                    root, "rev-list", local, "--not", "--remotes=origin", "--"
                )
            else:
                selected = policy.git(root, "rev-list", remote + ".." + local, "--")
            commits.update(selected.decode().splitlines())
        return sorted(commits)
    try:
        policy.git(root, "rev-parse", "--verify", "HEAD")
    except ValueError:
        return []
    try:
        upstream = policy.git(root, "rev-parse", "--verify", "@{u}").decode().strip()
    except ValueError:
        return (
            policy.git(root, "rev-list", "HEAD", "--not", "--remotes=origin", "--")
            .decode()
            .splitlines()
        )
    return policy.git(root, "rev-list", upstream + "..HEAD", "--").decode().splitlines()


def scan_history(root, commits, profile, result):
    for commit in commits:
        result["checked_commits"] += 1
        metadata = policy.git(
            root, "show", "-s", "--format=%ae%x00%ce%x00%B", commit
        ).decode("utf-8", "replace")
        author, committer, message = metadata.split("\0", 2)
        record(
            result,
            rules.scan_identity(commit, author, committer, profile),
            "",
            profile,
            commit,
        )
        record(
            result,
            rules.scan_text(
                commit + ":message", message, profile, code=False, category="history"
            ),
            "",
            profile,
            commit,
        )
        tree = policy.git(root, "ls-tree", "-r", "--name-only", "-z", commit)
        for path in names(tree):
            hits = rules.scan_path(path, profile, True)
            for hit in hits:
                hit["category"] = "history"
            record(result, hits, "", profile, commit)
        rows = changes(
            root, "diff-tree", "--root", "--no-commit-id", "-r", "-m", commit
        )
        data = blobs(
            root,
            [
                row[key]
                for row in rows
                for key, mode in (("old", "oldmode"), ("new", "mode"))
                if row[mode] in ("100644", "100755", "120000")
            ],
        )
        for row in rows:
            if row["status"] == "D" or row["mode"] not in (
                "100644",
                "100755",
                "120000",
            ):
                continue
            text = decode(data[row["new"]])
            old = decode(data.get(row["old"], b""))
            result["checked_files"] += 1
            record(
                result,
                rules.scan_text(
                    row["path"], text, profile, added=added_lines(old, text)
                ),
                text,
                profile,
                commit,
            )


def scan(args, root, ref_lines=None):
    entries = index_entries(root)
    repo_config = None
    if args.staged:
        # Policy committed with the snapshot controls the staged check. An
        # unstaged policy edit must not silently waive a staged finding.
        repo_config = {}
        if ".hygiene.yaml" in entries:
            mode, oid = entries[".hygiene.yaml"]
            if mode not in ("100644", "100755"):
                raise ValueError("Repository hygiene policy must be a regular file")
            repo_config = policy.parse_config(blobs(root, [oid])[oid].decode("utf-8"))
    profile = policy.resolve(root, args.visibility, repo_config)
    result = report(profile["visibility"], profile["visibility_source"])
    check_docs_flag = args.check_docs or args.command == "audit"
    if args.unpushed or args.history:
        scan_history(root, revisions(root, args, ref_lines), profile, result)
        if args.unpushed:
            return finish(result)
    if args.staged:
        rows = changes(root, "diff", "--cached")
        check_docs_flag |= any(row["status"] in ("D", "R") for row in rows)
        data = blobs(
            root,
            [
                row[key]
                for row in rows
                for key, mode in (("old", "oldmode"), ("new", "mode"))
                if row[mode] in ("100644", "100755", "120000")
            ],
        )
        for row in rows:
            path = row["path"]
            check_docs_flag |= rules.canonical_doc(path) or rules.inventory_source(path)
            if row["status"] == "D":
                continue
            text = decode(data.get(row["new"], b""))
            old = decode(data.get(row["old"], b""))
            result["checked_files"] += 1
            record(
                result,
                rules.scan_path(path, profile, True)
                + rules.scan_text(path, text, profile, added=added_lines(old, text)),
                text,
                profile,
            )
    else:
        untracked = names(
            policy.git(root, "ls-files", "--others", "--exclude-standard", "-z")
        )
        selected = set()
        manifest = None
        created_or_deleted = set()
        if args.turn_manifest:
            manifest = json.loads(Path(args.turn_manifest).read_text())
            if not isinstance(manifest, dict) or any(
                not isinstance(manifest.get(k), list)
                or any(not isinstance(v, str) for v in manifest[k])
                for k in ("touched", "created_untracked", "deleted_or_moved")
            ):
                raise ValueError("Turn manifest requires three lists of paths")
            # Manifest paths are repository-relative, independent of the hook cwd.
            for item in manifest["touched"] + manifest["created_untracked"]:
                selected.add(local_path(root, str(root / item)))
            created_or_deleted = {
                local_path(root, str(root / item))
                for item in manifest["created_untracked"] + manifest["deleted_or_moved"]
            }
            check_docs_flag |= bool(manifest["deleted_or_moved"])
        elif args.command == "audit":
            selected.update(entries)
            selected.update(untracked)
        elif args.paths:
            for item in args.paths:
                path = local_path(root, item)
                if (root / path).is_dir():
                    selected.update(
                        x
                        for x in set(entries) | set(untracked)
                        if path == "." or x.startswith(path.rstrip("/") + "/")
                    )
                else:
                    if not (root / path).exists():
                        raise ValueError("Explicit input does not exist: " + path)
                    selected.add(path)
        else:
            selected.update(untracked)
            selected.update(names(policy.git(root, "diff", "--name-only", "-z")))
            selected.update(
                names(policy.git(root, "diff", "--cached", "--name-only", "-z"))
            )
        baseline = {}
        baseline_symlinks = set()
        if manifest:
            try:
                raw = policy.git(root, "ls-tree", "-rz", "HEAD")
            except ValueError:
                raw = b""
            for row in raw.split(b"\0"):
                if row:
                    header, path = row.split(b"\t", 1)
                    mode, kind, oid = header.split()
                    if os.fsdecode(path) in selected and kind == b"blob":
                        baseline[os.fsdecode(path)] = oid.decode()
                        if mode == b"120000":
                            baseline_symlinks.add(os.fsdecode(path))
            baseline_data = blobs(root, baseline.values())
        missing_data = blobs(
            root,
            [
                entries[path][1]
                for path in selected
                if args.command == "audit"
                and path in entries
                and entries[path][0] in ("100644", "100755", "120000")
                and not (root / path).exists()
                and not (root / path).is_symlink()
            ],
        )
        for path in sorted(selected):
            file = root / path
            check_docs_flag |= rules.canonical_doc(path) or rules.inventory_source(path)
            if not file.exists() and not file.is_symlink():
                oid = entries.get(path, ("", ""))[1]
                if oid not in missing_data:
                    continue
                content = missing_data[oid]
            elif file.is_dir() and not file.is_symlink():
                continue
            else:
                content = (
                    os.fsencode(os.readlink(file))
                    if file.is_symlink()
                    else file.read_bytes()
                )
            # A metadata-only touch has no turn delta. Compare raw Git content
            # and link kind so decoding cannot hide a real byte or target change.
            if (
                manifest
                and path in entries
                and path in baseline
                and path not in created_or_deleted
                and file.is_symlink() == (path in baseline_symlinks)
                and content == baseline_data[baseline[path]]
            ):
                continue
            text = os.fsdecode(content) if file.is_symlink() else decode(content)
            result["checked_files"] += 1
            tracked = path in entries
            # Audit includes untracked path clutter, but does not treat untracked
            # application content as published source.
            hits = rules.scan_path(path, profile, tracked)
            if args.command != "audit" or tracked:
                added = (
                    added_lines(
                        decode(baseline_data.get(baseline.get(path), b"")), text
                    )
                    if manifest
                    else None
                )
                hits += rules.scan_text(
                    path, text, profile, tracked=tracked, added=added
                )
            record(result, hits, text, profile)
        # Newly created canonical docs also participate in the documentation pass.
        entries = {
            **entries,
            **{path: ("100644", "") for path in selected if path not in entries},
        }
    if check_docs_flag:
        check_docs(root, entries, profile, result, args.staged)
    return finish(result)


def parser():
    cli = argparse.ArgumentParser(
        description="Deterministic repository hygiene checks with visible waivers."
    )
    sub = cli.add_subparsers(dest="command", required=True)
    for name in ("init", "lint", "audit", "guard"):
        child = sub.add_parser(name)
        child.add_argument("--json", action="store_true")
        visibility = child.add_mutually_exclusive_group()
        visibility.add_argument(
            "--public", dest="visibility", action="store_const", const="public"
        )
        visibility.add_argument(
            "--private", dest="visibility", action="store_const", const="private"
        )
        if name == "init":
            child.add_argument("--org-token", action="append", default=[])
            child.add_argument("--rig-token", action="append", default=[])
            child.add_argument("--public-email", action="append", default=[])
            child.add_argument("--write-repo", action="store_true")
        elif name == "guard":
            child.add_argument(
                "guard_command", choices=("check", "install", "status", "remove")
            )
            child.add_argument(
                "--hook", choices=("pre-commit", "pre-push", "all"), default="all"
            )
            child.add_argument("--stdin-file")
        else:
            child.add_argument(
                "paths",
                nargs="*" if name == "lint" else "?",
                default=[] if name == "lint" else None,
                help=argparse.SUPPRESS if name == "audit" else "files or directories",
            )
            modes = child.add_mutually_exclusive_group()
            modes.add_argument("--staged", action="store_true")
            modes.add_argument("--unpushed", action="store_true")
            modes.add_argument("--turn-manifest")
            child.add_argument("--check-docs", action="store_true")
            child.add_argument("--rev-range")
            child.add_argument("--history", action="store_true")
            child.add_argument("--max-commits", type=int)
    return cli


def emit(result, as_json):
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return
    if "findings" not in result:
        print(json.dumps(result, indent=2))
        return
    print(
        "hygiene: {visibility}; {checked_files} file snapshots, {checked_docs} docs, {checked_commits} commits; {total_findings} findings".format(
            **result
        )
    )
    for hit in result["findings"]:
        print("{category}: {path}:{line}:{column} [{rule}] {message}".format(**hit))
    for waiver in result["waivers"]:
        print("waiver: {path}:{line} [{rule}, {scope}] {reason}".format(**waiver))
    for error in result["errors"]:
        print("error: " + error, file=sys.stderr)


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        try:
            root = root_path()
        except ValueError:
            if args.command != "init":
                raise
            root = None
        if args.command == "init":
            result = policy.initialize(args, root)
        elif args.command == "guard":
            import guard

            result = guard.run(args, root)
        else:
            if args.paths and (args.staged or args.unpushed or args.turn_manifest):
                raise ValueError("Explicit paths cannot be combined with an input mode")
            if args.rev_range and not args.unpushed:
                raise ValueError("--rev-range requires --unpushed")
            if args.max_commits is not None and (
                not args.history or args.max_commits < 1
            ):
                raise ValueError(
                    "--max-commits requires --history and a positive bound"
                )
            if args.history and args.command != "audit":
                raise ValueError("--history requires audit")
            if args.command == "audit" and (
                args.paths or args.staged or args.unpushed or args.turn_manifest
            ):
                raise ValueError("audit scans the whole repository")
            result = scan(args, root)
    except (OSError, ValueError, UnicodeError) as exc:
        result = report()
        result["errors"].append(str(exc))
        finish(result)
    emit(result, args.json)
    return 2 if result.get("errors") else 1 if result.get("total_findings") else 0


if __name__ == "__main__":
    raise SystemExit(main())

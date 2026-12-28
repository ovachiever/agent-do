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

import doc_parity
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


def tree_entries(root, revision):
    result = {}
    for row in policy.git(root, "ls-tree", "-rz", revision).split(b"\0"):
        if row:
            header, path = row.split(b"\t", 1)
            mode, _, oid = header.split()
            result[os.fsdecode(path)] = (mode.decode(), oid.decode())
    return result


def snapshot_reader(root, entries, profile=None):
    """Batch the inventory's text inputs; cache any additional snapshot reads."""
    sources = {
        spec["source"]
        for spec in (profile or {}).get("inventories", [])
        if spec["kind"] != "glob"
    }
    data = blobs(
        root,
        [
            oid
            for path, (mode, oid) in entries.items()
            if mode in ("100644", "100755")
            and (
                rules.canonical_doc(path)
                or rules.inventory_source(path)
                or doc_parity.cli_manifest_source(path)
                or path in sources
            )
        ],
    )

    def read(path):
        mode, oid = entries.get(path, ("", ""))
        if mode not in ("100644", "100755"):
            return ""
        if oid not in data:
            data.update(blobs(root, [oid]))
        return decode(data[oid])

    return read


def disk_text(root, path):
    target = root / path
    if not target.is_file() or target.is_symlink():
        return ""
    return decode(target.read_bytes())


def check_docs(root, entries, profile, result, staged=False, read_snapshot_text=None):
    snapshot = staged or read_snapshot_text is not None
    read = read_snapshot_text or (
        snapshot_reader(root, entries, profile)
        if staged
        else lambda path: disk_text(root, path)
    )
    visible_paths = {
        path
        for path, (mode, _) in entries.items()
        if mode in ("100644", "100755")
        and (snapshot or ((root / path).is_file() and not (root / path).is_symlink()))
    }
    inventory = rules.discover_inventory(visible_paths, read, profile=profile)
    for path in sorted(visible_paths):
        if not rules.canonical_doc(path):
            continue
        text = read(path)
        result["checked_docs"] += 1
        record(
            result,
            rules.scan_docs(
                path,
                text,
                lambda p, t: doc_target(root, p, t, entries if snapshot else None),
                inventory=inventory,
                profile=profile,
                include_cli=False,
            ),
            text,
            profile,
        )
    for hit in doc_parity.scan_cli_parity(inventory):
        record(result, [hit], read(hit["path"]), profile)


def resolve_commit(root, revision):
    return (
        policy.git(
            root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"
        )
        .decode()
        .strip()
    )


def remote_base(root, target):
    for ref in (
        "refs/remotes/origin/HEAD",
        "refs/remotes/origin/main",
        "refs/remotes/origin/master",
    ):
        try:
            remote = resolve_commit(root, ref)
            return policy.git(root, "merge-base", remote, target).decode().strip()
        except ValueError:
            continue
    return None


def push_updates(ref_lines):
    updates = []
    for line in ref_lines.splitlines():
        fields = line.split()
        if len(fields) != 4 or any(
            not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", fields[i])
            for i in (1, 3)
        ):
            raise ValueError("Malformed pre-push ref input")
        _, local, _, remote = fields
        if set(local) != {"0"}:
            updates.append((local, remote if set(remote) != {"0"} else None))
    return updates


def revision_range(root, value):
    match = re.fullmatch(r"([^\s]+?)(\.{2,3})([^\s]+)", value)
    if not match or value.startswith("-"):
        raise ValueError("--rev-range requires A..B or A...B")
    base, target = resolve_commit(root, match[1]), resolve_commit(root, match[3])
    if match[2] == "...":
        base = policy.git(root, "merge-base", base, target).decode().strip()
    return target, base


def outgoing_pairs(root, args, ref_lines):
    if ref_lines is not None:
        return sorted(
            {
                (
                    resolve_commit(root, target),
                    resolve_commit(root, base) if base else remote_base(root, target),
                )
                for target, base in push_updates(ref_lines)
            },
            key=lambda pair: (pair[0], pair[1] or ""),
        )
    if args.rev_range:
        return [revision_range(root, args.rev_range)]
    try:
        target = resolve_commit(root, "HEAD")
    except ValueError:
        return []
    try:
        base = resolve_commit(root, "@{u}")
    except ValueError:
        base = remote_base(root, target)
    return [(target, base)]


def tree_profile(root, entries, read, args, fallback):
    if ".hygiene.yaml" not in entries:
        return fallback
    if entries[".hygiene.yaml"][0] not in ("100644", "100755"):
        raise ValueError("Repository hygiene policy must be a regular file")
    return policy.resolve(
        root, args.visibility, policy.parse_config(read(".hygiene.yaml"))
    )


def check_outgoing_docs(root, args, ref_lines, profile, result):
    snapshots = {}

    def snapshot(oid):
        if oid not in snapshots:
            entries = tree_entries(root, oid)
            read = snapshot_reader(root, entries, profile)
            selected_profile = tree_profile(root, entries, read, args, profile)
            snapshots[oid] = entries, read, selected_profile
        return snapshots[oid]

    checked = set()
    for target, base in outgoing_pairs(root, args, ref_lines):
        entries, read, selected_profile = snapshot(target)
        if target not in checked:
            check_docs(root, entries, selected_profile, result, read_snapshot_text=read)
            checked.add(target)
        if base and base != target:
            base_entries, base_read, base_profile = snapshot(base)
            changed = names(
                policy.git(root, "diff", "--name-only", "-z", base, target, "--")
            )
            hits = doc_parity.scan_branch_coupling(
                entries,
                read,
                changed,
                base_entries,
                base_read,
                profile=selected_profile,
                base_profile=base_profile,
                raw=True,
            )
            for hit in hits:
                record(result, [hit], read(hit["path"]), selected_profile)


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
        target, base = revision_range(root, args.rev_range)
        return (
            policy.git(root, "rev-list", base + ".." + target, "--")
            .decode()
            .splitlines()
        )
    if ref_lines is not None:
        commits = set()
        for local, remote in push_updates(ref_lines):
            if remote is None:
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
            check_outgoing_docs(root, args, ref_lines, profile, result)
            return finish(result)
    if args.staged:
        rows = changes(root, "diff", "--cached")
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
            text = decode(data.get(row["new"], b""))
            old = decode(data.get(row["old"], b""))
            check_docs_flag |= rules.doc_trigger_path(
                path, row["status"], text
            ) or rules.doc_trigger_path(path, text=old)
            if row["status"] == "D":
                continue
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
            if manifest.get("baseline_head") is not None and not isinstance(
                manifest["baseline_head"], str
            ):
                raise ValueError("Turn manifest baseline_head must be a string or null")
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
        structural_status = {path: "??" for path in untracked}
        for row in changes(root, "diff", "--cached"):
            structural_status[row["path"]] = row["status"]
        if manifest:
            structural_status.update(
                {path: "created_untracked" for path in manifest["created_untracked"]}
            )
        baseline = {}
        baseline_symlinks = set()
        if manifest:
            base_ref = (
                manifest["baseline_head"] if "baseline_head" in manifest else "HEAD"
            )
            try:
                raw = (
                    policy.git(root, "ls-tree", "-rz", base_ref)
                    if base_ref is not None
                    else b""
                )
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
        prior_data = blobs(
            root,
            [
                entries[path][1]
                for path in selected
                if path in entries
                and entries[path][0] in ("100644", "100755")
                and doc_parity.cli_manifest_source(path)
            ],
        )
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
            check_docs_flag |= rules.doc_trigger_path(path, structural_status.get(path))
            if not file.exists() and not file.is_symlink():
                check_docs_flag = True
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
            if not file.is_symlink():
                check_docs_flag |= rules.doc_trigger_path(path, text=decode(content))
                prior_oid = entries.get(path, ("", ""))[1]
                check_docs_flag |= rules.doc_trigger_path(
                    path, text=decode(prior_data.get(prior_oid, b""))
                )
                if path in baseline:
                    check_docs_flag |= rules.doc_trigger_path(
                        path, text=decode(baseline_data[baseline[path]])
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
    if (
        getattr(args, "review", False)
        and not result["findings"]
        and not result["errors"]
    ):
        import first_principles_review

        review_manifest = manifest
        if args.paths:
            review_manifest = {
                "touched": sorted(selected),
                "created_untracked": [],
                "deleted_or_moved": [],
            }
        try:
            review = first_principles_review.review_turn_or_diff(
                root, review_manifest, timeout_seconds=120.0
            )
        except (TimeoutError, subprocess.TimeoutExpired):
            review = {"executed": False, "verdict": "block", "skipped": "timeout"}
            result["errors"].append(
                "Architectural review exceeded the 120s budget; no receipt recorded"
            )
        result["review"] = {
            key: review.get(key)
            for key in ("executed", "verdict", "model", "family", "skipped")
        }
        for hit in review.get("findings", []):
            result["findings"].append(
                rules.finding(
                    "code_slop",
                    "first-principles-shortcut",
                    hit["path"],
                    line=hit["line"],
                    message=hit["message"],
                    remediation=hit["remediation"],
                )
            )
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
            if name == "lint":
                child.add_argument(
                    "--review",
                    action="store_true",
                    help="review substantive interactive changes with a rival model lab",
                )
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
            if getattr(args, "review", False) and (args.staged or args.unpushed):
                raise ValueError(
                    "--review requires working-tree inputs, not --staged or --unpushed"
                )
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

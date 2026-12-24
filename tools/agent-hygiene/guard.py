"""Enforcing Git hooks that retain sibling hook bodies and pre-push stdin."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import stat
import sys

import hygiene
import profile as policy

START = "# >>> agent-do hygiene guard >>>\n"
END = "# <<< agent-do hygiene guard <<<\n"


def hook_directory(root):
    path = Path(
        os.fsdecode(policy.git(root, "rev-parse", "--git-path", "hooks")).rstrip("\n")
    )
    return path if path.is_absolute() else root / path


def strip_block(content):
    if START not in content and END not in content:
        return content, False
    if (
        content.count(START) != 1
        or content.count(END) != 1
        or content.index(END) < content.index(START)
    ):
        raise ValueError("Incomplete or duplicate hygiene guard block")
    start = content.index(START)
    end = content.index(END) + len(END)
    return content[:start] + content[end:], True


def block(hook):
    dispatcher = hygiene.HERE.parents[1] / "agent-do"
    command = shlex.quote(str(dispatcher)) + " hygiene guard check --hook " + hook
    if hook == "pre-commit":
        body = "if " + command + "; then :; else exit $?; fi\n"
    else:
        # Open the captured file on fd 0 before unlinking it. The original hook
        # receives the exact input bytes and retains ownership of its own traps.
        body = (
            'agent_hygiene_stdin=$(mktemp "${TMPDIR:-/tmp}/agent-hygiene.XXXXXX") || exit 2\n'
            'if cat > "$agent_hygiene_stdin"; then :; else\n'
            '  rm -f "$agent_hygiene_stdin"; exit 2\nfi\n'
            f'if {command} --stdin-file "$agent_hygiene_stdin"; then :; else\n'
            "  agent_hygiene_status=$?\n"
            '  rm -f "$agent_hygiene_stdin"; exit "$agent_hygiene_status"\nfi\n'
            'exec 0< "$agent_hygiene_stdin"\n'
            'rm -f "$agent_hygiene_stdin"\n'
            "unset agent_hygiene_stdin\n"
        )
    return START + body + END


def manage(root, action, hook):
    directory = hook_directory(root)
    selected = ("pre-commit", "pre-push") if hook == "all" else (hook,)
    plans, receipts = [], []
    # Validate both hooks before changing either one.
    for name in selected:
        path = directory / name
        if path.is_symlink():
            raise ValueError(
                name + " is a symlink; integrate the check in its owning hook"
            )
        exists = path.exists()
        content = path.read_text() if exists else "#!/bin/sh\n"
        clean, installed = strip_block(content)
        receipts.append({"hook": name, "path": str(path), "installed": installed})
        if action == "status" or (action == "remove" and not installed):
            continue
        first, separator, body = clean.partition("\n")
        interpreter = shlex.split(first[2:]) if first.startswith("#!") else []
        if interpreter and Path(interpreter[0]).name == "env":
            interpreter = interpreter[1:]
            if interpreter[:1] == ["-S"]:
                interpreter = interpreter[1:]
        if not interpreter or Path(interpreter[0]).name not in (
            "sh",
            "bash",
            "dash",
            "ksh",
            "zsh",
        ):
            raise ValueError(
                name + " is not a shell hook; integrate the check in its owning hook"
            )
        updated = (
            first
            + (separator or "\n")
            + (block(name) if action == "install" else "")
            + body
        )
        mode = stat.S_IMODE(path.stat().st_mode) if exists else 0o755
        plans.append((path, updated, mode | 0o111 if action == "install" else mode))
        receipts[-1].update(installed=action == "install", changed=updated != content)
    for path, content, mode in plans:
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(mode)
    return {
        "schema": "hygiene-guard-v1",
        "success": True,
        "command": action,
        "hooks": receipts,
    }


def check(root, hook, visibility=None, stdin_file=None):
    if os.environ.get("AGENT_DO_HYGIENE") == "0":
        print(
            "hygiene guard: emergency bypass AGENT_DO_HYGIENE=0; checks were not run.",
            file=sys.stderr,
        )
        result = hygiene.report()
        result.update(clean=None, bypassed=True)
        return result
    merged = None
    for selected in ("pre-commit", "pre-push") if hook == "all" else (hook,):
        args = hygiene.parser().parse_args(
            ["lint", "--staged" if selected == "pre-commit" else "--unpushed"]
        )
        args.visibility = visibility
        ref_lines = None
        if selected == "pre-push":
            if stdin_file:
                ref_lines = Path(stdin_file).read_text()
            elif hook == "pre-push" and not sys.stdin.isatty():
                ref_lines = sys.stdin.read()
        result = hygiene.scan(args, root, ref_lines)
        if selected == "pre-commit":
            result["findings"] = [
                hit
                for hit in result["findings"]
                if hit["category"] in ("leakage", "sprawl", "doc_rot")
            ]
        else:
            result["findings"] = [
                hit
                for hit in result["findings"]
                if hit["category"] == "doc_rot"
                or hit["rule"]
                in (
                    "secret-literal",
                    "machine-user-path",
                    "org-or-rig-token",
                    "private-network-ip",
                    "public-git-identity",
                    "public-workflow-tracking",
                )
            ]
        if merged is None:
            merged = result
        else:
            for key in ("findings", "waivers", "errors"):
                merged[key].extend(result[key])
            for key in ("checked_files", "checked_docs", "checked_commits"):
                merged[key] += result[key]
    return hygiene.finish(merged)


def run(args, root):
    if args.guard_command == "check":
        return check(root, args.hook, args.visibility, args.stdin_file)
    if args.stdin_file:
        raise ValueError("--stdin-file applies only to guard check")
    return manage(root, args.guard_command, args.hook)

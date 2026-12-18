"""Inspect, question, edit and selectively undo Web, native apps, PDFs and workbooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from glass_core import GlassConflictError, GlassError, classify_target
from glass_harness import DEFAULT_MODEL, MODEL_CHOICES, HARNESS_CHOICES, EFFORT_CHOICES

VERBS = ("open", "inspect", "ask", "apply", "undo")


def build_parser():
    parser = argparse.ArgumentParser(prog="agent-do glass", description=__doc__)
    commands = parser.add_subparsers(dest="verb", required=True)
    for verb in VERBS:
        command = commands.add_parser(
            verb,
            help={
                "open": "Open the interactive Glass surface",
                "inspect": "Snapshot landmarks, threads and transaction history",
                "ask": "Ask or challenge without changing the target",
                "apply": "Verify and apply an edit, optionally from a thread",
                "undo": "List changes or selectively revert a transaction",
            }[verb],
        )
        command.add_argument("target", nargs="?")
        native = command.add_mutually_exclusive_group()
        native.add_argument(
            "--ios", nargs="?", const=True, default=False, metavar="BUNDLE_ID"
        )
        native.add_argument("--app", metavar="NAME_OR_PID")
        command.add_argument("--json", action="store_true")
        if verb in {"open", "inspect", "ask", "apply"}:
            command.add_argument("--metro", nargs="?", const="http://localhost:8081")
            command.add_argument("--design", type=Path)
            command.add_argument("--session")
            command.add_argument("--cdp", type=int)
        if verb in {"inspect", "ask", "apply"}:
            command.add_argument("--select")
        if verb in {"ask", "apply"}:
            command.add_argument(
                "text",
                nargs="?",
                metavar="QUESTION" if verb == "ask" else "INSTRUCTION",
            )
        if verb in {"open", "ask", "apply"}:
            command.add_argument(
                "--model", choices=MODEL_CHOICES, default=DEFAULT_MODEL
            )
            command.add_argument("--harness", choices=HARNESS_CHOICES, default="auto")
            command.add_argument("--effort", choices=EFFORT_CHOICES)
        if verb == "ask":
            command.add_argument("--thread")
        if verb == "apply":
            command.add_argument("--from-thread")
        if verb in {"open", "apply"}:
            command.add_argument("--source", type=Path)
        if verb == "open":
            command.add_argument("--page", type=int, default=1)
            command.add_argument("--sheet")
            command.add_argument("--watch", action="store_true")
            mode = command.add_mutually_exclusive_group()
            mode.add_argument("--apply", action="store_true")
            mode.add_argument("--passive", action="store_true")
        if verb == "undo":
            command.add_argument("tx_id", nargs="?")
            command.add_argument("--list", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None):
    values = list(sys.argv[1:] if argv is None else argv)
    if values and values[0] not in (*VERBS, "-h", "--help"):
        values.insert(0, "open")
    try:
        args = build_parser().parse_args(values)
    except SystemExit as exc:
        return int(exc.code)
    try:
        native = (
            args.ios or args.app or (getattr(args, "metro", None) and not args.target)
        )
        if native and args.verb in {"ask", "apply", "undo"}:
            key = "tx_id" if args.verb == "undo" else "text"
            if args.target and not getattr(args, key):
                setattr(args, key, args.target)
                args.target = None
        if native and args.target:
            raise GlassError("Choose a native target or a URL/file")
        target = classify_target(
            args.target,
            ios=args.ios or bool(native and not args.app),
            app=args.app,
            metro=getattr(args, "metro", None),
        )
        if args.verb == "open":
            if target.kind in {"web", "native_app"}:
                from glass_web_app import run_canvas

                args.url = args.target
                return run_canvas(args)
            from glass_session import GlassSession, open_document

            return open_document(GlassSession(target, args), args)
        from glass_session import GlassSession

        session = GlassSession(target, args)
        if args.verb == "inspect":
            result = session.inspect(args.select)
        elif args.verb == "ask":
            result = session.ask(args.text or "", args.select, thread_id=args.thread)
        elif args.verb == "apply":
            result = session.apply(
                args.text or "", args.select, from_thread=args.from_thread
            )
        else:
            result = session.history() if args.list else session.undo(args.tx_id)
        print(json.dumps({"success": True, "verb": args.verb, **result}, default=str))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "success": False,
                    "verb": args.verb,
                    "error": str(exc),
                    **(
                        {"conflicting_tx_ids": exc.tx_ids}
                        if isinstance(exc, GlassConflictError)
                        else {}
                    ),
                }
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

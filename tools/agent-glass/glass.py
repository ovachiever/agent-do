"""Open, inspect, ask, apply and undo across 16 Glass surfaces.

Work with PDF documents, Excel workbooks, Web pages, iOS Simulator/macOS apps,
slide decks, Word/Pages documents, Obsidian/Canvas, SVG/raster visual assets,
databases/SQL, Apple Numbers, Jupyter notebooks, LaTeX/Typst, audio/video media,
comms drafts, Android/SwiftUI previews and parametric 3D/CAD.
"""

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
        command.add_argument("--session", help="Named conversation and undo workspace")
        if verb in {"open", "inspect", "ask", "apply"}:
            command.add_argument("--metro", nargs="?", const="http://localhost:8081")
            command.add_argument("--design", type=Path)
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
            command.add_argument(
                "--effort",
                choices=EFFORT_CHOICES,
                help="auto adapts effort to the selected target (default)",
            )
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
            lifecycle = command.add_mutually_exclusive_group()
            lifecycle.add_argument(
                "--fresh",
                action="store_true",
                help="Clear threads, keeping edits and undo history",
            )
            lifecycle.add_argument(
                "--reset",
                action="store_true",
                help="Revert all edits and clear threads and history",
            )
        if verb == "undo":
            command.add_argument("tx_id", nargs="?")
            action = command.add_mutually_exclusive_group()
            action.add_argument("--list", action="store_true")
            action.add_argument("--checkpoint", nargs="?", const="", metavar="LABEL")
            action.add_argument("--revert", metavar="TARGET")
            action.add_argument(
                "--export", dest="export_path", type=Path, metavar="PATH"
            )
            command.add_argument("--from", dest="source_id", metavar="TARGET")
            action.add_argument(
                "--all", action="store_true", help="Revert all active transactions"
            )
            action.add_argument(
                "--lock-baseline",
                action="store_true",
                help="Keep current files and clear undo history",
            )
            command.add_argument("--clear-threads", action="store_true")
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
        if args.verb == "open" and args.reset and args.passive:
            raise GlassError("--reset cannot be combined with --passive")
        if args.verb == "undo":
            if args.tx_id and (
                args.list
                or args.all
                or args.lock_baseline
                or args.checkpoint is not None
                or args.revert
                or args.export_path
            ):
                raise GlassError("tx_id cannot be combined with another undo action")
            if args.source_id and not args.export_path:
                raise GlassError("--from requires --export")
            if args.list and args.clear_threads:
                raise GlassError("--list cannot be combined with --clear-threads")
            if args.clear_threads and (
                args.checkpoint is not None or args.revert or args.export_path
            ):
                raise GlassError(
                    "--clear-threads must be a separate action from checkpoint, restore or export"
                )
        target = classify_target(
            args.target,
            ios=args.ios or bool(native and not args.app),
            app=args.app,
            metro=getattr(args, "metro", None),
            session=getattr(args, "session", None),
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
        try:
            if args.verb == "inspect":
                result = session.inspect(args.select)
            elif args.verb == "ask":
                result = session.ask(
                    args.text or "", args.select, thread_id=args.thread
                )
            elif args.verb == "apply":
                result = session.apply(
                    args.text or "", args.select, from_thread=args.from_thread
                )
            else:
                if args.checkpoint is not None:
                    result = session.save_checkpoint(args.checkpoint)
                elif args.revert:
                    result = session.revert_to(args.revert)
                elif args.export_path:
                    result = session.export_copy(
                        args.export_path, source_id=args.source_id or "current"
                    )
                elif args.list:
                    result = session.history()
                elif args.all:
                    result = session.revert_all(clear_threads=args.clear_threads)
                else:
                    if args.lock_baseline:
                        result = session.lock_baseline()
                    elif args.tx_id or not args.clear_threads:
                        result = session.undo(args.tx_id)
                    else:
                        result = {}
                    if args.clear_threads:
                        result.update(session.clear_threads())
            print(
                json.dumps({"success": True, "verb": args.verb, **result}, default=str)
            )
            return 0
        finally:
            session.close()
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

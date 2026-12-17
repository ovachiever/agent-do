"""Stateless design invariant engine: DESIGN.md tokens/archetypes, composable assets, live DOM canvas, and 3-pass rendered physics + spatial vision audit."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from design_asset import run_asset
from design_audit import run_audit
from design_browser import DesignError
from design_native_bridge import NativeBridgeError
from design_canvas import run_canvas
from design_init import run_init


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
        if parsed > 0:
            return parsed
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected a positive integer")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-do design",
        description=__doc__,
    )
    commands = parser.add_subparsers(dest="verb", required=True)

    init_cmd = commands.add_parser(
        "init",
        help="Scaffold or lint root DESIGN.md, export CSS/Tailwind tokens, and deal /proto-1..3 archetype briefs",
    )
    init_mode = init_cmd.add_mutually_exclusive_group()
    init_mode.add_argument(
        "--explore",
        type=_positive_int,
        metavar="N",
        help="Deal N orthogonal human (archetype, macrostructure) briefs for live /proto-1..N routes",
    )
    init_mode.add_argument(
        "--branch",
        type=_positive_int,
        metavar="IDX",
        help="Deal finer Round-2 mutations around survivor prototype IDX",
    )
    init_mode.add_argument(
        "--lock",
        type=_positive_int,
        metavar="IDX",
        help="Promote /proto-IDX, delete losing prototype routes cleanly, and lock DESIGN.md",
    )
    init_cmd.add_argument(
        "--archetype",
        metavar="SLUG",
        help="Explicitly seed DESIGN.md from a named human material archetype slug",
    )
    init_cmd.add_argument(
        "--mode",
        choices=("operate", "persuade", "read", "experience"),
        help="Pin primary interaction mode when dealing archetypes (operate, persuade, read, or experience)",
    )
    init_cmd.add_argument(
        "--brief",
        metavar="TEXT",
        help="Explicit domain brief text to anchor archetype scoring and voice copy",
    )
    init_cmd.add_argument(
        "--lint",
        action="store_true",
        help="Validate DESIGN.md against canonical section, token, contrast, and craft rules without writing",
    )
    init_cmd.add_argument(
        "--dir",
        type=Path,
        default=Path("."),
        metavar="PATH",
        help="Target repository directory (default: current working directory)",
    )
    init_cmd.add_argument(
        "--json", action="store_true", help="Emit structured JSON output"
    )
    init_cmd.add_argument(
        "--target", choices=("auto", "web", "rn", "swiftui", "all"), default="auto"
    )

    asset_cmd = commands.add_parser(
        "asset",
        help="Generate composable layered SVGs, RGBA depth-decomposed plates, or credited Wikimedia photography",
    )
    asset_cmd.add_argument(
        "kind",
        choices=("svg", "layers", "photo"),
        help="Asset pipeline: layered SVG, RGBA depth plates, or CC0/CC-BY photography",
    )
    asset_cmd.add_argument(
        "query", help="Generation prompt or Wikimedia/local search query"
    )
    asset_cmd.add_argument(
        "--out", type=Path, metavar="DIR", help="Output directory for generated assets"
    )
    asset_cmd.add_argument(
        "--design",
        type=Path,
        metavar="PATH",
        help="Path to DESIGN.md (default: ./DESIGN.md)",
    )
    asset_cmd.add_argument(
        "--aspect", metavar="RATIO", help="Target aspect ratio (e.g. 16:9, 4:3, 1:1)"
    )
    asset_cmd.add_argument(
        "--plates",
        type=_positive_int,
        metavar="N",
        help="Number of RGBA depth plates for layers",
    )
    asset_cmd.add_argument(
        "--pure-vector",
        action="store_true",
        help="Emit pure vector paths without raster plates",
    )
    asset_cmd.add_argument(
        "--from",
        dest="from_dir",
        type=Path,
        metavar="DIR",
        help="Import photography from local directory",
    )
    asset_cmd.add_argument(
        "--json", action="store_true", help="Emit structured JSON output"
    )

    canvas_cmd = commands.add_parser(
        "canvas",
        help="Inject Shadow-DOM live canvas HUD with React 18/19 source mapping and token-snapped CSS drags",
    )
    canvas_cmd.add_argument(
        "url", nargs="?", help="Live application URL to open with the canvas HUD"
    )
    canvas_cmd.add_argument(
        "--ios",
        nargs="?",
        const=True,
        default=False,
        metavar="BUNDLE_ID",
        help="Attach transparent macOS Glass HUD to booted iOS Simulator (optionally launching BUNDLE_ID)",
    )
    canvas_cmd.add_argument(
        "--metro",
        nargs="?",
        const="http://localhost:8081",
        default=None,
        metavar="URL",
        help="Connect Metro inspector/SourceMap bridge for React Native / Expo live component resolution",
    )
    canvas_cmd.add_argument(
        "--app",
        metavar="NAME_OR_PID",
        help="Attach transparent macOS Glass HUD to any macOS desktop app window by name or PID",
    )
    canvas_cmd.add_argument(
        "--watch",
        action="store_true",
        help="Stream forensic annotations and tokenDiff JSONL; live-edits source by default",
    )
    live_mode = canvas_cmd.add_mutually_exclusive_group()
    live_mode.add_argument(
        "--apply",
        action="store_true",
        help="Live-edit source files from canvas notes, token tweaks, and reorders (default with --watch)",
    )
    live_mode.add_argument(
        "--passive",
        action="store_true",
        help="With --watch, only log canvas events; never write source files",
    )
    canvas_cmd.add_argument(
        "--cdp",
        type=_positive_int,
        metavar="PORT",
        help="Attach to an existing Chrome CDP port",
    )
    canvas_cmd.add_argument(
        "--session", metavar="NAME", help="Named agent-browse session to use"
    )
    canvas_cmd.add_argument(
        "--design",
        type=Path,
        metavar="PATH",
        help="Path to DESIGN.md (default: ./DESIGN.md)",
    )
    canvas_cmd.add_argument(
        "--json", action="store_true", help="Emit structured JSON output"
    )

    audit_cmd = commands.add_parser(
        "audit",
        help="Run <100ms static AST template-cliche checks (--fast) or 375/768/1440 rendered DOM physics + spatial vision audit",
    )
    audit_cmd.add_argument(
        "url",
        nargs="?",
        help="Live URL or HTML file to audit across responsive viewports",
    )
    audit_cmd.add_argument(
        "--fast",
        nargs="+",
        type=Path,
        metavar="FILE",
        help="Run sub-100ms offline token, contrast, and template-cliche checks on source files without a browser",
    )
    audit_cmd.add_argument(
        "--routes",
        metavar="CSV",
        help="Comma-separated routes to audit against base URL",
    )
    audit_cmd.add_argument(
        "--bolder",
        metavar="SELECTOR",
        help="Run focal hierarchy amplification check on selector",
    )
    audit_cmd.add_argument(
        "--design",
        type=Path,
        metavar="PATH",
        help="Path to DESIGN.md (default: ./DESIGN.md)",
    )
    audit_cmd.add_argument(
        "--viewports",
        default="375x812,768x1024,1440x900",
        metavar="CSV",
        help="Comma-separated WIDTHxHEIGHT viewports (default: 375x812,768x1024,1440x900)",
    )
    audit_cmd.add_argument(
        "--no-vision",
        action="store_true",
        help="Skip Pass 1 multimodal spatial vision critique",
    )
    audit_cmd.add_argument(
        "--json", action="store_true", help="Emit structured JSON output"
    )
    audit_cmd.add_argument(
        "--ios", nargs="?", const=True, default=False, metavar="BUNDLE_ID"
    )
    audit_cmd.add_argument("--app", metavar="NAME_OR_PID")
    audit_cmd.add_argument(
        "--appearances",
        metavar="CSV",
        default="current",
        help="Simulator appearances to audit (current or light,dark)",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "init": run_init,
        "asset": run_asset,
        "canvas": run_canvas,
        "audit": run_audit,
    }
    try:
        return int(dispatch[args.verb](args))
    except (
        DesignError,
        NativeBridgeError,
        NotImplementedError,
        OSError,
        ValueError,
    ) as exc:
        print(
            json.dumps({"success": False, "verb": args.verb, "error": str(exc)}),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

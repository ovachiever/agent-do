#!/usr/bin/env python3
"""Explicit operator entry for v2 tripwires. No inferred lease or evidence."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import triggers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("store")
    parser.add_argument("root")
    for field in ("rule", "why", "category", "verified-at", "expires-at", "code-anchor"):
        parser.add_argument("--" + field)
    parser.add_argument("--lease-days", type=int)
    parser.add_argument("--when", action="append", default=[])
    args = parser.parse_args()
    row = {key: value for key, value in vars(args).items() if key not in ("store", "root") and value is not None}
    try:
        if "code_anchor" in row:
            row["code_anchor"] = json.loads(row["code_anchor"])
        row["date"] = row.get("verified_at")
        row["takeaway"] = row.get("rule")
        print(json.dumps(triggers.append_tripwire(Path(args.store), row, Path(args.root))))
    except (triggers.TriggerError, ValueError) as exc:
        print(f"Tripwire refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

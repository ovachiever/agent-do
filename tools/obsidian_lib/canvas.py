#!/usr/bin/env python3
"""JSON Canvas 1.0 engine, hierarchical auto-layout, and portable HTML/SVG/MD exporters.

Implements https://jsoncanvas.org/spec/1.0/ for agent-obsidian:
- Strict schema validation + broken vault file detection
- Markdown-aware card measurement so text/code/tables never clip into scrollbars
- Hierarchical band + cycle-safe Sugiyama DAG + balanced multi-column grid packing
- Mermaid flowchart importer (`flowchart`/`graph` + `subgraph`)
- Incremental mutations (`add-group`, `add-node`, `connect`, `relayout`)
- Zero-dependency standalone interactive pan/zoom HTML viewer, vector SVG, and Markdown outline export
"""

from __future__ import annotations

import collections
import hashlib
import html
import json
import math
import re
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    yaml = None


CANVAS_SUFFIX = ".canvas"
GRID_SNAP = 20

VALID_NODE_TYPES = {"text", "file", "link", "group"}
VALID_SIDES = {"top", "right", "bottom", "left"}
VALID_ENDS = {"none", "arrow"}
VALID_BG_STYLES = {"cover", "ratio", "repeat"}
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
WIKILINK_RE = re.compile(r"!?\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")

COLOR_ALIASES: dict[str, str] = {
    "1": "1",
    "red": "1",
    "danger": "1",
    "2": "2",
    "orange": "2",
    "amber": "2",
    "warn": "2",
    "3": "3",
    "yellow": "3",
    "gold": "3",
    "4": "4",
    "green": "4",
    "emerald": "4",
    "ok": "4",
    "5": "5",
    "cyan": "5",
    "teal": "5",
    "blue": "5",
    "sky": "5",
    "6": "6",
    "purple": "6",
    "violet": "6",
    "magenta": "6",
    "slate": "#64748b",
    "gray": "#6b7280",
    "grey": "#6b7280",
    "pink": "#ec4899",
    "indigo": "#6366f1",
}

PRESET_HEX: dict[str, str] = {
    "1": "#ef4444",  # red
    "2": "#f97316",  # orange
    "3": "#eab308",  # yellow
    "4": "#22c55e",  # green
    "5": "#06b6d4",  # cyan
    "6": "#a855f7",  # purple
}

BAND_ORDER = ("header", "main", "flow", "footer")


class CanvasError(Exception):
    def __init__(self, message: str, code: int = 1, **payload: Any) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.payload = payload


def snap(value: float | int, grid: int = GRID_SNAP) -> int:
    return int(round(float(value) / grid) * grid)


def snap_up(value: float | int, grid: int = GRID_SNAP) -> int:
    return int(math.ceil(float(value) / grid) * grid)


def make_id(seed: str) -> str:
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def normalize_color(raw: Any) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip()
    if not val:
        return None
    lower = val.lower()
    if lower in COLOR_ALIASES:
        return COLOR_ALIASES[lower]
    if HEX_COLOR_RE.match(val):
        return val.lower()
    raise CanvasError(
        f"invalid canvas color {raw!r}: expected preset '1'..'6', named alias (red/orange/yellow/green/cyan/purple), or '#RRGGBB'",
        code=2,
    )


def color_to_hex(color: str | None, default: str = "#64748b") -> str:
    if not color:
        return default
    if color in PRESET_HEX:
        return PRESET_HEX[color]
    if HEX_COLOR_RE.match(color):
        return color.lower()
    return COLOR_ALIASES.get(color.lower(), default)


def normalize_canvas_relpath(target: str) -> str:
    cleaned = target.strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        raise CanvasError("canvas path cannot be empty", code=2)
    if not cleaned.endswith(CANVAS_SUFFIX):
        cleaned += CANVAS_SUFFIX
    return cleaned


def load_spec_text(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if not stripped:
        raise CanvasError("canvas spec input is empty", code=2)
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise CanvasError(f"invalid JSON canvas spec: {exc}", code=2) from exc
    elif yaml is not None:
        try:
            data = yaml.safe_load(stripped)
        except Exception as exc:
            raise CanvasError(f"invalid YAML canvas spec: {exc}", code=2) from exc
    else:
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise CanvasError("PyYAML is unavailable; provide JSON spec input", code=2) from exc
    if not isinstance(data, dict):
        raise CanvasError("canvas spec root must be a mapping/object", code=2)
    return data


def load_canvas_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise CanvasError(f"canvas not found: {path}", code=1)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CanvasError(f"malformed JSON in {path}: {exc}", code=1) from exc
    if not isinstance(data, dict):
        raise CanvasError(f"canvas root must be an object in {path}", code=1)
    data.setdefault("nodes", [])
    data.setdefault("edges", [])
    return data


def canonicalize_canvas(data: dict[str, Any]) -> dict[str, Any]:
    """Order group nodes before leaf nodes (outermost groups first) for proper Obsidian z-index."""
    nodes = list(data.get("nodes") or [])
    edges = list(data.get("edges") or [])

    groups = [n for n in nodes if isinstance(n, dict) and n.get("type") == "group"]
    others = [n for n in nodes if not (isinstance(n, dict) and n.get("type") == "group")]
    groups.sort(key=lambda g: -(int(g.get("width", 0)) * int(g.get("height", 0))))

    ordered_nodes: list[dict[str, Any]] = []
    for n in groups + others:
        clean = _clean_node_dict(n)
        ordered_nodes.append(clean)

    ordered_edges: list[dict[str, Any]] = []
    for e in edges:
        ordered_edges.append(_clean_edge_dict(e))

    return {"nodes": ordered_nodes, "edges": ordered_edges}


def _clean_node_dict(node: dict[str, Any]) -> dict[str, Any]:
    ntype = str(node["type"])
    out: dict[str, Any] = {
        "id": str(node["id"]),
        "type": ntype,
        "x": int(node["x"]),
        "y": int(node["y"]),
        "width": int(node["width"]),
        "height": int(node["height"]),
    }
    if node.get("color"):
        out["color"] = normalize_color(node["color"])
    if ntype == "text":
        out["text"] = str(node.get("text", ""))
    elif ntype == "file":
        out["file"] = str(node.get("file", "")).replace("\\", "/")
        if node.get("subpath"):
            sub = str(node["subpath"])
            out["subpath"] = sub if sub.startswith("#") else f"#{sub}"
    elif ntype == "link":
        out["url"] = str(node.get("url", ""))
    elif ntype == "group":
        if node.get("label") is not None and str(node.get("label")) != "":
            out["label"] = str(node["label"])
        if node.get("background"):
            out["background"] = str(node["background"]).replace("\\", "/")
        if node.get("backgroundStyle"):
            out["backgroundStyle"] = str(node["backgroundStyle"])
    return out


def _clean_edge_dict(edge: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(edge["id"]),
        "fromNode": str(edge["fromNode"]),
    }
    if edge.get("fromSide"):
        out["fromSide"] = str(edge["fromSide"])
    if edge.get("fromEnd"):
        out["fromEnd"] = str(edge["fromEnd"])
    out["toNode"] = str(edge["toNode"])
    if edge.get("toSide"):
        out["toSide"] = str(edge["toSide"])
    if edge.get("toEnd"):
        out["toEnd"] = str(edge["toEnd"])
    if edge.get("color"):
        out["color"] = normalize_color(edge["color"])
    if edge.get("label") is not None and str(edge.get("label")).strip() != "":
        out["label"] = str(edge["label"])
    return out


# ─── Measurement ─────────────────────────────────────────────────────────────


def measure_text_card(text: str, explicit_width: int | None = None, explicit_height: int | None = None) -> tuple[int, int]:
    """Estimate generous, scrollbar-free (width, height) for a Markdown card in Obsidian Canvas."""
    lines = text.replace("\r\n", "\n").split("\n")
    max_code_len = 0
    max_table_len = 0
    max_line_len = 0
    has_code = False
    has_table = False
    in_code = False

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            has_code = True
            continue
        if in_code:
            max_code_len = max(max_code_len, len(raw))
        elif stripped.startswith("|") and stripped.endswith("|"):
            has_table = True
            max_table_len = max(max_table_len, len(stripped))
        else:
            plain = re.sub(r"[`*_~]", "", stripped)
            max_line_len = max(max_line_len, len(plain))

    if explicit_width is not None and explicit_width > 0:
        width = snap_up(max(220, explicit_width))
    else:
        total_chars = len(text)
        if has_table:
            width = min(640, max(460, snap_up(max_table_len * 7.6 + 56)))
        elif has_code:
            width = min(620, max(440, snap_up(max_code_len * 8.0 + 56)))
        elif total_chars < 110 and len(lines) <= 3:
            width = 320
        elif total_chars < 280:
            width = 380
        elif total_chars < 650:
            width = 440
        else:
            width = 500

    if explicit_height is not None and explicit_height > 0:
        return width, snap_up(max(100, explicit_height))

    usable_px = max(160, width - 52)
    chars_per_line = max(20, int(usable_px / 7.9))
    code_chars_per_line = max(20, int(usable_px / 8.2))

    y_px = 36.0  # top + bottom card padding
    in_code = False
    in_table = False

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            y_px += 16.0
            continue
        if in_code:
            wrapped = max(1, math.ceil(max(1, len(raw)) / code_chars_per_line))
            y_px += wrapped * 20.5
            continue
        if not stripped:
            y_px += 12.0
            in_table = False
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            if re.match(r"^\|\s*[-:]+", stripped):
                in_table = True
                y_px += 6.0
            else:
                cols = max(1, stripped.count("|") - 1)
                row_wrap = max(1, math.ceil(len(stripped) / max(24, chars_per_line + cols * 2)))
                y_px += 28.0 * row_wrap + (6.0 if not in_table else 0.0)
                in_table = True
            continue
        in_table = False
        if stripped.startswith("# "):
            wrapped = max(1, math.ceil(len(stripped[2:]) / max(14, int(chars_per_line * 0.68))))
            y_px += wrapped * 34.0 + 12.0
        elif stripped.startswith("## "):
            wrapped = max(1, math.ceil(len(stripped[3:]) / max(16, int(chars_per_line * 0.76))))
            y_px += wrapped * 29.0 + 10.0
        elif stripped.startswith("### ") or stripped.startswith("#### "):
            heading_txt = stripped.lstrip("#").strip()
            wrapped = max(1, math.ceil(len(heading_txt) / max(18, int(chars_per_line * 0.84))))
            y_px += wrapped * 26.0 + 8.0
        elif stripped in ("---", "***", "___"):
            y_px += 20.0
        elif stripped.startswith(">"):
            clean_q = stripped.lstrip("> ").strip()
            wrapped = max(1, math.ceil(max(1, len(clean_q)) / max(18, chars_per_line - 4)))
            y_px += wrapped * 23.5 + 8.0
        elif re.match(r"^([-*+]|\d+\.)\s+", stripped):
            clean_li = re.sub(r"^([-*+]|\d+\.)\s+", "", stripped)
            clean_li = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", clean_li)
            wrapped = max(1, math.ceil(max(1, len(clean_li)) / max(18, chars_per_line - 3)))
            y_px += wrapped * 23.0 + 5.0
        else:
            clean_p = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", stripped)
            wrapped = max(1, math.ceil(len(clean_p) / chars_per_line))
            y_px += wrapped * 23.0 + 4.0

    # Add 12% safety breathing room so font metrics across macOS/web never clip
    height = snap_up(max(120, min(1600, y_px * 1.12)))
    return width, height


def measure_spec_leaf(node: dict[str, Any]) -> tuple[int, int]:
    ntype = str(node["type"])
    w = int(node["width"]) if node.get("width") else None
    h = int(node["height"]) if node.get("height") else None
    if ntype == "text":
        return measure_text_card(str(node.get("text", "")), w, h)
    if ntype == "file":
        target = str(node.get("file", ""))
        size_hint = str(node.get("size", "")).lower()
        if size_hint == "compact":
            dw, dh = 380, 200
        elif size_hint == "tall":
            dw, dh = 500, 420
        elif target.endswith(CANVAS_SUFFIX):
            dw, dh = 420, 240
        else:
            dw, dh = 460, 300
        return snap_up(w or dw), snap_up(h or dh)
    if ntype == "link":
        return snap_up(w or 380), snap_up(h or 160)
    return snap_up(w or 400), snap_up(h or 240)


# ─── Validation & Link Extraction ────────────────────────────────────────────


def extract_canvas_links(data: dict[str, Any]) -> list[str]:
    """Return deduplicated outbound targets from file nodes and [[wikilinks]] in text nodes."""
    targets: list[str] = []

    def add(raw: str) -> None:
        cleaned = raw.strip().replace("\\", "/")
        if cleaned and cleaned not in targets:
            targets.append(cleaned)

    for node in data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        ntype = node.get("type")
        if ntype == "file" and node.get("file"):
            add(str(node["file"]))
        elif ntype == "text" and node.get("text"):
            for m in WIKILINK_RE.finditer(str(node["text"])):
                add(m.group(1))
        elif ntype == "group" and node.get("background"):
            add(str(node["background"]))
    return targets


def validate_canvas_data(data: dict[str, Any], *, vault_root: Path | None = None) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    broken_files: list[dict[str, str]] = []

    if not isinstance(data, dict):
        return {
            "valid": False,
            "errors": ["root JSON value must be an object"],
            "warnings": [],
            "broken_files": [],
            "stats": {},
        }

    unknown_top = set(data.keys()) - {"nodes", "edges"}
    if unknown_top:
        warnings.append(f"non-standard top-level keys: {sorted(unknown_top)}")

    nodes = data.get("nodes")
    edges = data.get("edges")
    if nodes is not None and not isinstance(nodes, list):
        errors.append("'nodes' must be an array")
        nodes = []
    if edges is not None and not isinstance(edges, list):
        errors.append("'edges' must be an array")
        edges = []
    nodes = nodes or []
    edges = edges or []

    node_ids: set[str] = set()
    counts_by_type = {"text": 0, "file": 0, "link": 0, "group": 0}
    seen_non_group = False

    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"nodes[{idx}] must be an object")
            continue
        nid = node.get("id")
        if not isinstance(nid, str) or not nid.strip():
            errors.append(f"nodes[{idx}] missing non-empty string 'id'")
        elif nid in node_ids:
            errors.append(f"duplicate node id: {nid!r}")
        else:
            node_ids.add(nid)

        ntype = node.get("type")
        if ntype not in VALID_NODE_TYPES:
            errors.append(f"nodes[{idx}] ({nid}) invalid type {ntype!r}")
            continue
        counts_by_type[ntype] += 1
        if ntype == "group" and seen_non_group:
            warnings.append(f"group node {nid!r} appears after non-group nodes (z-order risk in Obsidian)")
        if ntype != "group":
            seen_non_group = True

        for coord in ("x", "y", "width", "height"):
            val = node.get(coord)
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                errors.append(f"nodes[{idx}] ({nid}) field {coord!r} must be numeric")
            elif coord in ("width", "height") and val <= 0:
                errors.append(f"nodes[{idx}] ({nid}) field {coord!r} must be > 0")

        if "color" in node and node["color"] is not None:
            c = str(node["color"])
            if c not in {"1", "2", "3", "4", "5", "6"} and not HEX_COLOR_RE.match(c):
                errors.append(f"nodes[{idx}] ({nid}) invalid JSON Canvas color {c!r}")

        if ntype == "text":
            if not isinstance(node.get("text"), str):
                errors.append(f"text node {nid!r} missing string 'text'")
        elif ntype == "file":
            fpath = node.get("file")
            if not isinstance(fpath, str) or not fpath.strip():
                errors.append(f"file node {nid!r} missing non-empty string 'file'")
            elif vault_root is not None:
                target_file = (vault_root / fpath).resolve()
                try:
                    in_vault = target_file.is_relative_to(vault_root.resolve())
                except ValueError:
                    in_vault = False
                if not in_vault or not target_file.exists():
                    broken_files.append({"node_id": str(nid), "file": fpath})
                    warnings.append(f"file node {nid!r} references missing vault path: {fpath}")
            if "subpath" in node and node["subpath"] is not None:
                if not isinstance(node["subpath"], str) or not node["subpath"].startswith("#"):
                    errors.append(f"file node {nid!r} 'subpath' must start with '#'")
        elif ntype == "link":
            if not isinstance(node.get("url"), str) or not node["url"].strip():
                errors.append(f"link node {nid!r} missing non-empty string 'url'")
        elif ntype == "group":
            if "backgroundStyle" in node and node["backgroundStyle"] not in VALID_BG_STYLES:
                errors.append(f"group node {nid!r} invalid backgroundStyle {node['backgroundStyle']!r}")

    edge_ids: set[str] = set()
    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            errors.append(f"edges[{idx}] must be an object")
            continue
        eid = edge.get("id")
        if not isinstance(eid, str) or not eid.strip():
            errors.append(f"edges[{idx}] missing non-empty string 'id'")
        elif eid in edge_ids:
            errors.append(f"duplicate edge id: {eid!r}")
        else:
            edge_ids.add(eid)

        for endpoint in ("fromNode", "toNode"):
            ref = edge.get(endpoint)
            if not isinstance(ref, str) or not ref.strip():
                errors.append(f"edges[{idx}] ({eid}) missing {endpoint!r}")
            elif ref not in node_ids:
                errors.append(f"edges[{idx}] ({eid}) {endpoint}={ref!r} references unknown node")

        for side_key in ("fromSide", "toSide"):
            if side_key in edge and edge[side_key] is not None and edge[side_key] not in VALID_SIDES:
                errors.append(f"edges[{idx}] ({eid}) invalid {side_key}={edge[side_key]!r}")

        for end_key in ("fromEnd", "toEnd"):
            if end_key in edge and edge[end_key] is not None and edge[end_key] not in VALID_ENDS:
                errors.append(f"edges[{idx}] ({eid}) invalid {end_key}={edge[end_key]!r}")

        if "color" in edge and edge["color"] is not None:
            c = str(edge["color"])
            if c not in {"1", "2", "3", "4", "5", "6"} and not HEX_COLOR_RE.match(c):
                errors.append(f"edges[{idx}] ({eid}) invalid JSON Canvas color {c!r}")

    bounds = compute_bounds(nodes)
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "broken_files": broken_files,
        "stats": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "by_type": counts_by_type,
            "bounds": bounds,
        },
    }


def compute_bounds(nodes: list[dict[str, Any]]) -> dict[str, int]:
    if not nodes:
        return {"min_x": 0, "min_y": 0, "max_x": 0, "max_y": 0, "width": 0, "height": 0}
    min_x = min(int(n.get("x", 0)) for n in nodes if isinstance(n, dict))
    min_y = min(int(n.get("y", 0)) for n in nodes if isinstance(n, dict))
    max_x = max(int(n.get("x", 0)) + int(n.get("width", 0)) for n in nodes if isinstance(n, dict))
    max_y = max(int(n.get("y", 0)) + int(n.get("height", 0)) for n in nodes if isinstance(n, dict))
    return {
        "min_x": min_x,
        "min_y": min_y,
        "max_x": max_x,
        "max_y": max_y,
        "width": max_x - min_x,
        "height": max_y - min_y,
    }


def summarize_canvas(data: dict[str, Any], *, path: str = "", vault_root: Path | None = None) -> dict[str, Any]:
    validation = validate_canvas_data(data, vault_root=vault_root)
    nodes = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (data.get("edges") or []) if isinstance(e, dict)]
    groups = [
        {"id": n.get("id"), "label": n.get("label") or "", "color": n.get("color")}
        for n in nodes
        if n.get("type") == "group"
    ]
    links = extract_canvas_links(data)
    return {
        "path": path,
        "valid": validation["valid"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "broken_files": validation["broken_files"],
        "stats": validation["stats"],
        "groups": groups,
        "links": links,
        "nodes": nodes,
        "edges": edges,
    }


# ─── Hierarchical Band + Sugiyama DAG + Balanced Grid Layout Engine ──────────


def compile_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Compile a declarative semantic spec into pixel-clean JSON Canvas 1.0."""
    root_dir = str(spec.get("direction") or "LR").upper()
    if root_dir not in {"LR", "TB", "GRID"}:
        raise CanvasError(f"unsupported layout direction {root_dir!r}; use LR, TB, or GRID", code=2)

    gap_x = int(spec.get("gap_x") or 60)
    gap_y = int(spec.get("gap_y") or 60)
    group_gap_x = int(spec.get("group_gap_x") or 120)
    group_gap_y = int(spec.get("group_gap_y") or 100)
    band_gap = int(spec.get("band_gap") or 120)

    groups_by_id: dict[str, dict[str, Any]] = {}
    leaves_by_id: dict[str, dict[str, Any]] = {}
    group_order: list[str] = []
    leaf_order: list[str] = []

    def register_leaf(raw_node: dict[str, Any], default_group: str | None = None, idx_seed: int = 0) -> None:
        if not isinstance(raw_node, dict):
            raise CanvasError(f"node entry must be an object: {raw_node!r}", code=2)
        ntype = str(raw_node.get("type") or "").lower().strip()
        if not ntype:
            if "file" in raw_node:
                ntype = "file"
            elif "url" in raw_node:
                ntype = "link"
            else:
                ntype = "text"
        if ntype not in {"text", "file", "link"}:
            raise CanvasError(f"unsupported leaf node type {ntype!r} (groups belong in 'groups')", code=2)

        nid = str(raw_node.get("id") or make_id(f"node:{idx_seed}:{json.dumps(raw_node, sort_keys=True)}"))
        if nid in leaves_by_id or nid in groups_by_id:
            raise CanvasError(f"duplicate id in canvas spec: {nid!r}", code=2)

        text_val = raw_node.get("text")
        if text_val is None and ntype == "text":
            title = str(raw_node.get("title") or "").strip()
            body = str(raw_node.get("body") or "").strip()
            if title and body:
                text_val = f"### {title}\n\n{body}"
            elif title:
                text_val = f"### {title}"
            else:
                text_val = body

        band = str(raw_node.get("band") or "main").lower()
        if band not in BAND_ORDER:
            raise CanvasError(f"node {nid!r} invalid band {band!r}; expected one of {BAND_ORDER}", code=2)

        entry: dict[str, Any] = {
            "id": nid,
            "kind": "leaf",
            "type": ntype,
            "group": str(raw_node.get("group") or default_group or "") or None,
            "color": normalize_color(raw_node.get("color")),
            "band": band,
            "rank": int(raw_node["rank"]) if raw_node.get("rank") is not None else None,
            "order_idx": len(leaf_order),
        }
        if ntype == "text":
            entry["text"] = str(text_val or "")
        elif ntype == "file":
            entry["file"] = str(raw_node.get("file") or "").replace("\\", "/")
            if not entry["file"]:
                raise CanvasError(f"file node {nid!r} requires 'file'", code=2)
            if raw_node.get("subpath"):
                sub = str(raw_node["subpath"])
                entry["subpath"] = sub if sub.startswith("#") else f"#{sub}"
            if raw_node.get("size"):
                entry["size"] = str(raw_node["size"])
        elif ntype == "link":
            entry["url"] = str(raw_node.get("url") or "")
            if not entry["url"]:
                raise CanvasError(f"link node {nid!r} requires 'url'", code=2)

        if raw_node.get("width"):
            entry["width"] = int(raw_node["width"])
        if raw_node.get("height"):
            entry["height"] = int(raw_node["height"])
        w, h = measure_spec_leaf(entry)
        entry["width"] = w
        entry["height"] = h

        leaves_by_id[nid] = entry
        leaf_order.append(nid)

    def register_group(raw_group: dict[str, Any], parent_id: str | None = None, idx_seed: int = 0) -> None:
        if not isinstance(raw_group, dict):
            raise CanvasError(f"group entry must be an object: {raw_group!r}", code=2)
        label = str(raw_group.get("label") or raw_group.get("title") or "").strip()
        gid = str(raw_group.get("id") or make_id(f"group:{idx_seed}:{label}"))
        if gid in groups_by_id or gid in leaves_by_id:
            raise CanvasError(f"duplicate id in canvas spec: {gid!r}", code=2)
        gdir = str(raw_group.get("direction") or "").upper() or None
        if gdir and gdir not in {"LR", "TB", "GRID"}:
            raise CanvasError(f"group {gid!r} invalid direction {gdir!r}", code=2)
        band = str(raw_group.get("band") or "main").lower()
        if band not in BAND_ORDER:
            raise CanvasError(f"group {gid!r} invalid band {band!r}; expected one of {BAND_ORDER}", code=2)

        groups_by_id[gid] = {
            "id": gid,
            "kind": "group",
            "type": "group",
            "label": label,
            "parent": str(raw_group.get("parent") or parent_id or "") or None,
            "color": normalize_color(raw_group.get("color")),
            "direction": gdir,
            "columns": int(raw_group["columns"]) if raw_group.get("columns") else None,
            "band": band,
            "rank": int(raw_group["rank"]) if raw_group.get("rank") is not None else None,
            "order_idx": len(group_order),
            "background": raw_group.get("background"),
            "backgroundStyle": raw_group.get("backgroundStyle"),
        }
        group_order.append(gid)

        for c_idx, child_group in enumerate(raw_group.get("groups") or []):
            register_group(child_group, parent_id=gid, idx_seed=c_idx + 1)
        for n_idx, child_node in enumerate(raw_group.get("nodes") or []):
            register_leaf(child_node, default_group=gid, idx_seed=n_idx + 1)

    # Optional automatic title banner if top-level `title` + `subtitle` provided
    if spec.get("banner"):
        b = spec["banner"]
        if isinstance(b, str):
            register_leaf({"id": "__banner__", "type": "text", "band": "header", "width": 860, "color": "5", "text": b})
        elif isinstance(b, dict):
            b_copy = dict(b)
            b_copy.setdefault("id", "__banner__")
            b_copy.setdefault("band", "header")
            b_copy.setdefault("width", 900)
            register_leaf(b_copy)

    for g_idx, g in enumerate(spec.get("groups") or []):
        register_group(g, parent_id=None, idx_seed=g_idx + 1)

    for n_idx, n in enumerate(spec.get("nodes") or []):
        if isinstance(n, dict) and str(n.get("type") or "").lower() == "group":
            register_group(n, parent_id=None, idx_seed=1000 + n_idx)
        else:
            register_leaf(n, default_group=None, idx_seed=1000 + n_idx)

    # Validate group references & detect group parent cycles
    for lid, leaf in leaves_by_id.items():
        if leaf["group"] and leaf["group"] not in groups_by_id:
            raise CanvasError(f"node {lid!r} references unknown group {leaf['group']!r}", code=2)
    for gid, grp in groups_by_id.items():
        if grp["parent"] and grp["parent"] not in groups_by_id:
            raise CanvasError(f"group {gid!r} references unknown parent group {grp['parent']!r}", code=2)
        seen_anc = {gid}
        cur = grp["parent"]
        while cur:
            if cur in seen_anc:
                raise CanvasError(f"cyclic group nesting involving {gid!r}", code=2)
            seen_anc.add(cur)
            cur = groups_by_id[cur]["parent"]

    all_items: dict[str, dict[str, Any]] = {**groups_by_id, **leaves_by_id}

    raw_edges = spec.get("edges") or []
    edges: list[dict[str, Any]] = []
    for e_idx, raw_e in enumerate(raw_edges):
        if not isinstance(raw_e, dict):
            raise CanvasError(f"edge entry must be an object: {raw_e!r}", code=2)
        u = str(raw_e.get("from") or raw_e.get("fromNode") or "").strip()
        v = str(raw_e.get("to") or raw_e.get("toNode") or "").strip()
        if not u or not v:
            raise CanvasError(f"edges[{e_idx}] requires 'from' and 'to'", code=2)
        if u not in all_items:
            raise CanvasError(f"edges[{e_idx}] unknown source {u!r}", code=2)
        if v not in all_items:
            raise CanvasError(f"edges[{e_idx}] unknown target {v!r}", code=2)
        eid = str(raw_e.get("id") or make_id(f"edge:{e_idx}:{u}->{v}:{raw_e.get('label','')}"))
        bidi = bool(raw_e.get("bidirectional", False))
        edges.append(
            {
                "id": eid,
                "fromNode": u,
                "toNode": v,
                "label": str(raw_e["label"]).strip() if raw_e.get("label") is not None else None,
                "color": normalize_color(raw_e.get("color")),
                "fromSide": str(raw_e["fromSide"]) if raw_e.get("fromSide") else None,
                "toSide": str(raw_e["toSide"]) if raw_e.get("toSide") else None,
                "fromEnd": str(raw_e["fromEnd"]) if raw_e.get("fromEnd") else ("arrow" if bidi else None),
                "toEnd": str(raw_e["toEnd"]) if raw_e.get("toEnd") else None,
            }
        )

    # Helper: ancestor chain of any item
    def parent_of(item_id: str) -> str | None:
        it = all_items[item_id]
        return it.get("group") if it["kind"] == "leaf" else it.get("parent")

    def lift_to_child_of(item_id: str, container_id: str | None) -> str | None:
        cur: str | None = item_id
        while cur is not None:
            p = parent_of(cur)
            if p == container_id:
                return cur
            cur = p
        return None

    # Children per container (None = root)
    children_of: dict[str | None, list[str]] = collections.defaultdict(list)
    for gid in group_order:
        children_of[groups_by_id[gid]["parent"]].append(gid)
    for lid in leaf_order:
        children_of[leaves_by_id[lid]["group"]].append(lid)

    # Compute group depths so we pack bottom-up (deepest groups first)
    def group_depth(gid: str) -> int:
        d = 0
        cur = groups_by_id[gid]["parent"]
        while cur:
            d += 1
            cur = groups_by_id[cur]["parent"]
        return d

    # Relative positions inside each container before absolute translation
    rel_pos: dict[str, tuple[int, int]] = {}

    for gid in sorted(group_order, key=group_depth, reverse=True):
        grp = groups_by_id[gid]
        c_ids = children_of.get(gid, [])
        pad_x = 40
        pad_top = 68 if grp.get("label") else 40
        pad_bottom = 40
        if not c_ids:
            grp["width"] = snap_up(grp.get("width") or 420)
            grp["height"] = snap_up(grp.get("height") or 240)
            continue

        induced = _induce_edges(edges, c_ids, container_id=gid, lift_fn=lift_to_child_of)
        g_dir = grp["direction"] or ("GRID" if not induced and all(all_items[c]["rank"] is None for c in c_ids) else root_dir)
        has_subgroups = any(all_items[c]["kind"] == "group" for c in c_ids)
        gx = group_gap_x if has_subgroups else gap_x
        gy = group_gap_y if has_subgroups else gap_y

        coords, bw, bh = _layout_sibling_set(
            c_ids,
            all_items=all_items,
            induced_edges=induced,
            direction=g_dir,
            columns=grp.get("columns"),
            gap_x=gx,
            gap_y=gy,
        )
        for cid, (cx, cy) in coords.items():
            rel_pos[cid] = (pad_x + cx, pad_top + cy)
        grp["width"] = snap_up(max(360, bw + pad_x * 2))
        grp["height"] = snap_up(max(200, bh + pad_top + pad_bottom))

    # Now lay out root items partitioned by band (header -> main -> flow -> footer)
    root_children = children_of.get(None, [])
    bands: dict[str, list[str]] = {b: [] for b in BAND_ORDER}
    for cid in root_children:
        bands[all_items[cid].get("band") or "main"].append(cid)

    band_layouts: list[tuple[str, dict[str, tuple[int, int]], int, int]] = []
    for bname in BAND_ORDER:
        b_ids = bands[bname]
        if not b_ids:
            continue
        induced = _induce_edges(edges, b_ids, container_id=None, lift_fn=lift_to_child_of)
        has_groups = any(all_items[c]["kind"] == "group" for c in b_ids)
        bx_gap = group_gap_x if has_groups else gap_x
        by_gap = group_gap_y if has_groups else gap_y
        if bname in ("header", "flow", "footer"):
            b_dir = "LR" if (induced or len(b_ids) <= 6) else "GRID"
        else:
            b_dir = spec.get("direction", "LR").upper()
            if not induced and all(all_items[c]["rank"] is None for c in b_ids) and len(b_ids) > 3:
                b_dir = "GRID"
        coords, bw, bh = _layout_sibling_set(
            b_ids,
            all_items=all_items,
            induced_edges=induced,
            direction=b_dir,
            columns=int(spec["columns"]) if spec.get("columns") and bname == "main" else None,
            gap_x=bx_gap,
            gap_y=by_gap,
        )
        band_layouts.append((bname, coords, bw, bh))

    max_band_w = max((bw for _, _, bw, _ in band_layouts), default=0)
    cur_y = 0
    for _, coords, bw, bh in band_layouts:
        offset_x = snap((max_band_w - bw) / 2.0)
        for cid, (cx, cy) in coords.items():
            rel_pos[cid] = (offset_x + cx, cur_y + cy)
        cur_y = snap_up(cur_y + bh + band_gap)

    # Convert relative container coordinates to absolute canvas coordinates top-down
    abs_pos: dict[str, tuple[int, int]] = {}

    def resolve_abs(item_id: str) -> tuple[int, int]:
        if item_id in abs_pos:
            return abs_pos[item_id]
        rx, ry = rel_pos.get(item_id, (0, 0))
        p = parent_of(item_id)
        if p is None:
            pos = (snap(rx), snap(ry))
        else:
            px, py = resolve_abs(p)
            pos = (snap(px + rx), snap(py + ry))
        abs_pos[item_id] = pos
        return pos

    out_nodes: list[dict[str, Any]] = []
    for gid in group_order:
        grp = groups_by_id[gid]
        gx, gy = resolve_abs(gid)
        g_node: dict[str, Any] = {
            "id": gid,
            "type": "group",
            "x": gx,
            "y": gy,
            "width": grp["width"],
            "height": grp["height"],
        }
        if grp.get("label"):
            g_node["label"] = grp["label"]
        if grp.get("color"):
            g_node["color"] = grp["color"]
        if grp.get("background"):
            g_node["background"] = grp["background"]
        if grp.get("backgroundStyle"):
            g_node["backgroundStyle"] = grp["backgroundStyle"]
        out_nodes.append(g_node)

    for lid in leaf_order:
        leaf = leaves_by_id[lid]
        lx, ly = resolve_abs(lid)
        l_node: dict[str, Any] = {
            "id": lid,
            "type": leaf["type"],
            "x": lx,
            "y": ly,
            "width": leaf["width"],
            "height": leaf["height"],
        }
        if leaf.get("color"):
            l_node["color"] = leaf["color"]
        if leaf["type"] == "text":
            l_node["text"] = leaf["text"]
        elif leaf["type"] == "file":
            l_node["file"] = leaf["file"]
            if leaf.get("subpath"):
                l_node["subpath"] = leaf["subpath"]
        elif leaf["type"] == "link":
            l_node["url"] = leaf["url"]
        out_nodes.append(l_node)

    rect_map = {n["id"]: (n["x"], n["y"], n["width"], n["height"]) for n in out_nodes}
    out_edges: list[dict[str, Any]] = []
    for edge in edges:
        e_copy = dict(edge)
        u_rect = rect_map[e_copy["fromNode"]]
        v_rect = rect_map[e_copy["toNode"]]
        auto_from, auto_to = choose_ports(u_rect, v_rect)
        if not e_copy.get("fromSide"):
            e_copy["fromSide"] = auto_from
        if not e_copy.get("toSide"):
            e_copy["toSide"] = auto_to
        out_edges.append(e_copy)

    return canonicalize_canvas({"nodes": out_nodes, "edges": out_edges})


def _induce_edges(
    edges: list[dict[str, Any]],
    child_ids: list[str],
    *,
    container_id: str | None,
    lift_fn: Any,
) -> list[tuple[str, str]]:
    child_set = set(child_ids)
    induced: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for e in edges:
        lu = lift_fn(e["fromNode"], container_id)
        lv = lift_fn(e["toNode"], container_id)
        if lu in child_set and lv in child_set and lu != lv:
            pair = (lu, lv)
            if pair not in seen:
                seen.add(pair)
                induced.append(pair)
    return induced


def _layout_sibling_set(
    item_ids: list[str],
    *,
    all_items: dict[str, dict[str, Any]],
    induced_edges: list[tuple[str, str]],
    direction: str,
    columns: int | None,
    gap_x: int,
    gap_y: int,
) -> tuple[dict[str, tuple[int, int]], int, int]:
    n = len(item_ids)
    if n == 0:
        return {}, 0, 0
    if n == 1:
        only = all_items[item_ids[0]]
        return {item_ids[0]: (0, 0)}, int(only["width"]), int(only["height"])

    explicit_ranks = any(all_items[i].get("rank") is not None for i in item_ids)
    if direction == "GRID" or (not induced_edges and not explicit_ranks and columns is not None):
        cols = max(1, columns or (2 if n <= 4 else 3 if n <= 9 else 4))
        return _pack_grid(item_ids, all_items=all_items, cols=cols, gap_x=gap_x, gap_y=gap_y)

    if not induced_edges and not explicit_ranks:
        # Unconnected cards inside a group: use a balanced 2- or 3-column grid once >= 3 items
        if n >= 3:
            cols = 2 if n <= 6 else 3
            return _pack_grid(item_ids, all_items=all_items, cols=cols, gap_x=gap_x, gap_y=gap_y)
        if direction == "LR":
            return _pack_grid(item_ids, all_items=all_items, cols=n, gap_x=gap_x, gap_y=gap_y)
        return _pack_grid(item_ids, all_items=all_items, cols=1, gap_x=gap_x, gap_y=gap_y)

    # Cycle-safe DAG rank assignment + barycenter ordering
    ranks = _assign_dag_ranks(item_ids, all_items=all_items, edges=induced_edges)
    layers: dict[int, list[str]] = collections.defaultdict(list)
    for iid in item_ids:
        layers[ranks[iid]].append(iid)
    sorted_rank_keys = sorted(layers.keys())

    # 2-pass barycenter crossing reduction
    preds: dict[str, list[str]] = collections.defaultdict(list)
    succs: dict[str, list[str]] = collections.defaultdict(list)
    for u, v in induced_edges:
        if ranks[u] < ranks[v]:
            succs[u].append(v)
            preds[v].append(u)

    for _ in range(2):
        for r_idx in range(1, len(sorted_rank_keys)):
            prev_layer = layers[sorted_rank_keys[r_idx - 1]]
            pos_prev = {nid: idx for idx, nid in enumerate(prev_layer)}
            cur_layer = layers[sorted_rank_keys[r_idx]]
            cur_layer.sort(
                key=lambda nid: (
                    sum(pos_prev[p] for p in preds[nid] if p in pos_prev) / len([p for p in preds[nid] if p in pos_prev])
                    if any(p in pos_prev for p in preds[nid])
                    else all_items[nid]["order_idx"]
                )
            )
        for r_idx in range(len(sorted_rank_keys) - 2, -1, -1):
            next_layer = layers[sorted_rank_keys[r_idx + 1]]
            pos_next = {nid: idx for idx, nid in enumerate(next_layer)}
            cur_layer = layers[sorted_rank_keys[r_idx]]
            cur_layer.sort(
                key=lambda nid: (
                    sum(pos_next[s] for s in succs[nid] if s in pos_next) / len([s for s in succs[nid] if s in pos_next])
                    if any(s in pos_next for s in succs[nid])
                    else all_items[nid]["order_idx"]
                )
            )

    coords: dict[str, tuple[int, int]] = {}
    if direction == "LR":
        # Each rank is a vertical column (or 2-subcolumn block if > 4 items in one rank)
        col_dims: list[tuple[int, dict[str, tuple[int, int]], int, int]] = []
        for rk in sorted_rank_keys:
            l_ids = layers[rk]
            sub_cols = 2 if len(l_ids) >= 5 else 1
            sub_coords, sw, sh = _pack_grid(l_ids, all_items=all_items, cols=sub_cols, gap_x=max(40, gap_x // 2), gap_y=gap_y)
            col_dims.append((rk, sub_coords, sw, sh))
        total_h = max(sh for _, _, _, sh in col_dims)
        cur_x = 0
        for _, sub_coords, sw, sh in col_dims:
            y_off = snap((total_h - sh) / 2.0)
            for nid, (sx, sy) in sub_coords.items():
                coords[nid] = (snap(cur_x + sx), snap(y_off + sy))
            cur_x = snap_up(cur_x + sw + gap_x)
        total_w = max(0, cur_x - gap_x)
        return coords, total_w, total_h
    else:
        # TB: each rank is a horizontal row (wrapping if > 4 items)
        row_dims: list[tuple[int, dict[str, tuple[int, int]], int, int]] = []
        for rk in sorted_rank_keys:
            l_ids = layers[rk]
            sub_cols = min(len(l_ids), 4)
            sub_coords, sw, sh = _pack_grid(l_ids, all_items=all_items, cols=sub_cols, gap_x=gap_x, gap_y=max(40, gap_y // 2))
            row_dims.append((rk, sub_coords, sw, sh))
        total_w = max(sw for _, _, sw, _ in row_dims)
        cur_y = 0
        for _, sub_coords, sw, sh in row_dims:
            x_off = snap((total_w - sw) / 2.0)
            for nid, (sx, sy) in sub_coords.items():
                coords[nid] = (snap(x_off + sx), snap(cur_y + sy))
            cur_y = snap_up(cur_y + sh + gap_y)
        total_h = max(0, cur_y - gap_y)
        return coords, total_w, total_h


def _pack_grid(
    item_ids: list[str],
    *,
    all_items: dict[str, dict[str, Any]],
    cols: int,
    gap_x: int,
    gap_y: int,
) -> tuple[dict[str, tuple[int, int]], int, int]:
    cols = max(1, min(cols, len(item_ids)))
    rows_count = math.ceil(len(item_ids) / cols)
    col_widths = [0] * cols
    row_heights = [0] * rows_count

    for idx, iid in enumerate(item_ids):
        r, c = divmod(idx, cols)
        it = all_items[iid]
        col_widths[c] = max(col_widths[c], int(it["width"]))
        row_heights[r] = max(row_heights[r], int(it["height"]))

    col_x = [0] * cols
    for c in range(1, cols):
        col_x[c] = snap_up(col_x[c - 1] + col_widths[c - 1] + gap_x)
    row_y = [0] * rows_count
    for r in range(1, rows_count):
        row_y[r] = snap_up(row_y[r - 1] + row_heights[r - 1] + gap_y)

    coords: dict[str, tuple[int, int]] = {}
    for idx, iid in enumerate(item_ids):
        r, c = divmod(idx, cols)
        coords[iid] = (col_x[c], row_y[r])

    total_w = col_x[-1] + col_widths[-1] if cols else 0
    total_h = row_y[-1] + row_heights[-1] if rows_count else 0
    return coords, snap_up(total_w), snap_up(total_h)


def _assign_dag_ranks(
    item_ids: list[str],
    *,
    all_items: dict[str, dict[str, Any]],
    edges: list[tuple[str, str]],
) -> dict[str, int]:
    # Break cycles greedily preserving specification order
    order_pos = {iid: idx for idx, iid in enumerate(item_ids)}
    adj: dict[str, list[str]] = {iid: [] for iid in item_ids}
    indeg: dict[str, int] = {iid: 0 for iid in item_ids}

    def reachable(src: str, dst: str) -> bool:
        stack = [src]
        seen = {src}
        while stack:
            cur = stack.pop()
            if cur == dst:
                return True
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    sorted_edges = sorted(edges, key=lambda pair: (order_pos[pair[0]] > order_pos[pair[1]], order_pos[pair[0]], order_pos[pair[1]]))
    for u, v in sorted_edges:
        if u == v or reachable(v, u):
            continue
        adj[u].append(v)
        indeg[v] += 1

    ranks: dict[str, int] = {
        iid: int(all_items[iid]["rank"]) if all_items[iid].get("rank") is not None else 0
        for iid in item_ids
    }
    q = collections.deque(sorted([i for i in item_ids if indeg[i] == 0], key=lambda x: order_pos[x]))
    while q:
        u = q.popleft()
        for v in adj[u]:
            if all_items[v].get("rank") is None:
                ranks[v] = max(ranks[v], ranks[u] + 1)
            elif ranks[v] <= ranks[u]:
                # Keep explicit rank if higher, otherwise ensure progress when unpinned
                pass
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    return ranks


def choose_ports(u_rect: tuple[int, int, int, int], v_rect: tuple[int, int, int, int]) -> tuple[str, str]:
    ux, uy, uw, uh = u_rect
    vx, vy, vw, vh = v_rect
    ucx, ucy = ux + uw / 2.0, uy + uh / 2.0
    vcx, vcy = vx + vw / 2.0, vy + vh / 2.0

    gap_right = vx - (ux + uw)
    gap_left = ux - (vx + vw)
    gap_down = vy - (uy + uh)
    gap_up = uy - (vy + vh)

    dx = vcx - ucx
    dy = vcy - ucy

    if gap_right >= 20 and gap_right >= max(gap_down, gap_up) * 0.65:
        return "right", "left"
    if gap_left >= 20 and gap_left >= max(gap_down, gap_up) * 0.65:
        return "left", "right"
    if gap_down >= 20:
        return "bottom", "top"
    if gap_up >= 20:
        return "top", "bottom"

    if abs(dx) >= abs(dy):
        return ("right", "left") if dx >= 0 else ("left", "right")
    return ("bottom", "top") if dy >= 0 else ("top", "bottom")


def relayout_canvas(data: dict[str, Any], *, direction: str = "LR") -> dict[str, Any]:
    """Infer group containment from existing bounding boxes and re-pack cleanly via compile_spec."""
    nodes = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (data.get("edges") or []) if isinstance(e, dict)]

    groups = [n for n in nodes if n.get("type") == "group"]
    leaves = [n for n in nodes if n.get("type") != "group"]

    def contains(outer: dict[str, Any], inner: dict[str, Any]) -> bool:
        ox, oy, ow, oh = int(outer.get("x", 0)), int(outer.get("y", 0)), int(outer.get("width", 0)), int(outer.get("height", 0))
        icx = int(inner.get("x", 0)) + int(inner.get("width", 0)) / 2.0
        icy = int(inner.get("y", 0)) + int(inner.get("height", 0)) / 2.0
        return ox <= icx <= ox + ow and oy <= icy <= oy + oh

    # Sort groups smallest-area first to match deepest containing group
    groups_by_area = sorted(groups, key=lambda g: int(g.get("width", 0)) * int(g.get("height", 0)))

    spec_groups = []
    for g in sorted(groups, key=lambda g: -(int(g.get("width", 0)) * int(g.get("height", 0)))):
        parent_id = None
        g_area = int(g.get("width", 0)) * int(g.get("height", 0))
        for cand in groups_by_area:
            c_area = int(cand.get("width", 0)) * int(cand.get("height", 0))
            if cand["id"] != g["id"] and c_area > g_area and contains(cand, g):
                parent_id = cand["id"]
                break
        spec_groups.append(
            {
                "id": g["id"],
                "label": g.get("label") or "",
                "color": g.get("color"),
                "parent": parent_id,
                "background": g.get("background"),
                "backgroundStyle": g.get("backgroundStyle"),
            }
        )

    spec_nodes = []
    for lf in leaves:
        owner = None
        for cand in groups_by_area:
            if contains(cand, lf):
                owner = cand["id"]
                break
        n_copy = {k: v for k, v in lf.items() if k not in ("x", "y", "width", "height")}
        if owner:
            n_copy["group"] = owner
        spec_nodes.append(n_copy)

    spec_edges = []
    for e in edges:
        spec_edges.append(
            {
                "id": e["id"],
                "from": e["fromNode"],
                "to": e["toNode"],
                "label": e.get("label"),
                "color": e.get("color"),
                "fromEnd": e.get("fromEnd"),
                "toEnd": e.get("toEnd"),
            }
        )

    return compile_spec({"direction": direction, "groups": spec_groups, "nodes": spec_nodes, "edges": spec_edges})


# ─── Mermaid Flowchart Importer ──────────────────────────────────────────────


_MERMAID_HEADER_RE = re.compile(r"^\s*(?:flowchart|graph)\s+(LR|RL|TB|TD|BT)\b", re.IGNORECASE)
_MERMAID_SUBGRAPH_RE = re.compile(r'^\s*subgraph\s+([A-Za-z0-9_.-]+)(?:\s*\["?([^"\]]+)"?\])?\s*$')
_MERMAID_NODE_DECL_RE = re.compile(r'^([A-Za-z0-9_.-]+)\s*(?:\["?([^"\]]+)"?\]|\("?([^"\)]+)"?\)|\{"?([^"\}]+)"?\})?$')
_MERMAID_EDGE_RE = re.compile(
    r"^\s*(.+?)\s*(<-->|-->|-\.->|==>|--\s+[^-]+\s+-->|--\|[^|]+\|-->|-->\|[^|]+\|)\s*(.+?)\s*$"
)


def mermaid_to_spec(mermaid_text: str) -> dict[str, Any]:
    direction = "LR"
    groups: list[dict[str, Any]] = []
    nodes_map: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    group_stack: list[str] = []

    def parse_endpoint(token: str) -> str:
        tok = token.strip().rstrip(";")
        m = _MERMAID_NODE_DECL_RE.match(tok)
        if not m:
            nid = re.sub(r"[^A-Za-z0-9_.-]", "_", tok)[:32] or make_id(tok)
            label = tok
        else:
            nid = m.group(1)
            label = m.group(2) or m.group(3) or m.group(4) or nid
        cur_group = group_stack[-1] if group_stack else None
        if nid not in nodes_map:
            nodes_map[nid] = {
                "id": nid,
                "type": "text",
                "text": f"### {label}" if "\n" not in label and len(label) < 60 else label,
                "group": cur_group,
            }
        elif label != nid and nodes_map[nid]["text"] == f"### {nid}":
            nodes_map[nid]["text"] = f"### {label}"
        if cur_group and not nodes_map[nid].get("group"):
            nodes_map[nid]["group"] = cur_group
        return nid

    for raw in mermaid_text.replace("\r\n", "\n").splitlines():
        line = raw.strip()
        if not line or line.startswith("%%") or line.startswith("classDef ") or line.startswith("class ") or line.startswith("style "):
            continue
        hm = _MERMAID_HEADER_RE.match(line)
        if hm:
            d = hm.group(1).upper()
            direction = "TB" if d in {"TB", "TD", "BT"} else "LR"
            continue
        if line == "end":
            if group_stack:
                group_stack.pop()
            continue
        sm = _MERMAID_SUBGRAPH_RE.match(line)
        if sm:
            gid = sm.group(1)
            glabel = (sm.group(2) or gid).strip()
            parent = group_stack[-1] if group_stack else None
            groups.append({"id": gid, "label": glabel, "parent": parent})
            group_stack.append(gid)
            continue

        # Check labeled arrow syntax: A -->|label| B or A -- label --> B
        edge_label: str | None = None
        bidi = False
        arrow_match = re.match(
            r"^\s*(.+?)\s*(?:(<-->)|--\s*\|([^|]+)\|\s*-->|-->\s*\|([^|]+)\|\s*|-\.->\s*\|([^|]+)\|\s*|--\s+([^-]+?)\s+-->|(-->|-\.->|==>))\s*(.+?)\s*$",
            line,
        )
        if arrow_match:
            left_raw = arrow_match.group(1)
            bidi = bool(arrow_match.group(2))
            edge_label = arrow_match.group(3) or arrow_match.group(4) or arrow_match.group(5) or arrow_match.group(6)
            right_raw = arrow_match.group(8)
            u = parse_endpoint(left_raw)
            v = parse_endpoint(right_raw)
            edges.append({"from": u, "to": v, "label": edge_label.strip() if edge_label else None, "bidirectional": bidi})
            continue

        parse_endpoint(line)

    return {
        "direction": direction,
        "groups": groups,
        "nodes": list(nodes_map.values()),
        "edges": edges,
    }


# ─── Incremental Mutations ───────────────────────────────────────────────────


def add_group_to_canvas(
    data: dict[str, Any],
    *,
    label: str,
    group_id: str | None = None,
    color: str | None = None,
    x: int | None = None,
    y: int | None = None,
    width: int = 560,
    height: int = 360,
) -> tuple[dict[str, Any], dict[str, Any]]:
    nodes = list(data.get("nodes") or [])
    bounds = compute_bounds(nodes)
    gid = group_id or make_id(f"group:{label}:{len(nodes)}")
    if any(isinstance(n, dict) and n.get("id") == gid for n in nodes):
        raise CanvasError(f"node id already exists: {gid!r}", code=2)
    gx = snap(x if x is not None else (bounds["max_x"] + 120 if nodes else 0))
    gy = snap(y if y is not None else (bounds["min_y"] if nodes else 0))
    grp: dict[str, Any] = {
        "id": gid,
        "type": "group",
        "label": label,
        "x": gx,
        "y": gy,
        "width": snap_up(width),
        "height": snap_up(height),
    }
    if color:
        grp["color"] = normalize_color(color)
    nodes.append(grp)
    updated = canonicalize_canvas({"nodes": nodes, "edges": data.get("edges") or []})
    return updated, grp


def add_node_to_canvas(
    data: dict[str, Any],
    *,
    node_type: str = "text",
    node_id: str | None = None,
    text: str | None = None,
    file_path: str | None = None,
    subpath: str | None = None,
    url: str | None = None,
    group_id: str | None = None,
    color: str | None = None,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    nodes = list(data.get("nodes") or [])
    nid = node_id or make_id(f"node:{node_type}:{text or file_path or url}:{len(nodes)}")
    if any(isinstance(n, dict) and n.get("id") == nid for n in nodes):
        raise CanvasError(f"node id already exists: {nid!r}", code=2)

    raw_leaf: dict[str, Any] = {"type": node_type, "text": text or "", "file": file_path or "", "url": url or ""}
    if width:
        raw_leaf["width"] = width
    if height:
        raw_leaf["height"] = height
    w, h = measure_spec_leaf(raw_leaf)

    if x is not None and y is not None:
        nx, ny = snap(x), snap(y)
    elif group_id:
        grp = next((n for n in nodes if isinstance(n, dict) and n.get("id") == group_id and n.get("type") == "group"), None)
        if grp is None:
            raise CanvasError(f"group not found: {group_id!r}", code=2)
        gx, gy, gw, gh = int(grp["x"]), int(grp["y"]), int(grp["width"]), int(grp["height"])
        inside = [
            n
            for n in nodes
            if isinstance(n, dict)
            and n.get("type") != "group"
            and gx <= int(n["x"]) + int(n["width"]) / 2 <= gx + gw
            and gy <= int(n["y"]) + int(n["height"]) / 2 <= gy + gh
        ]
        nx = snap(gx + 40)
        ny = snap(max((int(c["y"]) + int(c["height"]) + 40 for c in inside), default=gy + 68))
        grp["width"] = snap_up(max(gw, (nx - gx) + w + 40))
        grp["height"] = snap_up(max(gh, (ny - gy) + h + 40))
    else:
        bounds = compute_bounds(nodes)
        nx = snap(bounds["max_x"] + 80 if nodes else 0)
        ny = snap(bounds["min_y"] if nodes else 0)

    node: dict[str, Any] = {"id": nid, "type": node_type, "x": nx, "y": ny, "width": w, "height": h}
    if color:
        node["color"] = normalize_color(color)
    if node_type == "text":
        node["text"] = text or ""
    elif node_type == "file":
        if not file_path:
            raise CanvasError("file node requires --file", code=2)
        node["file"] = file_path.replace("\\", "/")
        if subpath:
            node["subpath"] = subpath if subpath.startswith("#") else f"#{subpath}"
    elif node_type == "link":
        if not url:
            raise CanvasError("link node requires --url", code=2)
        node["url"] = url
    else:
        raise CanvasError(f"unsupported node type {node_type!r}", code=2)

    nodes.append(node)
    updated = canonicalize_canvas({"nodes": nodes, "edges": data.get("edges") or []})
    return updated, _clean_node_dict(node)


def connect_nodes_in_canvas(
    data: dict[str, Any],
    *,
    from_node: str,
    to_node: str,
    edge_id: str | None = None,
    label: str | None = None,
    color: str | None = None,
    from_side: str | None = None,
    to_side: str | None = None,
    bidirectional: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    nodes = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
    edges = list(data.get("edges") or [])
    by_id = {n["id"]: n for n in nodes}
    if from_node not in by_id:
        raise CanvasError(f"fromNode not found: {from_node!r}", code=2)
    if to_node not in by_id:
        raise CanvasError(f"toNode not found: {to_node!r}", code=2)

    u = by_id[from_node]
    v = by_id[to_node]
    auto_from, auto_to = choose_ports(
        (int(u["x"]), int(u["y"]), int(u["width"]), int(u["height"])),
        (int(v["x"]), int(v["y"]), int(v["width"]), int(v["height"])),
    )
    eid = edge_id or make_id(f"edge:{from_node}->{to_node}:{label or ''}:{len(edges)}")
    edge: dict[str, Any] = {
        "id": eid,
        "fromNode": from_node,
        "fromSide": from_side or auto_from,
        "toNode": to_node,
        "toSide": to_side or auto_to,
    }
    if bidirectional:
        edge["fromEnd"] = "arrow"
        edge["toEnd"] = "arrow"
    if color:
        edge["color"] = normalize_color(color)
    if label:
        edge["label"] = label
    edges.append(edge)
    updated = canonicalize_canvas({"nodes": nodes, "edges": edges})
    return updated, _clean_edge_dict(edge)


# ─── Portable Exporters (HTML / SVG / Markdown) ──────────────────────────────


def _render_inline_md(text: str, *, html_canvas_links: bool = True) -> str:
    escaped = html.escape(text)
    # Inline code
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    # Bold & italic
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)

    # Wikilinks [[Target|Alias]] or [[Target]]
    def repl_wiki(m: re.Match[str]) -> str:
        raw_target = html.unescape(m.group(1)).strip()
        alias = html.unescape(m.group(2)).strip() if m.group(2) else Path(raw_target).stem
        if raw_target.endswith(".canvas") and html_canvas_links:
            href = html.escape(Path(raw_target).with_suffix(".html").name)
            return f'<a class="wikilink canvas-jump" href="{href}">🗺️ {html.escape(alias)}</a>'
        note_key = html.escape(raw_target if raw_target.endswith(".md") else f"{raw_target}.md")
        return f'<a class="wikilink note-jump" href="#" data-note="{note_key}">📄 {html.escape(alias)}</a>'

    escaped = WIKILINK_RE.sub(repl_wiki, escaped)
    # Standard Markdown links [label](url)
    escaped = re.sub(
        r"\[([^\]]+)\]\((https?://[^\s)]+|[^\s)]+\.html)\)",
        r'<a href="\2" target="_blank" rel="noopener">\1</a>',
        escaped,
    )
    return escaped


def render_markdown_to_html(md_text: str) -> str:
    """Zero-dependency clean Markdown-to-HTML converter supporting headings, code, tables, callouts, and lists."""
    lines = md_text.replace("\r\n", "\n").split("\n")
    # Strip optional YAML frontmatter for clean reader display
    if lines and lines[0].strip() == "---":
        for idx in range(1, min(len(lines), 45)):
            if lines[idx].strip() == "---":
                lines = lines[idx + 1 :]
                break

    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            lang = html.escape(stripped[3:].strip())
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(html.escape(lines[i]))
                i += 1
            i += 1
            lang_badge = f'<span class="code-lang">{lang}</span>' if lang else ""
            out.append(f'<div class="code-wrap">{lang_badge}<pre><code>' + "\n".join(code_lines) + "</code></pre></div>")
            continue

        # Table
        if stripped.startswith("|") and stripped.endswith("|"):
            t_rows: list[list[str]] = []
            has_header = False
            while i < n and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                r_str = lines[i].strip()[1:-1]
                if re.match(r"^\s*[-:| ]+\s*$", r_str):
                    has_header = True
                else:
                    t_rows.append([c.strip() for c in r_str.split("|")])
                i += 1
            if t_rows:
                t_html = ['<div class="table-wrap"><table>']
                if has_header:
                    t_html.append("<thead><tr>" + "".join(f"<th>{_render_inline_md(c)}</th>" for c in t_rows[0]) + "</tr></thead>")
                    body_rows = t_rows[1:]
                else:
                    body_rows = t_rows
                if body_rows:
                    t_html.append("<tbody>")
                    for br in body_rows:
                        t_html.append("<tr>" + "".join(f"<td>{_render_inline_md(c)}</td>" for c in br) + "</tr>")
                    t_html.append("</tbody>")
                t_html.append("</table></div>")
                out.append("".join(t_html))
            continue

        # Headings
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            out.append(f"<h{lvl}>{_render_inline_md(hm.group(2).strip())}</h{lvl}>")
            i += 1
            continue

        if stripped in ("---", "***", "___"):
            out.append("<hr/>")
            i += 1
            continue

        # Callout / Blockquote
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            callout_m = re.match(r"^\[!([A-Za-z]+)\]\s*(.*)$", q_lines[0]) if q_lines else None
            if callout_m:
                kind = callout_m.group(1).lower()
                ctitle = callout_m.group(2).strip() or kind.upper()
                body_html = "<br/>".join(_render_inline_md(ql) for ql in q_lines[1:] if ql)
                out.append(
                    f'<div class="callout callout-{html.escape(kind)}">'
                    f'<div class="callout-title">{_render_inline_md(ctitle)}</div>'
                    f'{f"<div class=callout-body>{body_html}</div>" if body_html else ""}'
                    f"</div>"
                )
            else:
                out.append("<blockquote>" + "<br/>".join(_render_inline_md(ql) for ql in q_lines) + "</blockquote>")
            continue

        # Unordered / Ordered lists
        if re.match(r"^([-*+]|\d+\.)\s+", stripped):
            ordered = bool(re.match(r"^\d+\.\s+", stripped))
            tag = "ol" if ordered else "ul"
            items_html: list[str] = []
            while i < n and re.match(r"^\s*([-*+]|\d+\.)\s+", lines[i]):
                li_txt = re.sub(r"^\s*([-*+]|\d+\.)\s+", "", lines[i]).strip()
                items_html.append(f"<li>{_render_inline_md(li_txt)}</li>")
                i += 1
            out.append(f"<{tag}>" + "".join(items_html) + f"</{tag}>")
            continue

        # Paragraph
        p_lines: list[str] = []
        while (
            i < n
            and lines[i].strip()
            and not lines[i].strip().startswith(("```", "#", ">", "|"))
            and not re.match(r"^([-*+]|\d+\.)\s+", lines[i].strip())
        ):
            p_lines.append(_render_inline_md(lines[i].strip()))
            i += 1
        out.append("<p>" + " ".join(p_lines) + "</p>")

    return "\n".join(out)


def _port_anchor(node: dict[str, Any], side: str | None) -> tuple[float, float, float, float]:
    x, y, w, h = float(node["x"]), float(node["y"]), float(node["width"]), float(node["height"])
    if side == "top":
        return x + w / 2, y, 0.0, -1.0
    if side == "bottom":
        return x + w / 2, y + h, 0.0, 1.0
    if side == "left":
        return x, y + h / 2, -1.0, 0.0
    return x + w, y + h / 2, 1.0, 0.0


def export_canvas_svg(data: dict[str, Any], *, title: str = "Canvas") -> str:
    nodes = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (data.get("edges") or []) if isinstance(e, dict)]
    bounds = compute_bounds(nodes)
    pad = 80
    vx = bounds["min_x"] - pad
    vy = bounds["min_y"] - pad
    vw = max(600, bounds["width"] + pad * 2)
    vh = max(400, bounds["height"] + pad * 2)
    by_id = {n["id"]: n for n in nodes}

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vx} {vy} {vw} {vh}" width="{vw}" height="{vh}" style="background:#0f1117;font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Inter,sans-serif;">',
        "<defs>",
        '<marker id="arrow-default" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#94a3b8"/>',
        "</marker>",
    ]
    for ck, ch in PRESET_HEX.items():
        parts.append(
            f'<marker id="arrow-{ck}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="{ch}"/></marker>'
        )
    parts.append("</defs>")
    parts.append(f"<title>{html.escape(title)}</title>")

    # Groups first
    for n in nodes:
        if n.get("type") != "group":
            continue
        stroke = color_to_hex(n.get("color"), "#475569")
        x, y, w, h = int(n["x"]), int(n["y"]), int(n["width"]), int(n["height"])
        parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="{stroke}" fill-opacity="0.07" stroke="{stroke}" stroke-opacity="0.55" stroke-width="2"/>'
        )
        if n.get("label"):
            parts.append(
                f'<text x="{x + 20}" y="{y + 34}" fill="{stroke}" font-size="16" font-weight="700">{html.escape(str(n["label"]))}</text>'
            )

    # Edges
    for e in edges:
        u = by_id.get(e.get("fromNode"))
        v = by_id.get(e.get("toNode"))
        if not u or not v:
            continue
        f_side = e.get("fromSide")
        t_side = e.get("toSide")
        if not f_side or not t_side:
            af, at = choose_ports(
                (int(u["x"]), int(u["y"]), int(u["width"]), int(u["height"])),
                (int(v["x"]), int(v["y"]), int(v["width"]), int(v["height"])),
            )
            f_side = f_side or af
            t_side = t_side or at
        x1, y1, nx1, ny1 = _port_anchor(u, f_side)
        x2, y2, nx2, ny2 = _port_anchor(v, t_side)
        dist = max(60.0, min(260.0, math.hypot(x2 - x1, y2 - y1) * 0.42))
        cx1, cy1 = x1 + nx1 * dist, y1 + ny1 * dist
        cx2, cy2 = x2 + nx2 * dist, y2 + ny2 * dist
        ec = e.get("color")
        stroke = color_to_hex(ec, "#94a3b8")
        marker_id = f"arrow-{ec}" if ec in PRESET_HEX else "arrow-default"
        m_end = "" if e.get("toEnd") == "none" else f' marker-end="url(#{marker_id})"'
        m_start = f' marker-start="url(#{marker_id})"' if e.get("fromEnd") == "arrow" else ""
        parts.append(
            f'<path d="M {x1:.1f} {y1:.1f} C {cx1:.1f} {cy1:.1f}, {cx2:.1f} {cy2:.1f}, {x2:.1f} {y2:.1f}" '
            f'fill="none" stroke="{stroke}" stroke-width="2.2"{m_start}{m_end}/>'
        )
        if e.get("label"):
            mx = 0.125 * x1 + 0.375 * cx1 + 0.375 * cx2 + 0.125 * x2
            my = 0.125 * y1 + 0.375 * cy1 + 0.375 * cy2 + 0.125 * y2
            lbl = str(e["label"])
            lw = max(56, len(lbl) * 7 + 20)
            parts.append(
                f'<rect x="{mx - lw/2:.1f}" y="{my - 12:.1f}" width="{lw}" height="24" rx="12" fill="#1e2433" stroke="{stroke}" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{mx:.1f}" y="{my + 4:.1f}" fill="#e2e8f0" font-size="12" text-anchor="middle">{html.escape(lbl)}</text>'
            )

    # Leaf cards
    for n in nodes:
        if n.get("type") == "group":
            continue
        stroke = color_to_hex(n.get("color"), "#334155")
        x, y, w, h = int(n["x"]), int(n["y"]), int(n["width"]), int(n["height"])
        parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="#181c27" stroke="{stroke}" stroke-width="1.8"/>'
        )
        raw_summary = ""
        if n.get("type") == "text":
            raw_summary = str(n.get("text") or "")
        elif n.get("type") == "file":
            raw_summary = f"📄 {n.get('file')}{n.get('subpath') or ''}"
        elif n.get("type") == "link":
            raw_summary = f"🔗 {n.get('url')}"

        clean_lines: list[str] = []
        max_chars = max(20, int((w - 36) / 7.8))
        for ln in raw_summary.splitlines():
            s = re.sub(r"^[#>\s]+", "", ln).strip()
            s = re.sub(r"[`*_]", "", s)
            if not s:
                continue
            while len(s) > max_chars:
                clean_lines.append(s[:max_chars])
                s = s[max_chars:]
            clean_lines.append(s)

        max_rows = max(2, int((h - 32) / 20))
        for r_idx, cl in enumerate(clean_lines[:max_rows]):
            fw = "700" if r_idx == 0 else "400"
            fill = "#f8fafc" if r_idx == 0 else "#cbd5e1"
            parts.append(
                f'<text x="{x + 18}" y="{y + 30 + r_idx * 20}" fill="{fill}" font-size="13.5" font-weight="{fw}">{html.escape(cl)}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


def export_canvas_markdown(data: dict[str, Any], *, title: str = "Canvas") -> str:
    nodes = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (data.get("edges") or []) if isinstance(e, dict)]
    groups = [n for n in nodes if n.get("type") == "group"]
    leaves = [n for n in nodes if n.get("type") != "group"]

    lines = [f"# {title}", "", f"- **Groups:** {len(groups)}  |  **Cards:** {len(leaves)}  |  **Connections:** {len(edges)}", ""]
    if groups:
        lines.append("## Spatial Groups")
        for g in groups:
            lines.append(f"- **{g.get('label') or g['id']}** (`{g['id']}`)")
        lines.append("")

    lines.append("## Cards")
    for lf in leaves:
        ntype = lf.get("type")
        lines.append(f"### `{lf['id']}` ({ntype})")
        if ntype == "text":
            lines.append(str(lf.get("text") or "").strip())
        elif ntype == "file":
            lines.append(f"- Embedded file: `[[{lf.get('file')}{lf.get('subpath') or ''}]]`")
        elif ntype == "link":
            lines.append(f"- URL: {lf.get('url')}")
        lines.append("")

    if edges:
        lines.append("## Connections")
        for e in edges:
            lbl = f" — *{e['label']}*" if e.get("label") else ""
            arrow = "↔" if e.get("fromEnd") == "arrow" else "→"
            lines.append(f"- `{e['fromNode']}` {arrow} `{e['toNode']}`{lbl}")
        lines.append("")
    return "\n".join(lines)


def export_canvas_html(
    data: dict[str, Any],
    *,
    title: str = "Canvas",
    vault_root: Path | None = None,
    has_overview: bool = False,
) -> str:
    """Render a zero-dependency single-file interactive pan/zoom HTML spatial viewer."""
    nodes = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (data.get("edges") or []) if isinstance(e, dict)]
    bounds = compute_bounds(nodes)
    by_id = {n["id"]: n for n in nodes}

    origin_x = bounds["min_x"] - 120
    origin_y = bounds["min_y"] - 120
    stage_w = max(1200, bounds["width"] + 240)
    stage_h = max(800, bounds["height"] + 240)

    embedded_notes: dict[str, dict[str, str]] = {}

    def load_vault_note(rel_file: str, subpath: str | None = None) -> tuple[str, str]:
        """Return (card_preview_html, full_note_key)."""
        norm_rel = rel_file.replace("\\", "/").lstrip("/")
        if vault_root is None:
            return f"<p><code>{html.escape(norm_rel)}</code></p>", norm_rel
        cand = (vault_root / norm_rel).resolve()
        try:
            ok = cand.is_relative_to(vault_root.resolve()) and cand.is_file()
        except ValueError:
            ok = False
        if not ok:
            return f'<p class="muted">Missing vault file: <code>{html.escape(norm_rel)}</code></p>', norm_rel
        raw_md = cand.read_text(encoding="utf-8", errors="replace")
        if norm_rel not in embedded_notes:
            embedded_notes[norm_rel] = {
                "title": cand.stem,
                "path": norm_rel,
                "html": render_markdown_to_html(raw_md),
            }
        preview_md = raw_md
        if subpath and subpath.startswith("#"):
            target_h = subpath[1:].strip().lower()
            src_lines = raw_md.splitlines()
            start_i = None
            start_lvl = 1
            for idx, ln in enumerate(src_lines):
                hm = re.match(r"^(#{1,6})\s+(.+?)\s*$", ln.strip())
                if hm:
                    if start_i is None and hm.group(2).strip().lower() == target_h:
                        start_i = idx
                        start_lvl = len(hm.group(1))
                    elif start_i is not None and len(hm.group(1)) <= start_lvl:
                        preview_md = "\n".join(src_lines[start_i:idx])
                        break
            else:
                if start_i is not None:
                    preview_md = "\n".join(src_lines[start_i:])
        excerpt_lines = preview_md.splitlines()[:28]
        return render_markdown_to_html("\n".join(excerpt_lines)), norm_rel

    # Also pre-bundle any [[wikilink]] notes referenced inside text cards so clicking them opens the reader drawer!
    if vault_root is not None:
        for link_target in extract_canvas_links(data):
            cand_rel = link_target if ("." in Path(link_target).name) else f"{link_target}.md"
            if cand_rel.endswith(".md"):
                direct = vault_root / cand_rel
                if not direct.is_file():
                    matches = [
                        p
                        for p in vault_root.rglob("*.md")
                        if p.stem.lower() == Path(link_target).stem.lower() and ".obsidian" not in p.parts
                    ]
                    if matches:
                        cand_rel = matches[0].relative_to(vault_root).as_posix()
                load_vault_note(cand_rel)

    group_pills_html: list[str] = []
    stage_groups_html: list[str] = []
    stage_cards_html: list[str] = []

    for n in nodes:
        x = int(n["x"]) - origin_x
        y = int(n["y"]) - origin_y
        w = int(n["width"])
        h = int(n["height"])
        accent = color_to_hex(n.get("color"), "#64748b")
        nid = html.escape(str(n["id"]))

        if n.get("type") == "group":
            label = str(n.get("label") or "")
            if label:
                group_pills_html.append(
                    f'<button class="pill" data-focus-x="{x}" data-focus-y="{y}" data-focus-w="{w}" data-focus-h="{h}" '
                    f'style="--accent:{accent}"><span class="dot"></span>{html.escape(label)}</button>'
                )
            label_bar = f'<div class="group-label">{html.escape(label)}</div>' if label else ""
            stage_groups_html.append(
                f'<div class="canvas-group" id="node-{nid}" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;--accent:{accent}">'
                f"{label_bar}</div>"
            )
            continue

        ntype = n.get("type")
        if ntype == "text":
            raw_txt = str(n.get("text") or "")
            inner = render_markdown_to_html(raw_txt)
            search_blob = html.escape(re.sub(r"\s+", " ", raw_txt).lower()[:500])
            stage_cards_html.append(
                f'<article class="canvas-card card-text" id="node-{nid}" data-search="{search_blob}" '
                f'style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;--accent:{accent}">'
                f'<div class="card-body">{inner}</div></article>'
            )
        elif ntype == "file":
            f_rel = str(n.get("file") or "")
            sub = n.get("subpath")
            if f_rel.endswith(CANVAS_SUFFIX):
                sibling_html = html.escape(Path(f_rel).with_suffix(".html").name)
                stem = html.escape(Path(f_rel).stem)
                sub_summary = ""
                if vault_root is not None and (vault_root / f_rel).is_file():
                    try:
                        sub_data = json.loads((vault_root / f_rel).read_text(encoding="utf-8"))
                        s_nodes = sub_data.get("nodes") or []
                        s_groups = [g.get("label") for g in s_nodes if isinstance(g, dict) and g.get("type") == "group" and g.get("label")]
                        s_edges = sub_data.get("edges") or []
                        chips = "".join(f'<span class="mini-chip">{html.escape(str(gl))}</span>' for gl in s_groups[:6])
                        sub_summary = (
                            f'<p class="muted">{len(s_nodes)} nodes · {len(s_edges)} connections</p>'
                            f'<div class="chip-row">{chips}</div>'
                        )
                    except Exception:
                        pass
                stage_cards_html.append(
                    f'<article class="canvas-card card-subcanvas" id="node-{nid}" data-search="{stem.lower()}" '
                    f'style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;--accent:{accent}">'
                    f'<div class="file-header"><span>🗺️ Sub-Canvas</span><code>{html.escape(f_rel)}</code></div>'
                    f'<div class="card-body"><h3>{stem}</h3>{sub_summary}'
                    f'<a class="open-btn" href="{sibling_html}">Open Interactive Canvas →</a></div></article>'
                )
            else:
                preview_html, note_key = load_vault_note(f_rel, sub)
                badge = html.escape(f"{f_rel}{sub or ''}")
                stage_cards_html.append(
                    f'<article class="canvas-card card-file" id="node-{nid}" data-search="{html.escape(f_rel.lower())}" '
                    f'style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;--accent:{accent}">'
                    f'<div class="file-header"><span>📄 { badge }</span>'
                    f'<button class="drawer-btn note-jump" data-note="{html.escape(note_key)}">Expand ↗</button></div>'
                    f'<div class="card-body">{preview_html}</div></article>'
                )
        elif ntype == "link":
            u_str = str(n.get("url") or "")
            stage_cards_html.append(
                f'<article class="canvas-card card-link" id="node-{nid}" data-search="{html.escape(u_str.lower())}" '
                f'style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;--accent:{accent}">'
                f'<div class="file-header"><span>🔗 External Link</span></div>'
                f'<div class="card-body"><p><a href="{html.escape(u_str)}" target="_blank" rel="noopener">{html.escape(u_str)}</a></p></div></article>'
            )

    # SVG edges overlay in stage coordinates
    svg_edges: list[str] = [
        f'<svg class="edges-layer" width="{stage_w}" height="{stage_h}" viewBox="0 0 {stage_w} {stage_h}">',
        "<defs>",
        '<marker id="m-default" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#94a3b8"/></marker>',
    ]
    custom_colors_seen: set[str] = set()
    for ck, ch in PRESET_HEX.items():
        svg_edges.append(
            f'<marker id="m-{ck}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="{ch}"/></marker>'
        )

    edge_paths_html: list[str] = []
    edge_labels_html: list[str] = []
    for e in edges:
        u = by_id.get(e.get("fromNode"))
        v = by_id.get(e.get("toNode"))
        if not u or not v:
            continue
        f_side = e.get("fromSide")
        t_side = e.get("toSide")
        if not f_side or not t_side:
            af, at = choose_ports(
                (int(u["x"]), int(u["y"]), int(u["width"]), int(u["height"])),
                (int(v["x"]), int(v["y"]), int(v["width"]), int(v["height"])),
            )
            f_side = f_side or af
            t_side = t_side or at
        x1, y1, nx1, ny1 = _port_anchor(u, f_side)
        x2, y2, nx2, ny2 = _port_anchor(v, t_side)
        x1 -= origin_x
        y1 -= origin_y
        x2 -= origin_x
        y2 -= origin_y
        dist = max(60.0, min(280.0, math.hypot(x2 - x1, y2 - y1) * 0.42))
        cx1, cy1 = x1 + nx1 * dist, y1 + ny1 * dist
        cx2, cy2 = x2 + nx2 * dist, y2 + ny2 * dist

        ec = e.get("color")
        stroke = color_to_hex(ec, "#94a3b8")
        if ec in PRESET_HEX:
            mid = f"m-{ec}"
        elif ec and HEX_COLOR_RE.match(str(ec)):
            cid = "m-hex-" + str(ec)[1:].lower()
            if cid not in custom_colors_seen:
                custom_colors_seen.add(cid)
                svg_edges.append(
                    f'<marker id="{cid}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                    f'<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="{stroke}"/></marker>'
                )
            mid = cid
        else:
            mid = "m-default"

        m_end = "" if e.get("toEnd") == "none" else f' marker-end="url(#{mid})"'
        m_start = f' marker-start="url(#{mid})"' if e.get("fromEnd") == "arrow" else ""
        edge_paths_html.append(
            f'<path d="M {x1:.1f} {y1:.1f} C {cx1:.1f} {cy1:.1f}, {cx2:.1f} {cy2:.1f}, {x2:.1f} {y2:.1f}" '
            f'fill="none" stroke="{stroke}" stroke-width="2.4" stroke-opacity="0.88"{m_start}{m_end}/>'
        )
        if e.get("label"):
            mx = 0.125 * x1 + 0.375 * cx1 + 0.375 * cx2 + 0.125 * x2
            my = 0.125 * y1 + 0.375 * cy1 + 0.375 * cy2 + 0.125 * y2
            edge_labels_html.append(
                f'<div class="edge-label" style="left:{mx:.1f}px;top:{my:.1f}px;--accent:{stroke}">{html.escape(str(e["label"]))}</div>'
            )

    svg_edges.append("</defs>")
    svg_edges.extend(edge_paths_html)
    svg_edges.append("</svg>")

    home_btn = '<a class="tool-btn home-btn" href="00-Overview.html" title="Back to Overview Atlas">← Atlas Overview</a>' if has_overview else ""
    notes_json = json.dumps(embedded_notes, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)} — JSON Canvas Viewer</title>
<style>
:root {{
  --bg: #0b0e14;
  --dot: rgba(148, 163, 184, 0.16);
  --panel: rgba(17, 22, 33, 0.90);
  --card: #151a26;
  --card-hover: #1a2030;
  --text: #e2e8f0;
  --muted: #94a3b8;
  --border: rgba(148, 163, 184, 0.22);
  --code-bg: #0d111a;
}}
html[data-theme="light"] {{
  --bg: #f4f6fb;
  --dot: rgba(71, 85, 105, 0.20);
  --panel: rgba(255, 255, 255, 0.92);
  --card: #ffffff;
  --card-hover: #f8fafc;
  --text: #0f172a;
  --muted: #475569;
  --border: rgba(100, 116, 139, 0.28);
  --code-bg: #f1f5f9;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; overflow: hidden; width: 100vw; height: 100vh;
  background-color: var(--bg);
  background-image: radial-gradient(var(--dot) 1.25px, transparent 1.25px);
  background-size: 24px 24px;
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Inter, Roboto, sans-serif;
  user-select: none;
}}
.topbar {{
  position: fixed; top: 12px; left: 12px; right: 12px; z-index: 50;
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 8px 14px; border-radius: 14px;
  background: var(--panel); backdrop-filter: blur(14px);
  border: 1px solid var(--border); box-shadow: 0 10px 30px rgba(0,0,0,0.32);
}}
.brand {{ font-weight: 700; font-size: 15px; letter-spacing: -0.01em; margin-right: 6px; white-space: nowrap; }}
.pills {{ display: flex; gap: 6px; overflow-x: auto; max-width: 54vw; padding-bottom: 2px; }}
.pill {{
  display: inline-flex; align-items: center; gap: 6px;
  background: rgba(148,163,184,0.10); color: var(--text);
  border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
  border-radius: 999px; padding: 4px 11px; font-size: 12px; font-weight: 600;
  cursor: pointer; white-space: nowrap; transition: all 0.15s ease;
}}
.pill:hover {{ background: color-mix(in srgb, var(--accent) 22%, transparent); transform: translateY(-1px); }}
.pill .dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--accent); }}
.spacer {{ flex: 1; }}
.search-input {{
  background: var(--code-bg); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 5px 10px; font-size: 12.5px; width: 170px;
}}
.tool-btn {{
  background: rgba(148,163,184,0.12); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 5px 10px; font-size: 12px; font-weight: 600;
  cursor: pointer; text-decoration: none; white-space: nowrap;
}}
.tool-btn:hover {{ background: rgba(148,163,184,0.22); }}
.home-btn {{ border-color: rgba(6,182,212,0.5); color: #22d3ee; }}
html[data-theme="light"] .home-btn {{ color: #0284c7; }}
#viewport {{ width: 100vw; height: 100vh; cursor: grab; position: relative; overflow: hidden; }}
#viewport.dragging {{ cursor: grabbing; }}
#stage {{
  position: absolute; left: 0; top: 0;
  width: {stage_w}px; height: {stage_h}px;
  transform-origin: 0 0; will-change: transform;
}}
.edges-layer {{ position: absolute; left: 0; top: 0; pointer-events: none; z-index: 2; }}
.edge-label {{
  position: absolute; transform: translate(-50%, -50%); z-index: 4;
  background: var(--card); color: var(--text);
  border: 1px solid color-mix(in srgb, var(--accent) 65%, var(--border));
  padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 600;
  white-space: nowrap; pointer-events: none; box-shadow: 0 3px 10px rgba(0,0,0,0.25);
}}
.canvas-group {{
  position: absolute; z-index: 1; border-radius: 18px;
  background: color-mix(in srgb, var(--accent) 7%, transparent);
  border: 2px solid color-mix(in srgb, var(--accent) 48%, transparent);
}}
.group-label {{
  position: absolute; top: 14px; left: 18px;
  color: var(--accent); font-weight: 700; font-size: 15px; letter-spacing: 0.01em;
  background: color-mix(in srgb, var(--accent) 15%, var(--bg));
  padding: 4px 12px; border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--accent) 38%, transparent);
}}
.canvas-card {{
  position: absolute; z-index: 3; border-radius: 13px;
  background: var(--card);
  border: 1.6px solid color-mix(in srgb, var(--accent) 55%, var(--border));
  border-top: 4px solid var(--accent);
  box-shadow: 0 8px 24px rgba(0,0,0,0.26);
  display: flex; flex-direction: column; overflow: hidden;
  user-select: text; transition: box-shadow 0.15s ease, border-color 0.15s ease;
}}
.canvas-card:hover {{ background: var(--card-hover); box-shadow: 0 12px 32px rgba(0,0,0,0.38); z-index: 6; }}
.canvas-card.search-hit {{ outline: 3px solid #eab308; box-shadow: 0 0 0 6px rgba(234,179,8,0.25); z-index: 8; }}
.canvas-card.search-dim {{ opacity: 0.28; }}
.file-header {{
  display: flex; justify-content: space-between; align-items: center; gap: 8px;
  padding: 7px 14px; font-size: 11.5px; font-weight: 600; color: var(--muted);
  background: rgba(148,163,184,0.08); border-bottom: 1px solid var(--border);
}}
.drawer-btn, .open-btn {{
  background: color-mix(in srgb, var(--accent) 20%, transparent);
  color: var(--text); border: 1px solid color-mix(in srgb, var(--accent) 55%, transparent);
  border-radius: 7px; padding: 3px 9px; font-size: 11.5px; font-weight: 600;
  cursor: pointer; text-decoration: none; display: inline-block;
}}
.open-btn {{ margin-top: 10px; padding: 7px 13px; font-size: 12.5px; }}
.card-body {{ padding: 14px 18px; overflow-y: auto; font-size: 13.5px; line-height: 1.55; flex: 1; }}
.card-body h1 {{ font-size: 20px; margin: 0 0 10px; line-height: 1.25; }}
.card-body h2 {{ font-size: 17px; margin: 0 0 8px; line-height: 1.3; }}
.card-body h3 {{ font-size: 15px; margin: 0 0 8px; line-height: 1.35; }}
.card-body h4 {{ font-size: 13.5px; margin: 0 0 6px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
.card-body p {{ margin: 0 0 9px; }}
.card-body p:last-child, .card-body ul:last-child, .card-body ol:last-child {{ margin-bottom: 0; }}
.card-body ul, .card-body ol {{ margin: 0 0 9px; padding-left: 19px; }}
.card-body li {{ margin-bottom: 4px; }}
.card-body code {{
  font-family: "SF Mono", ui-monospace, Menlo, Consolas, monospace;
  font-size: 12px; background: var(--code-bg); padding: 1.5px 5px; border-radius: 5px;
  border: 1px solid var(--border);
}}
.code-wrap {{ position: relative; margin: 8px 0; }}
.code-wrap pre {{
  margin: 0; padding: 11px 13px; border-radius: 8px; background: var(--code-bg);
  border: 1px solid var(--border); overflow-x: auto; line-height: 1.45;
}}
.code-wrap pre code {{ border: none; padding: 0; background: none; font-size: 12px; }}
.code-lang {{
  position: absolute; top: 5px; right: 9px; font-size: 10px; color: var(--muted);
  text-transform: uppercase; font-weight: 700;
}}
.table-wrap {{ overflow-x: auto; margin: 8px 0; }}
table {{ width: 100%; border-collapse: collapse; font-size: 12.2px; }}
th, td {{ border: 1px solid var(--border); padding: 5px 8px; text-align: left; }}
th {{ background: rgba(148,163,184,0.10); font-weight: 700; }}
blockquote, .callout {{
  margin: 8px 0; padding: 8px 12px; border-left: 3.5px solid var(--accent);
  background: rgba(148,163,184,0.08); border-radius: 0 8px 8px 0; font-size: 12.8px;
}}
.callout-title {{ font-weight: 700; margin-bottom: 3px; }}
.wikilink {{
  color: #38bdf8; text-decoration: none; font-weight: 600;
  border-bottom: 1px dashed rgba(56,189,248,0.5);
}}
html[data-theme="light"] .wikilink {{ color: #0284c7; }}
.chip-row {{ display: flex; flex-wrap: wrap; gap: 5px; margin: 8px 0; }}
.mini-chip {{ font-size: 11px; padding: 2px 8px; border-radius: 999px; background: rgba(148,163,184,0.13); }}
.muted {{ color: var(--muted); font-size: 12.5px; }}
.hud {{
  position: fixed; bottom: 14px; right: 14px; z-index: 40;
  background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
  padding: 6px 12px; font-size: 11.5px; color: var(--muted); backdrop-filter: blur(10px);
}}
#drawer {{
  position: fixed; top: 0; right: -560px; width: min(540px, 92vw); height: 100vh; z-index: 80;
  background: var(--card); border-left: 1px solid var(--border);
  box-shadow: -12px 0 40px rgba(0,0,0,0.45); transition: right 0.22s ease;
  display: flex; flex-direction: column; user-select: text;
}}
#drawer.open {{ right: 0; }}
.drawer-top {{
  display: flex; justify-content: space-between; align-items: center;
  padding: 14px 20px; border-bottom: 1px solid var(--border); background: var(--panel);
}}
.drawer-content {{ padding: 20px 24px; overflow-y: auto; flex: 1; font-size: 14px; line-height: 1.65; }}
</style>
</head>
<body>
<header class="topbar">
  {home_btn}
  <div class="brand">🗺️ {html.escape(title)}</div>
  <div class="pills">{"".join(group_pills_html)}</div>
  <div class="spacer"></div>
  <input id="search" class="search-input" type="search" placeholder="Filter cards (/)..."/>
  <button class="tool-btn" id="btn-fit" title="Fit entire canvas (F)">Fit</button>
  <button class="tool-btn" id="btn-100" title="Reset to 100% (1)">100%</button>
  <button class="tool-btn" id="btn-theme" title="Toggle Dark/Light theme">Theme</button>
</header>

<div id="viewport">
  <div id="stage">
    {"".join(stage_groups_html)}
    {"".join(svg_edges)}
    {"".join(edge_labels_html)}
    {"".join(stage_cards_html)}
  </div>
</div>

<div class="hud"><span id="zoom-readout">100%</span> · Drag background to pan · Scroll/Pinch to zoom · Double-click card to focus</div>

<aside id="drawer">
  <div class="drawer-top">
    <div><strong id="drawer-title">Note</strong><div class="muted" id="drawer-path"></div></div>
    <button class="tool-btn" id="drawer-close">Close (Esc)</button>
  </div>
  <div class="drawer-content card-body" id="drawer-body"></div>
</aside>

<script>
const NOTES = {notes_json};
const STAGE_W = {stage_w};
const STAGE_H = {stage_h};
const viewport = document.getElementById('viewport');
const stage = document.getElementById('stage');
const zoomReadout = document.getElementById('zoom-readout');
const drawer = document.getElementById('drawer');

let scale = 1, panX = 0, panY = 0;
let isDragging = false, startX = 0, startY = 0;

function applyTransform(animate = false) {{
  stage.style.transition = animate ? 'transform 0.26s cubic-bezier(0.22, 1, 0.36, 1)' : 'none';
  stage.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{scale}})`;
  zoomReadout.textContent = `${{Math.round(scale * 100)}}%`;
}}

function fitRect(rx, ry, rw, rh, animate = true) {{
  const vw = window.innerWidth, vh = window.innerHeight;
  const topPad = 74, sidePad = 44;
  const availW = Math.max(200, vw - sidePad * 2);
  const availH = Math.max(200, vh - topPad - sidePad);
  scale = Math.min(1.35, Math.max(0.12, Math.min(availW / rw, availH / rh)));
  panX = (vw - rw * scale) / 2 - rx * scale;
  panY = topPad + (availH - rh * scale) / 2 - ry * scale;
  applyTransform(animate);
}}

function fitAll(animate = false) {{
  fitRect(0, 0, STAGE_W, STAGE_H, animate);
}}

viewport.addEventListener('pointerdown', (e) => {{
  if (e.target.closest('.canvas-card, a, button, input')) return;
  isDragging = true;
  startX = e.clientX - panX;
  startY = e.clientY - panY;
  viewport.classList.add('dragging');
  viewport.setPointerCapture(e.pointerId);
}});
viewport.addEventListener('pointermove', (e) => {{
  if (!isDragging) return;
  panX = e.clientX - startX;
  panY = e.clientY - startY;
  applyTransform(false);
}});
viewport.addEventListener('pointerup', () => {{
  isDragging = false;
  viewport.classList.remove('dragging');
}});

viewport.addEventListener('wheel', (e) => {{
  const cardBody = e.target.closest('.card-body');
  if (cardBody && !e.ctrlKey && !e.metaKey && cardBody.scrollHeight > cardBody.clientHeight + 4) {{
    return; // allow scrolling overflowing card content naturally
  }}
  e.preventDefault();
  const factor = Math.exp(-e.deltaY * (e.ctrlKey ? 0.008 : 0.0018));
  const nextScale = Math.min(2.6, Math.max(0.10, scale * factor));
  const mx = e.clientX, my = e.clientY;
  panX = mx - (mx - panX) * (nextScale / scale);
  panY = my - (my - panY) * (nextScale / scale);
  scale = nextScale;
  applyTransform(false);
}}, {{ passive: false }});

document.querySelectorAll('.pill[data-focus-x]').forEach(btn => {{
  btn.addEventListener('click', () => {{
    fitRect(+btn.dataset.focusX, +btn.dataset.focusY, +btn.dataset.focusW, +btn.dataset.focusH, true);
  }});
}});

document.querySelectorAll('.canvas-card').forEach(card => {{
  card.addEventListener('dblclick', (e) => {{
    if (e.target.closest('a, button')) return;
    fitRect(parseFloat(card.style.left), parseFloat(card.style.top), parseFloat(card.style.width), parseFloat(card.style.height), true);
  }});
}});

function openNoteDrawer(noteKey) {{
  let entry = NOTES[noteKey];
  if (!entry) {{
    const lower = noteKey.toLowerCase();
    const found = Object.keys(NOTES).find(k => k.toLowerCase() === lower || k.toLowerCase().endsWith('/' + lower));
    if (found) entry = NOTES[found];
  }}
  if (!entry) return;
  document.getElementById('drawer-title').textContent = entry.title;
  document.getElementById('drawer-path').textContent = entry.path;
  document.getElementById('drawer-body').innerHTML = entry.html;
  drawer.classList.add('open');
}}

document.addEventListener('click', (e) => {{
  const jump = e.target.closest('.note-jump');
  if (jump) {{
    e.preventDefault();
    openNoteDrawer(jump.dataset.note);
  }}
}});

document.getElementById('drawer-close').addEventListener('click', () => drawer.classList.remove('open'));
document.getElementById('btn-fit').addEventListener('click', () => fitAll(true));
document.getElementById('btn-100').addEventListener('click', () => {{
  const cx = window.innerWidth / 2, cy = window.innerHeight / 2;
  panX = cx - (cx - panX) * (1 / scale);
  panY = cy - (cy - panY) * (1 / scale);
  scale = 1;
  applyTransform(true);
}});
document.getElementById('btn-theme').addEventListener('click', () => {{
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
}});

const searchInput = document.getElementById('search');
searchInput.addEventListener('input', () => {{
  const q = searchInput.value.trim().toLowerCase();
  const cards = [...document.querySelectorAll('.canvas-card')];
  let firstHit = null;
  cards.forEach(c => {{
    c.classList.remove('search-hit', 'search-dim');
    if (!q) return;
    if ((c.dataset.search || '').includes(q) || c.textContent.toLowerCase().includes(q)) {{
      c.classList.add('search-hit');
      if (!firstHit) firstHit = c;
    }} else {{
      c.classList.add('search-dim');
    }}
  }});
  if (firstHit) {{
    fitRect(parseFloat(firstHit.style.left) - 80, parseFloat(firstHit.style.top) - 80, parseFloat(firstHit.style.width) + 160, parseFloat(firstHit.style.height) + 160, true);
  }}
}});

window.addEventListener('keydown', (e) => {{
  if (e.target.tagName === 'INPUT') {{
    if (e.key === 'Escape') {{ searchInput.value = ''; searchInput.dispatchEvent(new Event('input')); searchInput.blur(); }}
    return;
  }}
  if (e.key === 'Escape') drawer.classList.remove('open');
  if (e.key === 'f' || e.key === '0') fitAll(true);
  if (e.key === '1') document.getElementById('btn-100').click();
  if (e.key === '/') {{ e.preventDefault(); searchInput.focus(); }}
}});

window.addEventListener('resize', () => fitAll(false));
fitAll(false);
</script>
</body>
</html>
"""

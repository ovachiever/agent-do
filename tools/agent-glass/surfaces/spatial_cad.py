"""Portable CAD inspection and verified edits on the Glass journal spine.

Mesh coordinates retain their source units (STL/OBJ do not declare millimetres).
Metadata bounds are never passed off as tessellated or world-space geometry.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
from html import escape
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from glass_core import ArtifactSnapshotUnit, CitationPill, GlassError, TextPatchUnit
from surfaces import GlassSurfaceAdapter

MAX_BYTES = 32 * 1024 * 1024
MAX_TRIANGLES = 200000
PREVIEW_TRIANGLES = 1800
OPENSCAD_RUNNER = None  # Injectable subprocess.run-compatible compiler, never a model.
PRIMITIVES = {
    "cube",
    "cylinder",
    "sphere",
    "polyhedron",
    "polygon",
    "circle",
    "square",
    "import",
    "surface",
}
CSG = PRIMITIVES | {
    "linear_extrude",
    "rotate_extrude",
    "difference",
    "union",
    "intersection",
    "hull",
    "minkowski",
}


def parse_anchor(spec):
    if not spec:
        return {}
    for prefix, key in (
        ("param:", "parameter"),
        ("module:", "module"),
        ("part:", "part"),
    ):
        if spec.startswith(prefix) and spec[len(prefix) :].strip():
            return {key: spec[len(prefix) :].strip()}
    if re.fullmatch(r"axis:[xyz]", spec):
        return {"axis": spec[-1]}
    m = re.fullmatch(r"lines:([1-9]\d*)-([1-9]\d*)", spec)
    if m and int(m[1]) <= int(m[2]):
        return {"line_start": int(m[1]), "line_end": int(m[2])}
    raise GlassError(f"Invalid CAD anchor: {spec}")


def extract_citation(label, token):
    m = re.fullmatch(r"(Param|Module|Part|Bounds)\s+(.+)", token.strip().strip("[]"))
    if not m:
        return None
    kind, name = m.groups()
    if kind == "Bounds":
        if name.upper() not in {"X", "Y", "Z"}:
            return None
        locator = {"axis": name.lower()}
    else:
        locator = {
            {"Param": "parameter", "Module": "module", "Part": "part"}[kind]: name
        }
    return CitationPill(label, "cad_feature", locator)


def number(value):
    try:
        valid = (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
        )
    except OverflowError:
        valid = False
    if not valid:
        raise GlassError("CAD values must be finite numbers")
    return float(value)


def vec(values):
    if len(values) != 3:
        raise GlassError("Expected three coordinates")
    return tuple(number(x) for x in values)


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def dot(a, b):
    return math.fsum(x * y for x, y in zip(a, b))


def normal(a, b, c):
    n = cross(sub(b, a), sub(c, a))
    length = math.hypot(*n)
    return tuple(x / length for x in n) if length else (0.0, 0.0, 0.0)


def bounds(points):
    if not points:
        return None
    lo = [min(p[i] for p in points) for i in range(3)]
    hi = [max(p[i] for p in points) for i in range(3)]
    return {"min": lo, "max": hi, "span": [b - a for a, b in zip(lo, hi)]}


def text(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GlassError("Text CAD files must use UTF-8") from exc


def read(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise GlassError("CAD file exceeds 32 MiB inspection limit")
    return data


@dataclass
class Mesh:
    vertices: list
    faces: list
    format: str
    parts: dict
    source: bytes
    vertex_lines: list | None = None
    normal_lines: list | None = None
    normals: list | None = None
    metadata: dict | None = None


def parse_stl(data):
    vertices, faces = [], []
    # A binary header may begin with 'solid'; exact byte count is authoritative.
    count = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else -1
    binary = count >= 0 and len(data) == 84 + count * 50
    if binary:
        if count > MAX_TRIANGLES:
            raise GlassError("STL exceeds triangle limit")
        for i in range(count):
            row = struct.unpack_from("<12fH", data, 84 + i * 50)
            vec(row[:3])
            vertices.extend(vec(row[j : j + 3]) for j in (3, 6, 9))
            faces.append(tuple(range(i * 3, i * 3 + 3)))
    else:
        lines = [
            (n, line.strip())
            for n, line in enumerate(text(data).splitlines())
            if line.strip()
        ]
        i = 0

        def take(prefix, length=None):
            nonlocal i
            if i >= len(lines):
                raise GlassError("Truncated ASCII STL")
            words = lines[i][1].split()
            i += 1
            if words[: len(prefix)] != prefix or (
                length is not None and len(words) != length
            ):
                raise GlassError("Invalid ASCII STL facet structure")
            return words

        while i < len(lines):
            take(["solid"])
            while i < len(lines) and not lines[i][1].startswith("endsolid"):
                row = take(["facet", "normal"], 5)
                try:
                    vec([float(x) for x in row[2:]])
                    take(["outer", "loop"], 2)
                    start = len(vertices)
                    for _ in range(3):
                        vertices.append(
                            vec([float(x) for x in take(["vertex"], 4)[1:]])
                        )
                except ValueError as exc:
                    raise GlassError("Invalid STL number") from exc
                faces.append((start, start + 1, start + 2))
                take(["endloop"], 1)
                take(["endfacet"], 1)
                if len(faces) > MAX_TRIANGLES:
                    raise GlassError("STL exceeds triangle limit")
            take(["endsolid"])
    if not faces:
        raise GlassError("STL contains no facets")
    return Mesh(vertices, faces, "binary_stl" if binary else "ascii_stl", {}, data)


def triangulate(indices, vertices):
    """Ear-clip a simple planar polygon, preserving its original winding."""
    if len(indices) == 3:
        return [tuple(indices)]
    if len(indices) > 512 or len(set(indices)) != len(indices):
        raise GlassError("OBJ polygon is too large or repeats vertices")
    p = [vertices[i] for i in indices]
    n = tuple(
        math.fsum(
            (p[j][(k + 1) % 3] - p[(j + 1) % len(p)][(k + 1) % 3])
            * (p[j][(k + 2) % 3] + p[(j + 1) % len(p)][(k + 2) % 3])
            for j in range(len(p))
        )
        for k in range(3)
    )
    length = math.hypot(*n)
    if not length:
        raise GlassError("Degenerate OBJ polygon")
    span = max(bounds(p)["span"])
    if any(abs(dot(sub(q, p[0]), n)) / length > max(span, 1e-30) * 1e-8 for q in p):
        raise GlassError("Nonplanar OBJ polygon cannot be triangulated reliably")
    axis = max(range(3), key=lambda k: abs(n[k]))
    q = [tuple(v[k] for k in range(3) if k != axis) for v in p]
    area = math.fsum(
        q[j][0] * q[(j + 1) % len(q)][1] - q[(j + 1) % len(q)][0] * q[j][1]
        for j in range(len(q))
    )
    sign = 1 if area > 0 else -1

    def turn(a, b, c):
        return ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) * sign

    def on_segment(a, b, c):
        return all(min(a[k], b[k]) <= c[k] <= max(a[k], b[k]) for k in (0, 1))

    for i in range(len(q)):
        for j in range(i + 1, len(q)):
            if j == i + 1 or (i == 0 and j == len(q) - 1):
                continue
            a, b, c, d = q[i], q[(i + 1) % len(q)], q[j], q[(j + 1) % len(q)]
            u, v, w, z = turn(a, b, c), turn(a, b, d), turn(c, d, a), turn(c, d, b)
            if (u * v < 0 and w * z < 0) or any(
                value == 0 and on_segment(p, r, s)
                for value, p, r, s in (
                    (u, a, b, c),
                    (v, a, b, d),
                    (w, c, d, a),
                    (z, c, d, b),
                )
            ):
                raise GlassError("Self-intersecting OBJ polygon")

    todo, result = list(range(len(q))), []
    while len(todo) > 3:
        for j, b in enumerate(todo):
            a, c = todo[j - 1], todo[(j + 1) % len(todo)]
            if turn(q[a], q[b], q[c]) <= 0:
                continue
            if any(
                all(turn(q[u], q[v], q[t]) >= 0 for u, v in ((a, b), (b, c), (c, a)))
                for t in todo
                if t not in (a, b, c)
            ):
                continue
            result.append((indices[a], indices[b], indices[c]))
            todo.pop(j)
            break
        else:
            raise GlassError(
                "OBJ polygon is self-intersecting or cannot be triangulated"
            )
    result.append(tuple(indices[i] for i in todo))
    return result


def parse_obj(data):
    vertices, faces, normals, vlines, nlines = [], [], [], [], []
    parts, groups, obj = defaultdict(list), [], None
    materials, libraries, uv_count, material = set(), [], 0, None
    for line_no, line in enumerate(text(data).splitlines()):
        words = line.split("#", 1)[0].split()
        if not words:
            continue
        kind, args = words[0], words[1:]
        try:
            if kind == "v":
                if len(args) not in (3, 4, 6, 7):
                    raise GlassError("Unsupported OBJ vertex layout")
                xyz = vec([float(x) for x in args[:3]])
                w = number(float(args[3])) if len(args) == 4 else 1.0
                if w == 0:
                    raise GlassError("OBJ homogeneous vertex has zero weight")
                vertices.append(tuple(x / w for x in xyz))
                vlines.append((line_no, w))
            elif kind == "vn":
                normals.append(vec([float(x) for x in args]))
                nlines.append(line_no)
            elif kind == "vt":
                if not 1 <= len(args) <= 3:
                    raise GlassError("Invalid OBJ texture coordinate")
                for a in args:
                    number(float(a))
                uv_count += 1
            elif kind == "o":
                obj = " ".join(args) or None
            elif kind == "g":
                groups = args
            elif kind == "mtllib":
                libraries.extend(args)
            elif kind == "usemtl":
                material = " ".join(args)
                materials.add(material)
            elif kind == "f":
                if len(args) < 3:
                    raise GlassError("OBJ face needs at least three vertices")
                indices = []
                for a in args:
                    refs = a.split("/")
                    if len(refs) > 3 or not refs[0]:
                        raise GlassError("Invalid OBJ face reference")
                    resolved = []
                    for ref, size in zip(refs, (len(vertices), uv_count, len(normals))):
                        if not ref:
                            resolved.append(None)
                            continue
                        index = int(ref)
                        index = (
                            index - 1
                            if index > 0
                            else size + index if index < 0 else -1
                        )
                        if not 0 <= index < size:
                            raise GlassError("OBJ face reference is out of range")
                        resolved.append(index)
                    indices.append(resolved[0])
                triangles = triangulate(indices, vertices)
                for name in set(([obj] if obj else []) + groups):
                    parts[name].extend(range(len(faces), len(faces) + len(triangles)))
                faces.extend(triangles)
                if len(faces) > MAX_TRIANGLES:
                    raise GlassError("OBJ exceeds triangle limit")
        except GlassError:
            raise
        except (ValueError, OverflowError) as exc:
            raise GlassError(f"Invalid OBJ value at line {line_no+1}") from exc
    if not vertices or not faces:
        raise GlassError("OBJ contains no mesh faces")
    return Mesh(
        vertices,
        faces,
        "obj",
        dict(parts),
        data,
        vlines,
        nlines,
        normals,
        {
            "texture_coordinates": uv_count,
            "normals": len(normals),
            "materials": sorted(materials),
            "material_libraries": libraries,
        },
    )


def mesh_info(mesh):
    # Weld exact coordinates only. Rounded near-neighbours must not hide holes.
    vertex_ids, welded = {}, []
    for v in mesh.vertices:
        vertex_ids.setdefault(v, len(vertex_ids))
        welded.append(vertex_ids[v])
    directed, edges, links = Counter(), Counter(), defaultdict(list)
    areas, volumes, moments = [], [], [[], [], []]
    degenerate = 0
    origin = mesh.vertices[0]
    for face in mesh.faces:
        a, b, c = (mesh.vertices[i] for i in face)
        area = math.hypot(*cross(sub(b, a), sub(c, a))) / 2
        degenerate += area == 0
        areas.append(area)
        local = [sub(p, origin) for p in (a, b, c)]
        volume = dot(local[0], cross(local[1], local[2])) / 6
        volumes.append(volume)
        for k in range(3):
            moments[k].append(volume * sum(p[k] for p in local) / 4)
        ids = [welded[i] for i in face]
        for j, u in enumerate(ids):
            v, w = ids[(j + 1) % 3], ids[(j + 2) % 3]
            directed[(u, v)] += 1
            edges[tuple(sorted((u, v)))] += 1
            links[u].append((v, w))
    used = set(links)
    boundary = sum(n == 1 for n in edges.values())
    nonmanifold = sum(n > 2 for n in edges.values())
    winding = sum(
        n == 2 and (directed[(u, v)] != 1 or directed[(v, u)] != 1)
        for (u, v), n in edges.items()
    )
    bad_vertices = 0
    for pairs in links.values():
        graph = defaultdict(list)
        for a, b in pairs:
            graph[a].append(b)
            graph[b].append(a)
        reached, pending = set(), [next(iter(graph))]
        while pending:
            v = pending.pop()
            if v not in reached:
                reached.add(v)
                pending.extend(graph[v])
        # Multiple closed fans touching at one vertex are not a 2-manifold.
        if len(reached) != len(graph) or any(len(v) > 2 for v in graph.values()):
            bad_vertices += 1
    watertight = not (boundary or nonmanifold or winding or degenerate or bad_vertices)
    signed = math.fsum(volumes)
    center = (
        [origin[k] + math.fsum(moments[k]) / signed for k in range(3)]
        if watertight and signed
        else None
    )
    result = {
        "format": mesh.format,
        "vertex_count": len(vertex_ids),
        "source_vertex_count": len(mesh.vertices),
        "triangle_count": len(mesh.faces),
        "bounds": bounds(mesh.vertices),
        "surface_area": math.fsum(areas),
        "signed_volume": signed,
        "volume": abs(signed) if watertight else None,
        "center_of_mass": center,
        "watertight": watertight,
        "boundary_edges": boundary,
        "nonmanifold_edges": nonmanifold,
        "winding_errors": winding,
        "nonmanifold_vertices": bad_vertices,
        "degenerate_triangles": degenerate,
        "euler_characteristic": len(used) - len(edges) + len(mesh.faces),
        "edge_count": len(edges),
        "units": "source units (STL/OBJ do not declare a length unit)",
        "volume_caveat": "Signed shell integral; self-intersections and shell nesting are not certified.",
        "parts": [
            {
                "name": name,
                "triangle_count": len(fs),
                "surface_area": math.fsum(areas[f] for f in fs),
                "bounds": bounds([mesh.vertices[v] for f in fs for v in mesh.faces[f]]),
            }
            for name, fs in mesh.parts.items()
        ],
        **(mesh.metadata or {}),
    }
    if not all(
        math.isfinite(x)
        for x in [
            result["surface_area"],
            signed,
            *(center or []),
            *result["bounds"]["span"],
        ]
    ):
        raise GlassError("Geometry exceeds finite measurement range")
    return result


@dataclass
class Token:
    value: str
    start: int
    end: int
    line: int


def scad_tokens(source):
    """Lex comments and strings before finding declarations or delimiters."""
    result, i, line = [], 0, 1
    while i < len(source):
        start, at = i, line
        c = source[i]
        if c.isspace():
            line += c == "\n"
            i += 1
            continue
        if source.startswith("//", i):
            end = source.find("\n", i)
            i = len(source) if end < 0 else end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            if end < 0:
                raise GlassError("Unterminated SCAD comment")
            i = end + 2
            line += source[start:i].count("\n")
            continue
        if c == '"':
            i += 1
            while i < len(source) and source[i] != '"':
                if source[i] == "\\":
                    i += 1
                i += 1
            if i >= len(source):
                raise GlassError("Unterminated SCAD string")
            i += 1
            line += source[start:i].count("\n")
        elif c.isalpha() or c in "_$":
            i += 1
            while i < len(source) and (source[i].isalnum() or source[i] in "_$"):
                i += 1
        elif (
            c.isdigit() or c == "." and i + 1 < len(source) and source[i + 1].isdigit()
        ):
            m = re.match(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", source[i:])
            i += len(m[0])
        else:
            i += 1
        result.append(Token(source[start:i], start, i, at))
    return result


def inspect_scad(data):
    source = text(data)
    ts = scad_tokens(source)
    stack, pairs, depth = [], {}, []
    for i, t in enumerate(ts):
        depth.append(len(stack))
        if t.value in ("{", "(", "["):
            stack.append(i)
        elif t.value in ("}", ")", "]"):
            if (
                not stack
                or ts[stack[-1]].value != {"}": "{", ")": "(", "]": "["}[t.value]
            ):
                raise GlassError("Unbalanced SCAD delimiters")
            j = stack.pop()
            pairs[j] = i
    if stack:
        raise GlassError("Unbalanced SCAD delimiters")
    parameters, modules, functions, dependencies, operations, calls = (
        [],
        [],
        [],
        [],
        [],
        [],
    )
    i = 0
    while i < len(ts):
        t = ts[i]
        val = t.value
        if val in ("include", "use"):
            j = i + 1
            if j >= len(ts) or ts[j].value != "<":
                raise GlassError("Invalid SCAD include/use")
            while j < len(ts) and ts[j].value != ">":
                j += 1
            if j == len(ts):
                raise GlassError("Unterminated SCAD include/use")
            dependencies.append(
                {
                    "kind": val,
                    "path": source[ts[i + 1].end : ts[j].start],
                    "line": t.line,
                }
            )
            i = j + 1
            continue
        if depth[i] == 0 and val in ("module", "function"):
            if (
                i + 2 >= len(ts)
                or ts[i + 2].value != "("
                or not re.fullmatch(r"[\w$]+", ts[i + 1].value)
            ):
                raise GlassError("Invalid SCAD declaration")
            close = pairs[i + 2]
            end = close + 1
            if val == "module":
                if end >= len(ts) or ts[end].value != "{":
                    raise GlassError("SCAD module requires a block")
                end = pairs[end]
            else:
                if end >= len(ts) or ts[end].value != "=":
                    raise GlassError("SCAD function requires an expression")
                while end < len(ts) and not (ts[end].value == ";" and depth[end] == 0):
                    end += 1
                if end == len(ts):
                    raise GlassError("Unterminated SCAD function")
            (modules if val == "module" else functions).append(
                {
                    "name": ts[i + 1].value,
                    "args": source[ts[i + 2].end : ts[close].start],
                    "line_start": t.line,
                    "line_end": ts[end].line,
                }
            )
        if (
            depth[i] == 0
            and re.fullmatch(r"[a-zA-Z_$][\w$]*", val)
            and i + 1 < len(ts)
            and ts[i + 1].value == "="
        ):
            j = i + 2
            while j < len(ts) and not (ts[j].value == ";" and depth[j] == 0):
                j += 1
            if j == len(ts) or j == i + 2:
                raise GlassError("Empty or unterminated SCAD parameter")
            stop = source.find("\n", ts[j].end)
            comment = source[ts[j].end : stop if stop >= 0 else len(source)].strip()
            parameters.append(
                {
                    "name": val,
                    "expression": source[ts[i + 2].start : ts[j].start],
                    "value_start": ts[i + 2].start,
                    "value_end": ts[j].start,
                    "customizer": (
                        comment[2:].strip() if comment.startswith("//") else ""
                    ),
                    "line_start": t.line,
                    "line_end": ts[j].line,
                }
            )
            i = j + 1
            continue
        if (
            i + 1 < len(ts)
            and ts[i + 1].value == "("
            and (i == 0 or ts[i - 1].value not in ("module", "function"))
        ):
            calls.append({"name": val, "line": t.line, "top_level": depth[i] == 0})
            if val in CSG:
                operations.append({"name": val, "line": t.line})
        i += 1
    if len({p["name"] for p in parameters}) != len(parameters):
        raise GlassError("Ambiguous duplicate top-level SCAD parameters")
    # Static syntax evidence only: an external compiler certifies actual CSG.
    geometry = bool(
        operations or any(c["name"] in {m["name"] for m in modules} for c in calls)
    )
    if not geometry:
        raise GlassError("SCAD contains no geometry expressions")
    return {
        "format": "scad",
        "parameters": parameters,
        "modules": modules,
        "functions": functions,
        "dependencies": dependencies,
        "csg_operations": operations,
        "calls": calls,
        "line_count": len(source.splitlines()),
        "verification": "Static delimiters and geometry expressions; not a CSG evaluation",
    }


def inspect_gltf(data, binary=False):
    if binary:
        if len(data) < 20:
            raise GlassError("Truncated GLB header")
        magic, version, length = struct.unpack_from("<III", data)
        if magic != 0x46546C67 or version != 2 or length != len(data):
            raise GlassError("Invalid GLB header/version/length")
        offset, chunks = 12, []
        while offset < len(data):
            if offset + 8 > len(data):
                raise GlassError("Truncated GLB chunk")
            size, kind = struct.unpack_from("<II", data, offset)
            offset += 8
            if size % 4 or offset + size > len(data):
                raise GlassError("Invalid GLB chunk size")
            chunks.append((kind, data[offset : offset + size]))
            offset += size
        if (
            not chunks
            or chunks[0][0] != 0x4E4F534A
            or sum(k == 0x4E4F534A for k, v in chunks) != 1
        ):
            raise GlassError("GLB needs exactly one first JSON chunk")
        data = chunks[0][1]
    try:
        document = json.loads(
            text(data), parse_constant=lambda v: (_ for _ in ()).throw(ValueError(v))
        )
        if (
            not isinstance(document, dict)
            or document.get("asset", {}).get("version") != "2.0"
        ):
            raise GlassError("Only glTF 2.0 metadata is supported")
        arrays = {
            key: document.get(key, [])
            for key in ("scenes", "nodes", "meshes", "materials", "accessors")
        }
        if any(
            not isinstance(v, list) or any(not isinstance(x, dict) for x in v)
            for v in arrays.values()
        ):
            raise GlassError("Invalid glTF metadata arrays")
        accessors = arrays["accessors"]

        def accessor(index):
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or not 0 <= index < len(accessors)
            ):
                raise GlassError("Invalid glTF accessor reference")
            a = accessors[index]
            if type(a.get("count")) is not int or a["count"] < 0:
                raise GlassError("Invalid glTF accessor count")
            return a

        mesh_rows, all_corners, total = [], [], 0
        for i, mesh in enumerate(arrays["meshes"]):
            corners, count, unknown = [], 0, False
            for primitive in mesh.get("primitives", []):
                position_index = primitive.get("attributes", {}).get("POSITION")
                a = accessor(position_index) if position_index is not None else None
                if a and a.get("type") != "VEC3":
                    raise GlassError("glTF POSITION accessor must be VEC3")
                if a and "min" in a and "max" in a:
                    lo, hi = vec(a["min"]), vec(a["max"])
                    if any(x > y for x, y in zip(lo, hi)):
                        raise GlassError("Reversed glTF accessor bounds")
                    corners.extend((lo, hi))
                else:
                    unknown = True
                source = accessor(primitive["indices"]) if "indices" in primitive else a
                mode = primitive.get("mode", 4)
                n = source["count"] if source else 0
                if mode == 4:
                    if n % 3:
                        raise GlassError(
                            "glTF TRIANGLES count is not divisible by three"
                        )
                    count += n // 3
                elif mode in (5, 6):
                    count += max(0, n - 2)
            mesh_rows.append(
                {
                    "name": mesh.get("name", f"Mesh {i}"),
                    "index": i,
                    "triangle_count": count,
                    "bounds": bounds(corners),
                    "bounds_complete": not unknown,
                }
            )
            total += count
            all_corners.extend(corners)
        parts = [dict(m) for m in mesh_rows]
        for i, node in enumerate(arrays["nodes"]):
            if "mesh" in node and (
                type(node["mesh"]) is not int or not 0 <= node["mesh"] < len(mesh_rows)
            ):
                raise GlassError("Invalid glTF node mesh reference")
            parts.append(
                {
                    "name": node.get("name", f"Node {i}"),
                    "node_index": i,
                    "mesh": node.get("mesh"),
                    "children": node.get("children", []),
                    "translation": node.get("translation"),
                    "rotation": node.get("rotation"),
                    "scale": node.get("scale"),
                    "matrix": node.get("matrix"),
                }
            )
        return {
            "format": "glb" if binary else "gltf",
            **arrays,
            "parts": parts,
            "mesh_summaries": mesh_rows,
            "triangle_count": total,
            "bounds": bounds(all_corners),
            "bounds_space": "Accessor-local bounds; node transforms, skinning and instancing are not applied",
            "units": "metres (glTF)",
            "verification": "Metadata only; buffers and geometry are not decoded",
        }
    except (ValueError, TypeError, KeyError, AttributeError, struct.error) as exc:
        raise GlassError(f"Invalid glTF metadata: {exc}") from exc


def step_statements(source):
    """Split STEP statements without treating quoted semicolons as boundaries."""
    result, current, i, quoted = [], [], 0, False
    while i < len(source):
        c = source[i]
        if not quoted and source.startswith("/*", i):
            end = source.find("*/", i + 2)
            if end < 0:
                raise GlassError("Unterminated STEP comment")
            current.append(" ")
            i = end + 2
            continue
        if c == "'":
            if quoted and i + 1 < len(source) and source[i + 1] == "'":
                current.append("''")
                i += 2
                continue
            quoted = not quoted
        if c == ";" and not quoted:
            result.append("".join(current).strip())
            current = []
        else:
            current.append(c)
        i += 1
    if quoted or "".join(current).strip():
        raise GlassError("Unterminated STEP statement")
    return result


def inspect_step(data):
    statements = step_statements(text(data))
    if (
        not statements
        or statements[0] != "ISO-10303-21"
        or statements[-1] != "END-ISO-10303-21"
    ):
        raise GlassError("STEP must preserve ISO-10303-21 structure")
    if (
        statements.count("HEADER") != 1
        or statements.count("DATA") != 1
        or statements.count("ENDSEC") != 2
    ):
        raise GlassError("STEP requires one HEADER and one DATA section")
    header, body = statements.index("HEADER"), statements.index("DATA")
    ends = [i for i, s in enumerate(statements) if s == "ENDSEC"]
    if (
        header != 1
        or not header < ends[0] < body < ends[1] == len(statements) - 2
        or body != ends[0] + 1
    ):
        raise GlassError("Invalid STEP section ordering")

    def strings(s):
        return [x.replace("''", "'") for x in re.findall(r"'((?:[^']|'')*)'", s)]

    headers = {}
    for s in statements[header + 1 : ends[0]]:
        m = re.fullmatch(
            r"(FILE_DESCRIPTION|FILE_NAME|FILE_SCHEMA)\s*\((.*)\)", s, re.S
        )
        if not m or m[1] in headers:
            raise GlassError("Invalid or duplicate STEP header record")
        headers[m[1]] = strings(m[2])
    if set(headers) != {"FILE_DESCRIPTION", "FILE_NAME", "FILE_SCHEMA"}:
        raise GlassError("Incomplete STEP header")
    ids, counts, products, points, units = set(), Counter(), [], [], set()
    for s in statements[body + 1 : ends[1]]:
        m = re.fullmatch(r"#([1-9]\d*)\s*=\s*(.*)", s, re.S)
        if not m or int(m[1]) in ids:
            raise GlassError("Invalid or duplicate STEP entity ID")
        ids.add(int(m[1]))
        value = m[2]
        # Mask strings before structural scanning, retaining all offsets.
        masked = re.sub(r"'(?:[^']|'')*'", lambda m: " " * len(m[0]), value)
        depth = 0
        for c in masked:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            if depth < 0:
                raise GlassError("Unbalanced STEP entity")
        if depth or "(" not in masked or not masked.rstrip().endswith(")"):
            raise GlassError("Unbalanced STEP entity")
        types = re.findall(r"\b([A-Z][A-Z0-9_]*)\s*\(", masked)
        if not types:
            raise GlassError("STEP entity has no type")
        counts.update(types)
        if types[0] == "PRODUCT":
            names = strings(value)
            products.append(
                {
                    "id": int(m[1]),
                    "name": (
                        names[1]
                        if len(names) > 1
                        else names[0] if names else f"#{m[1]}"
                    ),
                }
            )
        if types[0] == "CARTESIAN_POINT":
            coords = re.search(r",\s*\(([^()]*)\)\s*\)$", masked)
            if not coords:
                raise GlassError("Invalid STEP Cartesian point")
            try:
                values = [
                    float(v.strip().replace("D", "E")) for v in coords[1].split(",")
                ]
                if len(values) == 2:
                    values.append(0.0)
                points.append(vec(values))
            except ValueError as exc:
                raise GlassError("Invalid STEP coordinate") from exc
        if re.search(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)", masked):
            units.add("MILLIMETRE")
        elif re.search(r"SI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.\s*\)", masked):
            units.add("METRE")
        if "CONVERSION_BASED_UNIT" in types and any(
            x.upper() == "INCH" for x in strings(value)
        ):
            units.add("INCH")
        if ".RADIAN." in masked:
            units.add("RADIAN")
        if "CONVERSION_BASED_UNIT" in types and any(
            x.upper() in {"DEGREE", "DEGREES"} for x in strings(value)
        ):
            units.add("DEGREE")
    if not ids:
        raise GlassError("STEP contains no DATA entities")
    return {
        "format": "step",
        "header": headers,
        "entity_count": len(ids),
        "entity_counts": dict(counts),
        "parts": products,
        "units": sorted(units),
        "bounds": bounds(points),
        "bounds_space": "Cartesian point coordinate bounds, not evaluated B-rep bounds",
        "verification": "STEP envelope and entity structure only; B-rep validity is not certified",
    }


def analyze(data, suffix):
    if len(data) > MAX_BYTES:
        raise GlassError("CAD file exceeds 32 MiB limit")
    try:
        if suffix in (".stl", ".obj"):
            mesh = parse_stl(data) if suffix == ".stl" else parse_obj(data)
            return mesh_info(mesh), mesh
        if suffix == ".scad":
            return inspect_scad(data), None
        if suffix in (".glb", ".gltf"):
            return inspect_gltf(data, suffix == ".glb"), None
        if suffix in (".step", ".stp"):
            return inspect_step(data), None
    except GlassError:
        raise
    except (ValueError, OverflowError, TypeError, RecursionError) as exc:
        raise GlassError(
            "Invalid CAD values or geometry exceeds numeric range"
        ) from exc
    raise GlassError("Unsupported CAD format")


def literal(value, depth=0):
    if depth > 16:
        raise GlassError("SCAD literal nesting exceeds limit")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(literal(v, depth + 1) for v in value) + "]"
    return format(number(value), ".17g")


def unique_patch(source, op):
    search, replacement = op.get("search"), op.get("replacement")
    if (
        not isinstance(search, str)
        or not search
        or source.count(search) != 1
        or not isinstance(replacement, str)
    ):
        raise GlassError(
            "Patch search must match exactly once and replacement must be text"
        )
    return source.replace(search, replacement, 1)


def transform_mesh(mesh, op):
    kind = op.get("op")
    size = bounds(mesh.vertices)
    scale, shift = [1.0, 1.0, 1.0], [0.0, 0.0, 0.0]
    axis, angle = 0, 0.0
    if kind == "scale_mesh":
        if "target_size" in op:
            if any(k in op for k in ("sx", "sy", "sz")):
                raise GlassError("Choose target_size or scale factors")
            target = op["target_size"]
            if (
                not isinstance(target, dict)
                or set(target) != {"axis", "mm"}
                or target["axis"] not in ("x", "y", "z")
            ):
                raise GlassError("target_size requires axis and positive mm")
            span = size["span"]["xyz".index(target["axis"])]
            mm = number(target["mm"])
            if span <= 0 or mm <= 0:
                raise GlassError("Target dimension and current span must be positive")
            scale = [mm / span] * 3
        else:
            if not any(k in op for k in ("sx", "sy", "sz")):
                raise GlassError("scale_mesh requires scale factors")
            scale = [number(op.get(k, 1)) for k in ("sx", "sy", "sz")]
        if any(s <= 0 or not math.isfinite(s) for s in scale):
            raise GlassError("Scale factors must be positive and finite")
    elif kind == "translate_mesh":
        for flag in ("center_xy", "drop_to_z0"):
            if flag in op and not isinstance(op[flag], bool):
                raise GlassError(f"{flag} must be boolean")
        if (
            op.get("center_xy")
            and any(k in op for k in ("dx", "dy"))
            or op.get("drop_to_z0")
            and "dz" in op
        ):
            raise GlassError(
                "Choose explicit offsets or automatic placement for each axis"
            )
        shift = [number(op.get(k, 0)) for k in ("dx", "dy", "dz")]
        if op.get("center_xy"):
            shift[:2] = [-(size["min"][i] + size["max"][i]) / 2 for i in (0, 1)]
        if op.get("drop_to_z0"):
            shift[2] = -size["min"][2]
    elif kind == "rotate_mesh":
        if op.get("axis") not in ("x", "y", "z"):
            raise GlassError("Rotation requires axis x, y or z")
        axis = "xyz".index(op["axis"])
        angle = math.radians(number(op.get("degrees")) % 360)
    else:
        raise GlassError("Unsupported mesh operation")
    cosine, sine = math.cos(angle), math.sin(angle)
    # Exact quadrants avoid numerical slivers when seating orthogonal prints.
    if kind == "rotate_mesh" and number(op["degrees"]) % 90 == 0:
        cosine, sine = round(cosine), round(sine)

    def transformed(p, is_normal=False):
        q = [
            p[i] / scale[i] if is_normal else p[i] * scale[i] + shift[i]
            for i in range(3)
        ]
        if kind == "rotate_mesh":
            a, b = (axis + 1) % 3, (axis + 2) % 3
            q[a], q[b] = cosine * q[a] - sine * q[b], sine * q[a] + cosine * q[b]
        if is_normal:
            n = math.hypot(*q)
            q = [v / n for v in q] if n else q
        return vec(q)

    vertices = [transformed(p) for p in mesh.vertices]
    if mesh.format == "binary_stl":
        result = bytearray(mesh.source)
        try:
            for i, face in enumerate(mesh.faces):
                a, b, c = (vertices[j] for j in face)
                struct.pack_into(
                    "<12f", result, 84 + i * 50, *normal(a, b, c), *a, *b, *c
                )
        except (OverflowError, struct.error) as exc:
            raise GlassError("Transformed vertices exceed STL float32 range") from exc
        return bytes(result)
    if mesh.format == "ascii_stl":
        lines = text(mesh.source).splitlines(keepends=True)
        face_index, vertex_index = 0, 0
        for i, line in enumerate(lines):
            words = line.strip().split()
            if words[:2] == ["facet", "normal"]:
                a, b, c = (vertices[j] for j in mesh.faces[face_index])
                face_index += 1
                values = normal(a, b, c)
                prefix = "facet normal "
            elif words[:1] == ["vertex"]:
                values = vertices[vertex_index]
                vertex_index += 1
                prefix = "vertex "
            else:
                continue
            indent = line[: len(line) - len(line.lstrip())]
            ending = (
                "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            )
            lines[i] = (
                indent + prefix + " ".join(format(x, ".17g") for x in values) + ending
            )
        return "".join(lines).encode()
    lines = text(mesh.source).splitlines(keepends=True)

    def replace_xyz(line_no, xyz):
        line = lines[line_no]
        spans = list(re.finditer(r"\S+", line.split("#", 1)[0]))
        for i in (2, 1, 0):
            m = spans[i + 1]
            line = line[: m.start()] + format(xyz[i], ".17g") + line[m.end() :]
        lines[line_no] = line

    for p, (line_no, w) in zip(vertices, mesh.vertex_lines):
        replace_xyz(line_no, [v * w for v in p])
    for n, line_no in zip(mesh.normals, mesh.normal_lines):
        replace_xyz(line_no, transformed(n, True))
    return "".join(lines).encode()


def compile_scad(source, path):
    compiler = shutil.which("openscad")
    if os.environ.get("AGENT_DO_GLASS_OPENSCAD_CHECK") == "0":
        return None, "disabled by AGENT_DO_GLASS_OPENSCAD_CHECK=0; static checks only"
    if not compiler and OPENSCAD_RUNNER is None:
        return None, "unavailable; static checks only"
    # Same filesystem and include search root; only candidate paths reach compiler.
    with tempfile.TemporaryDirectory(
        prefix=".glass-scad-", dir=path.parent
    ) as directory:
        candidate, output = (
            Path(directory) / path.name,
            Path(directory) / "verified.stl",
        )
        candidate.write_bytes(source)
        env = dict(os.environ)
        env["OPENSCADPATH"] = (
            str(path.parent) + os.pathsep + env.get("OPENSCADPATH", "")
        )
        try:
            proc = (OPENSCAD_RUNNER or subprocess.run)(
                [compiler or "openscad", "-o", str(output), str(candidate)],
                cwd=str(path.parent),
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GlassError(f"OpenSCAD compilation failed: {exc}") from exc
        if proc.returncode != 0 or not output.is_file():
            raise GlassError(
                "OpenSCAD compilation failed: "
                + str(proc.stderr or "No STL produced")[:1500]
            )
        result = read(output)
        info = mesh_info(parse_stl(result))
        if info["degenerate_triangles"]:
            raise GlassError("OpenSCAD output contains degenerate triangles")
        return (
            result,
            "compiled candidate to STL and verified finite nondegenerate geometry",
        )


def artifact_unit(session, path, before, after):
    a, b = session.journal.store_blob(before), session.journal.store_blob(after)
    return ArtifactSnapshotUnit(
        str(path),
        a,
        b,
        str(session.journal.blob_dir / a),
        str(session.journal.blob_dir / b),
    )


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    before = read(session.path)
    suffix = session.path.suffix.lower()
    if suffix in (".glb", ".gltf"):
        raise GlassError(
            "glTF/GLB edits require transformation from source; metadata inspection is read-only"
        )
    after, evidence = before, {}
    paired_path = session.path.with_suffix(".stl")
    paired_before = (
        read(paired_path) if suffix == ".scad" and paired_path.is_file() else None
    )
    for op in plan["edits"]:
        if not isinstance(op, dict):
            raise GlassError("CAD edit must be an object")
        kind = op.get("op")
        fields = {
            "set_parameter": {"name", "value"},
            "patch_scad": {"search", "replacement"},
            "patch_step": {"search", "replacement"},
            "scale_mesh": {"sx", "sy", "sz", "target_size"},
            "translate_mesh": {"dx", "dy", "dz", "center_xy", "drop_to_z0"},
            "rotate_mesh": {"axis", "degrees"},
        }
        if (
            not isinstance(kind, str)
            or kind not in fields
            or set(op) - fields[kind] - {"op"}
        ):
            raise GlassError("Unknown CAD operation or unexpected operation fields")
        info, mesh = analyze(after, suffix)
        if suffix == ".scad":
            source = text(after)
            if kind == "set_parameter":
                matches = [p for p in info["parameters"] if p["name"] == op.get("name")]
                if len(matches) != 1 or "value" not in op:
                    raise GlassError(
                        "set_parameter requires an existing top-level name and literal value"
                    )
                p = matches[0]
                source = (
                    source[: p["value_start"]]
                    + literal(op["value"])
                    + source[p["value_end"] :]
                )
            elif kind == "patch_scad":
                source = unique_patch(source, op)
            else:
                raise GlassError("SCAD accepts set_parameter or patch_scad")
            after = source.encode()
            inspect_scad(after)
        elif mesh:
            candidate = transform_mesh(mesh, op)
            checked, _ = analyze(candidate, suffix)
            if checked["degenerate_triangles"] > info["degenerate_triangles"] or (
                info["watertight"] and not checked["watertight"]
            ):
                raise GlassError(
                    "Transform introduced degenerate triangles or lost watertightness"
                )
            if checked["triangle_count"] != info["triangle_count"]:
                raise GlassError("Transform changed triangle count")
            # Serialization (especially float32 STL) is part of verification.
            if kind == "scale_mesh" and "target_size" in op:
                target = op["target_size"]
                actual = checked["bounds"]["span"]["xyz".index(target["axis"])]
                if not math.isclose(actual, target["mm"], rel_tol=2e-6, abs_tol=1e-7):
                    raise GlassError("Serialized mesh did not meet target dimension")
            if (
                kind == "translate_mesh"
                and op.get("drop_to_z0")
                and checked["bounds"]["min"][2] != 0
            ):
                raise GlassError("Serialized mesh did not seat at Z=0")
            after = candidate
            evidence = checked
        elif suffix in (".step", ".stp") and kind == "patch_step":
            after = unique_patch(text(after), op).encode()
            evidence = inspect_step(after)
        else:
            raise GlassError("Unsupported CAD edit for this format")
    if before == after:
        raise GlassError("Edit did not change the CAD source")
    units = []
    if suffix == ".scad":
        rendered, status = compile_scad(after, session.path)
        evidence = {"static": inspect_scad(after), "openscad": status}
        if (
            rendered is not None
            and paired_before is not None
            and paired_before != rendered
        ):
            units.append(artifact_unit(session, paired_path, paired_before, rendered))
        if paired_before is not None and rendered is None:
            # Never silently leave an existing derived mesh out of sync.
            raise GlassError(
                "Paired STL requires OpenSCAD compilation to keep source and mesh synchronized"
            )
    if suffix == ".stl" and parse_stl(before).format == "binary_stl":
        units.insert(0, artifact_unit(session, session.path, before, after))
    else:
        units.insert(0, TextPatchUnit(str(session.path), text(before), text(after)))
    return {"units": units, "verifications": evidence}


MECHANICS = {
    "bounds": "span = max - min on each source coordinate axis. STL/OBJ dimensions are unitless; target_size.mm explicitly assumes millimetres.",
    "area": "A = sum(|(b-a) cross (c-a)| / 2).",
    "volume": "Signed tetrahedra: V = sum(dot(a-o, (b-o) cross (c-o)) / 6). Centroid = o + sum(Vt*(a+b+c-3o)/4)/V.",
    "topology": "Exact-coordinate welding. Every undirected edge has two opposite half-edges; each vertex has one connected fan; no zero-area faces. Euler = V-E+F. Self-intersections are not tested.",
    "clearance": "For measured parallel surfaces, clearance = inside dimension - mating outside dimension. No wall thickness or print clearance is inferred from a bounding box.",
    "csg": "union(A,B) joins solids; difference(A,B) subtracts B; intersection(A,B) retains overlap. Minkowski sums offset shapes. Static SCAD parsing does not evaluate these solids.",
}


def build_context(
    session, anchor, question="", *, images=False, editing=False, lossless=False
):
    data = read(session.path)
    info, _ = analyze(data, session.path.suffix.lower())
    context = {
        **info,
        "artifact_sha256": hashlib.sha256(data).hexdigest(),
        "selection": anchor.locator,
        "mechanics": MECHANICS,
    }
    for key, collection in (
        ("parameter", "parameters"),
        ("module", "modules"),
        ("part", "parts"),
    ):
        if key in anchor.locator:
            rows = [
                x for x in info.get(collection, []) if x["name"] == anchor.locator[key]
            ]
            if len(rows) != 1:
                raise GlassError(f"CAD {key} selection is missing or ambiguous")
            context["selected"] = rows[0]
    if session.path.suffix.lower() in (".scad", ".obj", ".step", ".stp", ".gltf"):
        source = text(data)
        if "line_start" in anchor.locator:
            a, b = anchor.locator["line_start"], anchor.locator["line_end"]
            lines = source.splitlines()
            if (
                type(a) is not int
                or type(b) is not int
                or not 1 <= a <= b <= len(lines)
            ):
                raise GlassError("CAD line selection is out of range")
            source = "\n".join(lines[a - 1 : b])
        context["source"] = source[:48000]
        context["source_truncated"] = len(source) > 48000
    # Geometry arrays stay in the viewer, never balloon model prompts.
    for key in (
        "parameters",
        "modules",
        "functions",
        "parts",
        "nodes",
        "scenes",
        "accessors",
        "meshes",
        "materials",
        "calls",
        "csg_operations",
    ):
        if len(context.get(key, [])) > 200:
            context[key + "_total"] = len(context[key])
            context[key] = context[key][:200]
    return context, []


def preview(mesh):
    # Deterministic stride budget includes the whole model instead of only its head.
    stride = max(1, math.ceil(len(mesh.faces) / PREVIEW_TRIANGLES))
    faces, vertices, index = [], [], {}
    for face in mesh.faces[::stride]:
        mapped = []
        for v in face:
            p = mesh.vertices[v]
            if p not in index:
                index[p] = len(vertices)
                vertices.append(p)
            mapped.append(index[p])
        faces.append(mapped)
    return {
        "vertices": vertices,
        "faces": faces,
        "bounds": bounds(mesh.vertices),
        "shown_triangles": len(faces),
        "total_triangles": len(mesh.faces),
    }


def project_svg(payload, view):
    def projection(p):
        x, y, z = p
        if view == "Front":
            return x, -z, y
        if view == "Top":
            return x, -y, z
        if view == "Right":
            return y, -z, -x
        return (x - y) * math.sqrt(3) / 2, (x + y) / 2 - z, (x + y + z) / math.sqrt(3)

    points = [projection(p) for p in payload["vertices"]]
    lo = [min(p[i] for p in points) for i in range(2)]
    hi = [max(p[i] for p in points) for i in range(2)]
    scale = 200 / max(hi[0] - lo[0], hi[1] - lo[1], 1e-30)

    def xy(p):
        return (
            130 + (p[0] - (lo[0] + hi[0]) / 2) * scale,
            125 + (p[1] - (lo[1] + hi[1]) / 2) * scale,
        )

    polygons = []
    for face in sorted(payload["faces"], key=lambda f: sum(points[i][2] for i in f)):
        n = normal(*(payload["vertices"][i] for i in face))
        shade = round(58 + 20 * abs(dot(n, (0.4, 0.5, 0.76))))
        coords = " ".join(f"{x:.3f},{y:.3f}" for i in face for x, y in [xy(points[i])])
        polygons.append(
            f'<polygon points="{coords}" fill="hsl(208 26% {shade}%)" stroke="#344b60" stroke-width="0.45"/>'
        )
    axes = {
        "Front": ("X", "Z"),
        "Top": ("X", "Y"),
        "Right": ("Y", "Z"),
        "Isometric": ("X / Y", "Z"),
    }[view]
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 260" role="img" aria-label="{view} mesh projection"><title>{view}</title>{"".join(polygons)}<path d="M22 225H238M28 32V228" fill="none" stroke="#71859a" stroke-width="1"/><text x="226" y="245" fill="#425e78" font-size="12">{axes[0]}</text><text x="12" y="27" fill="#425e78" font-size="12">{axes[1]}</text></svg>'


STUDIO_SCRIPT = r"""(() => {
  if(window.glassCadInstalled)return;
  window.glassCadInstalled=true;
  let yaw=-Math.PI/4,pitch=.6,drag=null;
  function draw(){
    const canvas=document.getElementById('cadOrbit'),data=document.getElementById('cadGeometry');
    if(!canvas||!data)return;
    const mesh=JSON.parse(data.textContent),ctx=canvas.getContext('2d');if(!ctx)return;
    const w=canvas.width,h=canvas.height,b=mesh.bounds;
    const center=b.min.map((v,i)=>(v+b.max[i])/2),scale=.64*Math.min(w,h)/Math.max(...b.span,1e-30);
    const cy=Math.cos(yaw),sy=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
    const points=mesh.vertices.map(v=>{
      const [x,y,z]=v.map((n,i)=>n-center[i]),a=x*cy-y*sy,t=x*sy+y*cy;
      return [w/2+a*scale,h/2-(z*cp-t*sp)*scale,z*sp+t*cp];
    });
    ctx.clearRect(0,0,w,h);ctx.fillStyle='#e9eff4';ctx.fillRect(0,0,w,h);
    ctx.strokeStyle='#d0dbe4';ctx.lineWidth=1;
    for(let x=0;x<w;x+=32){ctx.beginPath();ctx.moveTo(x,0);ctx.lineTo(x,h);ctx.stroke();}
    for(let y=0;y<h;y+=32){ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke();}
    const wire=document.getElementById('cadWire')?.checked;
    const faces=[...mesh.faces].sort((a,b)=>a.reduce((s,i)=>s+points[i][2],0)-b.reduce((s,i)=>s+points[i][2],0));
    for(const face of faces){
      const p=face.map(i=>points[i]);ctx.beginPath();ctx.moveTo(p[0][0],p[0][1]);
      for(const q of p.slice(1))ctx.lineTo(q[0],q[1]);ctx.closePath();
      const cross=(p[1][0]-p[0][0])*(p[2][1]-p[0][1])-(p[1][1]-p[0][1])*(p[2][0]-p[0][0]);
      ctx.fillStyle=cross>0?'#96afc3':'#bdd0de';ctx.strokeStyle='#344b60';ctx.lineWidth=.65;
      if(!wire)ctx.fill();ctx.stroke();
    }
  }
  document.addEventListener('pointerdown',e=>{if(e.target.id==='cadOrbit'){drag=[e.clientX,e.clientY];e.target.setPointerCapture(e.pointerId);}});
  document.addEventListener('pointermove',e=>{if(!drag||e.target.id!=='cadOrbit')return;yaw+=(e.clientX-drag[0])*.01;pitch=Math.max(-1.5,Math.min(1.5,pitch+(e.clientY-drag[1])*.01));drag=[e.clientX,e.clientY];draw();});
  document.addEventListener('pointerup',()=>{drag=null;});
  document.addEventListener('pointercancel',()=>{drag=null;});
  document.addEventListener('keydown',e=>{if(e.target.id!=='cadOrbit'||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key))return;e.preventDefault();yaw+=(e.key==='ArrowRight'?.1:e.key==='ArrowLeft'?-.1:0);pitch=Math.max(-1.5,Math.min(1.5,pitch+(e.key==='ArrowDown'?.1:e.key==='ArrowUp'?-.1:0)));draw();});
  document.addEventListener('change',e=>{if(e.target.id==='cadWire')draw();});
  document.addEventListener('click',e=>{if(e.target.id==='cadReset'){yaw=-Math.PI/4;pitch=.6;draw();}});
  window.addEventListener('glass:surface-render',draw);draw();
})();"""


def studio_state(session):
    info, mesh = analyze(read(session.path), session.path.suffix.lower())
    sibling_note = ""
    if mesh is None and session.path.with_suffix(".stl").is_file():
        mesh = parse_stl(read(session.path.with_suffix(".stl")))
        sibling_note = '<p class="cad-note">Sibling STL preview. It is not proof that this mesh matches the current source.</p>'
    cards = []
    for collection, prefix in (
        ("parameters", "param"),
        ("modules", "module"),
        ("parts", "part"),
    ):
        for row in info.get(collection, [])[:200]:
            name = str(row["name"])
            value = row.get("expression", row.get("args", ""))
            cards.append(
                f'<button data-glass-select="{escape(prefix+":"+name,quote=True)}" data-glass-label="{escape(name,quote=True)}"><strong>{escape(name)}</strong><span>{escape(str(value))}</span></button>'
            )
    views, geometry, metrics = "", "", ""
    health = "Source inspection"
    if mesh:
        measured = mesh_info(mesh)
        payload = preview(mesh)
        health = (
            "Watertight 2-Manifold"
            if measured["watertight"]
            else f"Open Edges: {measured['boundary_edges']}"
        )
        if not measured["watertight"]:
            health += f"; nonmanifold edges {measured['nonmanifold_edges']}, winding errors {measured['winding_errors']}, degenerate faces {measured['degenerate_triangles']}, singular vertices {measured['nonmanifold_vertices']}"
        # JSON is inert text, with HTML metacharacters escaped before embedding.
        geometry = (
            json.dumps(payload, separators=(",", ":"), allow_nan=False)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        dimensions = " × ".join(f"{x:.6g}" for x in measured["bounds"]["span"])
        metrics = f'<div class="cad-dimensions">{dimensions}<span>X × Y × Z, source units</span></div><p>{measured["triangle_count"]:,} triangles. Area {measured["surface_area"]:.6g} square units.</p>'
        views = f'<div class="cad-drawing"><section class="cad-orbit"><h2>Model</h2><canvas id="cadOrbit" width="800" height="600" tabindex="0" aria-label="3D model: drag or use arrow keys to orbit"></canvas><div class="cad-controls"><label><input id="cadWire" type="checkbox"> Wireframe</label><button id="cadReset">Reset view</button></div><p>Drag or use arrow keys to orbit. Showing {payload["shown_triangles"]:,} of {payload["total_triangles"]:,} triangles.</p></section><section class="cad-projections"><h2>Isometric</h2>{project_svg(payload,"Isometric")}'
        views += (
            "".join(
                f"<h2>{view}</h2>{project_svg(payload,view)}"
                for view in ("Front", "Top", "Right")
            )
            + "</section></div>"
        )
        views += f'<script type="application/json" id="cadGeometry">{geometry}</script>'
    else:
        scope = info.get("verification", "Metadata inspection")
        views = f'<section class="cad-empty"><h2>Model structure</h2><p>{escape(scope)}</p><p>A sibling STL supplies the geometric preview.</p></section>'
        if info.get("bounds"):
            metrics = (
                "<p>"
                + escape(info.get("bounds_space", "Bounds"))
                + ": "
                + escape(" × ".join(f"{x:.6g}" for x in info["bounds"]["span"]))
                + "</p>"
            )
    mechanics = "".join(
        f"<dt>{escape(k.title())}</dt><dd>{escape(v)}</dd>"
        for k, v in MECHANICS.items()
    )
    style = """<style>
.cad-studio{font-family:"Avenir Next",Avenir,sans-serif;color:#22384c;background:#e9eff4;padding:24px;border-radius:12px}
.cad-studio h2{font-size:17px;font-weight:600;margin:10px 0}.cad-dimensions{font-size:28px;font-variant-numeric:tabular-nums}.cad-dimensions span{display:block;font-size:13px;color:#425e78}
.cad-drawing{display:grid;grid-template-columns:minmax(0,3fr) minmax(180px,1fr);gap:20px;align-items:start}.cad-orbit{position:sticky;top:0}.cad-orbit canvas{display:block;width:100%;height:auto;touch-action:none;border:1px solid #a9bdcd;border-radius:8px}
.cad-projections svg{display:block;width:100%;background:#f7f9fb;border-bottom:1px solid #bdccd8}.cad-projections h2{margin-top:16px}
.cad-studio button{background:#f7f9fb;color:#22384c;border:1px solid #9eb2c3;padding:9px 12px;border-radius:5px;cursor:pointer}.cad-studio button:hover{background:#dbe7ef}.cad-studio :focus-visible{outline:3px solid #296c9d;outline-offset:3px}
.cad-controls{display:flex;justify-content:space-between;align-items:center;margin:12px 0}.cad-studio p,.cad-studio dd{font-size:14px;line-height:1.55;max-width:72ch}.cad-parts{display:flex;gap:8px;flex-wrap:wrap;margin:20px 0}.cad-parts button{text-align:left;max-width:100%;overflow-wrap:anywhere}.cad-parts span{display:block;font-size:13px}.cad-studio dt{margin-top:12px;font-weight:600}.cad-studio dd{margin-left:0}.cad-note{color:#655223}.cad-empty{padding:24px 0}
@media(max-width:650px){.cad-studio{padding:14px}.cad-drawing{grid-template-columns:1fr}.cad-orbit{position:static}.cad-projections{display:grid;grid-template-columns:1fr 1fr;gap:8px}.cad-projections h2{grid-column:1/-1}}
</style>"""
    return {
        "title": session.path.name,
        "subtitle": info["format"].upper() + " geometry and source",
        "health": health,
        "view_html": style
        + f'<article class="cad-studio">{metrics}{sibling_note}{views}<nav class="cad-parts" aria-label="CAD features">{"".join(cards)}</nav><details><summary>How it works</summary><dl>{mechanics}</dl></details></article>',
        "script": STUDIO_SCRIPT,
        "mechanics": MECHANICS,
    }


EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op"],
    "properties": {
        "op": {
            "type": "string",
            "enum": [
                "set_parameter",
                "patch_scad",
                "scale_mesh",
                "translate_mesh",
                "rotate_mesh",
                "patch_step",
            ],
        },
        "name": {"type": "string"},
        "value": {
            "anyOf": [
                {"type": "number"},
                {"type": "boolean"},
                {"type": "string"},
                {"type": "array", "items": {}},
            ]
        },
        "search": {"type": "string"},
        "replacement": {"type": "string"},
        **{
            key: {"type": "number"}
            for key in ("sx", "sy", "sz", "dx", "dy", "dz", "degrees")
        },
        "center_xy": {"type": "boolean"},
        "drop_to_z0": {"type": "boolean"},
        "axis": {"type": "string", "enum": ["x", "y", "z"]},
        "target_size": {
            "type": "object",
            "additionalProperties": False,
            "required": ["axis", "mm"],
            "properties": {
                "axis": {"type": "string", "enum": ["x", "y", "z"]},
                "mm": {"type": "number", "exclusiveMinimum": 0},
            },
        },
    },
}

SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="spatial_cad",
    anchor_kind="cad_feature",
    suffixes=(".scad", ".stl", ".obj", ".glb", ".gltf", ".step", ".stp"),
    requires_local_file=True,
    whole_label="Whole 3D model",
    target_hint="Select a parameter, module, part or axis",
    subject_singular="selected CAD feature",
    subject_plural="model features",
    edit_schemas={"spatial_cad": EDIT_SCHEMA},
    default_schema_key="spatial_cad",
    grammar="SCAD: set_parameter(name,value literal) or patch_scad(search exact unique substring,replacement). STL/OBJ: scale_mesh(sx,sy,sz positive) or scale_mesh(target_size:{axis,mm}) assuming source units are mm; translate_mesh(dx,dy,dz or center_xy/drop_to_z0); rotate_mesh(axis,degrees). STEP: patch_step(search,replacement). GLB/glTF are inspection-only, edit their source instead. Cite [Param name], [Module name], [Part name], [Bounds X]. Put dimensional equations and CSG mechanics in How it works. Do not infer wall thickness or print readiness from bounds or watertight topology. Explain static, metadata-only, and preview limitations.",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    build_context=build_context,
    apply_edits=apply_edits,
    studio_state=studio_state,
    target_briefing=lambda session: {
        "surface": "spatial_cad",
        "openscad_available": bool(OPENSCAD_RUNNER or shutil.which("openscad")),
    },
)

"""Real portable geometry and journal/HTTP tests; no desktop or model services."""

import http.client
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
from glass_session import GlassSession
from surfaces import SurfaceStudioServer
from surfaces import spatial_cad as cad

VERTICES = [
    (0, 0, 0),
    (10, 0, 0),
    (10, 20, 0),
    (0, 20, 0),
    (0, 0, 30),
    (10, 0, 30),
    (10, 20, 30),
    (0, 20, 30),
]
FACES = [
    (0, 2, 1),
    (0, 3, 2),
    (4, 5, 6),
    (4, 6, 7),
    (0, 1, 5),
    (0, 5, 4),
    (1, 2, 6),
    (1, 6, 5),
    (2, 3, 7),
    (2, 7, 6),
    (3, 0, 4),
    (3, 4, 7),
]


def stl(binary=True, vertices=VERTICES, faces=FACES):
    if binary:
        result = b"solid binary box".ljust(80, b"\0") + struct.pack("<I", len(faces))
        for face in faces:
            a, b, c = [vertices[i] for i in face]
            result += struct.pack("<12fH", *cad.normal(a, b, c), *a, *b, *c, 7)
        return result
    result = "solid box\r\n"
    for face in faces:
        a, b, c = [vertices[i] for i in face]
        result += (
            "  facet normal "
            + " ".join(map(str, cad.normal(a, b, c)))
            + "\r\n    outer loop\r\n"
        )
        result += "".join(
            "      vertex " + " ".join(map(str, p)) + "\r\n" for p in (a, b, c)
        )
        result += "    endloop\r\n  endfacet\r\n"
    return (result + "endsolid box\r\n").encode()


def obj():
    source = "# Box mesh\r\nmtllib shell.mtl\r\n"
    source += "".join("v " + " ".join(map(str, p)) + "\r\n" for p in VERTICES)
    source += "vt 0 0\r\nvt 1 0\r\nvt 1 1\r\nvn 1 1 0\r\no housing\r\ng base\r\nusemtl blue\r\n"
    for j, face in enumerate(FACES):
        if j == 2:
            source += "g lid\r\n"
        source += "f " + " ".join(f"{i+1}/{k+1}/1" for k, i in enumerate(face)) + "\r\n"
    return source.encode()


SCAD = b"""// cube(100); ignored\nwall_mm = 2.4; // [1.0:0.2:5.0]\nlabel = "} // harmless";\nsize = [10, 20, 30];\ninclude <shapes.scad>\nuse <library.scad>\nfunction twice(x) = x * 2;\nmodule bracket(h=30) {\n local_wall = 1;\n difference() { cube([10,20,h]); cylinder(h=h, r=wall_mm); }\n}\nbracket();\n"""
STEP = b"""ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('Example; part'),'2;1');
FILE_NAME('part.step','2026-01-01',('Author'),('Org'),'Exporter','System','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1=PRODUCT('id','Body','Housing',());
#2=CARTESIAN_POINT('',(0.,0.,0.));
#3=CARTESIAN_POINT('',(10.,20.,30.));
#4=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));
#5=MANIFOLD_SOLID_BREP('Body',#6);
#6=ADVANCED_FACE('',(),#7,.T.);
#7=(PLANE_ANGLE_UNIT()NAMED_UNIT(*)SI_UNIT($,.RADIAN.));
ENDSEC;
END-ISO-10303-21;
"""
GLTF = {
    "asset": {"version": "2.0"},
    "scenes": [{"nodes": [0]}],
    "nodes": [{"name": "Body", "mesh": 0, "translation": [50, 0, 0]}],
    "meshes": [
        {"name": "Shell", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}
    ],
    "materials": [{"name": "Steel"}],
    "accessors": [
        {
            "type": "VEC3",
            "componentType": 5126,
            "count": 8,
            "min": [0, 0, 0],
            "max": [10, 20, 30],
        },
        {"type": "SCALAR", "componentType": 5123, "count": 36},
    ],
}


def glb(document=GLTF):
    body = json.dumps(document).encode()
    body += b" " * (-len(body) % 4)
    return (
        struct.pack("<IIIII", 0x46546C67, 2, len(body) + 20, len(body), 0x4E4F534A)
        + body
    )


def plan(*ops):
    return {
        "action": "edit",
        "process": "restyle",
        "thought": "Updating geometry.",
        "summary": "Updated CAD geometry",
        "edits": list(ops),
        "answer": "",
        "mechanics": "",
        "citations": [],
    }


class SpatialCadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
                "AGENT_DO_GLASS_NO_BROWSER": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.model = Mock()
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self, suffix=".stl", data=None):
        path = self.root / ("model" + suffix)
        path.write_bytes(stl() if data is None else data)
        session = GlassSession(core.classify_target(str(path)), router=self.router)
        session.model_router = Mock(return_value=self.router)
        self.addCleanup(session.close)
        return session

    def apply(self, session, *ops):
        self.model.return_value = plan(*ops)
        return session.apply("Update this model")

    def test_target_anchors_citations(self):
        for suffix in cad.SURFACE_ADAPTER.suffixes:
            self.assertEqual(core.classify_target("part" + suffix).kind, "spatial_cad")
        for spec, locator in [
            ("param:wall_mm", {"parameter": "wall_mm"}),
            ("module:bracket", {"module": "bracket"}),
            ("part:lid", {"part": "lid"}),
            ("axis:z", {"axis": "z"}),
            ("lines:5-12", {"line_start": 5, "line_end": 12}),
        ]:
            self.assertEqual(core.parse_anchor_spec("spatial_cad", spec), locator)
        for spec in (
            "param:",
            "module: ",
            "part:",
            "axis:q",
            "lines:0-5",
            "lines:12-5",
            "lines:-1-2",
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                cad.parse_anchor(spec)
        pills = core.extract_citations(
            "See [Param wall_mm], [Module bracket], [Part lid], [Bounds Z]."
        )
        self.assertEqual([p["kind"] for p in pills], ["cad_feature"] * 4)
        self.assertEqual(pills[0]["locator"], {"parameter": "wall_mm"})
        self.assertEqual(pills[-1]["locator"], {"axis": "z"})

    def test_exact_ascii_and_binary_box_metrics(self):
        for binary in (True, False):
            info, _ = cad.analyze(stl(binary), ".stl")
            self.assertEqual(info["triangle_count"], 12)
            self.assertEqual(info["vertex_count"], 8)
            self.assertEqual(info["bounds"]["span"], [10, 20, 30])
            self.assertEqual(info["surface_area"], 2200.0)
            self.assertEqual(info["volume"], 6000.0)
            self.assertEqual(info["signed_volume"], 6000.0)
            self.assertEqual(info["center_of_mass"], [5, 10, 15])
            self.assertTrue(info["watertight"])
            self.assertEqual(info["euler_characteristic"], 2)
            self.assertEqual(info["boundary_edges"], 0)
            shifted = [(x + 1e6, y - 2e6, z + 3e6) for x, y, z in VERTICES]
            shifted_info, _ = cad.analyze(stl(binary, shifted), ".stl")
            self.assertEqual(shifted_info["volume"], 6000.0)
            self.assertEqual(
                shifted_info["center_of_mass"], [1000005, -1999990, 3000015]
            )

    def test_open_nonmanifold_winding_degenerate_and_singular_vertex(self):
        cases = [
            (FACES[:-1], "boundary_edges"),
            ([*FACES, FACES[0]], "nonmanifold_edges"),
            ([tuple(reversed(FACES[0])), *FACES[1:]], "winding_errors"),
            ([*FACES, (0, 0, 1)], "degenerate_triangles"),
        ]
        for faces, key in cases:
            info, _ = cad.analyze(stl(faces=faces), ".stl")
            self.assertFalse(info["watertight"])
            self.assertGreater(info[key], 0)
            self.assertIsNone(info["volume"])
        shifted = [(x + 10, y + 20, z + 30) for x, y, z in VERTICES]
        faces = [*FACES, *(tuple(i + 8 for i in face) for face in FACES)]
        info, _ = cad.analyze(stl(vertices=VERTICES + shifted, faces=faces), ".stl")
        self.assertEqual(info["boundary_edges"], 0)
        self.assertGreater(info["nonmanifold_vertices"], 0)
        self.assertFalse(info["watertight"])

    def test_obj_parts_attributes_negative_refs_and_concave_polygon(self):
        info, mesh = cad.analyze(obj(), ".obj")
        self.assertEqual(info["volume"], 6000.0)
        self.assertEqual(info["texture_coordinates"], 3)
        self.assertEqual(info["material_libraries"], ["shell.mtl"])
        self.assertEqual(
            {p["name"]: p["triangle_count"] for p in info["parts"]},
            {"housing": 12, "base": 2, "lid": 10},
        )
        concave = b"v 0 0 0\nv 2 0 0\nv 2 2 0\nv 1 1 0\nv 0 2 0\nf -5 -4 -3 -2 -1\n"
        info, _ = cad.analyze(concave, ".obj")
        self.assertEqual(info["triangle_count"], 3)
        self.assertEqual(info["surface_area"], 3)
        for bad in (
            b"v 0 0 0\nf 1 2 3",
            obj().replace(b"f 1/1/1", b"f 0/1/1", 1),
            obj().replace(b"v 0 0 0", b"v nan 0 0", 1),
        ):
            with self.assertRaises(core.GlassError):
                cad.analyze(bad, ".obj")

    def test_scad_lexical_customizer_modules_functions_and_selection(self):
        session = self.session(".scad", SCAD)
        info = session.inspect("param:wall_mm")["snapshot"]
        self.assertEqual(
            [p["name"] for p in info["parameters"]], ["wall_mm", "label", "size"]
        )
        self.assertEqual(info["selected"]["customizer"], "[1.0:0.2:5.0]")
        self.assertEqual(info["modules"][0]["name"], "bracket")
        self.assertEqual(info["functions"][0]["name"], "twice")
        self.assertEqual(info["dependencies"][0]["path"], "shapes.scad")
        self.assertEqual(info["modules"][0]["line_start"], 8)
        self.assertEqual(
            session.inspect("lines:5-6")["snapshot"]["source"],
            "include <shapes.scad>\nuse <library.scad>",
        )
        for selection in ("param:absent", "module:missing", "lines:1-100"):
            with self.assertRaises(core.GlassError):
                session.inspect(selection)
        for bad in (
            b"// cube(3);",
            b"a=1;",
            b"cube([1,2,3);",
            b"cube(3); /*",
            b'a="bad; cube(1);',
            b"a=1; a=2; cube(a);",
        ):
            with self.assertRaises(core.GlassError):
                cad.inspect_scad(bad)

    def test_gltf_glb_metadata_and_truncation(self):
        for suffix, data in ((".gltf", json.dumps(GLTF).encode()), (".glb", glb())):
            info, _ = cad.analyze(data, suffix)
            self.assertEqual(info["triangle_count"], 12)
            self.assertEqual(info["bounds"]["span"], [10, 20, 30])
            self.assertIn("node transforms", info["bounds_space"])
            self.assertEqual([p["name"] for p in info["parts"]], ["Shell", "Body"])
            session = self.session(suffix, data)
            self.assertEqual(
                session.inspect("part:Body")["snapshot"]["selected"]["mesh"], 0
            )
            with self.assertRaisesRegex(core.GlassError, "from source"):
                self.apply(session, {"op": "scale_mesh", "sx": 2})
        for data in (glb()[:-1], b"glTF", glb().replace(b"glTF", b"BAD!", 1)):
            with self.assertRaises(core.GlassError):
                cad.inspect_gltf(data, True)
        invalid = json.loads(json.dumps(GLTF))
        invalid["accessors"][1]["count"] = 35
        with self.assertRaises(core.GlassError):
            cad.inspect_gltf(json.dumps(invalid).encode())

    def test_step_metadata_units_and_verified_literal_surgery(self):
        session = self.session(".step", STEP)
        info = session.inspect("part:Body")["snapshot"]
        self.assertEqual(info["bounds"]["span"], [10, 20, 30])
        self.assertEqual(info["entity_count"], 7)
        self.assertEqual(info["header"]["FILE_SCHEMA"], ["AUTOMOTIVE_DESIGN"])
        self.assertEqual(info["units"], ["MILLIMETRE", "RADIAN"])
        self.assertEqual(info["entity_counts"]["ADVANCED_FACE"], 1)
        result = self.apply(
            session,
            {
                "op": "patch_step",
                "search": "'Body','Housing'",
                "replacement": "'Lid','Housing'",
            },
        )
        self.assertEqual(
            session.inspect("part:Lid")["snapshot"]["selected"]["name"], "Lid"
        )
        session.undo(result["transaction"]["tx_id"])
        self.assertEqual(session.path.read_bytes(), STEP)
        inch = STEP.replace(
            b"SI_UNIT(.MILLI.,.METRE.)", b"CONVERSION_BASED_UNIT('INCH',#2)"
        )
        self.assertIn("INCH", cad.inspect_step(inch)["units"])
        for search, replacement in [
            ("ISO-10303-21;", "BAD;"),
            ("#2=", "#1="),
            ("END-ISO-10303-21;", ""),
            ("'Body'", "'Twice'"),
        ]:
            with self.assertRaises(core.GlassError):
                self.apply(
                    session,
                    {"op": "patch_step", "search": search, "replacement": replacement},
                )
            self.assertEqual(session.path.read_bytes(), STEP)

    def test_mesh_transforms_exact_undo_checkpoints_revert_export(self):
        for suffix, data in ((".stl", stl()), (".stl", stl(False)), (".obj", obj())):
            with self.subTest(suffix=suffix, binary=data[:20]):
                # Each case gets a distinct journal identity.
                name = self.root / (str(len(list(self.root.glob("case*")))) + suffix)
                name = name.with_name("case" + name.name)
                name.write_bytes(data)
                session = GlassSession(
                    core.classify_target(str(name)), router=self.router
                )
                self.addCleanup(session.close)
                result = self.apply(
                    session,
                    {"op": "scale_mesh", "target_size": {"axis": "z", "mm": 60}},
                )
                tx = result["transaction"]
                info = session.inspect()["snapshot"]
                self.assertEqual(info["bounds"]["span"], [20, 40, 60])
                self.assertEqual(info["volume"], 48000)
                self.assertTrue(info["watertight"])
                self.assertEqual(
                    tx["units"][0]["kind"],
                    (
                        "binary_artifact"
                        if data[:20].startswith(b"solid binary")
                        else "text_file"
                    ),
                )
                session.undo(tx["tx_id"])
                self.assertEqual(name.read_bytes(), data)
                self.apply(
                    session, {"op": "translate_mesh", "dx": 25, "dy": 20, "dz": -15}
                )
                checkpoint = session.save_checkpoint("Offset")["checkpoint"][
                    "checkpoint_id"
                ]
                offset = name.read_bytes()
                self.apply(
                    session,
                    {"op": "translate_mesh", "center_xy": True, "drop_to_z0": True},
                )
                info = session.inspect()["snapshot"]
                self.assertEqual(info["bounds"]["min"], [-5, -10, 0])
                self.apply(session, {"op": "rotate_mesh", "axis": "x", "degrees": 90})
                info = session.inspect()["snapshot"]
                self.assertEqual(info["bounds"]["span"], [10, 30, 20])
                self.assertTrue(info["watertight"])
                self.assertEqual(info["volume"], 6000)
                session.revert_to(checkpoint)
                self.assertEqual(name.read_bytes(), offset)
                exported = self.root / ("copy" + name.name)
                session.export_copy(exported, source_id="original")
                self.assertEqual(exported.read_bytes(), data)
                session.revert_to("original")
                self.assertEqual(name.read_bytes(), data)

    def test_obj_preserves_uv_groups_colors_weights_and_normal_transform(self):
        original = obj()
        mesh = cad.parse_obj(original)
        result = cad.transform_mesh(
            mesh, {"op": "scale_mesh", "sx": 2, "sy": 1, "sz": 1}
        )
        parsed = cad.parse_obj(result)
        self.assertAlmostEqual(parsed.normals[0][0], 1 / math.sqrt(5))
        self.assertAlmostEqual(parsed.normals[0][1], 2 / math.sqrt(5))

        def untouched(data):
            return [
                s
                for s in data.splitlines(keepends=True)
                if not s.startswith((b"v ", b"vn "))
            ]

        self.assertEqual(untouched(original), untouched(result))
        weighted = b"v 0 0 0 2\nv 2 0 0 2\nv 0 2 0 2\nf 1 2 3\n"
        translated = cad.transform_mesh(
            cad.parse_obj(weighted), {"op": "translate_mesh", "dx": 4}
        )
        self.assertEqual(cad.parse_obj(translated).vertices[0], (4, 0, 0))

    def test_invalid_mutations_are_atomic(self):
        session = self.session()
        original = session.path.read_bytes()
        for operation in (
            {"op": "scale_mesh", "sx": 0},
            {"op": "scale_mesh", "sx": float("nan")},
            {"op": "scale_mesh", "sx": 1e-60},
            {"op": "rotate_mesh", "axis": "q", "degrees": 20},
            {"op": "translate_mesh", "drop_to_z0": "yes"},
            {"op": "translate_mesh", "center_xy": True, "dx": 1},
            {"op": "scale_mesh", "sx": 1e40},
        ):
            with self.subTest(op=operation), self.assertRaises(core.GlassError):
                self.apply(session, operation)
            self.assertEqual(session.path.read_bytes(), original)
        with self.assertRaises(core.GlassError):
            self.apply(
                session, {"op": "scale_mesh", "sx": 2}, {"op": "scale_mesh", "sz": 0}
            )
        self.assertEqual(session.path.read_bytes(), original)
        self.assertEqual(session.journal.list_transactions(), [])

    def test_scad_mutations_compile_failure_and_paired_atomic_undo(self):
        session = self.session(".scad", SCAD)
        with patch.dict(os.environ, {"AGENT_DO_GLASS_OPENSCAD_CHECK": "0"}):
            tx = self.apply(
                session, {"op": "set_parameter", "name": "wall_mm", "value": 3.5}
            )["transaction"]
            self.assertIn(b"wall_mm = 3.5; // [1.0:0.2:5.0]", session.path.read_bytes())
            session.undo(tx["tx_id"])
            self.assertEqual(session.path.read_bytes(), SCAD)
            tx = self.apply(
                session,
                {
                    "op": "patch_scad",
                    "search": "bracket();",
                    "replacement": "bracket(h=40);",
                },
            )["transaction"]
            session.undo(tx["tx_id"])
            self.assertEqual(session.path.read_bytes(), SCAD)
            for op in (
                {
                    "op": "patch_scad",
                    "search": "bracket();",
                    "replacement": "bracket(;",
                },
                {"op": "set_parameter", "name": "local_wall", "value": 2},
            ):
                with self.assertRaises(core.GlassError):
                    self.apply(session, op)
        with patch.dict(
            os.environ, {"AGENT_DO_GLASS_OPENSCAD_CHECK": "1"}
        ), patch.object(
            cad,
            "OPENSCAD_RUNNER",
            return_value=subprocess.CompletedProcess([], 1, "", "syntax error"),
        ):
            with self.assertRaisesRegex(core.GlassError, "compilation failed"):
                self.apply(
                    session, {"op": "set_parameter", "name": "wall_mm", "value": 4}
                )
            self.assertEqual(session.path.read_bytes(), SCAD)
        sibling = session.path.with_suffix(".stl")
        sibling.write_bytes(stl())
        with patch.dict(os.environ, {"AGENT_DO_GLASS_OPENSCAD_CHECK": "0"}):
            with self.assertRaisesRegex(core.GlassError, "Paired STL requires"):
                self.apply(
                    session, {"op": "set_parameter", "name": "wall_mm", "value": 4}
                )
        rendered = stl(vertices=[(x * 2, y, z) for x, y, z in VERTICES])

        def compiler(command, **kwargs):
            self.assertNotEqual(Path(command[-1]), session.path)
            self.assertIn("wall_mm = 4", Path(command[-1]).read_text())
            Path(command[2]).write_bytes(rendered)
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.dict(
            os.environ, {"AGENT_DO_GLASS_OPENSCAD_CHECK": "1"}
        ), patch.object(cad, "OPENSCAD_RUNNER", side_effect=compiler):
            tx = self.apply(
                session, {"op": "set_parameter", "name": "wall_mm", "value": 4}
            )["transaction"]
        self.assertEqual(len(tx["units"]), 2)
        self.assertEqual(sibling.read_bytes(), rendered)
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), SCAD)
        self.assertEqual(sibling.read_bytes(), stl())

    def test_paired_checkpoint_revert_and_compile_race(self):
        session = self.session(".scad", b"width=10; cube([width,20,30]);")
        original = session.path.read_bytes()
        sibling = session.path.with_suffix(".stl")
        sibling.write_bytes(stl())
        rendered = stl(vertices=[(x * 2, y, z) for x, y, z in VERTICES])

        def compiler(command, **kwargs):
            Path(command[2]).write_bytes(rendered)
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.dict(
            os.environ, {"AGENT_DO_GLASS_OPENSCAD_CHECK": "1"}
        ), patch.object(cad, "OPENSCAD_RUNNER", side_effect=compiler):
            self.apply(session, {"op": "set_parameter", "name": "width", "value": 20})
        checkpoint = session.save_checkpoint("Double width")["checkpoint"][
            "checkpoint_id"
        ]
        session.revert_to("original")
        self.assertEqual(session.path.read_bytes(), original)
        self.assertEqual(sibling.read_bytes(), stl())
        session.revert_to(checkpoint)
        self.assertEqual(sibling.read_bytes(), rendered)
        session.revert_to("original")
        external = stl(False)

        def race(command, **kwargs):
            sibling.write_bytes(external)
            return compiler(command, **kwargs)

        with patch.dict(
            os.environ, {"AGENT_DO_GLASS_OPENSCAD_CHECK": "1"}
        ), patch.object(cad, "OPENSCAD_RUNNER", side_effect=race):
            with self.assertRaises(core.GlassConflictError):
                self.apply(
                    session, {"op": "set_parameter", "name": "width", "value": 20}
                )
        self.assertEqual(session.path.read_bytes(), original)
        self.assertEqual(sibling.read_bytes(), external)

    def test_self_intersecting_obj_polygon_is_rejected(self):
        points = [
            (math.cos(i * 2 * math.pi / 5), math.sin(i * 2 * math.pi / 5), 0)
            for i in range(5)
        ]
        source = (
            "".join("v " + " ".join(map(str, p)) + "\n" for p in points)
            + "f 1 3 5 2 4\n"
        )
        with self.assertRaisesRegex(core.GlassError, "Self-intersecting"):
            cad.parse_obj(source.encode())

    def test_scad_literals_reject_code_and_handle_vectors_booleans_strings(self):
        self.assertEqual(cad.literal([2, True, "hi"]), '[2, true, "hi"]')
        self.assertEqual(cad.literal('"; cube(9);'), '"\\"; cube(9);"')
        for value in (None, {}, float("inf")):
            with self.assertRaises(core.GlassError):
                cad.literal(value)

    def test_preview_bound_budget_and_untrusted_feature_escaping(self):
        session = self.session(
            ".obj", obj().replace(b"o housing", b"o </script><img/onerror=bad>")
        )
        state = cad.studio_state(session)
        self.assertNotIn("<img/onerror=bad>", state["view_html"])
        self.assertIn("&lt;/script&gt;", state["view_html"])
        for label in (
            "Isometric",
            "Front",
            "Top",
            "Right",
            "cadOrbit",
            "cadGeometry",
            "How it works",
        ):
            self.assertIn(label, state["view_html"])
        self.assertIn("glass:surface-render", state["script"])
        mesh = cad.parse_stl(stl())
        mesh.faces = mesh.faces * 1000
        payload = cad.preview(mesh)
        self.assertLessEqual(len(payload["faces"]), cad.PREVIEW_TRIANGLES)
        self.assertEqual(payload["total_triangles"], 12000)
        session = self.session(".scad", SCAD)
        markup = cad.studio_state(session)["view_html"]
        self.assertIn('data-glass-select="param:wall_mm"', markup)
        self.assertIn('data-glass-select="module:bracket"', markup)

    def request(self, server, method, path, body=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", urlsplit(server.url).port, timeout=5
        )
        connection.request(
            method,
            path,
            json.dumps(body) if body is not None else None,
            {"Content-Type": "application/json", "X-Glass-Token": server.token},
        )
        response = connection.getresponse()
        status = response.status
        data = response.read()
        connection.close()
        return status, json.loads(data)

    def test_loopback_state_interact_edit_and_undo(self):
        session = self.session()
        with SurfaceStudioServer(session) as server:
            status, state = self.request(server, "GET", "/api/state")
            self.assertEqual(status, 200)
            self.assertIn("<svg", state["surface"]["view_html"])
            self.assertIn("<canvas", state["surface"]["view_html"])
            self.model.return_value = {
                "action": "answer",
                "process": "explain",
                "thought": "Measuring model.",
                "summary": "",
                "edits": [],
                "answer": "The model is 30 source units tall. [Bounds Z]",
                "mechanics": "max Z - min Z = 30",
                "citations": ["Bounds Z"],
            }
            status, result = self.request(
                server,
                "POST",
                "/api/interact",
                {"prompt": "How tall is it?", "select": "axis:z"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(result["intent"], "ask")
            self.model.return_value = plan(
                {"op": "scale_mesh", "target_size": {"axis": "z", "mm": 60}}
            )
            status, result = self.request(
                server, "POST", "/api/interact", {"prompt": "Make it 60 mm tall"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(session.inspect()["snapshot"]["bounds"]["span"][2], 60)
            status, result = self.request(server, "POST", "/api/undo", {})
            self.assertEqual(status, 200)
            self.assertEqual(session.path.read_bytes(), stl())

    def test_viewer_script_executes_redraw_orbit_and_keyboard_controls(self):
        payload = cad.preview(cad.parse_stl(stl()))
        script = self.root / "viewer-check.js"
        script.write_text(
            "const assert=require('node:assert/strict');\n"
            + "const geometry="
            + json.dumps(payload)
            + ";\n"
            + r"""
const documentHandlers={},windowHandlers={};let draws=0,paths=[],current=[];
const ctx={clearRect(){draws++;paths=[];},fillRect(){},beginPath(){current=[];},
 moveTo(x,y){current.push([x,y]);},lineTo(x,y){current.push([x,y]);},
 closePath(){paths.push(current);},stroke(){},fill(){}};
const canvas={id:'cadOrbit',width:800,height:600,getContext(){return ctx;},setPointerCapture(){}};
const nodes={cadOrbit:canvas,cadGeometry:{textContent:JSON.stringify(geometry)},cadWire:{checked:false}};
global.document={getElementById(id){return nodes[id];},addEventListener(n,fn){documentHandlers[n]=fn;}};
global.window={addEventListener(n,fn){windowHandlers[n]=fn;}};
"""
            + cad.STUDIO_SCRIPT
            + r"""
assert.equal(draws,1);assert.equal(paths.length,12);const initial=JSON.stringify(paths);
let prevented=false;
documentHandlers.keydown({target:canvas,key:'ArrowRight',preventDefault(){prevented=true;}});
assert(prevented);assert.notEqual(JSON.stringify(paths),initial);
documentHandlers.pointerdown({target:canvas,clientX:0,clientY:0,pointerId:1});
documentHandlers.pointermove({target:canvas,clientX:15,clientY:12});
documentHandlers.pointerup();assert.equal(draws,3);
documentHandlers.click({target:{id:'cadReset'}});assert.equal(JSON.stringify(paths),initial);
windowHandlers['glass:surface-render']();assert.equal(draws,5);
nodes.cadWire.checked=true;documentHandlers.change({target:{id:'cadWire'}});assert.equal(draws,6);
"""
        )
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_parser_limits_and_malformed_geometry_fail_closed(self):
        malformed = [
            (b"v 1e300 0 0\nv 0 1e300 0\nv 0 0 1e300\nf 1 2 3\n", ".obj"),
            (
                json.dumps(
                    {"asset": {"version": "2.0"}, "meshes": [{"primitives": [42]}]}
                ).encode(),
                ".gltf",
            ),
            (stl()[:-1], ".stl"),
        ]
        for data, suffix in malformed:
            with self.subTest(suffix=suffix), self.assertRaises(core.GlassError):
                cad.analyze(data, suffix)
        with self.assertRaises(core.GlassError):
            cad.number(10**10000)
        session = self.session()
        with self.assertRaisesRegex(core.GlassError, "unexpected operation fields"):
            self.apply(session, {"op": "scale_mesh", "sx": 2, "dx": 5})
        self.assertEqual(session.path.read_bytes(), stl())

    def test_external_change_conflicts_before_publication(self):
        session = self.session()

        def changed(*args, **kwargs):
            session.path.write_bytes(stl(False))
            return plan({"op": "scale_mesh", "sx": 2})

        self.model.side_effect = changed
        with self.assertRaises(core.GlassConflictError):
            session.apply("Double width")
        self.assertEqual(session.path.read_bytes(), stl(False))
        self.assertEqual(session.journal.list_transactions(), [])


if __name__ == "__main__":
    unittest.main()

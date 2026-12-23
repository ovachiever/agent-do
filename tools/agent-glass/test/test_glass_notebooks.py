"""Notebook files, journals and HTTP are real; model/kernel responses are fixtures."""

import base64
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import glass_core as core  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402
from surfaces import notebooks as nb  # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)


def code(source, key, count=None, outputs=None):
    return {
        "cell_type": "code",
        "id": key,
        "source": source.splitlines(keepends=True),
        "metadata": {},
        "execution_count": count,
        "outputs": outputs or [],
    }


def notebook():
    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {
                "name": "python3",
                "language": "python",
                "display_name": "Python 3",
            },
            "language_info": {"name": "python"},
        },
        "cells": [
            code("%matplotlib inline\nx = 2\n", "a", 1),
            code("y = x + 3\n", "b", 2),
            code(
                "print(y)\n",
                "c",
                3,
                [
                    {
                        "output_type": "display_data",
                        "metadata": {},
                        "data": {
                            "text/plain": ["plot"],
                            "image/png": base64.b64encode(PNG).decode(),
                        },
                    }
                ],
            ),
            {
                "cell_type": "markdown",
                "id": "m",
                "source": ["# Results\n", "A small experiment.\n"],
                "metadata": {},
            },
            {
                "cell_type": "raw",
                "id": "r",
                "source": ["Raw content\n"],
                "metadata": {},
            },
        ],
    }


def reply(edits=None):
    return {
        "action": "edit" if edits else "answer",
        "process": "draft" if edits else "explain",
        "thought": "Reading notebook cells.",
        "summary": "Update cells" if edits else "",
        "edits": edits or [],
        "answer": "" if edits else "Cell 3 uses y from [Cell 2].",
        "mechanics": ""
        if edits
        else "Cell 1 defines x; Cell 2 defines y; Cell 3 prints y.",
        "citations": [] if edits else ["[Cell 2]"],
    }


class NotebookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / "analysis.ipynb"
        self.original = json.dumps(notebook(), indent=1) + "\n"
        self.path.write_text(self.original)
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "history"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
                "AGENT_DO_GLASS_EXECUTE_NOTEBOOK": "0",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        scope = surfaces.temporary_surfaces(
            nb.SURFACE_ADAPTER, include_discovered=False
        )
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.model = Mock(return_value=reply())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self):
        session = sessions.GlassSession(
            core.classify_target(str(self.path)), router=self.router
        )
        self.addCleanup(session.close)
        session.model_router = Mock(return_value=self.router)
        return session

    def apply(self, session, *edits):
        self.model.return_value = reply(list(edits))
        return session.apply("Update these notebook cells", anchor=session.anchor())

    def test_discovery_and_anchor_grammar(self):
        self.assertEqual(core.classify_target(str(self.path)).kind, "notebook")
        for spec, expected in {
            "cell:3": {"cell": 3},
            "c3:out": {"cell": 3, "output": True},
            "cell:5:output": {"cell": 5, "output": True},
            "In[7]": {"execution_count": 7},
            "exec:12": {"execution_count": 12},
            "id:abc-123": {"cell_id": "abc-123"},
            "cells:2-4": {"cell": 2, "end_cell": 4},
        }.items():
            with self.subTest(spec=spec):
                self.assertEqual(nb.parse_anchor(spec), expected)
        for spec in (
            "cell:0",
            "c-1",
            "cells:4-2",
            "cells:0-2",
            "In[-1]",
            "id:",
            "cell:1:bad",
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                nb.parse_anchor(spec)
        pills = core.extract_citations(
            "[Cell 5] [In 12] [Out 12] [Cells 2-6] [Cell 5 Output]"
        )
        self.assertEqual(len(pills), 5)
        self.assertTrue(all(p["kind"] == "notebook_cell" for p in pills))
        self.assertIsNone(nb.extract_citation("invalid", "[Cells 6-2]"))

    def test_parser_context_lineage_and_pictures(self):
        session = self.session()
        context, pictures = session.context(session.anchor("cell:3"), images=True)
        self.assertEqual(pictures, [PNG])
        self.assertEqual([c["index"] for c in context["cells"]], [1, 2, 3])
        self.assertEqual(context["cells"][1]["precedents"], [1])
        self.assertEqual(context["cells"][2]["precedents"], [2])
        self.assertEqual(context["cells"][0]["dependents"], [2])
        self.assertEqual(context["cells"][0]["defines"], ["x"])
        self.assertEqual(context["execution_drift"], [])
        self.assertNotIn(base64.b64encode(PNG).decode(), json.dumps(context))
        self.assertEqual(
            session.context(session.anchor("id:m"))[0]["cells"][0]["cell_type"],
            "markdown",
        )
        self.assertEqual(
            session.context(session.anchor("cell:5"))[0]["cells"][0]["cell_type"], "raw"
        )
        self.assertEqual(session.context(session.anchor("cell:3"), images=False)[1], [])

    def test_python_scopes_mutation_and_magics(self):
        data = notebook()
        data["cells"] = [
            code("import math as m\nx = 3\n", "a", 1),
            code("def f(v):\n    local = v + x\n    return m.sqrt(local)\n", "b", 2),
            code("y = f(2)\n", "c", 3),
            code("x += 1\n", "d", 4),
            code("items = [v for v in range(x)]\n", "e", 5),
        ]
        model = nb.inspect_notebook(data)
        self.assertEqual(model["cells"][1]["defines"], ["f"])
        self.assertEqual(model["cells"][1]["uses"], ["m", "x"])
        self.assertEqual(model["cells"][2]["precedents"], [2])
        self.assertEqual(model["cells"][3]["precedents"], [1])
        self.assertNotIn("v", model["cells"][4]["uses"])
        self.assertEqual(model["cells"][4]["precedents"], [4])
        source = 'text = """hello\n!keep me\n%keep me\n"""\n!ls\nx = 1\n'
        clean = nb.python_source(source)
        self.assertIn("!keep me", clean)
        self.assertIn("%keep me", clean)
        self.assertNotIn("!ls", clean)
        self.assertEqual(nb._names(nb.python_source("%%time\nx = 1\n"))[0], ["x"])
        self.assertEqual(nb._names(nb.python_source("%%bash\necho hi\n")), ([], []))

    def test_drift_unexecuted_definitions_and_tracebacks(self):
        data = notebook()
        data["cells"][0]["execution_count"] = 8
        data["cells"][1]["execution_count"] = None
        data["cells"][2]["outputs"] = [
            {
                "output_type": "error",
                "ename": "ValueError",
                "evalue": "bad",
                "traceback": ["\x1b[31mValueError: bad\x1b[0m"],
            }
        ]
        model = nb.inspect_notebook(data)
        self.assertTrue(model["execution_drift"])
        self.assertEqual(model["errors"][0]["traceback"], "ValueError: bad")
        self.path.write_text(json.dumps(data))
        health = nb.studio_state(self.session())["health"]
        self.assertIn("Out-of-order execution", health)
        self.assertIn("Traceback in Cell 3", health)

    def test_invalid_structure_and_ambiguous_selections(self):
        mutations = [
            lambda d: d.update(nbformat=3),
            lambda d: d.update(nbformat_minor=-1),
            lambda d: d["cells"][1].update(id="a"),
            lambda d: d["cells"][0].pop("id"),
            lambda d: d["cells"][0].update(source=[3]),
            lambda d: d["cells"][0].update(execution_count=True),
            lambda d: d["cells"][3].update(outputs=[]),
        ]
        for mutate in mutations:
            data = notebook()
            mutate(data)
            with self.assertRaises(core.GlassError):
                nb.parse_notebook(json.dumps(data))
        data = notebook()
        data["cells"][1]["execution_count"] = 1
        self.path.write_text(json.dumps(data))
        session = self.session()
        for spec in ("exec:1", "id:absent", "cell:8", "cells:1-9"):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                session.context(session.anchor(spec))

    def test_replace_clears_outputs_syntax_rejection_and_exact_undo(self):
        session = self.session()
        with patch.object(
            nb.subprocess, "run", side_effect=AssertionError("implicit execution")
        ):
            result = self.apply(
                session,
                {"op": "replace_cell", "cell_id": "c", "source": "print(y * 2)\n"},
            )
        updated = json.loads(self.path.read_text())["cells"][2]
        self.assertEqual(updated["outputs"], [])
        self.assertIsNone(updated["execution_count"])
        self.assertEqual(updated["source"], ["print(y * 2)\n"])
        self.assertEqual(result["transaction"]["units"][0]["kind"], "text_file")
        before = self.path.read_bytes()
        with self.assertRaises(core.GlassError):
            self.apply(
                session, {"op": "replace_cell", "cell": 1, "source": "def broken(\n"}
            )
        self.assertEqual(self.path.read_bytes(), before)
        session.undo()
        self.assertEqual(self.path.read_text(), self.original)

    def test_stale_outputs_cannot_be_retained(self):
        with self.assertRaises(core.GlassError):
            self.apply(
                self.session(),
                {
                    "op": "replace_cell",
                    "cell": 3,
                    "source": "print(99)",
                    "clear_outputs": False,
                },
            )
        self.assertEqual(self.path.read_text(), self.original)

    def test_insert_delete_clear_outputs_and_types(self):
        session = self.session()
        self.apply(
            session,
            {"op": "insert_cell", "at": 2, "cell_type": "code", "source": "z = x\n"},
            {"op": "delete_cell", "cell_id": "r"},
            {"op": "clear_outputs", "cells": [4]},
        )
        data = nb.parse_notebook(self.path.read_text())
        self.assertEqual(len(data["cells"]), 5)
        self.assertEqual(data["cells"][1]["source"], ["z = x\n"])
        self.assertEqual(len({c["id"] for c in data["cells"]}), 5)
        self.assertEqual(data["cells"][3]["outputs"], [])
        session.undo()
        self.assertEqual(self.path.read_text(), self.original)
        self.apply(
            session,
            {
                "op": "replace_cell",
                "cell": 3,
                "cell_type": "markdown",
                "source": "A result.\n",
            },
        )
        self.assertNotIn("outputs", json.loads(self.path.read_text())["cells"][2])

    def test_markdown_delta_gate(self):
        session = self.session()
        for source in (
            "This is a result — a useful one.",
            "Let us delve into this tapestry of results.",
        ):
            with self.subTest(source=source), self.assertRaises(core.GlassError):
                self.apply(session, {"op": "replace_cell", "cell": 4, "source": source})
        self.assertEqual(self.path.read_text(), self.original)
        self.apply(
            session,
            {
                "op": "replace_cell",
                "cell": 4,
                "source": "# Results\nThe measured value is five.\n",
            },
        )
        session.undo()
        self.assertEqual(self.path.read_text(), self.original)

    def test_selective_undo_preserves_later_cell_edit(self):
        session = self.session()
        first = self.apply(
            session, {"op": "replace_cell", "cell": 1, "source": "x = 8\n"}
        )
        self.apply(
            session,
            {"op": "replace_cell", "cell": 4, "source": "# Results\nFive samples.\n"},
        )
        session.undo(first["transaction"]["tx_id"])
        data = json.loads(self.path.read_text())
        self.assertEqual(data["cells"][0], notebook()["cells"][0])
        self.assertEqual(data["cells"][3]["source"], ["# Results\n", "Five samples.\n"])

    def test_checkpoints_revert_and_export(self):
        session = self.session()
        self.apply(session, {"op": "replace_cell", "cell": 1, "source": "x = 8\n"})
        edited = self.path.read_bytes()
        checkpoint = session.save_checkpoint("Eight")
        self.apply(session, {"op": "replace_cell", "cell": 1, "source": "x = 12\n"})
        session.revert_to(checkpoint["checkpoint"]["checkpoint_id"])
        self.assertEqual(self.path.read_bytes(), edited)
        exported = self.root / "copy.ipynb"
        session.export_copy(exported)
        self.assertEqual(exported.read_bytes(), edited)
        session.revert_to("original")
        self.assertEqual(self.path.read_text(), self.original)
        original_copy = self.root / "original.ipynb"
        session.export_copy(original_copy, source_id="original")
        self.assertEqual(original_copy.read_text(), self.original)

    def test_stale_plan_and_bad_edit_fields_fail_closed(self):
        session = self.session()
        anchor = session.anchor()
        context, _ = session.context(anchor)
        self.path.write_text(self.original + "\n")
        with self.assertRaises(core.GlassError):
            nb.apply_edits(
                session,
                "",
                anchor,
                context,
                "notebook",
                {"edits": [{"op": "clear_outputs"}]},
            )
        for edit in (
            {"op": "insert_cell", "at": 99, "cell_type": "code", "source": "x=2"},
            {"op": "delete_cell", "cell": 1, "cell_id": "a"},
            {"op": "delete_cell"},
            {"op": "clear_outputs", "cells": [True]},
            {"op": "replace_cell", "cell": 1, "source": 7},
            {"op": "clear_outputs", "extra": True},
        ):
            with self.subTest(edit=edit), self.assertRaises(core.GlassError):
                nb.mutate_notebook(notebook(), [edit])

    def test_execution_opt_in_fails_closed_and_uses_supported_runner(self):
        session = self.session()
        with (
            patch.dict(os.environ, {"AGENT_DO_GLASS_EXECUTE_NOTEBOOK": "1"}),
            patch.object(nb.shutil, "which", return_value=None),
        ):
            with self.assertRaises(core.GlassError):
                self.apply(
                    session, {"op": "replace_cell", "cell": 1, "source": "x = 8\n"}
                )
        self.assertEqual(self.path.read_text(), self.original)
        with (
            patch.dict(os.environ, {"AGENT_DO_GLASS_EXECUTE_NOTEBOOK": "1"}),
            patch.object(nb.shutil, "which", return_value="/bin/jupyter"),
        ):
            with patch.object(
                nb.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)
            ):
                with self.assertRaises(core.GlassError):
                    self.apply(
                        session, {"op": "replace_cell", "cell": 1, "source": "x = 8\n"}
                    )
            self.assertEqual(self.path.read_text(), self.original)

            def execute_fixture(command, **kwargs):
                candidate = Path(command[3])
                self.assertEqual(candidate.parent, self.path.parent)
                data = json.loads(candidate.read_text())
                for i, cell in enumerate(data["cells"], 1):
                    if cell["cell_type"] == "code":
                        cell["execution_count"] = i
                candidate.write_text(json.dumps(data))
                return subprocess.CompletedProcess(command, 0)

            with patch.object(nb.subprocess, "run", side_effect=execute_fixture) as run:
                result = self.apply(
                    session, {"op": "replace_cell", "cell": 1, "source": "x = 8\n"}
                )
                self.assertEqual(run.call_args.args[0][1:3], ["jupyter", "run"])
                self.assertTrue(
                    result["transaction"]["verifications"]["execution"]["executed"]
                )

    def test_safe_studio_html_and_svg_media(self):
        data = notebook()
        data["cells"][2]["outputs"].append(
            {
                "output_type": "display_data",
                "metadata": {},
                "data": {
                    "text/html": '<table onclick="bad()"><tr><td>5</td></tr></table><script>alert(1)</script><img src="https://bad">'
                },
            }
        )
        data["cells"][2]["outputs"].append(
            {
                "output_type": "display_data",
                "metadata": {},
                "data": {
                    "image/svg+xml": '<svg xmlns="http://www.w3.org/2000/svg" onload="bad()"><script>bad()</script><rect width="5" height="5" style="fill: #3f9; stroke-width: 2"/><use href="https://bad"/></svg>'
                },
            }
        )
        data["cells"][3]["source"] = ["<script>bad()</script>"]
        self.path.write_text(json.dumps(data))
        session = self.session()
        state = nb.studio_state(session)
        view = state["view_html"]
        self.assertIn('data-glass-select="cell:3:output"', view)
        self.assertIn("/api/media?cell=3&amp;out=0", view)
        self.assertIn("<table>", view)
        self.assertNotIn("<script>", view)
        self.assertNotIn("onclick=", view)
        self.assertNotIn("https://bad", view)
        svg, mime, _ = nb.studio_media(session, {"cell": "3", "out": "2"})
        self.assertEqual(mime, "image/svg+xml")
        self.assertNotIn(b"script", svg)
        self.assertNotIn(b"onload", svg)
        self.assertNotIn(b"https://bad", svg)
        self.assertIn(b'fill="#3f9"', svg)
        self.assertIn(b'stroke-width="2"', svg)
        self.assertIn("keydown", state["script"])
        self.assertIn("<h1>Results</h1>", nb._markdown_html("# Results\nBody"))
        for query in (
            {"cell": "0", "out": "0"},
            {"cell": "3", "out": "-1"},
            {"cell": "3", "out": "5"},
        ):
            with self.assertRaises(core.GlassError):
                nb.studio_media(session, query)

    def test_crlf_and_compact_notebook_exact_restoration(self):
        for original in (
            self.original.replace("\n", "\r\n"),
            json.dumps(notebook(), separators=(",", ":")),
        ):
            with self.subTest(crlf="\r\n" in original):
                # A new session/history root for each independent baseline.
                with patch.dict(
                    os.environ,
                    {
                        "AGENT_DO_GLASS_HOME": str(
                            self.root / ("crlf" if "\r\n" in original else "compact")
                        )
                    },
                ):
                    self.path.write_bytes(original.encode())
                    session = self.session()
                    self.apply(
                        session, {"op": "replace_cell", "cell": 1, "source": "x = 21\n"}
                    )
                    session.undo()
                    self.assertEqual(self.path.read_bytes(), original.encode())

    def test_non_python_notebook_and_legacy_ids(self):
        data = notebook()
        data["nbformat_minor"] = 4
        data["metadata"]["language_info"]["name"] = "julia"
        for cell in data["cells"]:
            cell.pop("id")
        self.path.write_text(json.dumps(data))
        session = self.session()
        result = self.apply(
            session, {"op": "replace_cell", "cell": 1, "source": "f(x) = 2x\n"}
        )
        self.assertEqual(
            result["transaction"]["verifications"]["python_syntax_checked_cells"], []
        )
        context, _ = session.context(session.anchor())
        self.assertIn("No Python lineage", context["lineage_mode"])
        self.assertTrue(all(not cell["precedents"] for cell in context["cells"]))

    def test_stream_result_jpeg_and_clear_all(self):
        data = notebook()
        jpeg = b"\xff\xd8\xfftest"
        data["cells"][2]["outputs"] = [
            {"output_type": "stream", "name": "stderr", "text": ["warning\n"]},
            {
                "output_type": "execute_result",
                "execution_count": 3,
                "metadata": {},
                "data": {"text/plain": ["5"]},
            },
            {
                "output_type": "display_data",
                "metadata": {},
                "data": {"image/jpeg": base64.b64encode(jpeg).decode()},
            },
        ]
        self.path.write_text(json.dumps(data))
        session = self.session()
        context, _ = session.context(session.anchor("cell:3"))
        self.assertEqual(context["cells"][-1]["outputs"][0]["text"], "warning\n")
        payload, mime, _ = nb.studio_media(session, {"cell": "3", "out": "2"})
        self.assertEqual((payload, mime), (jpeg, "image/jpeg"))
        self.apply(session, {"op": "clear_outputs"})
        self.assertTrue(
            all(
                c.get("execution_count") is None
                for c in json.loads(self.path.read_text())["cells"]
            )
        )

    def test_execution_receipt_requires_actual_executed_cells(self):
        with (
            patch.dict(os.environ, {"AGENT_DO_GLASS_EXECUTE_NOTEBOOK": "1"}),
            patch.object(nb.shutil, "which", return_value="/bin/jupyter"),
            patch.object(
                nb.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
            ),
        ):
            with self.assertRaisesRegex(core.GlassError, "did not run"):
                self.apply(
                    self.session(),
                    {"op": "replace_cell", "cell": 1, "source": "x = 8\n"},
                )
        self.assertEqual(self.path.read_text(), self.original)

    def test_read_only_context_reports_existing_syntax_error(self):
        data = notebook()
        data["cells"][0]["source"] = ["def broken(\n"]
        self.path.write_text(json.dumps(data))
        session = self.session()
        context, _ = session.context(session.anchor())
        self.assertIn("syntax_error", context["cells"][0])
        self.apply(session, {"op": "replace_cell", "cell": 1, "source": "x = 2\n"})
        self.assertNotIn(
            "syntax_error", session.context(session.anchor())[0]["cells"][0]
        )

    def test_http_state_media_interact_apply_and_undo(self):
        session = self.session()
        with surfaces.SurfaceStudioServer(session) as server:
            parsed = urlsplit(server.url)
            connection = http.client.HTTPConnection(
                parsed.hostname, parsed.port, timeout=10
            )
            self.addCleanup(connection.close)

            def request(path, body=None):
                headers = {
                    "X-Glass-Token": server.token,
                    "Content-Type": "application/json",
                }
                connection.request(
                    "POST" if body is not None else "GET",
                    path,
                    json.dumps(body) if body is not None else None,
                    headers,
                )
                response = connection.getresponse()
                payload = response.read()
                self.assertEqual(response.status, 200, payload)
                return payload

            state = json.loads(request("/api/state"))
            self.assertEqual(state["target_kind"], "notebook")
            self.assertEqual(state["surface"]["health"], "In-order")
            self.assertEqual(request("/api/media?cell=3&out=0"), PNG)
            answer = json.loads(
                request("/api/interact", {"prompt": "Explain y", "select": "cell:3"})
            )
            self.assertIn("Cell 2", json.dumps(answer))
            self.model.return_value = reply(
                [{"op": "replace_cell", "cell": 3, "source": "print(y * 2)\n"}]
            )
            result = json.loads(
                request(
                    "/api/interact",
                    {"prompt": "Double the printed value", "select": "cell:3"},
                )
            )
            self.assertIn("transaction", result)
            request("/api/undo", {})
            self.assertEqual(self.path.read_text(), self.original)


if __name__ == "__main__":
    unittest.main()

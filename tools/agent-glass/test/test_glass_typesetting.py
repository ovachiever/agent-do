"""Headless typesetting integration: real files/journal/HTTP, fixture model/compiler."""

import gzip
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import glass_core as core  # noqa: E402
import glass_session as sessions  # noqa: E402
import surfaces  # noqa: E402
from surfaces import typesetting as ts  # noqa: E402
from test_glass_pdf import fixture  # noqa: E402

LATEX = r"""\documentclass{article}
\begin{document}
\section{Introduction}\label{sec:intro}
We measured the response.
\input{sections/methods}
\bibliography{refs}
\end{document}
"""
METHODS = r"""\subsection{Methods}\label{sec:methods}
The model predicts the result.
\begin{equation}\label{eq:loss}
L = \frac{x}{y}
\end{equation}
\begin{table}
Measured values.
\end{table}
\begin{figure}Plot.\end{figure}
\begin{theorem}The result holds.\end{theorem}
"""


def reply(edits=None):
    return {
        "action": "edit" if edits else "answer",
        "process": "draft" if edits else "explain",
        "thought": "Reading the manuscript.",
        "summary": "Updated manuscript" if edits else "",
        "edits": edits or [],
        "answer": "" if edits else "The loss compares x and y [Eq. eq:loss].",
        "mechanics": "" if edits else r"The source uses \frac{x}{y}.",
        "citations": [] if edits else ["[Eq. eq:loss]"],
    }


class TypesettingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / "paper.tex"
        self.path.write_text(LATEX)
        (self.root / "sections").mkdir()
        self.include = self.root / "sections/methods.tex"
        self.include.write_text(METHODS)
        (self.root / "refs.bib").write_text(
            "@article{smith2024, title={A measured response}, year={2024}}\n"
        )
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "history"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
                "AGENT_DO_GLASS_TYPESET_COMPILE": "never",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        scope = surfaces.temporary_surfaces(
            ts.SURFACE_ADAPTER, include_discovered=False
        )
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.model = Mock(return_value=reply())
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self, path=None):
        session = sessions.GlassSession(
            core.classify_target(str(path or self.path)), router=self.router
        )
        self.addCleanup(session.close)
        session.model_router = Mock(return_value=self.router)
        return session

    def edit(
        self,
        session,
        search="We measured",
        replacement="We estimated",
        path="paper.tex",
    ):
        self.model.return_value = reply(
            [
                {
                    "op": "patch_source",
                    "path": path,
                    "search": search,
                    "replacement": replacement,
                }
            ]
        )
        return session.apply("Update the manuscript", anchor=session.anchor())

    def compiler(self, code=0, *, output=True, callback=None):
        def run(command, **kwargs):
            stage = Path(kwargs["cwd"])
            self.assertEqual(stage, stage.resolve())
            self.assertNotEqual(stage, self.root)
            self.assertEqual(kwargs["env"]["openout_any"], "p")
            if command[0] != "typst":
                self.assertIn("-no-shell-escape", command)
                self.assertNotIn("-shell-escape", command)
            self.assertEqual(
                (stage / "sections/methods.tex").read_text(), self.include.read_text()
            )
            if code == 0 and output:
                fixture(
                    stage / "paper.pdf",
                    [
                        [
                            "Updated manuscript",
                            (stage / "paper.tex").read_text().splitlines()[3],
                        ]
                    ],
                )
            if callback:
                callback(stage)
            return SimpleNamespace(
                returncode=code,
                stdout="paper.tex:4: Undefined control sequence" if code else "",
                stderr="",
            )

        return run

    def with_compiler(self, runner):
        os.environ["AGENT_DO_GLASS_TYPESET_COMPILE"] = "auto"
        manager = patch.object(ts, "COMPILER_RUNNER", runner)
        manager.start()
        self.addCleanup(manager.stop)
        # Stable injected pdflatex argv independent of workstation tools.
        discover = patch.object(
            ts,
            "compiler_command",
            side_effect=lambda path, stage: (
                [
                    "typst",
                    "compile",
                    "--root",
                    str(stage),
                    path.name,
                    path.with_suffix(".pdf").name,
                ]
                if path.suffix == ".typ"
                else [
                    "pdflatex",
                    "-no-shell-escape",
                    "-halt-on-error",
                    "-synctex=1",
                    path.name,
                ]
            ),
        )
        discover.start()
        self.addCleanup(discover.stop)

    def test_classification_and_anchor_contract(self):
        for suffix in (".tex", ".ltx", ".typ"):
            self.assertEqual(
                core.classify_target(str(self.path.with_suffix(suffix))).kind,
                "typesetting",
            )
        cases = {
            "sec:Methods": {"section": "Methods"},
            "eq:eq:bayes": {"equation": "eq:bayes"},
            "env:table:1": {"environment": "table", "index": 1},
            "lines:10-20": {"line_start": 10, "line_end": 20},
            "sections/methods.tex:2-4": {
                "path": "sections/methods.tex",
                "line_start": 2,
                "line_end": 4,
            },
            "pdf:2": {"pdf_page": 2},
        }
        for spec, expected in cases.items():
            self.assertEqual(ts.parse_anchor(spec), expected)
        for spec in (
            "lines:0-4",
            "lines:-1-3",
            "lines:4-3",
            "../outside.tex:1-2",
            "a/../b.tex:1-2",
            "/root.tex:1-2",
            "env:table:0",
            "pdf:0",
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                ts.parse_anchor(spec)

    def test_citation_pills(self):
        for token, locator in (
            ("[Eq. 3]", {"equation": "3"}),
            ("[Eq. eq:euler]", {"equation": "eq:euler"}),
            ("[Theorem 2]", {"environment": "theorem", "index": 2}),
            ("[Figure 1]", {"environment": "figure", "index": 1}),
            ("[Lines 20-45]", {"line_start": 20, "line_end": 45}),
            ("[Cite: smith2024]", {"citation": "smith2024"}),
        ):
            pill = ts.extract_citation(token, token)
            self.assertEqual(pill.kind, "typeset_span")
            self.assertEqual(pill.locator, locator)
        self.assertIsNone(ts.extract_citation("bad", "[Eq.]"))

    def test_multifile_index_and_selection(self):
        session = self.session()
        context, pictures = ts.build_context(session, session.anchor("eq:eq:loss"))
        self.assertEqual(
            context["source_files"], ["paper.tex", "sections/methods.tex", "refs.bib"]
        )
        self.assertEqual(
            [b["title"] for b in context["outline"]], ["Introduction", "Methods"]
        )
        self.assertEqual(context["selection"][0]["path"], "sections/methods.tex")
        self.assertEqual(context["selection"][0]["line_start"], 3)
        self.assertEqual(context["bibliography"][0]["key"], "smith2024")
        self.assertEqual(pictures, [])
        for spec in ("sec:sec:methods", "env:table:1", "sections/methods.tex:2-4"):
            self.assertTrue(
                ts.build_context(session, session.anchor(spec))[0]["selection"]
            )
        with self.assertRaises(core.GlassError):
            ts.build_context(session, session.anchor("lines:1-500"))

    def test_typst_nested_include_import_math_and_bibliography(self):
        path = self.root / "paper.typ"
        path.write_text(
            '= Introduction <intro>\n#include "sections/methods.typ"\n#bibliography("refs.bib")\n'
        )
        (self.root / "sections/methods.typ").write_text(
            '== Methods <methods>\n#import "helpers.typ": *\n$ x / y $ <loss>\n#figure(table([A], [B])) <values>\n'
        )
        (self.root / "sections/helpers.typ").write_text("#let count = 3\n")
        session = self.session(path)
        ctx, _ = ts.build_context(session, session.anchor("eq:loss"))
        self.assertIn("sections/helpers.typ", ctx["source_files"])
        self.assertEqual(ctx["selection"][0]["line_start"], 3)
        self.assertEqual(
            [b["kind"] for b in ctx["blocks"]],
            ["section", "section", "equation", "figure", "table"],
        )
        self.assertEqual(ctx["bibliography"][0]["key"], "smith2024")

    def test_escape_symlink_cycle_and_missing_dependency_rejected(self):
        outside = self.root.parent / (self.root.name + "-outside.tex")
        outside.write_text("External source")
        self.addCleanup(outside.unlink)
        (self.root / "escaped.tex").symlink_to(outside)
        for reference in ("../outside.tex", "escaped.tex", "missing.tex", "paper.tex"):
            self.path.write_text(r"\input{" + reference + "}")
            with self.subTest(reference=reference), self.assertRaises(core.GlassError):
                ts.project(self.path)

    def test_comments_and_raw_blocks_do_not_add_dependencies(self):
        self.path.write_text(
            LATEX
            + "\n% \\input{../outside}\n\\verb|\\input{../outside}|\n\\begin{verbatim}\n\\input{../outside}\n\\end{verbatim}\n"
        )
        sources, _ = ts.project(self.path)
        self.assertEqual(len(sources), 3)
        self.assertEqual(ts.structure(r"\verb|{%| \{ok\} % {"), [])
        ts.structure('```typ\n{ $ [\n```\n/* [ /* $ */ ] */\n"text { $"\n$ x $', True)

    def test_structural_errors_fail_with_source_line(self):
        invalid = (
            (r"text {", False),
            (r"\begin{align}x\end{equation}", False),
            (r"\[x", False),
            (r"\(x\]", False),
            ("#let a = [x)", True),
            ("$ x", True),
        )
        for text, typst in invalid:
            with self.subTest(text=text), self.assertRaisesRegex(
                core.GlassError, "bad:1"
            ):
                ts.structure(text, typst, path="bad")

    def test_valid_math_is_not_prose(self):
        session = self.session()
        result = self.edit(
            session,
            r"L = \frac{x}{y}",
            r"L = \frac{\leverage{x}}{y} + \delve{z}",
            "sections/methods.tex",
        )
        self.assertTrue(result["transaction"]["verifications"]["prose_delta"])

    def test_deai_rejects_new_prose_and_em_dash_without_mutation(self):
        session = self.session()
        for prose in (
            "We delve into a rich tapestry of findings",
            "We measured—carefully",
            r"\textbf{We delve into a rich tapestry of findings}",
        ):
            with self.subTest(prose=prose), self.assertRaisesRegex(
                core.GlassError, "deai"
            ):
                self.edit(session, replacement=prose)
            self.assertEqual(self.path.read_text(), LATEX)
            self.assertEqual(session.journal.list_transactions(), [])

    def test_structural_failure_never_calls_compiler(self):
        runner = Mock(side_effect=AssertionError("must not compile"))
        self.with_compiler(runner)
        with self.assertRaises(core.GlassError):
            self.edit(self.session(), replacement="We measured {")
        runner.assert_not_called()
        self.assertEqual(self.path.read_text(), LATEX)

    def test_patch_targets_and_uniqueness(self):
        session = self.session()
        for path, search in (
            ("../outside.tex", "We measured"),
            ("unknown.tex", "We measured"),
            ("paper.tex", ""),
            ("paper.tex", "\\"),
        ):
            with self.subTest(path=path, search=search), self.assertRaises(
                core.GlassError
            ):
                self.edit(session, search=search, path=path)
        self.assertEqual(self.path.read_text(), LATEX)

    def test_dependency_change_between_planning_and_apply_rejected(self):
        session = self.session()
        context, _ = ts.build_context(session, session.anchor())
        self.include.write_text(METHODS + "Changed externally.\n")
        with self.assertRaises(core.GlassConflictError):
            ts.apply_edits(
                session,
                "",
                session.anchor(),
                context,
                "typesetting",
                reply(
                    [
                        {
                            "op": "patch_source",
                            "path": "paper.tex",
                            "search": "We measured",
                            "replacement": "We estimated",
                        }
                    ]
                ),
            )
        self.assertEqual(self.path.read_text(), LATEX)

    def test_compile_success_atomic_undo_checkpoint_and_export(self):
        fixture(self.path.with_suffix(".pdf"), [["Original manuscript"]])
        original_pdf = self.path.with_suffix(".pdf").read_bytes()
        runner = Mock(side_effect=self.compiler())
        self.with_compiler(runner)
        session = self.session()
        result = self.edit(session)
        tx = result["transaction"]
        self.assertEqual(
            [u["kind"] for u in tx["units"]], ["text_file", "binary_artifact"]
        )
        self.assertEqual(tx["verifications"]["compiler"]["status"], "passed")
        self.assertTrue(tx["verifications"]["pdf_updated"])
        self.assertNotEqual(self.path.with_suffix(".pdf").read_bytes(), original_pdf)
        checkpoint = session.save_checkpoint("Updated")
        export = self.root / "copy.tex"
        session.export_copy(export)
        self.assertEqual(export.read_bytes(), self.path.read_bytes())
        session.undo(tx["tx_id"])
        self.assertEqual(self.path.read_text(), LATEX)
        self.assertEqual(self.path.with_suffix(".pdf").read_bytes(), original_pdf)
        session.revert_to(checkpoint["checkpoint"]["checkpoint_id"])
        self.assertIn("We estimated", self.path.read_text())
        session.revert_to("original")
        self.assertEqual(self.path.read_text(), LATEX)
        self.assertEqual(self.path.with_suffix(".pdf").read_bytes(), original_pdf)
        runner.assert_called_once()

    def test_nonzero_compiler_result_keeps_source_and_pdf_untouched(self):
        fixture(self.path.with_suffix(".pdf"), [["Original"]])
        original_pdf = self.path.with_suffix(".pdf").read_bytes()
        self.with_compiler(self.compiler(1))
        session = self.session()
        with self.assertRaisesRegex(core.GlassError, "paper.tex:4: Undefined"):
            self.edit(session)
        self.assertEqual(self.path.read_text(), LATEX)
        self.assertEqual(self.path.with_suffix(".pdf").read_bytes(), original_pdf)
        self.assertEqual(session.journal.list_transactions(), [])

    def test_missing_pdf_output_rejects_zero_exit(self):
        self.with_compiler(self.compiler(output=False))
        with self.assertRaisesRegex(core.GlassError, "without producing"):
            self.edit(self.session())
        self.assertEqual(self.path.read_text(), LATEX)

    def test_compiler_race_on_unedited_dependency_rejects_publication(self):
        self.with_compiler(
            self.compiler(
                callback=lambda stage: self.include.write_text(
                    METHODS + "Concurrent change.\n"
                )
            )
        )
        with self.assertRaises(core.GlassConflictError):
            self.edit(self.session())
        self.assertEqual(self.path.read_text(), LATEX)

    def test_compile_source_only_keeps_verified_output_ephemeral(self):
        self.with_compiler(self.compiler())
        result = self.edit(self.session())
        self.assertEqual(
            result["transaction"]["verifications"]["compiler"]["status"], "passed"
        )
        self.assertFalse(result["transaction"]["verifications"]["pdf_updated"])
        self.assertFalse(self.path.with_suffix(".pdf").exists())

    def test_tracked_pdf_cannot_bypass_compile_gate(self):
        fixture(self.path.with_suffix(".pdf"), [["Original"]])
        session = self.session()
        with self.assertRaisesRegex(core.GlassError, "compile=never"):
            self.edit(session)
        os.environ["AGENT_DO_GLASS_TYPESET_COMPILE"] = "auto"
        with patch.object(
            ts, "compiler_command", return_value=None
        ), self.assertRaisesRegex(core.GlassError, "No typesetting compiler"):
            self.edit(session)

    def test_engine_flags_and_typst_root(self):
        with patch.object(ts.shutil, "which", side_effect=lambda name: "/bin/" + name):
            tex = ts.compiler_command(self.path, self.root)
            typ = ts.compiler_command(self.path.with_suffix(".typ"), self.root)
        self.assertIn("-no-shell-escape", tex)
        self.assertIn("-norc", tex)
        self.assertEqual(typ[1:4], ["compile", "--root", str(self.root)])
        self.assertNotIn("-no-shell-escape", typ)

    def test_synctex_gzip_mapping_and_pdf_selection(self):
        fixture(self.path.with_suffix(".pdf"), [["First"], ["Second"]])
        mapping = f"SyncTeX Version:1\nInput:1:{self.path}\nInput:2:sections/methods.tex\nInput:3:/usr/share/texmf/article.cls\nContent:\n{{1\n[1,4:0,0:0,0,0\n}}\n{{2\nh2,3:0,0:0\nh2,3:0,1:0\nh3,1:0,0:0\n}}\n"
        self.path.with_suffix(".synctex.gz").write_bytes(
            gzip.compress(mapping.encode())
        )
        session = self.session()
        ctx, _ = ts.build_context(session, session.anchor("pdf:2"))
        self.assertEqual(ctx["pdf"]["page_count"], 2)
        self.assertEqual(len(ctx["synctex"]), 2)
        self.assertEqual(ctx["selection"][0]["path"], "sections/methods.tex")
        self.assertEqual(ctx["selection"][0]["line_start"], 3)
        self.assertEqual(ctx["synctex"][0]["pdf_page"], 1)

    def test_pdf_images_use_canonical_renderer(self):
        fixture(self.path.with_suffix(".pdf"), [["First"]])
        import glass_pdf

        def render(path, page, output):
            output.write_bytes(b"PNG fixture")

        with patch.object(glass_pdf, "render_pdf_page", side_effect=render) as renderer:
            _, pictures = ts.build_context(
                self.session(), self.session().anchor(), images=True
            )
        self.assertEqual(pictures, [b"PNG fixture"])
        renderer.assert_called_once()

    def test_selective_source_undo_preserves_later_independent_edit(self):
        session = self.session()
        first = self.edit(session)["transaction"]["tx_id"]
        self.edit(
            session, "The model predicts", "The model estimates", "sections/methods.tex"
        )
        session.undo(first)
        self.assertEqual(self.path.read_text(), LATEX)
        self.assertIn("The model estimates", self.include.read_text())

    def test_studio_escapes_manuscript_and_uses_split_pdf(self):
        self.path.write_text(
            LATEX.replace("We measured", '<script>alert("x")</script> We measured')
        )
        session = self.session()
        html = ts.studio_state(session)["view_html"]
        self.assertNotIn("<script>alert(", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('data-glass-select="eq:eq:loss"', html)
        self.assertIn('data-glass-select="lines:4-4"', html)
        self.assertIn('data-glass-select="sections/methods.tex:3-5"', html)
        fixture(self.path.with_suffix(".pdf"), [["Original"]])
        self.assertIn("/api/media?kind=pdf", ts.studio_state(session)["view_html"])
        self.assertIsNone(ts.studio_media(session, {"kind": "source"}))

    def test_http_state_media_interact_undo_and_token(self):
        fixture(self.path.with_suffix(".pdf"), [["Original"]])
        self.with_compiler(self.compiler())
        session = self.session()
        with surfaces.SurfaceStudioServer(session) as server:
            address = urlsplit(server.url)
            connection = http.client.HTTPConnection(
                address.hostname, address.port, timeout=20
            )
            self.addCleanup(connection.close)
            headers = {
                "Content-Type": "application/json",
                "X-Glass-Token": server.token,
            }

            def request(method, path, body=None, custom=None):
                connection.request(
                    method,
                    path,
                    json.dumps(body) if body is not None else None,
                    custom or headers,
                )
                response = connection.getresponse()
                payload = response.read()
                self.assertEqual(response.status, 200, payload)
                return payload

            state = json.loads(request("GET", "/api/state"))
            self.assertEqual(state["target_kind"], "typesetting")
            self.assertTrue(request("GET", "/api/media?kind=pdf").startswith(b"%PDF"))
            request(
                "POST",
                "/api/interact",
                {"prompt": "Explain the equation", "select": "eq:eq:loss"},
            )
            self.model.return_value = reply(
                [
                    {
                        "op": "patch_source",
                        "path": "paper.tex",
                        "search": "We measured",
                        "replacement": "We estimated",
                    }
                ]
            )
            request("POST", "/api/interact", {"prompt": "Change the description"})
            self.assertIn("We estimated", self.path.read_text())
            request("POST", "/api/undo", {})
            self.assertEqual(self.path.read_text(), LATEX)
            connection.request(
                "POST", "/api/undo", "{}", {"Content-Type": "application/json"}
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 403)
            response.read()

    def test_synctex_refresh_and_undo_are_atomic_with_source_and_pdf(self):
        fixture(self.path.with_suffix(".pdf"), [["Original"]])
        sync = self.path.with_suffix(".synctex.gz")
        old = gzip.compress(b"Input:1:paper.tex\n{1\nh1,4:0,0:0\n}\n")
        sync.write_bytes(old)

        def mapping(stage):
            (stage / "paper.synctex.gz").write_bytes(
                gzip.compress(
                    f"Input:1:{stage}/paper.tex\n{{1\nh1,5:0,0:0\n}}\n".encode()
                )
            )

        self.with_compiler(self.compiler(callback=mapping))
        session = self.session()
        tx = self.edit(session, replacement="We estimated\nthe extent of")[
            "transaction"
        ]
        self.assertEqual(len(tx["units"]), 3)
        self.assertEqual(ts.synctex(self.path)[0]["line"], 5)
        self.assertNotIn(b"glass-typeset-compile-", gzip.decompress(sync.read_bytes()))
        session.undo(tx["tx_id"])
        self.assertEqual(sync.read_bytes(), old)
        self.assertEqual(ts.synctex(self.path)[0]["line"], 4)

    def test_stale_synctex_prevents_publication(self):
        self.path.with_suffix(".synctex").write_text(
            "Input:1:paper.tex\n{1\nh1,4:0,0:0\n}\n"
        )
        self.with_compiler(self.compiler())
        with self.assertRaisesRegex(core.GlassError, "refresh.*SyncTeX"):
            self.edit(self.session())
        self.assertEqual(self.path.read_text(), LATEX)

    def test_timeout_and_zero_exit_error_log_prevent_publication(self):
        runner = Mock(side_effect=subprocess.TimeoutExpired("pdflatex", 120))
        self.with_compiler(runner)
        session = self.session()
        with self.assertRaisesRegex(core.GlassError, "compilation failed"):
            self.edit(session)
        runner.side_effect = self.compiler(
            callback=lambda stage: (stage / "paper.log").write_text(
                "! Undefined control sequence.\nl.4 \\wrong\n"
            )
        )
        with self.assertRaisesRegex(core.GlassError, "l.4"):
            self.edit(session)
        self.assertEqual(self.path.read_text(), LATEX)

    def test_missing_engine_auto_is_explicit_and_always_refuses(self):
        session = self.session()
        os.environ["AGENT_DO_GLASS_TYPESET_COMPILE"] = "always"
        with patch.object(ts, "compiler_command", return_value=None):
            with self.assertRaisesRegex(core.GlassError, "No typesetting compiler"):
                self.edit(session)
            os.environ["AGENT_DO_GLASS_TYPESET_COMPILE"] = "auto"
            tx = self.edit(session)["transaction"]
        self.assertEqual(tx["verifications"]["compiler"]["status"], "not_run")
        self.assertIn("structural gate only", tx["verifications"]["compiler"]["reason"])

    def test_multifile_transaction_and_checkpoint_restore_both_sources(self):
        session = self.session()
        self.model.return_value = reply(
            [
                {
                    "op": "patch_source",
                    "path": "paper.tex",
                    "search": "We measured",
                    "replacement": "We estimated",
                },
                {
                    "op": "patch_source",
                    "path": "sections/methods.tex",
                    "search": "The model predicts",
                    "replacement": "The model estimates",
                },
            ]
        )
        tx = session.apply("Update both descriptions")["transaction"]
        self.assertEqual(len(tx["units"]), 2)
        session.save_checkpoint("Both sources")
        session.revert_to("original")
        self.assertEqual(self.path.read_text(), LATEX)
        self.assertEqual(self.include.read_text(), METHODS)

    def test_snapshot_undo_refuses_external_change_in_unedited_dependency(self):
        fixture(self.path.with_suffix(".pdf"), [["Original"]])
        self.with_compiler(self.compiler())
        session = self.session()
        self.edit(session)
        self.include.write_text(METHODS + "External changes.\n")
        with self.assertRaisesRegex(core.GlassConflictError, "outside the journal"):
            session.undo()
        self.assertIn("We estimated", self.path.read_text())

    def test_typst_patch_compile_and_prose_gate(self):
        path = self.root / "paper.typ"
        path.write_text("= Introduction\nThe sample is measured.\n$ x / y $ <loss>\n")
        session = self.session(path)
        self.edit(session, "x / y", "frac(x, y)", "paper.typ")
        with self.assertRaisesRegex(core.GlassError, "deai"):
            self.edit(
                session, "The sample is measured.", "The sample—measured.", "paper.typ"
            )
        with self.assertRaises(core.GlassError):
            self.edit(session, "frac(x, y)", "frac(x, y", "paper.typ")
        self.with_compiler(
            lambda command, **kwargs: (
                fixture(Path(kwargs["cwd"]) / "paper.pdf", [["Typst candidate"]])
                or SimpleNamespace(returncode=0, stdout="", stderr="")
            )
        )
        tx = self.edit(
            session, "The sample is measured.", "The sample is recorded.", "paper.typ"
        )["transaction"]
        self.assertEqual(tx["verifications"]["compiler"]["engine"], "typst")
        self.assertFalse(path.with_suffix(".pdf").exists())

    def test_real_renderer_returns_pdf_page_image_without_app_launch(self):
        fixture(self.path.with_suffix(".pdf"), [["Render candidate"]])
        session = self.session()
        context, pictures = ts.build_context(
            session, session.anchor("pdf:1"), images=True
        )
        self.assertEqual(context["pdf"]["page_count"], 1)
        self.assertEqual(len(pictures), 1)
        self.assertTrue(pictures[0].startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()

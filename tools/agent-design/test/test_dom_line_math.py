"""Real browser DOM line-box, orphan, clipping, control-alignment, and overflow tests via agent-do browse."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
import uuid

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
from design_browser import Browser


class DomLineMathBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        (TOOL.parents[1] / ".dev").mkdir(exist_ok=True)
        cls.directory = tempfile.TemporaryDirectory(
            prefix="design-line-math-", dir=TOOL.parents[1] / ".dev"
        )
        cls.browser = Browser()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.directory.cleanup()

    def audit(
        self,
        body: str,
        css: str = "",
        width: int = 800,
        height: int = 600,
        config: dict | None = None,
    ) -> dict:
        page = Path(self.directory.name) / (uuid.uuid4().hex + ".html")
        page.write_text(
            '<!doctype html><meta charset="utf-8"><style>'
            "body{margin:20px;font:20px/30px monospace}*{box-sizing:border-box}"
            + css
            + "</style>"
            + body,
            encoding="utf-8",
        )
        return self.browser.measure_dom_lines(
            page.as_uri(), (width, height), config or {}
        )

    def test_inline_text_boundaries_and_actual_viewport(self) -> None:
        result = self.audit("<p>All <em>six</em> at once.</p>")
        self.assertEqual(result["viewport"]["width"], 800)
        self.assertEqual(result["text"]["rendered"].strip(), "All six at once.")
        self.assertTrue(result["clean"], result["findings"])

    def test_orphan_across_nested_inline_nodes(self) -> None:
        result = self.audit('<p style="width:9ch">one two <em>three</em></p>')
        self.assertTrue(result["findings"]["orphans"])
        self.assertEqual(result["findings"]["orphans"][0]["last_word"], "three")

    def test_inline_span_does_not_split_layout_analysis(self) -> None:
        result = self.audit(
            '<p style="width:9ch">one two <span class="metric">three</span></p>'
        )
        self.assertEqual(result["findings"]["orphans"][0]["last_word"], "three")

    def test_protected_long_label_has_no_character_exemption(self) -> None:
        label = "An explicitly protected caption with far more than sixty characters in this fixture"
        result = self.audit(
            '<label style="display:block;width:24ch">' + label + "</label>"
        )
        self.assertTrue(result["findings"]["phrase_wraps"])
        self.assertGreater(len(result["findings"]["phrase_wraps"][0]["text"]), 60)

    def test_duplicates_include_short_sentences_and_inline_text(self) -> None:
        result = self.audit("<p>You <em>decide.</em></p><p>You decide.</p>")
        self.assertEqual(result["findings"]["duplicates"][0]["count"], 2)

    def test_control_alignment_threshold_scales_with_type(self) -> None:
        body = '<div class="pair"><p>Reference text<br>Second line<br>Third line<br>Fourth line</p><div><button>Open</button></div></div>'
        css = ".pair{display:grid;grid-template-columns:1fr 1fr;align-items:start}.pair p{margin:0}button{font:inherit}"
        result = self.audit(body, css)
        finding = result["findings"]["floating_controls"][0]
        self.assertEqual(finding["tolerance_px"], 30)
        self.assertIn("line-height", finding["threshold_source"])
        centered = self.audit(body, css + ".pair{align-items:center}")
        self.assertFalse(centered["findings"]["floating_controls"])

    def test_explicit_top_alignment_is_measured_against_top(self) -> None:
        body = '<div id="pair"><p>Reference<br>Second line<br>Third line</p><button>Open</button></div>'
        result = self.audit(
            body,
            "#pair{display:flex;align-items:start;gap:2em}p{margin:0}button{font:inherit}",
            config={
                "alignments": [
                    {"selector": "#pair", "mode": "top", "source": "fixture brief"}
                ]
            },
        )
        self.assertFalse(result["findings"]["floating_controls"])

    def test_svg_caption_clipped_by_viewbox(self) -> None:
        result = self.audit(
            '<svg width="100" height="50" viewBox="0 0 100 50" style="overflow:hidden"><text x="80" y="25">Clipped caption</text></svg>'
        )
        self.assertTrue(result["findings"]["clipped_text"])
        self.assertGreater(result["coverage"]["svg_text_runs"], 0)

    def test_svg_rectangular_clip_path_is_measured(self) -> None:
        result = self.audit(
            '<svg width="400" height="80"><defs><clipPath id="clip"><rect width="80" height="60"/></clipPath></defs>'
            '<g clip-path="url(#clip)"><text x="20" y="30">Long clipped caption</text></g></svg>'
        )
        self.assertTrue(result["findings"]["clipped_text"])
        self.assertTrue(
            any(
                "clipPath" in f["clipped_by"]
                for f in result["findings"]["clipped_text"]
            )
        )

    def test_hidden_overflow_cannot_make_text_pass(self) -> None:
        result = self.audit(
            '<div style="width:80px;overflow:hidden;white-space:nowrap">A long hidden caption.</div>'
        )
        self.assertTrue(result["findings"]["clipped_text"])
        self.assertTrue(result["findings"]["overflow"])

    def test_document_horizontal_overflow(self) -> None:
        result = self.audit('<div style="width:2000px">Visible text.</div>')
        self.assertTrue(result["findings"]["overflow"])

    def test_closed_details_only_measure_the_first_summary(self) -> None:
        result = self.audit(
            '<details id="closed"><summary><span>Visible summary</span></summary>'
            '<p style="width:9ch">one two three</p>'
            '<div style="height:10px;overflow:hidden">Hidden caption</div>'
            "<summary>Hidden second summary</summary></details>"
        )
        self.assertEqual(result["text"]["rendered"].strip(), "Visible summary")
        self.assertTrue(result["clean"], result["findings"])
        self.assertFalse(
            self.browser.evaluate('document.querySelector("details").open')
        )

    def test_scrollable_text_below_the_fold_is_not_clipped_by_the_shell(self) -> None:
        body = (
            '<div id="shell"><main id="scroll"><p>First visible row.</p>'
            + "".join("<p>Reachable row " + str(i) + ".</p>" for i in range(30))
            + "</main></div>"
        )
        for overflow in ("hidden", "clip"):
            with self.subTest(overflow=overflow):
                result = self.audit(
                    body,
                    "#shell{height:150px;overflow:"
                    + overflow
                    + ";border:5px solid}#scroll{height:100%;overflow:auto}p{margin:0}",
                )
                self.assertIn("Reachable row 29.", result["text"]["rendered"])
                self.assertFalse(result["findings"]["clipped_text"], result["findings"])
                self.assertFalse(result["findings"]["overflow"], result["findings"])
                self.assertTrue(result["clean"], result["findings"])

    def test_rtl_horizontal_scroll_reachability(self) -> None:
        result = self.audit(
            '<div id="shell"><div id="scroll"><p>Reachable horizontal caption.</p></div></div>',
            "#shell{margin-left:400px;width:160px;overflow:hidden}#scroll{direction:rtl;width:100%;overflow:auto}p{margin:0;white-space:nowrap}",
        )
        self.assertFalse(result["findings"]["clipped_text"], result["findings"])

    def test_declared_clamp_with_related_control_is_accepted_without_clicking(
        self,
    ) -> None:
        result = self.audit(
            '<div id="excerpt" data-polish-clamp>one two<br>three</div>'
            '<button id="expand" aria-expanded="false" aria-controls="excerpt" '
            "onclick=\"throw new Error('must not click')\">Read more</button>",
            "#excerpt{height:30px;overflow:hidden}button{font:inherit}",
        )
        self.assertTrue(result["clean"], result["findings"])
        self.assertEqual(
            result["coverage"]["intentional_clamps"][0]["selector"], "#excerpt"
        )
        self.assertEqual(
            result["coverage"]["intentional_clamps"][0]["control"], "#expand"
        )

    def test_canvas_pseudo_elements_and_ignored_hud_do_not_poison_clean(self) -> None:
        body = (
            "<p>Clean human typography.</p>"
            '<canvas width="200" height="100"></canvas>'
            '<div data-agent-do-ignore style="position:fixed;inset:0;pointer-events:none">'
            '<p style="width:6ch">one two three</p>'
            '<div style="width:40px;overflow:hidden;white-space:nowrap">Clipped internal HUD pill</div>'
            "</div>"
        )
        result = self.audit(body, 'p::after{content:" —"}')
        self.assertTrue(result["complete"])
        self.assertTrue(result["clean"], result["findings"])
        self.assertEqual(result["text"]["rendered"].strip(), "Clean human typography.")


if __name__ == "__main__":
    unittest.main()

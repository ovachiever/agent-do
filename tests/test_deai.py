#!/usr/bin/env python3
"""Focused offline tests for the prose engine, evidence gate, and public CLI."""
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "agent-deai"))
import deai
import extract
import guard


class DeaiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, cls.packs = deai.load()

    def lint(self, text, register="all"):
        return deai.lint_text(text, self.catalog, deai.pack_for(self.packs, register))

    def ids(self, text, register="all"):
        return {f["rule"] for f in self.lint(text, register)["findings"]}

    def cli(self, *args, stdin=None):
        with tempfile.TemporaryDirectory() as home:
            return subprocess.run([str(ROOT / "agent-do"), "deai", *args], input=stdin,
                                  text=True, capture_output=True, check=False,
                                  env={**os.environ, "AGENT_DO_HOME": home})

    def test_complete_migration_and_lexicon_receipt(self):
        self.assertEqual([sum(r["tier"] == t for r in self.catalog["rules"]) for t in (1, 2, 3)], [270, 80, 20])
        source = ROOT / "tools/agent-deai/ai-speak-lexicon.md"
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),
                         self.catalog["provenance"]["files"]["voice/ai-speak-lexicon.md"])
        self.assertEqual(self.catalog["measurements"]["human-2026-09-08"]["words"], 110977)
        self.assertEqual(self.catalog["measurements"]["reference-human-2026-09-11"]["words"], 120102)

    def test_default_permits_literal_technical_words_and_instructions(self):
        text = ("The architecture uses structural typing and robust regression. "
                "Unpack the archive. An underscore separates names. Ensure the check passes.\n"
                "- **Inputs**: red, green, and blue\nThe adapter acts as a bridge.")
        for register in ("default", "product-answer"):
            with self.subTest(register=register):
                self.assertTrue(self.lint(text, register)["clean"])
        self.assertTrue({"architecture", "structural", "robust", "unpack", "underscore"} <= self.ids(text))

    def test_email_allows_technical_terms_and_scheduling(self):
        self.assertTrue(self.lint("Please review the robust architecture from Monday to Friday. Let me know.", "email")["clean"])

    def test_high_signal_prose_still_flags_in_every_pack(self):
        for register in deai.REGISTERS:
            with self.subTest(register=register):
                self.assertTrue({"delve", "tapestry", "worth-noting"} <= self.ids(
                    "We delve into a tapestry. It is worth noting the result.", register))

    def test_dogfood_forms_flag_in_every_register(self):
        forms = ("dogfood", "dogfoods", "dogfooded", "dogfooding",
                 "dog-food", "dog-foods", "dog-fooded", "dog-fooding")
        for register in deai.REGISTERS:
            for form in forms:
                for text in (form, form.upper(), form.title()):
                    with self.subTest(register=register, text=text):
                        result = self.lint(text, register)
                        self.assertFalse(result["clean"])
                        self.assertEqual({f["rule"] for f in result["findings"]}, {"dogfood"})
                        self.assertEqual(result["findings"][0]["tier"], 1)

    def test_dogfood_literal_words_and_substrings_pass_cleanly(self):
        for register in deai.REGISTERS:
            for text in ("We picked up a bag of dog food on the way home.",
                         "predogfood dogfoodstuff dogfoodingly predog-fooded dog-foodstuff"):
                with self.subTest(register=register, text=text):
                    result = self.lint(text, register)
                    self.assertTrue(result["clean"])
                    self.assertEqual(result["findings"], [])

    def test_dogfood_reasoned_waiver_is_visible_in_every_register(self):
        reason = "quoting internal engineering postmortem"
        text = f"<!-- deai-allow dogfood: {reason} -->\nWe dogfooded it.\n"
        for register in deai.REGISTERS:
            with self.subTest(register=register):
                result = self.lint(text, register)
                self.assertTrue(result["clean"])
                self.assertEqual(result["findings"], [])
                self.assertNotIn("refused_waivers", result)
                self.assertEqual(len(result["waivers"]), 1)
                waiver = result["waivers"][0]
                self.assertEqual(waiver["rule"], "dogfood")
                self.assertEqual(waiver["reason"], reason)
                self.assertEqual(waiver["scope"], "line")
                self.assertEqual(waiver["waived_occurrences"], 1)

    def test_clean_sheet_forms_flag_in_every_register(self):
        flagged = (
            "We built a clean-sheet replacement.",
            "Clean-Sheet Systems Architect",
            "He redrew the problem on a clean sheet.",
            "Starting from a clean sheet changed the layout.",
            "Begin with a clean sheet before coding.",
        )
        for register in deai.REGISTERS:
            for text in flagged:
                with self.subTest(register=register, text=text):
                    result = self.lint(text, register)
                    self.assertFalse(result["clean"])
                    self.assertEqual({f["rule"] for f in result["findings"]}, {"clean-sheet"})
                    self.assertEqual(result["findings"][0]["tier"], 1)

    def test_temporal_staging_rules_are_tier_one_without_pack_exemptions(self):
        expected = {
            "faux-mundane-weekday": "faux-mundane weekday staging",
            "nocturnal-clock-cliche": "nocturnal 2/3 a.m. clock staging",
        }
        rules = {r["id"]: r for r in self.catalog["rules"]}
        for rule_id, label in expected.items():
            self.assertEqual(rules[rule_id]["tier"], 1)
            self.assertEqual(rules[rule_id]["label"], label)
            for register in deai.REGISTERS:
                with self.subTest(rule=rule_id, register=register):
                    exempted = {r for entry in self.packs[register]["whitelist"]
                                for r in entry["rules"]}
                    self.assertNotIn(rule_id, exempted)

    def test_faux_mundane_weekday_staging_flags_all_days_and_registers(self):
        days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        forms = (
            "on a {day} morning", "on a {day} afternoon", "on a {day} evening",
            "on a {day} night", "on a {day}", "it's a {day} morning",
            "it’s a {day} morning", "its a {day} morning", "was a {day} afternoon",
            "for a {day}", "by a {day}", "until a {day}", "during a {day}",
            "A {day} morning", "She waited. A {day} afternoon",
            "some {day}", "any given {day}", "any given {day} nights",
            "a random {day}", "an ordinary {day} morning", "a rainy {day} evening",
            "some quiet {day}", "any typical {day}", "one unremarkable {day}",
            "that grey {day}", "this arbitrary {day}", "ordinary {day}s",
            "your {day}-morning self", "{day}-afternoon", "{day}-evening", "{day}-night",
            "the {day} morning test", "the {day} afternoon reality",
            "the {day} evening feeling", "the {day} night problem",
        )
        for register in deai.REGISTERS:
            for day in days:
                for form in forms:
                    text = form.format(day=day)
                    for variant in (text, text.upper(), text.lower()):
                        with self.subTest(register=register, text=variant):
                            result = self.lint(variant, register)
                            self.assertFalse(result["clean"])
                            finding = next(f for f in result["findings"]
                                           if f["rule"] == "faux-mundane-weekday")
                            self.assertEqual(finding["tier"], 1)

    def test_faux_mundane_weekday_calendars_stay_clean_in_every_register(self):
        days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        forms = (
            "Let's sync on {day} morning.", "Let's meet on {day} morning.",
            "The deploy failed last {day} afternoon.", "Deployed last {day} afternoon.",
            "Runs every {day} morning at 9.", "Runs every {day} morning.",
            "Our {day} morning standup and the Wednesday afternoon deploy passed.",
            "{day}, December 23",
        )
        allowed = [form.format(day=day) for day in days for form in forms] + [
            "Our Tuesday morning standup and the Thursday afternoon release passed.",
        ]
        for register in deai.REGISTERS:
            for text in allowed:
                with self.subTest(register=register, text=text):
                    self.assertTrue(self.lint(text, register)["clean"])

    def test_weekday_ranges_preserve_the_existing_from_to_policy(self):
        # Lead ruling for mn-c693ea: preserve the measured from-to rule, which
        # already flags these short ranges in all; neither new ban may fire.
        for register in deai.REGISTERS:
            for text in ("Please review from Monday to Friday.", "From Monday to Friday"):
                with self.subTest(register=register, text=text):
                    result = self.lint(text, register)
                    ids = {f["rule"] for f in result["findings"]}
                    self.assertTrue(ids.isdisjoint({"faux-mundane-weekday", "nocturnal-clock-cliche"}))
                    self.assertEqual(ids, {"from-to"} if register == "all" else set())
                    if register != "all":
                        self.assertTrue(result["clean"])

    def test_nocturnal_clock_staging_flags_in_every_register(self):
        flagged = (
            "at 3 a.m.", "at 2am", "at 2 AM", "lying awake at 3 a.m.",
            "when an alert fires at 2am", "at 2:47 a.m.", "at 3:14 AM",
            "1:38 AM", "4:12 a.m.", "the 3 a.m. spiral", "a 2am thought",
            "that 2:00 a.m. page", "your 3am brain", "my 2am thought",
            "our 3-am meeting", "their 2 a.m. page", "his 3am thought",
            "her 2am thought", "its 3am face", "those 2am pages",
            "2:47 a.m. UTC", "the 3 a.m. UTC spiral",
        )
        for register in deai.REGISTERS:
            for text in flagged:
                with self.subTest(register=register, text=text):
                    result = self.lint(text, register)
                    self.assertFalse(result["clean"])
                    finding = next(f for f in result["findings"]
                                   if f["rule"] == "nocturnal-clock-cliche")
                    self.assertEqual(finding["tier"], 1)

    def test_nocturnal_clock_minute_boundaries_in_every_register(self):
        # Exhaust the minute domain: only quarter hours pass for these stamps.
        for register in deai.REGISTERS:
            for hour in range(1, 5):
                for minute in range(60):
                    for hour_text in (str(hour), f"{hour:02}"):
                        text = f"Recorded at {hour_text}:{minute:02} a.m."
                        with self.subTest(register=register, text=text):
                            result = self.lint(text, register)
                            if minute in (0, 15, 30, 45):
                                self.assertTrue(result["clean"])
                            else:
                                self.assertIn("nocturnal-clock-cliche",
                                              {f["rule"] for f in result["findings"]})

    def test_nocturnal_clock_operational_times_stay_clean_in_every_register(self):
        allowed = (
            "The nightly backup runs at 2:00 a.m. UTC.",
            "Runs at 2:00 a.m. UTC.", "Maintenance window: 2:00 AM to 4:00 AM EST.",
            "Window from 2:00 AM to 4:00 AM EST.",
            "Cron fires at 3:15 a.m. and 3:30 a.m.",
            "Fires at 3:15 a.m. and 3:30 a.m.", "Scheduled at 2 AM UTC.",
            "Runs at 2 AM UTC.", "2026-12-23T02:14:09Z", "2026-12-23T02:47:00Z",
            "Runs at 12:47 a.m.", "Runs at 5:47 a.m.", "Runs at 2:47 p.m.",
            "Runs at 2:00 a.m.", "Runs at 3:00 AM.", "at 2amazing", "the 3amazing",
        )
        for register in deai.REGISTERS:
            for text in allowed:
                with self.subTest(register=register, text=text):
                    self.assertTrue(self.lint(text, register)["clean"])

    def test_nocturnal_clock_timezones_prevent_period_backtracking(self):
        zones = ("UTC", "GMT", "ET", "CT", "MT", "PT", "EST", "EDT", "CST", "CDT",
                 "MST", "MDT", "PST", "PDT")
        for register in deai.REGISTERS:
            for zone in zones:
                for stamp in ("2 AM", "3am", "2 a.m.", "3 a.m.", "2 a.m", "3am."):
                    for gap in (" ", "\n"):
                        text = f"Runs at {stamp}{gap}{zone}."
                        with self.subTest(register=register, text=text):
                            self.assertTrue(self.lint(text, register)["clean"])
            for text in ("at 2 a.m. UTCish", "at 3am ETcetera", "at 3 a.m. Tomorrow"):
                with self.subTest(register=register, text=text):
                    self.assertIn("nocturnal-clock-cliche", self.ids(text, register))

    def test_temporal_staging_reasoned_waivers_are_visible_in_every_register(self):
        cases = {
            "faux-mundane-weekday": "On a Tuesday morning.",
            "nocturnal-clock-cliche": "At 3 a.m.",
        }
        reason = "verbatim passage from the source under review"
        for register in deai.REGISTERS:
            for rule_id, passage in cases.items():
                text = f"<!-- deai-allow {rule_id}: {reason} -->\n{passage}\n"
                with self.subTest(register=register, rule=rule_id):
                    result = self.lint(text, register)
                    self.assertTrue(result["clean"])
                    self.assertEqual(result["findings"], [])
                    self.assertNotIn("refused_waivers", result)
                    self.assertEqual(len(result["waivers"]), 1)
                    waiver = result["waivers"][0]
                    self.assertEqual(waiver["rule"], rule_id)
                    self.assertEqual(waiver["reason"], reason)
                    self.assertEqual(waiver["scope"], "line")
                    self.assertEqual(waiver["waived_occurrences"], 1)

    def test_clean_sheet_literal_physical_uses_pass_cleanly(self):
        allowed = (
            "She took a clean sheet of paper from the drawer.",
            "Start on a clean sheet of graph paper.",
            "He pulled a clean sheet over the mattress and folded clean sheets.",
        )
        for register in deai.REGISTERS:
            for text in allowed:
                with self.subTest(register=register, text=text):
                    result = self.lint(text, register)
                    self.assertTrue(result["clean"])
                    self.assertEqual(result["findings"], [])

    def test_second_wave_bucket_a_bans_and_literal_gear_safety(self):
        universal_cases = {
            "overdrive": "His analytical mind went into overdrive.",
            "gear-metaphor": "She drops into an execution gear and shifts gears fast.",
            "pep-rally": "He dislikes pep-rally slogans in executive meetings.",
            "behind-the-curtain": "She watches the behind-the-curtain politics.",
        }
        for rule_id, text in universal_cases.items():
            for register in deai.REGISTERS:
                with self.subTest(rule=rule_id, register=register):
                    res = self.lint(text, register)
                    self.assertIn(rule_id, {f["rule"] for f in res["findings"]})
        # burst-mode flags in prose/briefing/email, exempted in default & product-answer code docs
        for reg in ("all", "briefing", "email"):
            self.assertIn("burst-mode", self.ids("He works in burst-mode sprints.", reg))
        for reg in ("default", "product-answer"):
            self.assertNotIn("burst-mode", self.ids("The sensor supports burst-mode capture.", reg))
        # Literal physical gear passes everywhere
        for register in deai.REGISTERS:
            self.assertTrue(self.lint("Pack your rain gear and climbing gear before dawn.", register)["clean"])

    def test_second_wave_bucket_b_rate_ceilings_and_code_doc_exemptions(self):
        # Single natural occurrence in a 5,300-word dossier/book passes Poisson gate; repetition flags
        filler = "Plain everyday sentences describe what happened in the room without ornament. " * 480
        self.assertTrue(self.lint(filler + "One moment of candor changed the talk.", "all")["clean"])
        spammed = filler + ("Candor and discernment reduced friction in your nervous system with guardrails and bandwidth. " * 6)
        for reg in ("all", "briefing"):
            flagged = self.ids(spammed, reg)
            self.assertTrue({"candor", "discernment", "friction", "nervous-system", "guardrail", "bandwidth"} <= flagged)
        # Technical code docs allow literal systems vocabulary repeatedly
        tech_doc = filler + ("Configure git guardrails, API throttling, durable storage, network bandwidth, stress-testing, and request bottlenecks. " * 6)
        for reg in ("default", "product-answer"):
            flagged_tech = self.ids(tech_doc, reg)
            for exempted in ("guardrail", "throttle", "durable", "bandwidth", "stress-test", "bottleneck", "friction"):
                self.assertNotIn(exempted, flagged_tech)

    def test_recent_tells_keep_their_own_resolution_floor(self):
        cases = {"tour-guide": "Let me explain the result.",
                 "personified-labor": "The clause is doing quiet work.",
                 "knowing-wink": "And I would know."}
        for rule, text in cases.items():
            for register in deai.REGISTERS:
                with self.subTest(rule=rule, register=register):
                    finding = next(f for f in self.lint(text, register)["findings"] if f["rule"] == rule)
                    self.assertEqual(finding["baseline_words"], 120102)
                    self.assertAlmostEqual(finding["effective_ceiling_per_10k"], 10000 / 120102)

    def test_rate_rules_allow_measured_usage_and_flag_excess(self):
        self.assertNotIn("ensure", self.ids("ensure " + "stone " * 9999))
        self.assertIn("ensure", self.ids("ensure " * 100 + "stone " * 9900))

    def test_masking_preserves_lines_columns_and_denominator(self):
        text = "---\ntitle: delve\n---\n```python\nrobust = 'tapestry'\n```\nA plain line.\n  delve here.\n"
        result = self.lint(text)
        self.assertEqual(result["words"], 5)
        self.assertEqual(result["findings"][0]["occurrences"], [{
            "line": 8, "column": 3, "anchor": "8:3", "text": "delve",
            "sentence": "A plain line. delve here.", "context": "A plain line. delve here."}])
        self.assertEqual(deai.mask_nonprose(text).count("\n"), text.count("\n"))
        self.assertEqual(len(deai.mask_nonprose(text)), len(text))

    def test_code_comments_urls_and_buttons_are_not_prose(self):
        for text in ("`delve`", "``delve``", "Use ``robust `delve` inside`` here.",
                     "~~~python\ndelve\n~~~", "```\ndelve",
                     "<!-- delve -->", "<!-- delve", "https://example.org/delve", "[subscribe]"):
            with self.subTest(text=text):
                self.assertTrue(self.lint(text)["clean"])

    def test_tilde_and_long_fences_do_not_close_on_shorter_fence(self):
        self.assertTrue(self.lint("````\n```\ndelve\n````\nplain")["clean"])
        self.assertTrue(self.lint("~~~\n```\ndelve\n~~~\nplain")["clean"])
        self.assertEqual(self.ids("```plain``` then delve"), {"delve"})

    def test_excluded_content_cannot_join_a_construction(self):
        self.assertNotIn("not-only-but", self.ids("not only `code` but also true."))

    def test_curly_apostrophes_preserve_source_occurrences(self):
        result = self.lint("I’m going to show you.")
        finding = next(f for f in result["findings"] if f["rule"] == "tour-guide")
        self.assertEqual(finding["occurrences"][0]["text"], "I’m going to show")

    @staticmethod
    def prose_of_length(words, prefix=""):
        used = len(deai.WORD_RE.findall(deai.mask_nonprose(prefix)))
        assert used <= words
        return prefix + "\n\n" + "stone " * (words - used)

    def test_measured_construction_receipts_and_register_policy(self):
        counts = {"triad": 16, "as-well-as": 10, "alongside": 8, "along-with": 1,
                  "together-with": 0, "and-and-chain": 20, "clause-pileup": 60}
        for rid, count in counts.items():
            key = "reference-human-clean-2026-12-16:" + rid
            measurement = self.catalog["measurements"][key]
            self.assertEqual(measurement["words"], 96697)
            self.assertEqual(measurement["counts"], {rid: count})
            self.assertEqual(measurement["files"], [{
                "path": "corpus/reference-human-paste-cleaned.txt", "words": 96697, "count": count,
                "sha256": "102b101189a8cb19bccaf8a3db6fd782c82af7db5ba351e599c329f6d79e05c2"}])
            for register, pack in self.packs.items():
                self.assertEqual(pack["ceilings"][rid], {"measurement": key, "per_10k": count * 10000 / 96697})
                exempt = {r for entry in pack["whitelist"] for r in entry["rules"]}
                self.assertEqual(rid in exempt, register in ("default", "product-answer") and
                                 rid in ("alongside", "triad", "and-and-chain", "clause-pileup"))

    def test_triad_matches_whole_lists_once(self):
        rule = next(r for r in self.catalog["rules"] if r["id"] == "triad")
        for text in ("alpha, beta, and gamma", "chest, throat, neck, and gut",
                     "Chest, throat, neck, gut, and feet"):
            self.assertEqual([m[0] for m in deai.matches(rule["pattern"], text)], [text])

    def test_new_rate_rules_allow_natural_usage_and_flag_overuse(self):
        samples = {"as-well-as": "as well as", "alongside": "alongside", "along-with": "along with",
                   "together-with": "together with", "and-and-chain": "chest and throat and neck"}
        for rid, sample in samples.items():
            with self.subTest(rule=rid):
                self.assertNotIn(rid, self.ids(self.prose_of_length(6000, sample + ".")))
                finding = next(f for f in self.lint(self.prose_of_length(1500, (sample + ". ") * 8))["findings"]
                               if f["rule"] == rid)
                self.assertGreater(finding["cuts_needed"], 0)
                self.assertEqual(finding["count"], 8)
                self.assertIn(finding["tier"], (2, 3))
                if rid == "together-with":
                    self.assertEqual(finding["effective_ceiling_per_10k"], 10000 / 96697)
        chain = next(r for r in self.catalog["rules"] if r["id"] == "and-and-chain")
        for text in ("you and chest and throat", "chest and the and throat", "chest and throat and they"):
            self.assertEqual(deai.matches(chain["pattern"], text), [])

    def test_clause_pileup_rate_and_word_boundary(self):
        sentence = ", ".join([" ".join(["stone"] * n) for n in (13, 13, 12, 12)]) + "."
        self.assertNotIn("clause-pileup", self.ids(self.prose_of_length(3000, sentence)))
        finding = next(f for f in self.lint(self.prose_of_length(1500, (sentence + " ") * 8))["findings"]
                       if f["rule"] == "clause-pileup")
        self.assertEqual((finding["tier"], finding["count"], finding["max_passing_hits"], finding["cuts_needed"]),
                         (3, 8, 3, 5))
        rule = next(r for r in self.catalog["rules"] if r["id"] == "clause-pileup")
        for words in (44, 45):
            text = "stone, stone, stone, " + "stone " * (words - 3) + "."
            self.assertEqual(len(deai.matches(rule["pattern"], text)), int(words >= 45))
        self.assertEqual(deai.matches(rule["pattern"], sentence.replace(",", ";")), [])

    def test_sentence_context_respects_paragraphs_and_markdown_blocks(self):
        text = "Earlier. Before. We delve here. After. Later.\n\nOther paragraph."
        hit = self.lint(text)["findings"][0]["occurrences"][0]
        self.assertEqual(hit["sentence"], "We delve here.")
        self.assertEqual(hit["context"], "Before. We delve here. After.")
        for marker in ("# ", "- ", "* ", "1. ", "> "):
            with self.subTest(marker=marker):
                text = "Previous block.\n" + marker + "We delve here. Next sentence.\n" + marker + "Other block."
                hit = self.lint(text)["findings"][0]["occurrences"][0]
                self.assertEqual(hit["context"], marker + "We delve here. Next sentence.")
        for text, expected in (("We delve here.\n\nOther paragraph.", "We delve here."),
                               ("Prior.\n\nWe delve here. Next.", "We delve here. Next."),
                               ("We delve here.\n```\nIgnore this.\n```\nOther block.", "We delve here.")):
            self.assertEqual(self.lint(text)["findings"][0]["occurrences"][0]["context"], expected)
        text = "Other paragraph.\n\n- **Inputs**: Plain words.\n- Other item."
        finding = next(f for f in self.lint(text)["findings"] if f["rule"] == "bold-lead-bullet")
        self.assertEqual(finding["occurrences"][0]["context"], "- **Inputs**: Plain words.")
        self.assertEqual(finding["occurrences"][0]["text"], "\n- **Inputs**:")

    def test_sentence_abbreviations_decimals_quotes_and_unbounded_context(self):
        for abbreviation in ("e.g.", "i.e.", "vs.", "cf.", "etc.", "Mr.", "Mrs.", "Ms.", "Dr.",
                             "St.", "No.", "Fig.", "v1.2"):
            text = f"Before. We asked {abbreviation} Smith to delve. After."
            hit = self.lint(text)["findings"][0]["occurrences"][0]
            self.assertEqual(hit["sentence"], f"We asked {abbreviation} Smith to delve.")
            self.assertEqual(hit["context"], text)
        text = 'Before! "We delve?" After.'
        self.assertEqual(self.lint(text)["findings"][0]["occurrences"][0]["sentence"], '"We delve?"')
        long = "Stone " * 1000 + ". We delve. " + "Stone " * 1000 + "."
        self.assertEqual(self.lint(long)["findings"][0]["occurrences"][0]["context"], long)

    def test_cli_context_deduplicates_and_gives_whole_sentence_guidance(self):
        result = self.cli("lint", "-", stdin="Before. We delve and delve. After.")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.count("context: Before. We delve and delve. After."), 1)
        self.assertIn("Rewrite whole sentences in context:", result.stdout)
        self.assertIn("Never patch a flagged word or comma in place with filler glue", result.stdout)
        clean = self.cli("lint", "-", stdin="Plain words.")
        self.assertNotIn("Rewrite whole sentences", clean.stdout)

    def test_pool_two_way_manuscript_statistics(self):
        with tempfile.TemporaryDirectory() as tmp:
            for sample, chapters, counts, expected_clean, expected_words in (
                    ("alpha, beta, and gamma. ", 10, [2, 2] + [0] * 8, True, 12000),
                    ("as well as ", 15, [1] * 15, False, 18000)):
                paths = []
                for i, count in enumerate(counts):
                    path = Path(tmp) / f"chapter-{i}.md"
                    path.write_text(self.prose_of_length(1200, sample * count))
                    paths.append(str(path))
                individual = self.cli("lint", *paths, "--json")
                self.assertEqual(individual.returncode, int(expected_clean), individual.stderr)
                pooled = self.cli("lint", *paths, "--pool", "--json")
                self.assertEqual(pooled.returncode, int(not expected_clean), pooled.stderr + pooled.stdout)
                payload = json.loads(pooled.stdout)
                self.assertTrue(payload["pooled"])
                pool = payload["pools"][0]
                self.assertEqual((pool["words"], pool["files"], pool["clean"]), (expected_words, paths, expected_clean))
                if not expected_clean:
                    summary = pool["findings_summary"][0]
                    self.assertEqual((summary["rule"], summary["count"], summary["max_passing_hits"], summary["cuts_needed"]),
                                     ("as-well-as", 15, 4, 11))
                    for file in payload["files"]:
                        finding = file["findings"][0]
                        self.assertEqual((finding["count"], finding["pool_count"], finding["pool_words"], finding["cuts_needed"]),
                                         (1, 15, 18000, 11))
                        self.assertTrue(finding["pooled"])
                        self.assertEqual(finding["occurrences"][0]["line"], 1)
                    human = self.cli("lint", *paths, "--pool")
                    self.assertIn(f"== Pool (all; {chapters} files; {expected_words} words) ==", human.stdout)
                    self.assertEqual(human.stdout.count("cut at least 11"), 1)
                    self.assertLess(human.stdout.index("cut at least 11"), human.stdout.index(paths[0]))

    def test_pool_register_groups_keep_input_order_and_singletons(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            registers = ("all", "technical", "voice", "email", "default")
            for index, register in enumerate(registers):
                path = Path(tmp) / f"file-{index}.md"
                path.write_text(f"<!-- deai-register: {register} -->\nWe delve here.")
                paths.append(str(path))
            results, pools = deai.lint_paths(paths, "auto", self.catalog, self.packs, pool=True)
            self.assertEqual([r["path"] for r in results], paths)
            self.assertEqual([p["register"] for p in pools], ["all", "default"])
            self.assertEqual([p["files"] for p in pools], [[paths[0], paths[2]], [paths[1], paths[4]]])
            self.assertEqual([p["words"] for p in pools], [6, 6])
            self.assertTrue(all(not r["clean"] for r in results))
            self.assertEqual(pools[0]["findings_summary"][0]["count"], 2)
            singleton = self.cli("lint", paths[0], "--register", "auto", "--json")
            requested = self.cli("lint", paths[0], "--register", "auto", "--pool", "--json")
            self.assertEqual(json.loads(singleton.stdout), json.loads(requested.stdout))
            # Explicit register overrides both directives and pools all input files.
            _, explicit = deai.lint_paths(paths, "briefing", self.catalog, self.packs, pool=True)
            self.assertEqual(explicit[0]["files"], paths)

    def test_pool_preserves_file_local_waivers_masking_and_occurrences(self):
        prefixes = [
            "<!-- deai-allow-doc as-well-as: source wording retained -->\nas well as " * 3,
            "<!-- deai-allow as-well-as: source wording retained -->\nas well as\n" + "as well as " * 8,
            "<!-- deai-quote: Named book -->as well as<!-- /deai-quote -->\n`as well as`\n",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for index, prefix in enumerate(prefixes):
                path = Path(tmp) / f"file-{index}.md"
                path.write_text(self.prose_of_length(100, prefix))
                paths.append(str(path))
            results, pools = deai.lint_paths(paths, "all", self.catalog, self.packs, pool=True)
            self.assertEqual(pools[0]["words"], 300)
            self.assertEqual([r["clean"] for r in results], [True, False, True])
            finding = results[1]["findings"][0]
            self.assertEqual((finding["rule"], finding["count"], finding["pool_count"]), ("as-well-as", 8, 8))
            self.assertEqual(results[1]["waivers"][0]["waived_occurrences"], 1)
            self.assertEqual(len(results[2]["quotes"]), 1)
            self.assertEqual(finding["occurrences"], self.lint(Path(paths[1]).read_text())["findings"][0]["occurrences"])
            self.assertTrue(all(o["line"] == 3 and o["anchor"].startswith("3:") for o in finding["occurrences"]))
            # No cross-file regex matches, even when a phrase would complete at the boundary.
            Path(paths[0]).write_text("as well")
            Path(paths[1]).write_text("as")
            results, pools = deai.lint_paths(paths[:2], "all", self.catalog, self.packs, pool=True)
            self.assertTrue(pools[0]["clean"])

    def test_pool_word_bank_uses_aggregate_allowance_and_member_repeats(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for index in range(15):
                path = Path(tmp) / f"chapter-{index}.md"
                path.write_text(self.prose_of_length(1200, "quietly"))
                paths.append(str(path))
            individual, _ = deai.lint_paths(paths, "all", self.catalog, self.packs)
            self.assertTrue(all(r["clean"] for r in individual))
            results, pools = deai.lint_paths(paths, "all", self.catalog, self.packs, pool=True)
            summary = next(f for f in pools[0]["findings_summary"] if f["rule"] == "ai-word-bank")
            self.assertEqual(summary["pool_count"], 15)
            self.assertEqual(summary["bank"]["members_used"], {"quietly": 15})
            self.assertFalse(summary["bank"]["over_allowance"])
            self.assertLess(summary["bank"]["repeat_p_value"], .05)
            for result in results:
                self.assertEqual(result["findings"][0]["bank"], summary["bank"])
            # Waived repetitions cannot influence either pooled bank test.
            for path in paths[:-1]:
                p = Path(path)
                p.write_text("<!-- deai-allow-doc ai-word-bank: literal quoted terminology -->\n" + p.read_text())
            _, pools = deai.lint_paths(paths, "all", self.catalog, self.packs, pool=True)
            self.assertTrue(pools[0]["clean"])
            # Exercise the shared allowance as well as the separate repeat test.
            for path in paths[:2]:
                Path(path).write_text(self.prose_of_length(100, "quietly " * 10))
            results, pools = deai.lint_paths(paths[:2], "all", self.catalog, self.packs, pool=True)
            summary = pools[0]["findings_summary"][0]
            self.assertEqual(summary["pool_count"], 20)
            self.assertTrue(summary["bank"]["over_allowance"])
            self.assertGreater(summary["cuts_needed"], 0)
            self.assertEqual(summary["bank"]["members_used"], {"quietly": 20})
            self.assertEqual(summary["bank"], self.lint(self.prose_of_length(200, "quietly " * 20))["findings"][0]["bank"])

    def test_pool_rich_document_locations_and_input_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for index in range(2):
                path = Path(tmp) / f"file-{index}.docx"
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("word/document.xml",
                        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                        '<w:body><w:p><w:r><w:t>Plain words.</w:t></w:r></w:p>'
                        '<w:p><w:r><w:t>We delve here.</w:t></w:r></w:p></w:body></w:document>')
                paths.append(str(path))
            results, pools = deai.lint_paths(paths, "auto", self.catalog, self.packs, pool=True)
            self.assertEqual(pools[0]["register"], "briefing")
            for result in results:
                hit = result["findings"][0]["occurrences"][0]
                self.assertEqual(hit["anchor"], "p2")
                self.assertEqual(hit["sentence"], "We delve here.")
            missing = self.cli("lint", paths[0], str(Path(tmp) / "missing.md"), "--pool", "--json")
            self.assertEqual(missing.returncode, 2)
            self.assertFalse(json.loads(missing.stdout)["success"])
        duplicate_stdin = self.cli("lint", "-", "-", "--pool", "--json", stdin="Plain words.")
        self.assertEqual(duplicate_stdin.returncode, 2)

    def test_empty_prose_and_punctuation_only_policy(self):
        self.assertTrue(self.lint("")["clean"])
        self.assertIn("em-dash", self.ids("—"))

    def test_poisson_small_probability_does_not_cancel(self):
        self.assertAlmostEqual(deai.poisson_tail(1, 1e-20) / 1e-20, 1)
        self.assertAlmostEqual(deai.poisson_tail(1, 2), -math.expm1(-2))
        self.assertAlmostEqual(deai.poisson_tail(2, 2), 1 - 3 * math.exp(-2))

    def test_poisson_large_lambda_does_not_underflow_to_one(self):
        self.assertAlmostEqual(deai.poisson_tail(1000, 1000), 0.5042052441802155, places=10)
        self.assertGreater(deai.poisson_tail(1500, 1000), 0)
        self.assertLess(deai.poisson_tail(1500, 1000), 1e-40)
        self.assertEqual(deai.poisson_tail(0, 10), 1)
        self.assertEqual(deai.poisson_tail(1, 0), 0)

    def test_each_pack_carries_complete_sourced_ceilings(self):
        rate_ids = {r["id"] for r in self.catalog["rules"] if r["tier"] > 1}
        for pack in self.packs.values():
            self.assertEqual(set(pack["ceilings"]), rate_ids)
            self.assertIn("Inherited", pack["provenance"]["calibration"])

    def test_bare_missing_invalid_and_unmeasured_ceilings_fail_closed(self):
        for replacement in (0.2, {}, {"per_10k": -1, "measurement": "human-2026-09-08"},
                            {"per_10k": float("nan"), "measurement": "human-2026-09-08"},
                            {"per_10k": 0.2, "measurement": "invented"},
                            {"per_10k": 999, "measurement": "human-2026-09-08"}):
            with self.subTest(replacement=replacement):
                packs = copy.deepcopy(self.packs)
                packs["all"]["ceilings"]["ensure"] = replacement
                with self.assertRaises((ValueError, KeyError)):
                    deai.validate_data(self.catalog, packs)

    def test_missing_denominator_and_changed_pattern_require_evidence(self):
        for change in ("words", "pattern"):
            catalog = copy.deepcopy(self.catalog)
            if change == "words":
                catalog["measurements"]["human-2026-09-08"]["words"] = 0
            else:
                next(r for r in catalog["rules"] if r["id"] == "ensure")["pattern"] = "a different tell"
            with self.assertRaises(ValueError):
                deai.validate_data(catalog, self.packs)

    def test_unattributed_whitelist_and_unknown_rule_are_rejected(self):
        for entry in ({"rules": ["robust"], "source": "", "reason": "because"},
                      {"rules": ["typo"], "source": "policy", "reason": "because"}):
            packs = copy.deepcopy(self.packs)
            packs["all"]["whitelist"] = [entry]
            with self.assertRaises(ValueError):
                deai.validate_data(self.catalog, packs)

    def test_measurement_is_reusable_for_a_new_data_only_rule(self):
        catalog, packs = copy.deepcopy((self.catalog, self.packs))
        pattern = r"\bnew tell\b"
        record = deai.measure([("fixture", "new tell and plain words")], "new-tell", pattern, "synthetic test only", catalog)
        self.assertEqual(record["words"], 5)
        self.assertEqual(record["counts"], {"new-tell": 1})
        catalog["measurements"]["fixture"] = record
        catalog["rules"].append({"id": "new-tell", "tier": 3, "label": "new tell",
                                 "pattern": pattern, "evidence": "synthetic test"})
        for pack in packs.values():
            pack["ceilings"]["new-tell"] = {"per_10k": record["ceilings"]["new-tell"], "measurement": "fixture"}
        deai.validate_data(catalog, packs)
        record["files"][0]["words"] += 1
        with self.assertRaises(ValueError):
            deai.validate_data(catalog, packs)

    def test_measurement_rejects_empty_and_duplicate_corpora(self):
        for inputs in ([("empty", "```\ndelve\n```")], [("a", "one word"), ("b", "one word")]):
            with self.assertRaises(ValueError):
                deai.measure(inputs, "tell", "word", "test", self.catalog)

    def test_public_dispatch_help_validate_and_pack_contract(self):
        for command in (("--help",), ("validate", "--json"), ("packs", "--register", "essay", "--json")):
            with self.subTest(command=command):
                result = self.cli(*command)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                if command[0] == "validate":
                    payload = json.loads(result.stdout)
                    self.assertIs(payload["success"], True)
                    self.assertEqual(payload["total_rules"], len(self.catalog["rules"]))
                    self.assertEqual(payload["total_packs"], len(self.packs))
        payload = json.loads(result.stdout)
        self.assertEqual(payload["total_packs"], 1)
        self.assertEqual(len(payload["rules"]), len(self.catalog["rules"]))

    def test_costume_imagery_is_banned_outright_but_exempt_in_technical_docs(self):
        filler = " plain words" * 2800
        self.assertIn("sanctuary", self.ids("The house was a sanctuary." + filler))
        self.assertIn("steel", self.ids("A spine of steel." + filler))
        self.assertIn("summit", self.ids("A summit. Another summit." + filler))
        self.assertNotIn("summit", self.ids("We reached the summit." + filler))
        engines = "The engine reads the instruments and the wiring."
        self.assertTrue({"engine", "instrument", "wired"} <= self.ids(engines))
        self.assertFalse({"engine", "instrument", "wired"} & self.ids(engines, register="default"))

    def test_word_bank_shares_one_allowance_and_rare_stock_phrases_are_banned(self):
        filler = " plain words" * 500
        few = "It was practical. The strategic part was steady. "
        self.assertNotIn("ai-word-bank", self.ids(few + filler))
        heavy = ("A practical, strategic, steady craft. Deeper mastery, quietly enduring, genuinely expansive, "
                 "a breakthrough insight to unlock. ")
        self.assertIn("ai-word-bank", self.ids(heavy + filler))
        self.assertNotIn("ai-word-bank", self.ids(heavy + filler, register="default"))
        self.assertIn("move-the-needle", self.ids("This will move the needle." + filler))
        self.assertIn("onboarding", self.ids("The onboarding flow." + filler))
        self.assertNotIn("onboarding", self.ids("The onboarding flow." + filler, register="default"))

    def bank_finding(self, text):
        return next((f for f in self.lint(text)["findings"] if f["rule"] == "ai-word-bank"), None)

    def test_word_bank_flags_a_repeated_favorite_and_relaxes_with_length(self):
        essay = " plain words" * 500
        self.assertIsNone(self.bank_finding("It moved quietly." + essay))
        finding = self.bank_finding("It moved quietly. Then quietly again." + essay)
        self.assertEqual(finding["bank"]["repeated"], ["quietly"])
        self.assertFalse(finding["bank"]["over_allowance"])
        self.assertLess(finding["bank"]["repeat_p_value"], self.catalog["test"]["alpha"])
        self.assertIsNone(self.bank_finding("quietly. quietly." + " plain words" * 5000))

    def test_word_bank_members_must_sum_to_the_ceiling_and_build_the_pattern(self):
        mid = self.packs["all"]["ceilings"]["ai-word-bank"]["measurement"]
        for mutate in (lambda m: m["members"][0].update(per_10k=m["members"][0]["per_10k"] + 1),
                       lambda m: m["members"].pop()):
            catalog = copy.deepcopy(self.catalog)
            mutate(catalog["measurements"][mid])
            with self.assertRaises(ValueError):
                deai.validate_data(catalog, self.packs)

    def test_public_stdin_defaults_to_all_and_technical_pack_stays_opt_in(self):
        text = "A robust architecture with structural typing."
        result = self.cli("lint", "-", "--json", stdin=text)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["register"], "all")
        result = self.cli("lint", "-", "--register", "default", "--json", stdin=text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["clean"])

    def test_essay_alias_runs_the_all_pack_and_echoes_its_name(self):
        self.assertIs(deai.pack_for(self.packs, "essay"), self.packs["all"])
        result = self.cli("lint", "-", "--register", "essay", "--json", stdin="We delve.")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["register"], "essay")

    def test_public_findings_are_complete_and_inputs_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            prose = Path(folder) / "draft.md"
            prose.write_text("delve\ndelve\n", encoding="utf-8")
            before = prose.read_bytes()
            result = self.cli("lint", str(prose), "--register", "essay", "--json")
            self.assertEqual(prose.read_bytes(), before)
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["success"])
        self.assertFalse(payload["clean"])
        self.assertEqual(payload["files"][0]["findings"][0]["count"], 2)
        self.assertEqual([x["line"] for x in payload["files"][0]["findings"][0]["occurrences"]], [1, 2])

    def test_public_errors_are_machine_readable_and_never_clean(self):
        for args in (("lint", "/missing/deai.md"), ("lint", "-", "--register", "typo"), ("lint", "-", "-")):
            result = self.cli(*args, "--json", stdin="plain")
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertFalse(json.loads(result.stdout)["success"])

    def test_public_measure_exposes_denominator_pattern_and_hash(self):
        result = self.cli("measure", "-", "--rule-id", "new-tell", "--pattern", "word", "--source", "test", "--json", stdin="one word")
        self.assertEqual(result.returncode, 0, result.stderr)
        measurement = json.loads(result.stdout)["measurement"]
        self.assertEqual(measurement["words"], 2)
        self.assertEqual(measurement["files"][0]["sha256"], hashlib.sha256(b"one word").hexdigest())

    def test_crlf_file_measurement_hashes_actual_bytes_and_masks_fences(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "windows.md"
            raw = b"```\r\ndelve\r\n```\r\none word\r\n"
            p.write_bytes(raw)
            inputs = deai.read_inputs([str(p)])
            measurement = deai.measure(inputs, "tell", "word", "test", self.catalog)
        self.assertEqual(measurement["files"][0]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(measurement["words"], 2)
        self.assertTrue(self.lint(inputs[0][1])["clean"])

    def test_zero_width_pattern_is_an_error(self):
        with self.assertRaises(ValueError):
            deai.measure([("fixture", "word")], "tell", r"\b", "test", self.catalog)

    def test_malformed_rule_documents_are_errors(self):
        with self.assertRaises(ValueError):
            deai.validate_data(None, self.packs)
        for value in (None, [], "invalid"):
            packs = copy.deepcopy(self.packs)
            packs["all"] = value
            with self.assertRaises(ValueError):
                deai.validate_data(self.catalog, packs)

    def test_briefing_register_goldilocks_allows_literal_nouns_and_catches_buzzwords(self):
        literal_brief = (
            "The architecture uses structural steel, titanium weld joints, and a granite kiln chamber. "
            "Calibrate the turbine engine, radar antenna, sonar gyroscope, and diagnostic circuit instrument "
            "on the workshop workbench scaffold against the blueprint vault threshold. "
            "Ensure various deliverables and onboarding steps cover the overall significant range from alpha to omega, "
            "whether local or remote, and each apparatus serves as a primary check.\n"
            "- **Scope**: Smelt machinery particularly and essentially holds increasingly tight tolerances.\n"
        ) + (" plain operational sentence" * 160)
        self.assertTrue(self.lint(literal_brief, register="briefing")["clean"],
                        self.lint(literal_brief, register="briefing")["findings"])

        # Aliases voice -> all, technical -> default
        self.assertIs(deai.pack_for(self.packs, "voice"), self.packs["all"])
        self.assertIs(deai.pack_for(self.packs, "technical"), self.packs["default"])

        filler = " plain words" * 400
        buzzword_brief = (
            "We leverage a seamless, robust, comprehensive, foundational, load-bearing paradigm to unpack and "
            "underscore mission-critical out of the box key performance indicators and continuous improvement. "
            "Please note that, as previously mentioned, we drill down on the target audience, user journey, and "
            "customer journey to highlight, emphasize, and enhance how this mandate aligns across a high-stakes, "
            "non-negotiable landscape as we navigate crucible alchemy in a furnace cathedral with a scalpel: "
            "alpha, beta, and gamma."
        ) + (" comprehensive highlight emphasize enhance aligns landscape navigate triad alpha, beta, and gamma." * 5) + filler
        caught = self.ids(buzzword_brief, register="briefing")
        expected_caught = {
            "leverage", "seamless", "robust", "comprehensive", "paradigm", "foundational", "load-bearing",
            "unpack", "underscore", "highlight", "emphasize", "enhance", "aligns", "landscape", "navigate",
            "mission-critical", "out-of-the-box", "drill-down", "key-performance-indicators",
            "continuous-improvement", "target-audience", "user-journey", "customer-journey",
            "please-note-that", "as-previously-mentioned", "triad", "high-stakes", "non-negotiable",
            "mandate", "alchemy", "furnace", "crucible", "cathedral", "scalpel",
        }
        self.assertTrue(expected_caught <= caught, f"Missing in briefing: {expected_caught - caught}")

        # ai-word-bank is enforced in briefing (unlike default/technical)
        heavy_bank = (
            "A practical, strategic, steady craft. Deeper mastery, quietly enduring, genuinely expansive, "
            "a breakthrough insight to unlock. "
        ) + (" plain words" * 500)
        self.assertIn("ai-word-bank", self.ids(heavy_bank, register="briefing"))
        self.assertNotIn("ai-word-bank", self.ids(heavy_bank, register="technical"))

    def test_auto_register_routing_hierarchy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Code repository with software manifest -> default
            code_repo = base / "platform"
            (code_repo / ".git").mkdir(parents=True)
            (code_repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
            (code_repo / "notes").mkdir()
            repo_note = code_repo / "notes" / "design.md"
            repo_note.write_text("Plain technical note.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(repo_note), "default")

            # 2. Explicit writing folders inside a code repo still route to all/email/product-answer
            essay = code_repo / "essays" / "piece.md"
            essay.parent.mkdir()
            essay.write_text("Plain essay.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(essay), "all")

            mail = code_repo / "emails" / "note.md"
            mail.parent.mkdir()
            mail.write_text("Plain email.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(mail), "email")

            pa = code_repo / "product-answers" / "reply.md"
            pa.parent.mkdir()
            pa.write_text("Plain answer.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(pa), "product-answer")

            # Nested intent directories pick the closest ancestor folder
            nested_mail = code_repo / "drafts" / "emails" / "a.md"
            nested_mail.parent.mkdir(parents=True)
            nested_mail.write_text("Plain nested email.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(nested_mail), "email")

            nested_draft = code_repo / "emails" / "drafts" / "a.md"
            nested_draft.parent.mkdir(parents=True)
            nested_draft.write_text("Plain nested draft.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(nested_draft), "all")

            nested_pa = code_repo / "drafts" / "product-answers" / "a.md"
            nested_pa.parent.mkdir(parents=True)
            nested_pa.write_text("Plain nested answer.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(nested_pa), "product-answer")

            # 3. Binary/rich deliverables (.pdf, .docx, .pptx, .rtf, .odt) -> briefing
            self.assertEqual(deai.detect_register(code_repo / "board-deck.pptx"), "briefing")
            self.assertEqual(deai.detect_register(code_repo / "memo.pdf"), "briefing")

            # 4. Standalone prose outside code repos -> briefing
            standalone = base / "client-deliverables" / "dossier.md"
            standalone.parent.mkdir()
            standalone.write_text("The architecture uses a steel engine.\n", encoding="utf-8")
            self.assertEqual(deai.detect_register(standalone), "briefing")

            # 5. Frontmatter / inline directive wins over everything
            override_fm = "---\ndeai_register: voice\n---\nThe engine.\n"
            self.assertEqual(deai.detect_register(repo_note, override_fm), "all")
            override_comment = "<!-- deai-register: technical -->\nA robust architecture.\n"
            self.assertEqual(deai.detect_register(standalone, override_comment), "default")

            # CLI --register auto emits resolved_register per file
            res = self.cli("lint", str(standalone), str(essay), "--register", "auto", "--json")
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            files = {f["path"]: f["resolved_register"] for f in json.loads(res.stdout)["files"]}
            self.assertEqual(files[str(standalone)], "briefing")
            self.assertEqual(files[str(essay)], "all")

    def test_quote_masking_visible_waivers_and_poisson_cuts_needed(self):
        # Valid >=3-char attributed quote masks quoted tells and records quote receipt
        quoted = (
            "Plain opening sentence.\n"
            "<!-- deai-quote: SEC Form 10-K -->\n"
            "We delve into a robust tapestry to leverage seamless paradigms.\n"
            "<!-- /deai-quote -->\n"
            "Plain closing sentence.\n"
        )
        q_res = self.lint(quoted)
        self.assertTrue(q_res["clean"], q_res["findings"])
        self.assertEqual(q_res["quotes"], [{"source": "SEC Form 10-K", "line": 2}])

        # Empty or <3-char quote attribution refuses to mask tells
        unattributed = "<!-- deai-quote:  -->\nWe delve into a tapestry.\n<!-- /deai-quote -->\n"
        self.assertTrue({"delve", "tapestry"} <= self.ids(unattributed))
        two_char = "<!-- deai-quote: ab -->\nWe delve.\n<!-- /deai-quote -->\n"
        self.assertIn("delve", self.ids(two_char))

        # Visible line waiver exempts target line+1 and emits waiver receipt; other lines still flag
        waived_doc = (
            "<!-- deai-allow leverage: financial debt ratio in covenant table -->\n"
            "Net leverage stayed below 2.4x EBITDA.\n"
            "Later we leverage buzzwords carelessly.\n"
        )
        w_res = self.lint(waived_doc, register="briefing")
        self.assertFalse(w_res["clean"])
        self.assertEqual(len(w_res["waivers"]), 1)
        self.assertEqual(w_res["waivers"][0]["rule"], "leverage")
        self.assertEqual(w_res["waivers"][0]["scope"], "line")
        self.assertEqual(w_res["waivers"][0]["waived_occurrences"], 1)
        lev = next(f for f in w_res["findings"] if f["rule"] == "leverage")
        self.assertEqual([o["line"] for o in lev["occurrences"]], [3])

        # Whole-document waiver (deai-allow-doc) + refused thin/unknown waivers
        doc_waived = (
            "<!-- deai-allow-doc leverage: financial debt ratio analysis throughout memo -->\n"
            "<!-- deai-allow robust: thin -->\n"
            "<!-- deai-allow no-such-rule: long enough reason here -->\n"
            "Net leverage fell in Q1. Gross leverage fell in Q2.\n"
        )
        dw_res = self.lint(doc_waived, register="briefing")
        self.assertTrue(dw_res["clean"])
        self.assertEqual(dw_res["waivers"][0]["scope"], "document")
        self.assertEqual(dw_res["waivers"][0]["waived_occurrences"], 2)
        self.assertEqual(len(dw_res["refused_waivers"]), 2)

        # Directives inside fenced code blocks do not emit phantom waivers/quotes or hijack prose
        fenced_example = (
            "```markdown\n"
            "<!-- deai-allow-doc delve: example inside documentation code fence -->\n"
            "<!-- deai-quote: SEC Form 10-K -->\n"
            "```\n"
            "We delve in real prose.\n"
        )
        fe_res = self.lint(fenced_example)
        self.assertFalse(fe_res["clean"])
        self.assertEqual(fe_res["waivers"], [])
        self.assertEqual(fe_res["quotes"], [])
        self.assertIn("delve", {f["rule"] for f in fe_res["findings"]})

        # Exact Poisson cuts_needed math: cutting `cuts_needed` uses makes the document pass
        excess = "ensure " * 12 + "stone " * 988
        rate_res = self.lint(excess, register="all")
        ens = next(f for f in rate_res["findings"] if f["rule"] == "ensure")
        self.assertGreater(ens["cuts_needed"], 0)
        self.assertEqual(ens["count"] - ens["cuts_needed"], ens["max_passing_hits"])
        trimmed = "ensure " * ens["max_passing_hits"] + "stone " * (1000 - ens["max_passing_hits"])
        self.assertNotIn("ensure", self.ids(trimmed, register="all"))

        # Exact repeat_cuts_needed on ai-word-bank favorites
        rep_text = "It moved quietly. Then quietly. Then quietly again." + (" plain words" * 500)
        bank_f = self.bank_finding(rep_text)
        self.assertIsNotNone(bank_f)
        cut_q = bank_f["bank"]["repeat_cuts_needed"]["quietly"]
        allowed_q = bank_f["bank"]["max_allowed_repeat"]
        self.assertEqual(3 - cut_q, allowed_q)
        repaired_rep = ("quietly. " * allowed_q) + (" plain words" * 500)
        self.assertIsNone(self.bank_finding(repaired_rep))

    @staticmethod
    def _build_minimal_two_page_pdf(page1_line: str, page2_line: str) -> bytes:
        """Synthesize a real valid 2-page PDF 1.4 binary with Type1 Helvetica text streams."""
        def esc(s: str) -> str:
            return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

        s1 = f"BT /F1 12 Tf 72 720 Td ({esc(page1_line)}) Tj ET".encode("latin-1")
        s2 = f"BT /F1 12 Tf 72 720 Td ({esc(page2_line)}) Tj ET".encode("latin-1")
        objs = [
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>\nendobj\n",
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>\nendobj\n",
            b"4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>\nendobj\n",
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
            b"6 0 obj\n<< /Length " + str(len(s1)).encode() + b" >>\nstream\n" + s1 + b"\nendstream\nendobj\n",
            b"7 0 obj\n<< /Length " + str(len(s2)).encode() + b" >>\nstream\n" + s2 + b"\nendstream\nendobj\n",
        ]
        out = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for obj in objs:
            offsets.append(len(out))
            out.extend(obj)
        xref_pos = len(out)
        out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return bytes(out)

    def test_rich_document_extractors_docx_pptx_odt_html_rtf_and_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. DOCX (`pN` anchors)
            docx_path = base / "memo.docx"
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr(
                    "word/document.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    "<w:body>"
                    "<w:p><w:r><w:t>The turbine engine passed inspection.</w:t></w:r></w:p>"
                    "<w:p><w:r><w:t>We leverage a seamless paradigm.</w:t></w:r></w:p>"
                    "</w:body></w:document>",
                )
            r_docx = self.cli("lint", str(docx_path), "--register", "auto", "--json")
            self.assertEqual(r_docx.returncode, 1, r_docx.stderr)
            f_docx = json.loads(r_docx.stdout)["files"][0]
            self.assertEqual(f_docx["format"], "docx")
            self.assertEqual(f_docx["resolved_register"], "briefing")
            self.assertEqual(f_docx["sha256"], hashlib.sha256(docx_path.read_bytes()).hexdigest())
            lev_hit = next(x for x in f_docx["findings"] if x["rule"] == "leverage")
            self.assertEqual(lev_hit["occurrences"][0]["anchor"], "p2")

            # 2. PPTX (numeric slide order slide2 before slide10, `slide S:line L` anchors)
            pptx_path = base / "deck.pptx"
            slide_tpl = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>{paras}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            )
            with zipfile.ZipFile(pptx_path, "w") as zf:
                zf.writestr("ppt/slides/slide10.xml", slide_tpl.format(
                    paras="<a:p><a:r><a:t>Closing title</a:t></a:r></a:p><a:p><a:r><a:t>A tapestry conclusion.</a:t></a:r></a:p>"
                ))
                zf.writestr("ppt/slides/slide2.xml", slide_tpl.format(
                    paras="<a:p><a:r><a:t>We delve into projections.</a:t></a:r></a:p>"
                ))
            r_pptx = self.cli("lint", str(pptx_path), "--register", "auto", "--json")
            self.assertEqual(r_pptx.returncode, 1)
            f_pptx = json.loads(r_pptx.stdout)["files"][0]
            anchors = {x["rule"]: x["occurrences"][0]["anchor"] for x in f_pptx["findings"]}
            self.assertEqual(anchors["delve"], "slide 2:line 1")
            self.assertEqual(anchors["tapestry"], "slide 10:line 2")

            # 3. ODT (`pN` anchors)
            odt_path = base / "report.odt"
            with zipfile.ZipFile(odt_path, "w") as zf:
                zf.writestr(
                    "content.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                    "<office:body><office:text>"
                    "<text:h>Quarterly Summary</text:h>"
                    "<text:p> Plain operational metrics. </text:p>"
                    "<text:p>It is worth noting the margin shift.</text:p>"
                    "</office:text></office:body></office:document-content>",
                )
            r_odt = self.cli("lint", str(odt_path), "--register", "auto", "--json")
            self.assertEqual(r_odt.returncode, 1)
            wn_hit = next(x for x in json.loads(r_odt.stdout)["files"][0]["findings"] if x["rule"] == "worth-noting")
            self.assertEqual(wn_hit["occurrences"][0]["anchor"], "p3")

            # 4. HTML (strips <script> and <style>)
            html_path = base / "page.html"
            html_path.write_text(
                "<html><head><style>.delve { color: red; }</style><script>const x = 'tapestry';</script></head>"
                "<body><p>Clean paragraph.</p><p>We delve into HTML.</p></body></html>\n",
                encoding="utf-8",
            )
            r_html = self.cli("lint", str(html_path), "--register", "briefing", "--json")
            self.assertEqual(r_html.returncode, 1)
            html_rules = {x["rule"] for x in json.loads(r_html.stdout)["files"][0]["findings"]}
            self.assertEqual(html_rules, {"delve"})

            # 5. RTF (both pure-stdlib strip_rtf and CLI)
            raw_rtf = r"{\rtf1\ansi{\fonttbl{\f0 Helvetica;}}\f0\fs24 Clean line.\par We delve\emdash deeply.\par}"
            stripped = extract.strip_rtf(raw_rtf)
            self.assertIn("delve\u2014deeply", stripped)
            self.assertNotIn("Helvetica", stripped)
            rtf_path = base / "brief.rtf"
            rtf_path.write_text(raw_rtf, encoding="latin-1")
            r_rtf = self.cli("lint", str(rtf_path), "--register", "auto", "--json")
            self.assertEqual(r_rtf.returncode, 1)
            self.assertTrue({"delve", "em-dash"} <= {x["rule"] for x in json.loads(r_rtf.stdout)["files"][0]["findings"]})

            # 6. PDF via pdftotext (`page P:line L` anchors) + missing-pdftotext error contract
            pdf_path = base / "dossier.pdf"
            pdf_path.write_bytes(self._build_minimal_two_page_pdf(
                "Clean opening page with steel turbine metrics.",
                "We leverage a seamless paradigm on page two.",
            ))
            with patch.object(extract.shutil, "which", return_value=None):
                with self.assertRaisesRegex(ValueError, "pdftotext is required"):
                    extract.load_document(str(pdf_path))
            if shutil.which("pdftotext"):
                r_pdf = self.cli("lint", str(pdf_path), "--register", "auto", "--json")
                self.assertEqual(r_pdf.returncode, 1, r_pdf.stderr)
                f_pdf = json.loads(r_pdf.stdout)["files"][0]
                self.assertEqual(f_pdf["resolved_register"], "briefing")
                pdf_lev = next(x for x in f_pdf["findings"] if x["rule"] == "leverage")
                self.assertTrue(pdf_lev["occurrences"][0]["anchor"].startswith("page 2:line "),
                                pdf_lev["occurrences"][0]["anchor"])


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="deai-guard-")
        self.addCleanup(self.folder.cleanup)
        self.repo = Path(self.folder.name) / "repo with spaces"
        self.repo.mkdir()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(AGENT_DO_HOME=str(Path(self.folder.name) / "agent-state"),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        PYTHONDONTWRITEBYTECODE="1")
        self.git("init", "-q", "--template=")
        self.git("config", "user.name", "Prose Guard Test")
        self.git("config", "user.email", "guard@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, check=True):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env,
                              text=True, capture_output=True, check=check)

    def cli(self, *args, cwd=None):
        return subprocess.run([str(ROOT / "agent-do"), "deai", "guard", *args],
                              cwd=cwd or self.repo, env=self.env, text=True,
                              capture_output=True, check=False)

    def check(self, **kwargs):
        result = self.cli("check", "--json", **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def stage(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "--", name)
        return path

    def install(self, *args, cwd=None):
        result = self.cli("install", *args, "--json", cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_unborn_index_and_partial_staging_use_blob_not_worktree(self):
        name = "docs/-a spaced\nprose.MD"
        path = self.stage(name, "delve\ndelve\n")
        path.write_text("A plain sentence.\n")
        self.stage("clean.md", "A plain sentence.\n").write_text("delve\n")
        (self.repo / "untracked.md").write_text("delve\n")
        self.stage("script.py", "delve\n")
        staged_before = self.git("diff", "--cached", "--binary").stdout
        worktree_before = self.git("diff", "--binary").stdout
        payload = self.check(cwd=path.parent)
        self.assertTrue(payload["success"])
        self.assertFalse(payload["clean"])
        files = {item["path"]: item for item in payload["files"]}
        self.assertEqual(set(files), {name, "clean.md"})
        self.assertTrue(files["clean.md"]["clean"])
        findings = files[name]["findings"]
        self.assertEqual([hit["line"] for hit in findings[0]["occurrences"]], [1, 2])
        self.assertEqual(files[name]["blob"], self.git("rev-parse", ":" + name).stdout.strip())
        self.assertEqual(self.git("diff", "--cached", "--binary").stdout, staged_before)
        self.assertEqual(self.git("diff", "--binary").stdout, worktree_before)

    def test_modified_renamed_and_deleted_paths(self):
        for name in ("rename.md", "deleted.md", "unchanged.md", "edit.txt"):
            self.stage(name, "delve\n")
        self.git("commit", "-qm", "fixture baseline")
        self.git("mv", "rename.md", "renamed.md")
        self.git("rm", "deleted.md")
        self.stage("edit.txt", "delve\ndelve\n")
        payload = self.check()
        self.assertEqual({item["path"] for item in payload["files"]}, {"renamed.md", "edit.txt"})

    def test_binary_and_symlink_are_skipped_invalid_utf8_is_visible(self):
        (self.repo / "binary.md").write_bytes(b"delve\0")
        (self.repo / "invalid.txt").write_bytes(b"\xff")
        outside = Path(self.folder.name) / "outside.txt"
        outside.write_text("delve\n")
        (self.repo / "linked.md").symlink_to(outside)
        self.git("add", "--", "binary.md", "invalid.txt", "linked.md")
        payload = self.check()
        self.assertFalse(payload["success"])
        self.assertFalse(payload["clean"])
        self.assertEqual(payload["total_files"], 0)
        self.assertEqual({item["path"] for item in payload["skipped"]}, {"binary.md", "linked.md"})
        self.assertEqual(payload["errors"][0]["path"], "invalid.txt")

    def test_missing_repo_and_invalid_rules_warn_without_blocking(self):
        payload = self.check(cwd=Path(self.folder.name))
        self.assertFalse(payload["success"])
        self.assertFalse(payload["clean"])
        warning = self.cli("check", cwd=Path(self.folder.name))
        self.assertEqual(warning.returncode, 0)
        self.assertIn("WARN", warning.stdout)
        with patch.object(deai, "load", side_effect=deai.re.error("invalid fixture rule")):
            payload = guard.check("default")
        self.assertFalse(payload["success"])
        self.assertIn("invalid fixture rule", payload["errors"][0]["error"])

    def test_default_pack_matches_engine_and_explicit_register(self):
        self.stage("README.md", "A robust architecture with structural typing.\n")
        self.assertFalse(self.check()["clean"])
        for register, clean in (("essay", False), ("default", True)):
            result = self.cli("check", "--register", register, "--json")
            self.assertEqual(result.returncode, 0)
            self.assertIs(json.loads(result.stdout)["clean"], clean)
        self.stage("README.md", "A plain sentence.\n")
        self.stage("code.md", "```\ndelve\n```\nA plain sentence.\n")
        self.assertTrue(self.check()["clean"])

    def test_installed_hook_executes_for_all_harnesses_and_preserves_exit(self):
        hook = self.repo / ".git/hooks/pre-commit"
        hook.parent.mkdir(parents=True)
        original = "#!/bin/sh\nprintf '%s\\n' existing-hook-ran\nexit 0\n"
        hook.write_text(original)
        self.install()
        first = hook.read_bytes()
        self.assertTrue(self.install()["already_installed"])
        self.assertEqual(hook.read_bytes(), first)
        self.assertEqual(first.decode().count(guard.START), 1)
        self.assertTrue(first.decode().endswith(original.split("\n", 1)[1]))
        self.assertTrue(os.access(hook, os.X_OK))
        for harness in ("codex", "droid", "cursor"):
            with self.subTest(harness=harness):
                self.env["AGENT_HARNESS"] = harness
                self.stage("draft.md", f"delve\n{harness}\n")
                before = (self.repo / "draft.md").read_bytes()
                result = self.git("commit", "-qm", "fixture " + harness, check=False)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertIn("deai guard WARN", result.stderr)
                self.assertIn("existing-hook-ran", result.stderr)
                self.assertEqual((self.repo / "draft.md").read_bytes(), before)
        hook.write_bytes(hook.read_bytes().replace(b"exit 0\n", b"exit 9\n"))
        self.stage("draft.md", "delve\nblocked by existing gate\n")
        before = self.git("rev-parse", "HEAD").stdout
        result = self.git("commit", "-qm", "must stay blocked", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("deai guard WARN", result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD").stdout, before)

    def test_custom_hook_path_and_register_update(self):
        self.git("config", "core.hooksPath", "custom hooks")
        nested = self.repo / "nested"
        nested.mkdir()
        payload = self.install(cwd=nested)
        hook = Path(payload["hook"])
        self.assertEqual(hook.resolve(), (self.repo / "custom hooks/pre-commit").resolve())
        self.assertFalse(self.install("--register", "essay")["already_installed"])
        self.assertEqual(hook.read_text().count(guard.START), 1)
        self.stage("draft.md", "The architecture uses structural typing.\n")
        result = self.git("commit", "-qm", "fixture custom hook")
        self.assertIn("deai guard WARN", result.stderr)

    def test_linked_worktree_hook_and_alternate_index(self):
        self.stage("plain.md", "A plain sentence.\n")
        self.git("commit", "-qm", "fixture baseline")
        worktree = Path(self.folder.name) / "linked worktree"
        self.git("worktree", "add", "--detach", str(worktree))
        result = self.cli("install", "--json", cwd=worktree)
        self.assertEqual(result.returncode, 0, result.stderr)
        hook = Path(json.loads(result.stdout)["hook"])
        self.assertEqual(hook.resolve(), (self.repo / ".git/hooks/pre-commit").resolve())
        self.env["GIT_INDEX_FILE"] = str(Path(self.folder.name) / "alternate-index")
        self.git("read-tree", "HEAD")
        self.stage("alternate.md", "delve\n")
        self.assertFalse(self.check()["clean"])
        self.env.pop("GIT_INDEX_FILE")
        self.assertTrue(self.check()["clean"])

    def test_unsupported_hooks_are_refused_without_changes(self):
        hook = self.repo / ".git/hooks/pre-commit"
        hook.parent.mkdir(parents=True)
        outside = Path(self.folder.name) / "owned-hook"
        outside.write_text("#!/bin/sh\nexit 0\n")
        hook.symlink_to(outside)
        result = self.cli("install", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertTrue(hook.is_symlink())
        self.assertEqual(outside.read_text(), "#!/bin/sh\nexit 0\n")
        hook.unlink()
        for content in ("#!/usr/bin/env python3\nprint('existing hook')\n",
                        "#!/bin/sh\n" + guard.START):
            hook.write_text(content)
            before = hook.read_bytes()
            result = self.cli("install", "--json")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(json.loads(result.stdout)["success"])
            self.assertEqual(hook.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

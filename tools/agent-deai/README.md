# deai

Offline prose lint with explicit register policies and zero-pip document
extraction. Core lint needs only Python 3.10+ (plus `pdftotext` from Poppler for
`.pdf` inputs); the commit-time guard also needs Git. No network calls or prose
input rewrites.

```bash
agent-do deai lint draft.md                           # all pack, every rule
agent-do deai lint briefing.pdf --register auto       # auto -> briefing (page N:line M anchors)
agent-do deai lint deck.pptx memo.docx --register briefing --json
agent-do deai lint README.md --register default --json
agent-do deai lint chapters/*.md --pool --register all --json
agent-do deai lint - --register product-answer --json < answer.md
agent-do deai packs --register briefing --json
agent-do deai validate
```

Supported inputs: `.md`, `.markdown`, `.txt`, `.rst`, `.html`, `.htm`, `.rtf`,
`.pdf` (`page P:line L`), `.docx` (`pN`), `.pptx` (`slide S:line L`), `.odt`
(`pN`), and `-` (stdin). Office and OpenDocument archives are parsed with
Python's `zipfile` and `xml.etree.ElementTree` with zero third-party packages.

Exit codes: **0** clean, **1** prose findings, **2** input or rule-data error.
`--json` emits `deai-result-v1`, including each file's `sha256`, `format`,
`resolved_register`, `waivers`, `quotes`, and every occurrence's `line`,
`column`, `anchor`, `text`, `sentence`, and `context`. Context contains the
flagged sentence and its immediate neighbors, with whitespace normalized.
Paragraphs and Markdown block boundaries keep unrelated passages separate.
Text output prints each context once per rule and asks for whole-sentence edits.
Tier-2 and Tier-3 rate findings include exact
Poisson `max_passing_hits` and `cuts_needed` (plus `bank.repeat_cuts_needed` for
repeated word-bank favorites). `success` says whether the command ran; `clean`
says whether lint passed. Errors never report a clean result.

## Manuscript pooling

`lint --pool` combines prose word counts and unwaived hits across files sharing
the same resolved register. With `--register auto`, different registers stay in
separate groups. A single file retains ordinary lint behavior. Quotes, code
masking, and waivers remain local to each document; matches never join across
file boundaries. Tier-1 hits still flag individually. Rate rules and both
word-bank tests run once against each group's combined length and counts.

JSON adds `pooled: true` and `pools` for multi-file requests. Each pool records
its register, file paths, words, clean status, and `findings_summary`. Only
groups with at least two files appear there. Per-file findings retain local
`count` and occurrences; pooled rate findings add `pooled`, `pool_words`, and
`pool_count`. Their `max_passing_hits`, `cuts_needed`, rate, p-value, and bank
statistics describe the entire pool. Apply that cut budget once across the
manuscript, not once per chapter. Human output shows pool budgets before file
locations. Pooling can excuse a concentration in one chapter or expose a
repeated habit that passes in each short chapter alone.

## Commit-time guard

```bash
agent-do deai guard check --json
agent-do deai guard install
```

The Git pre-commit guard runs across harnesses, including Claude Code, Codex,
Cursor, and Antigravity. It uses the same `deai` engine and defaults to the
strict `all` pack. It checks the complete staged versions of added or modified
`.md`, `.markdown`, `.rst`, and `.txt` files, including rename destinations.
Unstaged edits and untracked files do not enter the check. Deleted files,
symlinks, and binary content are not linted. Names with spaces or newlines are
supported. No prose or index entries are rewritten.

`guard check` always exits **0**. Findings and unavailable checks print warnings;
JSON reports `success: false` and `clean: false` on errors. JSON includes all
findings, source blob IDs, skipped files, and errors. A successful empty or clean
check is silent without `--json`. Other `deai` commands retain their exit codes.

`guard install` respects Git's hook directory, including `core.hooksPath` and
linked worktrees. It inserts one managed block immediately after a shell hook's
shebang, so hooks ending in `exit` still run the check. Repeated setup is
idempotent, and choosing another register updates that block. Existing hook
logic and exit status remain intact. Setup errors exit **2**. Symlinked and
non-shell hooks are refused without changes; their owner can integrate
`agent-do deai guard check` as an advisory call. The guard never weakens an
existing commit gate.

## Register policies and `--register auto`

| Pack | Aliases | Policy |
| --- | --- | --- |
| `all` | `voice`, `essay` | Every rule, nothing exempted. The CLI default when `--register` is omitted (2026-12-12). |
| `briefing` | none | Executive deliverables, memos, dossiers, PDFs, and Office decks: permits literal physical, technical, and domain nouns (`engine`, `threshold`, `architecture`, `kiln`, `vault`, `calibrate`, `ensure`) while enforcing corporate buzzwords (`leverage`, `seamless`, `robust`, `comprehensive`, `paradigm`, `mission-critical`), triads, dramatic imagery metaphors, and the statistical `ai-word-bank`. |
| `default` | `technical` | Code-repository documentation: keeps high-signal words and phrases; exempts ambiguous technical words and functional list/range/role constructions. |
| `email` | none | Permits technical vocabulary, scheduling ranges, and alternatives; retains prose constructions and house tells. |
| `product-answer` | none | Permits the same technical vocabulary and instructional formatting as `default`. Separate pack so future measured changes remain explicit. |

When `--register auto` is passed, `detect_register` resolves each file in priority
order:

1. Explicit document directive: YAML frontmatter `deai_register:` / `deai-register:`
   or `<!-- deai-register: NAME -->`.
2. Explicit folder intent: `drafts/`, `essays/`, `readings/`, `manuscript/`,
   `chapters/`, `letters/` resolve to `all`; `email/` / `emails/` resolve to
   `email`; `product-answers/` resolves to `product-answer`.
3. Rich deliverable formats (`.pdf`, `.docx`, `.pptx`, `.rtf`, `.odt`) resolve
   to `briefing`.
4. Repository technical documentation (`README*`, `CHANGELOG*`, `ARCHITECTURE*`,
   `CONTRIBUTING*`, `CLAUDE.md`, `AGENTS.md`, `SECURITY.md`, `LICENSE*`, `docs/`,
   `.handoff/`, `.manna/`, `specs/`, or files inside a Git repository with a
   software manifest) resolves to `default`.
5. Standalone prose documents outside code repositories resolve to `briefing`.

The `default` pack (opt-in since 2026-12-12) cannot infer whether `"robust"` is
literal or promotional from one word. Its whitelist exempts that ambiguous word
rule. It still catches high-signal phrases such as `"it is worth noting"` and
`"let me explain"`. Code fences (backticks and tildes), inline code, YAML
frontmatter, HTML comments, URLs, and newsletter button markers are excluded.
Source offsets stay intact; removed code cannot join a phrase. Curly apostrophes
match straight apostrophes. This is a prose linter, not a parser for arbitrary
source-code files.

## Attributed quotes and visible waivers

Verbatim external quotations can be masked with an explicit source attribution
(at least 3 non-whitespace characters; unattributed tags are ignored):

```markdown
<!-- deai-quote: SEC Form 10-K (FY2025), Item 7 -->
Management plans to leverage robust omnichannel synergies across key markets.
<!-- /deai-quote -->
```

Intentional rule exceptions can be waived visibly on the same or following line
(or across the whole file with `deai-allow-doc`), requiring a known rule ID and
a concrete reason of at least 8 non-whitespace characters:

```markdown
<!-- deai-allow leverage: financial debt ratio in covenant table -->
Net leverage remained below 2.4x EBITDA through Q4.
```

Waivers are never silent: every waived rule, line number, scope, count, and
reason is emitted in `files[*].waivers` and in human CLI output.

Each pack carries a complete ceiling table and an attributed whitelist.
**Briefing, email, default, and product-answer inherit the source measurements;
no independent calibration for those registers is claimed.** Whitelists are
editorial policy, not corpus statistics. A clean result is not an authorship
verdict. Poisson p-values are per-rule editing signals, not document-wide
false-positive guarantees.

## Provenance

`rules.json` pins the upstream calibration commit and SHA-256 hashes for
`scripts/lint-ai-speak.py` and `voice/ai-speak-lexicon.md`. The local
`ai-speak-lexicon.md` preserves the contrastive evidence table; the executable
rules live in `rules.json` and `packs/*.json`.

The baseline rulebook retains 47 source bans, 46 word-rate rules, and 12
construction rules, plus two editorial punctuation and phrasing bans. Original
ceilings use 110,977 words (`reference-human-corpus (60,129 words)` plus
50,848 pre-2022 Paul Graham essay words). The `tour-guide`, `personified-labor`,
and `knowing-wink` ceilings use the expanded 120,102-word reference human
corpus, with reported counts of 1, 1, and 0.

Reported ceilings retain their original rounding. The effective minimum is
one occurrence per **that rule's** measured corpus. Raw original per-rule
counts were not retained for the initial study; the catalog imports its
published measurements without claiming to have rerun that study.

**2026-12-12 corpus calibration.** 36 register-overuse rules (28 words, 5
sentence moves, 3 imagery groups: forge, masonry, machinery) were calibrated by
contrasting `synthetic-llm-longform-corpus (99,777 words)` against the
reference human baseline, where each ran 4x to 189x the human rate. Their
ceilings are computed on `corpus/reference-human-paste-cleaned.txt` (96,697
prose words with paste-shaped excerpts removed by `corpus/build_paste_cleaned.py`).
The same corpus re-measured every older rate rule. A ceiling was replaced only
where the new effective value is lower: technical dialog is instruction-heavy
(`"ensure"` runs 11.9/10k), so re-measurement may tighten a ceiling but never
loosen one. Each rule's `evidence` carries both rates. `default` and
`product-answer` exempt the imagery groups and literal engineering terms
(`threshold`, `forge`, `harvest`, `mandate`, `non-negotiable`, `high-stakes`);
`email` exempts machinery, `threshold`, `harvest`, and `mandate`.

A zero-use human rate sets the ceiling at one use per measured corpus, so a
single use passes only in documents of roughly 5,000 words or more.

**2026-12-13 imagery policy.** Every forge, masonry, and machinery metaphor
word in non-technical prose is tier 1: 47 words that previously counted toward a
group ceiling, plus `forge`, `furnace`, `crucible`, `alchemy`, `white-hot`,
`threshold`, `sanctuary`, and `subterranean`. The three group rules were
retired so each member flags individually in longform prose. Each rule's
`evidence` cites its `synthetic-llm-longform-corpus` and
`reference-human-corpus` counts. Technical registers (`default` and
`product-answer`) exempt all three groups; `briefing` exempts literal physical
and engineering nouns while keeping dramatic metaphors (`alchemy`, `crucible`,
`furnace`, `cathedral`, `scalpel`) banned; `email` exempts the machinery terms.

**2026-12-13 lexical word bank.** Two public AI-overuse inventories (a
published overuse list and `Wikipedia:Signs_of_AI_writing`) were stratified by
pre-AI English frequency using Google Books 2015-2019 and `wordfreq` for single
words (taking the higher rate). Terms at or above 0.493 per 10k stayed
unrestricted (39 words, 11 phrases), matching a 5% false-positive budget on
1,041-word essays.

Banning every rarer term individually would flag roughly 96% of human essays as
per-word risks accumulate. Instead, the rarest 157 terms whose combined rate
fits within the 5% budget are tier-1 bans, while the remaining 289 terms form
`ai-word-bank`, a single rule with one shared allowance. Any member may appear,
but the bank flags when aggregate usage is improbable at the human rate
(29.34/10k, roughly 3 per 1,000 words; `synthetic-llm-longform-corpus` runs
100-135/10k).

The bank also runs one family-wise repeat test against leaning on favorite
modifiers: under each member's own human rate, it computes the probability that
any member reaches the most-repeated member's count. In a 1,000-word essay one
`"quietly"` passes and two flag; at 10,000 words three still pass because human
repetition scales with length. Together the two tests flag 91 of 98
essay-length synthetic samples at roughly 7% on human essays. Findings carry
`bank.members_used`, `bank.repeated`, `bank.over_allowance`,
`bank.repeat_p_value`, and `bank.repeat_cuts_needed`; text output leads with the
exact cut guidance. The validator requires member rates to sum (`math.fsum`) to
the ceiling and members to rebuild the rule pattern. Technical packs (`default`
and `product-answer`) exempt the bank; `briefing` enforces it.

## Weekday and nocturnal clock staging

`faux-mundane-weekday` and `nocturnal-clock-cliche` are Tier-1 house bans in all
five registers, with no register exemptions. The weekday rule covers indefinite
staging, mundane modifiers, hyphenated weekday-part compounds, and abstract
framing across all seven weekdays. Definite and recurring calendar phrases such
as `on Tuesday morning`, `last Wednesday afternoon`, and `every Friday morning`
remain legal.

The clock rule covers odd-minute stamps from 1 through 4 a.m. (excluding minutes
00, 15, 30, and 45), attributive 2/3 a.m. phrases, and bare `at 2am` / `at 3am`.
Non-attributive `:00` times and ISO timestamps remain legal. Bare whole-hour times
also remain legal with UTC, GMT, ET, CT, MT, PT, EST, EDT, CST, CDT, MST, MDT, PST,
or PDT, including dotted `a.m.` spellings. These exemptions apply to the bare
whole-hour form; odd-minute and attributive forms still flag. Reasoned
`deai-allow` waivers work for both rules and appear in the receipt.

## Adding a measured tell

**2026-12-16 construction calibration.** Seven rules use the pinned 96,697-word
paste-cleaned corpus: `triad` now counts a comma list of three or more items as
one full-span hit (16 human hits). Four Tier-2 rules measure filler conjunctions:
`as-well-as` (10), `alongside` (8), `along-with` (1), and `together-with` (0).
Tier 3 adds `and-and-chain` (20), a three-word conjunction chain excluding common
function words, and `clause-pileup` (60), a sentence span with at least 45 words
and three commas. These remain measured rate rules. The zero-count rule uses
the existing one-hit corpus floor. Technical packs exempt `alongside` and the
three syntax rules; all other packs enforce all seven. The other three filler
conjunctions remain active everywhere. The catalog contains 370 rules (270 Tier 1, 80 Tier 2, and 20 Tier 3).

Measure the proposed pattern on a corpus whose provenance you can attest:

```bash
agent-do deai measure corpus.txt --rule-id new-tell \
  --pattern '\bnew tell\b' --source 'Reference corpus provenance and date' --json
```

The returned `measurement` is ready to insert into `rules.json.measurements`
under a descriptive key. It includes counts, word denominator, exact pattern,
UTC measurement date, and file hashes. It does not certify authorship for you.
Repeated identical files and empty prose corpora are refused.

1. Add a rule with a stable `id`, `label`, regex `pattern`, `tier` (2 for words,
   3 for constructions), and evidence citation to `rules.json.rules`.
2. Add its `{per_10k, measurement}` reference to each pack's `ceilings`.
   Copy the measured rate exactly. Exempt a register only through an attributed
   whitelist entry with a reason.
3. Run `agent-do deai validate` and `python3 tests/test_deai.py` from the repo.

No engine edit is needed. Validation rejects bare rates, missing denominators,
unknown measurements, rates that differ from the evidence, and changed
patterns without a matching measurement. Tier 1 is the imported never-use
policy, not an escape hatch for new unmeasured tells. New tells use the
measurement workflow above.

The engine uses a stable Poisson tail calculation, including long inputs where
naive summation underflows. It reports all findings without a result cap.

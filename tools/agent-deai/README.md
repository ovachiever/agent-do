# deai

Offline prose lint with explicit register policies. Core lint needs only
Python 3.10+; the commit-time guard also needs Git. No network calls or prose
input rewrites.

```bash
agent-do deai lint draft.md            # all pack, every rule
agent-do deai lint README.md --json
agent-do deai lint - --register product-answer --json < answer.md
agent-do deai packs --register email --json
agent-do deai validate
```

Exit codes: **0** clean, **1** prose findings, **2** input or rule-data error.
`--json` emits `deai-result-v1`, including every file and every occurrence's
original line, column, and text. `success` says whether the command ran;
`clean` says whether lint passed. Errors never report a clean result.

## Commit-time guard

```bash
agent-do deai guard check --json
agent-do deai guard install
agent-do deai guard install
```

The Git pre-commit guard runs for every harness, including Codex, Droid, and
Cursor. It uses the same deai engine and defaults to the strict
`all` pack. It checks the complete staged versions of added or modified
`.md`, `.markdown`, `.rst`, and `.txt` files, including rename destinations.
Unstaged edits and untracked files do not enter the check. Deleted files,
symlinks, and binary content are not linted. Names with spaces or newlines are
supported. No prose or index entries are rewritten.

`guard check` always exits **0**. Findings and unavailable checks print warnings;
JSON reports `success: false` and `clean: false` on errors. JSON includes all
findings, source blob IDs, skipped files, and errors. A successful empty or clean
check is silent without `--json`. Other deai commands retain their exit codes.

`guard install` respects Git's hook directory, including `core.hooksPath` and
linked worktrees. It inserts one managed block immediately after a shell hook's
shebang, so hooks ending in `exit` still run the check. Repeated setup is
idempotent, and choosing another register updates that block. Existing hook
logic and exit status remain intact. Setup errors exit **2**. Symlinked and
non-shell hooks are refused without changes; their owner can integrate
`agent-do deai guard check` as an advisory call. The guard never weakens an
existing commit gate.

## Register policies

| Pack | Policy |
| --- | --- |
| `all` | Every rule, nothing exempted. The default when `--register` is omitted (Erik, 2026-12-12). `essay` is an alias kept for installed hooks and scripts. |
| `default` | Keeps high-signal words and phrases; exempts ambiguous technical words and functional list/range/role constructions. |
| `email` | Permits technical vocabulary, scheduling ranges, and alternatives; retains prose constructions and house tells. |
| `product-answer` | Permits the same technical vocabulary and instructional formatting as default. Separate pack so future measured changes remain explicit. |

The `default` pack (opt-in since 2026-12-12) cannot infer whether "robust" is literal or promotional from one
word. Its whitelist exempts that ambiguous word rule. It still catches
phrases such as "it is worth noting" and "let me explain". Code fences
(backticks and tildes), inline code, YAML frontmatter, HTML comments, URLs,
and Substack button markers are excluded. Source offsets stay intact; removed
code cannot join a phrase. Curly apostrophes match straight apostrophes.
This is a prose linter, not a parser for arbitrary source-code files.

Each pack carries a complete ceiling table and an attributed whitelist.
**Email, default, and product-answer inherit the source measurements; no
independent calibration for those registers is claimed.** Whitelists are
editorial policy, not corpus statistics. A clean result is not an authorship
verdict. Poisson p-values are per-rule editing signals, not document-wide
false-positive guarantees.

## Provenance

`rules.json` pins the source repository commit and SHA-256 hashes for
`substack-writings/scripts/lint-ai-speak.py` and
`voice/ai-speak-lexicon.md`. The local `ai-speak-lexicon.md` is an unchanged
historical evidence snapshot; its relative links refer to that source repo.
The executable rules now live here. The Substack entry point delegates to
`agent-do deai lint --register essay` (alias of `all`) and keeps its optional word-hunt review
advisory. That feed does not become automatic bans.

The migration retains 47 source bans, 46 word-rate rules, and 12 construction
rules. It also enforces the two existing essay house bans named above, which
the old script omitted. Original ceilings use 110,977 words (60,129 certified
Erik session words plus 50,848 pre-2022 Paul Graham essay words). Tour-guide,
personified-labor, and knowing-wink ceilings use the later 120,102-word
certified corpus. Their reported counts are 1, 1, and 0.

Reported ceilings retain their original rounding. The effective minimum is
one occurrence per **that rule's** measured corpus. Raw original per-rule
counts were not retained for the older study; this migration imports its
reported measurements and does not claim to have rerun that study.

**2026-12-12 promotion (Erik).** 36 costume rules (28 words, 5 sentence
moves, 3 imagery families: forge, masonry, machinery) came from AI-written
astrology reading books, where each ran 4x to 189x Erik's rate. Their
ceilings are computed on `substack-writings/voice/corpus/erik-chat-paste-cleaned.txt`
(the certified chat minus paste-shaped messages; `build_paste_cleaned.py`
rebuilds it). The same corpus re-measured every older rate rule. A ceiling
was replaced only where the new effective value is lower: Erik's chat is
instruction-heavy ("ensure" runs 11.9/10k), so it may tighten a ceiling but
never loosen one. Each rule's `evidence` carries both rates. Default and
product-answer exempt the families and literal technical words (threshold,
forge, harvest, mandate, non-negotiable, high-stakes); email exempts
machinery, threshold, harvest and mandate.

A zero-use human rate sets the ceiling at one use per measured corpus, so a
single use passes only in documents of roughly 5,000 words or more.

**2026-12-13 ban (Erik).** Every forge, masonry and machinery imagery word
is now tier 1: 47 words that only counted toward a family, plus forge,
furnace, crucible, alchemy, white-hot, threshold, sanctuary and subterranean.
The three family rules are gone, since each member flags on its own. AI
draws on these words too often for any use to pass. This is Erik's ruling,
the one exception to the measured-tell workflow below; each rule's evidence
cites its book and chat counts. Writing that needs them gets its own pack.
Default and product-answer still exempt all three groups; email exempts the
machinery words.

**2026-12-13 AI word lists (Erik).** Two published lists (a scribd overuse
list and Wikipedia's Signs of AI writing) were sorted by how common each term
is in ordinary pre-AI English: Google Books 2015-2019, plus wordfreq for single
words, taking the higher rate. Terms at or above 0.493 per 10k stayed legal
(39 words, 11 phrases). That line is where a ban would misfire on 5% of
1,041-word essays (the mean essay length).

Banning every rarer term one by one would have flagged about 96% of human
essays, since small per-word risks add up. So the rarest 157 terms, whose
combined rate fits the same 5% budget, are tier-1 bans. The other 289 form
`ai-word-bank`, one rule with a shared allowance. Any member may be used, but
the bank as a whole flags when its total is improbable at the human rate
(29.34/10k, about 3 per 1,000 words). AI reading books run 100-135/10k.

The bank runs a second test against leaning on favorites. Under each member's
own human rate, it asks how likely it is that any member reaches the
most-repeated member's count. That is one family-wise test, not one per word.
In a 1,000-word essay one "quietly" passes and two flag; at 10,000 words
three still pass, because human repetition grows with length. Together the two
tests flag 91 of 98 essay-length AI book pieces, at about 7% on human essays.
Findings carry `bank.members_used`, `bank.repeated`, `bank.over_allowance` and
`bank.repeat_p_value`; text output leads with the reason. The validator
requires member rates to sum (`math.fsum`) to the ceiling and members to
rebuild the rule pattern. The bank's measurement lists every member with its
own rate. Technical packs
exempt the bank and literal business terms (onboarding, deliverables, KPIs).
Evidence and scripts: `substack-writings/voice/deai-evidence/2026-12-13/`.

## Adding a measured tell

Measure the proposed pattern on a corpus whose provenance you can attest:

```bash
agent-do deai measure corpus.txt --rule-id new-tell \
  --pattern '\bnew tell\b' --source 'Certified corpus, approval and location' --json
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
the old summation underflowed. It reports all findings without a result cap.

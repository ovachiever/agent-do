# Manna report read contract

Source work: `mn-42501b`. Contract: `manna-reports/1`. Event projection:
`manna-report-event/1`. The answering binary advertises the read contract in
`manna managed doctor --json` under `commands.manna.capabilities`.

Reports are available before completion. Managed submissions retain their
existing authoritative `Submission` in `.manna/managed.json`, including full
text, author, attempt, source revision, correction and submission history.
Acceptance remains in the existing managed record. There is no new report store.

## Existing verbs extended

| Verb | Delivered behavior |
| --- | --- |
| `submit <id> --report <file\|-> [--revision <ref>] [--evidence <receipt>]...` | Existing managed submission behavior, plus optional ordinary reports. Evidence references are repeatable and optional. Revision is resolved to a commit; evidence strings are recorded claims, not independently verified tests. |
| `show <id> [--json]` | Existing issue/age/children fields plus a bounded `reports` summary. |
| `show <id> --report [--submission <key>] [--json]` | Complete selected report, history references, corrections, reviews and event references. Defaults to the latest recorded report. An unknown explicit key fails. |
| `state [--json]` | Existing canonical board model plus per-item report summaries and the board report overview. |
| `state --reports-only [--json]` | Constant-size board report overview, without Git history, Coord or drift scans. |
| `estate [--json]` | Each available board includes that same canonical report overview. Python forwards the Rust projection instead of deriving review decisions. |
| `managed history <id> [--json]` | Existing raw managed record and lifecycle history remain available, including ordinary report events. Malformed journal lines now refuse the read rather than quietly omitting history. |

`done`, `accept`, `assess`, `managed correct` and their authority requirements
are unchanged. No new top-level verb is introduced.

## Ordinary work and the earlier report-at-done requirement

A claim holder can run `submit` before `done` on ordinary work. This stores one
`Submission` with `status: reported` in the existing lifecycle journal's
`report` event. The existing intent transaction makes the append recoverable;
`managed recover <id>` remains the supported recovery verb. No `ManagedRecord`,
coordinator grant, required check or acceptance is created. `assess` still says
the item is unmanaged, and its ordinary completion paths remain valid. Reporting
is optional and does not become a prerequisite to completion.

This delivers the older order's durable full report, readable after completion,
and also makes it available beforehand. Capture and completion are separate
existing operations; `done --report` is not introduced. A completed historical
item with no recorded report honestly has a count of zero. This change does not
reconstruct reports from terminal transcripts or prose in old handoffs.

Ordinary resubmission preserves the earlier report and gets a new submission
key. Reports under the same claim share an attempt; a changed claim incarnation
advances it. The event records the public claimant and `claimed_at`, never the
claim token or proof. A released claim's old report is no longer current.
Putting an item under managed closure later does not erase its ordinary reports.

## Summaries and complete reads

`reports` on `show` and each `state` issue contains:

- `contract`, `work` (`board_id`, `issue_id`, canonical `manna://` URI), and
  `availability` (`available`, `incomplete`, or `unavailable`). A legacy board
  without federation retains null board identity instead of an invented route.
- `mode`, report `count`, and `latest`. The latest reference contains `id`,
  `mode`, `attempt`, `by`, `at`, `revision`, `submission_status`, `decision_status`,
  `current`, `report_bytes`, `evidence_count`, and `correction_requested`.
- `read`: an argument array for the existing Manna CLI, executed at the resolved
  authoritative board. Each report reference includes its exact submission key.

No report body, correction prose, acceptance evidence or history list is included
in a roster summary. Its size is independent of report length and revision count.
The existing sidecar/journal storage is still read locally; this is a bounded
wire projection, not a new paged storage engine.

The board overview has `reported_items`, `report_count`, `decisions` (counts by
the latest report's decision status), `board_id`, `availability`, and an argument
array to read canonical item state. It remains constant in size as report history
grows. `estate` does not replicate item reports or reconstruct their lifecycle.

`show --report` adds `report_detail`, containing:

- `selected`: the selected reference plus verbatim `text`, complete latest
  `correction`, submission `evidence`, and attributable `acceptances`.
- `history`: every report reference, including superseded attempts and reports.
- `events`: the item's lifecycle event projections. Repeated corrections remain
  readable here even though `Submission.correction` holds the latest correction.
- `unbound_acceptances`: historical verdicts that cannot name a known submission.
  They are preserved and never attached to a guessed report.
- `work_status`, `availability`, and `pending_transactions`.

`decision_status` is one of `awaiting_review`, `partially_accepted`, `accepted`,
`correction_requested`, `superseded`, `not_required` (ordinary work), `unknown`,
or `unavailable` (incomplete transaction). `accepted` means the existing required
checks name this exact current submission and attempt at the pinned target.
It is separate from issue completion. A correction retains the same submission
key; resubmitting creates a new key and old verdicts do not carry forward.
Historical acceptances expose both their full decision and whether they count
now. Missing source revisions and missing evidence remain null/empty, never
manufactured from HEAD or an item's `done` status.

Old submissions without IDs retain the existing `legacy:<attempt>:<timestamp>`
key. A source read error is `unavailable`, not a zero count. Detail reads refuse
unreadable sources. Pending transactions remain visibly `incomplete`; clients
must not use their provisional decisions to create automatic obligations. The
existing managed summary stays available to older clients if only the report
journal is damaged. Board cache signatures include managed records, lifecycle
events and transaction intents, so a report-only change invalidates cached state.

## Event/reference contract for the team lane

Every event projection carries `contract`, `work`, `id`, `action`, `by`, `at`,
`authority`, `attempt`, `submission`, `mode`, `revision`, `supersedes`, `reason`,
`evidence`, `check` and `target_sha`. Fields not recorded for that action are null.
`id` is the existing durable transaction ID. Deduplicate by authoritative board
identity plus event ID, never by displayed author, title or timestamp. Older
unkeyed audit lines retain a null ID and cannot supply an automatic routing key.

| Action | Meaning for a future routing consumer |
| --- | --- |
| `submit` | A managed result awaits review; the event identifies its exact submission and source revision. |
| `correct` | A correction targets the same submission; the reason and author remain in history. |
| `accept` | One named check was accepted for the named submission at its target SHA. This alone does not prove completion. |
| `report` | An ordinary optional report was captured. It creates no supervisor or review requirement. |
| `release`, `claim`, `close`, other existing events | Preserve their original lifecycle meaning; nullable references are not invented. |

Managed report text is not repeated in events. Ordinary report text lives once
in `report.detail.report`; its public event projection omits the body. A failed
transaction remains recoverable through the existing intent mechanism, which
preserves its event ID. Scheduling, recipient resolution, notification delivery
and obligation creation belong to the team lane. This change starts none of them.

## Executed consumer fixtures

`tools/agent-manna/tests/reports.rs` drives real CLI commands on disposable Git
boards and identities. It covers before-done reads, repeated corrections, new
source revisions, historical reads, acceptance, ordinary completion, claim
attempts, transaction recovery, missing legacy evidence, source failures, and
reports larger than 1 MB without body replication into summaries.

`tests/test_manna_serve.py` includes
`DerivationTests.test_report_contract_is_shared_by_show_state_and_estate_without_report_bodies`.
It supplies a large-report consumer fixture, executes `show` and the real estate
entry point, compares estate's overview with Rust state, and checks invalidation
for all report source files. Holy consumers can use these same fixture shapes;
rendering belongs to their own source orders.

**TL;DR (12th grade):** Full reports are available before and after completion.
Board lists carry small references and truthful review status; opening a report
loads its text and history. Ordinary workers can save a report without acquiring
a supervisor or changing how their work is completed.

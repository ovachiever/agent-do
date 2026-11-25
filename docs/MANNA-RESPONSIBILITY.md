# Manna responsibility and authority

Contract: `manna-responsibility/1`. Source lane: `mn-8af047`.

Manna records responsibility in `.manna/coordinators.json` alongside the existing
grants, with the existing board lock, `managed-intent.json` transactions and
`lifecycle.jsonl` audit. Appointing or transferring a lead starts no worker,
changes no claim, edits no checkout and grants no additional permission.

## Authority and compatibility

Use the canonical project's active `coord-project/1` route. Read
`agent-do coord project inspect --json` for its `project.board_id`,
`project.authority_id` and `project.root`. Run mutations at that root. A linked
checkout can use Coord's routing/directory operations, which resolve the
canonical board. A copied board or disconnected host cannot elect a substitute
authority. The first responsibility operation pins the route in the coordinator
sidecar; a different local route cannot overwrite it.

Upgrade supported Manna, Coord and host consumers before enabling responsibility
in a project. `manna managed doctor` and `coord project inspect` advertise the
contract. The coordinator sidecar becomes schema 2 when capabilities or
responsibility are used. Updated readers reject unknown versions, unknown grant
fields, malformed or empty sources. Legacy schema 1 grants keep their existing
managed lifecycle powers and acquire no appointment or delegation powers.
Old Manna binaries that predate these guards are not compatible writers. This
source change does not install binaries or certify a live project's writer set.

The authenticated caller comes from the existing Manna identity resolver. JSON
requests cannot supply an acting principal, operator flag, model, role or host
identity. A target principal contains the exact public `session` and `proof`
returned by `manna identity`; these are identifiers, not raw credentials. Targets
must already be bound in Coord, operator-issued grants or appointment history.
A missing outgoing lead never prevents an authorized transfer.

Only the operator's supported identity path can create root grants:

```sh
agent-do manna coordinator grant --session SESSION --proof SHA256_PROOF \
  --track ITEM_TRACK --capability appoint --capability transfer \
  --delegable appoint --reason 'Coordinate this track'
```

`--project` explicitly covers the project. `--item` and `--track` are repeatable.
Omitting capabilities retains the legacy powers: `configure`, `review`, `accept`
and `release`. Explicit capabilities replace that default. The supported power
names are `configure`, `review`, `accept`, `release`, `appoint`, `transfer`,
`staff`, `scope`, `integrate`, `pause`, `stop`, `publish` and `deploy`.
Naming a future consumer's capability does not implement or invoke its effects.
Publishing, staffing and deployment never follow from appointment alone.

`coordinator revoke GRANT --reason TEXT` prevents future use of that grant and
its descendants. It does not retroactively erase valid decisions. Existing
submission, correction, target and attempt checks still determine whether a
recorded acceptance counts.

## Appointment and transfer

```sh
agent-do manna lead apply --request request.json --json
agent-do manna lead directory --json
agent-do manna lead show mn-123abc --json
```

Example request shape (replace the identity/route values with observed facts):

```json
{
  "contract": "manna-responsibility/1",
  "board_id": "mb-0123456789abcdef0123456789abcdef",
  "authority_id": "authority-0123456789abcdef0123456789abcdef",
  "operation_id": "appoint-api-lead-1",
  "action": "appoint",
  "selections": [
    {"scope": "track:mn-123abc", "expected_generation": 0}
  ],
  "mode": "lead",
  "principal": {"session": "EXISTING_SESSION", "proof": "EXACT_PUBLIC_SHA256_PROOF"},
  "authority_refs": [],
  "briefs": [".handoff/api-brief.md"],
  "area": "API",
  "reason": "Keep API decisions and review together"
}
```

Selectors are `item:<full-id>`, `track:<full-id>`, `project` or `coordinator`.
Only actual items/tracks are accepted. A named area labels the concrete selectors;
it creates no board object. All selections in one request succeed together or
none do. One principal may hold any number of scopes. Each selector keeps its
complete history and monotonically increasing generation.

Resolve an item's current responsibility in this order:

1. Explicit item appointment, including `mode: independent`.
2. Its track's appointment.
3. The project default.
4. Independent work with no lead.

An explicit independent item uses a null principal and suppresses inherited
oversight. `mode: inherit` records removal of that override and restores fallback
resolution. The `coordinator` selector is optional oversight and never enters
this precedence chain or supplies a second mandatory reviewer.

Use `action: transfer` with the exact existing generation to replace an occupied
selector, including changing its briefs, clearing it or making an item
independent. An `appoint` against an occupied selector returns `scope_conflict`.
Even a transfer back to the same person advances generation. An ordinary
appointment needs `appoint`; replacement needs `transfer`, covering every
selected scope. These administrative powers are independent standing grants.

`authority_refs` optionally cites the target's already-issued grants and verifies
their proof and scope. It creates no grant. The directory also derives the
principal's current effective capabilities from all live grants.

`operation_id` is a stable request identity (1-128 ASCII letters, digits, `_`,
`-`, `.`, `:`). The same actor and identical request return the original receipt.
Reusing an ID with changed content or a different actor returns
`operation_conflict`. A replay never transfers twice.

## Bounded delegation

`manna lead delegate --request FILE --json` uses the same contract, board,
authority and operation IDs. Its fields are `parent` (grant ID), `principal`,
`scope` (`project`, `items`, `tracks`), `capabilities`, optional `delegable`,
optional `appointment` (`scope`, `generation`) and `reason`.

The caller must hold the exact live parent grant. The child's scope and powers
must fit inside the parent's scope and **delegable** powers. Its own delegable
powers must fit inside its granted powers. Revoking any parent stops descendant
use. For supervised decisions the delegation must bind the responsible lead's
exact current appointment generation across its entire scope. A delegated actor
can further delegate only when explicitly permitted and within that same binding.
Transfer fences these delegated future decisions without deleting their history.

Ordinary broad grants do not let a project coordinator override a narrower lead's
review. The operator, current lead with the required power, or an expressly
delegated actor bound to that lead generation may perform the corresponding
managed decision. Required acceptance cannot be supplied by the current author.

## Effects, recovery and later consumers

Every mutation uses the existing Manna board lock. Scope changes additionally
hold the canonical Coord project gate and recheck the route there. Managed
decision commands honor the recorded route at their locked effect boundary.
Lock order is **Manna board → Coord project gate → Coord ledger**. No model work,
test execution or remote connection belongs inside these locks.

`DecisionFence` contains the work ID, influencing selector generations and exact
acting principal. Existing managed decisions sample it before waiting for the
board lock and compare it at effect. `managed::with_authority_effect` rechecks
the current capability, incomplete intents and fence under the board lock before
calling a short effect callback. Transfer, including away and back, makes an old
decision fail. Acceptances record the reviewer's fence as issuance evidence;
ordinary transfer does not change their existing content/attempt/target validity.

`manna lead check ITEM --capability POWER --json` returns `authorized`, the bound
principal, authority/fence, board/route and exact source hashes. It is a read
snapshot, not a transferable authorization token. Coord's reservation release
uses this result for schema 2 and verifies all hashes again under the Manna lock.
It never supplies an alternate caller to Manna.

Team, pause and MI consumers must establish the canonical route, hold the project
gate across the consequential effect, and check pause/assignment/reservation,
submission/review, target and policy alongside the authority fence in the same
final critical section. Build candidates and do expensive validation first.
The `with_authority_effect` callback is the Manna extension point; this lane does
not implement team execution, pause transitions or MI's approval policy.

A durable lifecycle intent is the committed decision to finish that transaction.
A partial write blocks affected operations. `manna managed recover board`
rechecks actor/operator and recorded project route under the lock, finishes the
exact durable outcome and triggers catch-up reconciliation for responsibility
transactions. Historical approvals remain attributable when recovered after a
later ordinary transfer. Recovering never invents a new authorization.

New lead commands return the contract and a machine-readable refusal `reason`,
including `invalid_work`, `invalid_scope`, `invalid_principal`,
`missing_authority`, `scope_conflict`, `stale_appointment`, `operation_conflict`,
`authority_unavailable`, `incomplete_transaction` or `source_unavailable`.

## Directory and Coord attention

`manna state --json` and therefore `manna estate --json` include a shared
`responsibility` directory and each issue's resolved responsibility. The directory
includes appointment history, briefs, grants/effective powers, current review
references, route and source availability. Reports remain in managed storage.

`manna lead directory` is a board-only read so Coord can consume it without a
recursive subprocess/lock cycle. Its Coord source is explicitly unavailable.
`coord lead directory` adds current exact-proof recipients, presence and unresolved
drop IDs. No matching record, stale/quiet presence, verified death and a reported
unavailable host are distinct facts. Closing a view changes none of these records.
An unreadable authority source is never displayed as independent work.

```sh
agent-do coord lead route mn-123abc .handoff/question.md \
  --operation question-1 --note 'Decision needed on the API boundary' --action
agent-do coord lead sync --json
```

Route resolves Manna's current lead, verifies the exact source hashes again under
the Manna/Coord locks, and records an ordinary Coord drop. It binds the principal,
scope, generation, work and author. A missing lead leaves a visible pending drop.
Once recorded, its recipient is preserved, including transport attempts already
at `dispatch-started`. New exchanges resolve the successor. A retry of the same
route operation returns the original drop, even after transfer.

Every durable appointment/transfer receipt is also the recoverable source of
catch-up events. The successful Manna command asks Coord to materialize them after
releasing the board lock. A failure there returns a pending result with the exact
`coord lead sync` remedy. Reconciliation creates stable, deduplicated drops for
current responsibility and links back to the directory and pending work. It does
not rewrite old authors, recipients, acknowledgments or wake attempts. A controller
should reconcile these durable events on startup/reconnect; no model polling or
new service is required. Bell, dispatch, acknowledgment and resolution keep their
existing `coord-wake/1` meanings and confer no decision authority.

## Executable verification

Focused commands from the repository root:

```sh
cargo test --manifest-path tools/agent-manna/Cargo.toml --test responsibility
cargo test --manifest-path tools/agent-manna/Cargo.toml --lib managed::
cargo test --manifest-path tools/agent-manna/Cargo.toml --lib state::
python3 tests/test_coord_v2.py
python3 tests/test_coord_anchor.py
agent-do harness contracts validate --strict
agent-do harness contracts drift --tool manna --json
agent-do harness contracts drift --tool coord --json
```

Use the repository's configured Python environment for PyYAML-dependent checks.
The responsibility integration suite executes real Rust CLI and Coord commands
against disposable boards, homes, identities and Git stores. Root grants are
explicit fixture data, never spoofed operator terminals. It exercises precedence,
independence, multi-scope atomicity, bounded delegation, transfer races, stale
decisions, retained approvals, source failures, recovery and delivery continuity.
Native cross-lab runtime delivery and Holy's installed visual acceptance remain
separate field work, including `mn-4b6b2c` in Holy. No installed app, new live
session, network model job or production project migration is part of this suite.

**TL;DR (12th grade):** Responsibility lives in Manna and transfers without moving
workers or losing approved work. Permission comes from explicit grants. Decisions
check the current lead generation before taking effect, while Coord brings the
successor the work that still needs attention.

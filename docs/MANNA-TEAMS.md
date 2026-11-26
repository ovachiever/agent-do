# Teams core contract

`manna-teams/1` extends the existing Manna managed sidecars with durable staffing
intent. Manna owns work and eligibility, Coord owns editing reservations and
attention, and Holy owns execution and its session journal. The source delivery
is mn-2a1305; independent review and installed acceptance are separate.

## Storage and compatibility

Runs, assignments, launch observations, controls, admission receipts and semantic
operation results live in `managed.json.teams`. The existing managed transaction
intent, atomic replacement and lifecycle journal carry their mutations. There is
no second board, report store or scheduler. The first Teams mutation upgrades the
managed sidecar to version 2. A pending Teams transaction uses intent version 2.
Older Manna/Coord writers refuse these versions instead of dropping new fields.
Unknown fields and unsupported versions fail closed.

The old MI writer explicitly refuses Teams boards. Its consumer must adopt the
final-effect interface below in mn-5e2dcf before it can land their work. Existing
non-Teams repositories keep their ordinary integration behavior. This delivery
does not enable integration or migrate a live project.

Mutation lock order is Manna `board.lock`, the canonical Coord project lock, then
the canonical Coord data lock when a reservation or ref effect needs it. Board
commands run at the canonical checkout. A worker's `checkout` is separately
resolved and checked by the existing reservation contract.

## Requests, assignments and intents

All mutation requests carry `contract`, `board_id`, `authority_id` and a stable
`operation_id`. Exact repeats return the original result; changed content or
actor under that identity is refused. CLI operations accept JSON through
`--request <path|->` and support `--json`.

`manna teams plan` additionally takes `mode: item|team|track`,
`surface: holy|standalone` and `selections`. A selection contains `item`,
`work_order: {path,digest}`, `host`, `runtime`, optional dispatch configuration,
and the editing `paths`. Staffing requires current `staff` authority and sealed
orders. A run references stable assignments, not ticket claims. Overlapping
requests reuse the same assignment only for the same root selection, surface,
execution intent and track-versus-item mode. An individually selected child
cannot converge onto a track assignment that already selected it, even with
matching execution settings. The reverse overlap also refuses with
`assignment_conflict`. Changing selected scope requires explicit reassessment.
Pausing any referencing run blocks that assignment.

One-worker track staffing freezes the actionable child set and each child's
order. It uses existing `track::track_children` eligibility and order within that
set. Added children are not silently staffed. Only one unfinished child can be
admitted. Changed, removed or moved selected work requires reassessment. The
assignment is done when the track is done or every child in its nonempty frozen
selection is done, even if the parent track remains open. Unselected children
do not keep its worker listening. Explicitly reassessing newly added unfinished
work resumes the assignment lifecycle.

`manna teams directory --json` projects assignments, concrete waiting reasons,
current responsibility, routing obligations and host intents:

| Intent | Host action |
| --- | --- |
| `launch` | Submit one host launch using the stable launch ID after `dispatch`. Blocked work still gets its assigned waiting session. |
| `reconcile_launch` | Read the original launch operation's result. Uncertainty is not permission to create another session. |
| `work_start` | Ask the bound worker to call `start` with the current order and checkout. No editing before `admitted: true`. |
| `recover_start` | Replay the supplied original start request against current controls. |
| `listen` | Maintain native attention delivery for the exact binding through submission, review and corrections. |
| `interrupt` | Request targeted interruption and report the actual result separately from the requested control. |

`manna teams reconcile --json` records prerequisite/scope changes and catches up
Coord obligations. A host invokes reconciliation on source changes and recovery;
this is deterministic code, not an LLM polling turn. `state --json` exposes the
same directory. Estate discovery batches constant-size Teams and report counts
through `state --reports-only --json`; these counts are not host liveness claims.

## Holy launch attestation

`dispatch` requires `assignment`, `expected_generation` and optionally
`run_generation`. It records a starting launch before the host effect. Only the
host creates the roster/session/terminal. Repeated starting or unknown launches
remain reconciliation work, never blind retries.

The operator registers a reader with `teams reader`: `host`, absolute `program`,
its `sha256`, and `expected_generation: 0`. Registration captures the operator's
canonical home. The reader is pinned by content hash and invoked only with the
fixed `assignment-receipt` verb, a clean system PATH and that home. Caller PATH,
HOME and interpreter injection variables are not inherited. This is a trusted
local adapter boundary, not a sandbox against a hostile same-user filesystem
writer. The adapter must authenticate the existing Holy host-action journal.

`teams observe <assignment> --json` reads the adapter itself. Models cannot
supply observation JSON to this command. Query fields include
`contract: manna-host-observation/1`, board and authority IDs, assignment ID,
launch ID, attempt, assignment generation, host and interruption requests.
The response echoes the contract, board, assignment, launch, attempt, generation
and host, and provides `state`, a nonempty `receipt`, `binding`, and an
`interruptions` map of request ID to actual result.

An established binding includes the exact worker `{session,proof}`, host,
runtime, native conversation, incarnation, persistent roster entry, accessible
terminal route and launch receipt. The trusted reader must attest all of them.
A provider task ID or Coord presence alone is insufficient. The core validates
the exact request association and retains the immutable established binding;
replacement requires a new explicit attempt. Unknown, absent and stopped
observations remain visible. Missing/changed readers and invalid receipts refuse
admission. `start` reads the trusted reader again, including from a CLI with Holy
closed. A last-known directory binding alone never authorizes work.

Standalone assignments instead use `teams bind` with the exact authenticated
caller plus `conversation` and `incarnation`. Ordinary non-Teams claim and report
operations retain their prior behavior.

## Admission and recovery

`teams start` takes `assignment`, `expected_generation`, optional
`run_generation`, `item`, `work_order` and canonicalizable `checkout`. It checks
current launch binding, original staffing grant, pause, order, scope, prerequisites
and the bound worker under the board lock. It records the prospective claim
before publishing it, then obtains or verifies an accepted `coord-reservation/1`
editing reservation. A final locked check verifies the unchanged claim,
assignment and reservation before returning `admitted: true`.

An interrupted start may leave a prepared claim or an actual claim without its
reservation. Both are recoverable by the original request. They are not editing
permission. Recovery does not release another claimant or adopt a manual claim.
Reserve and verify have distinct stable operation IDs. Resume refreshes the
control fence while retaining the semantic start identity.
When advancing a track, the same worker releases its own completed child's
reservation through Coord's existing owner-release operation before reserving
the next boundary. Completion and exact ownership are checked; other owners'
claims and reservations are preserved.

`teams control` takes `run`, `expected_generation`, `paused` and `reason`. Pause
blocks new launches, starts and final effects under the same locking boundary;
it does not claim an already running model has stopped. Interruption results are
`requested`, `waiting`, `interrupted`, `not_interruptible` or `unknown` and come
from the trusted observation path. `waiting` attests that there is no running
turn to interrupt; `interrupted` and `not_interruptible` also settle that request.
These results stop both host interruption intents and Coord interruption wake
demand. They do not lift a pause or claim that an uninterruptible turn stopped.
Later uncertain observations cannot reopen a settled request. `requested` and
`unknown` remain pending.

Interruption history retains its cause (`pause`, `reassessment` or
`prerequisites`), actual outcome/receipt, and optional `superseded_by` operation.
Older records without this metadata remain readable. Resume rechecks current
work and supersedes pause requests once every referencing run has resumed.
Another pause creates a new request instead of reviving history. Reassessment
supersedes prior-direction requests as it advances the assignment generation;
an ongoing pause remains in force. Neither completed assignments nor retired
launch attempts emit active interruption demand. Supersession preserves the
request and does not fabricate a successful host interruption.

`teams reassess` requires current scope/staff authority, assignment generation,
reason and the current order. An optional `selected_items` explicitly changes a
track's selected set. Every unfinished child must be actionable; dreams, tracks
and human decision/field-check items are refused. Previously selected completed
children may remain as history, but at least one unfinished actionable child is
required. Newly selected children receive their current prerequisite baseline;
retained children keep their last observation and removed children are pruned.
Selection alone does not create an `eligibility_changed` event.
`replace: true` requires confirmed absent/stopped execution
and no unresolved claim held by that assignment. Use the existing authorized
release/abandon lifecycle first where required. History remains, assignment ID
stays stable, and a replacement gets a new launch ID and attempt. Uncertainty
never proves death or authorizes replacement.

## Routing and continued listening

Submissions and corrections automatically catch up from existing lifecycle
events after their mutation. A crash between mutation and routing is repaired by
`teams reconcile` or `coord work sync`. Existing report contents are referenced,
never copied into a new store. Prerequisite transitions have stable assignment
event IDs and route to the current bound worker. The host's continued listening
intent survives an idle submitted worker and is reconstructible from records.

`coord work ask <item> --operation <id> --note <text>` records a durable question;
`--reply-to <drop-id>` preserves its reply relation and routes to the original
author. New lead attention resolves the current appointment. Transfers produce
successor attention without rewriting an earlier dispatched recipient, author,
acknowledgment or transport attempt. Duplicate attention for the same semantic
event and recipient coalesces. Distinct obligations retain distinct event IDs.

These are ordinary Coord action drops consumed by `coord-wake/1`. Acknowledgment
does not resolve them. Canonically superseded reports, completed admissions and
resolved exchanges settle their obligations while preserving delivery history.
Submission and a ref update do not mark an item done. Listening ends only at
actual acceptance/completion of the selected work or explicit execution replacement.

## MI atomic final-effect seam

`teams gate --request <path|-> --json` performs one local compare-and-swap branch
ref update, not candidate construction or a second scheduler. Its request adds
`fence` (from the assignment directory), `decision` (the current Integrate
authority fence), exact `submission`, `target: refs/heads/...`, `expected_sha`
and `new_sha`. The fence binds assignment generation, every referencing run's
control generation, exact claim and reservation ID/generation.

MI must first enforce its opt-in policy, exact-submission approval, reservation
path coverage and validated candidate. Inside the short shared critical section,
the gate checks pause, scope, sealed orders, current authority, submission,
claim, accepted reservation and expected target again, journals the intended
effect, and executes `git update-ref --no-deref`. A crash after the exact ref
effect only completes its receipt on replay, even if a pause subsequently lands.
The gate never accepts the work. No model, build, test or network operation runs
inside this final-effect section.

## Executable evidence and field boundary

`tests/test_manna_teams.py` executes real Rust/Coord CLIs against disposable
boards, homes, identities and Git repositories. Its pinned reader is an isolated
host protocol fixture. Tests cover waiting and track work, concurrent requests,
manual claims, unknown launches, forged/stale/missing receipts, host replacement,
claim/transaction/ref-effect crashes, pause races, reports, corrections, transfer,
questions, prerequisite notices and standalone compatibility. Root `test.sh`
registers the suite after the existing release build.

Holy must implement the trusted adapter and consume launch/listen/interruption
intents through its existing persistent controller and host journal. That is
the Holy runtime/control work and combined acceptance mn-4b6b2c, with direct
staffing/launch lanes mn-6b97d6 and mn-08c810 and delivery lanes mn-702ea1 and
mn-aefa29. MI consumption remains mn-5e2dcf. Source fixtures do not establish
installed launch, visible roster/terminal access, app-closed delivery or
cross-machine acceptance. Coordinate those field passes against the independently
accepted source revision; do not run them inside this core build lane.

# Managed Integration (`agent-do git integration`)

One repository opts in. Each assignment attempt gets its own worktree and
branch, bound to the exact claimant. A commit saves progress; a submission
requests integration; one integrator per repository builds the candidate
against the current target, validates that exact combined tree with the
repository's own checks, and advances the target only while it still equals
the tested base. `manna done` records closure separately; nothing here closes
an item, lands an unsubmitted commit, or deletes a branch or worktree.

Implementation: `lib/git_integration.py` behind `tools/agent-git`
(`integration` verb). Fixtures: `tests/test_git_integration.py` (run by
`./test.sh`). Items: mn-54fe40, mn-5e2dcf. The final Manna gate is
`tools/agent-manna/src/integration_cli.rs`, composed with the existing Teams
gate in `teams_cli.rs` for admitted work.

## Where things live

Everything below is shared by every worktree of one repository, because it
lives with the common git dir, not in a checkout and not in a branch.

| What | Where | Why there |
|---|---|---|
| Policy | `<common git dir>/config`, section `[agent-do "integration"]` | A tracked file is a branch policy: the branch being landed could rewrite it. The private config is per-repository, untracked, read identically from every worktree (verified), and writable only with filesystem access to the primary checkout. |
| Workspaces, queue, landing intent, audit | `<common git dir>/agent-do/integration/` (`workspaces.json`, `queue.json`, `intent.json`, `candidate.json`, `events.jsonl`, `receipts/<entry>/`) | Durable across every worktree and every session; the same place coord keeps its state (`<git dir>/agent-do/coord`). The receipts hold the report, every check log by validation pass (`check-<n>.log`, `check-<n>.pass2.log`), `candidate-drift.patch` when the checks changed the tree, and `summary.md`. |
| Pre-landing reviews | Existing `.manna/managed.json` `items[id].acceptances[].integration` | The managed decision carries the reviewer fence, exact submission and attempt, approved content, policy, target, revocation and invalidation. There is no separate approval ledger. |
| Pinned refs | `refs/integration/submissions/<entry>` (the exact submitted commit), `refs/integration/candidates/<entry>` (the tested candidate) | A worker may move its branch; recovery and audit need the commits that were actually submitted and tested to stay reachable. |
| Worker branches | `integration/<mn-id>-a<N>` | One per assignment attempt; never deleted by this tool. |
| Workspaces | `<canonical-project>/.dev/worktrees/integration-<mn-id>-a<N>` by default; configured roots retain `<workspace-root>/<repo>-<mn-id>-a<N>` | Uses the same canonical-root and placement policy as `agent-do git worktree add`, including invocation from a linked checkout or subdirectory. Existing workspace records keep their paths. |
| Candidate tree | `<canonical-project>/.dev/worktrees/integration-candidate` for a new default candidate; explicit `candidate-path` or the existing `candidate.json` path otherwise. A detached worktree carries the integrator's ownership marker (`agent-do-integration-candidate` in that worktree's private git dir). | The integrator never builds in the primary checkout or in a worker's tree, and it resets or cleans only a tree it created: a detached worktree at that path without the marker is refused and left exactly as found. |

`lib/git_worktrees.py` resolves the primary checkout from Git's common directory
and worktree facts. An unresolvable or bare-primary layout refuses with repair
guidance. Default worktrees stay inside the canonical project's `.dev/worktrees/`;
their storage is excluded through `<common git dir>/info/exclude`, without editing
tracked ignore policy. Ordinary branch names keep their spelling, with `/`
replaced by `-` only in the directory name. Occupied destinations refuse.

Explicit `worktree add --path`, `integration workspace add --path`,
`workspace-root` and `candidate-path` remain supported, including external paths.
Existing workspace records and, absent an explicit candidate policy, the saved
`candidate.json` path remain authoritative. No existing directory is moved. If
the old implicit `<parent>/<repo>-integration` directory or registration exists
without `candidate.json`, integration refuses: verify its ownership marker, then
explicitly configure `agent-do.integration.candidate-path` to that path before
continuing. It never silently allocates a replacement candidate.

Policy keys (all under `agent-do.integration.`): `enabled` (true/false),
`target` (a local branch), `check` (multi-valued; the repository's own
validation commands, run with `sh -c` in the candidate tree), `authorized-by`
(required text: who approved integration authority), `authorized-at`,
`enabled-by`, `board-id` (the canonical board's federation id, pinned at enable
time), `workspace-root`, `candidate-path`, `disabled-reason`, `disabled-at`,
`disabled-by`, `review-policy` (`checks-first` or `review-and-checks`). Any other
key makes the policy invalid. An absent `review-policy` preserves existing
`checks-first` repositories. A lead-supervised assignment requires
`review-and-checks`; independent work can use either policy. Reviewed work must
already have managed final acceptance configured. Neither a claim nor a review
enables integration on a live repository.

The policy digest (sha256 over every key and value) is what the integrator
pins. Each landing records the digest its checks ran under (`config_digest`)
and the digest in force when the ref moved (`policy_digest_at_landing`); the
integrator moves a ref only when the two are equal, so they differ only in a
record finished by recovery after a crash (below), where the record says so.

Policy states: `off` (no keys: the existing workflow is unchanged and every
`integration` verb except `config` and `status` says so), `enabled`,
`disabled` (no new dispatch, no landing; status, recovery, pending submissions
and worktrees are retained), `invalid` (every managed operation refuses and
`config` exits 1 naming the problems).

## Commands

```
agent-do git integration enable --target main --check "./test.sh" --authorized-by "operator, <date>" --review-policy review-and-checks [--workspace-root <dir>] [--candidate-path <dir>]
agent-do git integration disable --reason "pause for review"
agent-do git integration config [--json]
agent-do git integration workspace add <mn-id> [--path <dir>]      # the claimant, from anywhere in the repository
agent-do git integration workspace list
agent-do git integration submit <mn-id> [--report <file>] [--evidence <text>...]
agent-do git integration review <mn-id> --submission <id> --attempt <n> --evidence "review receipt" [--base <sha> --candidate <sha>]
agent-do git integration revoke-review <mn-id> --approval <id> --reason "reason"
agent-do git integration run [--once]                              # the integrator
agent-do git integration recover
agent-do git integration status [<mn-id>] [--json]
```

Exit codes: 0 done; 1 refused (the message says why); 2 contended or
unauthorized (another integrator holds the lock, no Manna identity in this
process, or the caller does not hold the claim). Every verb takes `--json`.

## Lifecycle and status

`status` reports one state per item, with the reason, the receipts, the open
coord drops for the item, and the exact next action.

| State | Meaning | Who acts |
|---|---|---|
| `unregistered` | no workspace yet | the claimant runs `workspace add` |
| `building` | a workspace exists; nothing queued (or the last submission was superseded) | the worker commits and submits |
| `queued` | a submission waits for the integrator | the integrator runs |
| `integrating` | a run is in progress or was interrupted | `recover` settles it |
| `landed` | the target advanced; receipts record submission SHA, candidate, integrated SHA, base, checks | the coordinator reviews and accepts in manna |
| `blocked` | with a reason (below) | named per reason |
| `superseded` | a newer submission for the same attempt replaced it | nothing; history |

Review blocks (`review_required`, `approval_stale`, `approval_revoked`,
`review_content_changed`, `review_policy_required`) are retryable and post an
existing item-addressed action drop. The next action names the submission and
attempt requiring review. Pause, waiting, stale appointment/assignment and
missing integration authority also block at the final gate. Review/revoke
decisions use the existing managed lifecycle and Teams work exchanges; they
do not create a new mailbox or accept the work.

Blocked reasons. Worker-owed reasons are routed as **action drops** addressed
to the worker on the item (`coord drop add --for-item --action`) and are not
retried until a new submission supersedes them: `conflict` (the merge onto
the target conflicts; files listed), `checks_failed` (a check exited nonzero;
log path recorded), `candidate_changed` (the checks changed the candidate
tree: HEAD, index or tracked files; `candidate-drift.patch` in the receipts
is what they left behind), `board_paths` (the branch changes `.manna/` or
`.handoff/`), `stale_submission` (the managed record's attempt or current
submission moved), `reassigned` (the claim proof changed; a superseded claim's
work is never forwarded, also when found immediately before the ref update or
while recovering an interrupted landing), `claim_changed` (the claim was
released and taken again since the submission, by the same worker included:
a submission authorizes under the exact claim it was made from, `claimed_at`
beside the proof, and one that recorded no claim incarnation fails closed),
`work_order_revised` (the handoff was resealed since the submission; the
submission answered the earlier revision), `item_closed` (done on the board).
Retryable reasons are re-attempted by the next `run` and post no obligation:
`target_checkout_busy` (the checkout holding the target has overlapping dirty
files or an operation in progress), `config_disabled`, `config_invalid`,
`config_changed` (the policy's target is no longer the one submitted against,
or the policy changed twice while it was being validated).

A landing posts an **info drop** to the worker with the receipt path. A
submission that supersedes a blocked one leaves the old drop as it is: coord
never deletes a drop, and `status` shows the open ones with their stage.

## Design, code-backed

### Canonical board, divergent copies

Manna resolves linked worktrees through the validated Git layout and primary
board (`tools/agent-manna/src/store.rs` and `federation.rs`). Managed Integration
uses the canonical root from the common Git directory: every `manna` and `coord`
call runs at the checkout that owns the common
git dir, whatever directory the caller is in; `workspace add` from inside a
worktree reports `via_worktree: true` and the canonical root. Worker copies are
never written, and a submission whose diff against the target touches
`.manna/` or `.handoff/` is refused at `submit` and again at landing
(`board_paths`): board edits (claims, seals, handoffs) belong to the canonical
checkout.

Steward handoff upgrades belong to this canonical board boundary. Before a
worker claims an item, the core can archive and reseal an eligible draft while
recording its review markers under the board lock. Enabled dispatch joins
current intake before launch. A review's `codebase_hash` describes committed
target blobs; it does not replace integration checks against the candidate tree
or authorize a worker to submit board files.

### Config trust and integration authority

The policy is read with `git config --file <common>/config` and validated on
every use: `enabled` must be a boolean, `target` a real local branch, at least
one `check`, `authorized-by` non-empty, no unknown keys, and `board-id` equal
to the canonical board's federation id when both exist. `enable` records who
ran it (`enabled-by`, the Manna session label) and when.

The integrator re-reads the policy at the start of every entry and again
after that entry's checks, under its lock, by digest over every key and
value. Disabled or invalid refuses (`config_*`, retryable); a changed target
refuses (`config_changed`). A digest that changed while the checks ran is
adopted once: the candidate is rebuilt from the current target and
revalidated under the policy now in force, both passes' check logs are kept,
and the change is recorded in the entry's `revalidations` with both digests.
A policy that changes again during that revalidation blocks the entry
(`config_changed`, retryable) instead of chasing it: a policy that moves
during its own validation is not trusted as integration authority, and the
operator settles it before the next run. Each queue entry records the digest
it was queued under, the digest its checks ran under and the digest in force
when the ref moved. (Independent review, 2026-11-03: a check that rewrote the
check list to `false` landed and reported success; it now revalidates under
`false`, fails, and blocks.)

What this does and does not enforce, plainly: this tool guarantees that the
path *it* takes never lands an untested tree, never lands a tree other than
the one its checks ran on, never lands against a base other than the one it
tested, never lands under a policy other than the one it tested under, and
never lands one submission twice. It does not stop a local process from
running `git update-ref` or editing files directly; local hooks do not either
(`coord guard install` is warn-only, by design). The audit for this path is
`events.jsonl`, the receipts, the pinned refs and the landing commit message;
anything outside it is visible in git history and nowhere else. Nothing here
rewrites a machine-wide runtime policy, and enabling a repository is a local
decision the operator records with `--authorized-by`.

The check command runs the candidate's own scripts (a submitted branch can
rewrite `ci.sh`), so it runs with the integrator's environment minus the
integrator's identity (`MANNA_SESSION_ID`, `MANNA_SESSION_TOKEN`,
`MANNA_OPERATOR`, the `CLAUDE_*`/`CODEX_*` session ids, the coord session and
pid anchors) and minus every credential-shaped variable (a name containing
TOKEN, SECRET, PASSWORD, PASSWD, CREDENTIAL, API_KEY, ACCESS_KEY, PRIVATE_KEY,
AUTH_KEY or SESSION_KEY), with `MANNA_OPERATOR=0` set. The check log names
what was withheld, never values. A check that needs a secret is handed it
explicitly in the command by the operator. This withholds, it does not
sandbox: a check can still read any file the integrator's user can read.

### What the checks validated is what lands

After the checks, and before anything else, the candidate tree is verified:
HEAD must still be the candidate commit and detached, and the index and the
tracked files must be identical to it (`git diff --cached --quiet <candidate>`
and `git diff --quiet <candidate>`, content comparisons). A check that
repaired a tracked file, staged one or committed has validated something
other than what would land, so the entry blocks (`candidate_changed`, the
worker's obligation) with `candidate-drift.patch` in the receipts showing the
tree the checks left behind; the original candidate stays pinned and
untouched, and the next build discards the dirtied tree before detaching.
Untracked files are build output outside the landed tree: reported in the
record, allowed, and removed before the next build (`git clean -fd`, never
`-fdx`). (Independent review, 2026-11-03: a check that rewrote a tracked file
to pass `ci.sh` landed the original broken commit; now it blocks.)

### Main checkout safety (how the ref moves)

Candidate creation, repository checks and human/model review happen outside
the board lock. The short final effect acquires locks in this order:
integrator, Manna board, recorded project authority, Coord reservation (when
assigned), Git configuration, prepared Git ref transaction. Claim, work-order
revision, current submission, authority generations, Teams pause/waiting,
editing reservation, review and policy are re-read under these locks. Pause,
transfer, resubmission and review revocation use the same board lock, so each
orders before or after the ref effect, never between its check and write.
Normal Git policy writers are excluded by `config.lock`; an interrupted
Manna-owned guard can recover only its own marked, unlocked file.

`git update-ref --stdin` starts and prepares a transaction naming the exact
old and new SHAs. Preparation acquires the target lock and rejects a moved
base. If the branch has a checkout, the gate first records its transition in
the existing MI intent, then uses `git read-tree -u -m <base> <candidate>` to
update the index and working tree with Git's overwrite guards. Unrelated dirt
is preserved; overlapping dirt and an in-progress merge/rebase are refused.
The prepared transaction commits only after that succeeds. No stash, reset or
clean runs in the target checkout. Git aborts an uncommitted transaction when
its input closes ([Git transaction protocol](https://git-scm.com/docs/git-update-ref)).

This replaces the earlier pre-read followed by `merge --ff-only`, which could
read a newly moved target after validation. A fixture moves the target exactly
at the ref subprocess: the new path rebuilds and checks against that new base.
An interrupted checkout transition is restored by the inverse guarded
two-tree operation before pending recovery revalidates authorization. A changed
holder/base or overlapping intervening edit refuses with
`checkout_recovery_required`, retaining the intent and user data.

The source commit is the candidate when it descends from the base; otherwise
the candidate is a merge commit with submission/source/entry provenance and
the `Manna:` trailer. Required checks validate that exact candidate. Neither
ref publication nor pre-landing review satisfies final Manna acceptance.

### Exact review and the host consumer contract

`review-and-checks` requires a Review-capable principal different from the
submission author by proof and session. Existing managed acceptance records
gain an optional `integration` field; final `accepted_checks()` excludes those
records. Managed files and intents containing these decisions use schema 3;
schema 1/2 data still reads, and older readers must refuse schema 3 rather than
rewrite it while dropping review fields. Coord's managed readers support 3.

An integration decision records the submission, attempt, full claim/work-order
binding, source, reviewed base/candidate, target, policy digest, evidence,
reviewer principal and appointment generations at issuance. It also records
revocation/invalidation. Resubmitting invalidates every earlier approval for
that submission, even if the bytes are unchanged. A normal lead transfer keeps
an already issued approval valid; newly requested former-lead decisions fail
their appointment fence. An explicit revocation blocks a pending effect.

Approval reuse requires equality of the ordered raw path, mode and full
old/new blob transitions from reviewed base to reviewed candidate. This is
conservative: unrelated target changes can reuse a review, but a clean merge
that changes the same file's blob cannot. A moved target always rebuilds and
checks the candidate. Changed combined content needs an explicit review using
the returned `base_sha` and `candidate_sha`; a conflict must be resolved and
submitted as a new revision, which requires new approval.

Host consumers may use the public `review`/`revoke-review` commands above. For a control
that read state earlier, use `manna managed integration --request <file|->
--json` with `contract: "manna-integration/1"`. `manna managed doctor` advertises
this capability. A request contains:

| Field | Meaning |
|---|---|
| `action` | `inspect`, `review`, `revoke`, or the integrator-only `land` |
| `item`, `attempt`, `submission`, `source_sha` | Exact managed submission identity |
| `claim` | `{item, worker:{session,proof}, at, attempt, work_order:{path,digest}}` |
| `target`, `policy_digest` | Local `refs/heads/...` and complete repository policy digest |
| `base_sha`, `candidate_sha` | Exact commits being reviewed/validated |
| `decision` | Copy the `inspect` response's caller fence for a delayed review/revoke; no stale-generation retry by silently refreshing |
| `approval`, `evidence` | Approval ID for revoke/land; evidence text required for review/revoke |
| `team_fence`, `entry` | Inspect's Teams fence and MI queue entry, pinned by the integrator for landing |

Inspection returns `review_policy`, `approval` (the full managed decision or
null), `blocker`, `content_digest`, `decision`, `team_fence`, `board_id` and
`authority_id`. It does not issue a review. For a review control, inspect as the
reviewer, then submit the same exact request with that returned decision fence
and `action: "review"`. Integrator authority is checked separately at landing.
Raw `land` calls without the matching durable MI intent, successful required
command receipts and unchanged detached candidate are refused. The Teams gate
also verifies the actual combined diff stays inside the admitted reservation.

`git integration status --json` exposes `items[].review` as a fresh canonical
inspection for pending work. `items[].evidence.review` and `entry.review` are
historical validation snapshots. A null live approval or an inspection failure
must never be displayed as approval based on that snapshot. `state`/`reason`
describe the last integration attempt, while the live `review.blocker` can
change immediately after review/revocation, before another run. Landed items
keep their receipt history and have no pending live review.

A host consumer's final combined acceptance uses existing `manna accept` against the
exact submission/attempt and integrated SHA for every required source and
installed/deployed check, followed by `assess` and its guarded close. The
integration response explicitly says `accepted: false`. This source lane
does not implement external host UI controls or claim installed acceptance.

### Transaction recovery

Before any ref write the integrator saves `intent.json` (entry, item,
attempt, submission id, source, candidate, base, target, holder, the tested
policy digest, the worker binding with its claim incarnation, the work-order
binding, the check results and the candidate-tree verification) and pins
`refs/integration/candidates/<entry>`. On every `run`
and `recover`, a pending intent is settled first, in this order:

| Observation | Outcome |
|---|---|
| the queue row already says landed (crash in the tail) | finish the record: the receipt, one info drop (an existing one is never repeated), the audit line, then retire the intent |
| the target already contains the candidate | the ref moved before the crash: complete the record (`recovered: true`); if the policy or the assignment (claim, work order) changed since the test the record says so; never land again |
| a recorded checkout transition ran but the ref did not move | restore that transition with Git's overwrite guards, retaining unrelated dirt; a changed holder/base or intervening overlap stops safely with the intent intact |
| the target moved | void the intent, requeue; the candidate stays pinned and the next run rebuilds against the new base |
| the policy is not enabled for that target any more | void the intent, requeue |
| the policy digest is not the tested one (or the intent predates digests) | void the intent, requeue for validation under the policy now in force; the candidate stays pinned |
| the intent records no claim binding, or one that differs from the queue row's (an intent from before claim binding, or an edited one) | void the intent, requeue; nothing is re-landed on an unverified binding, and the next run judges the submission against the live claim |
| the assignment moved (claim proof, claim incarnation, managed attempt or submission, closure, work-order digest), judged from the intent's own binding | void the intent, block with that reason, route to the worker on the item |
| target, policy digest and assignment are exactly as tested | retry the same pinned gate; Manna rechecks review/revocation, authority, pause/waiting and reservation under the effect locks before publishing |

The intent is retired last: `complete` writes the queue row (the landing is
durable from then on), then the receipt, then the routing record, then the
audit line, and only then removes the intent, so a crash anywhere in that
tail is finished by `recover` and never replayed as a landing or a second
drop. An entry left `integrating` with no intent (killed before the intent)
is requeued. Replaying `run` or `recover` after a completed landing finds
nothing: the fixtures assert the first-parent commit count moves by exactly
one per landing across every interruption. Test seam:
`AGENT_GIT_INTEGRATION_FAULT=after_intent|after_ref_update|after_landed_row`
exits the process (code 70) at that point. (Independent review, 2026-11-03:
recovery re-landed a candidate after the required checks had changed; it now
voids and requeues it. The reviewed `complete` removed the intent before the
row, receipt and audit were written; the order is now the reverse.)

The native gate adds `MANNA_MANAGED_FAULT=after_integration_checkout` and uses
the existing `after_teams_effect_intent|after_teams_effect` seams. An unknown
native outcome preserves the MI intent. Teams' existing durable operation
journal completes an already observed effect once, including response loss;
pending operations still revalidate their original fences. Later pause or
revocation never turns a completed effect into a second ref update.

### Workspaces, binding, replacement

`workspace add <mn-id>` reads the canonical row (`manna show --json`), requires
`in_progress` with a claimant, and requires the caller's own
`manna identity --json` proof to equal the row's `claim_token_hash` exactly
(a label is never matched). The attempt comes from `.manna/managed.json`
(1 when the item is not managed). The record carries the canonical board path
and id, the base (target tip), the start commit, the worker binding (label,
proof, claimant and the claim's own `claimed_at`) and the work-order digest.
It then runs `coord touch` at the canonical root
in the worker's own process, which binds the worker's coord record to its
proof there (how `drop add --for-item` finds it), and again inside the
workspace.

For Teams-admitted work, `workspace add` adopts the already admitted isolated
checkout and reservation. It refuses the canonical/target checkout and checks
actual submitted paths through Coord. It does not allocate a second editing
boundary. Review-required work without a managed final-acceptance record
refuses before workspace allocation or submission.

A later `workspace add` by the same proof under the same claim is idempotent
(it follows a resealed work order, history kept). Under a new claim, whether a
new claimant or the same worker who released and reclaimed the item, it
rebinds the record (the earlier binding, and whether only the claim changed,
stay in its history) and names every pending submission bound to another
claim, or to none, as needing a fresh submit; re-registering never revives
one. On a new attempt
(after `manna managed release`) it creates `integration/<mn-id>-a<N+1>`
starting from the previous attempt's branch tip, so the replacement inherits
the work, and the previous worktree and branch are retained. A superseded
worker's identity can no longer register or submit (proof mismatch, exit 2).
A recorded workspace whose directory is gone is restored from its branch.

### Submission queue

`submit <mn-id>` requires the live claim (proof equality), the registered
workspace for the current attempt bound to that exact claim (one bound under
an earlier claim refuses and names `workspace add`), commits beyond the
target, and no board-owned paths. It pins the branch tip at
`refs/integration/submissions/<entry>`, records base, commits (with which
carry the item's `Manna:` trailer), the evidence lines, a report (the
`--report` file, or a generated one), and the binding the submission
authorizes under: the claim (proof, claimant, `claimed_at`) and the work
order (prompt path and sealed digest). For a managed item it runs
`manna submit <id> --report <file> --revision <sha>` at the canonical root and
records the submission id manna minted; otherwise a local id. An earlier open
entry for the same attempt becomes `superseded`. A landing in flight for the
item refuses a new submission until `recover` settles it.

### A submission authorizes under one claim

A stable session proof names a worker, not a claim: the same worker can
release an item and claim it again, and the board then holds a different
claim (`claimed_at` moves, the proof does not). The integrator judges every
submission by the assignment it was made under, the same five answers coord
gives an item-addressed drop and in the same order: the item closed
(`item_closed`), the proof moved (`reassigned`), the claim released and
retaken (`claim_changed`), the managed attempt or submission moved
(`stale_submission`), the work order resealed (`work_order_revised`). It asks
before the checks, immediately before the ref update, and in recovery before
the ref update, where it reads the intent's own binding rather than the queue
row's. A submission or an intent that recorded no claim incarnation fails
closed (`claim_changed`, or the intent voided). None of this touches a ref
that already moved: that landing's record is finished and states what changed
since the test. (Independent re-review, 2026-11-03: the reviewed engine
compared the proof only, so a worker who released and reclaimed an item had a
landing recovered from a submission the new claim never made.)

### Routing and the hook boundary

Obligations are coord action drops addressed by item from the canonical root;
coord resolves the recipient by claim proof among live records. coord keeps
its store per git dir (`resolve_project_paths` in `tools/agent-coord`), so a
session whose hooks run with a worktree as cwd reads that worktree's store,
not the canonical one. The obligation is still delivered: `integration status
<mn-id>` lists the item's open drops from the canonical store, and
`coord worker <mn-id>` at the primary shows them. The doorbell reaches a
worker whose hooks read the canonical store. This is stated, not hidden.

## Codex and Claude: the same workflow

Identity comes from the harness hooks either way (`CLAUDE_SESSION_ID` or
`CODEX_THREAD_ID`, derived by manna under the machine key), so the commands
are identical: claim at the canonical root, `workspace add`, work in the
workspace, `agent-do git commit` (secret scan) with a `Manna: <id>` trailer,
`submit`, and leave landing to the integrator. The auto snapshots in
`refs/auto/<branch>` remain recovery material (`agent-do git snap`); the
integrator never reads them and they are never evidence of integration.

## Resource isolation a workspace does not give you

A worktree isolates files under version control and nothing else:

- build caches: `target/` (Rust), `node_modules/`, `.venv/` are per-worktree
  and start empty; the candidate tree keeps its ignored files between runs so
  builds are incremental, which also means a check that depends on an ignored
  file is testing something the repository does not contain (`git clean -fd`,
  not `-fdx`, runs before each build; wipe the candidate tree to reset, and
  the integrator will recreate one of its own: a worktree it did not create is
  refused, never reset);
- databases, ports, daemons and installed applications are shared by every
  checkout on the machine; a check that starts a server on a fixed port or
  migrates a shared database collides across lanes, and the pilot's checks
  must be the ones that do not (this repository's `./test.sh` uses an isolated
  `AGENT_DO_HOME` and temp directories);
- `$AGENT_DO_HOME` state (credentials, caches) is shared; coord state is per
  git dir; zpc memory is bound to the primary store by `worktree add`.

## Enabling a pilot (authorization pending)

Creating mn-54fe40 authorized implementation, not activation. Enabling one
repository needs the repository owner's explicit choice of the repository and of who holds
local integration authority, recorded in the command itself:

```
cd <the chosen repository's primary checkout>
agent-do git integration enable --target main --check "./test.sh" --authorized-by "operator, <date>, <channel>" --review-policy review-and-checks
```

Then two real managed assignments: each worker claims, starts its Teams work
when assigned, runs `workspace add`, commits and submits; an independent
authorized reviewer approves the exact submission; the integrator runs
`agent-do git integration run`; the coordinator later accepts in manna against the integrated SHA that
`status` prints. Demonstrating recovery means interrupting one landing with
the fault seam, or killing the process, and running `recover`. Rolling out to
another repository is the same `enable` command there, nothing repository
specific. `disable --reason` stops it without losing anything.

## Verification receipts

mn-5e2dcf (2026-11-26): the full 31-scenario MI suite executed successfully in
disposable repositories, homes and identities. Five reviewed Teams scenarios
and the existing bare final-gate regression passed, together with 16 managed
unit tests and 11 responsibility tests. The release binary compiled. The
review-decision scenario also reran after correcting the revocation audit to
name the affected older approval. Commands and logs are in the sealed item
handoff; local logs remain in the implementation checkout's
`.dev/mn-5e2dcf/receipts/`.

Coverage includes both policies; missing, stale, revoked and self approval;
resubmission invalidation; unchanged-blob reuse versus changed combined
content; pause and lead transfer at the final gate; reservation bounds;
candidate drift after checks; moved-target compare-and-swap; reference hook
refusal; checkout-before-ref, pending-effect and completed-effect recovery;
and final acceptance remaining outstanding. Registry validation passed with
103/103 declarations, zero errors and zero warnings; focused Git/Manna help
drift checks found zero missing or undocumented verbs. No live repository
was enabled, and no installed application or native host was launched.

Round three (2026-11-03, after the independent re-review of ba76f34), three
more scenarios, each run through the real CLI in its own estate and each
failing on the reviewed engine before passing on the fix: the same worker
releases and reclaims an item with a submission queued (blocked
`claim_changed` naming both claims, one action drop, `submit` from the
still-bound workspace refused, `workspace add` rebinding and naming the voided
submission, a fresh submission landing once; a submission stripped of its
claim incarnation blocked, fail closed); the same reclaim with a landing
interrupted before the ref update (voided, blocked `claim_changed`, the
candidate pinned, a fresh submission landing once), after the ref update (the
record finished, no second landing, the summary stating the assignment
changed), and from an intent without a claim binding (voided, judged afresh);
and the work order resealed by its holder after a submission (blocked
`work_order_revised`, the workspace record following the new digest, a fresh
submission landing) and during the checks (caught immediately before the ref
update).

Round two (2026-11-03, after the independent review of 90f49ca), seven more
scenarios in the same file, each run through the real CLI in its own estate
and each failing on the reviewed engine before passing on the fix: a check
that rewrites the check list to `false` (revalidated under it, blocked
`checks_failed`), a policy edited once during validation (adopted, revalidated,
landed with equal tested and landing digests), a policy that keeps moving
(blocked `config_changed`, lands once settled); recovery before the ref update
after the policy changed (voided, requeued, then validated under the new
policy), after the claim moved (voided, blocked `reassigned`), after the ref
update with the policy changed (record finished, no second landing, the change
stated), and from an intent without a tested policy (voided, fail closed); a
check that repairs, commits or stages in the candidate (blocked
`candidate_changed` with the drift patch) and one that leaves untracked build
output (lands, reported); a crash after the landed row (recovery finishes the
receipt, one drop, one audit line, intent retired last); a foreign detached
worktree at the candidate path (refused, untouched; the integrator's own tree
created once the path is free); the claim moved while the checks ran (blocked
before the ref update); and the check environment (no identity, no
credential-shaped variable, the withheld names logged). Found by those
fixtures and fixed with them: the candidate reset detached before discarding
local changes, so a tree a check had dirtied refused the next build.

Round one: `python3 tests/test_git_integration.py` builds eleven isolated estates with
real boards, pinned identities and coord sessions anchored to processes the
fixture kills, and exercises: opt-in off/enabled/invalid/disabled; the
canonical board read from inside a worktree whose own copy predates the
claim; board-owned paths refused; submit, fast-forward landing in the
checkout holding the target, receipts, the info drop, replay as a no-op; two
competing submissions (superseded) and a stale base (merge candidates in
order, provenance of both SHAs); a conflict blocking with the file list, one
action drop, no duplicate on rerun, resubmission landing; failed checks with
the log as the receipt; a dirty target checkout (non-overlapping edits
preserved, overlapping edits block and retry); interruption after the intent
and after the ref update (exactly one landing each), and a moved target
voiding the intent and rebuilding; disabled retaining the queue, a changed
target and a removed `authorized-by` failing closed, reassignment and closure
not forwarded; a managed item whose worker dies (coord verifies, `managed
release`), a replacement inheriting the branch on attempt 2, landing, and the
coordinator accepting at the integrated SHA and closing; one integrator per
repository.

Found while building the fixtures and fixed in the same change: manna's
sidecar files (`managed.json`, `coordinators.json`, `managed-intent.json`)
were written with `"version": 0` by the derived `Default`, while the read
default and coord's assignment targeting expect 1, so no item on a freshly
managed board could receive an item-addressed drop. New files carry version
1 and a 0 on disk is read as 1 and upgraded by the next save
(`tools/agent-manna/src/managed.rs`, regression test included).

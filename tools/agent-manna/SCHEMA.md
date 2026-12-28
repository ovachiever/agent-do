# Manna JSONL Schema

This document defines the exact JSONL (JSON Lines) format for Manna's storage files.

## Storage Location

All data is stored in `.manna/` directory:
- `.manna/issues.jsonl` - Issue records (one JSON object per line)
- `.manna/sessions.jsonl` - Session event log (one JSON object per line)
- `.manna/board.yaml` - Independent board identity (`strict` or `legacy`, optional `git_tracked: true|false`, optional `operator` label)
- `.manna/handoff-order.yaml` - First-class ordered priority for paired items
- `.manna/drift.yaml` - Latest reconcile findings (written by `reconcile --write-drift`)
- `.manna/workflow.yaml` - Strict workflow version and canonical handoff root
- `.manna/federation.yaml` - Required tracked board identity and optional outbound cross-board relations
- `.manna/federation-archive/*.yaml` - Tracked manifests retired by an intentional project fork
- `.manna/steward.json` - Tracked steward catalog (`steward-catalog/3`): per-ticket intake records and the whole-board Steward pass
- `.manna/transactions/` - Ignored write-ahead journal for interrupted pair changes
- `.manna/transactions/legacy-board-migration.yaml` - Authenticated whole-board admission journal, present only while migration is pending
- `.manna/transactions/federation.yaml` - Authenticated federation mutation journal, present only while a write is pending

Durable work orders live in tracked `.handoff/`:
- `.handoff/README.md` - Generated ownership contract and board-derived index
- `.handoff/<NN...>[b<MM...>]-mn-xxxxxx-<slug>.md` - Synchronized fixed-width
  work-order presentation
- `.handoff/.archive/` - Retired handoffs preserved by delete and item conversion
- `.handoff/.archive/legacy-sources/*.source` - Exact non-Markdown evidence for imported in-project legacy work orders retired during migration

## federation.yaml

Federation identity is default board infrastructure; cross-board relations are
optional. `manna init`, `manna migrate`, bootstrap repair, and first-use global
inbox creation create or preserve this file under the board-wide lock before
reporting success. `manna federation init` remains an idempotent repair and
manual backfill command:

```yaml
version: 1
board_id: mb-5c54d1b4cce04f8b9f4418a9180ad87e
relations:
- from: mn-27a833
  kind: informed_by
  to: manna://mb-973809091a7444329b38fa9a1ee7979f/mn-55530d
  hint: agent-do
```

`board_id` is `mb-` plus exactly 32 lowercase hexadecimal characters generated
from 128 random bits. It is public identity, not a credential. Normal clones
and Git worktrees retain the ID as replicas of one logical board. An
intentional project fork must use `manna federation fork --reason <text>`,
which archives the exact inherited manifest, generates a new ID, and starts
with no active relations.

Each relation contains a local `from` issue, one closed vocabulary kind
(`counterpart`, `informed_by`, `depends_on`, or `supersedes`), a portable
`manna://<board_id>/<issue_id>` target, and an optional human-only `hint`.
Relations serialize in deterministic `(from, kind, to)` order. Exact
duplicates, missing local sources, malformed coordinates, and same-board
targets are invalid. Target status, title, claimant, local path, and resolution
cache are never stored here.

The manifest declares lineage only. It cannot claim, block, unblock, complete,
reopen, delete, reseal, or reconcile any issue. Local `blocked_by`, handoff
pairing, ownership proofs, and `Manna:` trailer evidence remain exclusively
local. `relate` and `unrelate` require the exact owner proof when the source is
actively claimed or blocked; open and done sources accept an authenticated
declaration without rewriting either issue or handoff bytes.

`manna relations` reads the tracked declaration. `--resolve` optionally reads
the machine-local serve registry and reports `resolved`, `unavailable`,
`missing`, or `ambiguous`; it never searches the network or writes a board.
Unavailable boards are a valid degraded read. `--check` exits 1 only for a
present board missing the target or for divergent replicas. Counterpart edges
also report `confirmed`, `one_way`, `unavailable`, or `ambiguous` reciprocity.

Manifest writes and forks share the board lock and an HMAC-authenticated,
project-bound journal carrying exact before and after bytes. Recovery accepts
only those exact states. Lint and reconcile validate local shape, sources,
tracking, archive, and pending-transaction convergence without consulting the
registry. A missing manifest is readable as incomplete recovery state but fails
lint with the exact `agent-do manna init` convergence command.

## issues.jsonl

Each line is a complete JSON object representing one issue.

### Example
```jsonl
{"id":"mn-a1b2c3","title":"Fix login","status":"open","description":null,"created_at":"2026-01-29T10:00:00Z","updated_at":"2026-01-29T10:00:00Z","blocked_by":[],"claimed_by":null,"claimed_at":null}
```

### Field Definitions

| Field | Type | Required | Constraints | Description |
|-------|------|----------|-------------|-------------|
| `id` | String | Yes | Format: `mn-{6-hex}`, auto-extends on collision | Unique issue identifier |
| `title` | String | Yes | 1-500 characters | Issue title/summary |
| `status` | String | Yes | Enum: `open`, `in_progress`, `blocked`, `done` | Current issue state |
| `description` | String or null | No | Optional long-form text | Detailed description |
| `created_at` | String | Yes | ISO8601 timestamp | When issue was created |
| `updated_at` | String | Yes | ISO8601 timestamp | Last modification time |
| `blocked_by` | Array | Yes | Array of issue IDs (strings) | Issues blocking this one |
| `claimed_by` | String or null | No | Session ID or null | Who is working on this |
| `claimed_at` | String or null | No | ISO8601 timestamp or null | When it was claimed |
| `claim_token_hash` | String or null | No | `sha256:<64 lowercase hex>`; present exactly when `claimed_by` is present | Proof digest for the owning session's private bearer token |
| `type` | String | No | Enum: `track`, `item`, `dream`; omitted when `item` (default) | Issue type: umbrella track, work item, or intake spark |
| `track` | String or null | No | ID of an existing `type: track` issue; tracks don't nest | Track this issue belongs to |
| `source` | String or null | No | Free text (note path, URL, conversation) | Where this issue came from |
| `prompt` | String or null | No | Strict boards require repository-relative Markdown below `.handoff/` | Work-order file paired with this item |
| `handoff_digest` | String or null | No | `sha256:<64 lowercase hex>` | Board-side binding for the canonical handoff with its binding field normalized |
| `legacy_migration` | Object or null | No | Version 1 annotation written only by `migrate` | Historical admission disposition (`paired`, `history`, or `exempt`), migration time, prior pointer, and released legacy owner when applicable |
| `dispatch` | Object or null | No | Non-empty `DispatchSpec` (`actor`, `intent`, `runtime`, `tier`, `model`, `level`, `isolation`, `wave_hint`, `rationale`); omitted when unset | Optional per-ticket staffing intent and topological wave hint |

v1 rows carry none of the new optional fields (`type`, `track`, `source`,
`prompt`, `handoff_digest`, `claim_token_hash`, `dispatch`); they deserialize as `type: item` and re-serialize unchanged (lazy
upgrade: the file is never rewritten just to add defaults).

### Dispatch staffing and `~/.agent-do/manna/staffing.yaml`

Items (and dispatchable tracks) may carry an optional `dispatch` object set at
`manna create` or `manna update` time (individual flags `--actor`, `--runtime`,
`--intent`, `--tier`, `--model`, `--level`, `--isolation`, `--wave-hint`, `--rationale`, or
structured `--dispatch '<json>'` / `--clear-dispatch`):

- `actor`: `builder` | `reviewer` | `operator`
- `intent`: 1-64 ASCII `[a-z0-9_-]` characters, trimmed and normalized lowercase; `--dispatch-intent` aliases `--intent`, and `update --intent ""` clears it
- `runtime`: `codex` | `claude` | `antigravity` | `opencode` (OpenCode 2.0 or later; models are `provider/model`)
- `tier`: `flagship` | `fast`
- `model`: explicit model override string (1–200 chars, no control characters; takes precedence over `tier`)
- `level`: `low` | `med` | `high` | `xhigh` | `max`
- `isolation`: `worktree` | `checkout`
- `wave_hint`: integer `>= 1` (minimum topological wave for dispatch wave planning)
- `rationale`: concise staffing/wave rationale (1–2000 bytes)

Board rows store only authored intent (`tier` or an explicit `model` override),
never machine-resolved tier models. At read time (`manna state --json`,
`manna show --json`, `manna list --json`), Manna loads machine-local
`$AGENT_DO_HOME/manna/staffing.yaml` (default `~/.agent-do/manna/staffing.yaml`):

```yaml
version: 1
defaults:
  runtime: codex
  tier: flagship
  level: max
  isolation: worktree
runtimes:
  codex:
    flagship: gpt-6-astra
    fast: gpt-5.6-luna
  claude:
    flagship: claude-fable-5-1
    fast: claude-sonnet-5
  antigravity:
    flagship: gemini-4-carbon-high
    fast: gemini-3-flash
    level: high
```

Version 1 remains supported unchanged, including direct `flagship` / `fast`
and nested `tiers` models. Version 2 adds a canonical `runtimes.<lab>.model`,
an ordered `intents` map, and `defaults.intent`. Runtime model resolution uses
`model` first, then the effective tier's model. Model identifiers are always
configuration data, never hardcoded model names in the resolver.

The canonical version 2 policy is:

```yaml
version: 2

defaults:
  intent: systems_math
  isolation: worktree

runtimes:
  codex:
    model: gpt-6-astra
    level: xhigh
    isolation: worktree
  claude:
    model: claude-fable-5-2
    level: high
    isolation: worktree
  antigravity:
    model: gemini-4-carbon
    level: high
    isolation: worktree

intents:
  audit:
    runtime: codex
    model: gpt-6-astra
    level: max
    isolation: worktree
    description: Adversarial code/table verification, 1-ULP numerical proofs, security and authority gates
    match_any:
      - "[security]"
      - "security:"
      - authority
      - adversarial
      - "1-ulp"
      - attest
      - red-team
      - keychain
      - permission
  design:
    runtime: antigravity
    model: gemini-4-carbon
    level: high
    isolation: worktree
    description: Visual design specifications, agent-do design init/asset/audit and glass workflows, layout/typography/color direction, screenshot verification
    match_any:
      - "design:"
      - "[design]"
      - "design init"
      - "design asset"
      - "glass"
      - "design audit"
      - typography
      - palette
      - visual
      - screenshot
  data_arch:
    runtime: antigravity
    model: gemini-4-carbon
    level: high
    isolation: worktree
    description: Memory/storage/seed/columnar optimization, RAM and lookup latency cuts, cross-repo/schema refactoring, parser hardening, Markdown clarity
    match_any:
      - compression
      - columnar
      - seed
      - seeds
      - shrink
      - footprint
      - memory
      - latency
      - lookup
      - lookups
      - "cross-repo"
      - "cross-board"
      - federation
      - lineage
      - markdown
      - parser
      - deserializ
      - parquet
  feature:
    runtime: claude
    model: claude-fable-5-2
    level: high
    isolation: worktree
    description: Multi-file product features, SwiftUI/React/TypeScript component and store wiring, cross-layer app workflows, specs and prose
    match_any:
      - "[ux]"
      - "[roster]"
      - "[board]"
      - "[panes]"
      - "[summary]"
      - "[dashboard]"
      - "[docs]"
      - "roster:"
      - "board:"
      - "wave plan"
      - swiftui
      - popover
      - sidebar
      - "menu bar"
      - assistant
      - deai
      - publishing
  systems_math:
    runtime: codex
    model: gpt-6-astra
    level: xhigh
    isolation: worktree
    description: Localized mathematical/numerical precision, Rust/Zig/SQLite/Git/tmux/SSH invariants, surgical shared-file diffs
    match_any:
      - rust
      - zig
      - sqlite
      - tmux
      - ssh
      - numerical
      - "floating-point"
      - monotonic
      - consensus
      - quorum
      - lock
      - invariant
      - "state-machine"
      - protocol
      - daemon
      - socket
```

Each intent requires `runtime`. Its optional `model`, `level`, and `isolation`
inherit that runtime's defaults; `description` is explanatory and `match_any`
contains cue words or phrases. `defaults.intent` must name a configured intent
or the reserved human-only `operator` intent. Intent keys are normalized
lowercase and must be unique after normalization. YAML declaration order wins
equal scores; JSON consumers should use the resolved row rather than infer
priority from JSON object order.

Explicit dispatch metadata takes precedence. `dispatch.intent` seeds the lab,
model, effort, and isolation. Explicit fields override that seed. An explicit
runtime selects that lab's model, preventing a model from another lab from
leaking into the selection. Intent effort and isolation remain in force until
their own explicit flags override them. An explicit tier also resolves the model through
the runtime configuration instead of the intent's model. An explicit model
wins over both. Without a configured intent, built-in intent names select only
a runtime (`engineering` / `verification` / `audit` / `spec_audit` / `systems_math`: codex;
`surface_and_sweep` / `corpus_synthesis` / `data_arch` / `design` / `fast_code_ui` / `corpus_audit`: antigravity;
`product_ux` / `architecture` / `editorial` / `feature` / `editorial_prose`: claude). They never invent a model identifier. Other valid intent
identifiers without a configuration use the ordinary runtime defaults.

Version 3 (`tools/agent-manna/staffing.yaml`) replaces project-specific keyword
lists with seven project-agnostic cognitive roles (`engineering` and
`verification` on Codex; `product_ux`, `architecture`, and `editorial` on
Claude; `surface_and_sweep` and `corpus_synthesis` on Antigravity) with
`defaults.intent: engineering`. The staffing recommendation the per-ticket
intake wrote into the git-tracked steward catalog (`.manna/steward.json`,
`items.<id>.staffing`; see "steward.json" below) takes precedence over
`match_any` cue scoring whenever the catalog row's `content_hash` matches the
ticket as it is now and its `intent` exists in the reader's policy. A row
describing older text supplies nothing and cue scoring answers.

On `show --json`, `list --json`, and `state --json`, un-annotated unfinished
items and paired claimable tracks receive recommendations only when a valid
policy with nonempty `intents` is present. Done items, dreams, and umbrella or
waiting tracks stay un-annotated. Decision markers use the board's existing
leading-tag rule. Decisions, titles beginning `field check:`, and titles
containing `[field check]` resolve to `operator` before cue scoring, with no
runtime, model, effort, or isolation.

Each matched cue contributes 2 points in the title and 1 in the description,
counted once per field regardless of repeated occurrences. Matching is ASCII
case-insensitive. Single alphanumeric words require ASCII word boundaries
(`seed` never matches `exceed`); a trailing `*` explicitly enables prefix
matching (`deserializ*`). Phrases and punctuation cues match substrings. No
positive score uses `defaults.intent` and its full configuration; no configured
default means no recommendation. Read-time inference never writes board rows
or changes claims, handoff seals, or lifecycle eligibility.

`manna state --json` emits top-level `staffing` (`path`, `present`, `valid`,
`error`, `defaults`, `runtimes`, `intents`). `defaults.default_intent` names the
fallback intent; normalized runtimes expose `model` alongside the v1 tier
fields, and normalized intents expose inherited model, effort, and isolation.
`dispatch_resolved` contains `runtime`, `tier`, `model`,
`model_source: explicit|staffing_yaml|unconfigured`, `level`, `isolation`,
`wave_hint`, and `rationale`. An intent selection also includes `intent` and
`intent_source: explicit|inferred|default`. `actor` is present only for authored
`dispatch` blocks (default `builder`), never for inferred recommendations.
Authored operator rows without harness fields remain human-only. Invalid YAML
is reported through `staffing.valid: false` and `staffing.error`; automatic
classification is disabled. Dreams refuse authored dispatch until converted.

### Workflow and handoff pairing

New or empty boards initialized by Manna are strict workflow version 2.
`.manna/board.yaml` pins that decision independently, so removing
`.manna/workflow.yaml` is corruption, never a downgrade. `manna init` restores
the strict config. A version-2 digest prevents re-entry into the binding-creating
version-1 migration path, so restoration cannot bless edited contents. A pre-workflow nonempty board
is classified once as `legacy` in `board.yaml`; later commands read that
identity instead of inferring mode from missing files.

`create` generates the item handoff and writes its path into `prompt`; neither
side is optional for an active item. Structured frontmatter binds workflow
version, item, track, source, base commit, scope, inputs, and the SHA-256 of
the canonical document with its self-referential binding field normalized. The same digest is stored in `handoff_digest`. Dreams
never carry handoffs. A track carries one optionally, both fields or neither:
`create --type track` pairs it with a dispatch work order (the protocol one
agent follows through the track's items in dependency order) and
`handoff attach <track-id>` supplies one to an older container track
idempotently, adopting a document already at the canonical path. A paired
track enters `handoff-order.yaml` and the generated index exactly like an
item. A strict pointer cannot be repointed or
cleared through `update`; after editing the document, run
`manna handoff seal <id>` to update the binding deliberately.

### Ordered handoff presentation

`.manna/handoff-order.yaml` is the priority authority:

```yaml
version: 1
items:
- mn-a1b2c3
- mn-d4e5f6
```

`manna order <id> <position>` mutates that ordered list and synchronizes it.
`manna sync` normalizes the list to current paired items, assigns dense,
board-wide fixed-width priorities, renames each work order, repoints `prompt`,
and regenerates `.handoff/README.md` from one board snapshot. Width is at least
two digits (`01..N`) and expands for the whole plan at 100 or more items
(`001..N`). Priority never encodes dependency. Every dependency remains in
`blocked_by`.

A bare filename is safe to launch. The same-width `bMM...` field means the item
is held by its highest-numbered still-open blocker; the README preserves the
full blocker list. Closing blockers updates or removes the marker on the next
sync. Claimed work orders are never renamed. Their existing number remains
reserved until release, and lint/reconcile report any held filename drift.

The native `Rename` pair transaction HMAC-binds exact before/after board rows,
all moves, priority YAML, and README bytes. It stages every source before
installing any destination, so swaps are no-clobber and recovery is
idempotent. Handoff content binding excludes the path, so this operation does
not reseal or otherwise authorize document edits.

`claim` enforces the pair before state changes. The file must exist, be
Git-visible, remain below `.handoff/` without crossing a symlink, carry exact
structured metadata, and match the board-side content binding. A loose comment
or claim-like string has no authority. A violation exits 2 and leaves the
board unchanged. `lint` applies the same contract, and
`reconcile` (kind `prompt_pairing`) checks both directions:

- **Forward**: an issue's pointer resolves to an existing file that never
  mentions the issue's id.
- **Reverse**: a claim command in `.handoff/**/*.md` (a line
  containing `manna claim mn-xxxxxx`, any invocation prefix
  such as `agent-do manna claim`, absolute-path binary, or `MANNA_SESSION_ID=...`
  pins) targets a board issue whose pointer is missing or does not
  resolve back to that file. The claim relationship is the signal: bare id
  mentions elsewhere in a prompt file are data, not pairing promises.
  Foreign-board ids are ignored (cross-repo prompts are legal).

Strict reconcile reports `workflow_sprawl` for live claim-bearing Markdown
anywhere outside `.handoff/`. Internal directory aliases are scanned; external
and handoff-like symlink roots fail closed. It reports
`orphan_handoff` for structured Manna work orders with no live actionable item.
Freeform research and session-continuation Markdown may share `.handoff/`
without impersonating a generated work order. These
integrity findings make reconcile exit 1; informational drift remains
advisory.

Boards explicitly classified as legacy keep
the prior absolute-pointer behavior, the description-first-line
`PROMPT: <path>` fallback, and the `.dev/session-prompts/` reverse scan. Init
does not rearrange those boards implicitly. `manna migrate` is the explicit
admission path for both pure legacy and mixed legacy/strict boards. It uses one
authenticated whole-board transaction to verify and preserve existing strict
pairs, create and seal every legacy active item pair, adopt the exact contents
of malformed `.handoff/` work orders, import active absolute cross-project
Markdown pointers, annotate done rows as pointer-free history, annotate active
tracks and dreams as exempt, release unauthenticated claims, and publish strict
board identity last. Partial frontmatter and old Claim sections in imported
text are inert content; strict authority comes from the row digest and the one
canonical Claim section. A description-first `PROMPT: path.md — note` line
ends its pointer at the em-dash separator; the remaining note stays contextual
prose. A board admitted by the preceding parser is repaired on the next
`migrate` through a content-preserving authenticated rebind. In-project
absolute source paths normalize to
repository-relative provenance, while a cross-project source retains its
original absolute path in the sealed document. The transaction authenticates
source bytes separately from target-before bytes so recovery cannot substitute
or overwrite unimported content. After every consuming handoff preserves those
exact bytes, a local source outside `.handoff/` is atomically moved to the
deterministic `.handoff/.archive/legacy-sources/` evidence root. Its `.source`
suffix keeps preserved claim text from becoming a second executable Markdown
workflow. Shared sources archive once, external sources are never mutated, and
`migrate` repairs already-admitted boards whose local sources were left behind
without changing unaffected strict rows or handoff seals. Unique handmade number prefixes
seed priority only when they are unambiguous; `.manna/handoff-order.yaml` and `manna sync`
own presentation after admission. Recovery accepts only the complete before or
complete after board, so a concurrent mutation is never overwritten. Replaying
a completed migration is byte-stable. The annotation records how a legacy row
entered strict mode; it does not prevent later status or type transitions.

Cross-project import is deliberately narrow: the pointer must name a regular,
UTF-8 Markdown file, the file itself cannot be a symlink, and the resolved path
cannot enter Git metadata. This read-only admission exception never makes an
external path authoritative. The resulting row points only at its canonical local handoff.
A row that already carries `handoff_digest` is still strict; a missing or
deleted document binding is tampering and migration refuses it.

Grandfathered done history without pairs is exempt. A done row that owns a
strict pair keeps that sealed pair, but sync removes it from priority and the
generated index and returns its handoff to an unnumbered historical path.

### Status Transitions

```
open → in_progress (via claim)
in_progress → done (via done)
in_progress → open (via abandon)
blocked claim → blocked (via abandon; ownership clears, blockers remain)
* → blocked (when blocked_by is non-empty)
blocked → * (when blocked_by becomes empty)
open dream → done (via done, without a claim)
```

Claim, done, abandon, block, unblock, metadata updates, and deletion re-read
and mutate under one board lock. Exactly one concurrent claimant can win.
`done` revalidates the strict handoff seal and shadow-workflow scan before the
status transition, so an edit made after claim cannot disappear into history.
Once claimed, mutation requires both `claimed_by` and the bearer token whose
digest is stored in `claim_token_hash`. The public owner label alone is not a
credential. Host runtimes may derive that proof from an opaque thread identity
and a machine-local key outside the repository. Plain shells and scripted lanes
provide both `MANNA_SESSION_ID` and `MANNA_SESSION_TOKEN`. `update --status` is
rejected; lifecycle state moves only through the named lifecycle verbs.

A track's `done` has one more precondition, checked under the same lock on
every close path: every `type: item` row whose `track` edge names it is
`done`. Submitted-but-unaccepted managed items are open; an empty track never
closes. `show <track>` derives a `children` block (eligible items in dispatch
order, next, held, waiting with missing and cycle flags, decisions, dreams,
added_since_claim, stall) from the board at read time; nothing about it is
stored.

Strict pair create, delete, seal, attach, detach, and presentation rename write an HMAC-authenticated
transaction intent before touching either side. The key lives outside the
worktree. Atomic no-clobber installation prevents concurrent intent overwrite;
the signature binds the canonical project root, journal identity, complete rows,
canonical `.handoff/` paths, archive path, document, priority, and index. The next Manna command validates the full
scaffold and completes an interrupted intent idempotently. Delete and
item-to-non-item conversion archive the handoff before removing its live pointer.

### The dream gate

A `type: dream` row has no entry into that diagram. `claim` refuses it (exit
2, nothing written) and names the conversion; the refusal, not hiding, is the
gate. Dreams stay visible in `list` and `context` throughout, every row marked
`[DREAM: not claimable, needs conversion]`, so an agent reads the idea and its
un-actionable status in the same glance.

`update <id> --type item` is the authorization act (the board operator's to make, configurable via `MANNA_OPERATOR_NAME` or `board.yaml` `operator`) and prints
an explicit `AUTHORIZED:` line saying the row is now claimable work; the
reverse prints `PARKED:`. Every other verb still works on a dream, and
`done <id>` is the explicit unclaimed lifecycle transition for closing a dream.

### ID Format

- Prefix: `mn-` (manna)
- Hash: 6 hexadecimal characters (lowercase)
- Collision handling: Auto-extend to 7, 8, ... characters
- Example: `mn-a1b2c3`, `mn-f4e5d6c`

## sessions.jsonl

Each line is a session event (append-only log).

### Example
```jsonl
{"session_id":"ses_abc123","event":"start","timestamp":"2026-01-29T10:00:00Z","context":{}}
{"session_id":"ses_abc123","event":"claim","timestamp":"2026-01-29T10:01:00Z","issue_id":"mn-a1b2c3"}
{"session_id":"ses_abc123","event":"done","timestamp":"2026-01-29T10:05:00Z","issue_id":"mn-a1b2c3"}
{"session_id":"ses_abc123","event":"end","timestamp":"2026-01-29T11:00:00Z","context":{}}
```

### Field Definitions

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `session_id` | String | Yes | Session identifier (from `$MANNA_SESSION_ID`) |
| `event` | String | Yes | Event type (see below) |
| `timestamp` | String | Yes | ISO8601 timestamp of event |
| `issue_id` | String | Conditional | Required for `claim`, `release`, `done` events |
| `context` | Object | Conditional | Required for `start`, `end` events (can be empty) |

### Event Types

| Event | Description | Required Fields |
|-------|-------------|-----------------|
| `start` | Session begins | `session_id`, `event`, `timestamp`, `context` |
| `claim` | Issue claimed for work | `session_id`, `event`, `timestamp`, `issue_id` |
| `release` | Issue unclaimed (abandoned) | `session_id`, `event`, `timestamp`, `issue_id` |
| `done` | Issue completed | `session_id`, `event`, `timestamp`, `issue_id` |
| `end` | Session ends | `session_id`, `event`, `timestamp`, `context` |

## coordinators.json, managed.json, lifecycle.jsonl

Sidecars for the managed lifecycle, beside the board and written under the
board lock. They never change an `issues.jsonl` row, so older binaries read
the board unchanged and an unmanaged board never has them.

- `coordinators.json`: `{version, grants: [{id, coordinator_id, coordinator_proof,
  scope: {items, tracks}, reason, granted_at, granted_by, revoked?}]}`. The proof
  is the same `sha256:` token digest claims store; a label alone is nothing.
- `managed.json`: `{version, items: {<mn-id>: {id, attempt, required, grant,
  managed_at, managed_by, target?: {reference, sha, kind, pinned_at, pinned_by},
  submission?: {id, attempt, by, at, revision?, report, status, correction?},
  acceptances: [{check, attempt, submission, target_sha, by, authority, at, evidence}],
  releases: [{attempt, by, at, reason, worker?, worker_liveness, basis, isolation?,
  isolation_toplevel?, claim_release}], history: [superseded submissions]}}}`.
  `acceptances[].submission` is the id of the submission the verdict was given
  on; an acceptance counts only while that submission is the current one.
  `releases[].claim_release` is `pending` between the sidecar write and the
  row's claim release, `released` after; a `pending` entry whose worker still
  holds the claim is an interrupted release.
- `lifecycle.jsonl`: one JSON object per line, append-only: `{txn, at, action,
  issue_id, actor, authority, attempt?, reason?, evidence?, detail?}` with
  actions `grant`, `revoke`, `require`, `claim`, `submit`, `correct`, `accept`,
  `release`, `release_resume`, `abandon`, `close`. `txn` names the transaction
  the line belongs to (empty for claim notes, which are not transactions).
- `managed-intent.json` (transient, ignored by Git, absent at rest):
  `{version, intents: [{txn, issue_id, action, started_at, actor, actor_proof,
  record_after?, grants_after?, event}]}`. An intent is written before a
  transaction's state and audit writes and removed after both landed; one
  left behind means those writes did not both land, the item refuses every
  mutation, and `managed recover <id>` applies the recorded outcome, having
  decided under the board lock, against the grants and intents on disk at
  that moment, that the caller may finish exactly those transactions. An
  intent with `issue_id: board` (a grant or revocation) holds every managed
  item and every grant change until the operator runs `managed recover
  board`.

## steward.json

`.manna/steward.json` is the git-tracked steward catalog (`schema:
steward-catalog/3`): ticket classification, source freshness and board planning.
Python writes catalog records; handoff revisions pass through the Rust core's
recoverable pair transaction, which updates the seal and catalog together.
Readers accept unchanged v2 rows during a partial upgrade, while `needs_warm`
requires v3 classification and current codebase evidence.

```json
{
  "schema": "steward-catalog/3",
  "board": {
    "hash": "<16 hex>",
    "updated_at": "<ISO8601 UTC>",
    "model": "<provider/model>",
    "circuits": [{"id": "kebab-id", "label": "2-4 words", "summary": "one sentence"}],
    "missing_blockers": [{"id": "mn-a", "blocked_by": "mn-b", "rationale": "one sentence"}],
    "findings": [{"kind": "duplicate|stale_or_shipped|bad_blocker|park_as_dream",
                  "severity": "warn|info", "ids": ["mn-a"], "summary": "one sentence"}]
  },
  "items": {
    "mn-xxxxxx": {
      "content_hash": "<16 hex>",
      "author_family": "anthropic|openai|google",
      "codebase_hash": "<16 hex>",
      "codebase_paths": ["src/owner.py"],
      "steward_revised_from": "sha256:<prior seal>",
      "steward_revised_to": "sha256:<current seal>",
      "work_kind": "dream|track|build|verify|check|maintenance|serial_driver",
      "display_title": "clean human title, no [TAG] clutter",
      "summary": "one plain-English sentence of scope",
      "priority": "p0|p1|p2|p3",
      "circuit": "kebab-id or empty",
      "footprint": {"paths": ["..."], "shared_surfaces": ["..."], "live_surfaces": []},
      "readiness": "ready|needs_spec",
      "staffing": {"intent": "...", "actor": "builder|reviewer|operator",
                   "runtime": "...", "tier": "...", "level": "...", "rationale": "..."},
      "findings": [{"kind": "park_as_dream", "severity": "warn", "summary": "..."}],
      "model": "<provider/model or null>",
      "updated_at": "<ISO8601 UTC>"
    }
  }
}
```

The file has one canonical form (keys sorted, two-space indent, UTF-8, one
trailing newline) that both writers emit, so a rewrite diffs only where a
fact changed. Rows exist for open rows only; a done or deleted ticket's row
is pruned on the next write.

**Hashes.** `content_hash` is the first 16 hex characters of SHA-256 over
`steward-item/3`, the row's id, type, trimmed title, trimmed description, and
handoff digest, joined by NUL. A catalog row whose hash differs from its
ticket is stale: it stays visible, is marked `fresh: false`, and never
supplies staffing. `board.hash` covers every row that is not a dream,
whatever its status, by id, type, track, and content hash. Claims, closes,
and blocker edits leave it alone; adding, removing, rewriting, or re-tracking
a ticket changes it. The board hash uses the `steward-board/3` prefix.
Read freshness also accepts matching v2 hashes; warming requires v3 hashes.

| Per-item field | Contract |
| --- | --- |
| `author_family` | Optional original author lab, inferred from the author runtime and preserved by later sync/dispatch intake. Claude/Droid map to `anthropic`; Codex/Cursor/OpenCode/Amp to `openai`; Antigravity/agy to `google`. Unknown authors omit the field. Strict intake routing excludes this family across direct providers and OpenRouter. It is provenance, not a timestamp or freshness hash. |
| `codebase_paths` | Optional list of reviewed target paths plus the admitted write footprint. Directory targets expand to committed members. Readers use footprint paths when this field is absent. |
| `codebase_hash` | Optional first 16 hex characters of SHA-256 over sorted `path`, NUL, committed blob ID (or `missing`), newline records. Unclaimed open/blocked paired items become stale when these targets change at HEAD. Unrelated commits and uncommitted edits do not change it; claimed work is exempt from codebase invalidation. Missing hashes require warming for model-reviewed rows and cannot satisfy the enabled dispatch join. |
| `steward_revised_from`, `steward_revised_to` | Optional prior/current seals written atomically with a Steward revision. An unchanged revised seal is not upgraded again unless its target code changes. |

`caller_references` is evidence in the intake packet, not a stored catalog field.
It contains `path:line: text` matches for direct callers at the reviewed HEAD.
`caller_paths`, `high_fanout_symbols`, skipped binary/lockfile paths and target
diffs since an ancestral draft base accompany it. These are references rather
than a claim of a complete static call graph.

**Footprint.** `paths` are the files or narrow module directories a builder
will edit or create, checked against `git ls-files` (a path not tracked yet
is kept when its parent directory is tracked). `shared_surfaces` are files or
directories many tickets contend on without naming them. Two are inferred
without the model: a new source file of a project-indexed language adds the
project index (`*.xcodeproj/project.pbxproj`) of the project that contains
it, and a path inside a migrations directory or a schema file adds the
migrations directory.

**Structural overrides.** What a ticket states outright holds whatever the
model answered: a decision marker or `field check:` title is `work_kind:
check` staffed to `operator` with an empty footprint; a `[DRIVER]` title tag
is `serial_driver`; a dispatchable track stays `track`; and a title or
description that tells the reader to design first or not to build yet
(outside quotations and code spans) is `readiness: needs_spec` with a
`park_as_dream` finding quoting the phrase. The same wording inside a
handoff is the model's to judge: a handoff also describes and reports, and a
phrase match there cannot tell an instruction from a mention. Dreams and umbrella tracks get the row their type implies with no
model call.

**Writer.** `tools/agent-manna/serve/steward.py` uses `steward_intake` for ticket
review and `steward_board` for board planning. Both configure high effort,
adaptive thinking and 180-second requests. Their ordered chains in `models.yaml`
start with Anthropic Opus, OpenAI Sol through OpenRouter and Google Neon.
Intake strictly excludes `author_family`; the whole-board pass supplies no
single author exclusion. See [the role and budget contract](README.md#roles-and-budgets)
for the configured model slugs and runtime mapping.

`estimate_tokens` sizes complete serialized messages and schema at three UTF-8
bytes per token, rounded up. Every actual provider candidate must admit that
input within 75% of its declared `max_input_tokens`; evidence is never trimmed
to fit. `output_token_ceiling` reads the declared output limit and the router
caps the request per candidate. Missing limits or oversized input refuse.

Catalog writes hold `.manna/board.lock`, which also protects issue mutations.
Model calls happen outside it; each answer is rechecked against current ticket
content before writing. Unreadable catalogs, merge conflicts and unsupported
schemas are refused. A separate run lock serializes detached intake, sync and
the dispatch join.

An `upgrade_handoff` verdict for an unclaimed open/blocked paired item invokes
the Rust core, which checks the expected seal and HEAD under the board lock.
One recoverable transaction archives the original at
`.handoff/.archive/steward-revisions/<id>-<prior-digest-first-12>.md`, replaces
the document, seals it and stores its catalog revision markers. Operator checks
are excluded. `already_shipped` records `needs_spec` and a finding, never closes
the item; `optimal` keeps the handoff.

- **Per-ticket intake** runs detached after `create`, `update`, `handoff
  seal`, and `handoff attach` for that ticket, when its catalog row is
  missing or stale. It reads the title, the description, the whole handoff
  (no truncation), the repository index, relevant committed source and direct
  caller evidence. When that leaves
  every ticket current, the whole-board pass follows.
- **Whole-board Steward** runs on `manna sync`, which first reads every
  stale ticket and waits for the result. It reads one compact structured
  record per active item (the intake's `display_title`, `summary`,
  `work_kind`, `readiness`, `priority`, and footprint) and curates
  `circuits`, `missing_blockers`, and `findings`.

`sync` reports the pass under `steward` (`ran`, `intake`, `board`, `fresh`,
or `warm` / `skipped` with the reason, plus `gitignore_updated`), and adds
`!.manna/steward.json` to a `.gitignore` that still hides the catalog. A
pass that cannot run never fails the sync. Reading (`state`, `list`, `show`)
never starts the intake: only a write command changes this tracked file.
The intake is off when `AGENT_DO_AI`, `AGENT_DO_MANNA_AI`, or
`AGENT_DO_SERVE_AI` is `0|false|no|off|never|disabled`, or when no provider
credential is present.

**Reader.** `manna state --json` emits top-level `steward` (`schema`,
`catalog`, `present`, `fresh`, `error`, `updated_at`, `model`, `stale_items`,
`invalid_items`, `needs_warm`, `circuits` with live `open` counts, `missing_blockers`,
`findings`) and a per-row `steward` object (`circuit`, `circuit_label`,
`touch_paths` = `paths` then `shared_surfaces`, `work_kind`, `display_title`,
`summary`, `priority`, `footprint`, `readiness`, `fresh`). Missing blockers
and findings are filtered against the live board on every read: an applied
blocker, a closed ticket, or a removed edge disappears at once. A row that
does not parse is skipped and named in `invalid_items`; a file that is not
this schema is reported in `error` and supplies nothing. `manna lint`
reports an existing catalog that is not in the Git index as
`workflow_tracking`.

With AI enabled, dispatch waits up to 180 seconds for serialized intake and
requires current content and codebase hashes before launch. A failed or timed
out intake refuses dispatch. A completed join reloads state and verifies the
seal again; disabled or unconfigured AI skips the join without a review receipt.

## dispatch_plan (derived, not stored)

`manna state --json [--linked <board-root> ...]` emits
`dispatch_plan.schema = "manna-dispatch-plan/1"`. The same Rust planner
serves CLI and web clients. Each row carries `board_root` and `board_id`;
linked Git worktrees resolve to their canonical board. Missing boards and
ambiguous board identities refuse the read.

`waves[]` contains `number`, `active`, `launchable_builders`,
`circuit_groups` (canonical priority order), `folded_maintenance`,
`folded_verify_and_specs`, `folded_checks`, and `waiting`. Excluded rows
carry `dispatch_reason`. Only fresh catalog `build` rows with `ready`
readiness and nonempty, valid `footprint.paths` can enter a launch set.
All local blockers and outbound `depends_on` targets must actually be done;
unresolved targets never count as completed. Maintenance, checks, verify,
serial drivers, stale and uncataloged rows never enter a launch set.

A wave has no path/prefix overlap across paths and shared surfaces. An
exact test-file footprint can omit its redundant broad test directory;
a lone test directory and shared surfaces still reserve their subtree.
Paths resolve relative to their board and through existing symlink ancestors.
Live Coord claims and writer focus paths hold overlapping work out of every
wave. Missing or failed coordination observations hold all otherwise-ready
builders in `waiting`. Reads use `--observe` and renew no presence.

Later waves pack other currently-ready builders, not predicted future
completions. Re-read before dispatching any wave: a plan is an observation,
not a reservation or launch authorization.

A successful `manna claim` binds a fresh catalog's paths and shared surfaces
to the claimant's Coord focus and advisory claims, returning `coord_binding`.
Absent/stale or empty footprints explicitly report `skipped`. A binding
failure returns nonzero and names the retained Manna claim; editing must wait
for repair, and another worker's claim is never taken or released.

`manna plan [--linked <BOARD_ROOT> ...] [--circuit <ID>] [--track <ID>]
[--all] [--json]` projects this same plan. Filters run after packing and retain
wave numbers and circuit order. JSON has the normal `success` envelope and the
canonical plan fields plus `summary` (counts by section, `waves`, `live_runs`)
and `steward` (an array of board identity and catalog freshness records).
Each canonical `boards[]` record also includes its `steward` metadata, preserving
linked-board freshness and suspected-blocker rationale. `live_runs` counts the
`live_surface_serial` subset of `folded_verify_and_specs`; do not double-count it.
Human output extracts that subset into Live Runs and folds other non-build rows
unless `--all` is supplied. Waiting live runs remain in Waiting.

`work_kind: live_run` declares shared execution targets in `live_surfaces`.
Such work never enters `launchable_builders`; dependency and live-overlap guards
apply before `live_surface_serial` placement. `suspected_missing_blocker` holds
otherwise ready work when Steward names an unresolved prerequisite, with the
proposed `blocked_by` and `rationale` retained in per-board metadata.

Priority is handoff-order slot, then Steward priority, then newest update, then
board root and ID. No-Leapfrog packing reserves a bumped builder's footprint in
every earlier wave it was denied, including a builder held by live overlap.
In-progress footprints reserve paths even without a live Coord owner or fresh
catalog. Later waves never assume that a dependency will finish.

## drift.yaml

Written atomically (temp + rename) by `reconcile --write-drift`. Shape:

```yaml
generated_at: "<ISO8601 UTC>"
session: "<session id or null>"   # explicit or host-derived identity, else null
findings:
  - kind: landed_open|dead_claim|blocker_desync|stale_dream|dangling_track|federation_integrity|doc_reference|prompt_pairing|handoff_presentation|workflow_sprawl|orphan_handoff|workflow_tracking|skipped
    issue_id: "mn-xxxxxx"   # optional
    detail: "one line"
    evidence: "sha / file:line / pid"   # optional
    proposed_fix: "one line"            # optional
```

Commit trailers feeding the `landed_open` check are body lines of exactly
`Manna: mn-xxxxxx` (key case-sensitive, one ID per line, multiple lines allowed).

## File Format Rules

1. **One JSON object per line** - No pretty printing, no multi-line JSON
2. **Append-first** - New records append; atomic lifecycle rewrites preserve valid JSONL
3. **Explicit deletion** - `manna delete` removes a row and archives a strict handoff
4. **UTF-8 encoding** - All files must be UTF-8
5. **Newline terminated** - Each line ends with `\n`

## Corruption Handling

If a line cannot be parsed as valid JSON:
- Skip the malformed line
- Log a warning to stderr
- Continue processing remaining lines

This allows recovery from partial writes or corruption.
Whole-board migration is deliberately stricter: any malformed line aborts
without writing, because skipping it and rewriting the board would lose data.

## Concurrency

All writes must acquire an exclusive file lock (flock) before modifying JSONL files.

See DESIGN.md for implementation details.

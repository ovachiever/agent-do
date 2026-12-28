# Repository hygiene

`agent-do hygiene` performs deterministic local checks for leaked credentials or
machine details, repository clutter, unsafe source shortcuts, documentation rot
(broken relative links, release phrasing in evergreen docs, stale inventories,
contradictory summaries, and unreviewed coupled docs), and unpublished history.
The deterministic scanner uses Python's standard library and local Git without
network requests. Optional architectural review calls the configured model API
after checking session eligibility and cached receipts. Python 3.10 or later is
the supported runtime; the scanner modules also import on Python 3.9. PyYAML is optional.

```sh
agent-do hygiene init --public --write-repo
agent-do hygiene lint --staged --json
agent-do hygiene lint --turn-manifest .dev/turn.json --json
agent-do hygiene lint --review --json
agent-do hygiene lint --unpushed --json
agent-do hygiene lint --unpushed --rev-range main..HEAD --json
agent-do hygiene audit --history --json
agent-do hygiene guard install
agent-do hygiene guard status --json
agent-do hygiene guard remove
```

The executable can also be called directly as
`tools/agent-hygiene/agent-hygiene`. The main dispatcher discovers the executable;
registry, bootstrap, and runtime turn-end integration are separate callers.

## Configuration and visibility

`init` merges supplied `--org-token`, `--rig-token`, and `--public-email` values
into the user profile, writes it with mode `0600`, and preserves existing keys.
Each option can be repeated. The profile lives at `AGENT_DO_HYGIENE_CONFIG` when
set. Otherwise it uses `~/.config/agent-do/hygiene.yaml`, checking an existing
`$AGENT_DO_HOME/hygiene.yaml` when the default file is absent. `AGENT_DO_HOME`
defaults to `~/.agent-do`.

The scanner discovers the active OS username, home directory, short hostname,
and global Git email on each run. It does not persist these discovered values or
retrieve credentials. Home paths become denied path literals and the short
hostname joins the public-only rig-token checks. The global email is an observed
identity signal, not an automatically approved public identity.

Visibility follows this order:

1. Explicit `--public` or `--private`.
2. Repository `.hygiene.yaml` visibility.
3. Public workflow boundary when `.manna/config.yaml` says `git_tracked: false`.
4. A cached `public` or `private` value from
   `$AGENT_DO_HOME/hygiene/repo-visibility.json`, keyed by normalized origin URL.
5. `private` when no local evidence establishes visibility.

For example, SSH and HTTPS origin URLs for the same hosted repository normalize
to `github.com/example/project`. The tool reads this cache; it never fetches or
guesses remote visibility. Repo/user profile `visibility` values are validated,
but only repo configuration participates in the visibility precedence above.

`--write-repo` writes or merges this minimal repository policy:

```yaml
visibility: public
allow_paths: []
waivers: []
```

User or repo profiles may supply `org_tokens`, `rig_tokens`, `deny_paths`, and
`public_emails` as string lists. A nonempty `allow_paths` value does not silently
suppress findings: use a reasoned `waivers` entry for an exception. Public Git
emails must match `*@users.noreply.github.com` or exactly match `public_emails`.

JSON and a portable YAML subset are supported: scalar key/value pairs, string
lists, nested maps, mapping lists, and flow collections. Use `true`/`false` for
booleans and quote strings that resemble other YAML types. Anchors, tags,
multiline scalar syntax and implicit date/boolean coercions are rejected. The
same subset is enforced whether PyYAML is installed or absent.

## Inputs and snapshot boundaries

| Input | Content examined |
| --- | --- |
| `lint path...` | Explicit files, or tracked/non-ignored files beneath an explicit directory. |
| `lint` | Modified, staged and non-ignored untracked working files. |
| `lint --staged` | Immutable index blobs from one NUL-delimited raw diff; source shortcuts only on added lines. |
| `lint --unpushed` | Outgoing history plus documentation and CLI parity in each outgoing commit tree, with coupled-doc review across the branch diff. |
| `lint --turn-manifest file.json` | Only the manifest's touched/created paths, with source shortcuts limited to lines added relative to the turn-start `baseline_head`. |
| `lint --review` | Working-tree checks plus eligible architectural review; accepts a turn manifest, refuses `--staged` and `--unpushed`. |
| `audit` | Every tracked file plus non-ignored untracked path clutter and canonical documentation. |
| `audit --history` | The audit above plus all commits reachable from HEAD. |

`--max-commits N` optionally bounds history auditing. Reports count examined
file snapshots, so history can count the same path in multiple commits. Binary
blobs still receive path checks; textual content rules apply to text blobs.
Audit checks index content for a tracked file missing from disk. It does not
interpret non-ignored untracked application content as published source.

Staged scans read every document, manifest, CLI source and inventory from the
index, including `.hygiene.yaml`. Outgoing documentation checks read those inputs
from each pushed commit tree and use its repository policy. Working-tree edits
cannot waive findings in either snapshot. Default and explicit-path scans inspect
the working tree. Git blobs are batch-read locally; source code is never executed
to discover help text.

The manifest is a repository-relative path object:

```json
{
  "touched": ["src/example.py"],
  "created_untracked": [],
  "deleted_or_moved": [],
  "baseline_head": null
}
```

`lib/hygiene_turn_ledger.py` records HEAD when the turn starts and exports it as
`baseline_head` whenever the manifest has paths. A commit during the turn does
not reset this baseline, so committing a shortcut cannot hide it from Stop.
The field is a commit string, or `null` for a repository without a starting
commit (all selected content is added). Legacy manifests without the field
compare against HEAD. Invalid field types are rejected.

Manifest paths must stay inside the repository. The manifest identifies the
calling session's files; it does not provide a per-line baseline for concurrent
edits to the same file. Deleted/moved paths, deep canonical docs, manifests and
inventory sources automatically request documentation checks. Sources include
`lib/runtimes.json`, `lib/launch-identity.json`, `registry.yaml`, `models.yaml`,
`.hygiene.yaml`, `package.json`, `Cargo.toml`, `pyproject.toml`, `go.mod` and
`hooks/<runtime>/*`. Added public modules and edits to CLI parser sources also
trigger parity. Ordinary edits to existing implementation files keep the narrow
file scan. These triggers serve working-tree lint, staged `pre-commit`, and the
shared Stop gate across Claude Code, Codex, Cursor, Antigravity CLI, OpenCode 2.x,
Factory Droid and Sourcegraph Amp.

Unpushed selection uses `@{u}..HEAD`, or commits not reachable from origin remote
refs when no upstream exists. `--rev-range A..B` checks B against A; `A...B`
uses their merge base. Branch coupling uses the upstream commit, or the merge
base with locally available origin HEAD/main/master when no upstream exists.
The pre-push gate uses Git's actual stdin ref updates and each remote old tip.
New branches use the same local merge-base fallback; without a base, current
parity still runs. Branch deletions have no outgoing documentation to check. Removing a secret in a later commit
does not erase the earlier outgoing occurrence.

## Findings and waivers

The five categories are `leakage`, `sprawl`, `code_slop`, `doc_rot`, and `history`.
Credential patterns are checked in either visibility posture. Home-path leakage
also applies to either posture. Organization/rig tokens, private network
literals, workflow tracking and public Git identities are public-only checks.
Documentation address blocks and loopback addresses are permitted. Exact subnet
definitions in network-validation source modules are permitted; IP-classification
tests require a visible waiver. Source shortcut rules skip test source paths.
Ignored `.dev/` is the local scratch area; tracking clutter there still reports it.

The closed-world rules include these source and path checks in both public and
private repositories:

| Rule | Category | Evidence and scope |
| --- | --- | --- |
| `secret-literal` | `leakage` | Vendor token shapes for GitHub, Slack, AWS, Anthropic, OpenAI, Google, Stripe, npm, PyPI, Hugging Face, Groq, Replicate and Linear; private-key headers and credential-bearing HTTP URLs. Recognized placeholders are excluded and findings redact the literal. |
| `unresolved-merge-conflict` | `code_slop` | A complete conflict-marker block in tracked non-test content. Markdown examples are masked; delta scans require an added marker line. |
| `gate-bypass-in-repo` | `code_slop` | Disabling hygiene, prose or design gates in non-test source, Make/Just recipes or GitHub workflows. Delta scans check added bypass lines. |
| `committed-env-or-build-dir` | `sprawl` | Tracked `.env` and `.env.*` files except named template/example forms, private-key filenames/extensions outside tests, SQLite WAL/SHM sidecars, bytecode and dependency/build directories. |

Environment templates include `.env.example`, `.env.sample`, `.env.template`,
`.env.defaults`, `.env.dist` and `.env.schema`, plus `.env.*` names ending in
`.example`, `.sample`, `.template`, `.dist` or `.schema`. Key paths include
`id_rsa`, `id_ed25519`, `id_ecdsa`, `id_dsa`, `.pem`, `.key`, `.p12`, `.pfx` and
`.keystore`. Sidecar checks cover `.db`, `.sqlite` and `.sqlite3` with `-wal`
or `-shm` suffixes. Git guards enforce leakage and sprawl; `code_slop` findings
remain advisory at Git boundaries and participate in the bounded Stop gate.

Canonical discovery includes README, AGENTS, CLAUDE, ARCHITECTURE, CONTRIBUTING,
SECURITY and CHANGELOG Markdown files at every eligible depth, plus Markdown
under `docs/`. Dependencies, build outputs, fixtures, archives and private work
directories stay outside the documentation graph. `CHANGELOG.md ## Unreleased`
participates in active parity; released sections remain historical.
Link checks ignore fenced code, HTML comments, external URLs, same-file anchors
and template paths. Relative targets must exist inside the repository. Staged
scans resolve targets against the index tree, including staged deletions.

Evergreen canonical documentation (every canonical doc except `CHANGELOG.md`,
release notes, migration guides, and dated ADR/history paths) receives
freshness checks under `doc_rot`:

- `changelog-voice-in-evergreen-doc`: flags temporal release-delta phrasing
  (`now supports/uses/...`, `as of vX.Y`, `new in X.Y`, `newly supported`,
  `previously only`) outside fenced code, inline code, HTML comments, and
  blockquotes so evergreen docs stay in timeless present tense while release
  history lives in `CHANGELOG.md`.
- `stale-doc-inventory`: verifies runtime counts and member coverage against
  `lib/runtimes.json`, enumerated `hooks/<runtime>/` directories against tracked
  hook directories, tool counts against `registry.yaml`, model-role counts
  against `models.yaml`, and optional repository `.hygiene.yaml` `doc_facts`
  (`path` glob with `must_contain` and/or `forbid` string lists).

`doc_parity.py` connects documentation, manifests, CLI help and structural
inventories by entity. Its offline parsers read Python argparse/Click/Typer,
JavaScript/TypeScript Commander, Rust Clap, Go Cobra and shell usage text.
Incomplete command extraction does not claim a complete command catalog.

- `cross-doc-contradiction` reports conflicting count claims for the same entity
  and metric across its canonical summaries.
- `cli-help-doc-drift` locates stale help claims in the CLI source itself, where
  its inline or file waiver is evaluated. It appears once per occurrence.
- `stale-doc-inventory` also checks public module groups, workspace manifests and
  declarative inventories, independently of this repository's tool catalog.
- `stale-coupled-doc` compares the branch base with the outgoing tree. Public
  module additions/removals and changed public command/count surfaces require
  review of untouched related summaries, including qualitative sections and
  `CHANGELOG.md ## Unreleased`. Documentation-only repairs and internal implementation edits do not require
  coupled-document churn; current parity still applies. A reasoned waiver can record why a summary remains valid.

Repository `.hygiene.yaml` can declare inventories using `glob`, `json_keys` or
`yaml_keys`. Each entry names a source and the nouns its documentation uses;
optional `entity`, `key`, `exclude` and `require_members` fields refine scope.
For example:

```yaml
inventories:
  - name: widget surfaces
    kind: glob
    source: tools/agent-widget/surfaces/*.py
    entity: widget
    nouns: [surfaces]
    exclude: [tools/agent-widget/surfaces/test_*.py]
    require_members: false
```

Waivers require a rule and a reason containing at least eight non-whitespace
characters. Inline comments apply to the same or following line. File directives
must appear within the first ten lines. Quoted example directives are not waivers.

```python
# hygiene-allow: private-network-ip -- Synthetic address used to test classification.
```

```python
# hygiene-allow-file: private-network-ip -- Synthetic network classification fixtures.
```

```yaml
waivers:
  - rule: private-network-ip
    path: tests/network_*.py
    reason: Synthetic network classification fixtures.
```

Only honored waivers appear in `waivers`, with rule, path, line, scope and reason.
Invalid or unattributed directives never suppress findings. Commit-message
content cannot grant itself a waiver. No repository-specific exemptions are
built into the engine. Credential matches and private literals are redacted
from findings rather than reproduced in excerpts.

JSON lint/audit reports use `schema: "hygiene-audit-v1"`, with `success`, `clean`,
`visibility`, `visibility_source`, `checked_files`, `checked_docs`,
`checked_commits`, `summary_by_category`, `total_findings`, `findings`, `waivers`,
and `errors`. Every finding carries category, rule, path, line, column, message,
excerpt and remediation. Historical findings also carry a commit ID. `success`
means the scan executed without runtime errors; `clean` also requires
zero findings. No scores or percentages are assigned.

Exit status is `0` for zero findings and errors, `1` for findings, and `2` for
usage or runtime errors. Text output includes every finding and honored waiver.

## Interactive architectural review

After deterministic lint passes, the shared Stop gate can review substantive
interactive code against the authoritative owner, subtraction of obsolete
paths, caller/runtime parity and independence from the author's machine.
It runs through the canonical hook in Claude Code, Codex, Cursor, Antigravity
CLI, OpenCode 2.x, Factory Droid and Sourcegraph Amp.

Manna worker checkouts under `.dev/worktrees/manna-mn-*` are exempt. A session
whose `MANNA_SESSION_ID` owns an in-progress board item is also exempt. Docs,
tests, `.handoff/`, `.manna/` and `.dev/` do not trigger review. Source qualifies
when more than four executable lines change or a control-flow/declaration
construct is introduced; comment-only and mechanical changes do not qualify.
Invalid changed source is treated as substantive.

Architectural findings use rule `first-principles-shortcut` in `code_slop` and
include the source path, line, principle and concrete remediation.

The packet contains repository guidance, the baseline diff, changed source,
direct callers and sibling adapters. `steward_board` selects a reviewer with
the author's lab excluded preferentially; unlike Steward intake, this path
does not request strict family exclusion. Full evidence must fit 75% of the
selected model's declared input context using `estimate_tokens`, or the review
reports unavailable. `AGENT_DO_HYGIENE_AI` follows the router's AI enablement
policy; disabled or unconfigured AI skips review without a clean receipt.

The hook has a 30-second runner limit and a 26-second internal budget shared
with deterministic lint (which has a 24-second subprocess limit). Inline review
receives at most 22 seconds and only the remaining internal budget. A timeout
requests `agent-do hygiene lint --review --json`, whose review budget is 120
seconds. That command prefers the live turn's baseline and ownership; without
a live turn it derives a manifest from working changes and HEAD.

Successful executed passes are stored under `$AGENT_DO_HOME/hygiene/reviews/`
as JSON keyed by repository root, baseline commit and hashes of changed source
and touched tests. Receipts include the verdict, summary, findings, reviewer
model/family and `receipt_key`. A changed snapshot invalidates reuse; a pass
cannot certify files modified during review. Blocking, skipped and unavailable
reviews do not produce clean receipts.

Deterministic findings allow at most two Stop blocks, with the second requiring
fewer findings. Architectural findings or a timeout allow one review block;
an unchanged retry releases with a residual receipt. Provider or packet errors
release with an unavailable receipt. Neither release means the review passed.
A clean executed review, a matching receipt or an ineligible turn clears the
ledger without another continuation.

## Git guards

`guard install` manages both `pre-commit` and `pre-push`, or the hook selected
with `--hook`. It resolves Git's hook directory through `git rev-parse --git-path
hooks`, including linked worktrees and `core.hooksPath`. Managed blocks are
inserted after the shell shebang so an existing `exit` cannot bypass the gate.
Existing coordination, prose-check and custom hook bodies remain intact.
Pre-push input is captured once, checked, then restored byte-for-byte for the
original hook body. Existing hook arguments and exit behavior remain intact.

Installation refuses symlink hooks, non-shell hooks, or malformed/duplicate
managed markers. It validates both hook files before writing either. `remove`
removes only its managed blocks. `status` reports whether each block is present.

Pre-commit blocks leakage, sprawl and all `doc_rot` findings. Pre-push blocks
`doc_rot` in outgoing trees and branch coupling, plus leakage and public
identity/workflow violations in outgoing history.
Source-shortcut findings remain available through lint/audit but do not block
these Git gates. Runtime scan failures block both gates.

```sh
agent-do hygiene guard check --hook pre-commit --json
agent-do hygiene guard check --hook pre-push --stdin-file .dev/push-refs --json
```

`AGENT_DO_HYGIENE=0` is an explicit emergency bypass. It prints a stderr notice
and returns `bypassed: true`, `clean: null`; it does not report an executed clean
scan. This flag affects guard checks only.

## Verification

```sh
python3 -S tests/test_hygiene_doc_parity.py
python3 -m unittest tests/test_hygiene.py tests/test_hygiene_hooks.py
ruff check tools/agent-hygiene tests/test_hygiene.py tests/test_hygiene_doc_parity.py
```

The focused suite executes isolated temporary Git repositories and a local bare
remote. It checks staged/index isolation, outgoing history, visibility precedence,
portable configuration parsing, dynamic identity discovery, redacted findings,
visible waivers, documentation deletion detection, hook coexistence, linked
worktrees, custom hook directories and blocked commits/pushes. No hosted service,
model API, desktop app, or global hook installation is involved.

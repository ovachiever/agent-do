# agent-do Engineering Guide

This file is the operating guide for agents working in this repository.

## Scope

Applies to `agent-do/`.

## Source Of Truth

1. Running code and checked-in files in this project
2. Local manifests and lockfiles
3. Local README, deployment files, and nearest scoped `AGENTS.md` files
4. Historic notes only when they still match the code

## Current Repo Signals

- Root manifests: `requirements.txt`.
- Inferred stack signals: Python, Bash, Node.js, Rust.
- Allowed external helper reference: `agent-do` when browser, mobile, desktop, or GUI automation is actually required.

## Top-Level Layout

- `assets/`: images and visual assets
- `bin/`: core routing, discovery, and bootstrap scripts
- `hooks/`: Claude Code, Codex, Cursor, Antigravity CLI and OpenCode integration hooks
- `lib/`: shared library code (Python, Bash, Node.js)
- `tests/`: test scripts
- `tools/`: 105 tools (standalone scripts + directory-based tools)
- `agent-do`: main entry point (bash)
- `registry.yaml`: master tool catalog
- `models.yaml`: model roles and capability records for agent-do's own internal LLM calls
- `install.sh`: idempotent installer
- `test.sh`: root test runner (smoke tests, tool suites, contracts gate and drift check)
- `ARCHITECTURE.md`: routing flow and component map
- `CHANGELOG.md`: release history
- `CLAUDE.md`: Claude Code project instructions
- `CONTRIBUTING.md`: contribution guidelines
- `docs/INTEGRATION.md`: Claude Code hook wiring
- `LICENSE`: MIT license
- `README.md`: public-facing documentation
- `SECURITY.md`: vulnerability reporting policy
- `docs/TOOLS.md`: tool catalog reference

## Working Rules

- Keep this file factual and current-state. Do not turn it into a roadmap or target architecture document.
- Keep unrelated non-engineering language out of this file.
- Use the nearest scoped `AGENTS.md` before changing a deeper package, app, or subsystem.
- Prefer small, local changes and validate through the manifest that owns the touched code.
- Quality tools: `design` checks UI, `deai` checks prose (370 rules across 5 packs), and `hygiene` checks repository files, deep documentation/CLI parity and branch-horizon coupled-doc review. All seven runtime Stop gates compare session-owned changes with the turn-start `baseline_head`, preserving checks across mid-turn commits. Deterministic checks include conflict markers, gate bypasses, vendor secrets, key/env paths and SQLite sidecars. Eligible interactive source changes receive optional architectural review (22 seconds inline, 120 seconds through `hygiene lint --review`); Manna workers are exempt. Clean receipts bind the baseline, source and touched tests. Residual or unavailable receipts do not certify a pass. Bootstrap and SessionStart install Git guards.
- Every registry tool declares a `contracts:` block mapping each command verb to the five beats (Connect → Snapshot → Interact → Verify → Save), with `attributes:` flags (`destructive`, `long_running`, `polymorphic`, `composite`, `sensitive`, `passthrough`, `own_state`) for verbs a single beat cannot express. Draft with `agent-do harness contracts propose --tool <name>`; validate with `agent-do harness contracts validate`. The gate runs in `./test.sh` and CI, enforces full coverage (no tool may merge without a block), and requires zero warnings. Companion subcommands: `contracts surface` (machine-readable safety buckets for parallel scheduling), `contracts drift` (registry promises vs each tool's `--help`), and `contracts audit` (bounded behavioral probe of the read surface).

## Work Tracking

- The manna board (`.manna/`) is the single backlog and `.handoff/` is the single work-order root (git-tracked on private repositories; local-only and gitignored on public repositories via `git_tracked: false`). `agent-do bootstrap` installs both for every detected project. Board grammar and this project's vocabulary live in `CLAUDE.md` under "Manna Board Conventions": every issue is a track, an item on a track, or a dream; typed fields are set through the manna CLI, never by editing `.manna/issues.jsonl`.
- Internal model configuration lives in `models.yaml`: 9 roles across 4 providers. `steward_intake` and `steward_board` use high effort and 180-second requests; intake strictly excludes the original author lab. Complete context admission uses `estimate_tokens` and model-record limits.
- Steward stores original `author_family` and committed-target `codebase_hash` evidence in `.manna/steward.json`. Unclaimed handoff upgrades archive and reseal through the core transaction under the board lock; enabled dispatch joins current intake before launch. Read `tools/agent-manna/README.md` and `SCHEMA.md` for the stored contract.
- Commits that advance an item cite it with a `Manna: mn-xxxxxx` trailer.
- Lead sessions run `agent-do manna sync` followed by `agent-do manna plan` after creating, reordering, or unblocking tickets, so terminal wave briefings match the active wave plan.
- Items and handoffs pair automatically: `manna create` writes the initial work order and its board pointer, and the handoff carries the exact claim command. `.manna/handoff-order.yaml` owns priority; `manna sync` transactionally derives dense `.handoff/<NN>[b<MM>]-<mn-id>-<slug>.md` names and the generated index. `claim` fails closed when the pair is broken. `manna reconcile` verifies both directions, reports presentation drift, and flags shadow roots as `workflow_sprawl`.
- Identity is host-anchored and authenticated: Claude and Cursor persist a stable host session id, Codex supplies its opaque thread id, OpenCode 2.x its `OPENCODE_SESSION_ID`, the Antigravity CLI's hook binds its conversation id to the `agy` process (resolved by ancestry, never from the environment; taken only from a hook of the signed CLI process that holds that conversation's presence lock, one verified root per process: subagent hooks preserve it, and commands require a valid ANTIGRAVITY_CONVERSATION_ID matching that root), and Manna derives the proof under a machine-local key. A launcher clears the variables listed in `lib/launch-identity.json` (docs/LAUNCH-IDENTITY.md). `AGENT_DO_COORD_SESSION` anchors coordination separately. There is no transient-pid fallback, the visible owner label is not a credential, and scripted lanes export both `MANNA_SESSION_ID` and secret `MANNA_SESSION_TOKEN` explicitly.
- Reconcile is the drift net: `manna lint` enforces board grammar and respects `git_tracked` mode (reporting canonical board files absent from the Git index as `workflow_tracking` on git-tracked private boards, while operating cleanly on local-only public boards); `manna reconcile [--fix]` detects landed-but-open items, dead-session claims, blocker desync, stale dreams, dangling track edges, and doc references to nonexistent issues. The SessionEnd hook runs it advisorily and writes `.manna/drift.yaml`, which the next SessionStart surfaces as a greeting.

## Validation

```bash
./test.sh                                      # Root smoke tests
python3 tests/test_hygiene_hooks.py             # Turn ledger and runtime Stop gates
cd tools/agent-browse && npm test              # Browser tool tests
cd tools/agent-manna && cargo test             # Issue tracker unit tests
bash tools/agent-context/test/integration.sh   # Context tool integration tests
bash tools/agent-manna/test/integration.sh     # Manna integration tests
```

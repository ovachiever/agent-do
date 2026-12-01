# ZPC v2: Zero-Baton Startup, Daily 30,000-ft Curator, and Self-Pruning Sensor Delivery

Status: **Approved architecture (2026-12-01)**. Phase 1 (`SessionStart` injection removal and `Stop` nag-hook removal) ships immediately; Phase 2 (scheduled daily Curator, three-sensor project delivery, 60-day/30-day leases, code-anchor auto-retirement, and legacy store archival) is locked in on the `agent-do` Manna board under `mn-455a88`.

## 1. Problem Statement and Measured Failure Mode

Project-level ZPC originally paired an automatic `Stop` write-nudge (`hooks/claude/agent-do-zpc-write-nudge.sh`) and completion-checklist quotas (`"Log all error-resolution pairs"`, `"Lessons logged: N (new)"`) with an automatic `SessionStart` injection (`agent-do zpc inject`) bounded at `min(models.yaml max_tokens)` (`64,000` bytes).

Measured across the Studio estate on 2026-12-01:

- Workers nudged at turn end optimized for `N > 0` and recorded hundreds of one-off debugging diary entries (`aldebaran-group`: 981 lessons, 77 decisions; `holy-ghostty`: 626 lessons, 114 decisions; `agent-do`: 496 lessons, 144 decisions; `palingenesis`: 180 lessons, 15 decisions).
- Every Claude Code, Codex, and Antigravity session received ~63.4 KB to 63.8 KB (~16,000 tokens) of uncurated historical bug diaries and stale decisions at Turn 0 before reading a single file, acting as an invisible baton that anchored fresh sessions onto outdated assumptions.
- Meanwhile, the August 2026 global ZPC redesign (`tools/agent-zpc/lib/triggers.py` and `hooks/claude/agent-do-zpc-trigger.py`) had already proven the opposite pattern: **0 bytes loaded at startup**, strict write-time refusal gates, and mid-session just-in-time delivery triggered only when a matching prompt, command, or path occurs.

## 2. Core Design Principles

1. **Zero Startup Baton (`0 bytes` of ZPC memory at `SessionStart`):**
   New Leads and Workers start every session completely fresh-eyed. `SessionStart` never runs `agent-do zpc inject` or `agent-do zpc inject --preferences` across Claude Code, Codex, or Antigravity. Silent store initialization (`zpc init --store-only`) and worktree store resolution remain intact.
2. **Zero Live Worker Nags and Zero Scorecards:**
   Live coding sessions are never interrupted on `Stop` to write memory, and templates carry no `"Lessons logged: N"` scorecard or `"Log all error-resolution pairs"` rule. Logging zero lessons during coding is the normal outcome. Manual `agent-do zpc` commands remain available when the operator explicitly asks to record or query something (`agent-do zpc query`).
3. **Once-Daily 30,000-ft Curation Over Worm's-Eye Worker Diaries:**
   A single scheduled daily Curator (`launchd`, default `03:00` local time, configurable) reviews the past 24 hours of both **Lead** and **Worker** transcripts across Claude Code, Codex, and Antigravity from a 30,000-ft cross-session perspective. Workers in the trenches lack cross-session visibility, suffer fatigue/ego bias, and miss Lead conversations where product and architecture rulings happen.
4. **Just-in-Time Three-Sensor Delivery (File, Command, Topic):**
   Every saved warning must carry an explicit mid-session sensor (`when`) so it costs 0 tokens until the exact moment an agent touches that file/folder, runs that command, or works on that topic across Claude Code, Codex, and Antigravity.
5. **Four-Layer Self-Pruning Against Stale Rules:**
   No warning lives forever. Every warning has (a) a hard expiration lease (`60 days` for codebase/workflow rules, `30 days` for model/vendor quirks), (b) a live `code_anchor` verified before firing, (c) a daily commit-diff trash sweep plus a hard **25-warning closet cap** per repo, and (d) dated heads-up framing stating that live code in front of the agent always wins.

## 3. Phase 1 Scope (Immediate Cleanup)

- Remove all `agent-do zpc inject` and `agent-do zpc inject --preferences` calls (and `.zpc/.state/session-*.baseline` writes) from `hooks/claude/agent-do-session-start.sh` and `hooks/codex/agent-do-session-start.py` (which also governs Antigravity `SessionStart` via `agent_do_antigravity_lifecycle.py`).
- Delete `hooks/claude/agent-do-zpc-write-nudge.sh` and remove its registrations from `install.sh` (`CLAUDE_SETTINGS_SPECS` and `CLAUDE_HOOK_SPECS`), `hooks/antigravity/agent_do_antigravity_lifecycle.py` (`STOP_HOOKS`), `hooks/antigravity/README.md`, and live Studio `~/.claude/settings.json` / `~/.claude/hooks/` (retaining its name in `install.sh` `uninstall()` so legacy installs clean up cleanly).
- Remove `"Log all error-resolution pairs"`, `"Lessons logged: N (new)"`, and `"include output of agent-do zpc inject"` instructions from `tools/agent-zpc/templates/{claude.md.tmpl,agents.md.tmpl,cursor.rules.tmpl,generic.md.tmpl}`.

## 4. Phase 2 Architecture Specification (Locked In)

### 4.1 Tripwire Record Schema and Refusal Gate

Every active tripwire written by the Curator (or explicitly by an operator-directed session) must pass a strict refusal gate (`exit 2` on missing fields, matching `triggers.py` and `position add`):

- `id`: stable `les-<hex>` identifier.
- `rule`: 1 to 2 plain-language sentences stating what to do or avoid.
- `why`: concise explanation of the failure mode so an agent can tell when it applies.
- `when`: non-empty list of sensor triggers:
  - `path:<glob>` (matches repo-relative or basename paths on file read/edit/write)
  - `command:<regex>` (matches shell command lines before execution)
  - `prompt:<regex>` (matches user prompt text or claimed Manna issue title/description)
- `category`: `codebase` | `workflow` | `model_vendor`.
- `lease_days`: `60` for `codebase` / `workflow`; `30` for `model_vendor`.
- `verified_at` and `expires_at`: ISO-8601 dates (`expires_at = verified_at + lease_days`).
- `code_anchor` (required when `category == "codebase"`):
  - `file`: repo-relative path that makes the warning true (e.g., `macos/Sources/HolyGhostty/Workspace/HolyWorkspaceView.swift`).
  - `contains` (optional substring/regex): specific symbol or setting whose presence keeps the warning valid (e.g., `showsSessionHeader: false`).
  - `verified_commit`: short Git SHA verified when written or renewed.

*(Optional repo-wide `always` shelf: hard-capped at max `3` one-line rules per repo, default `0`. Adding a 4th refuses unless an existing `always` rule is retired or merged.)*

### 4.2 Four-Layer Anti-Rot & Pruning Lifecycle

1. **Layer 1: 60-Day / 30-Day Expiration Lease.**
   Any tripwire with `today > expires_at` is treated as expired and **never injected** by `zpc inject --trigger`. During the daily run, the Curator inspects expiring tripwires against the live tree: only if the trap is verified still present in current code does it renew `verified_at`, `verified_commit`, and `expires_at`; otherwise it archives/retracts the row.
2. **Layer 2: O(1) Live Code-Anchor Check Before Firing.**
   Right before `zpc inject --trigger` emits a `codebase` tripwire, it checks on disk that `code_anchor.file` still exists and (if `contains` is set) still matches `code_anchor.contains`. If the file was deleted or the anchored code moved on, the hook suppresses delivery immediately and marks the tripwire for automatic retirement.
3. **Layer 3: Daily Commit Trash-Sweep First + 25-Hanger Closet Cap.**
   Every daily Curator run executes **Pruning (Step 1)** before **Extraction (Step 2)**:
   - Diff the past 24 hours of commits (`git log --since="24 hours ago" -p`) against all active tripwires in that repo and immediately retract any warning whose trap was fixed, tested, or refactored away.
   - Enforce a hard ceiling of **25 active tripwires per repo**: if a repo holds 25 active tripwires, a new one cannot be added without retiring or merging a weaker/older one.
4. **Layer 4: Dated Heads-Up Delivery Framing.**
   Triggered notes never render as timeless commands. Each fired warning renders with its age, verified commit, and override rule:
   ```text
   --- ZPC tripwire (<sensor>) ---
   - [verified YYYY-MM-DD (Nd ago) at <sha>] <rule>
     why: <why>
     live code in front of you always wins: if <file> no longer works this way, ignore this note and retire it with `agent-do zpc retract <id> --evidence "<what changed>"`
   ```

### 4.3 Three-Sensor Mid-Session Delivery Across Claude, Codex, and Antigravity

Extend `agent-do zpc inject --trigger <kind> <value>` and `hooks/claude/agent-do-zpc-trigger.py` so a single fast path serves **both** `~/.agent-do/zpc/global-lessons.jsonl` and the current project's `.zpc/memory/lessons.jsonl` (resolved through `worktree-bindings.tsv`):

1. **File / Folder Sensor (`path`):**
   - **Claude Code:** Register `agent-do-zpc-trigger.py` on `PreToolUse` for `Read|Edit|Write|MultiEdit` (replacing post-edit-only `PostToolUse` so the warning arrives *before* the edit lands).
   - **Codex:** Register a `PreToolUse` wrapper / entry in `hooks/codex/` (`hooks.json.example` + `install.sh`) emitting `hookSpecificOutput.additionalContext`.
   - **Antigravity:** Run `agent-do-zpc-trigger.py` on `PreToolUse` for `read_file`, `edit_file`, and `write_file` in `agent_do_antigravity_lifecycle.py`.
2. **Command Sensor (`command`):**
   - Fires on `PreToolUse` (`Bash` in Claude/Codex, `run_command` in Antigravity) right before command execution.
   - When the command is `agent-do manna claim <mn-id>`, also match `prompt` triggers against that Manna issue's title and description so ticket-topic warnings arrive right at claim time.
3. **Topic Sensor (`prompt`):**
   - Fires on `UserPromptSubmit` (Claude and Codex) and `PreInvocation` (Antigravity) against user prompt text.
4. **Once-Per-Session Deduplication:**
   Key `~/.agent-do/zpc/.state/trigger-seen/<session>.json` by lesson ID so a session hears any triggered tripwire at most once.

### 4.4 Scheduled Daily 30,000-ft Curator (`harvest --daily`)

- Reuse existing `agent-do zpc harvest` taxonomy (`agent-do zpc harvest --daily [--since 24h] [--dry-run]`; no new top-level tool or verb required unless separately approved under the taxonomy gate) plus a `launchd` plist (`com.agent-do.zpc-daily-curator.plist`, default `03:00` local time, skips quietly on empty 24h windows).
- Transcript discovery scans transcripts modified in the window across:
  - `~/.claude/projects/*/*.jsonl`
  - `~/.codex/sessions/**/*.jsonl`
  - `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl`
- Maps each session to its canonical git repo root, runs Step 1 (trash-sweep + expiry/anchor check), then runs Step 2 via the `corpus_audit` model role (`google/gemini-4-carbon` at `med` effort) with strict instructions:
  - Inspect both **Lead orchestrator sessions** (human corrections, product boundaries, architecture decisions) and **Worker sessions** (repeated multi-session traps).
  - Discard one-off typos, transient tool failures, and anything already covered by unit tests, compiler types, or linters.
  - Output `0` new tripwires whenever nothing meets the bar; write every run receipt to `~/.agent-do/zpc/curator-log.jsonl`.

### 4.5 Legacy Store Archival (Zero Data Loss)

- Provide an idempotent migration pass (`zpc harvest --archive-legacy` or Phase 2 migration script) that moves pre-v2 `lessons.jsonl` and `decisions.jsonl` across all repos under `~/Custom-Coding/*/.zpc/memory/` into `.zpc/archive/2026-12-01-pre-v2/` (keeping `positions.jsonl` live and keeping archived files searchable via `agent-do zpc query --archive`), resetting live `lessons.jsonl` to empty so only verified v2 sensor-bound tripwires enter active delivery.

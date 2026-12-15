# ZPC tripwire proposals

ZPC delivers approved, leased `when:` tripwires at matching commands, paths,
and prompts. Session startup delivers zero ZPC bytes. Positional diary writes
(`zpc learn <context> <problem> <solution> <takeaway>`) exit 2 without writing.
Explicit `learn --rule ... --when ...` remains the operator entry for a fully
specified tripwire; see `agent-do zpc --help` for lease and anchor requirements.

Mine and review candidates on demand:

```bash
agent-do zpc harvest --propose --since 7d
agent-do zpc harvest --pending
agent-do zpc harvest --approve prop-... --reason high-signal-trap --note 'Repeated trap'
agent-do zpc harvest --reject prop-... --reason belongs-in-code --note 'Add a validation check'
```

Mining uses the configured `corpus_audit` model. `--dry-run` discovers eligible
sessions without calling a model or writing proposals. Windows accept positive
hours or days (`24h`, `7d`). Mining never prunes, renews, or activates existing
tripwires. Candidate failures are skipped; repository failures produce a partial
receipt and exit 2 after the remaining repositories have been processed.

Discovery reads Claude, Codex, and Antigravity CLI JSONL transcripts. Optional
exports under `~/Library/Transcripts/` or
`~/Library/Application Support/*/transcripts/` are included when present.
Use repeatable `--library DIR` for other exports. Exports use the same JSONL
metadata: a `cwd` (or `payload.cwd`), `timestamp`/`created_at`, and user/assistant
message content. A terminal application is not required. Workspaces come from
metadata, never commands mentioned in the dialogue.

Proposals live in `~/.agent-do/zpc/proposals.jsonl`; rulings append logically to
`calibration.jsonl` beside it (`AGENT_DO_HOME` overrides `.agent-do`). Recent
approved and rejected examples, including reason tags and optional notes, inform
subsequent mining. Both decisions require a lowercase reason tag, such as
`one-off-bug`, `already-tested`, `too-broad`, or `high-signal-trap`.

Only explicit approval activates a candidate. Approval checks the live anchor,
commit, lease, and capacity again. If an interrupted ruling appears as `approving`
or `rejecting`, repeat the same command with its original reason and note.
Durable intent and stable identities prevent duplicate tripwires or rulings.

Archive legacy diaries explicitly:

```bash
agent-do zpc harvest --archive-legacy --archive-root /path/to/projects --dry-run
agent-do zpc harvest --archive-legacy --archive-root /path/to/projects
```

The default workspace root resolves from `AGENT_DO_WORKSPACE_ROOT` (or the parent
directory of the active git checkout). Original stores are saved under
each project's `.zpc/archive/` before legacy rows are removed. Retained sensor
and correction rows keep their original bytes. Repeated archival is idempotent;
malformed repositories are reported without stopping other repositories.

Nightly launchd installation, `harvest --daily`, `--install-schedule`, and
`--auto` are retired and exit 2. Old scheduled invocations cannot mine or write.
Plain `harvest` provides manual drafts without writing patterns; plain `inject`
does not launch background harvest or re-litigation. Legacy re-litigation requires
the explicit `inject --relitigate` option.

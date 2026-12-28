//! Manna CLI - Issue tracking for AI agents.
//!
//! All output is YAML format for machine parsing.
//! Exit codes: 0=success, 1=user error, 2=system error or needs authorization.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use chrono::{SecondsFormat, Utc};
use clap::{Parser, Subcommand};
use serde::Serialize;

mod launch_identity;
mod managed_cli;

use manna_core::age::{age_of, dated};
use manna_core::error::MannaError;
use manna_core::federation::{self, MannaUri, Relation, RelationKind};
use manna_core::host::{self, HostSession};
use manna_core::id::generate_unique_id;
use manna_core::issue::{
    dream_claim_refusal_for, is_default_type, Issue, IssueStatus, IssueType, SessionIdentity,
    DREAM_INERT_MARKER,
};
use manna_core::liveness::{
    claim_presence, parse_peers_strict, BoundPeer, ClaimPresence, CoordPeer,
};
use manna_core::reconcile::{
    check_blocker_desync, check_dangling_track, check_landed_open, check_stale_dream,
    claim_command_ids, extract_manna_ids, lint_board, manna_trailer_ids, parse_session_pid,
    prompt_pointer, Finding, FindingKind, LintFinding,
};
use manna_core::staffing::{
    load_classification_cache, load_staffing_policy, CreateDispatchArgs, DispatchSpec,
    ResolvedDispatch, UpdateDispatchArgs,
};
use manna_core::state::{direct_coord_program, StateOptions, DEFAULT_DECISION_MARKERS};
use manna_core::steward;
use manna_core::store::MannaStore;
use manna_core::track::{is_paired, pairable, track_children, track_close_refusal, TrackChildren};
use manna_core::workflow::{
    adopt_handoff, attach_handoff, board_is_git_tracked, canonical_handoff_path,
    create_paired_issue, delete_paired_issue, detach_handoff, ensure_steward_catalog_visible,
    find_orphan_handoffs, handoff_manna_id, handoff_order_ids, handoff_presentation_drift,
    initialize_workflow, initialize_workflow_with_tracking, load_workflow_for_board,
    migrate_legacy_board, rebind_handoff_metadata, recover_legacy_migration,
    recover_pair_transactions, regenerate_handoff, resolve_operator_name, runtime_session_identity,
    runtime_session_label, seal_handoff, set_handoff_priority, sync_handoff_presentation,
    tracked_local_only_paths, untracked_durable_paths, validate_handoff, validate_scaffold,
    GitTrackMode, HandoffSyncResult, WorkflowConfig, HANDOFF_DIR,
};

/// Exit codes
const EXIT_SUCCESS: i32 = 0;
const EXIT_USER_ERROR: i32 = 1;
const EXIT_SYSTEM_ERROR: i32 = 2;
/// A refusal awaiting a human decision, not a typo: shares the 2 the ecosystem
/// already reads as "stop and escalate" rather than "fix your arguments".
const EXIT_NEEDS_AUTHORIZATION: i32 = 2;

#[derive(Parser)]
#[command(name = "manna-core")]
#[command(version)]
#[command(about = "Manna issue tracking system for AI agents", long_about = None)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Initialize .manna/ plus the .handoff/ workflow (Git-tracked on private repos, local-only on public repos)
    Init {
        /// Git tracking mode for .manna/ and .handoff/ (auto, true, or false)
        #[arg(long = "git-tracked", value_name = "MODE", default_value = "auto")]
        git_tracked: String,
    },

    /// Admit a legacy board into the enforced handoff workflow
    Migrate,

    /// Show current session status
    Status,

    /// Emit the canonical derived board model
    State {
        /// Include another canonical board in the same dispatch plan (repeatable)
        #[arg(long, value_name = "BOARD_ROOT")]
        linked: Vec<std::path::PathBuf>,
        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,

        /// Only the bounded report overview, without Git, Coord or drift scans
        #[arg(long, conflicts_with = "linked")]
        reports_only: bool,

        /// Add a leading title marker that classifies a decision row
        #[arg(long = "decision-marker", value_name = "TAG")]
        decision_markers: Vec<String>,

        /// Use the last written drift report instead of running read-only reconcile
        #[arg(long, hide = true)]
        cached_drift: bool,
    },

    /// Show the canonical dispatch waves without changing the board or Coord presence
    Plan {
        /// Include another canonical board (repeatable)
        #[arg(long, value_name = "BOARD_ROOT")]
        linked: Vec<std::path::PathBuf>,
        /// Filter the derived plan by circuit, without repacking waves
        #[arg(long)]
        circuit: Option<String>,
        /// Filter the derived plan by track, without repacking waves
        #[arg(long)]
        track: Option<String>,
        /// Expand folded maintenance, verification/specification and check rows
        #[arg(long)]
        all: bool,
        /// Emit the canonical plan with summary counts and Steward metadata
        #[arg(long)]
        json: bool,
    },

    /// Create a new issue
    Create {
        /// Issue title (1-500 characters)
        title: String,

        /// Optional description
        description: Option<String>,

        /// Issue type (track, item, dream)
        #[arg(long = "type", value_name = "TYPE")]
        issue_type: Option<String>,

        /// Track to attach to (must be an existing issue with type track)
        #[arg(long)]
        track: Option<String>,

        /// Where this issue came from (note path, URL, conversation)
        #[arg(long)]
        source: Option<String>,

        /// Optional .handoff/ path for this item (generated by default)
        #[arg(long)]
        prompt: Option<String>,

        #[command(flatten)]
        dispatch: CreateDispatchArgs,

        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Claim an issue for the current session
    Claim {
        /// Issue ID (e.g., mn-abc123)
        id: String,
    },

    /// Mark an issue as done
    Done {
        /// Issue ID (e.g., mn-abc123)
        id: String,

        /// The `assessment` digest from `manna assess`; the close refuses
        /// when the item's acceptance state moved since that look
        #[arg(long)]
        assessment: Option<String>,
    },

    /// Print this session's public label and ownership proof (never the token)
    Identity {
        #[arg(long)]
        json: bool,
        /// Inspect this launch environment against the canonical clear list;
        /// exit 2 on leaks. Does not resolve identity or access any state
        #[arg(long, conflicts_with = "bind_hook")]
        preflight: bool,
        /// Hook-only: bind the conversation in a runtime's hook payload (stdin
        /// JSON) to the runtime process above this one. Only `antigravity`
        /// binds this way, and only from a process agy itself started as a
        /// hook: a command an agent runs is refused before its input is read.
        /// One process binds one conversation; a second one conflicts
        #[arg(long = "bind-hook", value_name = "RUNTIME")]
        bind_hook: Option<String>,
    },

    /// Grant, revoke, or list scoped coordinator authority
    Coordinator {
        #[command(subcommand)]
        command: managed_cli::CoordinatorCommands,
    },

    /// Durable scoped lead appointment, transfer, delegation and directory
    Lead {
        #[command(subcommand)]
        command: managed_cli::lead_cli::LeadCommands,
    },
    /// Durable staffing, host intents, work admission and pause control
    Teams {
        #[command(subcommand)]
        command: managed_cli::teams_cli::TeamCommands,
    },

    /// Coordinator-owned closure: require checks, correct, release, history, doctor
    Managed {
        #[command(subcommand)]
        command: managed_cli::ManagedCommands,
    },

    /// Record a claim-holder's managed submission or optional ordinary report (not acceptance)
    Submit {
        id: String,
        /// Report file, or `-` for stdin
        #[arg(long)]
        report: std::path::PathBuf,
        /// The source revision the report describes
        #[arg(long)]
        revision: Option<String>,
        /// Evidence references or receipts (repeatable; absence stays explicit)
        #[arg(long = "evidence")]
        evidence: Vec<String>,
        #[arg(long)]
        json: bool,
    },

    /// Record one required check as accepted at a pinned integration target
    Accept {
        id: String,
        #[arg(long)]
        check: String,
        /// Integration target reference (branch, remote-tracking ref, tag, or sha); pinned on first acceptance
        #[arg(long)]
        target: String,
        /// What was verified (a merge, a deploy id, a test run)
        #[arg(long)]
        evidence: String,
        /// The submission id you reviewed (`manna assess` prints submission_key); a
        /// submission that moved since your look is refused under the lock
        #[arg(long)]
        submission: String,
        /// The attempt you reviewed; a moved attempt is refused under the lock
        #[arg(long)]
        attempt: u32,
        /// Move the pinned target; earlier acceptances at the old target stop counting
        #[arg(long)]
        repin: bool,
        #[arg(long)]
        json: bool,
    },

    /// Read-only closure assessment: target, evidence, outstanding acceptance, authority, next action
    Assess {
        id: String,
        /// Integration target reference to compare against the pinned one
        #[arg(long)]
        target: Option<String>,
        /// A deployed revision the caller asserts; manna does not observe deployments
        #[arg(long)]
        deployed: Option<String>,
        #[arg(long)]
        json: bool,
    },

    /// Move a paired item to a one-based handoff priority and synchronize presentation
    Order {
        /// Issue ID (e.g., mn-abc123)
        id: String,

        /// Dense one-based priority position
        position: usize,
    },

    /// Synchronize numbered handoff filenames and the generated index from board state
    Sync,

    /// Abandon/release a claimed issue
    Abandon {
        /// Issue ID (e.g., mn-abc123)
        id: String,
    },

    /// Validate and bind an edited canonical handoff
    Handoff {
        #[command(subcommand)]
        command: HandoffCommands,
    },

    /// Initialize, inspect, or explicitly fork portable federation identity
    Federation {
        #[command(subcommand)]
        command: FederationCommands,
    },

    /// Add one typed outbound cross-board relation
    Relate {
        /// Local source issue ID
        local_id: String,

        /// Relation kind: counterpart, informed_by, depends_on, or supersedes
        #[arg(long)]
        kind: String,

        /// Portable target coordinate: manna://<board-id>/<issue-id>
        #[arg(long)]
        to: String,

        /// Optional human-readable target hint; never identity
        #[arg(long)]
        hint: Option<String>,
    },

    /// Remove one exact outbound cross-board relation
    Unrelate {
        /// Local source issue ID
        local_id: String,

        /// Relation kind
        #[arg(long)]
        kind: String,

        /// Portable target coordinate
        #[arg(long)]
        to: String,
    },

    /// List durable relations and optionally resolve registered counterparts
    Relations {
        /// Optional local source issue filter
        local_id: Option<String>,

        /// Resolve through the machine-local serve registry
        #[arg(long)]
        resolve: bool,

        /// Fail for missing targets or divergent replicas; unavailable is valid
        #[arg(long)]
        check: bool,

        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Add a blocker dependency
    Block {
        /// Issue ID to mark as blocked
        id: String,

        /// ID of the blocking issue
        blocker_id: String,
    },

    /// Remove a blocker dependency
    Unblock {
        /// Issue ID to unblock
        id: String,

        /// ID of the blocker to remove
        blocker_id: String,
    },

    /// List issues with optional status filter
    List {
        /// Filter by status (open, in_progress, blocked, done)
        #[arg(long)]
        status: Option<String>,

        /// Filter by issue type (track, item, dream)
        #[arg(long = "type", value_name = "TYPE")]
        issue_type: Option<String>,

        /// Filter by track membership
        #[arg(long)]
        track: Option<String>,

        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Locate an id on all registered boards without deriving board state
    Locate {
        /// Issue ID (mn- followed by at least six lowercase hex digits)
        id: String,
        /// Emit matches, unreadable boards, absent roots and examined count as JSON
        #[arg(long)]
        json: bool,
    },

    /// Show issue details
    Show {
        /// Issue ID (e.g., mn-abc123)
        id: String,
        /// Load complete report text, revisions, decisions and event references on demand
        #[arg(long)]
        report: bool,
        /// Read an exact historical submission key instead of the latest report
        #[arg(long, requires = "report")]
        submission: Option<String>,
        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Update issue metadata; lifecycle state changes use dedicated verbs
    Update {
        /// Issue ID (e.g., mn-abc123)
        id: String,

        /// New title
        #[arg(long)]
        title: Option<String>,

        /// New description
        #[arg(long)]
        description: Option<String>,

        /// Rejected compatibility flag; use claim, done, abandon, block, or unblock
        #[arg(long)]
        status: Option<String>,

        /// New issue type (track, item, dream)
        #[arg(long = "type", value_name = "TYPE")]
        issue_type: Option<String>,

        /// New track edge (empty string clears it)
        #[arg(long)]
        track: Option<String>,

        /// New source citation (empty string clears it)
        #[arg(long)]
        source: Option<String>,

        /// Work-order pointer (strict item pointers cannot be cleared or repointed)
        #[arg(long)]
        prompt: Option<String>,

        #[command(flatten)]
        dispatch: UpdateDispatchArgs,

        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Delete an issue permanently
    Delete {
        /// Issue ID (e.g., mn-abc123)
        id: String,
    },

    /// Output context blob for AI agents
    Context {
        /// Maximum tokens for context (default 8000)
        #[arg(long, default_value = "8000")]
        max_tokens: usize,

        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// File a dream (idea spark) on the nearest board or the global inbox
    Dream {
        /// The spark (issue title)
        spark: String,

        /// The substance of the idea (the spark stays a short title)
        #[arg(long)]
        description: Option<String>,

        /// Track to attach to (must be an existing issue with type track)
        #[arg(long)]
        track: Option<String>,

        /// Where the spark came from (note path, URL, conversation)
        #[arg(long)]
        source: Option<String>,
    },

    /// Check board grammar; findings exit 1, clean exits 0
    Lint {
        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Detect drift between the board and reality (git, claims, blockers, docs)
    Reconcile {
        /// Apply safe fixes (abandon dead claims, unblock resolved blockers)
        #[arg(long)]
        fix: bool,

        /// Write findings to .manna/drift.yaml
        #[arg(long)]
        write_drift: bool,

        /// Days before an open dream counts as stale
        #[arg(long, default_value = "14")]
        dream_age_days: i64,

        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,

        /// With --fix: apply fixes only for these finding kinds
        /// (comma-separated snake_case names, e.g. dead_claim,blocker_desync).
        /// Other findings stay advisory. Unknown names are refused.
        #[arg(long, value_delimiter = ',')]
        only: Vec<String>,
    },
}

#[derive(Subcommand)]
enum HandoffCommands {
    /// Seal the complete handoff contents to its Manna item
    Seal {
        /// Issue ID (e.g., mn-abc123)
        id: String,
        #[arg(long)]
        json: bool,
    },
    /// Give an existing track its dispatch work order (idempotent; adopts a document already at the canonical path)
    Attach {
        /// Track ID (e.g., mn-abc123)
        id: String,
    },
}

#[derive(Subcommand)]
enum FederationCommands {
    /// Idempotently create this board's tracked federation identity
    Init,

    /// Show local federation identity and declaration counts
    Status {
        /// Emit JSON instead of YAML
        #[arg(long)]
        json: bool,
    },

    /// Intentionally fork identity, archive the inherited manifest, and clear relations
    Fork {
        /// Human reason recorded in the tracked federation archive
        #[arg(long)]
        reason: String,
    },
}

struct CreateRequest {
    title: String,
    description: Option<String>,
    issue_type: Option<String>,
    track: Option<String>,
    source: Option<String>,
    prompt: Option<String>,
    dispatch: CreateDispatchArgs,
    json: bool,
}

struct UpdateRequest {
    id: String,
    title: Option<String>,
    description: Option<String>,
    status: Option<String>,
    issue_type: Option<String>,
    track: Option<String>,
    source: Option<String>,
    prompt: Option<String>,
    dispatch: UpdateDispatchArgs,
    json: bool,
}

// ============================================================================
// YAML Response Types
// ============================================================================

#[derive(Serialize)]
struct SuccessResponse<T: Serialize> {
    success: bool,
    #[serde(flatten)]
    data: T,
}

#[derive(Serialize)]
struct ErrorResponse {
    success: bool,
    error: String,
}

#[derive(Serialize)]
struct IssueData {
    issue: Issue,
    /// How old the timestamps above are, rendered rather than stored.
    ///
    /// A sibling rather than a suffix on `created_at`/`updated_at`: those two
    /// are RFC 3339 fields that `--json` consumers parse, and an age glued
    /// inside them would break every parser to save a reader one line. The
    /// exact timestamps stay exact, and the distance sits next to them.
    age: IssueAge,
}

impl IssueData {
    fn new(issue: Issue) -> Self {
        IssueData {
            age: (&issue).into(),
            issue,
        }
    }
}

#[derive(Serialize)]
struct CreateData {
    #[serde(flatten)]
    created: IssueData,
    #[serde(skip_serializing_if = "Option::is_none")]
    dispatch_resolved: Option<ResolvedDispatch>,
}

impl CreateData {
    fn new(issue: Issue) -> Self {
        let dispatch_resolved = issue
            .dispatch
            .as_ref()
            .map(|spec| load_staffing_policy().resolve(spec));
        CreateData {
            created: IssueData::new(issue),
            dispatch_resolved,
        }
    }
}

/// `show`: the row, its age, and for a track the board's answer to what it
/// still owes. Report summaries are additive; full text is requested explicitly.
#[derive(Serialize)]
struct ShowData {
    issue: Issue,
    age: IssueAge,
    #[serde(skip_serializing_if = "Option::is_none")]
    dispatch_resolved: Option<ResolvedDispatch>,
    #[serde(skip_serializing_if = "Option::is_none")]
    children: Option<TrackChildren>,
    reports: serde_json::Value,
    #[serde(skip_serializing_if = "Option::is_none")]
    report_detail: Option<serde_json::Value>,
}

/// `handoff attach`: whether the pair changed and whether a document already
/// at the canonical path was adopted rather than generated.
#[derive(Serialize)]
struct HandoffAttachData {
    changed: bool,
    adopted: bool,
    issue: Issue,
    age: IssueAge,
}

/// A managed close whose row write landed but whose audit transaction did
/// not: the row is done and its dependents released, yet the command fails
/// (nonzero) so no caller reads a clean close. `manna managed recover <id>`
/// finishes the transaction.
#[derive(Serialize)]
struct IncompleteCloseData {
    success: bool,
    error: String,
    #[serde(flatten)]
    closed: IssueData,
    released: Vec<String>,
    authority: &'static str,
    transaction: String,
    next_action: String,
}

#[derive(Serialize)]
struct DoneData {
    #[serde(flatten)]
    completed: IssueData,
    released: Vec<String>,
    /// What authorized the close: `owner` (the claim-holder's proof),
    /// `evidence` (landed trailer commits), or `operator` (the human's word).
    authority: &'static str,
    /// Landed commits that carried this item's trailer and touched source.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    evidence: Vec<String>,
    /// Paperwork drift observed while closing. Advisory: lint and reconcile
    /// carry the same findings; a close never waits on them.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    warnings: Vec<String>,
}

#[derive(Serialize)]
struct ClaimData {
    coord_binding: serde_json::Value,
    #[serde(flatten)]
    issue: IssueData,
    /// Shadow work orders seen at claim time. Advisory, never a refusal.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    warnings: Vec<String>,
}

/// The two distances a reader of one issue actually asks about: how long ago
/// it was filed, and how long since anything happened to it.
#[derive(Serialize)]
struct IssueAge {
    created: String,
    updated: String,
}

impl From<&Issue> for IssueAge {
    fn from(issue: &Issue) -> Self {
        IssueAge {
            created: age_of(issue.created_at),
            updated: age_of(issue.updated_at),
        }
    }
}

/// `update` result. The authorization line appears only when a type change
/// crossed the dream boundary, because that crossing is the act that decides
/// whether an agent may work the row.
#[derive(Serialize)]
struct UpdateData {
    issue: Issue,
    #[serde(skip_serializing_if = "Option::is_none")]
    dispatch_resolved: Option<ResolvedDispatch>,
    #[serde(skip_serializing_if = "Option::is_none")]
    authorization: Option<String>,
}

#[derive(Serialize)]
struct IssueListData {
    issues: Vec<IssueSummary>,
}

#[derive(Serialize)]
struct IssueSummary {
    id: String,
    title: String,
    status: IssueStatus,
    #[serde(skip_serializing_if = "Option::is_none")]
    claimed_by: Option<String>,
    #[serde(rename = "type", skip_serializing_if = "is_default_type")]
    issue_type: IssueType,
    #[serde(skip_serializing_if = "Option::is_none")]
    track: Option<String>,
    /// When the row last moved, and how long ago that was: `2026-07-27 (7d
    /// ago)`. A list is where a stale row hides, so every row says its age.
    updated: String,
    /// Present only on dreams: the row is visible but not workable.
    #[serde(skip_serializing_if = "Option::is_none")]
    gate: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    dispatch: Option<DispatchSpec>,
    #[serde(skip_serializing_if = "Option::is_none")]
    dispatch_resolved: Option<ResolvedDispatch>,
}

#[derive(Serialize)]
struct StatusData {
    session_id: String,
    claimed_issues: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    workflow_version: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    handoff_dir: Option<String>,
}

#[derive(Serialize)]
struct ContextData {
    context: String,
}

#[derive(Serialize)]
struct InitData {
    initialized: bool,
    path: String,
    workflow: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    workflow_version: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    handoff_path: Option<String>,
    git_tracked: bool,
    gitignore_updated: bool,
    recovered_transactions: usize,
    upgraded_items: usize,
    restored_config: bool,
    federation_path: String,
    board_id: String,
    federation_created: bool,
}

#[derive(Serialize)]
struct MigrationData {
    migrated: bool,
    recovered_transaction: bool,
    workflow: String,
    paired_items: usize,
    historical_rows: usize,
    exempt_rows: usize,
    released_claims: usize,
    federation_path: String,
    board_id: String,
    federation_created: bool,
}

#[derive(Serialize)]
struct HandoffSyncData {
    changed: bool,
    renamed: usize,
    ordered_items: usize,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    held_claimed: Vec<String>,
    /// Receipt of the steward catalog pass `sync` ran (`.manna/steward.json`):
    /// what was taken in, what the whole-board Steward wrote, or why nothing
    /// ran. Present only on `manna sync`.
    #[serde(skip_serializing_if = "Option::is_none")]
    steward: Option<serde_json::Value>,
}

impl From<HandoffSyncResult> for HandoffSyncData {
    fn from(result: HandoffSyncResult) -> Self {
        HandoffSyncData {
            changed: result.changed,
            renamed: result.renamed,
            ordered_items: result.ordered_items,
            held_claimed: result.held_claimed,
            steward: None,
        }
    }
}

#[derive(Serialize)]
struct DreamData {
    issue: Issue,
    /// Which board received the dream (directory containing .manna/)
    board: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    note: Option<String>,
}

#[derive(Serialize)]
struct LintData {
    clean: bool,
    findings: Vec<LintFinding>,
}

#[derive(Serialize)]
struct ReconcileData {
    findings: Vec<Finding>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    fixed: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    fix_failures: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    drift_written: Option<String>,
}

/// Shape pinned by the drift.yaml integration contract.
#[derive(Serialize)]
struct DriftReport {
    generated_at: String,
    session: Option<String>,
    findings: Vec<Finding>,
}

// ============================================================================
// Helper Functions
// ============================================================================

/// The contract `identity` states its answer under. A reader that must not
/// act on an answer it does not understand (coord beneath a host-bound
/// runtime) accepts this exact value and refuses anything else, a missing
/// block included: an older binary answers without one.
pub(crate) const IDENTITY_CONTRACT: &str = "manna-identity/1";

/// How a session identity was resolved.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum IdentitySource {
    /// A complete `MANNA_SESSION_ID` + `MANNA_SESSION_TOKEN` pin.
    Explicit,
    /// The conversation a host-bound runtime's hook bound to its process.
    Host { runtime: &'static str },
    /// An opaque session id a runtime exported to its shells.
    Environment {
        runtime: &'static str,
        variable: &'static str,
    },
    /// The human at a terminal.
    Operator,
}

/// A session identity and where it came from.
pub(crate) struct ResolvedIdentity {
    pub identity: SessionIdentity,
    pub source: IdentitySource,
}

/// Why no identity was given: a word a caller can branch on, the host-bound
/// runtime the caller runs under when that is why, and the sentence a person
/// reads.
pub(crate) struct IdentityRefusal {
    pub state: &'static str,
    pub runtime: Option<&'static str>,
    pub message: String,
}

impl IdentityRefusal {
    fn new(state: &'static str, runtime: Option<&'static str>, message: impl Into<String>) -> Self {
        Self {
            state,
            runtime,
            message: message.into(),
        }
    }
}

/// Resolve the pinned, authenticated session identity used for ownership,
/// and say how it was resolved.
///
/// Per-process fallbacks make separate `claim` and `done` invocations appear
/// to be different sessions. They also turn a visible owner label into a
/// forgeable credential. Mutations therefore fail closed unless both values
/// were pinned explicitly or an agent host supplies an opaque runtime identity
/// whose proof can be derived under the machine-local Manna key.
pub(crate) fn resolve_session_identity() -> Result<ResolvedIdentity, IdentityRefusal> {
    // Empty counts as unset: hooks neutralize a stale half-pinned pair by
    // blanking it, so derivation below can take over after a restart.
    let id = std::env::var("MANNA_SESSION_ID")
        .ok()
        .filter(|value| !value.trim().is_empty());
    let token = std::env::var("MANNA_SESSION_TOKEN")
        .ok()
        .filter(|value| !value.trim().is_empty());
    match (id, token) {
        (Some(id), Some(token)) => {
            return SessionIdentity::from_token(&id, &token)
                .and_then(|identity| {
                    let identity = if manna_core::gui_operator::is_request(
                        std::env::var("MANNA_OPERATOR").ok().as_deref(),
                    )
                    {
                        host::verify_gui_operator_origin(host_session())?;
                        manna_core::gui_operator::authenticate(&identity)?;
                        identity.into_operator()
                    } else {
                        identity
                    };
                    Ok(ResolvedIdentity {
                        identity,
                        source: IdentitySource::Explicit,
                    })
                })
                .map_err(|message| IdentityRefusal::new("invalid-pin", None, message));
        }
        (Some(_), None) => {
            return Err(IdentityRefusal::new(
                "half-pinned",
                None,
                "MANNA_SESSION_ID is pinned but MANNA_SESSION_TOKEN is missing; ownership requires both values. Restart-durable alternative: unset MANNA_SESSION_ID and export CLAUDE_SESSION_ID — its proof re-derives under the machine-local key after any process restart",
            ))
        }
        (None, Some(_)) => {
            return Err(IdentityRefusal::new(
                "half-pinned",
                None,
                "MANNA_SESSION_TOKEN is pinned but MANNA_SESSION_ID is missing; ownership requires both values",
            ))
        }
        (None, None) => {}
    }
    if manna_core::gui_operator::is_request(std::env::var("MANNA_OPERATOR").ok().as_deref()) {
        return Err(IdentityRefusal::new(
            "invalid-pin", None,
            "GUI operator authority requires a complete private host identity pin",
        ));
    }

    // A runtime whose session is bound to its process (the Antigravity CLI)
    // is decided by the ancestry alone. Nothing below this point runs for it:
    // the environment a launching Claude or Codex session left behind names
    // that session, not this one, and a terminal on stdin is the agent's
    // pseudo-terminal, not the operator's keyboard.
    //
    // When what this process runs under could not be seen at all, a terminal
    // on stdin proves nothing either: `unseen` carries why.
    let mut unseen: Option<&str> = None;
    match host_session() {
        HostSession::Bound { host, binding } => {
            return runtime_session_identity(host.runtime, &binding.conversation)
                .map(|identity| ResolvedIdentity {
                    identity,
                    source: IdentitySource::Host {
                        runtime: host.runtime,
                    },
                })
                .map_err(|message| IdentityRefusal::new("error", Some(host.runtime), message));
        }
        HostSession::Unbound { host, reason } => {
            return Err(IdentityRefusal::new(
                "unbound",
                Some(host.runtime),
                host::unbound_message(host, reason),
            ))
        }
        HostSession::Conflict { host, binding } => {
            return Err(IdentityRefusal::new(
                "conflict",
                Some(host.runtime),
                host::conflict_message(host, binding),
            ))
        }
        HostSession::Mismatch {
            host,
            binding,
            marker,
        } => {
            return Err(IdentityRefusal::new(
                "mismatch",
                Some(host.runtime),
                host::mismatch_message(host, binding, marker),
            ))
        }
        HostSession::Nested { inner, outer } => {
            return Err(IdentityRefusal::new(
                "nested",
                Some(outer.runtime),
                host::nested_message(inner, outer),
            ))
        }
        HostSession::Unverified { runtime, reason } => {
            return Err(IdentityRefusal::new(
                "unverified",
                Some(runtime),
                host::unverified_message(reason),
            ))
        }
        HostSession::Unseen { reason } => unseen = Some(reason.as_str()),
        HostSession::Environment => {}
    }

    // Codex cannot persist arbitrary environment returned by SessionStart,
    // but it does pin one opaque thread identifier across every shell. Derive
    // a private proof under a machine-local key while exposing only coord's
    // compact public label. The same pattern covers hosts that provide their
    // own opaque Claude identity when the Claude env-file hook is unavailable.
    for &(runtime, variable) in launch_identity::ENVIRONMENT_IDENTITIES {
        if let Ok(opaque_id) = std::env::var(variable) {
            if !opaque_id.trim().is_empty() {
                return runtime_session_identity(runtime, &opaque_id)
                    .map(|identity| ResolvedIdentity {
                        identity,
                        source: IdentitySource::Environment { runtime, variable },
                    })
                    .map_err(|message| IdentityRefusal::new("error", None, message));
            }
        }
    }

    // The human at the keyboard. No agent runtime pinned anything and stdin
    // is a terminal, so this is the operator's own shell: derive a proof under
    // the same machine-local key, labelled by login name. Agent hosts run
    // their shells on pipes and never reach this branch. `MANNA_OPERATOR=0`
    // opts a terminal out (a script that must act as a pinned lane).
    //
    // It is the operator's shell only when Manna can see that no agent
    // runtime is above it. A command beneath `agy` holds `agy`'s terminal,
    // and one that drops the marker and keeps `ps` from starting would
    // otherwise arrive here as the operator.
    if let Some(reason) = unseen {
        return Err(IdentityRefusal::new(
            "unpinned",
            None,
            host::unseen_message(reason),
        ));
    }
    if operator_fallback_enabled() {
        host::operator_environment_guard()
            .and_then(|_| host::ProcessTable::ancestry(std::process::id()))
            .and_then(|table| host::operator_ancestry_guard(&table, std::process::id()))
            .map_err(|message| IdentityRefusal::new("unpinned", None, message))?;
        if let Some(user) = operator_user() {
            return runtime_session_identity("operator", &user)
                .map(|identity| ResolvedIdentity {
                    identity: identity.into_operator(),
                    source: IdentitySource::Operator,
                })
                .map_err(|message| IdentityRefusal::new("error", None, message));
        }
    }

    Err(IdentityRefusal::new(
        "unpinned",
        None,
        "Manna session identity is not pinned; start through an agent-do session hook, run from your own terminal (operator identity), or export both MANNA_SESSION_ID and a secret MANNA_SESSION_TOKEN",
    ))
}

/// The session identity alone, for the many callers that only need to act.
fn get_session_identity() -> Result<SessionIdentity, String> {
    resolve_session_identity()
        .map(|resolved| resolved.identity)
        .map_err(|refusal| refusal.message)
}

/// The host session of this process, read once: the ancestry and the binding
/// store are the same for every identity question one invocation asks.
fn host_session() -> &'static HostSession {
    static HOST_SESSION: std::sync::OnceLock<HostSession> = std::sync::OnceLock::new();
    HOST_SESSION.get_or_init(host::resolve_host_session)
}

/// True when the operator derivation may run: stdin is a terminal and the
/// operator has not opted out with `MANNA_OPERATOR=0`.
fn operator_fallback_enabled() -> bool {
    use std::io::IsTerminal;
    if std::env::var("MANNA_OPERATOR")
        .ok()
        .is_some_and(|value| value.trim() == "0")
    {
        return false;
    }
    std::io::stdin().is_terminal()
}

/// The login name the operator identity is labelled by.
fn operator_user() -> Option<String> {
    ["USER", "LOGNAME"]
        .into_iter()
        .filter_map(|name| std::env::var(name).ok())
        .map(|value| value.trim().to_string())
        .find(|value| !value.is_empty())
}

fn require_session_identity() -> SessionIdentity {
    get_session_identity().unwrap_or_else(|error| output_error(&error, EXIT_NEEDS_AUTHORIZATION))
}

fn current_session_label() -> Option<String> {
    if let Ok(id) = std::env::var("MANNA_SESSION_ID") {
        if !id.trim().is_empty() {
            return Some(id);
        }
    }
    match host_session() {
        HostSession::Bound { host, binding } => {
            return runtime_session_label(host.runtime, &binding.conversation).ok();
        }
        // Unbound, conflicted, mismatched, nested or unverified under a
        // host-bound runtime: no label, and never a parent's.
        HostSession::Unbound { .. }
        | HostSession::Conflict { .. }
        | HostSession::Mismatch { .. }
        | HostSession::Nested { .. }
        | HostSession::Unverified { .. } => return None,
        HostSession::Unseen { .. } | HostSession::Environment => {}
    }
    for &(runtime, variable) in launch_identity::ENVIRONMENT_IDENTITIES {
        if let Ok(opaque_id) = std::env::var(variable) {
            if let Ok(label) = runtime_session_label(runtime, &opaque_id) {
                return Some(label);
            }
        }
    }
    // The operator's label, like the operator's identity, needs an ancestry
    // Manna can see.
    if matches!(host_session(), HostSession::Unseen { .. }) {
        return None;
    }
    if operator_fallback_enabled() {
        if let Some(label) =
            operator_user().and_then(|user| runtime_session_label("operator", &user).ok())
        {
            return Some(label);
        }
    }
    None
}

/// Output success response as YAML and exit with success code.
fn output_success<T: Serialize>(data: T) -> ! {
    let response = SuccessResponse {
        success: true,
        data,
    };
    println!(
        "{}",
        serde_yaml::to_string(&response).unwrap_or_else(|e| {
            format!("success: false\nerror: \"YAML serialization error: {}\"", e)
        })
    );
    std::process::exit(EXIT_SUCCESS);
}

/// Output success response as JSON and exit with success code.
fn output_success_json<T: Serialize>(data: T) -> ! {
    let response = SuccessResponse {
        success: true,
        data,
    };
    println!(
        "{}",
        serde_json::to_string(&response).unwrap_or_else(|e| {
            format!(
                "{{\"success\":false,\"error\":\"JSON serialization error: {}\"}}",
                e
            )
        })
    );
    std::process::exit(EXIT_SUCCESS);
}

/// Print a success-shaped response and exit with the given code.
///
/// Lint and reconcile are gates: the body reports findings, the exit code
/// carries the verdict, so they cannot use output_success (always 0).
fn output_with_exit<T: Serialize>(data: T, json: bool, exit_code: i32) -> ! {
    let response = SuccessResponse {
        success: true,
        data,
    };
    if json {
        println!(
            "{}",
            serde_json::to_string(&response).unwrap_or_else(|e| {
                format!(
                    "{{\"success\":false,\"error\":\"JSON serialization error: {}\"}}",
                    e
                )
            })
        );
    } else {
        println!(
            "{}",
            serde_yaml::to_string(&response).unwrap_or_else(|e| {
                format!("success: false\nerror: \"YAML serialization error: {}\"", e)
            })
        );
    }
    std::process::exit(exit_code);
}

/// Output error response as YAML and exit with specified code.
fn output_error(error: &str, exit_code: i32) -> ! {
    let response = ErrorResponse {
        success: false,
        error: error.to_string(),
    };
    println!(
        "{}",
        serde_yaml::to_string(&response).unwrap_or_else(|e| {
            format!("success: false\nerror: \"YAML serialization error: {}\"", e)
        })
    );
    std::process::exit(exit_code);
}

/// A failed command whose partial outcome the caller must still see: the
/// payload carries `success: false` and the error beside what did land.
fn output_failure<T: Serialize>(data: T, exit_code: i32) -> ! {
    println!(
        "{}",
        serde_yaml::to_string(&data).unwrap_or_else(|e| {
            format!("success: false\nerror: \"YAML serialization error: {}\"", e)
        })
    );
    std::process::exit(exit_code);
}

/// Output an error response as JSON and exit with the specified code.
fn output_error_json(error: &str, exit_code: i32) -> ! {
    let response = ErrorResponse {
        success: false,
        error: error.to_string(),
    };
    println!(
        "{}",
        serde_json::to_string(&response).unwrap_or_else(|serialization| {
            format!(
                "{{\"success\":false,\"error\":\"JSON serialization error: {}\"}}",
                serialization
            )
        })
    );
    std::process::exit(exit_code);
}

/// Convert MannaError to exit code.
fn error_to_exit_code(err: &MannaError) -> i32 {
    match err {
        MannaError::IssueNotFound(_) => EXIT_USER_ERROR,
        MannaError::IssueAlreadyExists(_) => EXIT_USER_ERROR,
        MannaError::InvalidStatusTransition { .. } => EXIT_USER_ERROR,
        MannaError::InvalidId(_) => EXIT_USER_ERROR,
        MannaError::MutationRejected(_) => EXIT_USER_ERROR,
        MannaError::RecoveryConflict(_) => EXIT_USER_ERROR,
        MannaError::Io(_) => EXIT_SYSTEM_ERROR,
        MannaError::Json(_) => EXIT_SYSTEM_ERROR,
        MannaError::NotInitialized => EXIT_USER_ERROR,
        MannaError::LockFailed(_) => EXIT_SYSTEM_ERROR,
    }
}

/// Handle MannaError by outputting YAML error and exiting.
fn handle_manna_error(err: MannaError) -> ! {
    let exit_code = error_to_exit_code(&err);
    output_error(&err.to_string(), exit_code);
}

/// Parse status string to IssueStatus.
fn parse_status(s: &str) -> Result<IssueStatus, String> {
    match s.to_lowercase().as_str() {
        "open" => Ok(IssueStatus::Open),
        "in_progress" => Ok(IssueStatus::InProgress),
        "blocked" => Ok(IssueStatus::Blocked),
        "done" => Ok(IssueStatus::Done),
        _ => Err(format!(
            "Invalid status '{}'. Valid options: open, in_progress, blocked, done",
            s
        )),
    }
}

/// Parse issue type string to IssueType.
fn parse_issue_type(s: &str) -> Result<IssueType, String> {
    match s.to_lowercase().as_str() {
        "track" => Ok(IssueType::Track),
        "item" => Ok(IssueType::Item),
        "dream" => Ok(IssueType::Dream),
        _ => Err(format!(
            "Invalid type '{}'. Valid options: track, item, dream",
            s
        )),
    }
}

/// Validate that a --track target exists on the board and is a track.
fn validate_track_target(issues: &[Issue], track_id: &str) -> Result<(), String> {
    match issues.iter().find(|i| i.id == track_id) {
        None => Err(format!("Track {} not found", track_id)),
        Some(target) if target.issue_type != IssueType::Track => Err(format!(
            "Issue {} is not a track (type: {})",
            track_id, target.issue_type
        )),
        Some(_) => Ok(()),
    }
}

/// Find issue by ID or exit with error.
fn find_issue(issues: &[Issue], id: &str) -> Issue {
    issues
        .iter()
        .find(|i| i.id == id)
        .cloned()
        .unwrap_or_else(|| {
            output_error(&issue_not_found_message(id), EXIT_USER_ERROR);
        })
}

/// "Not found" that names where the id actually lives. The wrong checkout is
/// the common cause, and the estate registry already knows every board.
fn issue_not_found_message(id: &str) -> String {
    match locate_issue_on_registered_boards(id) {
        Some((board, root)) => format!(
            "Issue {} not found on this board; it lives on {} ({}). Run the command from that checkout.",
            id, board, root
        ),
        None => format!("Issue {} not found", id),
    }
}

/// The human pointer and machine lookup share the same direct row scan.
fn locate_issue_on_registered_boards(id: &str) -> Option<(String, String)> {
    let here = board_root().canonicalize().ok();
    manna_core::locate::locate(id)
        .ok()?
        .matches
        .into_iter()
        .find(|board| {
            here.as_ref()
                .zip(Path::new(&board.root).canonicalize().ok())
                .is_none_or(|(here, there)| here != &there)
        })
        .map(|board| (board.name, board.root))
}

fn cmd_locate(id: String, json: bool) -> ! {
    match manna_core::locate::locate(&id) {
        Ok(result) => output_with_exit(result, json, EXIT_SUCCESS),
        Err(error) => {
            let code = if manna_core::locate::valid_id(&id) {
                EXIT_SYSTEM_ERROR
            } else {
                EXIT_USER_ERROR
            };
            if json {
                output_error_json(&error, code)
            } else {
                output_error(&error, code)
            }
        }
    }
}

fn load_board_workflow(store: &MannaStore) -> (Vec<Issue>, Option<WorkflowConfig>) {
    if let Err(error) = store.validate_storage_root() {
        handle_manna_error(error);
    }
    if let Err(error) = recover_legacy_migration(&board_root(), store) {
        output_error(
            &format!("Cannot recover Manna legacy migration: {}", error),
            EXIT_SYSTEM_ERROR,
        );
    }
    let mut issues = match store.load_issues() {
        Ok(issues) => issues,
        Err(error) => handle_manna_error(error),
    };
    let workflow = match load_workflow_for_board(&board_root(), &issues) {
        Ok(config) => config,
        Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
    };
    if let Some(config) = workflow.as_ref() {
        if let Err(error) = validate_scaffold(&board_root(), config) {
            output_error(&error, EXIT_SYSTEM_ERROR);
        }
        if let Err(error) = recover_pair_transactions(&board_root(), store, config) {
            output_error(
                &format!("Cannot recover Manna workflow transaction: {}", error),
                EXIT_SYSTEM_ERROR,
            );
        }
        issues = match store.load_issues() {
            Ok(issues) => issues,
            Err(error) => handle_manna_error(error),
        };
    }
    if let Err(error) = federation::recover_transaction(&board_root(), store) {
        output_error(
            &format!("Cannot recover Manna federation transaction: {}", error),
            EXIT_SYSTEM_ERROR,
        );
    }
    (issues, workflow)
}

// ============================================================================
// Command Implementations
// ============================================================================

fn pause_init_before_federation_for_test() {
    if std::env::var("MANNA_TESTING").as_deref() != Ok("1") {
        return;
    }
    let Ok(raw) = std::env::var("MANNA_TEST_INIT_PAUSE_BEFORE_FEDERATION_MS") else {
        return;
    };
    let Ok(milliseconds) = raw.parse::<u64>() else {
        return;
    };
    std::thread::sleep(std::time::Duration::from_millis(milliseconds.min(60_000)));
}

/// Resolve board paths without changing cwd: caller-supplied report paths
/// and other non-board inputs must still refer to the worker checkout.
fn board_root() -> PathBuf {
    let local = Path::new(".")
        .canonicalize()
        .unwrap_or_else(|error| output_error(&error.to_string(), EXIT_SYSTEM_ERROR));
    let root = manna_core::store::resolve_board_root(&local)
        .unwrap_or_else(|error| output_error(&error.to_string(), EXIT_SYSTEM_ERROR));
    // Keep existing primary-checkout diagnostics and relative path receipts.
    // Only a linked worktree needs an absolute path outside the caller's cwd.
    if root == local {
        PathBuf::from(".")
    } else {
        root
    }
}

fn cmd_init(git_tracked: String) -> ! {
    let track_mode = match git_tracked.parse::<GitTrackMode>() {
        Ok(mode) => mode,
        Err(error) => output_error(&error, EXIT_USER_ERROR),
    };
    let root = board_root()
        .canonicalize()
        .unwrap_or_else(|error| handle_manna_error(error.into()));
    let local = Path::new(".")
        .canonicalize()
        .unwrap_or_else(|error| handle_manna_error(error.into()));
    if root != local {
        output_error(
            &format!(
                "Cannot init a linked worktree: the primary checkout owns the Manna board at {}",
                root.display()
            ),
            EXIT_SYSTEM_ERROR,
        );
    }
    let store = MannaStore::new(Path::new("."));
    let workflow = match initialize_workflow_with_tracking(Path::new("."), &store, track_mode) {
        Ok(initialized) => initialized,
        Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
    };
    pause_init_before_federation_for_test();
    let federation = match federation::initialize(Path::new("."), &store) {
        Ok(initialized) => initialized,
        Err(error) => handle_manna_error(error),
    };
    let resolved_tracked = workflow.as_ref().map_or_else(
        || board_is_git_tracked(Path::new(".")).unwrap_or(true),
        |state| state.git_tracked,
    );

    output_success(InitData {
        initialized: true,
        path: ".manna".to_string(),
        workflow: if workflow.is_some() {
            "strict".to_string()
        } else {
            "legacy".to_string()
        },
        workflow_version: workflow.as_ref().map(|state| state.config.version),
        handoff_path: workflow.as_ref().map(|_| HANDOFF_DIR.to_string()),
        git_tracked: resolved_tracked,
        gitignore_updated: workflow
            .as_ref()
            .is_some_and(|state| state.gitignore_updated),
        recovered_transactions: workflow
            .as_ref()
            .map_or(0, |state| state.recovered_transactions),
        upgraded_items: workflow.as_ref().map_or(0, |state| state.upgraded_items),
        restored_config: workflow.as_ref().is_some_and(|state| state.restored_config),
        federation_path: federation.path,
        board_id: federation.federation.board_id,
        federation_created: federation.changed,
    });
}

fn cmd_migrate() -> ! {
    let store = MannaStore::new(Path::new("."));
    if let Err(error) = store.init() {
        handle_manna_error(error);
    }
    let result = match migrate_legacy_board(Path::new("."), &store) {
        Ok(result) => result,
        Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
    };
    let federation = match federation::initialize(Path::new("."), &store) {
        Ok(initialized) => initialized,
        Err(error) => handle_manna_error(error),
    };
    output_success(MigrationData {
        migrated: result.migrated,
        recovered_transaction: result.recovered_transaction,
        workflow: "strict".to_string(),
        paired_items: result.paired_items,
        historical_rows: result.historical_rows,
        exempt_rows: result.exempt_rows,
        released_claims: result.released_claims,
        federation_path: federation.path,
        board_id: federation.federation.board_id,
        federation_created: federation.changed,
    });
}

fn cmd_status() -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let session_id = current_session_label().unwrap_or_else(|| "unbound".to_string());

    let (issues, workflow) = load_board_workflow(&store);
    let claimed_issues: Vec<String> = issues
        .iter()
        .filter(|issue| issue.claimed_by.as_ref() == Some(&session_id))
        .map(|issue| issue.id.clone())
        .collect();

    output_success(StatusData {
        session_id,
        claimed_issues,
        workflow_version: workflow.as_ref().map(|config| config.version),
        handoff_dir: workflow.map(|config| config.handoff_dir),
    });
}

fn parse_relation_kind(value: &str) -> RelationKind {
    value
        .parse::<RelationKind>()
        .unwrap_or_else(|error| output_error(&error, EXIT_USER_ERROR))
}

fn parse_manna_uri(value: &str) -> MannaUri {
    value
        .parse::<MannaUri>()
        .unwrap_or_else(|error| output_error(&error, EXIT_USER_ERROR))
}

fn cmd_federation_init() -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let _ = load_board_workflow(&store);
    match federation::initialize(&board_root(), &store) {
        Ok(result) => output_success(result),
        Err(error) => handle_manna_error(error),
    }
}

fn cmd_federation_status(json: bool) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let (issues, _) = load_board_workflow(&store);
    match federation::status(&board_root(), &issues) {
        Ok(result) if json => output_success_json(result),
        Ok(result) => output_success(result),
        Err(error) => output_error(&error, EXIT_USER_ERROR),
    }
}

fn cmd_federation_fork(reason: String) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let _ = load_board_workflow(&store);
    let session = require_session_identity();
    match federation::fork(&board_root(), &store, &session, &reason) {
        Ok(result) => output_success(result),
        Err(error) => handle_manna_error(error),
    }
}

fn cmd_relate(local_id: String, kind: String, to: String, hint: Option<String>) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let _ = load_board_workflow(&store);
    let session = require_session_identity();
    let relation = Relation {
        from: local_id,
        kind: parse_relation_kind(&kind),
        to: parse_manna_uri(&to),
        hint: hint
            .map(|value| value.trim().to_string())
            .filter(|value| !value.is_empty()),
    };
    match federation::relate(&board_root(), &store, &session, relation) {
        Ok(result) => output_success(result),
        Err(error) => handle_manna_error(error),
    }
}

fn cmd_unrelate(local_id: String, kind: String, to: String) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let _ = load_board_workflow(&store);
    let session = require_session_identity();
    let kind = parse_relation_kind(&kind);
    let to = parse_manna_uri(&to);
    match federation::unrelate(&board_root(), &store, &session, &local_id, kind, &to) {
        Ok(result) => output_success(result),
        Err(error) => handle_manna_error(error),
    }
}

fn cmd_relations(local_id: Option<String>, resolve: bool, check: bool, json: bool) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let (issues, _) = load_board_workflow(&store);
    let resolve = resolve || check;
    let result = federation::relations(&board_root(), &issues, local_id.as_deref(), resolve)
        .unwrap_or_else(|error| output_error(&error, EXIT_USER_ERROR));
    let exit_code = if check && result.check_failed() {
        EXIT_USER_ERROR
    } else {
        EXIT_SUCCESS
    };
    output_with_exit(result, json, exit_code);
}

fn fail_with_format(error: &str, json: bool, exit_code: i32) -> ! {
    if json {
        output_error_json(error, exit_code);
    }
    output_error(error, exit_code);
}

fn cmd_create(request: CreateRequest) -> ! {
    let CreateRequest {
        title,
        description,
        issue_type,
        track,
        source,
        prompt,
        dispatch,
        json,
    } = request;
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        fail_with_format(
            "Storage not initialized. Run 'manna-core init' first.",
            json,
            EXIT_USER_ERROR,
        );
    }

    // Validate title
    if title.is_empty() || title.len() > 500 {
        fail_with_format(
            &format!("Title must be 1-500 characters, got {}", title.len()),
            json,
            EXIT_USER_ERROR,
        );
    }

    // Parse type before touching the store
    let parsed_type = match issue_type.as_deref().map(parse_issue_type).transpose() {
        Ok(t) => t.unwrap_or_default(),
        Err(e) => fail_with_format(&e, json, EXIT_USER_ERROR),
    };

    if parsed_type == IssueType::Track && track.is_some() {
        fail_with_format(
            "Track issues cannot have a track edge (tracks don't nest)",
            json,
            EXIT_USER_ERROR,
        );
    }

    if parsed_type == IssueType::Dream && dispatch.has_any() {
        fail_with_format(
            "Dreams are parked sparks and cannot carry dispatch staffing; convert to --type item first",
            json,
            EXIT_USER_ERROR,
        );
    }

    let parsed_dispatch = match dispatch.build() {
        Ok(spec) => spec,
        Err(error) => fail_with_format(&error, json, EXIT_USER_ERROR),
    };

    let (existing_issues, workflow) = load_board_workflow(&store);
    if workflow.is_some() && parsed_type == IssueType::Dream && prompt.is_some() {
        fail_with_format(
            "Strict workflow boards pair handoffs with items and tracks, never dreams",
            json,
            EXIT_USER_ERROR,
        );
    }

    if let Some(track_id) = &track {
        if let Err(e) = validate_track_target(&existing_issues, track_id) {
            fail_with_format(&e, json, EXIT_USER_ERROR);
        }
    }

    let existing_ids: HashSet<String> = existing_issues.into_iter().map(|issue| issue.id).collect();

    // Generate unique ID
    let id = generate_unique_id(&existing_ids);

    // Create issue
    let mut issue = match Issue::new(id, title) {
        Ok(i) => i,
        Err(e) => fail_with_format(&e, json, EXIT_USER_ERROR),
    };

    // Set optional fields if provided
    issue.description = description;
    issue.issue_type = parsed_type;
    issue.track = track;
    issue.source = source;
    issue.dispatch = parsed_dispatch;
    // Items and tracks pair at creation: an item's work order, or a track's
    // dispatch order that lets one agent work the whole track. Dreams never.
    if let Some(config) = workflow.as_ref().filter(|_| pairable(parsed_type)) {
        if let Err(error) =
            canonical_handoff_path(&board_root(), config, &issue, prompt.as_deref())
        {
            fail_with_format(&error, json, EXIT_USER_ERROR);
        }
        issue = match create_paired_issue(&board_root(), &store, config, &issue, prompt.as_deref())
        {
            Ok(issue) => issue,
            Err(error) => fail_with_format(&error, json, EXIT_SYSTEM_ERROR),
        };
    } else {
        // Legacy boards retain the permissive pointer behavior until they are
        // explicitly migrated to `.manna/workflow.yaml`.
        issue.prompt = prompt
            .as_deref()
            .map(str::trim)
            .filter(|p| !p.is_empty())
            .map(String::from);
        if let Err(error) = store.append_issue(&issue) {
            let code = error_to_exit_code(&error);
            fail_with_format(&error.to_string(), json, code);
        }
    }

    steward::spawn_item_intake(&board_root(), &issue);
    output_with_exit(CreateData::new(issue), json, EXIT_SUCCESS);
}

/// The refusal `claim` prints for a track that has no dispatch work order.
fn track_unpaired_claim_refusal(id: &str) -> String {
    format!(
        "{} is a track without a dispatch work order: an organizational container, not an assignment. Give it one with `agent-do manna handoff attach {}` to dispatch the whole track, or claim its items individually",
        id, id
    )
}

/// The refusal `claim` prints when an active Coord `overseer` Lead tries to claim a worker item.
fn overseer_claim_refusal(id: &str, session_id: &str) -> String {
    format!(
        "session {} holds Coord role 'overseer' (read-only Lead) on this board. Overseer Leads supervise and never claim worker items themselves; dispatch an isolated cross-lab worker with `agent-do manna dispatch {}` (or switch role with `agent-do coord role set builder` only if the operator explicitly asked this session to build directly)",
        session_id, id
    )
}

fn coord_agents_file(root: &Path) -> Option<PathBuf> {
    if let Some(home) = std::env::var_os("AGENT_DO_COORD_HOME") {
        let candidate = PathBuf::from(home).join("agents.json");
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    let git = root.join(".git");
    if git.is_dir() {
        for rel in ["agent-do/coord-canonical/agents.json", "agent-do/coord/agents.json"] {
            let candidate = git.join(rel);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    } else if git.is_file() {
        if let Ok(out) = std::process::Command::new("git")
            .args(["rev-parse", "--git-common-dir"])
            .current_dir(root)
            .output()
        {
            if out.status.success() {
                let common = root.join(String::from_utf8_lossy(&out.stdout).trim());
                for rel in ["agent-do/coord-canonical/agents.json", "agent-do/coord/agents.json"] {
                    let candidate = common.join(rel);
                    if candidate.is_file() {
                        return Some(candidate);
                    }
                }
            }
        }
    }
    None
}

fn caller_holds_coord_overseer_role(root: &Path, session: &SessionIdentity) -> bool {
    let Some(path) = coord_agents_file(root) else {
        return false;
    };
    let Ok(bytes) = std::fs::read(&path) else {
        return false;
    };
    let Ok(parsed) = serde_json::from_slice::<serde_json::Value>(&bytes) else {
        return false;
    };
    let Some(map) = parsed
        .get("agents")
        .unwrap_or(&parsed)
        .as_object()
    else {
        return false;
    };
    map.values().any(|record| {
        record.get("role").and_then(|v| v.as_str()) == Some("overseer")
            && record.get("dead").and_then(|v| v.as_bool()) != Some(true)
            && record.get("stopped").and_then(|v| v.as_bool()) != Some(true)
            && record
                .get("manna")
                .and_then(|m| m.get("session"))
                .and_then(|s| s.as_str())
                == Some(session.id())
    })
}

fn cmd_claim(id: String) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let (issues, workflow) = load_board_workflow(&store);

    // Find the issue before demanding an identity: the wrong checkout is the
    // common failure, and its answer names the right board.
    let issue = find_issue(&issues, &id);

    let operator_name = resolve_operator_name(Some(&board_root()));

    // Dreams are visible but inert: refuse before the store is ever touched,
    // and exit 2 so an orchestrator reads "escalate", not "retry differently".
    if issue.issue_type == IssueType::Dream {
        output_error(
            &dream_claim_refusal_for(&issue.id, &operator_name),
            EXIT_NEEDS_AUTHORIZATION,
        );
    }
    // A track is claimable only once it carries a dispatch work order; a
    // container track is organization, not an assignment. Same exit 2, same
    // "escalate" reading, and the remedy is named.
    if workflow.is_some() && issue.issue_type == IssueType::Track && !is_paired(&issue) {
        output_error(
            &track_unpaired_claim_refusal(&issue.id),
            EXIT_NEEDS_AUTHORIZATION,
        );
    }

    let session = require_session_identity();

    if issue.issue_type == IssueType::Item
        && issue.dispatch.as_ref().and_then(|d| d.actor)
            != Some(manna_core::staffing::DispatchActor::Operator)
        && caller_holds_coord_overseer_role(&board_root(), &session)
    {
        output_error(
            &format!(
                "Refusing claim: {}.",
                overseer_claim_refusal(&issue.id, session.id())
            ),
            EXIT_NEEDS_AUTHORIZATION,
        );
    }

    let claimed = match store.claim_issue_checked(&id, &session, |current, current_board| {
        if current.issue_type == IssueType::Dream {
            return Err(dream_claim_refusal_for(&current.id, &operator_name));
        }
        let current_workflow = load_workflow_for_board(&board_root(), current_board)?;
        if let Some(config) = current_workflow.as_ref() {
            if current.issue_type == IssueType::Track && !is_paired(current) {
                return Err(track_unpaired_claim_refusal(&current.id));
            }
            // The exact gate: this row's own work order (an item's, or a
            // dispatchable track's) must resolve inside the canonical root.
            // Shadow-workflow detection is a text heuristic and reports
            // below as a warning, never a refusal.
            validate_handoff(&board_root(), config, current)?;
        }
        Ok(())
    }) {
        Ok(issue) => issue,
        Err(MannaError::MutationRejected(error)) => output_error(
            &format!(
                "Refusing claim: {}. Repair the Manna and handoff link, then retry.",
                error
            ),
            EXIT_NEEDS_AUTHORIZATION,
        ),
        Err(error) => handle_manna_error(error),
    };

    managed_cli::note_claim(&claimed.id, &session);

    let warnings = workflow
        .as_ref()
        .filter(|_| pairable(claimed.issue_type))
        .map(|config| check_workflow_sprawl_for_issue(&board_root(), &issues, config, &claimed.id))
        .unwrap_or_default();

    let coord_binding = manna_core::plan::bind_claim(&board_root(), &claimed, Path::new("agent-do"))
        .unwrap_or_else(|error| {
            output_error(
                &format!("Claim {} retained, but Coord footprint binding failed: {error}. Repair binding before editing.", claimed.id),
                EXIT_SYSTEM_ERROR,
            )
        });

    output_success(ClaimData {
        coord_binding,
        issue: IssueData::new(claimed),
        warnings,
    });
}

fn cmd_done(id: String, assessment: Option<String>) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let (issues, workflow) = load_board_workflow(&store);
    let issue = find_issue(&issues, &id);
    let session = require_session_identity();

    // A track closes only over finished items. Refuse before any store
    // write, exit 2, and name what is open; the store re-checks under the
    // lock on every close path as the backstop against a race.
    if let Some(reason) = track_close_refusal(&issue, &issues) {
        output_error(&reason, EXIT_NEEDS_AUTHORIZATION);
    }

    // A managed item closes only on recorded acceptance by an authorized
    // coordinator (or the operator, or the claim-holder once acceptance is
    // complete). Trailer evidence is a receipt, never acceptance, so the
    // evidence path below never runs for a managed item. Unmanaged items
    // keep every documented path.
    let evidence = if issue.issue_type == IssueType::Dream {
        Vec::new()
    } else {
        landed_evidence_for(&id)
    };
    let managed_close = managed_cli::close_managed(&store, &issue, &session, assessment.as_deref());
    let mut managed_warnings = Vec::new();
    let mut managed_incomplete = None;
    let (authority, result) = if let Some(managed) = managed_close {
        match managed {
            Ok((completed, close)) => {
                managed_warnings = close.warnings;
                managed_incomplete = close.incomplete;
                (close.authority, Ok(completed))
            }
            Err(MannaError::MutationRejected(error)) => {
                output_error(&error, EXIT_NEEDS_AUTHORIZATION)
            }
            Err(error) => handle_manna_error(error),
        }
    } else if !evidence.is_empty() {
        ("evidence", store.complete_issue_on_evidence(&id, &evidence))
    } else if session.is_operator() {
        ("operator", store.complete_issue_as_operator(&id, &session))
    } else {
        (
            "owner",
            store.complete_issue_checked(&id, &session, |_, _| Ok(())),
        )
    };
    let completed = match result {
        Ok(issue) => issue,
        Err(error) => handle_manna_error(error),
    };
    if let Some(incomplete) = managed_incomplete {
        // The row is done; the command is not. A caller that reads exit 0
        // as "closed cleanly" must not, and the output says what did land.
        output_failure(
            IncompleteCloseData {
                success: false,
                error: incomplete.error,
                closed: IssueData::new(completed.issue),
                released: completed.released,
                authority,
                transaction: incomplete.transaction,
                next_action: format!("agent-do manna managed recover {}", id),
            },
            EXIT_SYSTEM_ERROR,
        );
    }

    let mut warnings = managed_warnings;
    if let Some(config) = workflow
        .as_ref()
        .filter(|_| pairable(completed.issue.issue_type) && is_paired(&completed.issue))
    {
        if let Err(error) = validate_handoff(&board_root(), config, &completed.issue) {
            warnings.push(format!("handoff pairing: {}", error));
        }
        warnings.extend(check_workflow_sprawl_for_issue(
            &board_root(),
            &issues,
            config,
            &completed.issue.id,
        ));
    }

    warnings.extend(manna_core::plan::unbind_completed_claim(
        &board_root(),
        &completed.issue.id,
        Path::new("agent-do"),
    ));
    unbind_session_claim(&store, &completed.issue.id, &session);

    warnings.extend(managed_cli::record_unmanaged_done_if_routed(
        &completed.issue,
        &session,
        authority,
    ));

    output_success(DoneData {
        completed: IssueData::new(completed.issue),
        released: completed.released,
        authority,
        evidence,
        warnings,
    });
}

/// Commits that carry `Manna: <id>` and touched a path outside the board's
/// own files. A filing chore commits `.manna/` and `.handoff/` with a trailer
/// and proves nothing about the work; a commit that changed anything else is
/// the receipt the close needs.
fn landed_evidence_for(id: &str) -> Vec<String> {
    let Ok(landed) = collect_landed_trailers() else {
        return Vec::new();
    };
    let Some(shas) = landed.get(id) else {
        return Vec::new();
    };
    shas.iter()
        .filter(|sha| commit_touches_source(sha))
        .cloned()
        .collect()
}

fn commit_touches_source(sha: &str) -> bool {
    let Ok(out) = std::process::Command::new("git")
        .current_dir(board_root())
        .args([
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            "--root",
            sha,
        ])
        .stderr(std::process::Stdio::null())
        .output()
    else {
        return false;
    };
    if !out.status.success() {
        return false;
    }
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .any(|path| !board_owned_path(path))
}

/// Paths the board itself writes: the store and the canonical work orders.
fn board_owned_path(path: &str) -> bool {
    let mut components = Path::new(path).components();
    let Some(std::path::Component::Normal(first)) = components.next() else {
        return false;
    };
    matches!(first.to_str(), Some(".manna") | Some(HANDOFF_DIR))
}

fn cmd_order(id: String, position: usize) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let _session = require_session_identity();
    let (_, workflow) = load_board_workflow(&store);
    let config = workflow.as_ref().unwrap_or_else(|| {
        output_error(
            "Legacy boards do not have ordered handoff presentation",
            EXIT_USER_ERROR,
        )
    });
    let result = match set_handoff_priority(&board_root(), &store, config, &id, position) {
        Ok(result) => result,
        Err(error) => output_error(&error, EXIT_USER_ERROR),
    };
    output_success(HandoffSyncData::from(result));
}

fn cmd_sync() -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let _session = require_session_identity();
    let (_, workflow) = load_board_workflow(&store);
    let config = workflow.as_ref().unwrap_or_else(|| {
        output_error(
            "Legacy boards do not have ordered handoff presentation",
            EXIT_USER_ERROR,
        )
    });
    let result = match sync_handoff_presentation(&board_root(), &store, config) {
        Ok(result) => result,
        Err(error) => output_error(&error, EXIT_USER_ERROR),
    };
    // Sync is the command that makes the tracked catalog current: every row
    // whose text changed is taken in, then the whole-board Steward runs. It
    // waits, so the catalog is on disk and committable when sync returns. A
    // catalog pass that cannot run is reported in the receipt and never fails
    // the presentation sync that already landed.
    let mut data = HandoffSyncData::from(result);
    let visibility = ensure_steward_catalog_visible(&board_root());
    let mut receipt = match store.load_issues() {
        Ok(issues) => steward::run_board_intake(&board_root(), &issues),
        Err(error) => serde_json::json!({"ran": false, "error": error.to_string()}),
    };
    if let Some(fields) = receipt.as_object_mut() {
        match visibility {
            Ok(updated) => {
                fields.insert("gitignore_updated".to_string(), updated.into());
            }
            Err(error) => {
                fields.insert("gitignore_error".to_string(), error.into());
            }
        }
    }
    data.steward = Some(receipt);
    output_success(data);
}

fn cmd_abandon(id: String) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let _ = load_board_workflow(&store);
    let session = require_session_identity();
    // A managed item's abandon ends its attempt in the same locked write
    // that releases the claim; unmanaged items keep the ordinary path.
    let issue = match managed_cli::abandon_managed(&store, &id, &session)
        .unwrap_or_else(|| store.release_issue(&id, &session))
    {
        Ok(issue) => issue,
        Err(error) => handle_manna_error(error),
    };

    unbind_session_claim(&store, &issue.id, &session);

    output_success(IssueData::new(issue));
}

fn unbind_session_claim(store: &MannaStore, issue_id: &str, session: &SessionIdentity) {
    let has_other_in_progress = store
        .load_issues()
        .map(|rows| {
            rows.iter().any(|row| {
                row.id != issue_id
                    && row.status == IssueStatus::InProgress
                    && row.claimed_by.as_deref() == Some(session.id())
            })
        })
        .unwrap_or(true);
    manna_core::plan::unbind_claim(
        &board_root(),
        issue_id,
        session.id(),
        has_other_in_progress,
        Path::new("agent-do"),
    );
}

fn cmd_handoff_seal(id: String, json: bool) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let session = require_session_identity();
    let (issues, workflow) = load_board_workflow(&store);
    let config = workflow.as_ref().unwrap_or_else(|| {
        output_error(
            "Legacy boards do not have canonical handoffs to seal",
            EXIT_USER_ERROR,
        )
    });
    let issue = find_issue(&issues, &id);
    if !pairable(issue.issue_type) {
        output_error(
            "Only items and dispatchable tracks own canonical handoffs",
            EXIT_USER_ERROR,
        );
    }
    if issue.issue_type == IssueType::Track && !is_paired(&issue) {
        output_error(
            &format!(
                "{} has no handoff to seal; give the track one with `agent-do manna handoff attach {}`",
                issue.id, issue.id
            ),
            EXIT_USER_ERROR,
        );
    }
    if let Err(error) = issue.require_owner(&session) {
        output_error(&error, EXIT_USER_ERROR);
    }
    let result = if std::env::var_os("AGENT_DO_STEWARD_INTERNAL_SEAL").is_some_and(|v| v == "1") {
        #[derive(serde::Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Revision {
            expected_digest: String,
            expected_head: String,
            body: String,
            entry: steward::CatalogItem,
        }
        let revision: Revision =
            serde_json::from_reader(std::io::stdin()).unwrap_or_else(|error| {
                output_error(
                    &format!("Invalid Steward revision: {error}"),
                    EXIT_USER_ERROR,
                )
            });
        manna_core::workflow::seal_steward_revision(
            &board_root(),
            &store,
            config,
            &issue,
            &revision.expected_digest,
            &revision.expected_head,
            &revision.body,
            Some(revision.entry),
        )
    } else {
        seal_handoff(&board_root(), &store, config, &issue)
    };
    let sealed = match result {
        Ok(issue) => issue,
        Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
    };
    // A new seal is new work-order text: the row's catalog entry is stale.
    steward::spawn_item_intake(&board_root(), &sealed);
    if json {
        output_success_json(IssueData::new(sealed));
    }
    output_success(IssueData::new(sealed));
}

/// `handoff attach <track-id>`: give an existing track its dispatch work
/// order, idempotently. A track already carrying a valid pair reports
/// `changed: false`; a document already at the canonical path is adopted
/// (body kept, frontmatter normalized, binding computed) rather than
/// overwritten; otherwise the generated order is created. Claims, status,
/// dependencies and children are never touched: the attach transaction
/// carries the lifecycle unchanged, and only the owner may run it on a
/// claimed track.
fn cmd_handoff_attach(id: String) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let (issues, workflow) = load_board_workflow(&store);
    let config = workflow.as_ref().unwrap_or_else(|| {
        output_error(
            "Legacy boards do not pair handoffs; admit the board with `agent-do manna migrate` first",
            EXIT_USER_ERROR,
        )
    });
    let issue = find_issue(&issues, &id);
    match issue.issue_type {
        IssueType::Dream => output_error(
            &format!(
                "{} is a dream and never carries a work order; convert it first with `agent-do manna update {} --type track` (or --type item)",
                issue.id, issue.id
            ),
            EXIT_NEEDS_AUTHORIZATION,
        ),
        IssueType::Item if is_paired(&issue) => output_error(
            &format!(
                "{} is an item and was paired at creation ({}); edit that file and run `agent-do manna handoff seal {}`",
                issue.id,
                issue.prompt.as_deref().unwrap_or(""),
                issue.id
            ),
            EXIT_USER_ERROR,
        ),
        IssueType::Item => output_error(
            &format!(
                "{} is a strict item missing its pair; that is board drift, not a track: run `agent-do manna reconcile`",
                issue.id
            ),
            EXIT_USER_ERROR,
        ),
        IssueType::Track => {}
    }
    let session = require_session_identity();
    if let Err(error) = issue.require_owner(&session) {
        output_error(&error, EXIT_USER_ERROR);
    }
    if is_paired(&issue) {
        match validate_handoff(&board_root(), config, &issue) {
            Ok(_) => output_success(HandoffAttachData {
                changed: false,
                adopted: false,
                age: (&issue).into(),
                issue,
            }),
            Err(error) => output_error(
                &format!(
                    "{} already carries {} but it does not validate: {}. Edit it and run `agent-do manna handoff seal {}`",
                    issue.id,
                    issue.prompt.as_deref().unwrap_or(""),
                    error,
                    issue.id
                ),
                EXIT_USER_ERROR,
            ),
        }
    }
    let relative = match canonical_handoff_path(&board_root(), config, &issue, None) {
        Ok(path) => path,
        Err(error) => output_error(&error, EXIT_USER_ERROR),
    };
    let adopted = board_root().join(&relative).is_file();
    let attached = if adopted {
        adopt_handoff(&board_root(), &store, config, &issue)
    } else {
        attach_handoff(&board_root(), &store, config, &issue, &issue, None)
    };
    match attached {
        Ok(attached) => {
            steward::spawn_item_intake(&board_root(), &attached);
            output_success(HandoffAttachData {
                changed: true,
                adopted,
                age: (&attached).into(),
                issue: attached,
            })
        }
        Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
    }
}

fn cmd_block(id: String, blocker_id: String) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let _ = load_board_workflow(&store);
    let session = require_session_identity();
    let issue = match store.add_blocker(&id, &blocker_id, &session) {
        Ok(issue) => issue,
        Err(error) => handle_manna_error(error),
    };

    output_success(IssueData::new(issue));
}

fn cmd_unblock(id: String, blocker_id: String) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let _ = load_board_workflow(&store);
    let session = require_session_identity();
    let issue = match store.remove_blocker(&id, &blocker_id, &session) {
        Ok(issue) => issue,
        Err(error) => handle_manna_error(error),
    };

    output_success(IssueData::new(issue));
}

fn cmd_list(
    status_filter: Option<String>,
    type_filter: Option<String>,
    track_filter: Option<String>,
    json: bool,
) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    // Load issues
    let issues = match store.load_issues() {
        Ok(i) => i,
        Err(err) => handle_manna_error(err),
    };

    // Parse filters if provided
    let filter: Option<IssueStatus> = match status_filter {
        Some(s) => match parse_status(&s) {
            Ok(status) => Some(status),
            Err(e) => output_error(&e, EXIT_USER_ERROR),
        },
        None => None,
    };
    let type_filter: Option<IssueType> = match type_filter {
        Some(s) => match parse_issue_type(&s) {
            Ok(t) => Some(t),
            Err(e) => output_error(&e, EXIT_USER_ERROR),
        },
        None => None,
    };

    // Filter and map to summaries
    let staffing = load_staffing_policy();
    let markers = DEFAULT_DECISION_MARKERS
        .iter()
        .map(|marker| marker.to_string())
        .collect::<Vec<_>>();
    let staffing_cache = load_classification_cache(&board_root());
    let summaries: Vec<IssueSummary> = issues
        .iter()
        .filter(|i| filter.as_ref().is_none_or(|f| &i.status == f))
        .filter(|i| type_filter.is_none_or(|f| i.issue_type == f))
        .filter(|i| {
            track_filter
                .as_ref()
                .is_none_or(|f| i.track.as_ref() == Some(f))
        })
        .map(|i| {
            let dispatch_resolved =
                staffing.resolve_on_board_cached(i, &issues, &markers, Some(&staffing_cache));
            let i = i.clone();
            IssueSummary {
                gate: (i.issue_type == IssueType::Dream).then(|| DREAM_INERT_MARKER.to_string()),
                updated: dated(i.updated_at),
                id: i.id,
                title: i.title,
                status: i.status,
                claimed_by: i.claimed_by,
                issue_type: i.issue_type,
                track: i.track,
                dispatch: i.dispatch,
                dispatch_resolved,
            }
        })
        .collect();

    if json {
        output_success_json(IssueListData { issues: summaries });
    }
    output_success(IssueListData { issues: summaries });
}

fn plan_state_options() -> StateOptions {
    StateOptions {
        live_drift: false,
        ..StateOptions::default()
    }
}

fn cmd_plan(
    linked: Vec<std::path::PathBuf>,
    circuit: Option<String>,
    track: Option<String>,
    all: bool,
    json: bool,
) -> ! {
    let root = board_root();
    // Plan is an intake boundary like sync. State remains a read-only
    // snapshot; planning refreshes drifted targets before packing workers.
    let store = MannaStore::new(&root);
    let issues = store.load_issues().unwrap_or_else(|error| handle_manna_error(error));
    steward::run_board_intake(&root, &issues);
    let state =
        match manna_core::state::derive_linked_state(&root, &plan_state_options(), &linked) {
            Ok(state) => state,
            Err(error) if json => output_error_json(&error, EXIT_SYSTEM_ERROR),
            Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
        };
    let report = manna_core::plan::report(&state, circuit.as_deref(), track.as_deref());
    if json {
        output_success_json(report);
    }
    print!("{}", manna_core::plan::render_report(&report, all));
    std::process::exit(EXIT_SUCCESS);
}

fn cmd_state(
    json: bool,
    decision_markers: Vec<String>,
    cached_drift: bool,
    reports_only: bool,
    linked: Vec<std::path::PathBuf>,
) -> ! {
    let root = board_root()
        .canonicalize()
        .unwrap_or_else(|error| handle_manna_error(error.into()));
    if reports_only {
        let issues = MannaStore::new(&root)
            .load_issues()
            .unwrap_or_else(|error| handle_manna_error(error));
        let snapshot = manna_core::reports::ReportSnapshot::load(&root);
            let data = serde_json::json!({"reports": manna_core::reports::overview(&snapshot, &issues),
                "teams": manna_core::teams::overview(&root, &issues)});
        if json {
            output_success_json(data);
        }
        output_success(data);
    }
    let mut options = StateOptions::default();
    for marker in decision_markers {
        let marker = marker.trim().to_string();
        if !(marker.starts_with('[') && marker.ends_with(']') && marker.len() > 2) {
            let error =
                format!("A decision marker is a bracketed tag like [OWNER], not {marker:?}");
            if json {
                output_error_json(&error, EXIT_USER_ERROR);
            }
            output_error(&error, EXIT_USER_ERROR);
        }
        if !options
            .decision_markers
            .iter()
            .any(|existing| existing.eq_ignore_ascii_case(&marker))
        {
            options.decision_markers.push(marker);
        }
    }
    if options.decision_markers.is_empty() {
        options.decision_markers = DEFAULT_DECISION_MARKERS
            .iter()
            .map(|marker| marker.to_string())
            .collect();
    }
    if cached_drift {
        options.live_drift = false;
    }
    let state = match manna_core::state::derive_linked_state(&root, &options, &linked) {
        Ok(state) => state,
        Err(error) if json => output_error_json(&error, EXIT_SYSTEM_ERROR),
        Err(error) => output_error(&error, EXIT_SYSTEM_ERROR),
    };
    if json {
        output_success_json(state);
    }
    output_success(state);
}

fn cmd_show(id: String, report: bool, submission: Option<String>, json: bool) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    // Load issues
    let issues = match store.load_issues() {
        Ok(i) => i,
        Err(err) => handle_manna_error(err),
    };

    // Find issue
    let issue = find_issue(&issues, &id);

    // A track answers with its children: what is done, what is claimable
    // now and in which order, what is held or waiting and why. The dispatch
    // protocol reads this before every claim; nothing else is a ledger.
    let children = (issue.issue_type == IssueType::Track).then(|| {
        track_children(
            &issues,
            &issue,
            &handoff_order_ids(&board_root()),
            &DEFAULT_DECISION_MARKERS
                .iter()
                .map(|marker| marker.to_string())
                .collect::<Vec<_>>(),
        )
    });
    let staffing_cache = load_classification_cache(&board_root());
    let staffing_policy = load_staffing_policy();
    let dispatch_resolved = staffing_policy.resolve_on_board_cached(
        &issue,
        &issues,
        &DEFAULT_DECISION_MARKERS
            .iter()
            .map(|marker| marker.to_string())
            .collect::<Vec<_>>(),
        Some(&staffing_cache),
    );
    let snapshot = manna_core::reports::ReportSnapshot::load(&board_root());
    let reports = manna_core::reports::summary(&snapshot, &issue);
    let report_detail = if report {
        let detail = match &snapshot {
            Ok(snapshot) => snapshot.detail(&issue, submission.as_deref()),
            Err(error) => Err(error.clone()),
        };
        Some(detail.unwrap_or_else(|error| {
            if json {
                output_error_json(&error, EXIT_USER_ERROR)
            }
            output_error(&error, EXIT_USER_ERROR)
        }))
    } else {
        None
    };
    let data = ShowData {
        age: (&issue).into(),
        issue,
        dispatch_resolved,
        children,
        reports,
        report_detail,
    };
    if json {
        output_success_json(data);
    }
    output_success(data);
}

fn cmd_update(request: UpdateRequest) -> ! {
    let UpdateRequest {
        id,
        title,
        description,
        status,
        issue_type,
        track,
        source,
        prompt,
        dispatch,
        json,
    } = request;
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        fail_with_format(
            "Storage not initialized. Run 'manna-core init' first.",
            json,
            EXIT_USER_ERROR,
        );
    }
    if title.is_none()
        && description.is_none()
        && status.is_none()
        && issue_type.is_none()
        && track.is_none()
        && source.is_none()
        && prompt.is_none()
        && !dispatch.has_any()
    {
        fail_with_format(
            "Nothing to update: pass --title, --description, --status, --type, --track, --source, --prompt, or dispatch flags",
            json,
            EXIT_USER_ERROR,
        );
    }
    if status.is_some() {
        fail_with_format(
            "update --status is disabled because it bypasses lifecycle ownership. Use claim, done, abandon, block, or unblock.",
            json,
            EXIT_USER_ERROR,
        );
    }
    let session = require_session_identity();
    let (issues, workflow) = load_board_workflow(&store);
    let before = match issues.iter().find(|i| i.id == id).cloned() {
        Some(issue) => issue,
        None => fail_with_format(&issue_not_found_message(&id), json, EXIT_USER_ERROR),
    };
    if let Err(error) = before.require_owner(&session) {
        fail_with_format(&error, json, EXIT_USER_ERROR);
    }
    let type_before = before.issue_type;
    let prompt_before = before.prompt.clone();
    let prompt_request = prompt.clone();
    let mut issue = before.clone();
    if let Some(new_title) = title {
        if new_title.is_empty() || new_title.len() > 500 {
            fail_with_format("Title must be 1-500 characters", json, EXIT_USER_ERROR);
        }
        issue.title = new_title;
    }
    if let Some(new_description) = description {
        issue.description = if new_description.is_empty() {
            None
        } else {
            Some(new_description)
        };
    }
    if let Some(new_type) = issue_type {
        issue.issue_type = match parse_issue_type(&new_type) {
            Ok(t) => t,
            Err(e) => fail_with_format(&e, json, EXIT_USER_ERROR),
        };
    }
    if let Some(new_track) = track {
        if new_track.is_empty() {
            issue.track = None;
        } else {
            if let Err(e) = validate_track_target(&issues, &new_track) {
                fail_with_format(&e, json, EXIT_USER_ERROR);
            }
            issue.track = Some(new_track);
        }
    }
    if let Some(new_source) = source {
        issue.source = if new_source.is_empty() {
            None
        } else {
            Some(new_source)
        };
    }
    if let Some(new_prompt) = prompt {
        let trimmed = new_prompt.trim();
        if workflow.is_some()
            && trimmed.is_empty()
            && pairable(issue.issue_type)
            && (issue.issue_type == IssueType::Item || is_paired(&before))
        {
            fail_with_format(
                "Strict workflow rows cannot clear their handoff pointer",
                json,
                EXIT_USER_ERROR,
            );
        }
        issue.prompt = if trimmed.is_empty() {
            None
        } else {
            Some(trimmed.to_string())
        };
    }
    if issue.issue_type == IssueType::Dream && dispatch.sets_values() {
        fail_with_format(
            "Dreams are parked sparks and cannot carry dispatch staffing; convert to --type item first",
            json,
            EXIT_USER_ERROR,
        );
    }
    if dispatch.has_any() {
        issue.dispatch = match dispatch.apply(before.dispatch.as_ref()) {
            Ok(updated_dispatch) => updated_dispatch,
            Err(error) => fail_with_format(&error, json, EXIT_USER_ERROR),
        };
    }
    if issue.issue_type == IssueType::Track && issue.track.is_some() {
        fail_with_format(
            "Track issues cannot have a track edge (tracks don't nest)",
            json,
            EXIT_USER_ERROR,
        );
    }
    if issue.issue_type != type_before && before.claimed_by.is_some() {
        fail_with_format(
            "Cannot convert a claimed issue. Finish or abandon the claim first.",
            json,
            EXIT_USER_ERROR,
        );
    }
    issue.updated_at = Utc::now();
    let authorization = conversion_authorization(&issue.id, type_before, issue.issue_type);

    let updated = if let Some(config) = workflow.as_ref() {
        let prompt_requested = prompt_request
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty());
        // Pairing follows the row, not only its type: every strict item is
        // paired, a track is paired once it has a dispatch work order, and a
        // dream never is. The arms are (paired before, pairable after).
        match (is_paired(&before), pairable(issue.issue_type)) {
            (true, true) => {
                if let Some(requested) = prompt_requested {
                    if prompt_before.as_deref() != Some(requested) {
                        fail_with_format(
                            "Strict workflow handoff pointers are stable; edit and seal the linked file instead of repointing the item",
                            json,
                            EXIT_USER_ERROR,
                        );
                    }
                }
                issue.prompt = prompt_before.clone();
                let rebound = if type_before == issue.issue_type {
                    rebind_handoff_metadata(&board_root(), &store, config, &before, &issue)
                } else {
                    // Item <-> track: the body's protocol differs by kind, so
                    // the document is regenerated under the same pointer.
                    regenerate_handoff(&board_root(), &store, config, &before, &issue)
                };
                match rebound {
                    Ok(issue) => issue,
                    Err(error) => fail_with_format(&error, json, EXIT_SYSTEM_ERROR),
                }
            }
            (false, true) => {
                issue.prompt = None;
                issue.handoff_digest = None;
                if type_before == IssueType::Track && issue.issue_type == IssueType::Track {
                    // A container track's metadata changes without acquiring
                    // a work order; `handoff attach` is the explicit act.
                    if prompt_requested.is_some() {
                        fail_with_format(
                            &format!(
                                "A track takes its dispatch work order through `agent-do manna handoff attach {}`, not through update --prompt",
                                issue.id
                            ),
                            json,
                            EXIT_USER_ERROR,
                        );
                    }
                    replace_metadata_atomically(&store, &before, &issue, &session)
                } else {
                    match attach_handoff(
                        &board_root(),
                        &store,
                        config,
                        &before,
                        &issue,
                        prompt_request.as_deref(),
                    ) {
                        Ok(issue) => issue,
                        Err(error) => fail_with_format(&error, json, EXIT_SYSTEM_ERROR),
                    }
                }
            }
            (true, false) => {
                if prompt_requested.is_some() {
                    fail_with_format(
                        "Dreams cannot retain a strict handoff pointer",
                        json,
                        EXIT_USER_ERROR,
                    );
                }
                match detach_handoff(&board_root(), &store, config, &before, &issue) {
                    Ok(issue) => issue,
                    Err(error) => fail_with_format(&error, json, EXIT_SYSTEM_ERROR),
                }
            }
            (false, false) => {
                if prompt_requested.is_some() {
                    fail_with_format(
                        "Strict workflow boards pair handoffs with items and tracks, never dreams",
                        json,
                        EXIT_USER_ERROR,
                    );
                }
                issue.prompt = None;
                issue.handoff_digest = None;
                replace_metadata_atomically(&store, &before, &issue, &session)
            }
        }
    } else {
        if let Some(new_prompt) = prompt_request {
            let trimmed = new_prompt.trim();
            issue.prompt = (!trimmed.is_empty()).then(|| trimmed.to_string());
        }
        replace_metadata_atomically(&store, &before, &issue, &session)
    };
    let dispatch_resolved = updated
        .dispatch
        .as_ref()
        .map(|spec| load_staffing_policy().resolve(spec));
    steward::spawn_item_intake(&board_root(), &updated);
    output_with_exit(
        UpdateData {
            issue: updated,
            dispatch_resolved,
            authorization,
        },
        json,
        EXIT_SUCCESS,
    );
}

fn replace_metadata_atomically(
    store: &MannaStore,
    before: &Issue,
    after: &Issue,
    session: &SessionIdentity,
) -> Issue {
    let expected = before.clone();
    let replacement = after.clone();
    match store.mutate_issue_metadata(&before.id, session, move |current, issues| {
        if current != &expected {
            return Err(format!(
                "{} changed concurrently; retry the update",
                current.id
            ));
        }
        if let Some(track_id) = replacement.track.as_deref() {
            validate_track_target(issues, track_id)?;
        }
        *current = replacement;
        Ok(())
    }) {
        Ok(issue) => issue,
        Err(error) => handle_manna_error(error),
    }
}

/// The line `update` prints when a type change crosses the dream boundary.
///
/// Conversion is the authorization act, so it is stated out loud in both
/// directions rather than left to be inferred from a changed field.
fn conversion_authorization(id: &str, before: IssueType, after: IssueType) -> Option<String> {
    match (before, after) {
        (IssueType::Dream, IssueType::Item) | (IssueType::Dream, IssueType::Track) => Some(format!(
            "AUTHORIZED: {} converted dream -> {}. It is now claimable work: agent-do manna claim {}",
            id, after, id
        )),
        (_, IssueType::Dream) if before != IssueType::Dream => Some(format!(
            "PARKED: {} converted {} -> dream. It is no longer claimable; convert it back with \
             agent-do manna update {} --type item before any agent works it.",
            id, before, id
        )),
        _ => None,
    }
}

fn cmd_delete(id: String) -> ! {
    let store = MannaStore::new(&board_root());
    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }
    let session = require_session_identity();
    let (issues, workflow) = load_board_workflow(&store);
    let issue = find_issue(&issues, &id);
    if let Err(error) = issue.require_owner(&session) {
        output_error(&error, EXIT_USER_ERROR);
    }
    if let Some(config) = workflow
        .as_ref()
        .filter(|_| pairable(issue.issue_type) && is_paired(&issue))
    {
        if let Err(error) = delete_paired_issue(&board_root(), &store, config, &issue) {
            output_error(&error, EXIT_SYSTEM_ERROR);
        }
    } else if let Err(error) = store.delete_issue_owned(&issue.id, &session) {
        handle_manna_error(error);
    }
    unbind_session_claim(&store, &issue.id, &session);

    output_success(IssueData::new(issue));
}

/// One context line for an issue, matching the v1 per-status format.
///
/// Dream rows carry the inert marker: they stay in every list an agent reads,
/// so the line itself has to say the idea is not workable yet. Every row also
/// carries when it last moved and how long ago that was — this blob is pasted
/// straight into an agent's context, which is precisely where a six-week-old
/// row gets read as current work.
fn context_line(issue: &Issue) -> String {
    let body = match issue.status {
        IssueStatus::InProgress => {
            let claimed = issue
                .claimed_by
                .as_ref()
                .map_or("".to_string(), |s| format!(", claimed by {}", s));
            format!("- {}: {} [in_progress{}]", issue.id, issue.title, claimed)
        }
        IssueStatus::Blocked => format!(
            "- {}: {} [blocked by: {}]",
            issue.id,
            issue.title,
            issue.blocked_by.join(", ")
        ),
        _ => format!("- {}: {} [{}]", issue.id, issue.title, issue.status),
    };

    let body = format!("{} updated {}", body, dated(issue.updated_at));

    if issue.issue_type == IssueType::Dream {
        format!("{} {}\n", body, DREAM_INERT_MARKER)
    } else {
        format!("{}\n", body)
    }
}

/// The conversion instruction, printed once wherever dreams are rendered: the
/// per-row marker stays short, so the command is spelled out per section
/// instead of per line.
fn dreams_section_note(operator: &str) -> String {
    format!(
        "Dreams are parked sparks, not work. `claim` refuses them; {operator} converts one \
with `agent-do manna update <id> --type item` before any agent builds it.\n"
    )
}

/// Build the context blob. Boards with track rows render a track tree
/// (per-track sections, then Untracked, then Dreams); boards with zero
/// tracks keep the v1 by-status render byte for byte.
fn build_context_for(issues: &[Issue], operator: &str) -> String {
    let mut context = String::new();
    context.push_str("# Manna Context\n\n");

    let tracks: Vec<&Issue> = issues
        .iter()
        .filter(|i| i.issue_type == IssueType::Track)
        .collect();

    if !tracks.is_empty() {
        // Track tree: sections for every track (any status; tracks are
        // structure, not work lines), done items excluded as always.
        let track_ids: HashSet<&str> = tracks.iter().map(|t| t.id.as_str()).collect();
        for track in &tracks {
            context.push_str(&format!("## {} ({})\n", track.title, track.id));
            for issue in issues.iter().filter(|i| {
                i.issue_type == IssueType::Item
                    && i.status != IssueStatus::Done
                    && i.track.as_deref() == Some(track.id.as_str())
            }) {
                context.push_str(&context_line(issue));
            }
            context.push('\n');
        }

        // Untracked: trackless items, plus items whose track edge dangles
        // (pointing at no known track) so no work line ever vanishes.
        let untracked: Vec<&Issue> = issues
            .iter()
            .filter(|i| {
                i.issue_type == IssueType::Item
                    && i.status != IssueStatus::Done
                    && i.track.as_deref().is_none_or(|t| !track_ids.contains(t))
            })
            .collect();
        if !untracked.is_empty() {
            context.push_str("## Untracked\n");
            for issue in &untracked {
                context.push_str(&context_line(issue));
            }
            context.push('\n');
        }

        let dreams: Vec<&Issue> = issues
            .iter()
            .filter(|i| i.issue_type == IssueType::Dream && i.status != IssueStatus::Done)
            .collect();
        if !dreams.is_empty() {
            context.push_str("## Dreams\n");
            context.push_str(&dreams_section_note(operator));
            for dream in &dreams {
                context.push_str(&context_line(dream));
            }
        }
        return context;
    }

    // Zero-track board: v1 by-status render, unchanged.
    let open: Vec<_> = issues
        .iter()
        .filter(|i| i.status == IssueStatus::Open)
        .collect();
    let in_progress: Vec<_> = issues
        .iter()
        .filter(|i| i.status == IssueStatus::InProgress)
        .collect();
    let blocked: Vec<_> = issues
        .iter()
        .filter(|i| i.status == IssueStatus::Blocked)
        .collect();

    // Open issues
    context.push_str(&format!("## Open Issues ({})\n", open.len()));
    for issue in &open {
        context.push_str(&context_line(issue));
    }
    context.push('\n');

    // In-progress issues
    context.push_str(&format!("## In Progress Issues ({})\n", in_progress.len()));
    for issue in &in_progress {
        context.push_str(&context_line(issue));
    }
    context.push('\n');

    // Blocked issues
    context.push_str(&format!("## Blocked Issues ({})\n", blocked.len()));
    for issue in &blocked {
        context.push_str(&context_line(issue));
    }

    // Trackless boards (the global dream inbox, above all) render dreams inside
    // the by-status sections, so the conversion instruction trails the render.
    let renders_dream = open
        .iter()
        .chain(in_progress.iter())
        .chain(blocked.iter())
        .any(|i| i.issue_type == IssueType::Dream);
    if renders_dream {
        context.push('\n');
        context.push_str(&dreams_section_note(operator));
    }

    context
}

#[cfg(test)]
fn build_context(issues: &[Issue]) -> String {
    build_context_for(issues, &resolve_operator_name(None))
}

fn cmd_context(max_tokens: usize, json: bool) -> ! {
    let root = board_root();
    let store = MannaStore::new(&root);

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    // Load issues
    let issues = match store.load_issues() {
        Ok(i) => i,
        Err(err) => handle_manna_error(err),
    };

    let operator = resolve_operator_name(Some(&root));
    let mut context = build_context_for(&issues, &operator);

    // Truncate if needed (rough estimate: 1 token ≈ 4 chars)
    let max_chars = max_tokens * 4;
    if context.len() > max_chars {
        context.truncate(max_chars - 20);
        context.push_str("\n\n[truncated]");
    }

    if json {
        output_success_json(ContextData { context });
    }
    output_success(ContextData { context });
}

// ============================================================================
// Dream / Lint / Reconcile
// ============================================================================

/// Resolve the board for `dream`: walk up from cwd to the first directory
/// containing `.manna/`; fall back to the global inbox under AGENT_DO_HOME.
///
/// Returns (board directory, is_global_inbox).
fn resolve_dream_board() -> (PathBuf, bool) {
    {
        let cwd = board_root()
            .canonicalize()
            .unwrap_or_else(|error| handle_manna_error(error.into()));
        let mut dir = cwd.as_path();
        loop {
            if dir.join(".manna").is_dir() {
                return (dir.to_path_buf(), false);
            }
            match dir.parent() {
                Some(parent) => dir = parent,
                None => break,
            }
        }
    }
    let home = std::env::var("AGENT_DO_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|_| {
            let home = std::env::var("HOME").unwrap_or_else(|_| ".".to_string());
            Path::new(&home).join(".agent-do")
        });
    (home.join("inbox"), true)
}

fn cmd_dream(
    spark: String,
    description: Option<String>,
    track: Option<String>,
    source: Option<String>,
) -> ! {
    if spark.len() > 500 {
        output_error(
            &format!(
                "A spark is a title (1-500 characters, got {}) — put the substance in --description",
                spark.len()
            ),
            EXIT_USER_ERROR,
        );
    }
    if spark.is_empty() {
        output_error("Title must be 1-500 characters, got 0", EXIT_USER_ERROR);
    }

    let (board_dir, is_inbox) = resolve_dream_board();
    let store = MannaStore::new(&board_dir);

    // Auto-init: creates the inbox board on first use, heals missing files
    // on a local board found by the walk-up (init is idempotent).
    if is_inbox {
        if let Err(e) = std::fs::create_dir_all(&board_dir) {
            output_error(
                &format!(
                    "Cannot create global inbox at {}: {}",
                    board_dir.display(),
                    e
                ),
                EXIT_SYSTEM_ERROR,
            );
        }
    }
    if let Err(error) = initialize_workflow(&board_dir, &store) {
        output_error(&error, EXIT_SYSTEM_ERROR);
    }
    if let Err(error) = federation::initialize(&board_dir, &store) {
        handle_manna_error(error);
    }

    let existing_issues = match store.load_issues() {
        Ok(issues) => issues,
        Err(err) => handle_manna_error(err),
    };

    if let Some(track_id) = &track {
        if let Err(e) = validate_track_target(&existing_issues, track_id) {
            output_error(&e, EXIT_USER_ERROR);
        }
    }

    let existing_ids: HashSet<String> = existing_issues.into_iter().map(|i| i.id).collect();
    let id = generate_unique_id(&existing_ids);

    let mut issue = match Issue::new(id, spark) {
        Ok(i) => i,
        Err(e) => output_error(&e, EXIT_USER_ERROR),
    };
    issue.issue_type = IssueType::Dream;
    issue.description = description
        .map(|d| d.trim().to_string())
        .filter(|d| !d.is_empty());
    issue.track = track;
    issue.source = source;

    if let Err(err) = store.append_issue(&issue) {
        handle_manna_error(err);
    }

    output_success(DreamData {
        issue,
        board: board_dir.display().to_string(),
        note: is_inbox.then(|| "filed to global inbox".to_string()),
    });
}

fn cmd_lint(json: bool) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let (issues, workflow) = load_board_workflow(&store);
    let mut findings = lint_board(&issues);
    findings.extend(lint_prompt_files(&issues));
    findings.extend(
        federation::lint(&board_root(), &issues)
            .into_iter()
            .map(|finding| LintFinding {
                issue_id: finding.issue_id,
                rule: finding.rule.to_string(),
                detail: finding.detail,
            }),
    );
    match board_is_git_tracked(&board_root()) {
        Ok(true) => match untracked_durable_paths(&board_root()) {
            Ok(paths) => findings.extend(paths.into_iter().map(|path| LintFinding {
                issue_id: "board".to_string(),
                rule: "workflow_tracking".to_string(),
                detail: format!(
                    "durable workflow file {} is not tracked by Git (git-tracked: no)",
                    path.display()
                ),
            })),
            Err(error) => findings.push(LintFinding {
                issue_id: "board".to_string(),
                rule: "workflow_tracking".to_string(),
                detail: format!("cannot verify durable board tracking: {}", error),
            }),
        },
        Ok(false) => match tracked_local_only_paths(&board_root()) {
            Ok(paths) => findings.extend(paths.into_iter().map(|path| LintFinding {
                issue_id: "board".to_string(),
                rule: "workflow_tracking".to_string(),
                detail: format!(
                    "local-only workflow file {} is tracked or staged in Git on an untracked board (git_tracked: false); run `git rm --cached -- {}`",
                    path.display(),
                    path.display()
                ),
            })),
            Err(error) => findings.push(LintFinding {
                issue_id: "board".to_string(),
                rule: "workflow_tracking".to_string(),
                detail: format!("cannot verify local-only board tracking: {}", error),
            }),
        },
        Err(error) => findings.push(LintFinding {
            issue_id: "board".to_string(),
            rule: "workflow_tracking".to_string(),
            detail: format!("cannot verify durable board tracking: {}", error),
        }),
    }
    if let Some(config) = workflow.as_ref() {
        findings.extend(lint_strict_workflow(&issues, config));
        match handoff_presentation_drift(&board_root(), &issues) {
            Ok(drift) => findings.extend(drift.into_iter().map(|finding| LintFinding {
                issue_id: finding.issue_id.unwrap_or_else(|| "board".to_string()),
                rule: finding.rule.to_string(),
                detail: finding.detail,
            })),
            Err(error) => findings.push(LintFinding {
                issue_id: "board".to_string(),
                rule: "handoff_order".to_string(),
                detail: error,
            }),
        }
        findings.extend(
            check_workflow_sprawl(&board_root(), &issues, config)
                .into_iter()
                .map(|finding| LintFinding {
                    issue_id: finding.issue_id.unwrap_or_else(|| "board".to_string()),
                    rule: "workflow_sprawl".to_string(),
                    detail: finding.detail,
                }),
        );
        findings.extend(
            find_orphan_handoffs(&board_root(), &issues)
                .into_iter()
                .map(|(path, detail)| LintFinding {
                    issue_id: "board".to_string(),
                    rule: "orphan_handoff".to_string(),
                    detail: format!("{}: {}", path.display(), detail),
                }),
        );
    }
    let clean = findings.is_empty();
    let exit_code = if clean { EXIT_SUCCESS } else { EXIT_USER_ERROR };
    output_with_exit(LintData { clean, findings }, json, exit_code);
}

fn lint_strict_workflow(issues: &[Issue], config: &WorkflowConfig) -> Vec<LintFinding> {
    let mut findings = Vec::new();
    if let Err(error) = validate_scaffold(&board_root(), config) {
        findings.push(LintFinding {
            issue_id: "board".to_string(),
            rule: "workflow_scaffold".to_string(),
            detail: error,
        });
    }
    for issue in issues {
        if issue.status == IssueStatus::Done || !pairable(issue.issue_type) {
            continue;
        }
        // A track without a pair is a container, not a defect; one with a
        // pair is held to the same contract as an item.
        if issue.issue_type == IssueType::Track && !is_paired(issue) {
            continue;
        }
        if issue
            .prompt
            .as_deref()
            .map(str::trim)
            .filter(|p| !p.is_empty())
            .is_none()
        {
            findings.push(LintFinding {
                issue_id: issue.id.clone(),
                rule: "handoff_required".to_string(),
                detail: format!("strict workflow item {} has no handoff pointer", issue.id),
            });
            continue;
        }
        let relative =
            match canonical_handoff_path(&board_root(), config, issue, issue.prompt.as_deref()) {
                Ok(path) => path,
                Err(error) => {
                    findings.push(LintFinding {
                        issue_id: issue.id.clone(),
                        rule: "handoff_root".to_string(),
                        detail: error,
                    });
                    continue;
                }
            };
        if !board_root().join(&relative).is_file() {
            continue;
        }
        if let Err(error) = validate_handoff(&board_root(), config, issue) {
            findings.push(LintFinding {
                issue_id: issue.id.clone(),
                rule: "handoff_contract".to_string(),
                detail: error,
            });
        }
    }
    findings
}

/// prompt_file lint rule: a prompt pointer that does not resolve to a file.
///
/// Skips done issues: archived or renamed prompts must not nag history.
fn lint_prompt_files(issues: &[Issue]) -> Vec<LintFinding> {
    let mut findings = Vec::new();
    for issue in issues {
        if issue.status == IssueStatus::Done {
            continue;
        }
        if let Some(pointer) = prompt_pointer(issue) {
            if !board_root().join(&pointer).is_file() {
                findings.push(LintFinding {
                    issue_id: issue.id.clone(),
                    rule: "prompt_file".to_string(),
                    detail: format!("prompt pointer {} does not resolve to a file", pointer),
                });
            }
        }
    }
    findings
}

/// Collect `Manna: mn-xxxxxx` trailers from recent git history.
///
/// Bounded to the last 500 commits: trailers reference recently landed work,
/// and the bound keeps reconcile fast on deep histories.
fn collect_landed_trailers() -> Result<HashMap<String, Vec<String>>, String> {
    let out = std::process::Command::new("git")
        .current_dir(board_root())
        .args(["log", "-z", "-n", "500", "--format=%H%n%B"])
        .stderr(std::process::Stdio::null())
        .output()
        .map_err(|e| format!("git unavailable: {}", e))?;
    if !out.status.success() {
        return Err("git log failed (not a git repository?)".to_string());
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let mut landed: HashMap<String, Vec<String>> = HashMap::new();
    for record in text.split('\0') {
        let mut lines = record.splitn(2, '\n');
        let sha = match lines.next() {
            Some(s) if !s.trim().is_empty() => s.trim().to_string(),
            _ => continue,
        };
        let body = lines.next().unwrap_or("");
        for id in manna_trailer_ids(body) {
            landed.entry(id).or_default().push(sha.clone());
        }
    }
    Ok(landed)
}

/// True when a process with this pid is alive (`kill -0` semantics).
fn pid_alive(pid: u32) -> bool {
    std::process::Command::new("kill")
        .args(["-0", &pid.to_string()])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .map(|s| s.success())
        // If the probe itself cannot run, assume alive: no false dead-claims.
        .unwrap_or(true)
}

/// Read coord's complete presence records (`peers --all --json`) bounded to
/// ~2s: each record with coord's classification and the Manna binding coord
/// stored on it (`manna.session`, `manna.proof`). Every lifecycle reader
/// takes this read. The default `coord peers` leaves stale records out, and
/// a reader that took it saw absence where coord had said "aged": the review
/// of ec30858 (mn-880173) aged a living claimant's record three days and the
/// landed_open cure closed its item. A payload with a row this binary cannot
/// read is an error, not a shorter list (`parse_peers_strict`).
///
/// The read is an observation (`--observe`): coord identifies no caller and
/// writes nothing. Without it every `coord peers` first registers whoever's
/// environment it runs in, which renews that session's lease and can clear
/// its retirement, and Manna runs in whichever session started it. The
/// SessionEnd hook runs `coord stop` and then reconcile as the ending
/// session, so this read put back the presence the hook had just retired, and
/// in a project with no coord store it created one (mn-1d4f4b). An agent-coord
/// that does not know the flag refuses the command, and the reader reports
/// the read as failed: it never falls back to the registering form.
fn coord_peers_all() -> Result<Vec<CoordPeer>, String> {
    coord_peers_with(&["peers", "--all", "--json", "--observe"])
}

fn coord_peers_with(verb: &[&str]) -> Result<Vec<CoordPeer>, String> {
    use std::io::Read;

    let (program, args) = match direct_coord_program(Path::new("agent-do")) {
        Some(agent_coord) => (agent_coord, verb.to_vec()),
        None => {
            let mut routed = vec!["coord"];
            routed.extend_from_slice(verb);
            (PathBuf::from("agent-do"), routed)
        }
    };
    let mut child = std::process::Command::new(program)
        .args(args)
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .spawn()
        .map_err(|e| format!("coord unavailable: {}", e))?;

    // Drain stdout on a thread so a large peers list cannot deadlock the pipe.
    let mut stdout = child.stdout.take().ok_or("no stdout handle")?;
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut buf = String::new();
        let _ = stdout.read_to_string(&mut buf);
        let _ = tx.send(buf);
    });

    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                if !status.success() {
                    // Names the exact read, so whoever meets this in a drift
                    // report can run it and see coord's own refusal.
                    return Err(format!("coord {} exited nonzero", verb.join(" ")));
                }
                break;
            }
            Ok(None) => {
                if std::time::Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err("coord peers timed out after 2s".to_string());
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            Err(e) => return Err(format!("coord peers failed: {}", e)),
        }
    }

    let raw = rx
        .recv_timeout(std::time::Duration::from_millis(500))
        .map_err(|_| "coord peers produced no output".to_string())?;
    let value: serde_json::Value =
        serde_json::from_str(&raw).map_err(|e| format!("coord peers JSON invalid: {}", e))?;
    parse_peers_strict(&value)
}

/// dead_claim: claims held by sessions that are provably gone.
///
/// Legacy pid-format sessions are probed by pid. Every other claimant is
/// matched to coord's complete records (`peers --all`) by exact facts only
/// (`liveness::claim_presence`): the record's bound Manna proof equals the
/// row's `claim_token_hash`, its bound label equals `claimed_by`, or its
/// agent id is the claimant label verbatim. The claim is dead only on
/// positive evidence: every record bound to it dead or stopped. A stale
/// record is an aged lease on a process coord could not call dead and keeps
/// the claim; one such record among dead twins keeps it; a claimant coord
/// never bound is unseen, not dead; a record that contradicts the claim's
/// facts (the claimant's label under another proof, or its proof under
/// another label) is an ambiguous identity, reported as a skipped repair and
/// never released. Nothing is respelled from the label to find a record
/// (mn-4e7229, mn-880173).
fn check_dead_claims(issues: &[Issue]) -> Vec<Finding> {
    let mut findings = Vec::new();
    let mut coord_lookups: Vec<&Issue> = Vec::new();

    for issue in issues {
        let claimed_by = match &issue.claimed_by {
            Some(s) if issue.status != IssueStatus::Done => s,
            _ => continue,
        };
        match parse_session_pid(claimed_by) {
            Some(pid) => {
                if !pid_alive(pid) {
                    findings.push(Finding {
                        kind: FindingKind::DeadClaim,
                        issue_id: Some(issue.id.clone()),
                        detail: format!("claimed by dead session {}", claimed_by),
                        evidence: Some(format!("pid {} not running", pid)),
                        proposed_fix: Some("abandon the claim".to_string()),
                    });
                }
            }
            None => coord_lookups.push(issue),
        }
    }

    if !coord_lookups.is_empty() {
        match coord_peers_all() {
            Ok(peers) => findings.extend(dead_claim_findings(&coord_lookups, &peers)),
            Err(reason) => findings.push(Finding::skipped("dead_claim", &reason)),
        }
    }

    findings
}

/// Rule on each claimed row against coord's complete records. Only `gone`
/// (every bound record dead or stopped) is a `dead_claim`; an ambiguous
/// identity is a `skipped` finding on the row, so the drift report says why
/// nothing was released; present (active, idle, stale, or no verdict) and
/// unseen are not death and produce nothing.
fn dead_claim_findings(rows: &[&Issue], peers: &[CoordPeer]) -> Vec<Finding> {
    let mut findings = Vec::new();
    for issue in rows {
        let Some(claimed_by) = issue.claimed_by.as_deref() else {
            continue;
        };
        match claim_presence(peers, claimed_by, issue.claim_token_hash.as_deref()) {
            ClaimPresence::Gone(bound) => {
                let status = bound[0].peer.status.clone();
                findings.push(Finding {
                    kind: FindingKind::DeadClaim,
                    issue_id: Some(issue.id.clone()),
                    detail: format!("claimed by {} session {}", status, claimed_by),
                    evidence: Some(format!(
                        "coord status: {}",
                        bound
                            .iter()
                            .map(BoundPeer::describe)
                            .collect::<Vec<_>>()
                            .join("; ")
                    )),
                    proposed_fix: Some("abandon the claim".to_string()),
                });
            }
            ClaimPresence::Ambiguous(reasons) => findings.push(Finding {
                kind: FindingKind::Skipped,
                issue_id: Some(issue.id.clone()),
                detail: format!(
                    "dead_claim skipped: the identity of claimant {} is ambiguous in coord ({})",
                    claimed_by,
                    reasons.join("; ")
                ),
                evidence: Some("coord peers --all --json --observe".to_string()),
                proposed_fix: Some(format!(
                    "no lifecycle repair acts on an ambiguous identity; the claimant releases or closes {} in its own shell, or the operator does after review",
                    issue.id
                )),
            }),
            ClaimPresence::Present(_) | ClaimPresence::Unseen => {}
        }
    }
    findings
}

/// Directories scanned for doc references: repo-local handoff/dev/zpc plus
/// the Claude memory directory derived from cwd (`/` -> `-`).
fn doc_reference_dirs() -> Vec<PathBuf> {
    let mut dirs = vec![
        board_root().join(".handoff"),
        board_root().join(".dev"),
        board_root().join(".zpc"),
    ];
    if let Ok(home) = std::env::var("HOME") {
        let cwd = board_root()
            .canonicalize()
            .unwrap_or_else(|error| handle_manna_error(error.into()));
        let flat = cwd.to_string_lossy().replace('/', "-");
        dirs.push(
            Path::new(&home)
                .join(".claude")
                .join("projects")
                .join(flat)
                .join("memory"),
        );
    }
    dirs
}

/// Whether a file belongs to the durable-document surfaces searched for Manna
/// references. Build products, source files, images, and other artifacts are
/// deliberately outside this check even when they happen to contain `mn-`.
fn is_doc_reference_file(path: &Path) -> bool {
    path.extension()
        .and_then(|extension| extension.to_str())
        .is_some_and(|extension| {
            matches!(
                extension.to_ascii_lowercase().as_str(),
                "md" | "txt" | "yaml" | "yml" | "json" | "jsonl" | "source"
            )
        })
}

/// Build and cache roots can contain document-looking metadata among hundreds
/// of thousands of artifacts. None are durable Manna documentation or valid
/// shadow-workflow roots, so reconciliation prunes them before walking their
/// descendants.
fn is_reconcile_generated_dir(path: &Path) -> bool {
    let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
        return false;
    };
    matches!(
        name,
        "worktrees"
            | "toolchains"
            | "node_modules"
            | "target"
            | ".build"
            | "Build"
            | "build"
            | "__pycache__"
    ) || name.starts_with("DerivedData")
        || name.ends_with(".xcresult")
        || name.ends_with(".noindex")
}

/// Recursively collect (file, line, id) references under a directory.
///
/// Scans durable document extensions only, prunes known build/cache roots,
/// skips symlinks and files over 1MB, and tolerates non-UTF8 content. A missing
/// directory is a successful empty scan, not a skipped check.
fn scan_dir_for_ids(dir: &Path, refs: &mut Vec<(PathBuf, usize, String)>) {
    let entries = match std::fs::read_dir(dir) {
        Ok(e) => e,
        Err(_) => return,
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let file_type = match entry.file_type() {
            Ok(t) => t,
            Err(_) => continue,
        };
        if file_type.is_symlink() {
            continue;
        }
        if file_type.is_dir() {
            if is_reconcile_generated_dir(&path) {
                continue;
            }
            scan_dir_for_ids(&path, refs);
            continue;
        }
        if !is_doc_reference_file(&path) {
            continue;
        }
        if entry.metadata().map_or(true, |m| m.len() > 1_000_000) {
            continue;
        }
        let bytes = match std::fs::read(&path) {
            Ok(b) => b,
            Err(_) => continue,
        };
        let text = String::from_utf8_lossy(&bytes);
        for (line_no, line) in text.lines().enumerate() {
            for id in extract_manna_ids(line) {
                refs.push((path.clone(), line_no + 1, id));
            }
        }
    }
}

/// doc_reference: IDs referenced in docs that do not exist on this board.
///
/// Deduplicated per (file, id) with the first line as evidence.
fn check_doc_references(issues: &[Issue]) -> Vec<Finding> {
    let board_ids: HashSet<&str> = issues.iter().map(|i| i.id.as_str()).collect();
    let mut refs = Vec::new();
    for dir in doc_reference_dirs() {
        scan_dir_for_ids(&dir, &mut refs);
    }

    let mut seen: HashSet<(PathBuf, String)> = HashSet::new();
    let mut findings = Vec::new();
    for (file, line_no, id) in refs {
        if board_ids.contains(id.as_str()) {
            continue;
        }
        if !seen.insert((file.clone(), id.clone())) {
            continue;
        }
        findings.push(Finding {
            kind: FindingKind::DocReference,
            issue_id: Some(id.clone()),
            detail: "referenced id does not exist on this board".to_string(),
            evidence: Some(format!("{}:{}", file.display(), line_no)),
            proposed_fix: None,
        });
    }
    findings
}

/// True when two paths name the same file: canonicalize both sides, falling
/// back to a plain path compare when canonicalization fails.
fn same_file(pointer: &str, file: &Path) -> bool {
    match (board_root().join(pointer).canonicalize(), file.canonicalize()) {
        (Ok(a), Ok(b)) => a == b,
        _ => board_root().join(pointer) == file,
    }
}

/// prompt_pairing forward: an issue's prompt pointer resolves to an existing
/// file whose content never mentions the issue's id.
///
/// Skips done issues; a missing file stays lint's job (`prompt_file`), never
/// double-reported here.
fn check_prompt_pairing_forward(issues: &[Issue]) -> Vec<Finding> {
    let mut findings = Vec::new();
    for issue in issues {
        if issue.status == IssueStatus::Done {
            continue;
        }
        let pointer = match prompt_pointer(issue) {
            Some(p) => p,
            None => continue,
        };
        let path = board_root().join(&pointer);
        if !path.is_file() {
            continue;
        }
        let bytes = match std::fs::read(path) {
            Ok(b) => b,
            Err(_) => continue,
        };
        if !String::from_utf8_lossy(&bytes).contains(&issue.id) {
            findings.push(Finding {
                kind: FindingKind::PromptPairing,
                issue_id: Some(issue.id.clone()),
                detail: format!("prompt file {} does not reference this issue", pointer),
                evidence: Some(pointer.clone()),
                proposed_fix: Some(format!(
                    "add {} to the prompt file, or repoint --prompt",
                    issue.id
                )),
            });
        }
    }
    findings
}

fn collect_markdown_files(dir: &Path, files: &mut Vec<PathBuf>) {
    let entries = match std::fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(_) => return,
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let file_type = match entry.file_type() {
            Ok(file_type) => file_type,
            Err(_) => continue,
        };
        if file_type.is_symlink() {
            continue;
        }
        if file_type.is_dir() {
            collect_markdown_files(&path, files);
        } else if path.extension().and_then(|extension| extension.to_str()) == Some("md") {
            files.push(path);
        }
    }
}

/// prompt_pairing reverse: every board id a staged prompt file CLAIMS must
/// carry a pointer that resolves back to that file.
///
/// The claim relationship is the signal: only `manna claim <id>` command
/// lines bind (any invocation prefix); bare id mentions are data, not
/// pairing promises. `dir` is the workflow's prompt root; nested Markdown is
/// included and a missing directory is a successful empty scan.
/// Foreign-board ids are ignored (cross-repo prompts are legal), as are
/// done issues.
fn check_prompt_pairing_reverse(issues: &[Issue], dir: &Path) -> Vec<Finding> {
    let mut files = Vec::new();
    collect_markdown_files(dir, &mut files);
    files.sort();

    let by_id: HashMap<&str, &Issue> = issues.iter().map(|i| (i.id.as_str(), i)).collect();
    let mut findings = Vec::new();
    for file in files {
        let bytes = match std::fs::read(&file) {
            Ok(b) => b,
            Err(_) => continue,
        };
        let text = String::from_utf8_lossy(&bytes);
        let mut ids = claim_command_ids(&text);
        ids.sort();
        ids.dedup();
        for id in ids {
            let issue = match by_id.get(id.as_str()) {
                Some(i) => *i,
                None => continue,
            };
            if issue.status == IssueStatus::Done {
                continue;
            }
            match prompt_pointer(issue) {
                None => findings.push(Finding {
                    kind: FindingKind::PromptPairing,
                    issue_id: Some(issue.id.clone()),
                    detail: format!(
                        "claimed by prompt file {} but has no prompt pointer",
                        file.display()
                    ),
                    evidence: Some(file.display().to_string()),
                    proposed_fix: Some(format!(
                        "manna update {} --prompt {}",
                        issue.id,
                        file.display()
                    )),
                }),
                Some(pointer) if !same_file(&pointer, &file) => findings.push(Finding {
                    kind: FindingKind::PromptPairing,
                    issue_id: Some(issue.id.clone()),
                    detail: format!(
                        "prompt pointer {} does not resolve to claiming file {}",
                        pointer,
                        file.display()
                    ),
                    evidence: Some(file.display().to_string()),
                    proposed_fix: Some("repoint --prompt or drop the stale claim".to_string()),
                }),
                Some(_) => {}
            }
        }
    }
    findings
}

fn path_is_legacy_handoff_root(path: &Path) -> bool {
    let components = path
        .components()
        .filter_map(|component| match component {
            std::path::Component::Normal(value) => value.to_str(),
            _ => None,
        })
        .collect::<Vec<_>>();
    components
        .iter()
        .any(|name| matches!(*name, ".handoffs" | "handoff-prompts" | "session-prompts"))
}

/// Every Markdown file that could be a shadow work order, and every symlink
/// that aliases a handoff root.
///
/// Inside a Git checkout the walk is `git ls-files` (tracked plus untracked,
/// minus ignored): a shadow root that matters is one Git would carry, and
/// ignored state (`.zpc/.state`, `.dev/`, dependency stores) is never a work
/// order. Outside Git the filesystem walk applies with the same pruning.
/// A symlink is never followed: an internal alias points at files the walk
/// already sees by their real path, and an external alias cannot be a tracked
/// work-order surface. Only a handoff-shaped alias is reported, without an
/// item, so it informs the board and never holds one item's claim.
fn collect_shadow_handoffs(root: &Path, files: &mut Vec<PathBuf>, unsafe_links: &mut Vec<PathBuf>) {
    let canonical_handoff = root.join(HANDOFF_DIR).canonicalize().ok();
    if let Some(relative_paths) = git_visible_paths(root) {
        for relative in relative_paths {
            if shadow_walk_prunes(&relative) {
                continue;
            }
            let path = root.join(&relative);
            let Ok(metadata) = std::fs::symlink_metadata(&path) else {
                continue;
            };
            if metadata.file_type().is_symlink() {
                note_handoff_alias(&path, canonical_handoff.as_deref(), unsafe_links);
            } else if metadata.is_file() && is_markdown(&path) {
                files.push(path);
            }
        }
        return;
    }

    let mut pending = vec![root.to_path_buf()];
    let mut visited_directories = HashSet::new();
    while let Some(dir) = pending.pop() {
        if let Ok(canonical) = dir.canonicalize() {
            if !visited_directories.insert(canonical) {
                continue;
            }
        }
        let entries = match std::fs::read_dir(&dir) {
            Ok(entries) => entries,
            Err(_) => continue,
        };
        for entry in entries.flatten() {
            let path = entry.path();
            let file_type = match entry.file_type() {
                Ok(file_type) => file_type,
                Err(_) => continue,
            };
            if file_type.is_symlink() {
                note_handoff_alias(&path, canonical_handoff.as_deref(), unsafe_links);
                continue;
            }
            if shadow_walk_prunes(&path) {
                continue;
            }
            if file_type.is_dir() {
                pending.push(path);
            } else if is_markdown(&path) {
                files.push(path);
            }
        }
    }
}

/// Tracked plus untracked-not-ignored paths, relative to `root`, when `root`
/// is inside a Git work tree. `None` outside Git or when Git cannot answer.
fn git_visible_paths(root: &Path) -> Option<Vec<PathBuf>> {
    let inside = std::process::Command::new("git")
        .current_dir(root)
        .args(["rev-parse", "--is-inside-work-tree"])
        .stderr(std::process::Stdio::null())
        .output()
        .ok()?;
    if !inside.status.success() || String::from_utf8_lossy(&inside.stdout).trim() != "true" {
        return None;
    }
    let listing = std::process::Command::new("git")
        .current_dir(root)
        .args([
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ])
        .stderr(std::process::Stdio::null())
        .output()
        .ok()?;
    if !listing.status.success() {
        return None;
    }
    Some(
        listing
            .stdout
            .split(|byte| *byte == 0)
            .filter(|entry| !entry.is_empty())
            .map(|entry| PathBuf::from(String::from_utf8_lossy(entry).into_owned()))
            .collect(),
    )
}

/// The board's own roots and generated artifact directories, at any depth.
fn shadow_walk_prunes(path: &Path) -> bool {
    let mut prefix = PathBuf::new();
    for component in path.components() {
        let std::path::Component::Normal(name) = component else {
            continue;
        };
        prefix.push(name);
        if matches!(
            name.to_str(),
            Some(".git") | Some(".manna") | Some(HANDOFF_DIR)
        ) || is_reconcile_generated_dir(&prefix)
        {
            return true;
        }
    }
    false
}

fn is_markdown(path: &Path) -> bool {
    path.extension().and_then(|extension| extension.to_str()) == Some("md")
}

/// A symlink is reported only when it is shaped like a handoff root: named
/// like one, a legacy root name, or resolving into the canonical `.handoff/`.
/// Any other symlink is skipped without a finding.
fn note_handoff_alias(
    path: &Path,
    canonical_handoff: Option<&Path>,
    unsafe_links: &mut Vec<PathBuf>,
) {
    let name = path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default();
    let targets_canonical_handoff = path
        .canonicalize()
        .ok()
        .zip(canonical_handoff)
        .is_some_and(|(target, handoff)| target.starts_with(handoff));
    if path_is_legacy_handoff_root(path) || name.contains("handoff") || targets_canonical_handoff {
        unsafe_links.push(path.to_path_buf());
    }
}

/// Strict boards have one durable work-order root. Any claim-bearing Markdown
/// outside it is a shadow workflow, regardless of the surrounding directory
/// name or whether its board pointer happens to be valid somewhere else.
fn check_workflow_sprawl(base: &Path, issues: &[Issue], config: &WorkflowConfig) -> Vec<Finding> {
    let by_id: HashMap<&str, &Issue> = issues
        .iter()
        .map(|issue| (issue.id.as_str(), issue))
        .collect();
    let mut files = Vec::new();
    let mut unsafe_links = Vec::new();
    collect_shadow_handoffs(base, &mut files, &mut unsafe_links);
    files.sort();
    files.dedup();

    let mut findings = Vec::new();
    let mut seen = HashSet::new();
    for path in unsafe_links {
        findings.push(Finding {
            kind: FindingKind::WorkflowSprawl,
            issue_id: None,
            detail: "symlinked shadow handoff root is forbidden".to_string(),
            evidence: Some(path.display().to_string()),
            proposed_fix: Some(
                "archive the symlinked shadow root outside the release tree".to_string(),
            ),
        });
    }
    for file in files {
        let text = match std::fs::read_to_string(&file) {
            Ok(text) => text,
            Err(_) => continue,
        };
        let mut ids = handoff_manna_id(&text).into_iter().collect::<Vec<_>>();
        // A live claim command is authoritative workflow language regardless
        // of the surrounding directory name. Restricting this to a list of
        // historical roots merely invites a new neutral shadow root.
        ids.extend(claim_command_ids(&text));
        ids.sort();
        ids.dedup();
        for id in ids {
            let issue = match by_id.get(id.as_str()) {
                Some(issue) if issue.status != IssueStatus::Done => *issue,
                _ => continue,
            };
            if !seen.insert((file.clone(), id.clone())) {
                continue;
            }
            findings.push(Finding {
                kind: FindingKind::WorkflowSprawl,
                issue_id: Some(issue.id.clone()),
                detail: format!(
                    "claimable work order lives outside the canonical {}/ root",
                    config.handoff_dir
                ),
                evidence: Some(file.display().to_string()),
                proposed_fix: Some(format!(
                    "move the work order to {}/ and repoint the Manna item",
                    config.handoff_dir
                )),
            });
        }
    }

    for issue in issues {
        if issue.status == IssueStatus::Done || !pairable(issue.issue_type) {
            continue;
        }
        let pointer = match issue.prompt.as_deref() {
            Some(pointer) => pointer,
            None => continue,
        };
        if canonical_handoff_path(base, config, issue, Some(pointer)).is_err() {
            findings.push(Finding {
                kind: FindingKind::WorkflowSprawl,
                issue_id: Some(issue.id.clone()),
                detail: format!(
                    "item prompt pointer is outside the canonical {}/ root",
                    config.handoff_dir
                ),
                evidence: Some(pointer.to_string()),
                proposed_fix: Some(format!(
                    "move the work order to {}/ and repoint the Manna item",
                    config.handoff_dir
                )),
            });
        }
    }
    findings
}

fn check_workflow_sprawl_for_issue(
    base: &Path,
    issues: &[Issue],
    config: &WorkflowConfig,
    issue_id: &str,
) -> Vec<String> {
    check_workflow_sprawl(base, issues, config)
        .into_iter()
        // An id-less finding (a symlinked handoff-like root) belongs to the
        // board, not to this item: it never attaches to one item's warnings.
        .filter(|finding| {
            finding
                .issue_id
                .as_deref()
                .is_some_and(|candidate| candidate == issue_id)
        })
        .filter_map(|finding| finding.evidence)
        .map(|evidence| {
            format!(
                "shadow work order outside {}/: {}",
                config.handoff_dir, evidence
            )
        })
        .collect()
}

/// Write findings to `.manna/drift.yaml` atomically (temp + rename).
fn write_drift_file(findings: &[Finding]) -> Result<String, String> {
    use std::io::Write;

    let report = DriftReport {
        generated_at: Utc::now().to_rfc3339_opts(SecondsFormat::Secs, true),
        // Explicit pins and host-owned opaque thread identities are stable
        // across CLI invocations; transient pid fallbacks do not exist.
        session: current_session_label(),
        findings: findings.to_vec(),
    };
    let yaml = serde_yaml::to_string(&report).map_err(|e| e.to_string())?;
    // Pinned contract: generated_at is a quoted string. Unquoted, YAML 1.1
    // parsers (pyyaml) would resolve the timestamp scalar to a datetime.
    let yaml = yaml.replacen(
        &format!("generated_at: {}", report.generated_at),
        &format!("generated_at: \"{}\"", report.generated_at),
        1,
    );
    let path = board_root().join(".manna").join("drift.yaml");
    if std::fs::symlink_metadata(&path).is_ok_and(|metadata| metadata.file_type().is_symlink()) {
        return Err("refusing symlinked .manna/drift.yaml".to_string());
    }
    let temp_path = board_root().join(".manna").join(format!(
        ".drift.yaml.{}.{}.tmp",
        std::process::id(),
        Utc::now().timestamp_nanos_opt().unwrap_or_default()
    ));
    let mut temp = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temp_path)
        .map_err(|error| error.to_string())?;
    if let Err(error) = temp
        .write_all(yaml.as_bytes())
        .and_then(|_| temp.sync_all())
    {
        let _ = std::fs::remove_file(&temp_path);
        return Err(error.to_string());
    }
    drop(temp);
    if let Err(error) = std::fs::rename(&temp_path, &path) {
        let _ = std::fs::remove_file(&temp_path);
        return Err(error.to_string());
    }
    std::fs::File::open(board_root().join(".manna"))
        .and_then(|directory| directory.sync_all())
        .map_err(|error| error.to_string())?;
    Ok(".manna/drift.yaml".to_string())
}

/// Apply --fix for dead_claim and blocker_desync findings through the
/// existing state machine. Returns (fixed issue ids, failure messages).
/// Narrow --fix to the finding kinds named by --only. An empty --only keeps
/// every repair (the historical behavior). A name that matches no kind, or a
/// kind that has no repair, is a user error naming the offender, never a
/// silent no-op: `--only landed_open` names a finding that is advisory in
/// every path (mn-880173), and the refusal says what closes the item.
fn select_fix_findings(findings: &[Finding], only: &[String]) -> Result<Vec<Finding>, String> {
    if only.is_empty() {
        return Ok(findings.to_vec());
    }
    let mut wanted = Vec::new();
    for name in only {
        let name = name.trim();
        if name.is_empty() {
            continue;
        }
        match FindingKind::from_name(name) {
            Some(kind) if kind.repairable() => wanted.push(kind),
            Some(kind) => {
                return Err(if kind == FindingKind::LandedOpen {
                    format!(
                        "landed_open is advisory and has no --fix repair: a `Manna:` trailer identifies the work a commit advanced, it does not approve completion; close the item with `manna done <id>` (claim-holder, operator, or landed evidence) or managed acceptance (repairable kinds: {})",
                        FindingKind::repairable_names()
                    )
                } else {
                    format!(
                        "{} is advisory and has no --fix repair (repairable kinds: {})",
                        kind.name(),
                        FindingKind::repairable_names()
                    )
                })
            }
            None => {
                return Err(format!(
                    "unknown finding kind for --only: {} (known: {})",
                    name,
                    FindingKind::ALL
                        .iter()
                        .map(|kind| kind.name())
                        .collect::<Vec<_>>()
                        .join(", ")
                ))
            }
        }
    }
    Ok(findings
        .iter()
        .filter(|finding| wanted.contains(&finding.kind))
        .cloned()
        .collect())
}

/// Apply --fix through the existing state machine. Two repairs exist:
/// releasing a claim coord has positively verified gone (`dead_claim`) and
/// clearing resolved blockers (`blocker_desync`). Every other finding is
/// advisory here, `landed_open` included: a `Manna:` trailer identifies the
/// work a commit advanced, it does not approve completion, so no reconcile
/// path transitions a row to done (mn-880173; the orphan close of mn-ba8db6
/// is retired). Releasing a claim never marks the work accepted: the row
/// returns to open or blocked with its landed finding still reported, and
/// closure stays with `manna done` or managed acceptance. Returns (fixed
/// issue ids, failure messages).
fn apply_reconcile_fixes(
    store: &MannaStore,
    issues: &[Issue],
    findings: &[Finding],
) -> (Vec<String>, Vec<String>) {
    let mut fixed = Vec::new();
    let mut failures: Vec<String> = Vec::new();
    let mut seen = HashSet::new();

    for finding in findings {
        let id = match &finding.issue_id {
            Some(id) => id.clone(),
            None => continue,
        };
        if !seen.insert((id.clone(), finding.kind)) {
            continue;
        }
        // Managed items: claim transfer belongs to the coordinator's
        // recorded release, never to a repair that infers death from a pid.
        if finding.kind == FindingKind::DeadClaim {
            if let Some(reason) = managed_cli::managed_guard(&id) {
                failures.push(format!("{}: {}", id, reason));
                continue;
            }
        }
        match finding.kind {
            FindingKind::DeadClaim => {
                let Some(expected) = issues.iter().find(|issue| issue.id == id).cloned() else {
                    failures.push(format!("{}: stale reconcile evidence: row disappeared", id));
                    continue;
                };
                match store.repair_issue(&id, move |issue, _| {
                    if issue != &expected {
                        return Err(
                            "stale reconcile evidence: claim changed after inspection; no claim was released"
                                .to_string(),
                        );
                    }
                    issue.release_dead_claim()
                }) {
                    Ok(_) => fixed.push(id),
                    Err(error) => failures.push(format!("{}: {}", id, error)),
                }
            }
            FindingKind::BlockerDesync => {
                let Some(expected) = issues.iter().find(|issue| issue.id == id).cloned() else {
                    failures.push(format!("{}: stale reconcile evidence: row disappeared", id));
                    continue;
                };
                match store.repair_issue(&id, move |issue, current| {
                    if issue != &expected {
                        return Err(
                            "stale reconcile evidence: blocker row changed after inspection"
                                .to_string(),
                        );
                    }
                    let resolved = issue
                        .blocked_by
                        .iter()
                        .filter(|blocker| {
                            current
                                .iter()
                                .find(|candidate| candidate.id.as_str() == (*blocker).as_str())
                                .is_none_or(|candidate| candidate.status == IssueStatus::Done)
                        })
                        .cloned()
                        .collect::<Vec<_>>();
                    for blocker in resolved {
                        issue.remove_blocker(&blocker);
                    }
                    issue.update_blocked_status();
                    issue.updated_at = Utc::now();
                    Ok(())
                }) {
                    Ok(_) => fixed.push(id),
                    Err(error) => failures.push(format!("{}: {}", id, error)),
                }
            }
            // landed_open and every other kind: advisory. The finding and
            // its next step ride the report; nothing here closes a row.
            _ => {}
        }
    }
    fixed.sort();
    fixed.dedup();
    (fixed, failures)
}

fn cmd_reconcile(
    fix: bool,
    write_drift: bool,
    dream_age_days: i64,
    json: bool,
    only: &[String],
) -> ! {
    let store = MannaStore::new(&board_root());

    if !store.is_initialized() {
        output_error(
            "Storage not initialized. Run 'manna-core init' first.",
            EXIT_USER_ERROR,
        );
    }

    let (issues, workflow) = load_board_workflow(&store);

    let mut findings: Vec<Finding> = Vec::new();

    // 1. landed_open (report-only)
    match collect_landed_trailers() {
        Ok(landed) => findings.extend(check_landed_open(&issues, &landed)),
        Err(reason) => findings.push(Finding::skipped("landed_open", &reason)),
    }

    // 2. dead_claim
    findings.extend(check_dead_claims(&issues));

    // 3. blocker_desync
    findings.extend(check_blocker_desync(&issues));

    // 4. stale_dream
    findings.extend(check_stale_dream(&issues, Utc::now(), dream_age_days));

    // 5. dangling_track
    findings.extend(check_dangling_track(&issues));

    // 6. federation integrity (strictly local; never resolves remote state)
    findings.extend(
        federation::lint(&board_root(), &issues)
            .into_iter()
            .map(|finding| Finding {
                kind: FindingKind::FederationIntegrity,
                issue_id: (finding.issue_id != "board").then_some(finding.issue_id),
                detail: finding.detail,
                evidence: Some(finding.rule.to_string()),
                proposed_fix: None,
            }),
    );

    // 6b. local-only public board tracking guard (warns if board files are staged/tracked in Git)
    if let Ok(false) = board_is_git_tracked(&board_root()) {
        if let Ok(paths) = tracked_local_only_paths(&board_root()) {
            findings.extend(paths.into_iter().map(|path| Finding {
                kind: FindingKind::WorkflowTracking,
                issue_id: None,
                detail: format!(
                    "local-only workflow file {} is tracked or staged in Git on an untracked board (git_tracked: false)",
                    path.display()
                ),
                evidence: Some(path.display().to_string()),
                proposed_fix: Some(format!("git rm --cached -- {}", path.display())),
            }));
        }
    }

    // 7. doc_reference
    findings.extend(check_doc_references(&issues));

    // 8. prompt_pairing (forward: pointer content, reverse: workflow root)
    findings.extend(check_prompt_pairing_forward(&issues));
    if let Some(config) = workflow.as_ref() {
        findings.extend(check_prompt_pairing_reverse(
            &issues,
            &board_root().join(&config.handoff_dir),
        ));
        match handoff_presentation_drift(&board_root(), &issues) {
            Ok(drift) => findings.extend(drift.into_iter().map(|finding| Finding {
                kind: FindingKind::HandoffPresentation,
                issue_id: finding.issue_id,
                detail: finding.detail,
                evidence: Some(finding.rule.to_string()),
                proposed_fix: Some("agent-do manna sync".to_string()),
            })),
            Err(error) => findings.push(Finding {
                kind: FindingKind::HandoffPresentation,
                issue_id: None,
                detail: error,
                evidence: Some("handoff_order".to_string()),
                proposed_fix: Some(
                    "repair priority state, then run `agent-do manna sync`".to_string(),
                ),
            }),
        }
        findings.extend(check_workflow_sprawl(&board_root(), &issues, config));
        findings.extend(
            find_orphan_handoffs(&board_root(), &issues)
                .into_iter()
                .map(|(path, detail)| Finding {
                    kind: FindingKind::OrphanHandoff,
                    issue_id: None,
                    detail,
                    evidence: Some(path.display().to_string()),
                    proposed_fix: Some(
                        "archive the orphan or recreate its Manna pair transactionally".to_string(),
                    ),
                }),
        );
    } else {
        findings.extend(check_prompt_pairing_reverse(
            &issues,
            &board_root().join(".dev/session-prompts"),
        ));
    }

    // Findings describe pre-fix drift; `fixed` lists what --fix addressed.
    let (fixed, fix_failures) = if fix {
        let selected = select_fix_findings(&findings, only)
            .unwrap_or_else(|error| output_error(&error, EXIT_USER_ERROR));
        apply_reconcile_fixes(&store, &issues, &selected)
    } else {
        (Vec::new(), Vec::new())
    };

    let drift_written = if write_drift {
        match write_drift_file(&findings) {
            Ok(path) => Some(path),
            Err(e) => output_error(
                &format!("Failed to write drift.yaml: {}", e),
                EXIT_SYSTEM_ERROR,
            ),
        }
    } else {
        None
    };

    // Informational drift stays advisory. Workflow integrity findings are
    // enforcing because a shadow or orphan changes which work order an agent
    // may execute.
    let integrity_failure = findings.iter().any(|finding| {
        matches!(
            finding.kind,
            FindingKind::WorkflowSprawl
                | FindingKind::OrphanHandoff
                | FindingKind::PromptPairing
                | FindingKind::HandoffPresentation
                | FindingKind::FederationIntegrity
        )
    });
    let exit_code = if !fix_failures.is_empty() || integrity_failure {
        EXIT_USER_ERROR
    } else {
        EXIT_SUCCESS
    };
    output_with_exit(
        ReconcileData {
            findings,
            fixed,
            fix_failures,
            drift_written,
        },
        json,
        exit_code,
    );
}

// ============================================================================
// Main Entry Point
// ============================================================================

fn main() {
    let cli = Cli::parse();

    match cli.command {
        Commands::Init { git_tracked } => cmd_init(git_tracked),
        Commands::Migrate => cmd_migrate(),
        Commands::Status => cmd_status(),
        Commands::State {
            json,
            decision_markers,
            cached_drift,
            reports_only,
            linked,
        } => cmd_state(json, decision_markers, cached_drift, reports_only, linked),
        Commands::Plan {
            linked,
            circuit,
            track,
            all,
            json,
        } => cmd_plan(linked, circuit, track, all, json),
        Commands::Create {
            title,
            description,
            issue_type,
            track,
            source,
            prompt,
            dispatch,
            json,
        } => cmd_create(CreateRequest {
            title,
            description,
            issue_type,
            track,
            source,
            prompt,
            dispatch,
            json,
        }),
        Commands::Claim { id } => cmd_claim(id),
        Commands::Done { id, assessment } => cmd_done(id, assessment),
        Commands::Identity {
            json,
            bind_hook,
            preflight,
        } => managed_cli::cmd_identity(json, bind_hook, preflight),
        Commands::Coordinator { command } => managed_cli::cmd_coordinator(command),
        Commands::Lead { command } => managed_cli::lead_cli::cmd_lead(command),
        Commands::Teams { command } => managed_cli::teams_cli::cmd_teams(command),
        Commands::Managed { command } => managed_cli::cmd_managed(command),
        Commands::Submit {
            id,
            report,
            revision,
            evidence,
            json,
        } => managed_cli::cmd_submit(id, report, revision, evidence, json),
        Commands::Accept {
            id,
            check,
            target,
            evidence,
            submission,
            attempt,
            repin,
            json,
        } => managed_cli::cmd_accept(
            id, check, target, evidence, submission, attempt, repin, json,
        ),
        Commands::Assess {
            id,
            target,
            deployed,
            json,
        } => managed_cli::cmd_assess(id, target, deployed, json),
        Commands::Order { id, position } => cmd_order(id, position),
        Commands::Sync => cmd_sync(),
        Commands::Abandon { id } => cmd_abandon(id),
        Commands::Handoff { command } => match command {
            HandoffCommands::Seal { id, json } => cmd_handoff_seal(id, json),
            HandoffCommands::Attach { id } => cmd_handoff_attach(id),
        },
        Commands::Federation { command } => match command {
            FederationCommands::Init => cmd_federation_init(),
            FederationCommands::Status { json } => cmd_federation_status(json),
            FederationCommands::Fork { reason } => cmd_federation_fork(reason),
        },
        Commands::Relate {
            local_id,
            kind,
            to,
            hint,
        } => cmd_relate(local_id, kind, to, hint),
        Commands::Unrelate { local_id, kind, to } => cmd_unrelate(local_id, kind, to),
        Commands::Relations {
            local_id,
            resolve,
            check,
            json,
        } => cmd_relations(local_id, resolve, check, json),
        Commands::Block { id, blocker_id } => cmd_block(id, blocker_id),
        Commands::Unblock { id, blocker_id } => cmd_unblock(id, blocker_id),
        Commands::List {
            status,
            issue_type,
            track,
            json,
        } => cmd_list(status, issue_type, track, json),
        Commands::Show {
            id,
            report,
            submission,
            json,
        } => cmd_show(id, report, submission, json),
        Commands::Locate { id, json } => cmd_locate(id, json),
        Commands::Update {
            id,
            title,
            description,
            status,
            issue_type,
            track,
            source,
            prompt,
            dispatch,
            json,
        } => cmd_update(UpdateRequest {
            id,
            title,
            description,
            status,
            issue_type,
            track,
            source,
            prompt,
            dispatch,
            json,
        }),
        Commands::Delete { id } => cmd_delete(id),
        Commands::Context { max_tokens, json } => cmd_context(max_tokens, json),
        Commands::Dream {
            spark,
            description,
            track,
            source,
        } => cmd_dream(spark, description, track, source),
        Commands::Lint { json } => cmd_lint(json),
        Commands::Reconcile {
            fix,
            write_drift,
            dream_age_days,
            json,
            only,
        } => cmd_reconcile(fix, write_drift, dream_age_days, json, &only),
    }
}

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use manna_core::liveness::{all_gone, peers_bound_to_claim};
    use std::sync::Mutex;
    use tempfile::TempDir;

    // Mutex to serialize tests that modify MANNA_SESSION_ID env var
    static ENV_MUTEX: Mutex<()> = Mutex::new(());

    fn session(id: &str) -> SessionIdentity {
        SessionIdentity::from_token(id, &format!("{}-0123456789abcdef0123456789abcdef", id))
            .unwrap()
    }

    fn setup_store() -> (TempDir, MannaStore) {
        let temp_dir = TempDir::new().unwrap();
        let store = MannaStore::new(temp_dir.path());
        store.init().unwrap();
        (temp_dir, store)
    }

    #[test]
    fn doc_reference_file_allowlist_is_document_only() {
        for document in [
            "handoff.md",
            "notes.TXT",
            "config.yaml",
            "config.YML",
            "state.json",
            "lessons.JSONL",
            "legacy.source",
        ] {
            assert!(
                is_doc_reference_file(Path::new(document)),
                "expected document extension: {document}"
            );
        }
        for artifact in [
            "object.o",
            "source.rs",
            "archive.zip",
            "screenshot.png",
            "README",
        ] {
            assert!(
                !is_doc_reference_file(Path::new(artifact)),
                "unexpected document extension: {artifact}"
            );
        }
    }

    #[test]
    fn doc_reference_scan_prunes_large_build_artifact_subtree() {
        let temp = TempDir::new().unwrap();
        let dev = temp.path().join(".dev");
        let report = dev.join("reports").join("receipt.md");
        std::fs::create_dir_all(report.parent().unwrap()).unwrap();
        std::fs::write(&report, "receipt for mn-a1b2c3\n").unwrap();

        // A source/build artifact outside a named build root is still ignored
        // by extension, even though the old scanner would read the embedded ID.
        std::fs::write(dev.join("artifact.o"), "mn-b2c3d4\n").unwrap();

        // Model the expensive .dev shape: a large DerivedData subtree with
        // many small artifacts plus document-looking build metadata. Pruning
        // the root must make every descendant irrelevant to doc_reference.
        let products = dev.join("DerivedData-App").join("Build").join("Products");
        std::fs::create_dir_all(&products).unwrap();
        for index in 0..256 {
            std::fs::write(
                products.join(format!("artifact-{index}.o")),
                "binary payload mentions mn-c3d4e5\n",
            )
            .unwrap();
        }
        std::fs::write(
            products.join("metadata.json"),
            "{\"issue\":\"mn-d4e5f6\"}\n",
        )
        .unwrap();
        let toolchains = dev.join("toolchains").join("swift");
        std::fs::create_dir_all(&toolchains).unwrap();
        std::fs::write(
            toolchains.join("manifest.json"),
            "{\"issue\":\"mn-e5f6a7\"}\n",
        )
        .unwrap();

        let mut refs = Vec::new();
        scan_dir_for_ids(&dev, &mut refs);
        assert_eq!(refs, vec![(report, 1, "mn-a1b2c3".to_string())]);
    }

    #[test]
    fn test_session_identity_fails_closed_without_pins() {
        let _lock = ENV_MUTEX.lock().unwrap();
        let runtime_variables = [
            "CODEX_THREAD_ID",
            "DROID_SESSION_ID",
            "FACTORY_SESSION_ID",
            "CURSOR_SESSION_ID",
            "AMP_THREAD_ID",
            "AMP_CURRENT_THREAD_ID",
            "CLAUDE_THREAD_ID",
            "CLAUDE_SESSION_ID",
            "CLAUDE_AGENT_ID",
            "CLAUDE_CODE_SESSION_ID",
            "OPENCODE_SESSION_ID",
        ];
        let saved = runtime_variables.map(|name| (name, std::env::var(name).ok()));
        let saved_operator = std::env::var("MANNA_OPERATOR").ok();
        std::env::remove_var("MANNA_SESSION_ID");
        std::env::remove_var("MANNA_SESSION_TOKEN");
        for variable in runtime_variables {
            std::env::remove_var(variable);
        }
        // The test process may hold a terminal; the opt-out keeps this the
        // no-identity path rather than the operator's.
        std::env::set_var("MANNA_OPERATOR", "0");
        assert!(get_session_identity().is_err());
        match saved_operator {
            Some(value) => std::env::set_var("MANNA_OPERATOR", value),
            None => std::env::remove_var("MANNA_OPERATOR"),
        }
        for (variable, value) in saved {
            if let Some(value) = value {
                std::env::set_var(variable, value);
            }
        }
    }

    #[test]
    fn test_session_identity_from_env() {
        let _lock = ENV_MUTEX.lock().unwrap();
        std::env::set_var("MANNA_SESSION_ID", "ses_test_123");
        std::env::set_var(
            "MANNA_SESSION_TOKEN",
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        );
        let session = get_session_identity().unwrap();
        assert_eq!(session.id(), "ses_test_123");
        std::env::remove_var("MANNA_SESSION_ID");
        std::env::remove_var("MANNA_SESSION_TOKEN");
    }

    fn coord_peer(
        agent_id: &str,
        status: &str,
        manna_session: Option<&str>,
        manna_proof: Option<&str>,
    ) -> CoordPeer {
        CoordPeer {
            agent_id: agent_id.to_string(),
            status: status.to_string(),
            manna_session: manna_session.map(str::to_string),
            manna_proof: manna_proof.map(str::to_string),
        }
    }

    /// An in_progress row claimed by `claimed_by` under `proof`, as the board
    /// stores it (label public, proof a digest).
    fn claimed_row(id: &str, claimed_by: &str, proof: &str) -> Issue {
        let mut issue = Issue::new(id.to_string(), format!("claimed by {}", claimed_by)).unwrap();
        issue.status = IssueStatus::InProgress;
        issue.claimed_by = Some(claimed_by.to_string());
        issue.claimed_at = Some(Utc::now());
        issue.claim_token_hash = Some(proof.to_string());
        issue
    }

    #[test]
    fn claimant_is_matched_by_binding_never_by_respelling_the_label() {
        // The record coord keeps for a hook-pinned Claude session: the agent
        // id is `session-` plus twelve hex of the session uuid, and the
        // binding is what `manna identity` said in that session's own shell.
        let peers = vec![
            coord_peer(
                "session-31022d9c53c9",
                "active",
                Some("claude-31022d9c53c942eb"),
                Some("sha256:live"),
            ),
            coord_peer("codex-aaaaaaaa11114222", "active", None, None),
            coord_peer("session-019d79125a477c01", "dead", None, None),
        ];
        let row = claimed_row("mn-bind01", "claude-31022d9c53c942eb", "sha256:live");
        let bound = peers_bound_to_claim(
            &peers,
            "claude-31022d9c53c942eb",
            row.claim_token_hash.as_deref(),
        );
        assert_eq!(bound.len(), 1);
        assert_eq!(bound[0].peer.agent_id, "session-31022d9c53c9");
        assert_eq!(bound[0].binding.describe(), "bound by claim proof");
        // Thread-derived identities spell one label in both tools.
        assert_eq!(
            peers_bound_to_claim(&peers, "codex-aaaaaaaa11114222", None)[0]
                .peer
                .status,
            "active"
        );
        // A raw session uuid is no longer respelled into `session-<16 hex>`:
        // that derivation named nothing coord uses. The record is unbound, so
        // the claim is inconclusive, not dead.
        let bound = peers_bound_to_claim(&peers, "019d7912-5a47-7c01-b9ae-90ac2060a27e", None);
        assert!(bound.is_empty());
        assert!(!all_gone(&bound));
    }

    #[test]
    fn test_parse_status_valid() {
        assert_eq!(parse_status("open").unwrap(), IssueStatus::Open);
        assert_eq!(
            parse_status("in_progress").unwrap(),
            IssueStatus::InProgress
        );
        assert_eq!(parse_status("blocked").unwrap(), IssueStatus::Blocked);
        assert_eq!(parse_status("done").unwrap(), IssueStatus::Done);
        // Case insensitive
        assert_eq!(parse_status("OPEN").unwrap(), IssueStatus::Open);
        assert_eq!(
            parse_status("In_Progress").unwrap(),
            IssueStatus::InProgress
        );
    }

    #[test]
    fn test_parse_status_invalid() {
        let result = parse_status("invalid");
        assert!(result.is_err());
        assert!(result.unwrap_err().contains("Invalid status"));
    }

    #[test]
    fn test_error_to_exit_code_user_errors() {
        assert_eq!(
            error_to_exit_code(&MannaError::IssueNotFound("x".to_string())),
            EXIT_USER_ERROR
        );
        assert_eq!(
            error_to_exit_code(&MannaError::IssueAlreadyExists("x".to_string())),
            EXIT_USER_ERROR
        );
        assert_eq!(
            error_to_exit_code(&MannaError::InvalidId("x".to_string())),
            EXIT_USER_ERROR
        );
        assert_eq!(
            error_to_exit_code(&MannaError::NotInitialized),
            EXIT_USER_ERROR
        );
    }

    #[test]
    fn test_error_to_exit_code_system_errors() {
        assert_eq!(
            error_to_exit_code(&MannaError::LockFailed("x".to_string())),
            EXIT_SYSTEM_ERROR
        );
    }

    #[test]
    fn test_find_issue_found() {
        let issues = [
            Issue::new("mn-abc123".to_string(), "Test 1".to_string()).unwrap(),
            Issue::new("mn-def456".to_string(), "Test 2".to_string()).unwrap(),
        ];

        let found = find_issue(&issues, "mn-def456");
        assert_eq!(found.id, "mn-def456");
        assert_eq!(found.title, "Test 2");
    }

    #[test]
    fn test_issue_summary_serialization() {
        let summary = IssueSummary {
            id: "mn-abc123".to_string(),
            title: "Test".to_string(),
            status: IssueStatus::Open,
            claimed_by: None,
            issue_type: IssueType::Item,
            track: None,
            updated: "2026-07-27 (7d ago)".to_string(),
            gate: None,
            dispatch: None,
            dispatch_resolved: None,
        };

        let yaml = serde_yaml::to_string(&summary).unwrap();
        assert!(yaml.contains("id: mn-abc123"));
        assert!(yaml.contains("title: Test"));
        assert!(yaml.contains("status: open"));
        // claimed_by should be skipped when None
        assert!(!yaml.contains("claimed_by"));
        // default type and absent track are skipped: v1 output shape unchanged
        assert!(!yaml.contains("type"));
        assert!(!yaml.contains("track"));
        assert!(!yaml.contains("dispatch"));
    }

    #[test]
    fn test_issue_summary_with_claimed_by() {
        let summary = IssueSummary {
            id: "mn-abc123".to_string(),
            title: "Test".to_string(),
            status: IssueStatus::InProgress,
            claimed_by: Some("ses_123".to_string()),
            issue_type: IssueType::Item,
            track: None,
            updated: "2026-07-27 (7d ago)".to_string(),
            gate: None,
            dispatch: None,
            dispatch_resolved: None,
        };

        let yaml = serde_yaml::to_string(&summary).unwrap();
        assert!(yaml.contains("claimed_by: ses_123"));
    }

    #[test]
    fn test_issue_summary_with_type_and_track() {
        let summary = IssueSummary {
            id: "mn-abc123".to_string(),
            title: "Test".to_string(),
            status: IssueStatus::Open,
            claimed_by: None,
            issue_type: IssueType::Dream,
            track: Some("mn-def456".to_string()),
            updated: "2026-07-27 (7d ago)".to_string(),
            gate: Some(DREAM_INERT_MARKER.to_string()),
            dispatch: None,
            dispatch_resolved: None,
        };

        let yaml = serde_yaml::to_string(&summary).unwrap();
        assert!(yaml.contains("type: dream"));
        assert!(yaml.contains("track: mn-def456"));
        assert!(yaml.contains("not claimable"));
    }

    #[test]
    fn test_parse_issue_type_valid() {
        assert_eq!(parse_issue_type("track").unwrap(), IssueType::Track);
        assert_eq!(parse_issue_type("item").unwrap(), IssueType::Item);
        assert_eq!(parse_issue_type("dream").unwrap(), IssueType::Dream);
        // Case insensitive, matching parse_status
        assert_eq!(parse_issue_type("Track").unwrap(), IssueType::Track);
    }

    #[test]
    fn test_parse_issue_type_invalid() {
        let result = parse_issue_type("epic");
        assert!(result.is_err());
        assert!(result.unwrap_err().contains("Invalid type"));
    }

    #[test]
    fn test_validate_track_target() {
        let mut track = Issue::new("mn-aaa111".to_string(), "Track".to_string()).unwrap();
        track.issue_type = IssueType::Track;
        let item = Issue::new("mn-bbb222".to_string(), "Item".to_string()).unwrap();
        let issues = vec![track, item];

        assert!(validate_track_target(&issues, "mn-aaa111").is_ok());
        assert!(validate_track_target(&issues, "mn-404404")
            .unwrap_err()
            .contains("not found"));
        assert!(validate_track_target(&issues, "mn-bbb222")
            .unwrap_err()
            .contains("not a track"));
    }

    /// Seven days and change back: far enough from both day boundaries that
    /// the rendered age is `7d ago` no matter what hour the suite runs at.
    ///
    /// Read once per test and passed everywhere, never re-read: two calls to
    /// `now()` straddling UTC midnight would build a row on one date and
    /// expect the other, which is a test that fails once a year for no reason.
    fn seven_days_ago() -> chrono::DateTime<Utc> {
        Utc::now() - chrono::Duration::days(7) - chrono::Duration::hours(1)
    }

    fn aged_row(id: &str, title: &str, when: chrono::DateTime<Utc>) -> Issue {
        let mut issue = Issue::new(id.to_string(), title.to_string()).unwrap();
        issue.created_at = when;
        issue.updated_at = when;
        issue
    }

    fn aged_stamp(when: chrono::DateTime<Utc>) -> String {
        format!("{} (7d ago)", when.format("%Y-%m-%d"))
    }

    #[test]
    fn test_build_context_zero_tracks_byte_stable() {
        // A board with no track rows must render the v1 by-status format
        // exactly — pinned here byte for byte, now including the age every row
        // carries so a stale row cannot read as current work.
        let when = seven_days_ago();
        let open = aged_row("mn-aaa111", "Open item", when);
        let mut working = aged_row("mn-bbb222", "Working item", when);
        working.claimed_by = Some("ses_x".to_string());
        working.status = IssueStatus::InProgress;
        let mut blocked = aged_row("mn-ccc333", "Blocked item", when);
        blocked.blocked_by.push("mn-aaa111".to_string());
        blocked.status = IssueStatus::Blocked;
        let mut finished = aged_row("mn-ddd444", "Done item", when);
        finished.status = IssueStatus::Done;

        let context = build_context(&[open, working, blocked, finished]);
        let stamp = aged_stamp(when);
        assert_eq!(
            context,
            format!(
                "# Manna Context\n\n\
                 ## Open Issues (1)\n\
                 - mn-aaa111: Open item [open] updated {stamp}\n\n\
                 ## In Progress Issues (1)\n\
                 - mn-bbb222: Working item [in_progress, claimed by ses_x] updated {stamp}\n\n\
                 ## Blocked Issues (1)\n\
                 - mn-ccc333: Blocked item [blocked by: mn-aaa111] updated {stamp}\n"
            )
        );
    }

    #[test]
    fn test_build_context_track_tree() {
        let when = seven_days_ago();
        let mut track = aged_row("mn-aaa111", "Harness", when);
        track.issue_type = IssueType::Track;
        let mut on_track = aged_row("mn-bbb222", "Tracked item", when);
        on_track.track = Some("mn-aaa111".to_string());
        let mut claimed = aged_row("mn-ccc333", "Claimed item", when);
        claimed.track = Some("mn-aaa111".to_string());
        claimed.claimed_by = Some("ses_x".to_string());
        claimed.status = IssueStatus::InProgress;
        let mut done_on_track = aged_row("mn-ddd444", "Done item", when);
        done_on_track.track = Some("mn-aaa111".to_string());
        done_on_track.status = IssueStatus::Done;
        let loose = aged_row("mn-eee555", "Loose item", when);
        let mut dangling = aged_row("mn-fff666", "Dangling item", when);
        dangling.track = Some("mn-404404".to_string());
        let mut spark = aged_row("mn-abc123", "Spark", when);
        spark.issue_type = IssueType::Dream;

        let context = build_context(&[
            track,
            on_track,
            claimed,
            done_on_track,
            loose,
            dangling,
            spark,
        ]);
        let stamp = aged_stamp(when);

        assert!(context.contains("## Harness (mn-aaa111)\n"));
        assert!(context.contains(&format!(
            "- mn-bbb222: Tracked item [open] updated {stamp}\n"
        )));
        assert!(context.contains(&format!(
            "- mn-ccc333: Claimed item [in_progress, claimed by ses_x] updated {stamp}\n"
        )));
        // Done still excluded
        assert!(!context.contains("mn-ddd444"));
        // Trackless and dangling-edge items both land under Untracked
        assert!(context.contains("## Untracked\n"));
        assert!(context.contains(&format!("- mn-eee555: Loose item [open] updated {stamp}\n")));
        assert!(context.contains(&format!(
            "- mn-fff666: Dangling item [open] updated {stamp}\n"
        )));
        assert!(context.contains("## Dreams\nDreams are parked sparks"));
        assert!(context.contains(&format!(
            "- mn-abc123: Spark [open] updated {} {}\n",
            stamp, DREAM_INERT_MARKER
        )));
        // v1 by-status sections replaced by the tree
        assert!(!context.contains("## Open Issues"));
        // Ordering: track section, then Untracked, then Dreams
        let track_pos = context.find("## Harness").unwrap();
        let untracked_pos = context.find("## Untracked").unwrap();
        let dreams_pos = context.find("## Dreams").unwrap();
        assert!(track_pos < untracked_pos && untracked_pos < dreams_pos);
    }

    #[test]
    fn test_build_context_zero_tracks_marks_dreams() {
        // The trackless render (the global dream inbox above all) has no
        // Dreams section, so the marker on the row is what carries the gate.
        let when = seven_days_ago();
        let item = aged_row("mn-aaa111", "Open item", when);
        let mut spark = aged_row("mn-abc123", "Spark", when);
        spark.issue_type = IssueType::Dream;

        let context = build_context(&[item, spark]);
        let stamp = aged_stamp(when);

        assert!(context.contains(&format!("- mn-aaa111: Open item [open] updated {stamp}\n")));
        assert!(context.contains(&format!(
            "- mn-abc123: Spark [open] updated {} {}\n",
            stamp, DREAM_INERT_MARKER
        )));
        assert!(context.contains("Dreams are parked sparks"));
        assert!(!context.contains("## Dreams"));
    }

    #[test]
    fn test_conversion_authorization_lines() {
        let promoted =
            conversion_authorization("mn-abc123", IssueType::Dream, IssueType::Item).unwrap();
        assert!(promoted.contains("AUTHORIZED"));
        assert!(promoted.contains("now claimable work"));
        assert!(promoted.contains("agent-do manna claim mn-abc123"));

        let parked =
            conversion_authorization("mn-abc123", IssueType::Item, IssueType::Dream).unwrap();
        assert!(parked.contains("PARKED"));
        assert!(parked.contains("no longer claimable"));
        assert!(parked.contains("--type item"));

        // Non-crossing changes stay silent: the line marks the boundary, not
        // every edit.
        assert!(conversion_authorization("mn-abc123", IssueType::Item, IssueType::Item).is_none());
        assert!(conversion_authorization("mn-abc123", IssueType::Item, IssueType::Track).is_none());
        assert!(
            conversion_authorization("mn-abc123", IssueType::Dream, IssueType::Dream).is_none()
        );
    }

    #[test]
    fn test_build_context_track_tree_skips_empty_optional_sections() {
        let mut track = Issue::new("mn-aaa111".to_string(), "Harness".to_string()).unwrap();
        track.issue_type = IssueType::Track;
        let mut on_track = Issue::new("mn-bbb222".to_string(), "Tracked item".to_string()).unwrap();
        on_track.track = Some("mn-aaa111".to_string());

        let context = build_context(&[track, on_track]);
        assert!(context.contains("## Harness (mn-aaa111)\n"));
        assert!(!context.contains("## Untracked"));
        assert!(!context.contains("## Dreams"));
    }

    #[test]
    fn test_drift_report_shape() {
        let report = DriftReport {
            generated_at: "2026-07-21T00:00:00Z".to_string(),
            session: None,
            findings: vec![Finding {
                kind: FindingKind::StaleDream,
                issue_id: Some("mn-abc123".to_string()),
                detail: "open dream older than 14 days".to_string(),
                evidence: None,
                proposed_fix: Some("promote or close".to_string()),
            }],
        };

        let yaml = serde_yaml::to_string(&report).unwrap();
        assert!(yaml.contains("generated_at: "));
        // Pinned contract: session is null when no session id is pinned
        assert!(yaml.contains("session: null"));
        assert!(yaml.contains("kind: stale_dream"));
        assert!(yaml.contains("issue_id: mn-abc123"));
        assert!(yaml.contains("proposed_fix: promote or close"));
        assert!(!yaml.contains("evidence"));
    }

    #[test]
    fn test_success_response_serialization() {
        let response = SuccessResponse {
            success: true,
            data: InitData {
                initialized: true,
                path: ".manna".to_string(),
                workflow: "strict".to_string(),
                workflow_version: Some(2),
                handoff_path: Some(".handoff".to_string()),
                git_tracked: true,
                gitignore_updated: false,
                recovered_transactions: 0,
                upgraded_items: 0,
                restored_config: false,
                federation_path: ".manna/federation.yaml".to_string(),
                board_id: "mb-11111111111111111111111111111111".to_string(),
                federation_created: true,
            },
        };

        let yaml = serde_yaml::to_string(&response).unwrap();
        assert!(yaml.contains("success: true"));
        assert!(yaml.contains("initialized: true"));
        assert!(yaml.contains("path: .manna"));
        assert!(yaml.contains("federation_path: .manna/federation.yaml"));
        assert!(yaml.contains("board_id: mb-11111111111111111111111111111111"));
    }

    #[test]
    fn test_error_response_serialization() {
        let response = ErrorResponse {
            success: false,
            error: "Test error".to_string(),
        };

        let yaml = serde_yaml::to_string(&response).unwrap();
        assert!(yaml.contains("success: false"));
        assert!(yaml.contains("error: Test error"));
    }

    // Integration tests using temp directory
    #[test]
    fn test_store_init_and_load() {
        let (_temp_dir, store) = setup_store();

        assert!(store.is_initialized());
        let issues = store.load_issues().unwrap();
        assert!(issues.is_empty());
    }

    #[test]
    fn test_create_and_retrieve_issue() {
        let (_temp_dir, store) = setup_store();

        let issue = Issue::new("mn-test01".to_string(), "Test Issue".to_string()).unwrap();
        store.append_issue(&issue).unwrap();

        let issues = store.load_issues().unwrap();
        assert_eq!(issues.len(), 1);
        assert_eq!(issues[0].id, "mn-test01");
        assert_eq!(issues[0].title, "Test Issue");
    }

    #[test]
    fn test_claim_and_release_workflow() {
        let (_temp_dir, store) = setup_store();

        let issue = Issue::new("mn-claim1".to_string(), "Claim Test".to_string()).unwrap();
        store.append_issue(&issue).unwrap();

        // Claim
        store
            .claim_issue("mn-claim1", &session("ses_test"))
            .unwrap();

        let issues = store.load_issues().unwrap();
        assert_eq!(issues[0].status, IssueStatus::InProgress);
        assert_eq!(issues[0].claimed_by, Some("ses_test".to_string()));

        // Release
        store
            .release_issue("mn-claim1", &session("ses_test"))
            .unwrap();

        let issues = store.load_issues().unwrap();
        assert_eq!(issues[0].status, IssueStatus::Open);
        assert!(issues[0].claimed_by.is_none());
    }

    #[test]
    fn test_complete_workflow() {
        let (_temp_dir, store) = setup_store();

        let issue = Issue::new("mn-done01".to_string(), "Complete Test".to_string()).unwrap();
        store.append_issue(&issue).unwrap();

        store
            .claim_issue("mn-done01", &session("ses_test"))
            .unwrap();
        store
            .complete_issue("mn-done01", &session("ses_test"))
            .unwrap();

        let issues = store.load_issues().unwrap();
        assert_eq!(issues[0].status, IssueStatus::Done);
    }

    #[test]
    fn test_block_workflow() {
        let (_temp_dir, store) = setup_store();

        let blocker = Issue::new("mn-block1".to_string(), "Blocker".to_string()).unwrap();
        store.append_issue(&blocker).unwrap();

        let issue = Issue::new("mn-block2".to_string(), "Blocked Issue".to_string()).unwrap();
        store.append_issue(&issue).unwrap();

        store
            .add_blocker("mn-block2", "mn-block1", &session("ses_test"))
            .unwrap();

        let issues = store.load_issues().unwrap();
        let blocked_issue = issues.iter().find(|i| i.id == "mn-block2").unwrap();
        assert_eq!(blocked_issue.status, IssueStatus::Blocked);
        assert!(blocked_issue.blocked_by.contains(&"mn-block1".to_string()));
    }

    #[test]
    fn test_unblock_workflow() {
        let (_temp_dir, store) = setup_store();

        let blocker = Issue::new("mn-unblk1".to_string(), "Blocker".to_string()).unwrap();
        store.append_issue(&blocker).unwrap();

        let mut issue = Issue::new("mn-unblk2".to_string(), "Blocked".to_string()).unwrap();
        issue.add_blocker("mn-unblk1".to_string());
        store.append_issue(&issue).unwrap();

        store
            .remove_blocker("mn-unblk2", "mn-unblk1", &session("ses_test"))
            .unwrap();

        let issues = store.load_issues().unwrap();
        let unblocked = issues.iter().find(|i| i.id == "mn-unblk2").unwrap();
        assert_eq!(unblocked.status, IssueStatus::Open);
        assert!(unblocked.blocked_by.is_empty());
    }

    #[test]
    fn test_context_generation() {
        let issues = [
            Issue::new("mn-ctx001".to_string(), "Open Issue".to_string()).unwrap(),
            {
                let mut i = Issue::new("mn-ctx002".to_string(), "In Progress".to_string()).unwrap();
                i.claim(&session("ses_test")).unwrap();
                i
            },
            {
                let mut i =
                    Issue::new("mn-ctx003".to_string(), "Blocked Issue".to_string()).unwrap();
                i.add_blocker("mn-ctx001".to_string());
                i
            },
        ];

        // Verify structure
        let open: Vec<_> = issues
            .iter()
            .filter(|i| i.status == IssueStatus::Open)
            .collect();
        let in_progress: Vec<_> = issues
            .iter()
            .filter(|i| i.status == IssueStatus::InProgress)
            .collect();
        let blocked: Vec<_> = issues
            .iter()
            .filter(|i| i.status == IssueStatus::Blocked)
            .collect();

        assert_eq!(open.len(), 1);
        assert_eq!(in_progress.len(), 1);
        assert_eq!(blocked.len(), 1);
    }

    #[test]
    fn test_list_filtering() {
        let issues = [
            Issue::new("mn-flt001".to_string(), "Open 1".to_string()).unwrap(),
            Issue::new("mn-flt002".to_string(), "Open 2".to_string()).unwrap(),
            {
                let mut i = Issue::new("mn-flt003".to_string(), "Done".to_string()).unwrap();
                i.claim(&session("ses")).unwrap();
                i.complete(&session("ses")).unwrap();
                i
            },
        ];

        let open_only: Vec<_> = issues
            .iter()
            .filter(|i| i.status == IssueStatus::Open)
            .collect();
        assert_eq!(open_only.len(), 2);

        let done_only: Vec<_> = issues
            .iter()
            .filter(|i| i.status == IssueStatus::Done)
            .collect();
        assert_eq!(done_only.len(), 1);
    }

    // ── prompt pairing ──────────────────────────────────────────────────

    fn issue_with_prompt(id: &str, prompt: &Path) -> Issue {
        let mut i = Issue::new(id.to_string(), "Prompted".to_string()).unwrap();
        i.prompt = Some(prompt.to_string_lossy().into_owned());
        i
    }

    fn done_issue(mut issue: Issue) -> Issue {
        issue.claim(&session("ses_x")).unwrap();
        issue.complete(&session("ses_x")).unwrap();
        issue
    }

    #[test]
    fn test_lint_prompt_files() {
        let temp = TempDir::new().unwrap();
        let real = temp.path().join("real.md");
        std::fs::write(&real, "work order").unwrap();

        let good = issue_with_prompt("mn-aaa111", &real);
        let missing = issue_with_prompt("mn-bbb222", &temp.path().join("gone.md"));
        let done_missing = done_issue(issue_with_prompt("mn-ccc333", &temp.path().join("gone.md")));
        let pointerless = Issue::new("mn-ddd444".to_string(), "Plain".to_string()).unwrap();

        let findings = lint_prompt_files(&[good, missing, done_missing, pointerless]);
        assert_eq!(findings.len(), 1);
        assert_eq!(findings[0].issue_id, "mn-bbb222");
        assert_eq!(findings[0].rule, "prompt_file");
        assert!(findings[0].detail.contains("gone.md"));
    }

    #[test]
    fn test_check_prompt_pairing_forward() {
        let temp = TempDir::new().unwrap();
        let paired = temp.path().join("paired.md");
        std::fs::write(&paired, "# order for mn-aaa111 and mn-eee555\n").unwrap();
        let unpaired = temp.path().join("unpaired.md");
        std::fs::write(&unpaired, "# no ids here\n").unwrap();

        let good = issue_with_prompt("mn-aaa111", &paired);
        let bad = issue_with_prompt("mn-bbb222", &unpaired);
        // Missing file stays lint's job; done issues are exempt.
        let ghost = issue_with_prompt("mn-ccc333", &temp.path().join("gone.md"));
        let done_bad = done_issue(issue_with_prompt("mn-ddd444", &unpaired));
        // The interim description pointer feeds the same check.
        let mut desc = Issue::new("mn-eee555".to_string(), "Interim".to_string()).unwrap();
        desc.description = Some(format!("PROMPT: {}\nbody", paired.display()));

        let findings = check_prompt_pairing_forward(&[good, bad, ghost, done_bad, desc]);
        assert_eq!(findings.len(), 1);
        assert_eq!(findings[0].kind, FindingKind::PromptPairing);
        assert_eq!(findings[0].issue_id.as_deref(), Some("mn-bbb222"));
        assert!(findings[0].detail.contains("unpaired.md"));
    }

    #[test]
    fn test_check_prompt_pairing_reverse() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().join("session-prompts");
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(
            dir.join("lane-a.md"),
            "Claim first: `agent-do manna claim mn-aaa111`\n",
        )
        .unwrap();
        std::fs::write(
            dir.join("lane-b.md"),
            "Claim: MANNA_SESSION_ID=lane agent-do manna claim mn-bbb222\n\
             foreign claim: agent-do manna claim mn-f0f0f0\n\
             done claim: agent-do manna claim mn-ddd444\n\
             bare mention of mn-ccc333 as data\n",
        )
        .unwrap();
        // Non-markdown files are not staged prompts.
        std::fs::write(dir.join("notes.txt"), "agent-do manna claim mn-eee555\n").unwrap();

        let pointed = issue_with_prompt("mn-aaa111", &dir.join("lane-a.md"));
        let pointerless = Issue::new("mn-bbb222".to_string(), "No pointer".to_string()).unwrap();
        // Bare mentions are data, not pairing promises: no pointer required.
        let mentioned = Issue::new("mn-ccc333".to_string(), "Only mentioned".to_string()).unwrap();
        let done = done_issue(Issue::new("mn-ddd444".to_string(), "Done".to_string()).unwrap());
        let in_txt = Issue::new("mn-eee555".to_string(), "Claimed in .txt".to_string()).unwrap();

        let findings =
            check_prompt_pairing_reverse(&[pointed, pointerless, mentioned, done, in_txt], &dir);
        assert_eq!(findings.len(), 1);
        assert_eq!(findings[0].kind, FindingKind::PromptPairing);
        assert_eq!(findings[0].issue_id.as_deref(), Some("mn-bbb222"));
        assert!(findings[0].detail.contains("no prompt pointer"));
        assert!(findings[0]
            .evidence
            .as_deref()
            .unwrap()
            .contains("lane-b.md"));
    }

    #[test]
    fn test_check_prompt_pairing_reverse_mismatch_and_canonicalize() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().join("session-prompts");
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("lane-a.md"), "agent-do manna claim mn-aaa111\n").unwrap();
        let elsewhere = temp.path().join("elsewhere.md");
        std::fs::write(&elsewhere, "mn-aaa111\n").unwrap();

        // Pointer at a different file than the one referencing the issue.
        let mispointed = issue_with_prompt("mn-aaa111", &elsewhere);
        let findings = check_prompt_pairing_reverse(&[mispointed], &dir);
        assert_eq!(findings.len(), 1);
        assert!(findings[0].detail.contains("does not resolve"));

        // An unnormalized pointer to the same file pairs via canonicalize.
        let dotted = temp
            .path()
            .join("session-prompts")
            .join("..")
            .join("session-prompts")
            .join("lane-a.md");
        let normalized = issue_with_prompt("mn-aaa111", &dotted);
        assert!(check_prompt_pairing_reverse(&[normalized], &dir).is_empty());
    }

    #[test]
    fn test_check_prompt_pairing_reverse_missing_dir_is_empty_scan() {
        let temp = TempDir::new().unwrap();
        let issue = Issue::new("mn-aaa111".to_string(), "Any".to_string()).unwrap();
        let findings = check_prompt_pairing_reverse(&[issue], &temp.path().join("absent"));
        assert!(findings.is_empty());
    }

    #[test]
    fn generic_markdown_claim_is_detected_as_shadow_workflow() {
        let temp = TempDir::new().unwrap();
        std::fs::create_dir(temp.path().join(HANDOFF_DIR)).unwrap();
        std::fs::write(
            temp.path().join("innocent-notes.md"),
            "Pick this up with `agent-do manna claim mn-abc123`.\n",
        )
        .unwrap();
        let issue = Issue::new("mn-abc123".to_string(), "Live work".to_string()).unwrap();
        let findings = check_workflow_sprawl(temp.path(), &[issue], &WorkflowConfig::default());
        assert!(findings.iter().any(|finding| {
            finding.issue_id.as_deref() == Some("mn-abc123")
                && finding
                    .evidence
                    .as_deref()
                    .is_some_and(|path| path.ends_with("innocent-notes.md"))
        }));
    }

    #[test]
    fn workflow_sprawl_prunes_generated_artifact_directories() {
        let project = TempDir::new().unwrap();
        std::fs::create_dir(project.path().join(HANDOFF_DIR)).unwrap();
        let generated_roots = [
            project.path().join(".dev/DerivedData-App/Build"),
            project.path().join(".dev/toolchains/swift"),
            project.path().join(".dev/worktrees/install-lane"),
        ];
        for root in generated_roots {
            std::fs::create_dir_all(&root).unwrap();
            std::fs::write(
                root.join("looks-like-a-handoff.md"),
                "agent-do manna claim mn-abc123\n",
            )
            .unwrap();
        }

        let issue = Issue::new("mn-abc123".to_string(), "Live work".to_string()).unwrap();
        let findings = check_workflow_sprawl(project.path(), &[issue], &WorkflowConfig::default());
        assert!(findings.is_empty());
    }

    #[test]
    #[cfg(unix)]
    fn neutral_external_symlink_directory_is_skipped() {
        use std::os::unix::fs::symlink;

        let project = TempDir::new().unwrap();
        let outside = TempDir::new().unwrap();
        std::fs::write(
            outside.path().join("work.md"),
            "agent-do manna claim mn-abc123\n",
        )
        .unwrap();
        // A pnpm store, a CocoaPods plugin link, a OneDrive alias: none of
        // them is a work-order surface, and none may hold a board's claims.
        symlink(outside.path(), project.path().join("node_modules")).unwrap();
        symlink(outside.path(), project.path().join("notes")).unwrap();
        let issue = Issue::new("mn-abc123".to_string(), "Live work".to_string()).unwrap();
        let findings = check_workflow_sprawl(project.path(), &[issue], &WorkflowConfig::default());
        assert!(findings.is_empty(), "{:?}", findings);
    }

    #[test]
    #[cfg(unix)]
    fn neutral_internal_symlink_directory_is_not_followed() {
        use std::os::unix::fs::symlink;

        let project = TempDir::new().unwrap();
        std::fs::create_dir(project.path().join(HANDOFF_DIR)).unwrap();
        // The real target sits under a pruned build directory. An alias to it
        // is not followed: the walk sees files by their real path or not at all.
        let hidden = project.path().join("target");
        std::fs::create_dir(&hidden).unwrap();
        std::fs::write(hidden.join("work.md"), "agent-do manna claim mn-abc123\n").unwrap();
        symlink(&hidden, project.path().join("notes")).unwrap();
        let issue = Issue::new("mn-abc123".to_string(), "Live work".to_string()).unwrap();
        let findings = check_workflow_sprawl(project.path(), &[issue], &WorkflowConfig::default());
        assert!(findings.is_empty(), "{:?}", findings);
    }

    #[test]
    #[cfg(unix)]
    fn handoff_shaped_symlink_root_is_reported_without_an_item() {
        use std::os::unix::fs::symlink;

        let project = TempDir::new().unwrap();
        std::fs::create_dir(project.path().join(HANDOFF_DIR)).unwrap();
        let outside = TempDir::new().unwrap();
        symlink(outside.path(), project.path().join("handoff-notes")).unwrap();
        let issue = Issue::new("mn-abc123".to_string(), "Live work".to_string()).unwrap();
        let config = WorkflowConfig::default();
        let findings = check_workflow_sprawl(project.path(), &[issue], &config);
        assert!(findings.iter().any(|finding| {
            finding.kind == FindingKind::WorkflowSprawl
                && finding.issue_id.is_none()
                && finding
                    .evidence
                    .as_deref()
                    .is_some_and(|path| path.ends_with("handoff-notes"))
        }));
        // Board-level, not item-level: it never attaches to one item's claim.
        let issue = Issue::new("mn-abc123".to_string(), "Live work".to_string()).unwrap();
        let per_item =
            check_workflow_sprawl_for_issue(project.path(), &[issue], &config, "mn-abc123");
        assert!(per_item.is_empty(), "{:?}", per_item);
    }

    #[test]
    fn git_ignored_state_is_never_a_shadow_workflow() {
        let project = TempDir::new().unwrap();
        let git = |args: &[&str]| {
            let status = std::process::Command::new("git")
                .current_dir(project.path())
                .args(args)
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .status()
                .unwrap();
            assert!(status.success(), "git {:?}", args);
        };
        git(&["init", "-q"]);
        std::fs::create_dir(project.path().join(HANDOFF_DIR)).unwrap();
        std::fs::write(project.path().join(".gitignore"), ".zpc/\n").unwrap();
        // A zpc counsel brief quotes the board context, claim commands and all.
        let counsel = project.path().join(".zpc/.state/counsel/relit-1");
        std::fs::create_dir_all(&counsel).unwrap();
        std::fs::write(
            counsel.join("brief-les-1.md"),
            "-agent-do manna claim mn-abc123\n-agent-do manna claim mn-def456\n",
        )
        .unwrap();
        // An untracked but visible note is still a shadow work order.
        std::fs::write(
            project.path().join("innocent-notes.md"),
            "agent-do manna claim mn-def456\n",
        )
        .unwrap();
        let issues = vec![
            Issue::new("mn-abc123".to_string(), "Counsel only".to_string()).unwrap(),
            Issue::new("mn-def456".to_string(), "Noted".to_string()).unwrap(),
        ];
        let findings = check_workflow_sprawl(project.path(), &issues, &WorkflowConfig::default());
        assert!(
            findings.iter().all(|finding| finding
                .evidence
                .as_deref()
                .is_some_and(|path| !path.contains(".zpc"))),
            "{:?}",
            findings
        );
        assert!(findings
            .iter()
            .any(|finding| finding.issue_id.as_deref() == Some("mn-def456")));
        assert!(!findings
            .iter()
            .any(|finding| finding.issue_id.as_deref() == Some("mn-abc123")));
    }

    #[test]
    fn board_owned_paths_are_not_evidence() {
        assert!(board_owned_path(".manna/issues.jsonl"));
        assert!(board_owned_path(&format!(
            "{}/01-mn-abc123-work.md",
            HANDOFF_DIR
        )));
        assert!(!board_owned_path("src/main.rs"));
        assert!(!board_owned_path("docs/handoff-notes.md"));
        assert!(!board_owned_path(".mannafest"));
    }

    #[test]
    fn operator_fallback_honours_the_opt_out() {
        let _lock = ENV_MUTEX.lock().unwrap();
        let saved = std::env::var("MANNA_OPERATOR").ok();
        std::env::set_var("MANNA_OPERATOR", "0");
        assert!(!operator_fallback_enabled());
        match saved {
            Some(value) => std::env::set_var("MANNA_OPERATOR", value),
            None => std::env::remove_var("MANNA_OPERATOR"),
        }
    }

    #[test]
    fn operator_user_reads_the_login_name() {
        let _lock = ENV_MUTEX.lock().unwrap();
        let saved = ["USER", "LOGNAME"].map(|name| (name, std::env::var(name).ok()));
        std::env::set_var("USER", "  ");
        std::env::set_var("LOGNAME", "operator-two");
        assert_eq!(operator_user().as_deref(), Some("operator-two"));
        std::env::set_var("USER", "operator-one");
        assert_eq!(operator_user().as_deref(), Some("operator-one"));
        for (name, value) in saved {
            match value {
                Some(value) => std::env::set_var(name, value),
                None => std::env::remove_var(name),
            }
        }
    }

    #[test]
    fn only_dead_claim_releases_without_closing_landed_open() {
        let (_temp, store) = setup_store();
        let issue = Issue::new("mn-wedge1".to_string(), "Partial lane".to_string()).unwrap();
        store.append_issue(&issue).unwrap();
        let dead = session("ses_dead");
        store.claim_issue(&issue.id, &dead).unwrap();
        let snapshot = store.load_issues().unwrap();
        let findings = vec![
            Finding {
                kind: FindingKind::LandedOpen,
                issue_id: Some(issue.id.clone()),
                detail: "trailer landed but in_progress".to_string(),
                evidence: Some("abc1234".to_string()),
                proposed_fix: Some("close".to_string()),
            },
            Finding {
                kind: FindingKind::DeadClaim,
                issue_id: Some(issue.id.clone()),
                detail: "owner stopped".to_string(),
                evidence: Some("ses_dead".to_string()),
                proposed_fix: Some("release dead claim".to_string()),
            },
        ];
        let selected = select_fix_findings(&findings, &["dead_claim".to_string()]).unwrap();
        assert_eq!(selected.len(), 1);
        assert_eq!(selected[0].kind, FindingKind::DeadClaim);
        let (fixed, failures) = apply_reconcile_fixes(&store, &snapshot, &selected);
        assert_eq!(fixed, vec![issue.id.clone()]);
        assert!(failures.is_empty());
        let current = store.load_issues().unwrap().pop().unwrap();
        assert_eq!(current.claimed_by, None);
        assert_eq!(current.status, IssueStatus::Open);
        // Empty --only keeps every fix; an unknown name is refused by name.
        assert_eq!(select_fix_findings(&findings, &[]).unwrap().len(), 2);
        let error = select_fix_findings(&findings, &["dead_clam".to_string()]).unwrap_err();
        assert!(error.contains("dead_clam") && error.contains("dead_claim"));
    }

    #[test]
    fn stale_dead_claim_fix_cannot_release_a_new_claim() {
        let (_temp, store) = setup_store();
        let issue = Issue::new("mn-stale1".to_string(), "Claim race".to_string()).unwrap();
        store.append_issue(&issue).unwrap();
        let old = session("ses_old");
        store.claim_issue(&issue.id, &old).unwrap();
        let snapshot = store.load_issues().unwrap();
        let findings = vec![Finding {
            kind: FindingKind::DeadClaim,
            issue_id: Some(issue.id.clone()),
            detail: "old owner is dead".to_string(),
            evidence: Some("ses_old".to_string()),
            proposed_fix: Some("release dead claim".to_string()),
        }];

        store.release_issue(&issue.id, &old).unwrap();
        let new_owner = session("ses_new");
        store.claim_issue(&issue.id, &new_owner).unwrap();
        let (fixed, failures) = apply_reconcile_fixes(&store, &snapshot, &findings);
        assert!(fixed.is_empty());
        assert!(failures
            .iter()
            .any(|failure| failure.contains("stale reconcile evidence")));
        let current = store.load_issues().unwrap().pop().unwrap();
        assert_eq!(current.claimed_by.as_deref(), Some("ses_new"));
        current.require_owner(&new_owner).unwrap();
    }

    #[test]
    fn dead_claim_findings_rule_by_claim_presence() {
        let peers = vec![
            coord_peer(
                "session-31022d9c53c9",
                "active",
                Some("claude-31022d9c53c942eb"),
                Some("sha256:live"),
            ),
            // The review's aged claimant (mn-880173): the lease is three days
            // old, the process is alive, coord says stale.
            coord_peer(
                "session-d9c459ef4559",
                "stale",
                Some("claude-d9c459ef4559496f"),
                Some("sha256:aged"),
            ),
            coord_peer(
                "session-gone00000000",
                "dead",
                Some("claude-gone000000000000"),
                Some("sha256:gone"),
            ),
            coord_peer("session-twin-a", "dead", None, Some("sha256:twin")),
            coord_peer("session-twin-b", "stale", None, Some("sha256:twin")),
            coord_peer("session-stop-a", "stopped", None, Some("sha256:stop")),
            coord_peer("session-stop-b", "dead", None, Some("sha256:stop")),
            // Another process wearing a claimant's label under its own proof.
            coord_peer(
                "session-impostor0000",
                "active",
                Some("claude-worn000000000000"),
                Some("sha256:someone-else"),
            ),
        ];
        let rows = vec![
            claimed_row("mn-dc-live", "claude-31022d9c53c942eb", "sha256:live"),
            claimed_row("mn-dc-aged", "claude-d9c459ef4559496f", "sha256:aged"),
            claimed_row("mn-dc-gone", "claude-gone000000000000", "sha256:gone"),
            claimed_row("mn-dc-twin", "claude-twin0000000000000", "sha256:twin"),
            claimed_row("mn-dc-stop", "claude-stop0000000000000", "sha256:stop"),
            claimed_row("mn-dc-worn", "claude-worn000000000000", "sha256:mine"),
            claimed_row("mn-dc-none", "ses_absent", "sha256:absent"),
        ];
        let refs: Vec<&Issue> = rows.iter().collect();
        let findings = dead_claim_findings(&refs, &peers);
        let by_id = |id: &str| findings.iter().find(|f| f.issue_id.as_deref() == Some(id));

        // Positive evidence: every bound record dead or stopped.
        let gone = by_id("mn-dc-gone").expect("a dead bound record is a dead claim");
        assert_eq!(gone.kind, FindingKind::DeadClaim);
        assert!(
            gone.detail.contains("claude-gone000000000000"),
            "{}",
            gone.detail
        );
        assert!(
            gone.evidence
                .as_deref()
                .unwrap()
                .contains("session-gone00000000 dead"),
            "{:?}",
            gone.evidence
        );
        let stop = by_id("mn-dc-stop").expect("dead and stopped twins are gone");
        assert_eq!(stop.kind, FindingKind::DeadClaim);
        // Not death: active, stale, a stale twin beside a dead one, absence.
        assert!(by_id("mn-dc-live").is_none());
        assert!(by_id("mn-dc-aged").is_none(), "an aged lease is not death");
        assert!(
            by_id("mn-dc-twin").is_none(),
            "a stale twin keeps the claim"
        );
        assert!(
            by_id("mn-dc-none").is_none(),
            "absence is not evidence of death"
        );
        // Ambiguous identity: reported as skipped, nothing to release.
        let worn = by_id("mn-dc-worn").expect("an ambiguous identity is reported");
        assert_eq!(worn.kind, FindingKind::Skipped);
        assert!(
            worn.detail.contains("ambiguous")
                && worn.detail.contains("session-impostor0000")
                && worn.detail.contains("under a different proof"),
            "{}",
            worn.detail
        );
        assert!(worn.proposed_fix.as_deref().unwrap().contains("mn-dc-worn"));
        assert_eq!(findings.len(), 3, "{:?}", findings);
    }

    #[test]
    fn landed_open_is_advisory_even_for_the_verified_owner() {
        let (_temp, store) = setup_store();
        let issue = Issue::new(
            "mn-wedge1".to_string(),
            "Shipped but unreviewed".to_string(),
        )
        .unwrap();
        store.append_issue(&issue).unwrap();
        let owner = session("ses_gone");
        store.claim_issue(&issue.id, &owner).unwrap();
        let snapshot = store.load_issues().unwrap();
        let findings = vec![Finding {
            kind: FindingKind::LandedOpen,
            issue_id: Some(issue.id.clone()),
            detail: "referenced by landed commit trailer but status is in_progress".to_string(),
            evidence: Some("abc123def456".to_string()),
            proposed_fix: Some("review the commits".to_string()),
        }];

        // No caller, no coord: the finding is advisory in every path. The
        // trailer identifies the work; `manna done` approves it.
        let (fixed, failures) = apply_reconcile_fixes(&store, &snapshot, &findings);
        assert!(fixed.is_empty(), "landed_open has no repair: {:?}", fixed);
        assert!(
            failures.is_empty(),
            "an advisory finding is not a failure: {:?}",
            failures
        );
        let current = store.load_issues().unwrap().pop().unwrap();
        assert_eq!(current.status, IssueStatus::InProgress);
        current.require_owner(&owner).unwrap();

        // Explicit completion still works: the claim-holder closes it.
        let closed = store.complete_issue(&issue.id, &owner).unwrap();
        assert_eq!(closed.status, IssueStatus::Done);
    }

    #[test]
    fn landed_open_fix_leaves_unclaimed_items_advisory() {
        let (_temp, store) = setup_store();
        let issue = Issue::new("mn-advis1".to_string(), "Open with trailer".to_string()).unwrap();
        store.append_issue(&issue).unwrap();
        let snapshot = store.load_issues().unwrap();
        let findings = vec![Finding {
            kind: FindingKind::LandedOpen,
            issue_id: Some(issue.id.clone()),
            detail: "referenced by landed commit trailer but status is open".to_string(),
            evidence: Some("abc123def456".to_string()),
            proposed_fix: Some("review the commits".to_string()),
        }];

        let (fixed, failures) = apply_reconcile_fixes(&store, &snapshot, &findings);
        assert!(fixed.is_empty(), "unclaimed landed_open must stay advisory");
        assert!(failures.is_empty());
        let current = store.load_issues().unwrap().pop().unwrap();
        assert_eq!(current.status, IssueStatus::Open);
    }

    #[test]
    fn dead_claim_release_reopens_a_landed_row_and_never_marks_it_done() {
        let (_temp, store) = setup_store();
        let issue = Issue::new(
            "mn-wedge2".to_string(),
            "Committed, unreviewed, worker gone".to_string(),
        )
        .unwrap();
        store.append_issue(&issue).unwrap();
        let owner = session("ses_gone");
        store.claim_issue(&issue.id, &owner).unwrap();
        let snapshot = store.load_issues().unwrap();
        // Both findings on one row, as a dead worker's landed item reports.
        let findings = vec![
            Finding {
                kind: FindingKind::LandedOpen,
                issue_id: Some(issue.id.clone()),
                detail: "referenced by landed commit trailer but status is in_progress".to_string(),
                evidence: Some("abc123def456".to_string()),
                proposed_fix: Some("review the commits".to_string()),
            },
            Finding {
                kind: FindingKind::DeadClaim,
                issue_id: Some(issue.id.clone()),
                detail: "claimed by dead session ses_gone".to_string(),
                evidence: Some(
                    "coord status: session-gone dead (bound by claim proof)".to_string(),
                ),
                proposed_fix: Some("abandon the claim".to_string()),
            },
        ];
        let (fixed, failures) = apply_reconcile_fixes(&store, &snapshot, &findings);
        assert_eq!(
            fixed,
            vec![issue.id.clone()],
            "the release is the only repair"
        );
        assert!(failures.is_empty(), "{:?}", failures);
        let current = store.load_issues().unwrap().pop().unwrap();
        assert_eq!(
            current.status,
            IssueStatus::Open,
            "releasing ownership reopens the row; it never marks the work accepted"
        );
        assert!(current.claimed_by.is_none());
        assert!(current.claim_token_hash.is_none());
    }

    #[test]
    fn only_refuses_advisory_kinds_by_name() {
        let findings: Vec<Finding> = Vec::new();
        let error = select_fix_findings(&findings, &["landed_open".to_string()]).unwrap_err();
        assert!(
            error.contains("landed_open is advisory")
                && error.contains("does not approve completion")
                && error.contains("manna done")
                && error.contains("dead_claim, blocker_desync"),
            "{error}"
        );
        let error = select_fix_findings(&findings, &["stale_dream".to_string()]).unwrap_err();
        assert!(error.contains("stale_dream is advisory"), "{error}");
        // The two repairs are still selectable, together or alone.
        assert!(select_fix_findings(
            &findings,
            &["dead_claim".to_string(), "blocker_desync".to_string()]
        )
        .is_ok());
        assert!(select_fix_findings(&findings, &["blocker_desync".to_string()]).is_ok());
    }

    fn track_row(id: &str) -> Issue {
        let mut issue = Issue::new(id.to_string(), format!("track {}", id)).unwrap();
        issue.issue_type = IssueType::Track;
        issue
    }

    fn item_in_track(id: &str, track: &str, status: IssueStatus) -> Issue {
        let mut issue = Issue::new(id.to_string(), format!("item {}", id)).unwrap();
        issue.track = Some(track.to_string());
        issue.status = status;
        issue
    }

    fn landed_track_finding(id: &str) -> Vec<Finding> {
        vec![Finding {
            kind: FindingKind::LandedOpen,
            issue_id: Some(id.to_string()),
            detail: "referenced by landed commit trailer but status is in_progress".to_string(),
            evidence: Some("abc123def456".to_string()),
            proposed_fix: Some("review the commits".to_string()),
        }]
    }

    #[test]
    fn reconcile_fix_never_closes_a_track_and_a_released_track_claim_reopens_it() {
        let (_temp, store) = setup_store();
        store.append_issue(&track_row("mn-trk004")).unwrap();
        store
            .append_issue(&item_in_track("mn-kid004", "mn-trk004", IssueStatus::Done))
            .unwrap();
        let owner = session("ses_track");
        store.claim_issue("mn-trk004", &owner).unwrap();
        let snapshot = store.load_issues().unwrap();

        // Every item done, trailer landed, claim held: before mn-880173 the
        // cure closed this track. landed_open is advisory now; the track
        // stays in_progress under its claim and nothing is reported failed.
        let (fixed, failures) =
            apply_reconcile_fixes(&store, &snapshot, &landed_track_finding("mn-trk004"));
        assert!(fixed.is_empty(), "{:?}", fixed);
        assert!(failures.is_empty(), "{:?}", failures);
        let rows = store.load_issues().unwrap();
        let track = rows.iter().find(|row| row.id == "mn-trk004").unwrap();
        assert_eq!(track.status, IssueStatus::InProgress);
        track.require_owner(&owner).unwrap();

        // An item created under the track since inspection and a dead claim
        // on the track: the release reopens the track, closes nothing, and
        // the late item is still open under it.
        store
            .append_issue(&item_in_track("mn-late04", "mn-trk004", IssueStatus::Open))
            .unwrap();
        let mut findings = landed_track_finding("mn-trk004");
        findings.push(Finding {
            kind: FindingKind::DeadClaim,
            issue_id: Some("mn-trk004".to_string()),
            detail: "claimed by dead session ses_track".to_string(),
            evidence: Some("coord status: session-track dead (bound by claim proof)".to_string()),
            proposed_fix: Some("abandon the claim".to_string()),
        });
        let (fixed, failures) = apply_reconcile_fixes(&store, &snapshot, &findings);
        assert_eq!(fixed, vec!["mn-trk004".to_string()], "{:?}", failures);
        assert!(failures.is_empty(), "{:?}", failures);
        let rows = store.load_issues().unwrap();
        let track = rows.iter().find(|row| row.id == "mn-trk004").unwrap();
        assert_eq!(track.status, IssueStatus::Open);
        assert!(track.claimed_by.is_none());
        let late = rows.iter().find(|row| row.id == "mn-late04").unwrap();
        assert_eq!(late.status, IssueStatus::Open);

        // Explicit completion keeps its gate: `done` refuses over the open
        // item and closes once the item is done.
        let closer = session("ses_closer");
        store.claim_issue("mn-trk004", &closer).unwrap();
        let error = store
            .complete_issue("mn-trk004", &closer)
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("mn-late04 (open)")
                && error.contains("A track closes only when every item in it is done"),
            "{error}"
        );
        store
            .repair_issue("mn-late04", |issue, _| {
                issue.status = IssueStatus::Done;
                Ok(())
            })
            .unwrap();
        let closed = store.complete_issue("mn-trk004", &closer).unwrap();
        assert_eq!(closed.status, IssueStatus::Done);
    }

    #[test]
    fn plan_state_options_disables_live_drift_while_preserving_coord_agent_do() {
        let _guard = ENV_MUTEX.lock().unwrap();
        let prev_agent_do = std::env::var_os("MANNA_STATE_AGENT_DO");
        let prev_live_drift = std::env::var_os("MANNA_STATE_LIVE_DRIFT");
        let prev_coord_file = std::env::var_os("MANNA_STATE_COORD_FILE");

        std::env::remove_var("MANNA_STATE_AGENT_DO");
        std::env::remove_var("MANNA_STATE_LIVE_DRIFT");
        std::env::remove_var("MANNA_STATE_COORD_FILE");

        let defaults = StateOptions::default();
        assert!(defaults.live_drift);
        assert_eq!(defaults.agent_do, Some(PathBuf::from("agent-do")));

        let plan_opts = plan_state_options();
        assert!(
            !plan_opts.live_drift,
            "cmd_plan must skip unused live drift scan"
        );
        assert_eq!(
            plan_opts.agent_do,
            Some(PathBuf::from("agent-do")),
            "cmd_plan must keep Coord observation active by default"
        );
        assert_eq!(plan_opts.decision_markers, defaults.decision_markers);
        assert_eq!(plan_opts.coord_file, defaults.coord_file);

        std::env::set_var("MANNA_STATE_LIVE_DRIFT", "1");
        std::env::set_var("MANNA_STATE_AGENT_DO", "/custom/agent-do");
        let custom_plan_opts = plan_state_options();
        assert!(!custom_plan_opts.live_drift);
        assert_eq!(
            custom_plan_opts.agent_do,
            Some(PathBuf::from("/custom/agent-do"))
        );

        match prev_agent_do {
            Some(v) => std::env::set_var("MANNA_STATE_AGENT_DO", v),
            None => std::env::remove_var("MANNA_STATE_AGENT_DO"),
        }
        match prev_live_drift {
            Some(v) => std::env::set_var("MANNA_STATE_LIVE_DRIFT", v),
            None => std::env::remove_var("MANNA_STATE_LIVE_DRIFT"),
        }
        match prev_coord_file {
            Some(v) => std::env::set_var("MANNA_STATE_COORD_FILE", v),
            None => std::env::remove_var("MANNA_STATE_COORD_FILE"),
        }
    }
}

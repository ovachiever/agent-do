//! Git-tracked Manna steward catalog (v3 writer, v2/v3 reader).
//!
//! The catalog is the one structured record of what each open board row is:
//! its `work_kind`, a clean `display_title`, a one-sentence `summary`, a
//! `priority`, a `circuit`, the `footprint` a builder will touch (`paths`
//! plus `shared_surfaces` such as a project index or a migrations directory),
//! its `readiness`, a per-row `content_hash`, and the unified `staffing`
//! recommendation. A `board` section carries the whole-board Steward pass:
//! `circuits`, `missing_blockers`, and hygiene `findings`.
//!
//! It travels through Git beside `issues.jsonl` and never changes a row in
//! that file. The writer is `serve/steward.py`, which holds `.manna/board.lock`
//! (the same lock every issue mutation takes) for each read-modify-write. This
//! module is the reader: it attaches catalog facts to `manna state --json` and
//! to staffing resolution, and decides when a write command should start the
//! intake. A row whose `content_hash` no longer matches its title, description
//! and handoff digest is stale: it stays visible, is marked `fresh: false`,
//! and never supplies a staffing recommendation.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::issue::{Issue, IssueStatus, IssueType};

pub const STEWARD_CATALOG_FILE: &str = ".manna/steward.json";
pub const STEWARD_CATALOG_SCHEMA: &str = "steward-catalog/3";
const LEGACY_CATALOG_SCHEMA: &str = "steward-catalog/2";
const STEWARD_BOARD_PREFIX: &str = "steward-board/3";
const STEWARD_ITEM_PREFIX: &str = "steward-item/3";
const STEWARD_SCRIPT: &str = "steward.py";
/// Hex characters kept from a SHA-256 digest (64 bits). A parity contract
/// with `SHORT_DIGEST_HEX_CHARS` in `serve/steward.py`: stored hashes are
/// compared byte for byte across the two.
const SHORT_DIGEST_HEX_CHARS: usize = 16;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkKind {
    Dream,
    Track,
    Build,
    LiveRun,
    Verify,
    Check,
    Maintenance,
    SerialDriver,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Priority {
    P0,
    P1,
    P2,
    P3,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Readiness {
    Ready,
    NeedsSpec,
}

/// What a builder on this row will touch. `paths` are the row's own files or
/// narrow module directories; `shared_surfaces` are files or directories many
/// rows contend on without naming them (a project index that changes whenever
/// a source file is added, a migrations directory on a schema edit).
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct Footprint {
    #[serde(default)]
    pub paths: Vec<String>,
    #[serde(default)]
    pub shared_surfaces: Vec<String>,
    /// External targets are not filesystem paths and never enter wave packing.
    #[serde(default)]
    pub live_surfaces: Vec<String>,
}

impl Footprint {
    /// `paths` then `shared_surfaces`, each once, in catalog order.
    pub fn all_paths(&self) -> Vec<String> {
        let mut seen = HashSet::new();
        self.paths
            .iter()
            .chain(&self.shared_surfaces)
            .filter(|path| seen.insert(path.as_str()))
            .cloned()
            .collect()
    }
}

/// The intake's staffing recommendation as resolved on the machine that ran
/// it. Read-time resolution uses `intent` and `rationale` through the local
/// staffing policy; the remaining fields record what that intent meant where
/// the intake ran.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct CatalogStaffing {
    #[serde(default)]
    pub intent: String,
    #[serde(default)]
    pub actor: Option<String>,
    #[serde(default)]
    pub runtime: Option<String>,
    #[serde(default)]
    pub tier: Option<String>,
    #[serde(default)]
    pub level: Option<String>,
    #[serde(default)]
    pub rationale: Option<String>,
}

/// A hygiene finding the per-ticket intake raised about its own row.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct ItemFinding {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub severity: String,
    #[serde(default)]
    pub summary: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct CatalogItem {
    pub content_hash: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub author_family: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub codebase_hash: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub codebase_paths: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub steward_revised_from: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub steward_revised_to: Option<String>,
    pub work_kind: WorkKind,
    pub display_title: String,
    pub summary: String,
    pub priority: Priority,
    #[serde(default)]
    pub circuit: String,
    #[serde(default)]
    pub footprint: Footprint,
    pub readiness: Readiness,
    #[serde(default)]
    pub staffing: Option<CatalogStaffing>,
    #[serde(default)]
    pub findings: Vec<ItemFinding>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub updated_at: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct StewardCircuitFile {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub summary: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct StewardMissingBlocker {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub blocked_by: String,
    #[serde(default)]
    pub rationale: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct StewardFinding {
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub severity: String,
    #[serde(default)]
    pub ids: Vec<String>,
    #[serde(default)]
    pub summary: String,
}

/// The whole-board Steward pass.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize, Serialize)]
pub struct CatalogBoard {
    #[serde(default)]
    pub hash: String,
    #[serde(default)]
    pub updated_at: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub circuits: Vec<StewardCircuitFile>,
    #[serde(default)]
    pub missing_blockers: Vec<StewardMissingBlocker>,
    #[serde(default)]
    pub findings: Vec<StewardFinding>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct StewardCatalog {
    pub schema: String,
    pub board: CatalogBoard,
    pub items: BTreeMap<String, CatalogItem>,
    /// Rows present in the file that did not parse. They are skipped, never
    /// repaired here, and reported so a bad merge is visible.
    #[serde(skip)]
    pub invalid_items: Vec<String>,
}

impl StewardCatalog {
    pub fn empty() -> Self {
        StewardCatalog {
            schema: STEWARD_CATALOG_SCHEMA.to_string(),
            ..StewardCatalog::default()
        }
    }

    /// Parse catalog text. The envelope is strict (an object carrying this
    /// schema); rows are lenient, so one row a merge damaged costs that row
    /// and nothing else.
    pub fn parse(text: &str) -> Result<Self, String> {
        let value: Value = serde_json::from_str(text)
            .map_err(|error| format!("{STEWARD_CATALOG_FILE} is not valid JSON: {error}"))?;
        let object = value
            .as_object()
            .ok_or_else(|| format!("{STEWARD_CATALOG_FILE} must be a JSON object"))?;
        let schema = object.get("schema").and_then(Value::as_str).unwrap_or("");
        if schema != STEWARD_CATALOG_SCHEMA && schema != LEGACY_CATALOG_SCHEMA {
            return Err(format!(
                "{STEWARD_CATALOG_FILE} carries schema {schema:?}; this binary reads {STEWARD_CATALOG_SCHEMA}"
            ));
        }
        let board = object
            .get("board")
            .cloned()
            .map(serde_json::from_value::<CatalogBoard>)
            .transpose()
            .map_err(|error| format!("{STEWARD_CATALOG_FILE} board section is invalid: {error}"))?
            .unwrap_or_default();
        let mut items = BTreeMap::new();
        let mut invalid_items = Vec::new();
        if let Some(rows) = object.get("items") {
            let rows = rows
                .as_object()
                .ok_or_else(|| format!("{STEWARD_CATALOG_FILE} items must be a JSON object"))?;
            for (id, row) in rows {
                match serde_json::from_value::<CatalogItem>(row.clone()) {
                    Ok(item) => {
                        items.insert(id.clone(), item);
                    }
                    Err(_) => invalid_items.push(id.clone()),
                }
            }
        }
        invalid_items.sort();
        Ok(StewardCatalog {
            schema: schema.to_string(),
            board,
            items,
            invalid_items,
        })
    }

    /// The exact bytes both writers produce: keys sorted, two-space indent,
    /// one trailing newline. `serve/steward.py` emits the same form, so a
    /// catalog rewritten by either side diffs only where a fact changed.
    pub fn to_canonical_json(&self) -> Result<String, String> {
        let value = serde_json::to_value(self)
            .map_err(|error| format!("failed to serialize steward catalog: {error}"))?;
        let mut text = serde_json::to_string_pretty(&value)
            .map_err(|error| format!("failed to serialize steward catalog: {error}"))?;
        text.push('\n');
        Ok(text)
    }
}

/// What `.manna/steward.json` holds right now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CatalogLoad {
    /// No catalog has been written for this board.
    Absent,
    /// A file is there and cannot be read as this schema; the reason is kept.
    Invalid(String),
    Present(StewardCatalog),
}

impl CatalogLoad {
    pub fn catalog(&self) -> Option<&StewardCatalog> {
        match self {
            CatalogLoad::Present(catalog) => Some(catalog),
            _ => None,
        }
    }
}

pub fn catalog_path(root: &Path) -> PathBuf {
    root.join(STEWARD_CATALOG_FILE)
}

pub fn load_catalog(root: &Path) -> CatalogLoad {
    let path = catalog_path(root);
    match fs::symlink_metadata(&path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return CatalogLoad::Absent,
        Err(error) => {
            return CatalogLoad::Invalid(format!("cannot inspect {STEWARD_CATALOG_FILE}: {error}"))
        }
        Ok(metadata) if !metadata.file_type().is_file() => {
            return CatalogLoad::Invalid(format!("{STEWARD_CATALOG_FILE} is not a regular file"))
        }
        Ok(_) => {}
    }
    match fs::read_to_string(&path) {
        Ok(text) => match StewardCatalog::parse(&text) {
            Ok(catalog) => CatalogLoad::Present(catalog),
            Err(error) => CatalogLoad::Invalid(error),
        },
        Err(error) => CatalogLoad::Invalid(format!("cannot read {STEWARD_CATALOG_FILE}: {error}")),
    }
}

fn short_digest(material: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(material.as_bytes());
    format!("{:x}", hasher.finalize())[..SHORT_DIGEST_HEX_CHARS].to_string()
}

/// Per-row content hash shared with `serve/steward.py`: the row's id and
/// type, its title, its description, and its handoff digest. A catalog row
/// whose stored hash differs describes text that no longer exists.
pub fn item_content_hash(issue: &Issue) -> String {
    item_hash_with_prefix(issue, STEWARD_ITEM_PREFIX)
}

fn item_hash_with_prefix(issue: &Issue, prefix: &str) -> String {
    let title = issue.title.trim();
    let description = issue.description.as_deref().unwrap_or("").trim();
    let handoff = issue.handoff_digest.as_deref().unwrap_or("").trim();
    short_digest(&format!(
        "{prefix}\0{}\0{}\0{title}\0{description}\0{handoff}",
        issue.id, issue.issue_type
    ))
}

/// Whole-board hash shared with `serve/steward.py`. It covers every row that
/// is not a dream, whatever its status, by id, type, track, and content hash.
/// Claims, closes, and blocker edits therefore leave it alone: the Steward
/// pass reruns when tickets are added, removed, rewritten, or moved between
/// tracks, and its blocker and finding output is filtered live at read time.
pub fn board_state_hash(issues: &[Issue]) -> String {
    board_hash_with_prefixes(issues, STEWARD_BOARD_PREFIX, STEWARD_ITEM_PREFIX)
}

fn board_hash_with_prefixes(issues: &[Issue], board_prefix: &str, item_prefix: &str) -> String {
    let mut rows: Vec<&Issue> = issues
        .iter()
        .filter(|issue| issue.issue_type != IssueType::Dream)
        .collect();
    rows.sort_by(|a, b| a.id.cmp(&b.id));
    let mut parts = Vec::with_capacity(rows.len() + 1);
    parts.push(board_prefix.to_string());
    for issue in rows {
        parts.push(format!(
            "{}\x1f{}\x1f{}\x1f{}",
            issue.id,
            issue.issue_type,
            issue.track.as_deref().unwrap_or(""),
            item_hash_with_prefix(issue, item_prefix)
        ));
    }
    short_digest(&parts.join("\0"))
}

#[derive(Debug, Clone, Default)]
pub struct ResolvedStewardCircuit {
    pub id: String,
    pub label: String,
    pub summary: String,
    pub open: usize,
}

/// A catalog row joined to the live board row it describes.
#[derive(Debug, Clone)]
pub struct ResolvedStewardItem {
    pub entry: CatalogItem,
    pub circuit_label: String,
    /// The row's stored hash matches the board row as it is now.
    pub fresh: bool,
}

#[derive(Debug, Clone, Default)]
pub struct StewardSnapshot {
    pub present: bool,
    pub fresh: bool,
    pub needs_warm: bool,
    pub error: Option<String>,
    pub updated_at: Option<String>,
    pub model: Option<String>,
    /// Open rows with no catalog row, or one describing older text.
    pub stale_items: usize,
    pub invalid_items: Vec<String>,
    pub circuits: Vec<ResolvedStewardCircuit>,
    pub items: HashMap<String, ResolvedStewardItem>,
    pub missing_blockers: Vec<StewardMissingBlocker>,
    pub findings: Vec<StewardFinding>,
}

impl StewardSnapshot {
    /// The per-row `steward` object on `manna state --json`. `touch_paths`
    /// is the whole footprint (`paths` then `shared_surfaces`) under the key
    /// existing readers already pack waves from. Staffing is deliberately
    /// absent: `dispatch_resolved` is the staffing surface.
    pub fn item_value(&self, issue_id: &str) -> Option<Value> {
        let item = self.items.get(issue_id)?;
        let entry = &item.entry;
        Some(json!({
            "circuit": entry.circuit,
            "circuit_label": item.circuit_label,
            "touch_paths": entry.footprint.all_paths(),
            "work_kind": entry.work_kind,
            "display_title": entry.display_title,
            "summary": entry.summary,
            "priority": entry.priority,
            "footprint": entry.footprint,
            "live_surfaces": entry.footprint.live_surfaces,
            "readiness": entry.readiness,
            "fresh": item.fresh,
        }))
    }

    pub fn to_value(&self) -> Value {
        json!({
            "schema": STEWARD_CATALOG_SCHEMA,
            "catalog": STEWARD_CATALOG_FILE,
            "present": self.present,
            "fresh": self.fresh,
            "needs_warm": self.needs_warm,
            "error": self.error,
            "updated_at": self.updated_at,
            "model": self.model,
            "stale_items": self.stale_items,
            "invalid_items": self.invalid_items,
            "circuits": self.circuits.iter().map(|c| json!({
                "id": c.id,
                "label": c.label,
                "summary": c.summary,
                "open": c.open,
            })).collect::<Vec<_>>(),
            "missing_blockers": self.missing_blockers,
            "findings": self.findings,
        })
    }
}

fn has_path(adj: &HashMap<String, HashSet<String>>, start: &str, target: &str) -> bool {
    let mut stack = vec![start.to_string()];
    let mut visited = HashSet::new();
    while let Some(node) = stack.pop() {
        if node == target {
            return true;
        }
        if !visited.insert(node.clone()) {
            continue;
        }
        if let Some(neighbors) = adj.get(&node) {
            for next in neighbors {
                stack.push(next.clone());
            }
        }
    }
    false
}

fn strip_leading_markers(title: &str) -> &str {
    let original = title.trim_start();
    let mut rest = original;
    while rest.starts_with('[') {
        let Some(close) = rest[1..].find(']').map(|idx| idx + 1) else {
            break;
        };
        rest = rest[close + 1..].trim_start();
    }
    let stripped = rest.trim();
    if stripped.is_empty() {
        original
    } else {
        stripped
    }
}

pub(crate) fn is_structural_operator_title(title: &str) -> bool {
    let stripped_lower = strip_leading_markers(title).to_ascii_lowercase();
    let full_lower = title.to_ascii_lowercase();
    if stripped_lower.starts_with("field check:") || full_lower.contains("[field check]") {
        return true;
    }
    let upper = title.to_ascii_uppercase();
    [
        "[DECISION]",
        "[OWNER]",
        "[HUMAN]",
        "[APPROVAL]",
        "[GATE]",
        "[POLICY]",
    ]
    .iter()
    .any(|marker| upper.contains(marker))
}

fn preserve_feature_prefix_title(raw_title: &str, display_title: &str) -> String {
    let cleaned = display_title.trim();
    if cleaned.is_empty() {
        return String::new();
    }
    let stripped = strip_leading_markers(raw_title).trim();
    let Some(colon) = stripped.find(':') else {
        return cleaned.to_string();
    };
    if colon == 0 || colon > 28 {
        return cleaned.to_string();
    }
    let head = stripped[..colon].trim();
    let rest = stripped[colon + 1..].trim();
    if head.is_empty()
        || rest.is_empty()
        || head.contains('/')
        || head.to_ascii_lowercase().starts_with("mn-")
        || head.split_whitespace().count() > 4
        || !head.chars().next().is_some_and(char::is_alphabetic)
    {
        return cleaned.to_string();
    }
    let head_lower = head.to_ascii_lowercase();
    if matches!(
        head_lower.as_str(),
        "field check"
            | "track"
            | "dream"
            | "fix"
            | "bug"
            | "feat"
            | "feature"
            | "chore"
            | "refactor"
            | "test"
            | "tests"
            | "docs"
            | "doc"
            | "wip"
            | "todo"
            | "follow-up"
            | "followup"
            | "note"
            | "issue"
            | "spike"
    ) {
        return cleaned.to_string();
    }
    let cleaned_lower = cleaned.to_ascii_lowercase();
    if cleaned_lower.starts_with(&format!("{head_lower}:")) || contains_phrase_word_bounded(&cleaned_lower, &head_lower) {
        return cleaned.to_string();
    }
    format!("{head}: {cleaned}")
}

fn contains_phrase_word_bounded(haystack_lower: &str, needle_lower: &str) -> bool {
    if needle_lower.is_empty() {
        return true;
    }
    let bytes = haystack_lower.as_bytes();
    let mut start = 0;
    while let Some(rel) = haystack_lower[start..].find(needle_lower) {
        let idx = start + rel;
        let end = idx + needle_lower.len();
        let before_ok = idx == 0 || !bytes[idx - 1].is_ascii_alphanumeric();
        let after_ok = end == bytes.len() || !bytes[end].is_ascii_alphanumeric();
        if before_ok && after_ok {
            return true;
        }
        start = idx + 1;
    }
    false
}

fn is_prerequisite_only_summary(issue: &Issue, summary: &str) -> bool {
    let paired = issue
        .prompt
        .as_deref()
        .is_some_and(|p| !p.trim().is_empty())
        && issue
            .handoff_digest
            .as_deref()
            .is_some_and(|d| !d.trim().is_empty());
    if !paired {
        return false;
    }
    let issue_text = format!(
        "{}\n{}",
        issue.title,
        issue.description.as_deref().unwrap_or("")
    )
    .to_ascii_lowercase();
    if [
        "design first",
        "design-first",
        "spec first",
        "spec-first",
        "not ready to build",
        "not yet ready to build",
    ]
    .iter()
    .any(|kw| issue_text.contains(kw))
    {
        return false;
    }
    let lower = summary.to_ascii_lowercase();
    let has_prereq = [
        "prerequisite",
        "counterpart",
        "cross-board",
        "depends_on",
        "blocked_by",
        "independent acceptance",
    ]
    .iter()
    .any(|kw| lower.contains(kw));
    let has_spec_gap = [
        "undecided",
        "no buildable scope",
        "vague wish",
        "need a spec",
        "needs a spec",
        "design first",
        "design-first",
        "spec first",
        "spec-first",
        "unapproved design",
    ]
    .iter()
    .any(|kw| lower.contains(kw));
    has_prereq && !has_spec_gap
}

fn normalize_resolved_entry(issue: &Issue, raw: &CatalogItem) -> CatalogItem {
    let mut entry = raw.clone();
    if issue.issue_type != IssueType::Item {
        return entry;
    }
    if is_structural_operator_title(&issue.title) && entry.work_kind != WorkKind::Check {
        entry.work_kind = WorkKind::Check;
        entry.footprint = Footprint::default();
        entry.staffing = Some(CatalogStaffing {
            intent: "operator".to_string(),
            actor: Some("operator".to_string()),
            runtime: None,
            tier: None,
            level: None,
            rationale: entry.staffing.as_ref().and_then(|s| s.rationale.clone()),
        });
    }
    if entry.readiness == Readiness::NeedsSpec {
        let prereq_findings: Vec<&ItemFinding> = entry
            .findings
            .iter()
            .filter(|f| f.kind == "park_as_dream")
            .collect();
        if !prereq_findings.is_empty()
            && prereq_findings
                .iter()
                .all(|f| is_prerequisite_only_summary(issue, &f.summary))
        {
            entry.readiness = Readiness::Ready;
            entry.findings.retain(|f| f.kind != "park_as_dream");
        }
    }
    if entry.work_kind != WorkKind::Check {
        entry.display_title = preserve_feature_prefix_title(&issue.title, &entry.display_title);
    }
    entry
}

pub fn resolve_steward_snapshot(root: &Path, issues: &[Issue]) -> StewardSnapshot {
    resolve_steward_snapshot_from(root, &load_catalog(root), issues)
}

pub fn resolve_steward_snapshot_from(
    root: &Path,
    load: &CatalogLoad,
    issues: &[Issue],
) -> StewardSnapshot {
    let mut snapshot = resolve_catalog_snapshot(load, issues);
    if let CatalogLoad::Present(catalog) = load {
        let blobs = head_blobs(root);
        for issue in issues {
            if let Some(entry) = catalog.items.get(&issue.id) {
                if codebase_stale(issue, entry, &blobs) {
                    if let Some(resolved) = snapshot.items.get_mut(&issue.id) {
                        if resolved.fresh {
                            snapshot.stale_items += 1;
                        }
                        resolved.fresh = false;
                    }
                    snapshot.fresh = false;
                    snapshot.needs_warm = true;
                }
            }
        }
    }
    snapshot
}

fn head_blobs(root: &Path) -> BTreeMap<String, String> {
    let Ok(output) = Command::new("git")
        .args(["ls-tree", "-rz", "--full-tree", "HEAD"])
        .current_dir(root)
        .output()
    else {
        return BTreeMap::new();
    };
    String::from_utf8_lossy(&output.stdout)
        .split('\0')
        .filter_map(|line| {
            let (metadata, path) = line.split_once('\t')?;
            let parts: Vec<_> = metadata.split_whitespace().collect();
            (parts.len() == 3 && parts[1] == "blob")
                .then(|| (path.to_string(), parts[2].to_string()))
        })
        .collect()
}

fn codebase_stale(issue: &Issue, entry: &CatalogItem, blobs: &BTreeMap<String, String>) -> bool {
    if issue.claimed_by.is_some()
        || !matches!(issue.status, IssueStatus::Open | IssueStatus::Blocked)
        || issue.prompt.is_none()
        || issue.handoff_digest.is_none()
    {
        return false;
    }
    let Some(expected) = &entry.codebase_hash else {
        return false;
    };
    let paths = entry
        .codebase_paths
        .as_ref()
        .unwrap_or(&entry.footprint.paths);
    let mut expanded = BTreeMap::new();
    for path in paths {
        let prefix = format!("{}/", path.trim_end_matches('/'));
        let members: Vec<_> = blobs
            .iter()
            .filter(|(p, _)| p.starts_with(&prefix))
            .collect();
        if members.is_empty() {
            expanded.insert(
                path.clone(),
                blobs.get(path).cloned().unwrap_or_else(|| "missing".into()),
            );
        } else {
            expanded.extend(members.into_iter().map(|(p, oid)| (p.clone(), oid.clone())));
        }
    }
    let material: String = expanded
        .iter()
        .map(|(path, oid)| format!("{path}\0{oid}\n"))
        .collect();
    &short_digest(&material) != expected
}

fn resolve_catalog_snapshot(load: &CatalogLoad, issues: &[Issue]) -> StewardSnapshot {
    let open_rows: Vec<&Issue> = issues
        .iter()
        .filter(|issue| issue.status != IssueStatus::Done)
        .collect();
    // A dream is a parked spark: it gets a catalog row when a full pass
    // runs, and never makes the catalog stale by lacking one.
    let cataloged = open_rows
        .iter()
        .filter(|issue| issue.issue_type != IssueType::Dream)
        .count();
    let catalog = match load {
        CatalogLoad::Present(catalog) => catalog,
        CatalogLoad::Absent | CatalogLoad::Invalid(_) => {
            let error = match load {
                CatalogLoad::Invalid(reason) => Some(reason.clone()),
                _ => None,
            };
            return StewardSnapshot {
                present: false,
                fresh: cataloged == 0 && error.is_none(),
                needs_warm: cataloged > 0,
                error,
                stale_items: cataloged,
                ..StewardSnapshot::default()
            };
        }
    };

    let actionable_items: HashMap<&str, &Issue> = open_rows
        .iter()
        .filter(|issue| issue.issue_type == IssueType::Item)
        .map(|issue| (issue.id.as_str(), *issue))
        .collect();
    let circuit_labels: HashMap<&str, &str> = catalog
        .board
        .circuits
        .iter()
        .map(|circuit| (circuit.id.as_str(), circuit.label.as_str()))
        .collect();

    let mut items = HashMap::new();
    let mut circuit_counts: HashMap<&str, usize> = HashMap::new();
    let mut stale_items = 0;
    for issue in &open_rows {
        let counts = issue.issue_type != IssueType::Dream;
        let Some(entry) = catalog.items.get(&issue.id) else {
            stale_items += usize::from(counts);
            continue;
        };
        // A partial v3 write retains untouched v2 rows. Read freshness means
        // the source still matches; warming separately requires v3 hashes.
        let fresh = entry.content_hash == item_content_hash(issue)
            || entry.content_hash == item_hash_with_prefix(issue, "steward-item/2");
        if !fresh {
            stale_items += usize::from(counts);
        }
        let circuit_label = circuit_labels
            .get(entry.circuit.as_str())
            .copied()
            .unwrap_or("");
        if issue.issue_type == IssueType::Item {
            if let Some((declared, _)) = circuit_labels.get_key_value(entry.circuit.as_str()) {
                *circuit_counts.entry(*declared).or_insert(0) += 1;
            }
        }
        items.insert(
            issue.id.clone(),
            ResolvedStewardItem {
                entry: normalize_resolved_entry(issue, entry),
                circuit_label: circuit_label.to_string(),
                fresh,
            },
        );
    }

    let mut circuits: Vec<(usize, ResolvedStewardCircuit)> = catalog
        .board
        .circuits
        .iter()
        .enumerate()
        .filter_map(|(index, circuit)| {
            let open = circuit_counts
                .get(circuit.id.as_str())
                .copied()
                .unwrap_or(0);
            (open > 0).then(|| {
                (
                    index,
                    ResolvedStewardCircuit {
                        id: circuit.id.clone(),
                        label: circuit.label.clone(),
                        summary: circuit.summary.clone(),
                        open,
                    },
                )
            })
        })
        .collect();
    circuits.sort_by(|a, b| b.1.open.cmp(&a.1.open).then_with(|| a.0.cmp(&b.0)));

    // Live-filter missing_blockers so an applied blocker or a newly claimed or
    // closed item disappears at once, without waiting for another Steward pass.
    let mut adj: HashMap<String, HashSet<String>> = HashMap::new();
    for (id, issue) in &actionable_items {
        for blocker in &issue.blocked_by {
            if actionable_items.contains_key(blocker.as_str()) && blocker != id {
                adj.entry((*id).to_string())
                    .or_default()
                    .insert(blocker.clone());
            }
        }
    }
    let direct_edges = adj.clone();
    let mut missing_blockers = Vec::new();
    for candidate in &catalog.board.missing_blockers {
        let Some(from_issue) = actionable_items.get(candidate.id.as_str()) else {
            continue;
        };
        if !actionable_items.contains_key(candidate.blocked_by.as_str())
            || candidate.id == candidate.blocked_by
            || from_issue.status == IssueStatus::InProgress
            || has_path(&adj, &candidate.id, &candidate.blocked_by)
            || has_path(&adj, &candidate.blocked_by, &candidate.id)
        {
            continue;
        }
        adj.entry(candidate.id.clone())
            .or_default()
            .insert(candidate.blocked_by.clone());
        missing_blockers.push(candidate.clone());
    }

    let edge_between = |a: &str, b: &str| {
        direct_edges.get(a).is_some_and(|set| set.contains(b))
            || direct_edges.get(b).is_some_and(|set| set.contains(a))
    };
    let mut findings: Vec<StewardFinding> = catalog
        .board
        .findings
        .iter()
        .filter(|finding| {
            let valid: Vec<&str> = finding
                .ids
                .iter()
                .map(String::as_str)
                .filter(|id| actionable_items.contains_key(id))
                .collect();
            match finding.kind.as_str() {
                "duplicate" => valid.len() >= 2,
                // The board hash ignores blocker edits, so a finding about an
                // edge is shown only while that edge is still on the board.
                "bad_blocker" => valid.iter().enumerate().any(|(index, a)| {
                    valid[index + 1..].iter().any(|b| edge_between(a, b))
                        || (valid.len() == 1
                            && direct_edges.get(*a).is_some_and(|set| !set.is_empty()))
                }),
                // Drop a board-level `park_as_dream` finding once none of its
                // open tickets remain `needs_spec`.
                "park_as_dream" => valid.iter().any(|id| {
                    items
                        .get(*id)
                        .is_none_or(|resolved| resolved.entry.readiness != Readiness::Ready)
                }),
                _ => !valid.is_empty(),
            }
        })
        .cloned()
        .collect();
    let mut item_ids: Vec<&String> = items
        .iter()
        .filter(|(id, item)| item.fresh && actionable_items.contains_key(id.as_str()))
        .map(|(id, _)| id)
        .collect();
    item_ids.sort();
    for id in item_ids {
        for finding in &items[id].entry.findings {
            let covered = findings
                .iter()
                .any(|existing| existing.kind == finding.kind && existing.ids.contains(id));
            if !covered {
                findings.push(StewardFinding {
                    kind: finding.kind.clone(),
                    severity: finding.severity.clone(),
                    ids: vec![id.clone()],
                    summary: finding.summary.clone(),
                });
            }
        }
    }

    let current_board = catalog.board.hash == board_state_hash(issues);
    let fresh = stale_items == 0
        && (current_board
            || catalog.board.hash
                == board_hash_with_prefixes(issues, "steward-board/2", "steward-item/2"));
    let needs_warm = !fresh
        || catalog.schema != STEWARD_CATALOG_SCHEMA
        || !current_board
        || open_rows
            .iter()
            .filter(|row| row.issue_type != IssueType::Dream)
            .any(|row| {
                catalog
                    .items
                    .get(&row.id)
                    .is_none_or(|entry| entry.content_hash != item_content_hash(row))
            });
    StewardSnapshot {
        present: true,
        fresh,
        needs_warm,
        error: None,
        updated_at: catalog.board.updated_at.clone(),
        model: catalog.board.model.clone(),
        stale_items,
        invalid_items: catalog.invalid_items.clone(),
        circuits: circuits.into_iter().map(|(_, circuit)| circuit).collect(),
        items,
        missing_blockers,
        findings,
    }
}

fn agent_do_home() -> Option<PathBuf> {
    crate::staffing::agent_do_home()
}

/// The intake runs a model. It is off when any AI flag says so, when no
/// provider credential is in the environment, or when the Python runtime or
/// the pipeline script cannot be found.
fn intake_command(root: &Path) -> Option<Command> {
    let disabled = ["0", "false", "no", "off", "never", "disabled"];
    for flag in ["AGENT_DO_AI", "AGENT_DO_MANNA_AI", "AGENT_DO_SERVE_AI"] {
        if let Ok(value) = std::env::var(flag) {
            if disabled.contains(&value.trim().to_ascii_lowercase().as_str()) {
                return None;
            }
        }
    }
    let has_credential = [
        "OPENROUTER_API_KEY",
        "GOOGLE_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
    ]
    .iter()
    .any(|key| std::env::var_os(key).is_some_and(|value| !value.is_empty()));
    if !has_credential {
        return None;
    }
    let python = std::env::var("AGENT_DO_PYTHON")
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .or_else(|| {
            let pin = agent_do_home()?.join("python-path");
            fs::read_to_string(pin)
                .ok()
                .map(|value| value.trim().to_string())
                .filter(|value| !value.is_empty())
        })?;
    if !Path::new(&python).is_file() {
        return None;
    }
    let script = std::env::current_exe().ok().and_then(|exe| {
        exe.ancestors()
            .skip(1)
            .map(|ancestor| ancestor.join("serve").join(STEWARD_SCRIPT))
            .find(|candidate| candidate.is_file())
    })?;
    let mut command = Command::new(python);
    command.arg(script).arg("--board").arg(root);
    Some(command)
}

/// Write-time intake for one row: called after `create`, `dream`, `update`,
/// `handoff seal`, and `handoff attach`. Detached, so the command that
/// changed the row returns at once; the intake lands in the catalog under
/// the board lock when the model answers. Nothing is started while the
/// row's catalog entry already describes its current text.
pub fn spawn_item_intake(root: &Path, issue: &Issue) {
    if std::env::var_os("AGENT_DO_STEWARD_INTERNAL_SEAL").is_some_and(|v| v == "1") {
        return;
    }
    if issue.status == IssueStatus::Done {
        return;
    }
    if let CatalogLoad::Present(catalog) = load_catalog(root) {
        if catalog.items.get(&issue.id).is_some_and(|entry| {
            entry.content_hash == item_content_hash(issue)
                && !codebase_stale(issue, entry, &head_blobs(root))
        }) {
            return;
        }
    }
    let Some(mut command) = intake_command(root) else {
        return;
    };
    if let Some(runtime) = author_runtime(&std::env::vars().collect()) {
        command.arg("--author-runtime").arg(runtime);
    }
    let _ = command
        .arg("--item")
        .arg(&issue.id)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
}

fn author_runtime(env: &HashMap<String, String>) -> Option<String> {
    let known = [
        "antigravity",
        "codex",
        "opencode",
        "cursor",
        "amp",
        "droid",
        "claude",
    ];
    if let Some(runtime) = env.get("AGENT_DO_HOOK_RUNTIME") {
        if known.contains(&runtime.as_str()) {
            return Some(runtime.clone());
        }
    }
    for (runtime, names) in [
        ("antigravity", &["ANTIGRAVITY_CONVERSATION_ID"][..]),
        ("codex", &["CODEX_THREAD_ID"][..]),
        ("opencode", &["OPENCODE_SESSION_ID"][..]),
        ("cursor", &["CURSOR_SESSION_ID", "CURSOR_TRACE_ID"][..]),
        ("amp", &["AMP_THREAD_ID", "AMP_CURRENT_THREAD_ID"][..]),
        ("droid", &["DROID_SESSION_ID", "FACTORY_SESSION_ID"][..]),
        ("claude", &["CLAUDE_SESSION_ID", "CLAUDECODE"][..]),
    ] {
        if names
            .iter()
            .any(|name| env.get(*name).is_some_and(|v| !v.trim().is_empty()))
        {
            return Some(runtime.to_string());
        }
    }
    None
}

/// `manna sync`: bring the whole catalog current and wait for it. Every
/// stale row is taken in, then the whole-board Steward pass runs. The result
/// is a receipt for the sync output and never a reason for sync to fail.
pub fn run_board_intake(root: &Path, issues: &[Issue]) -> Value {
    let snapshot = resolve_steward_snapshot(root, issues);
    if !snapshot.needs_warm {
        return json!({"ran": false, "warm": true, "catalog": STEWARD_CATALOG_FILE});
    }
    let Some(mut command) = intake_command(root) else {
        return json!({
            "ran": false,
            "skipped": "ai_disabled_or_unconfigured",
            "stale_items": snapshot.stale_items,
            "catalog": STEWARD_CATALOG_FILE,
        });
    };
    let output = match command
        .arg("--json")
        .stdin(Stdio::null())
        .stderr(Stdio::piped())
        .stdout(Stdio::piped())
        .output()
    {
        Ok(output) => output,
        Err(error) => {
            return json!({"ran": false, "error": format!("steward intake did not start: {error}")})
        }
    };
    match serde_json::from_slice::<Value>(&output.stdout) {
        Ok(receipt) if receipt.is_object() => receipt,
        _ => json!({
            "ran": false,
            "error": format!(
                "steward intake returned no receipt (exit {:?}): {}",
                output.status.code(),
                String::from_utf8_lossy(&output.stderr).trim()
            ),
        }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    fn issue(id: &str, title: &str) -> Issue {
        let mut issue = Issue::new(id.to_string(), title.to_string()).unwrap();
        issue.description = Some(format!("{title} description"));
        issue
    }

    fn entry(issue: &Issue, circuit: &str) -> CatalogItem {
        CatalogItem {
            content_hash: item_content_hash(issue),
            author_family: None,
            codebase_hash: None,
            codebase_paths: None,
            steward_revised_from: None,
            steward_revised_to: None,
            work_kind: WorkKind::Build,
            display_title: issue.title.clone(),
            summary: "One sentence.".to_string(),
            priority: Priority::P2,
            circuit: circuit.to_string(),
            footprint: Footprint {
                paths: vec!["src/roster/RosterView.swift".to_string()],
                shared_surfaces: vec!["app/App.xcodeproj/project.pbxproj".to_string()],
                live_surfaces: Vec::new(),
            },
            readiness: Readiness::Ready,
            staffing: Some(CatalogStaffing {
                intent: "engineering".to_string(),
                actor: Some("builder".to_string()),
                runtime: Some("codex".to_string()),
                tier: Some("flagship".to_string()),
                level: Some("high".to_string()),
                rationale: Some("Core logic work.".to_string()),
            }),
            findings: Vec::new(),
            model: Some("openrouter/openai/gpt-6.1-terra".to_string()),
            updated_at: Some("2026-12-03T05:00:00Z".to_string()),
        }
    }

    #[test]
    fn author_provenance_covers_all_registered_runtimes() {
        for (runtime, names) in [
            ("antigravity", vec!["ANTIGRAVITY_CONVERSATION_ID"]),
            ("codex", vec!["CODEX_THREAD_ID"]),
            ("opencode", vec!["OPENCODE_SESSION_ID"]),
            ("cursor", vec!["CURSOR_SESSION_ID", "CURSOR_TRACE_ID"]),
            ("amp", vec!["AMP_THREAD_ID", "AMP_CURRENT_THREAD_ID"]),
            ("droid", vec!["DROID_SESSION_ID", "FACTORY_SESSION_ID"]),
            ("claude", vec!["CLAUDE_SESSION_ID", "CLAUDECODE"]),
        ] {
            for name in names {
                let mut env = HashMap::from([(name.into(), "identity".into())]);
                assert_eq!(author_runtime(&env).as_deref(), Some(runtime));
                env.insert("AGENT_DO_HOOK_RUNTIME".into(), "claude".into());
                assert_eq!(author_runtime(&env).as_deref(), Some("claude"));
            }
        }
        assert_eq!(author_runtime(&HashMap::new()), None);
    }

    #[test]
    fn codebase_hash_expands_directories_and_preserves_claimed_work() {
        let mut issue = issue("mn-aaaaaa", "Change source");
        issue.prompt = Some(".handoff/test.md".into());
        issue.handoff_digest = Some("sha256:sealed".into());
        let mut entry = entry(&issue, "");
        entry.codebase_paths = Some(vec!["src".into(), "future.py".into()]);
        let mut blobs = BTreeMap::from([("src/owner.py".into(), "abc".into())]);
        entry.codebase_hash = Some(short_digest("future.py\0missing\nsrc/owner.py\0abc\n"));
        assert!(!codebase_stale(&issue, &entry, &blobs));
        blobs.insert("unrelated.py".into(), "other".into());
        assert!(!codebase_stale(&issue, &entry, &blobs));
        blobs.insert("src/owner.py".into(), "changed".into());
        assert!(codebase_stale(&issue, &entry, &blobs));
        issue.claimed_by = Some("worker".into());
        assert!(!codebase_stale(&issue, &entry, &blobs));
    }

    fn catalog(issues: &[Issue], rows: Vec<(&Issue, &str)>) -> StewardCatalog {
        let mut catalog = StewardCatalog::empty();
        catalog.board.hash = board_state_hash(issues);
        catalog.board.circuits = vec![
            StewardCircuitFile {
                id: "roster-ux".to_string(),
                label: "Roster UX".to_string(),
                summary: "Roster work.".to_string(),
            },
            StewardCircuitFile {
                id: "host-link".to_string(),
                label: "Host Link".to_string(),
                summary: "Transport work.".to_string(),
            },
        ];
        for (issue, circuit) in rows {
            catalog
                .items
                .insert(issue.id.clone(), entry(issue, circuit));
        }
        catalog
    }

    #[test]
    fn catalog_round_trips_through_the_tracked_file_byte_for_byte() {
        let a = issue("mn-aaaaaa", "Add Lead view sorting");
        let b = issue("mn-bbbbbb", "Fix admission lane");
        let issues = vec![a.clone(), b.clone()];
        let mut written = catalog(&issues, vec![(&a, "roster-ux"), (&b, "host-link")]);
        written.board.findings.push(StewardFinding {
            kind: "duplicate".to_string(),
            severity: "warn".to_string(),
            ids: vec![a.id.clone(), b.id.clone()],
            summary: "Same change asked twice.".to_string(),
        });
        let board = TempDir::new().unwrap();
        fs::create_dir_all(board.path().join(".manna")).unwrap();
        let text = written.to_canonical_json().unwrap();
        fs::write(catalog_path(board.path()), &text).unwrap();

        let CatalogLoad::Present(read) = load_catalog(board.path()) else {
            panic!("catalog did not load");
        };
        assert_eq!(read, written);
        assert_eq!(read.to_canonical_json().unwrap(), text);
        assert!(text.ends_with("}\n"));
        // Sorted keys: the envelope reads board, items, schema.
        let board_at = text.find("\"board\"").unwrap();
        let items_at = text.find("\"items\"").unwrap();
        let schema_at = text.find("\"schema\"").unwrap();
        assert!(board_at < items_at && items_at < schema_at);
    }

    /// `tests/fixtures/steward-catalog-v3.json` was written by the Python
    /// writer (`serve/steward.py::canonical_json`). Reading it and writing it
    /// back must reproduce it exactly: both sides emit one canonical form,
    /// non-ASCII text, explicit nulls, and empty containers included.
    /// `tests/test_manna_steward.py` holds the Python half of this proof.
    #[test]
    fn python_written_fixture_round_trips_to_identical_bytes() {
        let fixture = include_str!("../tests/fixtures/steward-catalog-v3.json");
        let catalog = StewardCatalog::parse(fixture).unwrap();
        assert!(catalog.invalid_items.is_empty());
        assert_eq!(catalog.items.len(), 4);
        assert_eq!(catalog.to_canonical_json().unwrap(), fixture);

        let lead = &catalog.items["mn-aaaaaa"];
        assert_eq!(lead.work_kind, WorkKind::Build);
        assert_eq!(lead.priority, Priority::P1);
        assert_eq!(
            lead.footprint.shared_surfaces,
            vec!["app/App.xcodeproj/project.pbxproj".to_string()]
        );
        assert_eq!(lead.staffing.as_ref().unwrap().intent, "engineering");
        let check = &catalog.items["mn-bbbbbb"];
        assert_eq!(check.work_kind, WorkKind::Check);
        assert_eq!(check.readiness, Readiness::NeedsSpec);
        assert_eq!(check.findings[0].kind, "park_as_dream");
        assert_eq!(check.staffing.as_ref().unwrap().runtime, None);
        assert_eq!(catalog.items["mn-cccccc"].work_kind, WorkKind::Dream);
        assert!(catalog.items["mn-cccccc"].staffing.is_none());
        let live = &catalog.items["mn-dddddd"];
        assert_eq!(live.work_kind, WorkKind::LiveRun);
        assert_eq!(
            live.footprint.live_surfaces,
            ["staging_db", "paid_llm_batch"]
        );
        assert!(live.footprint.all_paths().is_empty());
        let driver: WorkKind = serde_json::from_str("\"serial_driver\"").unwrap();
        assert_eq!(driver, WorkKind::SerialDriver);
    }

    #[test]
    fn legacy_catalogs_default_live_surfaces_and_remain_fresh_until_rewarmed() {
        let fixture = include_str!("../tests/fixtures/steward-catalog-v2.json");
        let mut legacy = StewardCatalog::parse(fixture).unwrap();
        assert!(legacy.invalid_items.is_empty());
        assert!(legacy
            .items
            .values()
            .all(|entry| entry.footprint.live_surfaces.is_empty()));
        let a = issue("mn-aaaaaa", "Legacy ticket");
        let b = issue("mn-bbbbbb", "Another legacy ticket");
        let issues = vec![a.clone(), b.clone()];
        for row in &issues {
            legacy.items.get_mut(&row.id).unwrap().content_hash =
                item_hash_with_prefix(row, "steward-item/2");
        }
        legacy.board.hash = board_hash_with_prefixes(&issues, "steward-board/2", "steward-item/2");
        for partial in [false, true] {
            if partial {
                legacy.schema = STEWARD_CATALOG_SCHEMA.to_string();
                legacy.items.get_mut(&a.id).unwrap().content_hash = item_content_hash(&a);
            }
            let snapshot = resolve_catalog_snapshot(&CatalogLoad::Present(legacy.clone()), &issues);
            assert!(snapshot.fresh && snapshot.needs_warm && snapshot.error.is_none());
            assert_eq!(snapshot.stale_items, 0);
            assert!(snapshot.items.values().all(|row| row.fresh));
            let mut edited = b.clone();
            edited.handoff_digest = Some("sha256:changed".into());
            let changed = resolve_catalog_snapshot(
                &CatalogLoad::Present(legacy.clone()),
                &[a.clone(), edited],
            );
            assert!(!changed.items[&b.id].fresh);
            assert_eq!(changed.stale_items, 1);
        }
        legacy.items.get_mut(&b.id).unwrap().content_hash = item_content_hash(&b);
        legacy.board.hash = board_state_hash(&issues);
        let warmed = resolve_catalog_snapshot(&CatalogLoad::Present(legacy), &issues);
        assert!(warmed.fresh && !warmed.needs_warm);
    }

    #[test]
    fn absent_wrong_schema_and_damaged_rows_never_supply_facts() {
        let board = TempDir::new().unwrap();
        fs::create_dir_all(board.path().join(".manna")).unwrap();
        let a = issue("mn-aaaaaa", "Add Lead view sorting");
        let issues = vec![a.clone()];
        assert_eq!(load_catalog(board.path()), CatalogLoad::Absent);
        let absent = resolve_steward_snapshot(board.path(), &issues);
        assert!(!absent.present && !absent.fresh && absent.needs_warm);
        assert_eq!(absent.stale_items, 1);

        fs::write(
            catalog_path(board.path()),
            "{\"schema\": \"steward-catalog/1\", \"items\": {}}\n",
        )
        .unwrap();
        let old = resolve_steward_snapshot(board.path(), &issues);
        assert!(!old.present && !old.fresh);
        assert!(old.error.as_deref().unwrap().contains("steward-catalog/3"));

        fs::write(catalog_path(board.path()), "<<<<<<< ours\n{}\n").unwrap();
        assert!(matches!(
            load_catalog(board.path()),
            CatalogLoad::Invalid(_)
        ));

        // One damaged row costs that row only.
        let good = serde_json::to_value(entry(&a, "roster-ux")).unwrap();
        let text = json!({
            "schema": STEWARD_CATALOG_SCHEMA,
            "board": {"hash": board_state_hash(&issues)},
            "items": {"mn-aaaaaa": good, "mn-zzzzzz": {"work_kind": "teleport"}},
        })
        .to_string();
        let parsed = StewardCatalog::parse(&text).unwrap();
        assert_eq!(parsed.invalid_items, vec!["mn-zzzzzz".to_string()]);
        assert!(parsed.items.contains_key("mn-aaaaaa"));
    }

    #[test]
    fn content_hash_invalidates_one_row_when_its_text_or_seal_changes() {
        let a = issue("mn-aaaaaa", "Add Lead view sorting");
        let b = issue("mn-bbbbbb", "Fix admission lane");
        let issues = vec![a.clone(), b.clone()];
        let load =
            CatalogLoad::Present(catalog(&issues, vec![(&a, "roster-ux"), (&b, "host-link")]));
        let fresh = resolve_catalog_snapshot(&load, &issues);
        assert!(fresh.present && fresh.fresh && fresh.stale_items == 0);
        assert!(fresh.items["mn-aaaaaa"].fresh && fresh.items["mn-bbbbbb"].fresh);

        for mutate in [
            (|row: &mut Issue| row.title.push_str(" and grouping")) as fn(&mut Issue),
            |row: &mut Issue| row.description = Some("Rewritten scope.".to_string()),
            |row: &mut Issue| row.handoff_digest = Some("sha256:feed".to_string()),
            |row: &mut Issue| row.issue_type = IssueType::Track,
        ] {
            let mut edited = a.clone();
            mutate(&mut edited);
            assert_ne!(item_content_hash(&edited), item_content_hash(&a));
            let after = vec![edited, b.clone()];
            let stale = resolve_catalog_snapshot(&load, &after);
            assert!(stale.present && !stale.fresh && stale.needs_warm);
            assert_eq!(stale.stale_items, 1);
            assert!(!stale.items["mn-aaaaaa"].fresh);
            assert!(stale.items["mn-bbbbbb"].fresh);
            let row = stale.item_value("mn-aaaaaa").unwrap();
            assert_eq!(row["fresh"], json!(false));
        }
    }

    #[test]
    fn claims_closes_and_blocker_edits_leave_the_board_hash_alone() {
        let a = issue("mn-aaaaaa", "Add Lead view sorting");
        let b = issue("mn-bbbbbb", "Fix admission lane");
        let before = board_state_hash(&[a.clone(), b.clone()]);

        let mut claimed = a.clone();
        claimed.status = IssueStatus::InProgress;
        claimed.claimed_by = Some("worker".to_string());
        let mut blocked = b.clone();
        blocked.blocked_by = vec![a.id.clone()];
        assert_eq!(board_state_hash(&[claimed, blocked]), before);
        let mut done = a.clone();
        done.status = IssueStatus::Done;
        assert_eq!(board_state_hash(&[done, b.clone()]), before);

        let mut moved = b.clone();
        moved.track = Some("mn-track1".to_string());
        assert_ne!(board_state_hash(&[a.clone(), moved]), before);
        let c = issue("mn-cccccc", "New ticket");
        assert_ne!(board_state_hash(&[a.clone(), b.clone(), c]), before);
        let mut dream = issue("mn-dddddd", "A spark");
        dream.issue_type = IssueType::Dream;
        assert_eq!(board_state_hash(&[a, b, dream]), before);
    }

    #[test]
    fn row_value_carries_footprint_and_never_staffing() {
        let a = issue("mn-aaaaaa", "Add Lead view sorting");
        let issues = vec![a.clone()];
        let load = CatalogLoad::Present(catalog(&issues, vec![(&a, "roster-ux")]));
        let snapshot = resolve_catalog_snapshot(&load, &issues);
        let row = snapshot.item_value("mn-aaaaaa").unwrap();
        assert_eq!(row["circuit_label"], json!("Roster UX"));
        assert_eq!(row["work_kind"], json!("build"));
        assert_eq!(row["readiness"], json!("ready"));
        assert_eq!(row["priority"], json!("p2"));
        assert_eq!(
            row["touch_paths"],
            json!([
                "src/roster/RosterView.swift",
                "app/App.xcodeproj/project.pbxproj"
            ])
        );
        assert_eq!(
            row["footprint"]["shared_surfaces"],
            json!(["app/App.xcodeproj/project.pbxproj"])
        );
        assert!(row.get("staffing").is_none());
        assert!(!row.to_string().contains("\"actor\""));
        assert_eq!(snapshot.circuits.len(), 1);
        assert_eq!(snapshot.circuits[0].open, 1);
    }

    #[test]
    fn findings_and_missing_blockers_are_filtered_against_the_live_board() {
        let a = issue("mn-aaaaaa", "Add Lead view sorting");
        let mut b = issue("mn-bbbbbb", "Add sweep sheet");
        let c = issue("mn-cccccc", "Design first ticket");
        let issues = vec![a.clone(), b.clone(), c.clone()];
        let mut written = catalog(
            &issues,
            vec![(&a, "roster-ux"), (&b, "roster-ux"), (&c, "host-link")],
        );
        written.board.missing_blockers = vec![
            StewardMissingBlocker {
                id: b.id.clone(),
                blocked_by: a.id.clone(),
                rationale: "Sheet builds on the sorted view.".to_string(),
            },
            StewardMissingBlocker {
                id: a.id.clone(),
                blocked_by: b.id.clone(),
                rationale: "Reverse edge would cycle.".to_string(),
            },
        ];
        written.board.findings = vec![StewardFinding {
            kind: "bad_blocker".to_string(),
            severity: "warn".to_string(),
            ids: vec![b.id.clone(), a.id.clone()],
            summary: "Edge looks inverted.".to_string(),
        }];
        let item = written.items.get_mut(&c.id).unwrap();
        item.readiness = Readiness::NeedsSpec;
        item.findings = vec![ItemFinding {
            kind: "park_as_dream".to_string(),
            severity: "warn".to_string(),
            summary: "Ticket says design first.".to_string(),
        }];
        let load = CatalogLoad::Present(written);

        let open = resolve_catalog_snapshot(&load, &issues);
        assert_eq!(open.missing_blockers.len(), 1);
        assert_eq!(open.missing_blockers[0].id, b.id);
        // No edge exists yet, so the bad_blocker finding has nothing to show.
        let kinds: Vec<&str> = open.findings.iter().map(|f| f.kind.as_str()).collect();
        assert_eq!(kinds, vec!["park_as_dream"]);
        assert_eq!(open.findings[0].ids, vec![c.id.clone()]);
        assert_eq!(
            open.item_value(&c.id).unwrap()["readiness"],
            json!("needs_spec")
        );

        b.blocked_by = vec![a.id.clone()];
        let applied = resolve_catalog_snapshot(&load, &[a.clone(), b.clone(), c.clone()]);
        assert!(applied.missing_blockers.is_empty());
        assert!(applied.findings.iter().any(|f| f.kind == "bad_blocker"));
        // Blocker edits do not make the catalog stale.
        assert!(applied.fresh);
    }

    #[test]
    fn missing_blocker_snapshot_holds_dispatch_until_the_blocker_is_done() {
        let mut blocker = issue("mn-aaaaaa", "Build prerequisite");
        let dependent = issue("mn-bbbbbb", "Build dependent");
        let mut written = catalog(
            &[blocker.clone(), dependent.clone()],
            vec![(&blocker, "main"), (&dependent, "main")],
        );
        // Disjoint paths prove that the hold comes from the board-level edge.
        for (id, entry) in &mut written.items {
            entry.footprint.paths = vec![format!("src/{id}.rs")];
            entry.footprint.shared_surfaces.clear();
        }
        written.board.missing_blockers.push(StewardMissingBlocker {
            id: dependent.id.clone(),
            blocked_by: blocker.id.clone(),
            rationale: "Dependent consumes the prerequisite.".into(),
        });
        let load = CatalogLoad::Present(written);
        for status in [
            IssueStatus::Open,
            IssueStatus::InProgress,
            IssueStatus::Done,
        ] {
            blocker.status = status.clone();
            let issues = [blocker.clone(), dependent.clone()];
            let snapshot = resolve_catalog_snapshot(&load, &issues);
            let all: Vec<Value> = issues
                .iter()
                .map(|issue| {
                    let mut row = serde_json::to_value(issue).unwrap();
                    row["steward"] = snapshot.item_value(&issue.id).unwrap_or(Value::Null);
                    row
                })
                .collect();
            let state = json!({"root":"/board/a", "board":{"board_id":"mb-a"},
                "all": all, "steward":snapshot.to_value(),
                "coord":{"observed":true,"claims":[]},"peers":[]});
            let plan = crate::plan::derive(&[state]);
            let waiting = plan["waves"][0]["waiting"].as_array().unwrap();
            if status == IssueStatus::Done {
                assert!(waiting.is_empty());
                assert_eq!(
                    plan["waves"][0]["launchable_builders"][0]["id"],
                    dependent.id
                );
            } else {
                assert_eq!(waiting.len(), 1);
                assert_eq!(waiting[0]["id"], dependent.id);
                assert_eq!(waiting[0]["dispatch_reason"], "suspected_missing_blocker");
            }
        }
    }
}

//! Content-hashed Manna Board Steward cache reader (`~/.agent-do/manna/steward-cache/`).
//!
//! Attaches AI-derived cross-track `circuits`, per-item `touch_paths` (for
//! collision-free War Plan wave packing without fake `blocked_by` locks),
//! cycle-checked `missing_blockers`, and board hygiene `findings` in under a
//! millisecond during `manna state --json` without mutating `.manna/issues.jsonl`.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::issue::{Issue, IssueStatus, IssueType};
use crate::staffing::board_cache_hash;

const STEWARD_SCHEMA_PREFIX: &str = "steward-board/1";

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
pub struct StewardItemEntry {
    #[serde(default)]
    pub circuit: String,
    #[serde(default)]
    pub circuit_label: String,
    #[serde(default)]
    pub touch_paths: Vec<String>,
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

#[derive(Debug, Clone, Default, Deserialize)]
struct StewardCacheFile {
    #[serde(default)]
    hash: String,
    #[serde(default)]
    updated_at: Option<String>,
    #[serde(default)]
    model: Option<String>,
    #[serde(default)]
    circuits: Vec<StewardCircuitFile>,
    #[serde(default)]
    items: HashMap<String, StewardItemEntry>,
    #[serde(default)]
    missing_blockers: Vec<StewardMissingBlocker>,
    #[serde(default)]
    findings: Vec<StewardFinding>,
}

#[derive(Debug, Clone, Default)]
pub struct ResolvedStewardCircuit {
    pub id: String,
    pub label: String,
    pub summary: String,
    pub open: usize,
}

#[derive(Debug, Clone, Default)]
pub struct StewardSnapshot {
    pub present: bool,
    pub fresh: bool,
    pub needs_warm: bool,
    pub updated_at: Option<String>,
    pub model: Option<String>,
    pub circuits: Vec<ResolvedStewardCircuit>,
    pub items: HashMap<String, StewardItemEntry>,
    pub missing_blockers: Vec<StewardMissingBlocker>,
    pub findings: Vec<StewardFinding>,
}

impl StewardSnapshot {
    pub fn item_value(&self, issue_id: &str) -> Option<Value> {
        let entry = self.items.get(issue_id)?;
        Some(json!({
            "circuit": entry.circuit,
            "circuit_label": entry.circuit_label,
            "touch_paths": entry.touch_paths,
        }))
    }

    pub fn to_value(&self) -> Value {
        json!({
            "present": self.present,
            "fresh": self.fresh,
            "updated_at": self.updated_at,
            "model": self.model,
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

fn agent_do_home() -> Option<PathBuf> {
    if let Ok(raw) = std::env::var("AGENT_DO_HOME") {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            return Some(PathBuf::from(trimmed));
        }
    }
    std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".agent-do"))
}

pub fn board_state_hash(issues: &[Issue]) -> String {
    let mut active: Vec<&Issue> = issues
        .iter()
        .filter(|i| i.status != IssueStatus::Done && i.issue_type != IssueType::Dream)
        .collect();
    active.sort_by(|a, b| a.id.cmp(&b.id));

    let mut parts = Vec::with_capacity(active.len() + 1);
    parts.push(STEWARD_SCHEMA_PREFIX.to_string());
    for issue in active {
        let mut blocked: Vec<&str> = issue
            .blocked_by
            .iter()
            .map(String::as_str)
            .filter(|s| !s.is_empty())
            .collect();
        blocked.sort_unstable();
        let blocked_joined = blocked.join(",");
        let kind = issue.issue_type.to_string();
        let status = issue.status.to_string();
        let track = issue.track.as_deref().unwrap_or("");
        let title = issue.title.trim();
        let desc = issue.description.as_deref().unwrap_or("").trim();
        let handoff = issue.handoff_digest.as_deref().unwrap_or("").trim();
        parts.push(format!(
            "{}\x1f{kind}\x1f{status}\x1f{track}\x1f{blocked_joined}\x1f{title}\x1f{desc}\x1f{handoff}",
            issue.id
        ));
    }
    let mut hasher = Sha256::new();
    hasher.update(parts.join("\0").as_bytes());
    format!("{:x}", hasher.finalize())[..16].to_string()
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

pub fn resolve_steward_snapshot(root: &Path, issues: &[Issue]) -> StewardSnapshot {
    let Some(home) = agent_do_home() else {
        return StewardSnapshot::default();
    };
    resolve_steward_snapshot_at(&home, root, issues)
}

pub fn resolve_steward_snapshot_at(home: &Path, root: &Path, issues: &[Issue]) -> StewardSnapshot {
    let actionable_items: HashMap<&str, &Issue> = issues
        .iter()
        .filter(|i| i.status != IssueStatus::Done && i.issue_type == IssueType::Item)
        .map(|i| (i.id.as_str(), i))
        .collect();
    if actionable_items.is_empty() {
        return StewardSnapshot {
            present: false,
            fresh: true,
            needs_warm: false,
            ..StewardSnapshot::default()
        };
    }

    let expected_hash = board_state_hash(issues);
    let path = home
        .join("manna")
        .join("steward-cache")
        .join(format!("{}.json", board_cache_hash(root)));
    let Ok(text) = fs::read_to_string(path) else {
        return StewardSnapshot {
            present: false,
            fresh: false,
            needs_warm: true,
            ..StewardSnapshot::default()
        };
    };
    let Ok(parsed) = serde_json::from_str::<StewardCacheFile>(&text) else {
        return StewardSnapshot {
            present: false,
            fresh: false,
            needs_warm: true,
            ..StewardSnapshot::default()
        };
    };

    let fresh = parsed.hash == expected_hash;
    let mut items = HashMap::new();
    let mut circuit_counts: HashMap<String, usize> = HashMap::new();
    for (id, entry) in parsed.items {
        if actionable_items.contains_key(id.as_str()) && !entry.circuit.is_empty() {
            *circuit_counts.entry(entry.circuit.clone()).or_insert(0) += 1;
            items.insert(id, entry);
        }
    }

    let mut circuits: Vec<(usize, ResolvedStewardCircuit)> = parsed
        .circuits
        .into_iter()
        .enumerate()
        .filter_map(|(idx, c)| {
            let open = circuit_counts.get(&c.id).copied().unwrap_or(0);
            (open > 0).then_some((
                idx,
                ResolvedStewardCircuit {
                    id: c.id,
                    label: c.label,
                    summary: c.summary,
                    open,
                },
            ))
        })
        .collect();
    circuits.sort_by(|a, b| b.1.open.cmp(&a.1.open).then_with(|| a.0.cmp(&b.0)));
    let resolved_circuits: Vec<ResolvedStewardCircuit> =
        circuits.into_iter().map(|(_, c)| c).collect();

    // Live-filter missing_blockers so an applied blocker or newly claimed/closed
    // item disappears immediately without waiting for the background re-warm.
    let mut adj: HashMap<String, HashSet<String>> = HashMap::new();
    for (id, issue) in &actionable_items {
        for blk in &issue.blocked_by {
            if actionable_items.contains_key(blk.as_str()) && blk != id {
                adj.entry((*id).to_string()).or_default().insert(blk.clone());
            }
        }
    }
    let mut missing_blockers = Vec::new();
    for cand in parsed.missing_blockers {
        let Some(from_issue) = actionable_items.get(cand.id.as_str()) else {
            continue;
        };
        if !actionable_items.contains_key(cand.blocked_by.as_str())
            || cand.id == cand.blocked_by
            || from_issue.status == IssueStatus::InProgress
            || has_path(&adj, &cand.id, &cand.blocked_by)
            || has_path(&adj, &cand.blocked_by, &cand.id)
        {
            continue;
        }
        adj.entry(cand.id.clone())
            .or_default()
            .insert(cand.blocked_by.clone());
        missing_blockers.push(cand);
    }

    let findings = parsed
        .findings
        .into_iter()
        .filter(|f| {
            let valid_ids: Vec<&String> = f
                .ids
                .iter()
                .filter(|id| actionable_items.contains_key(id.as_str()))
                .collect();
            if f.kind == "duplicate" {
                valid_ids.len() >= 2
            } else {
                !valid_ids.is_empty()
            }
        })
        .collect();

    StewardSnapshot {
        present: true,
        fresh,
        needs_warm: !fresh,
        updated_at: parsed.updated_at,
        model: parsed.model,
        circuits: resolved_circuits,
        items,
        missing_blockers,
        findings,
    }
}

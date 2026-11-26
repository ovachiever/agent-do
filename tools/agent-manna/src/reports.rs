//! Read projections over existing submissions and lifecycle records. No report
//! store: managed text stays in ManagedRecord; optional ordinary reports live
//! once in the lifecycle journal, using the same Submission model.

use std::collections::BTreeMap;
use std::path::Path;

use serde_json::{json, Value};

use crate::error::MannaError;
use crate::issue::Issue;
use crate::managed::{
    IntentFile, LifecycleEvent, ManagedFile, ManagedRecord, ManagedStore, Submission,
};
use crate::store::MannaStore;

pub const CONTRACT: &str = "manna-reports/1";
pub const EVENT_CONTRACT: &str = "manna-report-event/1";

pub struct ReportSnapshot {
    pub(crate) managed: ManagedFile,
    board_id: Option<String>,
    events: BTreeMap<String, Vec<LifecycleEvent>>,
    ordinary: BTreeMap<String, Vec<Submission>>,
    intents: IntentFile,
}

impl ReportSnapshot {
    /// Read the sources together under the existing board transaction lock.
    /// State calls this once per board, never once per roster row.
    pub fn load(root: &Path) -> Result<Self, String> {
        MannaStore::new(root)
            .with_board_lock(|| Self::read(root).map_err(MannaError::MutationRejected))
            .map_err(|error| error.to_string())
    }

    fn read(root: &Path) -> Result<Self, String> {
        let store = ManagedStore::new(root);
        let mut events: BTreeMap<String, Vec<LifecycleEvent>> = BTreeMap::new();
        let mut ordinary: BTreeMap<String, Vec<Submission>> = BTreeMap::new();
        for event in store.events()? {
            if event.action == "report" {
                let report: Submission = serde_json::from_value(
                    event
                        .detail
                        .as_ref()
                        .and_then(|detail| detail.get("report"))
                        .cloned()
                        .unwrap_or(Value::Null),
                )
                .map_err(|error| {
                    format!("ordinary report {} is unreadable: {}", event.txn, error)
                })?;
                if report.key()
                    != event
                        .detail
                        .as_ref()
                        .and_then(|d| d.get("submission"))
                        .and_then(Value::as_str)
                        .unwrap_or("")
                    || Some(report.attempt) != event.attempt
                    || report.by != event.actor
                {
                    return Err(format!(
                        "ordinary report {} has inconsistent attribution",
                        event.txn
                    ));
                }
                ordinary
                    .entry(event.issue_id.clone())
                    .or_default()
                    .push(report);
            }
            events
                .entry(event.issue_id.clone())
                .or_default()
                .push(event);
        }
        Ok(Self {
            managed: store.load_managed()?,
            board_id: crate::federation::load_manifest(root, None)?
                .map(|manifest| manifest.board_id),
            events,
            ordinary,
            intents: store.load_intents()?,
        })
    }

    fn work(&self, issue: &Issue) -> Value {
        json!({
            "board_id": self.board_id, "issue_id": issue.id,
            "uri": self.board_id.as_ref().map(|board| format!("manna://{}/{}", board, issue.id)),
        })
    }

    fn events_for(&self, issue: &Issue) -> &[LifecycleEvent] {
        self.events.get(&issue.id).map(Vec::as_slice).unwrap_or(&[])
    }

    fn entries(&self, issue: &Issue) -> Vec<(&Submission, Option<&ManagedRecord>)> {
        let mut entries: Vec<_> = self
            .ordinary
            .get(&issue.id)
            .into_iter()
            .flatten()
            .map(|submission| (submission, None))
            .collect();
        if let Some(record) = self.managed.items.get(&issue.id) {
            entries.extend(
                record
                    .history
                    .iter()
                    .map(|submission| (submission, Some(record))),
            );
            entries.extend(
                record
                    .submission
                    .iter()
                    .map(|submission| (submission, Some(record))),
            );
        }
        entries
    }

    fn pending(&self, issue: &Issue) -> Vec<&str> {
        self.intents
            .intents
            .iter()
            .filter(|intent| {
                intent.issue_id == issue.id || intent.issue_id == crate::managed::BOARD_SCOPE
            })
            .map(|intent| intent.txn.as_str())
            .collect()
    }

    fn evidence(&self, issue: &Issue, submission: &Submission) -> Vec<Value> {
        let key = submission.key();
        self.events_for(issue)
            .iter()
            .filter(|event| matches!(event.action.as_str(), "submit" | "report"))
            .filter_map(|event| event.detail.as_ref())
            .filter(|detail| detail.get("submission").and_then(Value::as_str) == Some(&key))
            .filter_map(|detail| detail.get("evidence").and_then(Value::as_array))
            .flatten()
            .cloned()
            .collect()
    }

    fn entry(
        &self,
        issue: &Issue,
        submission: &Submission,
        record: Option<&ManagedRecord>,
    ) -> Value {
        let key = submission.key();
        let current = record
            .map(|record| record.current_submission().is_some_and(|s| s.key() == key))
            .unwrap_or_else(|| {
                !self.managed.items.contains_key(&issue.id)
                    && self
                        .ordinary
                        .get(&issue.id)
                        .and_then(|entries| entries.last())
                        .is_some_and(|s| s.key() == key)
                    && self
                        .events_for(issue)
                        .iter()
                        .rev()
                        .find(|event| event.action == "report")
                        .and_then(|event| event.detail.as_ref())
                        .and_then(|detail| detail.get("claim"))
                        == Some(&json!({"by": issue.claimed_by, "at": issue.claimed_at}))
            });
        let decision = if !self.pending(issue).is_empty() {
            "unavailable"
        } else if !current {
            "superseded"
        } else if let Some(record) = record {
            if submission.status == "correction_requested" {
                "correction_requested"
            } else if submission.status != "submitted" {
                "unknown"
            } else if !record.required.is_empty()
                && record.target.is_some()
                && record.outstanding_checks().is_empty()
            {
                "accepted"
            } else if !record.accepted_checks().is_empty() {
                "partially_accepted"
            } else {
                "awaiting_review"
            }
        } else {
            "not_required"
        };
        json!({
            "id": key, "mode": if record.is_some() { "managed" } else { "unmanaged" },
            "attempt": submission.attempt, "by": submission.by, "at": submission.at,
            "revision": submission.revision, "submission_status": submission.status,
            "decision_status": decision, "current": current,
            "report_bytes": submission.report.len(), "evidence_count": self.evidence(issue, submission).len(),
            "correction_requested": submission.correction.is_some(),
            "read": read_args(&issue.id, Some(&key)),
        })
    }

    pub fn summary(&self, issue: &Issue) -> Value {
        let entries = self.entries(issue);
        json!({
            "contract": CONTRACT, "work": self.work(issue),
            "availability": if self.pending(issue).is_empty() { "available" } else { "incomplete" },
            "mode": if self.managed.items.contains_key(&issue.id) { "managed" } else { "unmanaged" },
            "count": entries.len(),
            "latest": entries.last().map(|(submission, record)| self.entry(issue, submission, *record)),
            "read": read_args(&issue.id, None),
        })
    }

    /// All revision references and consequential events, with exactly one
    /// complete report. Selection by stable key keeps historical reads exact.
    pub fn detail(&self, issue: &Issue, selected: Option<&str>) -> Result<Value, String> {
        let entries = self.entries(issue);
        let choice = match selected {
            Some(key) => Some(
                entries
                    .iter()
                    .find(|(submission, _)| submission.key() == key)
                    .ok_or_else(|| format!("report {} is not recorded on {}", key, issue.id))?,
            ),
            None => entries.last(),
        };
        let report = choice.map(|(submission, record)| {
            let mut detail = self.entry(issue, submission, *record);
            detail["text"] = json!(submission.report);
            detail["correction"] = json!(submission.correction);
            detail["evidence"] = json!(self.evidence(issue, submission));
            let key = submission.key();
            detail["acceptances"] = json!(record.map(|record| record.acceptances.iter()
                .filter(|acceptance| acceptance.submission == key)
                .map(|acceptance| json!({
                    "decision": acceptance,
                    "counts_now": detail["current"] == true && submission.status == "submitted"
                        && self.pending(issue).is_empty() && record.accepted_checks().contains(&acceptance),
                    "evidence_present": !acceptance.evidence.trim().is_empty(),
                })).collect::<Vec<_>>()).unwrap_or_default());
            detail
        });
        let events: Vec<_> = self
            .events_for(issue)
            .iter()
            .map(|event| {
                let key = event
                    .detail
                    .as_ref()
                    .and_then(|d| d.get("submission"))
                    .and_then(Value::as_str);
                let submission = entries
                    .iter()
                    .find(|(submission, _)| Some(submission.key().as_str()) == key);
                json!({
                    "contract": EVENT_CONTRACT, "work": self.work(issue),
                    // Old unkeyed audit lines remain readable but cannot authorize
                    // automatic deduplicated routing. Never manufacture a receipt.
                    "id": if event.txn.is_empty() { None } else { Some(&event.txn) },
                    "action": event.action, "by": event.actor, "at": event.at,
                    "authority": event.authority, "attempt": event.attempt,
                "submission": key,
                "mode": submission.map(|(_, record)| if record.is_some() { "managed" } else { "unmanaged" }),
                    "revision": submission.and_then(|(s, _)| s.revision.as_deref()),
                    "supersedes": event.detail.as_ref().and_then(|d| d.get("supersedes")),
                    "reason": event.reason, "evidence": event.evidence,
                    "check": event.detail.as_ref().and_then(|d| d.get("check")),
                    "target_sha": event.detail.as_ref().and_then(|d| d.get("target_sha")),
                })
            })
            .collect();
        Ok(json!({
            "contract": CONTRACT, "work": self.work(issue), "work_status": issue.status,
            "availability": if self.pending(issue).is_empty() { "available" } else { "incomplete" },
            "pending_transactions": self.pending(issue),
            "selected": report,
            "history": entries.iter().map(|(submission, record)| self.entry(issue, submission, *record)).collect::<Vec<_>>(),
            "events": events,
            "unbound_acceptances": self.managed.items.get(&issue.id).map(|record| record.acceptances.iter()
                .filter(|acceptance| !entries.iter().any(|(s, _)| s.key() == acceptance.submission))
                .collect::<Vec<_>>()).unwrap_or_default(),
        }))
    }
}

fn read_args(id: &str, submission: Option<&str>) -> Vec<String> {
    let mut args = vec!["show".into(), id.into(), "--report".into(), "--json".into()];
    if let Some(key) = submission {
        args.extend(["--submission".into(), key.into()]);
    }
    args
}

pub fn summary(snapshot: &Result<ReportSnapshot, String>, issue: &Issue) -> Value {
    match snapshot {
        Ok(snapshot) => snapshot.summary(issue),
        Err(error) => json!({"contract": CONTRACT, "availability": "unavailable", "reason": error,
            "count": null, "latest": null, "read": read_args(&issue.id, None)}),
    }
}

/// Constant-size estate overview, using the very same per-item decisions as
/// state/show. Estate consumers follow `read` for item references and detail.
pub fn overview(snapshot: &Result<ReportSnapshot, String>, issues: &[Issue]) -> Value {
    let snapshot = match snapshot {
        Ok(snapshot) => snapshot,
        Err(error) => {
            return json!({"contract": CONTRACT, "availability": "unavailable", "reason": error,
            "reported_items": null, "report_count": null, "decisions": null, "read": ["state", "--json"]})
        }
    };
    let mut decisions = BTreeMap::<String, usize>::new();
    let mut reported_items = 0;
    let mut report_count = 0;
    let mut incomplete = false;
    for issue in issues {
        let summary = snapshot.summary(issue);
        incomplete |= summary["availability"] == "incomplete";
        let count = summary["count"].as_u64().unwrap_or(0);
        report_count += count;
        if count > 0 {
            reported_items += 1;
            let decision = summary["latest"]["decision_status"]
                .as_str()
                .unwrap_or("unknown");
            *decisions.entry(decision.into()).or_default() += 1;
        }
    }
    json!({"contract": CONTRACT, "board_id": snapshot.board_id,
        "availability": if incomplete { "incomplete" } else { "available" },
        "reported_items": reported_items, "report_count": report_count, "decisions": decisions,
        "read": ["state", "--json"]})
}

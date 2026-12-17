//! Durable staffing in managed.json. This module computes policy and intents;
//! it never starts a harness, schedules model turns, or owns a session database.
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::issue::{Issue, IssueStatus, IssueType, SessionIdentity};
use crate::managed::{Authority, GrantFile, LifecycleEvent, ManagedFile, ManagedStore};
use crate::responsibility::{self as lead, Capability, Principal};

pub const CONTRACT: &str = "manna-teams/1";
pub const HOST_CONTRACT: &str = "manna-host-observation/1";

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Surface {
    #[default]
    Standalone,
    #[serde(alias = "holy")]
    Host,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Item,
    Team,
    Track,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WorkOrder {
    pub path: String,
    pub digest: String,
}

impl WorkOrder {
    pub fn of(issue: &Issue) -> Result<Self, String> {
        Ok(Self {
            path: issue
                .prompt
                .clone()
                .ok_or("invalid_work: missing work order")?,
            digest: issue
                .handoff_digest
                .clone()
                .ok_or("invalid_work: unsealed work order")?,
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub item: String,
    pub work_order: WorkOrder,
    pub host: String,
    pub runtime: crate::staffing::DispatchRuntime,
    #[serde(default)]
    pub dispatch: Option<crate::staffing::DispatchSpec>,
    pub paths: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    pub contract: String,
    pub board_id: String,
    pub authority_id: String,
    pub operation_id: String,
    pub mode: Mode,
    pub surface: Surface,
    pub selections: Vec<Selection>,
}

impl Plan {
    fn legacy_host_digest(&self) -> String {
        // Preserve the original struct field order: receipt hashes predate
        // the neutral surface spelling. This is read compatibility only.
        #[derive(Serialize)]
        struct LegacyPlan<'a> {
            contract: &'a str,
            board_id: &'a str,
            authority_id: &'a str,
            operation_id: &'a str,
            mode: &'a Mode,
            surface: &'a str,
            selections: &'a [Selection],
        }
        lead::digest(&LegacyPlan {
            contract: &self.contract,
            board_id: &self.board_id,
            authority_id: &self.authority_id,
            operation_id: &self.operation_id,
            mode: &self.mode,
            surface: "holy",
            selections: &self.selections,
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Run {
    pub id: String,
    pub mode: Mode,
    pub selected: Vec<String>,
    pub assignments: Vec<String>,
    pub by: Principal,
    pub at: DateTime<Utc>,
    pub generation: u64,
    pub paused: bool,
    pub reason: Option<String>,
}

/// This is an attested reference into the host's journal, not a copy of its roster.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    pub worker: Principal,
    pub host: String,
    pub runtime: crate::staffing::DispatchRuntime,
    pub conversation: String,
    pub incarnation: String,
    pub roster_entry: Option<String>,
    pub terminal_route: Option<String>,
    pub receipt: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LaunchState {
    Requested,
    Starting,
    Established,
    Unknown,
    Absent,
    Stopped,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Launch {
    pub id: String,
    pub state: LaunchState,
    pub binding: Option<Binding>,
    pub observations: Vec<Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Claim {
    pub item: String,
    pub worker: Principal,
    pub at: DateTime<Utc>,
    pub attempt: u32,
    pub work_order: WorkOrder,
}

impl Claim {
    pub fn of(issue: &Issue, managed: &ManagedFile) -> Result<Self, String> {
        Ok(Self {
            item: issue.id.clone(),
            worker: Principal {
                session: issue.claimed_by.clone().ok_or("claim_missing")?,
                proof: issue.claim_token_hash.clone().ok_or("claim_missing")?,
            },
            at: issue.claimed_at.ok_or("claim_missing")?,
            attempt: managed.items.get(&issue.id).map(|r| r.attempt).unwrap_or(1),
            work_order: WorkOrder::of(issue)?,
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Admission {
    pub operation_id: String,
    pub request_digest: String,
    pub request: Value,
    pub claim: Claim,
    pub checkout: PathBuf,
    pub reservation: Option<Value>,
    pub generation: u64,
}

/// A snapshot MI supplies after its own approval/candidate checks. It is not
/// permission until revalidated inside the board/project/Coord effect lock.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FinalFence {
    pub assignment_id: String,
    pub generation: u64,
    pub run_generations: BTreeMap<String, u64>,
    pub claim: Claim,
    pub reservation_id: String,
    pub reservation_generation: u64,
}

pub fn final_fence(
    state: &TeamState,
    a: &Assignment,
    ad: &Admission,
) -> Result<FinalFence, String> {
    let r = ad
        .reservation
        .as_ref()
        .ok_or("reservation_missing: start never completed")?;
    Ok(FinalFence {
        assignment_id: a.id.clone(),
        generation: a.generation,
        run_generations: state
            .runs
            .values()
            .filter(|run| run.assignments.contains(&a.id))
            .map(|r| (r.id.clone(), r.generation))
            .collect(),
        claim: ad.claim.clone(),
        reservation_id: r["id"].as_str().ok_or("invalid_reservation")?.into(),
        reservation_generation: r["generation"].as_u64().ok_or("invalid_reservation")?,
    })
}

pub fn verify_final(
    state: &TeamState,
    managed: &ManagedFile,
    issues: &[Issue],
    expected: &FinalFence,
) -> Result<(), String> {
    let a = state
        .assignments
        .get(&expected.assignment_id)
        .ok_or("assignment_missing")?;
    let ad = a
        .admissions
        .get(&expected.claim.item)
        .ok_or("admission_missing")?;
    if final_fence(state, a, ad)? != *expected {
        return Err("stale_assignment: final effect fence changed".into());
    }
    let root = item(issues, &a.selection.item)?;
    let reasons = waiting(state, a, root, issues);
    if !reasons.is_empty() {
        return Err(format!("effect_blocked: {}", reasons.join(", ")));
    }
    let current = item(issues, &ad.claim.item)?;
    if current.status != IssueStatus::InProgress || Claim::of(current, managed)? != ad.claim {
        return Err("claim_changed: final effect requires the admitted claim incarnation".into());
    }
    if current.blocked_by.iter().any(|id| {
        !issues
            .iter()
            .any(|i| &i.id == id && i.status == IssueStatus::Done)
    }) {
        return Err("work_waiting: prerequisites changed before final effect".into());
    }
    Ok(())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InterruptionCause {
    Pause,
    Reassessment,
    Prerequisites,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Interruption {
    pub operation_id: String,
    pub launch_id: String,
    pub reason: String,
    pub outcome: Option<String>,
    pub receipt: Option<String>,
    #[serde(default)]
    pub cause: Option<InterruptionCause>,
    #[serde(default)]
    pub superseded_by: Option<String>,
}

impl Interruption {
    pub fn is_pause(&self, assignment: &str) -> bool {
        match self.cause {
            Some(InterruptionCause::Pause) => true,
            Some(_) => false,
            // Rev 1 pause IDs contain the control operation and end with the
            // assignment ID; prerequisite/reassessment IDs end with an event.
            None => {
                self.operation_id.starts_with("interrupt-")
                    && self.operation_id.ends_with(&format!("-{assignment}"))
            }
        }
    }

    fn settled(&self) -> bool {
        matches!(
            self.outcome.as_deref(),
            Some("interrupted" | "waiting" | "not_interruptible")
        )
    }

    fn active(&self, state: &TeamState, a: &Assignment, done: bool) -> bool {
        !done
            && self.launch_id == a.launch.id
            && self.superseded_by.is_none()
            && !self.settled()
            && (!self.is_pause(&a.id) || state.paused(&a.id))
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Prerequisites {
    pub blocked: bool,
    pub dependencies: BTreeMap<String, bool>,
}

impl Prerequisites {
    pub fn of(issue: &Issue, issues: &[Issue]) -> Self {
        Self {
            blocked: issue.status == IssueStatus::Blocked && issue.blocked_by.is_empty(),
            dependencies: issue
                .blocked_by
                .iter()
                .map(|id| {
                    (
                        id.clone(),
                        item(issues, id).is_ok_and(|i| i.status == IssueStatus::Done),
                    )
                })
                .collect(),
        }
    }
    fn ready(&self) -> bool {
        !self.blocked && self.dependencies.values().all(|done| *done)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EligibilityChange {
    pub event_id: String,
    pub item: String,
    pub observed: Prerequisites,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Assignment {
    pub id: String,
    pub run: String,
    pub selection: Selection,
    pub selected_orders: BTreeMap<String, WorkOrder>,
    pub prerequisites: BTreeMap<String, Prerequisites>,
    pub eligibility: Vec<EligibilityChange>,
    pub track: Option<String>,
    pub surface: Surface,
    pub staffing_grant: Option<String>,
    pub attempt: u32,
    pub generation: u64,
    pub launch: Launch,
    pub admissions: BTreeMap<String, Admission>,
    pub interruptions: Vec<Interruption>,
    pub history: Vec<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Operation {
    pub digest: String,
    pub actor: Principal,
    pub result: Value,
}

/// The operator pins a local host journal reader. No model-supplied receipt or
/// PATH lookup is accepted. The reader does authentication to the owning host;
/// core invokes only its read operation with a fixed versioned query on stdin.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Reader {
    pub program: PathBuf,
    pub sha256: String,
    pub home: PathBuf,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TeamState {
    pub contract: String,
    pub board_id: String,
    pub authority_id: String,
    pub runs: BTreeMap<String, Run>,
    pub assignments: BTreeMap<String, Assignment>,
    pub operations: BTreeMap<String, Operation>,
    pub readers: BTreeMap<String, Reader>,
}

impl TeamState {
    pub fn new(board_id: &str, authority_id: &str) -> Self {
        Self {
            contract: CONTRACT.into(),
            board_id: board_id.into(),
            authority_id: authority_id.into(),
            runs: BTreeMap::new(),
            assignments: BTreeMap::new(),
            operations: BTreeMap::new(),
            readers: BTreeMap::new(),
        }
    }

    pub fn validate(&self) -> Result<(), String> {
        if self.contract != CONTRACT || self.board_id.is_empty() || self.authority_id.is_empty() {
            return Err("unsupported_schema: invalid Teams contract or authority".into());
        }
        for (id, a) in &self.assignments {
            if id != &a.id || !self.runs.contains_key(&a.run) || a.attempt == 0 || a.generation == 0
            {
                return Err("invalid_state: orphan or invalid assignment".into());
            }
        }
        for (id, r) in &self.runs {
            if id != &r.id
                || r.generation == 0
                || r.assignments
                    .iter()
                    .any(|id| !self.assignments.contains_key(id))
            {
                return Err("invalid_state: invalid run membership".into());
            }
        }
        Ok(())
    }

    pub fn request(&self, board: &str, authority: &str, contract: &str) -> Result<(), String> {
        if contract != CONTRACT {
            return Err("unsupported_schema: expected manna-teams/1".into());
        }
        if board != self.board_id || authority != self.authority_id {
            return Err("authority_unavailable: wrong canonical project authority".into());
        }
        Ok(())
    }

    pub fn replay(
        &self,
        operation: &str,
        actor: &SessionIdentity,
        digest: &str,
    ) -> Result<Option<Value>, String> {
        lead::validate_operation_id(operation)?;
        if let Some(previous) = self.operations.get(operation) {
            if previous.actor != Principal::of(actor) || previous.digest != digest {
                return Err(
                    "operation_conflict: operation id already names different intent or caller"
                        .into(),
                );
            }
            return Ok(Some(previous.result.clone()));
        }
        Ok(None)
    }

    pub fn record(
        &mut self,
        id: &str,
        actor: &SessionIdentity,
        digest: String,
        result: Value,
    ) -> Value {
        self.operations.insert(
            id.into(),
            Operation {
                digest,
                actor: Principal::of(actor),
                result: result.clone(),
            },
        );
        result
    }

    pub fn paused(&self, assignment: &str) -> bool {
        self.runs
            .values()
            .any(|r| r.paused && r.assignments.iter().any(|id| id == assignment))
    }

    pub fn plan(
        &mut self,
        request: &Plan,
        issues: &[Issue],
        grants: &GrantFile,
        session: &SessionIdentity,
    ) -> Result<Value, String> {
        self.request(&request.board_id, &request.authority_id, &request.contract)?;
        let mut digest = lead::digest(request);
        if request.surface == Surface::Host {
            if let Some(previous) = self.operations.get(&request.operation_id) {
                let legacy = request.legacy_host_digest();
                if previous.digest == legacy {
                    digest = legacy;
                }
            }
        }
        if let Some(result) = self.replay(&request.operation_id, session, &digest)? {
            return Ok(result);
        }
        if request.selections.is_empty()
            || (request.mode != Mode::Team && request.selections.len() != 1)
        {
            return Err(
                "invalid_request: item/track modes need one selection; team needs selected items"
                    .into(),
            );
        }
        let mut selected = BTreeSet::new();
        for selection in &request.selections {
            if !selected.insert(selection.item.clone()) {
                return Err("invalid_request: duplicate selection".into());
            }
            let issue = item(issues, &selection.item)?;
            authorize(session, issue, grants, Capability::Staff)?;
            actionable(issue, request.mode == Mode::Track)?;
            if WorkOrder::of(issue)? != selection.work_order {
                return Err("work_order_revised: selection is stale".into());
            }
            if selection.host.trim().is_empty()
                || selection.paths.is_empty()
                || selection.paths.iter().any(|p| p.trim().is_empty())
            {
                return Err(
                    "invalid_request: execution host and editing paths are required".into(),
                );
            }
        }
        let run_id = format!(
            "run-{}",
            lead::digest(&(&self.board_id, &request.operation_id))
        );
        let mut assignments = Vec::new();
        for selection in &request.selections {
            // The board lock makes overlapping clients converge on the same
            // assignment. Changed execution policy needs an explicit revision.
            if let Some(a) = self.assignments.values().find(|a| {
                a.selection.item == selection.item
                    || a.selected_orders.contains_key(&selection.item)
            }) {
                if a.selection.item != selection.item
                    || a.surface != request.surface
                    || lead::digest(&a.selection) != lead::digest(selection)
                    || (request.mode == Mode::Track)
                        != (item(issues, &a.selection.item)?.issue_type == IssueType::Track)
                {
                    return Err("assignment_conflict: existing assignment has different execution intent; reassess it explicitly".into());
                }
                assignments.push(a.id.clone());
                continue;
            }
            // A one-worker track owns its selected driver, not its children's claims.
            let id = format!(
                "team-assignment-{}",
                lead::digest(&(&self.board_id, &selection.item, &run_id))
            );
            let selected_orders = if request.mode == Mode::Track {
                let mut orders = BTreeMap::new();
                for child in issues.iter().filter(|i| {
                    i.track.as_deref() == Some(selection.item.as_str())
                        && i.issue_type == IssueType::Item
                        && i.status != IssueStatus::Done
                }) {
                    if actionable(child, false).is_ok() {
                        orders.insert(child.id.clone(), WorkOrder::of(child)?);
                    }
                }
                if orders.is_empty() {
                    return Err("invalid_work: track has no actionable selected items".into());
                }
                if self
                    .assignments
                    .values()
                    .any(|a| orders.keys().any(|id| a.selected_orders.contains_key(id)))
                {
                    return Err(
                        "assignment_conflict: selected track children already have workers".into(),
                    );
                }
                orders
            } else {
                BTreeMap::from([(selection.item.clone(), selection.work_order.clone())])
            };
            let assignment = Assignment {
                id: id.clone(),
                run: run_id.clone(),
                selection: selection.clone(),
                prerequisites: selected_orders
                    .keys()
                    .map(|id| Ok((id.clone(), Prerequisites::of(item(issues, id)?, issues))))
                    .collect::<Result<_, String>>()?,
                eligibility: Vec::new(),
                selected_orders,
                track: item(issues, &selection.item)?.track.clone(),
                surface: request.surface.clone(),
                attempt: 1,
                generation: 1,
                staffing_grant: Authority::for_capability(
                    session,
                    item(issues, &selection.item)?,
                    grants,
                    Capability::Staff,
                )
                .grant,
                launch: Launch {
                    id: format!("launch-{id}-1"),
                    state: LaunchState::Requested,
                    binding: None,
                    observations: Vec::new(),
                },
                admissions: BTreeMap::new(),
                interruptions: Vec::new(),
                history: Vec::new(),
            };
            self.assignments.insert(id.clone(), assignment);
            assignments.push(id);
        }
        let run = Run {
            id: run_id.clone(),
            mode: request.mode.clone(),
            selected: selected.into_iter().collect(),
            assignments,
            by: Principal::of(session),
            at: Utc::now(),
            generation: 1,
            paused: false,
            reason: None,
        };
        self.runs.insert(run_id, run.clone());
        Ok(self.record(&request.operation_id, session, digest, json!({"run": run})))
    }

    pub fn control(
        &mut self,
        run_id: &str,
        generation: u64,
        paused: bool,
        reason: &str,
        issues: &[Issue],
        grants: &GrantFile,
        session: &SessionIdentity,
        operation: &str,
    ) -> Result<Value, String> {
        let digest = lead::digest(&(run_id, generation, paused, reason));
        if let Some(result) = self.replay(operation, session, &digest)? {
            return Ok(result);
        }
        let run = self.runs.get(run_id).ok_or("invalid_work: run not found")?;
        if run.generation != generation {
            return Err("stale_generation: run changed".into());
        }
        if reason.trim().is_empty() {
            return Err("invalid_request: control reason is required".into());
        }
        for id in &run.selected {
            authorize(session, item(issues, id)?, grants, Capability::Pause)?;
        }
        let ids = run.assignments.clone();
        let run = self.runs.get_mut(run_id).unwrap();
        run.paused = paused;
        run.generation += 1;
        run.reason = Some(reason.into());
        let result = json!({"run": run, "execution_stopped": false});
        if paused {
            for id in ids {
                let a = self.assignments.get_mut(&id).unwrap();
                if a.launch.state != LaunchState::Requested {
                    a.interruptions.push(Interruption {
                        operation_id: format!("interrupt-{operation}-{id}"),
                        launch_id: a.launch.id.clone(),
                        reason: reason.into(),
                        outcome: None,
                        receipt: None,
                        cause: Some(InterruptionCause::Pause),
                        superseded_by: None,
                    });
                }
            }
        } else {
            for id in ids {
                // Another referencing run may still require the pause. Once
                // all resume, the old request must never rearm on a later pause.
                if !self.paused(&id) {
                    for interruption in &mut self.assignments.get_mut(&id).unwrap().interruptions {
                        if interruption.is_pause(&id) && interruption.superseded_by.is_none() {
                            interruption.superseded_by = Some(operation.into());
                        }
                    }
                }
            }
        }
        Ok(self.record(operation, session, digest, result))
    }

    /// Record deterministic interruption requests for changed scope/instructions.
    /// This neither rewrites an assignment nor releases its claim/reservation.
    pub fn reconcile(&mut self, issues: &[Issue]) -> Vec<String> {
        let mut changed = Vec::new();
        for a in self.assignments.values_mut() {
            let root = item(issues, &a.selection.item).ok();
            let mut reasons = Vec::new();
            for id in a.selected_orders.keys() {
                let Ok(issue) = item(issues, id) else {
                    continue;
                };
                if issue.status == IssueStatus::Done {
                    continue;
                }
                let observed = Prerequisites::of(issue, issues);
                if a.prerequisites.get(id) != Some(&observed) {
                    let event_id = format!("eligibility:{}:{}", a.id, a.eligibility.len() + 1);
                    a.eligibility.push(EligibilityChange {
                        event_id: event_id.clone(),
                        item: id.clone(),
                        observed: observed.clone(),
                    });
                    a.prerequisites.insert(id.clone(), observed.clone());
                    changed.push(event_id.clone());
                    if !observed.ready() && a.admissions.contains_key(id) {
                        a.interruptions.push(Interruption {
                            operation_id: format!("interrupt-{event_id}"),
                            launch_id: a.launch.id.clone(),
                            reason: "admitted_work_prerequisites_changed".into(),
                            outcome: None,
                            receipt: None,
                            cause: Some(InterruptionCause::Prerequisites),
                            superseded_by: None,
                        });
                    }
                }
            }
            if root.is_none_or(|i| {
                i.track != a.track
                    || WorkOrder::of(i).as_ref().ok() != Some(&a.selection.work_order)
            }) {
                reasons.push("work_order_or_scope_revised");
            }
            for ad in a.admissions.values() {
                if item(issues, &ad.claim.item).is_ok_and(|i| i.status == IssueStatus::Done) {
                    continue;
                }
                if item(issues, &ad.claim.item).map_or(true, |i| {
                    i.prompt.as_ref() != Some(&ad.claim.work_order.path)
                        || i.handoff_digest.as_ref() != Some(&ad.claim.work_order.digest)
                        || (i.id != a.selection.item
                            && i.track.as_deref() != Some(a.selection.item.as_str()))
                }) {
                    reasons.push("admitted_work_changed");
                }
            }
            for (id, order) in &a.selected_orders {
                if item(issues, id).map_or(true, |i| {
                    i.status != IssueStatus::Done
                        && (WorkOrder::of(i).as_ref().ok() != Some(order)
                            || (id != &a.selection.item
                                && i.track.as_deref() != Some(a.selection.item.as_str())))
                }) {
                    reasons.push("selected_work_changed");
                }
            }
            if !reasons.is_empty() {
                let id = format!(
                    "reassess:{}:{}",
                    a.id,
                    lead::digest(&(
                        a.generation,
                        root.map(|i| (&i.track, &i.handoff_digest)),
                        &reasons
                    ))
                );
                if !a.interruptions.iter().any(|i| i.operation_id == id) {
                    a.interruptions.push(Interruption {
                        operation_id: id.clone(),
                        launch_id: a.launch.id.clone(),
                        reason: reasons.join(", "),
                        outcome: None,
                        receipt: None,
                        cause: Some(InterruptionCause::Reassessment),
                        superseded_by: None,
                    });
                    changed.push(id);
                }
            }
        }
        changed
    }
}

pub fn item<'a>(issues: &'a [Issue], id: &str) -> Result<&'a Issue, String> {
    issues
        .iter()
        .find(|i| i.id == id)
        .ok_or_else(|| format!("invalid_work: missing item {id}"))
}

pub fn actionable(issue: &Issue, track: bool) -> Result<(), String> {
    if issue.status == IssueStatus::Done {
        return Err("invalid_work: completed assignment".into());
    }
    actionable_kind(issue, track)
}

/// Completed previously selected children may remain in a frozen track's
/// history, but completion never makes a decision, dream or track actionable.
pub fn actionable_kind(issue: &Issue, track: bool) -> Result<(), String> {
    let kind = if track {
        IssueType::Track
    } else {
        IssueType::Item
    };
    if issue.issue_type != kind
        || crate::state::is_decision(
            &issue.title,
            &crate::state::DEFAULT_DECISION_MARKERS
                .iter()
                // Field acceptance is explicit work, not automatic staffing.
                .chain([&"[FIELD CHECK]"])
                .map(|m| m.to_string())
                .collect::<Vec<_>>(),
        )
    {
        return Err("invalid_work: completed, decision, dream or wrong assignment kind".into());
    }
    WorkOrder::of(issue)?;
    Ok(())
}

pub fn assignment_done(a: &Assignment, issues: &[Issue]) -> bool {
    item(issues, &a.selection.item).is_ok_and(|root| {
        root.status == IssueStatus::Done
            || (root.issue_type == IssueType::Track
                && !a.selected_orders.is_empty()
                && a.selected_orders
                    .keys()
                    .all(|id| item(issues, id).is_ok_and(|i| i.status == IssueStatus::Done)))
    })
}

pub fn authorize(
    session: &SessionIdentity,
    issue: &Issue,
    grants: &GrantFile,
    capability: Capability,
) -> Result<(), String> {
    if !Authority::for_capability(session, issue, grants, capability).coordinates() {
        return Err(format!(
            "missing_authority: {capability:?} over {}",
            issue.id
        ));
    }
    Ok(())
}

pub fn verify_order(root: &Path, issue: &Issue, issues: &[Issue]) -> Result<(), String> {
    let config = crate::workflow::load_workflow_for_board(root, issues)?
        .ok_or("invalid_work: a sealed workflow is required")?;
    crate::workflow::validate_handoff(root, &config, issue)
        .map(|_| ())
        .map_err(|e| format!("work_order_revised: {e}"))
}

pub fn waiting(state: &TeamState, a: &Assignment, issue: &Issue, issues: &[Issue]) -> Vec<String> {
    let mut reasons = Vec::new();
    if state.paused(&a.id) {
        reasons.push("paused".into());
    }
    if WorkOrder::of(issue).as_ref().ok() != Some(&a.selection.work_order) || issue.track != a.track
    {
        reasons.push("work_order_or_scope_revised".into());
    }
    for (id, order) in &a.selected_orders {
        if item(issues, id).map_or(true, |i| {
            i.status != IssueStatus::Done
                && (WorkOrder::of(i).as_ref().ok() != Some(order)
                    || (i.id != issue.id && i.track.as_deref() != Some(issue.id.as_str())))
        }) {
            reasons.push(format!("selected_work_revised:{id}"));
        }
    }
    if matches!(a.launch.state, LaunchState::Absent | LaunchState::Stopped) {
        reasons.push("needs_replacement".into());
    }
    if a.launch.state != LaunchState::Established || a.launch.binding.is_none() {
        reasons.push("launch_unestablished".into());
    }
    for id in &issue.blocked_by {
        if !issues
            .iter()
            .any(|i| &i.id == id && i.status == IssueStatus::Done)
        {
            reasons.push(format!("prerequisite:{id}"));
        }
    }
    if issue.status == IssueStatus::Blocked && issue.blocked_by.is_empty() {
        reasons.push("blocked".into());
    }
    if let Some(owner) = &issue.claimed_by {
        if a.launch
            .binding
            .as_ref()
            .map(|b| (&b.worker.session, Some(&b.worker.proof)))
            != Some((owner, issue.claim_token_hash.as_ref()))
        {
            reasons.push("competing_claim".into());
        }
    }
    reasons
}

pub fn valid_binding(a: &Assignment, binding: &Binding) -> Result<(), String> {
    binding.worker.validate()?;
    if binding.host != a.selection.host
        || binding.runtime != a.selection.runtime
        || [
            binding.conversation.as_str(),
            binding.incarnation.as_str(),
            binding.receipt.as_str(),
        ]
        .iter()
        .any(|v| v.trim().is_empty())
    {
        return Err("invalid_host_binding: exact host, runtime, conversation, incarnation and receipt required".into());
    }
    if a.surface == Surface::Host
        && [
            binding.roster_entry.as_deref(),
            binding.terminal_route.as_deref(),
        ]
        .iter()
        .any(|v| v.is_none_or(|v| v.trim().is_empty()))
    {
        return Err("host_binding_missing: persistent roster entry and accessible same-conversation terminal required".into());
    }
    Ok(())
}

pub fn staffing_current(a: &Assignment, issue: &Issue, grants: &GrantFile) -> Result<(), String> {
    let Some(id) = &a.staffing_grant else {
        return Ok(());
    }; // operator-authorized request
    let mut cursor = Some(id.as_str());
    let mut visited = BTreeSet::new();
    while let Some(id) = cursor {
        if !visited.insert(id) {
            return Err("missing_authority: staffing grant cycle".into());
        }
        let grant = grants
            .grants
            .iter()
            .find(|g| g.id == id)
            .ok_or("missing_authority: staffing grant missing")?;
        if !grant.is_live()
            || !grant.scope.covers(issue)
            || !lead::capabilities(grant).contains(&Capability::Staff)
        {
            return Err(
                "missing_authority: staffing authorization revoked or outside current scope".into(),
            );
        }
        cursor = grant.authority.as_ref().and_then(|a| a.parent.as_deref());
    }
    // A transfer does not revoke a previously authorized staffing operation.
    // New requests/changes still resolve the current appointment and capabilities.
    Ok(())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Observation {
    pub contract: String,
    pub board_id: String,
    pub assignment_id: String,
    pub launch_id: String,
    pub attempt: u32,
    pub generation: u64,
    pub host: String,
    pub state: LaunchState,
    pub binding: Option<Binding>,
    pub receipt: String,
    #[serde(default)]
    pub interruptions: BTreeMap<String, String>,
}

pub fn observe(state: &mut TeamState, observation: &Observation) -> Result<(), String> {
    let a = state
        .assignments
        .get_mut(&observation.assignment_id)
        .ok_or("invalid_work: no assignment")?;
    if observation.contract != HOST_CONTRACT
        || observation.board_id != state.board_id
        || observation.launch_id != a.launch.id
        || observation.attempt != a.attempt
        || observation.generation != a.generation
        || observation.host != a.selection.host
        || observation.receipt.trim().is_empty()
    {
        return Err(
            "stale_host_binding: receipt addresses another launch/assignment/host/revision".into(),
        );
    }
    if observation.state == LaunchState::Established {
        if a.launch.state == LaunchState::Requested {
            return Err("launch_not_admitted: dispatch the authorized host operation first".into());
        }
        let b = observation
            .binding
            .as_ref()
            .ok_or("host_binding_missing: established receipt has no binding")?;
        valid_binding(a, b)?;
        if a.launch.binding.as_ref().is_some_and(|old| old != b) {
            return Err("host_binding_conflict: replacement needs an explicit new attempt".into());
        }
        a.launch.binding = Some(b.clone());
    } else if observation.binding.is_some() {
        return Err("invalid_host_binding: only established observations bind execution".into());
    }
    if a.launch.state == LaunchState::Established
        && matches!(
            observation.state,
            LaunchState::Requested | LaunchState::Starting
        )
    {
        return Err("stale_host_binding: cannot erase an established result".into());
    }
    for (id, outcome) in &observation.interruptions {
        if ![
            "requested",
            "waiting",
            "interrupted",
            "not_interruptible",
            "unknown",
        ]
        .contains(&outcome.as_str())
        {
            return Err("invalid_host_binding: unknown interruption result".into());
        }
        let interruption = a
            .interruptions
            .iter_mut()
            .find(|i| &i.operation_id == id && i.launch_id == a.launch.id)
            .ok_or("stale_host_binding: unknown interruption")?;
        // A settled request is a historical fact. Later uncertain observations
        // cannot turn it back into demand; a new control needs a new request ID.
        if !interruption.settled() {
            interruption.outcome = Some(outcome.clone());
            interruption.receipt = Some(observation.receipt.clone());
        }
    }
    a.launch.state = observation.state.clone();
    let value = serde_json::to_value(observation).map_err(|e| e.to_string())?;
    if !a.launch.observations.contains(&value) {
        a.launch.observations.push(value);
    }
    Ok(())
}

/// Route descriptors are reconstructed from the authoritative mutation journal.
/// A crash before Coord materializes one loses no obligation. No report copies.
pub fn obligations(
    managed: &ManagedFile,
    events: &[LifecycleEvent],
    issues: &[Issue],
    grants: &GrantFile,
) -> Vec<Value> {
    let mut result = Vec::new();
    for event in events {
        let role = match event.action.as_str() {
            "submit" | "report" => "lead",
            "correct" | "integration review" | "integration revoke" => "worker",
            _ => continue,
        };
        let Ok(issue) = item(issues, &event.issue_id) else {
            continue;
        };
        let assignment = managed.teams.as_ref().and_then(|s| {
            s.assignments
                .values()
                .find(|a| a.selection.item == issue.id || a.admissions.contains_key(&issue.id))
        });
        let principal = if role == "lead" {
            lead::resolve(grants, issue).and_then(|a| a.principal.clone())
        } else {
            assignment
                .and_then(|a| a.launch.binding.as_ref().map(|b| b.worker.clone()))
                .or_else(|| {
                    Some(Principal {
                        session: issue.claimed_by.clone()?,
                        proof: issue.claim_token_hash.clone()?,
                    })
                })
        };
        let current = managed
            .items
            .get(&issue.id)
            .and_then(|r| r.current_submission());
        let active = if let Some(submission) = current {
            event
                .detail
                .as_ref()
                .and_then(|d| d.get("submission"))
                .and_then(Value::as_str)
                == Some(submission.key().as_str())
                && (event.action != "submit" || submission.status != "correction_requested")
        } else {
            events
                .iter()
                .rev()
                .find(|e| e.issue_id == issue.id && e.action == "report")
                .is_some_and(|e| e.txn == event.txn && issue.claimed_at.is_none_or(|at| e.at >= at))
        };
        result.push(
            json!({"event_id": format!("lifecycle:{}", event.txn), "item": issue.id,
            "assignment_id": assignment.map(|a| &a.id), "attempt": event.attempt,
            "role": role, "principal": principal, "author": event.actor, "action": event.action,
            "parent": event.detail.as_ref().and_then(|d| d.get("submission")),
            "path": ".manna/lifecycle.jsonl", "source": event.txn,
            "unmanaged": !managed.items.contains_key(&issue.id),
            "active": active && (!managed.items.contains_key(&issue.id) || issue.status != IssueStatus::Done) }),
        );
    }
    // A closed ordinary claim is durable completion evidence even without a report.
    for issue in issues.iter().filter(|i| {
        i.issue_type == IssueType::Item
            && i.status == IssueStatus::Done
            && !managed.items.contains_key(&i.id)
    }) {
        if result
            .iter()
            .any(|r| r["item"] == issue.id && r["active"] == true)
        {
            continue;
        }
        let source = format!(
            "done:{}:{}",
            issue.id,
            issue.claimed_at.unwrap_or(issue.updated_at)
        );
        result.push(json!({"event_id": source, "item": issue.id,
            "assignment_id": null, "attempt": null, "role": "lead",
            "principal": lead::resolve(grants, issue).and_then(|a| a.principal.clone()),
            "author": issue.claimed_by.as_deref().unwrap_or("manna"), "action": "done",
            "parent": null, "path": ".manna/issues.jsonl", "source": source,
            "unmanaged": true, "active": true}));
    }
    result
}

pub fn directory(root: &Path, issues: &[Issue]) -> Value {
    let read = || -> Result<Value, String> {
        let store = ManagedStore::new(root);
        let managed = store.load_managed()?;
        let grants = store.load_grants()?;
        let events = store.events()?;
        let incomplete = store.load_intents()?.intents;
        let mut routes = obligations(&managed, &events, issues, &grants);
        let mut assignments = BTreeMap::new();
        let mut intents = Vec::new();
        if let Some(state) = &managed.teams {
            for a in state.assignments.values() {
                let mut reasons = match item(issues, &a.selection.item) {
                    Ok(issue) => {
                        let mut reasons = waiting(state, a, issue, issues);
                        if let Err(e) = verify_order(root, issue, issues) {
                            reasons.push(e);
                        }
                        if let Err(e) = staffing_current(a, issue, &grants) {
                            reasons.push(e);
                        }
                        reasons
                    }
                    Err(e) => vec![e],
                };
                if !incomplete.is_empty() {
                    reasons.push("incomplete_transaction".into());
                }
                let done = assignment_done(a, issues);
                let active = a.admissions.values().find(|ad| {
                    item(issues, &ad.claim.item).is_ok_and(|i| i.status != IssueStatus::Done)
                });
                if let Some(ad) = active {
                    let prepared = ad.reservation.is_none()
                        && item(issues, &ad.claim.item)
                            .is_ok_and(|i| i.status == IssueStatus::Open && i.claimed_by.is_none());
                    if !prepared
                        && item(issues, &ad.claim.item)
                            .and_then(|i| Claim::of(i, &managed))
                            .as_ref()
                            .ok()
                            != Some(&ad.claim)
                    {
                        reasons.push("claim_changed".into());
                    }
                }
                let record = active.and_then(|ad| managed.items.get(&ad.claim.item));
                let submission = record.and_then(|r| r.current_submission());
                let phase = if done {
                    "done"
                } else if a.launch.state == LaunchState::Requested {
                    "requested"
                } else if matches!(a.launch.state, LaunchState::Starting | LaunchState::Unknown) {
                    "starting"
                } else if matches!(a.launch.state, LaunchState::Absent | LaunchState::Stopped) {
                    "needs_replacement"
                } else if submission.is_some_and(|s| s.status == "correction_requested") {
                    "correction_requested"
                } else if submission.is_some() {
                    "awaiting_review"
                } else if !reasons.is_empty() {
                    "waiting"
                } else if active.is_some_and(|ad| ad.reservation.is_some()) {
                    "working"
                } else {
                    "waiting"
                };
                if !done {
                    // Listening survives submission, idle turns and view closure.
                    if let Some(binding) = &a.launch.binding {
                        intents.push(json!({"kind": "listen", "id": format!("listen:{}", a.launch.id),
                            "assignment_id": a.id, "binding": binding, "until": "acceptance_or_explicit_replacement"}));
                    }
                    let paused = state.paused(&a.id);
                    if !paused
                        && incomplete.is_empty()
                        && a.launch.state == LaunchState::Requested
                        && !reasons
                            .iter()
                            .any(|r| r.contains("revised") || r.starts_with("invalid_work"))
                    {
                        intents.push(json!({"kind": "launch", "id": a.launch.id, "assignment_id": a.id,
                            "generation": a.generation, "run_generation": state.runs[&a.run].generation,
                            "surface": a.surface, "selection": a.selection, "work_admitted": false}));
                    } else if matches!(a.launch.state, LaunchState::Starting | LaunchState::Unknown)
                    {
                        intents.push(json!({"kind": "reconcile_launch", "id": a.launch.id, "assignment_id": a.id}));
                    }
                    if reasons.is_empty() && active.is_none() {
                        let target = item(issues, &a.selection.item)?;
                        let next = if target.issue_type == IssueType::Track {
                            crate::track::track_children(
                                issues,
                                target,
                                &crate::workflow::handoff_order_ids(root),
                                &crate::state::DEFAULT_DECISION_MARKERS
                                    .iter()
                                    .map(|m| m.to_string())
                                    .collect::<Vec<_>>(),
                            )
                            .eligible
                            .into_iter()
                            .find(|id| a.selected_orders.contains_key(id))
                        } else {
                            Some(target.id.clone())
                        };
                        if let Some(next) = next {
                            intents.push(json!({"kind": "work_start", "id": format!("start:{}:{next}", a.launch.id),
                                "assignment_id": a.id, "item": next, "generation": a.generation,
                                "work_order": WorkOrder::of(item(issues, &next)?)?}));
                        }
                    }
                    if let Some(ad) = active.filter(|ad| ad.reservation.is_none()) {
                        if reasons.is_empty() {
                            let mut request = ad.request.clone();
                            request["run_generation"] = json!(state.runs[&a.run].generation);
                            intents.push(json!({"kind": "recover_start", "id": ad.operation_id, "request": request}));
                        }
                    }
                }
                for event in &a.eligibility {
                    let current = item(issues, &event.item).ok();
                    let latest = a.eligibility.iter().rev().find(|e| e.item == event.item);
                    let needs_attention =
                        !event.observed.ready() || !a.admissions.contains_key(&event.item);
                    routes.push(json!({"event_id": event.event_id, "item": event.item, "assignment_id": a.id,
                        "attempt": a.attempt, "role": "worker", "principal": a.launch.binding.as_ref().map(|b| &b.worker),
                        "author": "manna", "action": "eligibility_changed", "parent": null, "path": ".manna/managed.json",
                        "source": event.event_id, "active": !done && needs_attention && a.selected_orders.contains_key(&event.item) &&
                            latest.is_some_and(|e| e.event_id == event.event_id) &&
                            current.is_some_and(|i| i.status != IssueStatus::Done && Prerequisites::of(i, issues) == event.observed)}));
                }
                for interruption in &a.interruptions {
                    let active = interruption.active(state, a, done);
                    routes.push(json!({"event_id": interruption.operation_id, "item": a.selection.item,
                        "assignment_id": a.id, "attempt": a.attempt, "role": "worker",
                        "principal": a.launch.binding.as_ref().map(|b| &b.worker), "author": "manna",
                        "action": "interruption", "parent": null, "path": ".manna/managed.json",
                        "source": interruption.operation_id, "active": active}));
                    if active {
                        intents.push(json!({"kind": "interrupt", "assignment_id": a.id, "request": interruption}));
                    }
                }
                assignments.insert(a.id.clone(), json!({"assignment": a, "phase": phase,
                    "paused": state.paused(&a.id), "reasons": reasons, "listening_required": !done,
                    "final_fence": active.and_then(|ad| final_fence(state, a, ad).ok()),
                    "responsibility": item(issues, &a.selection.item).ok().and_then(|i| lead::resolve(&grants, i))}));
            }
        }
        // Every source participates in Coord's under-lock revision fence.
        let mut revision = BTreeMap::new();
        for name in [
            "coordinators.json",
            "managed.json",
            "managed-intent.json",
            "issues.jsonl",
            "federation.yaml",
            "lifecycle.jsonl",
        ] {
            let path = root.join(".manna").join(name);
            if path.is_symlink() {
                return Err("invalid_state: symlinked team source".into());
            }
            let hash = match std::fs::read(&path) {
                Ok(bytes) => {
                    use sha2::Digest;
                    Some(format!("{:x}", sha2::Sha256::digest(bytes)))
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
                Err(e) => return Err(e.to_string()),
            };
            revision.insert(name, hash);
        }
        Ok(
            json!({"contract": CONTRACT, "source": "available", "source_revision": revision,
            "board_id": crate::federation::load_manifest(root, None)?.map(|m| m.board_id),
            "authority_id": managed.teams.as_ref().map(|t| &t.authority_id).or(grants.authority_id.as_ref()),
            "runs": managed.teams.as_ref().map(|t| &t.runs), "assignments": assignments,
            "intents": intents, "obligations": routes, "incomplete": incomplete.iter().map(|i| &i.txn).collect::<Vec<_>>() }),
        )
    };
    read().unwrap_or_else(|e| json!({"contract": CONTRACT, "source": "unavailable", "reason": e}))
}

/// Constant-size estate discovery facts, in the same managed-source read as
/// report overview. These counts advertise recorded demand, not host liveness.
pub fn overview(root: &Path, issues: &[Issue]) -> Value {
    let read = || -> Result<Value, String> {
        let store = ManagedStore::new(root);
        let managed = store.load_managed()?;
        let pending = store.load_intents()?.intents;
        let runs = managed
            .teams
            .as_ref()
            .map(|s| s.runs.values().collect::<Vec<_>>())
            .unwrap_or_default();
        let assignments = managed
            .teams
            .as_ref()
            .map(|s| s.assignments.values().collect::<Vec<_>>())
            .unwrap_or_default();
        Ok(
            json!({"contract": CONTRACT, "availability": if pending.is_empty() { "available" } else { "incomplete" },
            "runs": runs.len(), "assignments": assignments.len(), "paused_runs": runs.iter().filter(|r| r.paused).count(),
            "launch_pending": assignments.iter().filter(|a| matches!(a.launch.state, LaunchState::Requested | LaunchState::Starting)).count(),
            "host_unknown": assignments.iter().filter(|a| a.launch.state == LaunchState::Unknown).count(),
            "listening_required": assignments.iter().filter(|a| !assignment_done(a, issues)).count(),
            "read": ["teams", "directory", "--json"]}),
        )
    };
    read().unwrap_or_else(|reason| {
        json!({"contract": CONTRACT, "availability": "unavailable", "reason": reason,
        "runs": null, "assignments": null, "read": ["teams", "directory", "--json"]})
    })
}

#[cfg(test)]
mod surface_compatibility {
    use super::*;

    #[test]
    fn legacy_surface_is_readable_but_writes_host() {
        let old: Surface = serde_json::from_str("\"holy\"").unwrap();
        assert_eq!(old, Surface::Host);
        assert_eq!(serde_json::to_string(&old).unwrap(), "\"host\"");
        assert_eq!(
            serde_json::from_str::<Surface>("\"host\"").unwrap(),
            Surface::Host
        );
    }

    #[test]
    fn legacy_plan_receipt_replays_without_reauthorizing_or_changing_intent() {
        let actor = SessionIdentity::from_token("fixture", &"x".repeat(32)).unwrap();
        let other = SessionIdentity::from_token("other", &"y".repeat(32)).unwrap();
        let mut state = TeamState::new("board", "authority");
        let mut plan = Plan {
            contract: CONTRACT.into(),
            board_id: "board".into(),
            authority_id: "authority".into(),
            operation_id: "old-plan".into(),
            mode: Mode::Team,
            surface: Surface::Host,
            selections: vec![],
        };
        let receipt = json!({"run": {"id": "existing-run"}});
        // Receipt from the pre-rename serialized Plan, not the new helper.
        let legacy_digest = "sha256:3f7df3da1c05f6e2acc11334d98c91e0d409bccfdeac97f15f839e0263adb8f3".to_string();
        state.record(
            &plan.operation_id,
            &actor,
            legacy_digest.clone(),
            receipt.clone(),
        );
        assert_eq!(
            state
                .plan(&plan, &[], &GrantFile::default(), &actor)
                .unwrap(),
            receipt
        );
        assert_eq!(state.operations[&plan.operation_id].digest, legacy_digest);
        assert!(state
            .plan(&plan, &[], &GrantFile::default(), &other)
            .unwrap_err()
            .starts_with("operation_conflict:"));
        plan.mode = Mode::Item;
        assert!(state
            .plan(&plan, &[], &GrantFile::default(), &actor)
            .unwrap_err()
            .starts_with("operation_conflict:"));
    }
}

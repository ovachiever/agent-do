//! Responsibility is stored in the existing coordinator sidecar. Every write
//! runs inside Manna's board lock and lifecycle intent, never in a second ledger.
use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use chrono::{DateTime, Utc};
use clap::ValueEnum;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::issue::{Issue, IssueType, SessionIdentity};
use crate::managed::{Grant, GrantFile, GrantScope, ManagedStore};

pub const CONTRACT: &str = "manna-responsibility/1";

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "snake_case")]
pub enum Capability {
    Configure,
    Review,
    Accept,
    Release,
    Appoint,
    Transfer,
    Staff,
    Scope,
    Integrate,
    Pause,
    Stop,
    Publish,
    Deploy,
}

pub fn capability_for_verb(verb: &str) -> Result<Capability, String> {
    match verb {
        "managed require" => Ok(Capability::Configure),
        "managed correct" | "integration review" | "integration revoke" => Ok(Capability::Review),
        "managed release" => Ok(Capability::Release),
        "accept" | "close" => Ok(Capability::Accept),
        _ => Err(format!("unsupported authority operation {verb}")),
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Principal {
    pub session: String,
    pub proof: String,
}

impl Principal {
    pub fn of(session: &SessionIdentity) -> Self {
        Self {
            session: session.id().into(),
            proof: session.proof().into(),
        }
    }
    pub fn validate(&self) -> Result<(), String> {
        if self.session.trim().is_empty()
            || self.proof.len() != 71
            || !self.proof.starts_with("sha256:")
            || !self.proof[7..]
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        {
            return Err("invalid_principal: expected exact session and sha256 ownership proof from manna identity".into());
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AppointmentRef {
    pub scope: String,
    pub generation: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GrantAuthority {
    pub capabilities: Vec<Capability>,
    #[serde(default)]
    pub delegable: Vec<Capability>,
    #[serde(default)]
    pub parent: Option<String>,
    #[serde(default)]
    pub appointment: Option<AppointmentRef>,
}

impl GrantAuthority {
    pub fn validate(&self) -> Result<(), String> {
        if self.capabilities.is_empty()
            || self
                .delegable
                .iter()
                .any(|c| !self.capabilities.contains(c))
        {
            return Err("missing_authority: delegable capabilities must be a subset of nonempty granted capabilities".into());
        }
        Ok(())
    }
}

pub fn capabilities(grant: &Grant) -> Vec<Capability> {
    grant
        .authority
        .as_ref()
        .map(|a| a.capabilities.clone())
        .unwrap_or_else(|| {
            vec![
                Capability::Configure,
                Capability::Review,
                Capability::Accept,
                Capability::Release,
            ]
        })
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Lead,
    Independent,
    Inherit,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Appointment {
    pub scope: String,
    pub generation: u64,
    pub mode: Mode,
    pub principal: Option<Principal>,
    pub authority_refs: Vec<String>,
    pub briefs: Vec<String>,
    pub area: Option<String>,
    pub operation_id: String,
    pub by: Principal,
    pub at: DateTime<Utc>,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    /// project | coordinator | track:<id> | item:<id>. Areas label these selectors.
    pub scope: String,
    pub expected_generation: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LeadRequest {
    pub contract: String,
    pub board_id: String,
    pub authority_id: String,
    pub operation_id: String,
    /// appoint creates a vacant scope; transfer explicitly replaces an occupied scope.
    pub action: String,
    pub selections: Vec<Selection>,
    pub mode: Mode,
    #[serde(default)]
    pub principal: Option<Principal>,
    #[serde(default)]
    pub authority_refs: Vec<String>,
    #[serde(default)]
    pub briefs: Vec<String>,
    #[serde(default)]
    pub area: Option<String>,
    pub reason: String,
}

/// Replay receipts double as the durable source for Coord catch-up events.
/// Coord deduplicates by board + operation + scope, independently of sends.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Operation {
    pub request_digest: String,
    pub actor: Principal,
    pub appointments: Vec<Appointment>,
    #[serde(default)]
    pub grant: Option<Grant>,
}

pub fn digest<T: Serialize>(value: &T) -> String {
    format!(
        "sha256:{:x}",
        Sha256::digest(serde_json::to_vec(value).expect("serializable contract"))
    )
}

pub fn validate_operation_id(id: &str) -> Result<(), String> {
    if id.is_empty()
        || id.len() > 128
        || !id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_.:".contains(&c))
    {
        return Err(
            "invalid_request: operation_id must be 1-128 ASCII letters, numbers, -, _, . or :"
                .into(),
        );
    }
    Ok(())
}

pub fn current<'a>(file: &'a GrantFile, scope: &str) -> Option<&'a Appointment> {
    file.appointments
        .get(scope)
        .and_then(|history| history.last())
}

pub fn generation(file: &GrantFile, scope: &str) -> u64 {
    current(file, scope).map(|a| a.generation).unwrap_or(0)
}

pub fn resolve<'a>(file: &'a GrantFile, issue: &Issue) -> Option<&'a Appointment> {
    let mut scopes = vec![format!("item:{}", issue.id)];
    if issue.issue_type == IssueType::Track {
        scopes.push(format!("track:{}", issue.id));
    } else if let Some(track) = &issue.track {
        scopes.push(format!("track:{track}"));
    }
    scopes.push("project".into());
    scopes
        .iter()
        .filter_map(|s| current(file, s))
        .find(|a| a.mode != Mode::Inherit)
}

/// This fence is sampled before a decision and compared at the consequential
/// effect under the same lock as transfer. It also catches transfer-away/back.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DecisionFence {
    pub work: String,
    pub generations: BTreeMap<String, u64>,
    pub principal: Principal,
}

pub fn decision_fence(file: &GrantFile, issue: &Issue, session: &SessionIdentity) -> DecisionFence {
    let mut keys = vec![format!("item:{}", issue.id), "project".into()];
    if issue.issue_type == IssueType::Track {
        keys.push(format!("track:{}", issue.id));
    } else if let Some(track) = &issue.track {
        keys.push(format!("track:{track}"));
    }
    DecisionFence {
        work: issue.id.clone(),
        principal: Principal::of(session),
        generations: keys
            .into_iter()
            .map(|k| {
                let g = generation(file, &k);
                (k, g)
            })
            .collect(),
    }
}

pub fn check_fence(expected: &DecisionFence, current: &DecisionFence) -> Result<(), String> {
    if expected != current {
        return Err("stale_appointment: responsibility changed before effect; reread and decide against the current generation".into());
    }
    Ok(())
}

/// Parent revocation and appointment transfer fence delegated authority without
/// deleting the delegation or invalidating an already recorded decision.
pub fn grant_live(file: &GrantFile, grant: &Grant) -> bool {
    let mut seen = BTreeSet::new();
    let mut next = Some(grant);
    while let Some(g) = next {
        if !g.is_live() || !seen.insert(g.id.as_str()) {
            return false;
        }
        let Some(authority) = &g.authority else {
            return true;
        };
        if let Some(binding) = &authority.appointment {
            if !current(file, &binding.scope)
                .is_some_and(|a| a.generation == binding.generation && a.mode == Mode::Lead)
            {
                return false;
            }
        }
        next = match &authority.parent {
            Some(parent) => match file.grants.iter().find(|g| &g.id == parent) {
                Some(p) => Some(p),
                None => return false,
            },
            None => None,
        };
    }
    true
}

pub fn grant_permits(
    file: &GrantFile,
    grant: &Grant,
    issue: &Issue,
    capability: Capability,
) -> bool {
    if !capabilities(grant).contains(&capability) {
        return false;
    }
    // Scope administration is a separately granted power, not an implicit
    // review veto for a project coordinator above a narrower lead.
    if matches!(
        capability,
        Capability::Appoint | Capability::Transfer | Capability::Scope
    ) {
        return true;
    }
    let Some(appointment) = resolve(file, issue) else {
        return true;
    };
    if appointment.mode == Mode::Independent {
        return false;
    }
    if appointment
        .principal
        .as_ref()
        .is_some_and(|p| p.session == grant.coordinator_id && p.proof == grant.coordinator_proof)
    {
        return true;
    }
    // An expressly delegated reviewer/actor may act within this exact lead generation.
    grant
        .authority
        .as_ref()
        .and_then(|a| a.appointment.as_ref())
        .is_some_and(|binding| {
            binding.scope == appointment.scope && binding.generation == appointment.generation
        })
}

pub fn scope_covers(parent: &GrantScope, child: &GrantScope, issues: &[Issue]) -> bool {
    if child.project && !parent.project {
        return false;
    }
    child
        .tracks
        .iter()
        .all(|t| parent.project || parent.tracks.contains(t))
        && child.items.iter().all(|id| {
            issues
                .iter()
                .find(|i| &i.id == id)
                .is_some_and(|i| parent.covers(i))
        })
}

pub fn validate_scope(scope: &GrantScope, issues: &[Issue]) -> Result<(), String> {
    if scope.is_empty() {
        return Err("invalid_scope: empty grant".into());
    }
    for id in &scope.items {
        if !issues
            .iter()
            .any(|i| &i.id == id && i.issue_type == IssueType::Item)
        {
            return Err(format!("invalid_work: {id} is not an item"));
        }
    }
    for id in &scope.tracks {
        if !issues
            .iter()
            .any(|i| &i.id == id && i.issue_type == IssueType::Track)
        {
            return Err(format!("invalid_work: {id} is not a track"));
        }
    }
    Ok(())
}

pub fn selector_scope(selector: &str, issues: &[Issue]) -> Result<GrantScope, String> {
    let mut scope = GrantScope::default();
    if selector == "project" || selector == "coordinator" {
        scope.project = true;
    } else if let Some(id) = selector.strip_prefix("item:") {
        scope.items.push(id.into());
    } else if let Some(id) = selector.strip_prefix("track:") {
        scope.tracks.push(id.into());
    } else {
        return Err(format!("invalid_scope: {selector}"));
    }
    validate_scope(&scope, issues)?;
    Ok(scope)
}

fn authorize_scope(
    file: &GrantFile,
    session: &SessionIdentity,
    scope: &GrantScope,
    issues: &[Issue],
    cap: Capability,
) -> Result<(), String> {
    if session.is_operator() {
        return Ok(());
    }
    if file.grants.iter().any(|g| {
        g.held_by(session)
            && grant_live(file, g)
            && capabilities(g).contains(&cap)
            && scope_covers(&g.scope, scope, issues)
    }) {
        return Ok(());
    }
    Err(format!("missing_authority: {:?} requires an explicit proof-bound grant covering the entire selected scope", cap))
}

pub fn apply(
    file: &mut GrantFile,
    issues: &[Issue],
    session: &SessionIdentity,
    board_id: &str,
    request: &LeadRequest,
) -> Result<Operation, String> {
    if file
        .authority_id
        .as_ref()
        .is_some_and(|id| id != &request.authority_id)
    {
        return Err(
            "authority_unavailable: appointments belong to a different recorded project route"
                .into(),
        );
    }
    if request.contract != CONTRACT || request.board_id != board_id {
        return Err("invalid_request: contract or canonical board identity mismatch".into());
    }
    validate_operation_id(&request.operation_id)?;
    let request_digest = digest(request);
    if let Some(previous) = file.operations.get(&request.operation_id) {
        if previous.request_digest == request_digest && previous.actor == Principal::of(session) {
            return Ok(previous.clone());
        }
        return Err(
            "operation_conflict: operation id was used with a different request or caller".into(),
        );
    }
    if request.reason.trim().is_empty() || request.selections.is_empty() {
        return Err("invalid_request: nonempty reason and concrete selections required".into());
    }
    if !matches!(request.action.as_str(), "appoint" | "transfer") {
        return Err("invalid_request: action must be appoint or transfer".into());
    }
    match (&request.mode, &request.principal) {
        (Mode::Lead, Some(p)) => p.validate()?,
        (Mode::Independent | Mode::Inherit, None) => {}
        _ => return Err(
            "invalid_request: lead requires a principal; independent/inherit requires no principal"
                .into(),
        ),
    }
    let mut selected = BTreeSet::new();
    let mut appointments = Vec::new();
    for selection in &request.selections {
        if !selected.insert(&selection.scope) {
            return Err("invalid_scope: duplicate selector".into());
        }
        let scope = selector_scope(&selection.scope, issues)?;
        if request.mode == Mode::Independent && !selection.scope.starts_with("item:") {
            return Err("invalid_scope: independence is an explicit item override".into());
        }
        let old = current(file, &selection.scope);
        if generation(file, &selection.scope) != selection.expected_generation {
            return Err(format!(
                "stale_appointment: {} generation moved",
                selection.scope
            ));
        }
        if request.action == "appoint" && old.is_some_and(|a| a.mode != Mode::Inherit) {
            return Err(format!(
                "scope_conflict: {} already has responsibility; use a recorded transfer",
                selection.scope
            ));
        }
        if request.action == "transfer" && old.is_none() {
            return Err("invalid_scope: transfer requires an existing appointment".into());
        }
        let cap = if request.action == "transfer" {
            Capability::Transfer
        } else {
            Capability::Appoint
        };
        authorize_scope(file, session, &scope, issues, cap)?;
        for id in &request.authority_refs {
            let grant = file
                .grants
                .iter()
                .find(|g| &g.id == id)
                .ok_or_else(|| format!("missing_authority: no grant {id}"))?;
            if !grant_live(file, grant)
                || !scope_covers(&grant.scope, &scope, issues)
                || !request.principal.as_ref().is_some_and(|p| {
                    p.session == grant.coordinator_id && p.proof == grant.coordinator_proof
                })
            {
                return Err(format!(
                    "missing_authority: {id} does not bind the target over this scope"
                ));
            }
        }
        appointments.push(Appointment {
            scope: selection.scope.clone(),
            generation: selection
                .expected_generation
                .checked_add(1)
                .ok_or("generation exhausted")?,
            mode: request.mode,
            principal: request.principal.clone(),
            authority_refs: request.authority_refs.clone(),
            briefs: request.briefs.clone(),
            area: request.area.clone(),
            operation_id: request.operation_id.clone(),
            by: Principal::of(session),
            at: Utc::now(),
            reason: request.reason.clone(),
        });
    }
    let operation = Operation {
        request_digest,
        actor: Principal::of(session),
        appointments,
        grant: None,
    };
    for a in &operation.appointments {
        file.appointments
            .entry(a.scope.clone())
            .or_default()
            .push(a.clone());
    }
    file.operations
        .insert(request.operation_id.clone(), operation.clone());
    file.authority_id = Some(request.authority_id.clone());
    file.version = 2;
    Ok(operation)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DelegationRequest {
    pub contract: String,
    pub board_id: String,
    pub authority_id: String,
    pub operation_id: String,
    pub parent: String,
    pub principal: Principal,
    pub scope: GrantScope,
    pub capabilities: Vec<Capability>,
    #[serde(default)]
    pub delegable: Vec<Capability>,
    #[serde(default)]
    pub appointment: Option<AppointmentRef>,
    pub reason: String,
}

pub fn delegate(
    file: &mut GrantFile,
    issues: &[Issue],
    session: &SessionIdentity,
    board_id: &str,
    request: &DelegationRequest,
) -> Result<Operation, String> {
    if file
        .authority_id
        .as_ref()
        .is_some_and(|id| id != &request.authority_id)
    {
        return Err(
            "authority_unavailable: grants belong to a different recorded project route".into(),
        );
    }
    if request.contract != CONTRACT || request.board_id != board_id {
        return Err("invalid_request: contract or canonical board identity mismatch".into());
    }
    validate_operation_id(&request.operation_id)?;
    request.principal.validate()?;
    validate_scope(&request.scope, issues)?;
    if request.reason.trim().is_empty() {
        return Err("invalid_request: reason required".into());
    }
    let request_digest = digest(request);
    if let Some(old) = file.operations.get(&request.operation_id) {
        if old.request_digest == request_digest && old.actor == Principal::of(session) {
            return Ok(old.clone());
        }
        return Err("operation_conflict: operation id already used".into());
    }
    let parent = file
        .grants
        .iter()
        .find(|g| g.id == request.parent)
        .ok_or("missing_authority: parent grant absent")?;
    let authority = parent
        .authority
        .as_ref()
        .ok_or("missing_authority: legacy grants cannot delegate")?;
    if !parent.held_by(session)
        || !grant_live(file, parent)
        || !scope_covers(&parent.scope, &request.scope, issues)
        || request
            .capabilities
            .iter()
            .any(|c| !authority.delegable.contains(c))
    {
        return Err(
            "missing_authority: delegation exceeds the caller's live, delegable authority".into(),
        );
    }
    let delegated = GrantAuthority {
        capabilities: request.capabilities.clone(),
        delegable: request.delegable.clone(),
        parent: Some(parent.id.clone()),
        appointment: request.appointment.clone(),
    };
    delegated.validate()?;
    if let Some(binding) = &delegated.appointment {
        let appointment = current(file, &binding.scope)
            .ok_or("stale_appointment: delegation appointment absent")?;
        let scope = selector_scope(&binding.scope, issues)?;
        if appointment.generation != binding.generation
            || (appointment.principal.as_ref() != Some(&Principal::of(session))
                && authority.appointment.as_ref() != Some(binding))
            || !scope_covers(&scope, &request.scope, issues)
        {
            return Err(
                "stale_appointment: only the current lead can delegate within its appointment"
                    .into(),
            );
        }
    }
    // A lead cannot create an unbound delegation that survives its transfer.
    for issue in issues.iter().filter(|i| request.scope.covers(i)) {
        if let Some(a) = resolve(file, issue) {
            if request.capabilities.iter().any(|c| {
                !matches!(
                    c,
                    Capability::Appoint | Capability::Transfer | Capability::Scope
                )
            }) && ((a.principal.as_ref() != Some(&Principal::of(session))
                && authority.appointment
                    != Some(AppointmentRef {
                        scope: a.scope.clone(),
                        generation: a.generation,
                    }))
                || delegated.appointment
                    != Some(AppointmentRef {
                        scope: a.scope.clone(),
                        generation: a.generation,
                    }))
            {
                return Err("missing_authority: delegation must bind the current lead generation for every covered item".into());
            }
        }
    }
    let at = Utc::now();
    let grant = Grant {
        id: crate::managed::grant_id(&request.principal.session, &request.principal.proof, &at),
        coordinator_id: request.principal.session.clone(),
        coordinator_proof: request.principal.proof.clone(),
        scope: request.scope.clone(),
        reason: request.reason.clone(),
        granted_at: at,
        granted_by: session.id().into(),
        revoked: None,
        authority: Some(delegated),
    };
    let operation = Operation {
        request_digest,
        actor: Principal::of(session),
        appointments: vec![],
        grant: Some(grant.clone()),
    };
    file.grants.push(grant);
    file.operations
        .insert(request.operation_id.clone(), operation.clone());
    file.authority_id = Some(request.authority_id.clone());
    file.version = 2;
    Ok(operation)
}

pub fn validate_file(file: &GrantFile) -> Result<(), String> {
    let needs_route = !file.appointments.is_empty()
        || !file.operations.is_empty()
        || file.grants.iter().any(|g| {
            g.authority
                .as_ref()
                .is_some_and(|a| a.parent.is_some() || a.appointment.is_some())
        });
    if (needs_route && file.authority_id.is_none())
        || file
            .authority_id
            .as_ref()
            .is_some_and(|id| id.trim().is_empty())
    {
        return Err(
            "authority_unavailable: responsibility requires its recorded project route".into(),
        );
    }
    if file.version == 1
        && (file.authority_id.is_some()
            || !file.appointments.is_empty()
            || !file.operations.is_empty()
            || file
                .grants
                .iter()
                .any(|g| g.authority.is_some() || g.scope.project))
    {
        return Err(
            "unsupported_schema: responsibility and capability fields require coordinator schema 2"
                .into(),
        );
    }
    for (scope, history) in &file.appointments {
        if history.is_empty() {
            return Err("invalid_state: empty appointment history".into());
        }
        for (i, a) in history.iter().enumerate() {
            if a.scope != *scope
                || a.generation != i as u64 + 1
                || (a.mode == Mode::Lead) != a.principal.is_some()
            {
                return Err("invalid_state: inconsistent appointment history".into());
            }
            if let Some(p) = &a.principal {
                p.validate()?;
            }
        }
    }
    for grant in &file.grants {
        if let Some(a) = &grant.authority {
            a.validate()?;
        }
    }
    Ok(())
}

/// Pure read projection, also used by canonical state/estate. A missing or
/// unreadable source never means independent work. No runtime operation occurs.
pub fn directory(
    root: &Path,
    issues: &[Issue],
    peers: Option<&[Value]>,
    drops: Option<&[Value]>,
) -> Value {
    let read = || -> Result<Value, String> {
        let store = ManagedStore::new(root);
        if let Some(refusal) = store.incomplete_transaction("board")? {
            return Err(refusal);
        }
        let file = store.load_grants()?;
        let managed = store.load_managed()?;
        let manifest = crate::federation::load_manifest(root, None)?
            .ok_or("canonical board identity unavailable")?;
        let mut work = BTreeMap::new();
        for issue in issues {
            let appointment = resolve(&file, issue);
            let mut status = match appointment {
                Some(a) if a.mode == Mode::Lead => "appointed",
                _ => "independent",
            };
            let mut presence = "not_observed";
            if let Some(principal) = appointment.and_then(|a| a.principal.as_ref()) {
                if let Some(peers) = peers {
                    let bound: Vec<_> = peers
                        .iter()
                        .filter(|p| {
                            p["manna"]["session"] == principal.session
                                && p["manna"]["proof"] == principal.proof
                        })
                        .collect();
                    if bound.is_empty() {
                        status = "missing_lead";
                        presence = "unseen";
                    } else if bound.len() > 1 {
                        presence = "ambiguous";
                    } else {
                        presence = bound[0]["status"].as_str().unwrap_or("unknown");
                        if matches!(presence, "dead" | "stopped") {
                            status = "needs_replacement";
                        } else if presence == "unavailable" {
                            status = "host_unavailable";
                        }
                    }
                }
            }
            let pending_reviews = managed.items.get(&issue.id).and_then(|r| r.current_submission().map(|s|
                json!({"submission": s.key(), "attempt": r.attempt, "status": s.status, "outstanding": r.outstanding_checks(), "source": ".manna/managed.json"})));
            let pending_drops = drops.map(|drops| {
                drops
                    .iter()
                    .filter(|d| {
                        d["status"] != "resolved"
                            && (d["for_lead"]["item"] == issue.id
                                || d["for_item"]["id"] == issue.id
                                || d["for_lead"]["work"]
                                    .as_array()
                                    .is_some_and(|work| work.iter().any(|id| id == &issue.id)))
                    })
                    .map(|d| d["id"].clone())
                    .collect::<Vec<_>>()
            });
            let mut powers = BTreeSet::new();
            let mut grant_refs = Vec::new();
            if let Some(p) = appointment.and_then(|a| a.principal.as_ref()) {
                for grant in file.grants.iter().filter(|g| {
                    g.coordinator_id == p.session
                        && g.coordinator_proof == p.proof
                        && g.scope.covers(issue)
                        && grant_live(&file, g)
                }) {
                    grant_refs.push(grant.id.clone());
                    powers.extend(
                        capabilities(grant)
                            .into_iter()
                            .filter(|cap| grant_permits(&file, grant, issue, *cap)),
                    );
                }
            }
            work.insert(
                issue.id.clone(),
                json!({"status": status, "appointment": appointment,
                "item": issue.id, "track": issue.track, "kind": issue.issue_type,
                "authority": {"grants": grant_refs, "capabilities": powers},
                "presence": presence, "review": pending_reviews, "pending_drops": pending_drops,
                "coord_source": if peers.is_some() { "observed" } else { "unavailable" }}),
            );
        }
        let mut source_revision = BTreeMap::new();
        for name in [
            "coordinators.json",
            "managed.json",
            "managed-intent.json",
            "issues.jsonl",
            "federation.yaml",
        ] {
            let path = root.join(".manna").join(name);
            if path.is_symlink() {
                return Err("symlinked responsibility source".into());
            }
            let hash = match std::fs::read(&path) {
                Ok(bytes) => Some(format!("{:x}", Sha256::digest(bytes))),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
                Err(e) => return Err(e.to_string()),
            };
            source_revision.insert(name, hash);
        }
        Ok(
            json!({"contract": CONTRACT, "source": "available", "board_id": manifest.board_id, "authority_id": file.authority_id, "source_revision": source_revision,
            "appointments": file.appointments, "operations": file.operations, "grants": file.grants,
            "work": work, "coordinator": current(&file, "coordinator"),
            "coord_source": if peers.is_some() { "observed" } else { "unavailable" }}),
        )
    };
    read().unwrap_or_else(
        |error| json!({"contract": CONTRACT, "source": "unavailable", "reason": error, "work": {}}),
    )
}

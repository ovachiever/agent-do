//! Canonical board operations. Host effects remain outside this process.
use super::*;
use manna_core::responsibility::Principal;
use manna_core::teams::{
    self as teams, Admission, Binding, Claim, LaunchState, Observation, Plan, Reader, Surface,
    TeamState, WorkOrder,
};
use serde::{de::DeserializeOwned, Deserialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::io::{Read, Write};
use std::process::{Command, Stdio};

#[derive(Subcommand)]
pub enum TeamCommands {
    /// Record staffing intent, without claiming tickets or starting sessions
    Plan {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Canonical assignments, unresolved routing obligations and host intents
    Directory {
        #[arg(long)]
        json: bool,
    },
    /// Materialize durable obligations in Coord and return current host intents
    Reconcile {
        #[arg(long)]
        json: bool,
    },
    /// Record a pause/resume under the same lock as work and final-effect admission
    Control {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Fence launch admission; an uncertain admitted launch is reconciled, never repeated
    Dispatch {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Bind this exact caller for a standalone assignment (host runs refuse this path)
    Bind {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Read an established result from the operator-pinned host journal reader
    Observe {
        assignment: String,
        #[arg(long)]
        json: bool,
    },
    /// Register the trusted host receipt reader, operator only
    Reader {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Acquire or recover the worker claim and enforced editing reservation
    Start {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Explicitly accept revised scope/work order or replace verified absent execution
    Reassess {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// MI final-effect gate: recheck exact assignment/control/reservation then compare-and-swap one Git ref
    Gate {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
}

#[derive(Debug, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Request {
    contract: String,
    board_id: String,
    authority_id: String,
    operation_id: String,
    #[serde(default)]
    run: Option<String>,
    #[serde(default)]
    assignment: Option<String>,
    expected_generation: u64,
    #[serde(default)]
    run_generation: Option<u64>,
    #[serde(default)]
    paused: Option<bool>,
    #[serde(default)]
    reason: Option<String>,
    #[serde(default)]
    conversation: Option<String>,
    #[serde(default)]
    incarnation: Option<String>,
    #[serde(default)]
    item: Option<String>,
    #[serde(default)]
    work_order: Option<WorkOrder>,
    #[serde(default)]
    checkout: Option<PathBuf>,
    #[serde(default)]
    host: Option<String>,
    #[serde(default)]
    program: Option<PathBuf>,
    #[serde(default)]
    sha256: Option<String>,
    #[serde(default)]
    replace: bool,
    #[serde(default)]
    selected_items: Option<Vec<String>>,
}

fn required<'a, T>(value: &'a Option<T>, label: &str) -> Result<&'a T, String> {
    value
        .as_ref()
        .ok_or_else(|| format!("invalid_request: {label} is required"))
}

fn read<T: DeserializeOwned>(path: &Path) -> Result<T, String> {
    let text = if path == Path::new("-") {
        let mut text = String::new();
        std::io::stdin()
            .read_to_string(&mut text)
            .map_err(|e| e.to_string())?;
        text
    } else {
        std::fs::read_to_string(path).map_err(|e| e.to_string())?
    };
    serde_json::from_str(&text).map_err(|e| format!("invalid_request: {e}"))
}

fn fail_team(error: &str, output_json: bool) -> ! {
    let message = error.strip_prefix("Mutation rejected: ").unwrap_or(error);
    let candidate = message.split(':').next().unwrap_or("refused");
    let reason = if candidate
        .bytes()
        .all(|b| b.is_ascii_lowercase() || b == b'_')
    {
        candidate
    } else if message.contains("claimed by") {
        "ownership_conflict"
    } else if message.contains("incomplete transaction")
        || message.contains("incomplete coordinator transaction")
    {
        "incomplete_transaction"
    } else {
        "refused"
    };
    let value =
        json!({"success": false, "contract": teams::CONTRACT, "reason": reason, "error": error});
    if output_json {
        println!("{value}");
        std::process::exit(2);
    }
    output_failure(value, 2)
}

fn run_json(
    program: &Path,
    args: &[&str],
    cwd: &Path,
    input: Option<&Value>,
) -> Result<Value, String> {
    run_json_context(program, args, cwd, input, None)
}

fn run_json_context(
    program: &Path,
    args: &[&str],
    cwd: &Path,
    input: Option<&Value>,
    trusted_home: Option<&Path>,
) -> Result<Value, String> {
    let mut command = Command::new(program);
    command.args(args).current_dir(cwd);
    if let Some(home) = trusted_home {
        // The pinned host reader authenticates through its operator-registered
        // home. A requesting model's PATH, HOME or interpreter injection flags
        // cannot select a different journal or executable implementation.
        command
            .env_clear()
            .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
            .env("HOME", home);
    }
    let mut child = command
        .stdin(if input.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| e.to_string())?;
    if let Some(input) = input {
        let mut stdin = child.stdin.take().unwrap();
        stdin
            .write_all(input.to_string().as_bytes())
            .map_err(|e| e.to_string())?;
    }
    let mut stdout = child.stdout.take().unwrap();
    let mut stderr = child.stderr.take().unwrap();
    let out = std::thread::spawn(move || {
        let mut s = String::new();
        stdout.read_to_string(&mut s).map(|_| s)
    });
    let err = std::thread::spawn(move || {
        let mut s = String::new();
        stderr.read_to_string(&mut s).map(|_| s)
    });
    let start = std::time::Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            break status;
        }
        if start.elapsed() > std::time::Duration::from_secs(10) {
            let _ = child.kill();
            let _ = child.wait();
            return Err(
                "outcome_unknown: helper exceeded its bounded operation; reconcile original intent"
                    .into(),
            );
        }
        std::thread::sleep(std::time::Duration::from_millis(10));
    };
    let text = out
        .join()
        .map_err(|_| "helper reader failed")?
        .map_err(|e| e.to_string())?;
    let errors = err
        .join()
        .map_err(|_| "helper reader failed")?
        .map_err(|e| e.to_string())?;
    let value: Value = serde_json::from_str(&text)
        .map_err(|_| format!("source_unavailable: helper returned no JSON: {errors}"))?;
    if !status.success() || value.get("success") == Some(&json!(false)) {
        return Err(value
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or(&text)
            .to_string());
    }
    Ok(value)
}

pub(super) fn catch_up() -> Value {
    let Some(program) = coord_program() else {
        return json!({"source": "pending", "reason": "Coord unavailable"});
    };
    match run_json(&program, &["work", "sync", "--json"], &crate::board_root(), None) {
        Ok(value) => value,
        Err(error) => {
            json!({"source": "pending", "reason": error, "recovery": "manna teams reconcile"})
        }
    }
}

fn dispatch_routing_exists(root: &Path) -> bool {
    if std::env::var_os("AGENT_DO_COORD_HOME")
        .is_some_and(|p| PathBuf::from(p).join("dispatched.json").exists())
    {
        return true;
    }
    let git = root.join(".git");
    if git.is_dir() {
        if ["agent-do/coord-canonical", "agent-do/coord"]
            .iter()
            .any(|p| git.join(p).join("dispatched.json").exists())
        {
            return true;
        }
    } else if git.is_file() {
        if let Ok(out) = Command::new("git")
            .args(["rev-parse", "--git-common-dir"])
            .current_dir(root)
            .output()
        {
            if out.status.success()
                && root
                    .join(String::from_utf8_lossy(&out.stdout).trim())
                    .join("agent-do/coord-canonical/dispatched.json")
                    .exists()
            {
                return true;
            }
        }
    }
    let home = std::env::var_os("AGENT_DO_HOME")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|p| PathBuf::from(p).join(".agent-do")));
    home.and_then(|p| std::fs::read_dir(p.join("projects")).ok())
        .is_some_and(|entries| {
            entries
                .flatten()
                .any(|e| e.path().join("coord/dispatched.json").exists())
        })
}

pub(crate) fn is_routing_enabled(store: &ManagedStore) -> bool {
    store.load_managed().is_ok_and(|m| m.teams.is_some())
        || store
            .load_grants()
            .is_ok_and(|g| !g.appointments.is_empty())
        || dispatch_routing_exists(&crate::board_root())
}

pub(crate) fn route_work_if_enabled(store: &ManagedStore) -> Option<String> {
    if !is_routing_enabled(store) {
        return None;
    }
    let result = catch_up();
    (result["source"] == "pending").then(|| {
        format!(
            "Routing remains pending: {}; run manna teams reconcile",
            result["reason"]
        )
    })
}

fn state(store: &ManagedStore, board: &str, authority: &str) -> Result<TeamState, String> {
    let state = store
        .load_managed()?
        .teams
        .unwrap_or_else(|| TeamState::new(board, authority));
    state.request(board, authority, teams::CONTRACT)?;
    Ok(state)
}

fn persist(
    store: &ManagedStore,
    session: &SessionIdentity,
    state: TeamState,
    action: &str,
    result: &Value,
) -> Result<(), String> {
    let event = lifecycle_event(
        action,
        BOARD_SCOPE,
        session,
        "teams",
        None,
        None,
        None,
        Some(result.clone()),
    );
    let mut intent = intent_for(session, BOARD_SCOPE, event, None, None);
    intent.teams_after = Some(state);
    store.begin_transaction(&intent)?;
    fault("after_teams_intent");
    store.apply_intent(&intent)?;
    fault("after_teams_state");
    store.retire_intent(&intent.txn)
}

fn mutate<F>(
    board_id: &str,
    authority: &str,
    session: &SessionIdentity,
    action: &str,
    apply: F,
) -> Result<Value, String>
where
    F: FnOnce(&mut TeamState, &[Issue], &GrantFile) -> Result<Value, String>,
{
    let board = open_board();
    let store = managed_store();
    lead_cli::project_authority(board_id, authority)?;
    pause_before_lock();
    board
        .with_board_lock(|| {
            let run = || -> Result<Value, String> {
                let _gate = lead_cli::lock_project(board_id, authority)?;
                if let Some(refusal) = store.incomplete_transaction(BOARD_SCOPE)? {
                    return Err(refusal);
                }
                let issues = board.load_issues().map_err(|e| e.to_string())?;
                let mut state = state(&store, board_id, authority)?;
                let before = responsibility::digest(&state);
                let result = apply(&mut state, &issues, &store.load_grants()?)?;
                if before != responsibility::digest(&state) {
                    persist(&store, session, state, action, &result)?;
                }
                Ok(result)
            };
            run().map_err(MannaError::MutationRejected)
        })
        .map_err(|e| e.to_string())
}

fn assignment<'a>(state: &'a TeamState, req: &Request) -> Result<&'a teams::Assignment, String> {
    state.request(&req.board_id, &req.authority_id, &req.contract)?;
    let id = required(&req.assignment, "assignment")?;
    let a = state
        .assignments
        .get(id)
        .ok_or("invalid_work: assignment not found")?;
    if a.generation != req.expected_generation {
        return Err("stale_generation: assignment changed".into());
    }
    if req
        .run_generation
        .is_some_and(|g| g != state.runs[&a.run].generation)
    {
        return Err("stale_generation: run control changed".into());
    }
    Ok(a)
}

fn digest_file(path: &Path) -> Result<String, String> {
    if path.is_symlink() || !path.is_absolute() {
        return Err("invalid_reader: require absolute non-symlink executable".into());
    }
    Ok(format!(
        "sha256:{:x}",
        Sha256::digest(std::fs::read(path).map_err(|e| e.to_string())?)
    ))
}

fn observe_host(id: &str) -> Result<Value, String> {
    let board = open_board();
    let store = managed_store();
    let session = require_session_identity();
    let original = store
        .load_managed()?
        .teams
        .ok_or("invalid_work: no teams")?;
    let a = original
        .assignments
        .get(id)
        .ok_or("invalid_work: assignment not found")?;
    if a.surface != Surface::Host {
        return Err("invalid_request: observe is the host receipt path".into());
    }
    let reader = original
        .readers
        .get(&a.selection.host)
        .ok_or("host_unavailable: no trusted host journal reader registered")?;
    let pin = digest_file(&reader.program)?;
    if pin != reader.sha256 {
        return Err("untrusted_host_reader: executable revision changed".into());
    }
    // Read only. A caller can request observation, never provide its result.
    let query = json!({"contract": teams::HOST_CONTRACT, "board_id": original.board_id, "authority_id": original.authority_id,
        "assignment_id": id, "launch_id": a.launch.id, "attempt": a.attempt, "generation": a.generation,
        "host": a.selection.host, "interruptions": a.interruptions});
    let answer = run_json_context(
        &reader.program,
        &["assignment-receipt"],
        &reader.home,
        Some(&query),
        Some(&reader.home),
    )?;
    let observation: Observation =
        serde_json::from_value(answer).map_err(|e| format!("invalid_host_binding: {e}"))?;
    let result = mutate(
        &original.board_id,
        &original.authority_id,
        &session,
        "teams_observe",
        |state, _, _| {
            let current = state
                .readers
                .get(&a.selection.host)
                .ok_or("host_unavailable")?;
            if current.program != reader.program
                || current.home != reader.home
                || current.sha256 != pin
                || digest_file(&current.program)? != pin
            {
                return Err(
                    "untrusted_host_reader: registration changed during observation".into(),
                );
            }
            teams::observe(state, &observation)?;
            Ok(json!({"assignment": state.assignments[id]}))
        },
    )?;
    drop(board);
    Ok(result)
}

fn current_reservation(
    board_id: &str,
    authority_id: &str,
    admission: &Admission,
) -> Result<(std::fs::File, Value), String> {
    use fs2::FileExt;
    // Caller holds Manna -> project. Coord's final lock follows that same order.
    let gate = lead_cli::project_authority(board_id, authority_id)?;
    let root = gate.parent().unwrap().join("coord-canonical");
    let lock_path = root.join(".lock");
    if lock_path.is_symlink() {
        return Err("invalid_state: symlinked Coord lock".into());
    }
    let lock = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(lock_path)
        .map_err(|e| e.to_string())?;
    lock.lock_exclusive().map_err(|e| e.to_string())?;
    let path = root.join("claims.json");
    if path.is_symlink() {
        return Err("invalid_state: symlinked Coord reservations".into());
    }
    let claims: Value = serde_json::from_slice(&std::fs::read(path).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    let reservations = claims["reservations"]
        .as_object()
        .ok_or("reservation_missing")?;
    let r = reservations
        .values()
        .find(|r| {
            r["assignment"]["item_id"] == admission.claim.item
                && r["assignment"]["claimant"] == admission.claim.worker.session
                && r["assignment"]["claim_proof"] == admission.claim.worker.proof
                && r["assignment"]["claimed_at"]
                    .as_str()
                    .and_then(|s| DateTime::parse_from_rfc3339(s).ok())
                    .map(|t| t.with_timezone(&Utc))
                    == Some(admission.claim.at)
        })
        .ok_or("reservation_missing: claim has no accepted editing reservation")?;
    if r["contract"] != "coord-reservation/1"
        || r["state"] != "active"
        || r["assignment"]["attempt"] != admission.claim.attempt
        || r["assignment"]["work_order"] != json!(admission.claim.work_order)
        || r["checkout"]["root"]
            .as_str()
            .map(Path::new)
            .and_then(|p| p.canonicalize().ok())
            != Some(admission.checkout.clone())
    {
        return Err(
            "stale_reservation: attempt, work order, checkout or reservation changed".into(),
        );
    }
    Ok((lock, r.clone()))
}

fn start_work(req: &Request, session: &SessionIdentity) -> Result<Value, String> {
    let id = required(&req.item, "item")?;
    let checkout = required(&req.checkout, "checkout")?
        .canonicalize()
        .map_err(|e| e.to_string())?;
    let board = open_board();
    let store = managed_store();
    let initial = state(&store, &req.board_id, &req.authority_id)?;
    if assignment(&initial, req)?.surface == Surface::Host {
        observe_host(required(&req.assignment, "assignment")?)?;
    }
    // Control generation is a fresh admission fence, not a different work
    // operation. After resume the same crashed start can recheck current control.
    let digest = responsibility::digest(&(
        &req.assignment,
        &req.item,
        &req.work_order,
        &checkout,
        req.expected_generation,
        &req.operation_id,
    ));
    responsibility::validate_operation_id(&req.operation_id)?;
    lead_cli::project_authority(&req.board_id, &req.authority_id)?;
    let claimed = board
        .claim_issue_prepared(id, session, |before, claimed, issues| {
            let _gate = lead_cli::lock_project(&req.board_id, &req.authority_id)?;
            if let Some(refusal) = store.incomplete_transaction(id)? {
                return Err(refusal);
            }
            let managed = store.load_managed()?;
            let mut state = state(&store, &req.board_id, &req.authority_id)?;
            let a = assignment(&state, req)?.clone();
            let root = teams::item(issues, &a.selection.item)?;
            let waiting = teams::waiting(&state, &a, root, issues);
            if !waiting.is_empty() {
                return Err(format!("work_waiting: {}", waiting.join(", ")));
            }
            let binding = a.launch.binding.as_ref().ok_or("launch_unestablished")?;
            teams::valid_binding(&a, binding)?;
            if binding.worker != Principal::of(session) {
                return Err("missing_authority: only the bound worker may start".into());
            }
            teams::verify_order(&crate::board_root(), root, issues)?;
            teams::staffing_current(&a, root, &store.load_grants()?)?;
            teams::verify_order(&crate::board_root(), before, issues)?;
            teams::actionable(before, false)?;
            if required(&req.work_order, "work_order")? != &WorkOrder::of(before)? {
                return Err("work_order_revised: start request is stale".into());
            }
            if a.selected_orders.get(id) != Some(&WorkOrder::of(before)?) {
                return Err("scope_changed: child was not staffed at this revision".into());
            }
            if !before.blocked_by.is_empty()
                && before.blocked_by.iter().any(|id| {
                    !issues
                        .iter()
                        .any(|i| &i.id == id && i.status == IssueStatus::Done)
                })
            {
                return Err("work_waiting: prerequisites are incomplete".into());
            }
            if root.issue_type == IssueType::Track {
                if before.track.as_deref() != Some(root.id.as_str()) {
                    return Err("scope_changed: child moved".into());
                }
                if a.admissions.values().any(|ad| {
                    ad.claim.item != *id
                        && teams::item(issues, &ad.claim.item)
                            .is_ok_and(|i| i.status != IssueStatus::Done)
                }) {
                    return Err("work_waiting: one-worker track already has unfinished work".into());
                }
                if !a.admissions.contains_key(id) {
                    let next = manna_core::track::track_children(
                        issues,
                        root,
                        &manna_core::workflow::handoff_order_ids(&crate::board_root()),
                        &manna_core::state::DEFAULT_DECISION_MARKERS
                            .iter()
                            .map(|m| m.to_string())
                            .collect::<Vec<_>>(),
                    )
                    .eligible
                    .into_iter()
                    .find(|id| a.selected_orders.contains_key(id));
                    if next.as_ref() != Some(id) {
                        return Err("work_waiting: child is not children.next".into());
                    }
                }
            } else if &root.id != id {
                return Err("scope_changed: item is outside this assignment".into());
            }
            // No competing team or track driver can adopt the same child's claim.
            if state.assignments.values().any(|other| {
                other.id != a.id
                    && (other.selection.item == *id || other.admissions.contains_key(id))
            }) {
                return Err("assignment_conflict: another assignment owns this item".into());
            }
            let claim = Claim::of(claimed, &managed)?;
            if let Some(old) = a.admissions.get(id) {
                if old.operation_id != req.operation_id
                    || old.request_digest != digest
                    || old.checkout != checkout
                {
                    return Err("operation_conflict: recover the original start request".into());
                }
                if old.claim != claim {
                    // Before-row crash: the old prospective claim never landed.
                    if before.status != IssueStatus::Open {
                        return Err(
                            "claim_changed: refusing to adopt another claim incarnation".into()
                        );
                    }
                } else {
                    return Ok(());
                }
            } else if before.claimed_by.is_some() {
                return Err("competing_claim: a manual claim is not a Teams admission".into());
            }
            let admission = Admission {
                operation_id: req.operation_id.clone(),
                request_digest: digest.clone(),
                request: json!(req),
                claim,
                checkout: checkout.clone(),
                reservation: None,
                generation: a.generation,
            };
            state
                .assignments
                .get_mut(&a.id)
                .unwrap()
                .admissions
                .insert(id.clone(), admission);
            persist(
                &store,
                session,
                state,
                "teams_claim_prepared",
                &json!({"assignment": a.id, "item": id}),
            )?;
            fault("before_teams_claim");
            Ok(())
        })
        .map_err(|e| e.to_string())?;
    fault("after_teams_claim");
    let state = state(&store, &req.board_id, &req.authority_id)?;
    let a = assignment(&state, req)?;
    let coord = coord_program().ok_or("source_unavailable: Coord unavailable")?;
    let view = run_json(
        &coord,
        &["guard", "assignment", id, "--json"],
        &checkout,
        None,
    )?;
    // One track worker moves the editing boundary only after its prior child
    // reached canonical completion. Use the existing owner release operation,
    // never remove a claim or another worker's reservation to make room.
    let completed = board
        .with_board_lock(|| {
            let issues = board.load_issues()?;
            let managed = store.load_managed().map_err(MannaError::MutationRejected)?;
            Ok(a.admissions
                .values()
                .filter(|ad| {
                    ad.claim.item != *id
                        && ad.claim.worker == Principal::of(session)
                        && teams::item(&issues, &ad.claim.item).is_ok_and(|i| {
                            i.status == IssueStatus::Done
                                && Claim::of(i, &managed).ok().as_ref() == Some(&ad.claim)
                        })
                })
                .cloned()
                .collect::<Vec<_>>())
        })
        .map_err(|e| e.to_string())?;
    for previous in completed {
        let Some(recorded) = &previous.reservation else {
            continue;
        };
        let current = view["reservations"]
            .as_array()
            .and_then(|rows| rows.iter().find(|r| r["id"] == recorded["id"]))
            .ok_or("reservation_missing: completed track child lost its reservation record")?;
        if current["assignment"] != recorded["assignment"]
            || current["principal"] != recorded["principal"]
        {
            return Err("stale_reservation: completed child ownership changed".into());
        }
        if current["state"] == "released" {
            continue;
        }
        let release = json!({"contract": "coord-reservation/1", "operation_id": format!("teams-complete:{}:{}", a.id, previous.claim.item),
            "authority_id": req.authority_id, "assignment": recorded["assignment"], "expected_generation": recorded["generation"],
            "reason": "The same track worker is advancing after canonical child completion"});
        run_json(
            &coord,
            &["guard", "release", "--request", "-", "--json"],
            &previous.checkout,
            Some(&release),
        )?;
    }
    let held = view["reservations"].as_array().and_then(|rows| {
        rows.iter()
            .find(|r| r["assignment"] == view["assignment"] && r["state"] == "active")
    });
    let request = json!({"contract": "coord-reservation/1", "operation_id": format!("teams-{}:{}", if held.is_some() { "verify" } else { "reserve" }, req.operation_id),
        "authority_id": req.authority_id, "assignment": view["assignment"],
        "expected_generation": held.map(|r| r["generation"].clone()).unwrap_or(json!(0)), "paths": a.selection.paths});
    run_json(
        &coord,
        &[
            "guard",
            if held.is_some() { "verify" } else { "reserve" },
            "--request",
            "-",
            "--json",
        ],
        &checkout,
        Some(&request),
    )?;
    fault("after_teams_reservation");
    mutate(
        &req.board_id,
        &req.authority_id,
        session,
        "teams_work_started",
        |state, issues, _| {
            let a = assignment(state, req)?.clone();
            let root = teams::item(issues, &a.selection.item)?;
            teams::staffing_current(&a, root, &store.load_grants()?)?;
            let reasons = teams::waiting(state, &a, root, issues);
            if !reasons.is_empty() {
                return Err(format!("work_waiting: {}", reasons.join(", ")));
            }
            let current = teams::item(issues, id)?;
            if current
                .blocked_by
                .iter()
                .any(|id| !teams::item(issues, id).is_ok_and(|i| i.status == IssueStatus::Done))
                || (root.issue_type == IssueType::Track
                    && a.admissions.values().any(|other| {
                        other.claim.item != *id
                            && !teams::item(issues, &other.claim.item)
                                .is_ok_and(|i| i.status == IssueStatus::Done)
                    }))
            {
                return Err(
                    "work_waiting: track or prerequisites changed during reservation admission"
                        .into(),
                );
            }
            let ad = a.admissions.get(id).ok_or("admission_missing")?;
            if Claim::of(current, &store.load_managed()?)? != ad.claim
                || current.status != IssueStatus::InProgress
                || claimed.claimed_at != current.claimed_at
            {
                return Err("claim_changed: start lost its claim".into());
            }
            teams::verify_order(&crate::board_root(), current, issues)?;
            let (_coord_lock, reservation) =
                current_reservation(&req.board_id, &req.authority_id, ad)?;
            state
                .assignments
                .get_mut(&a.id)
                .unwrap()
                .admissions
                .get_mut(id)
                .unwrap()
                .reservation = Some(reservation);
            Ok(
                json!({"admitted": true, "assignment": a.id, "item": id, "admission": state.assignments[&a.id].admissions[id]}),
            )
        },
    )
}

#[derive(Debug, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct EffectRequest {
    contract: String,
    board_id: String,
    authority_id: String,
    operation_id: String,
    fence: teams::FinalFence,
    decision: responsibility::DecisionFence,
    submission: String,
    target: String,
    expected_sha: String,
    new_sha: String,
    #[serde(default)]
    integration: Option<super::integration_cli::Request>,
}

/// This is MI's short local ref effect, not a candidate builder or scheduler.
/// MI performs review/policy/candidate validation first and supplies their exact
/// submission and authority fence. No tests, shell, transport or model runs in
/// this critical section. Pause and transfer use the same board lock.
fn final_effect(req: EffectRequest, session: &SessionIdentity) -> Result<Value, String> {
    fn sha(s: &str) -> bool {
        [40, 64].contains(&s.len()) && s.bytes().all(|b| b.is_ascii_hexdigit())
    }
    if !req.target.starts_with("refs/heads/")
        || !sha(&req.expected_sha)
        || !sha(&req.new_sha)
        || req.expected_sha == req.new_sha
    {
        return Err("invalid_request: a named local branch and distinct exact old/new commit SHAs are required".into());
    }
    let board = open_board();
    let store = managed_store();
    lead_cli::project_authority(&req.board_id, &req.authority_id)?;
    let digest = responsibility::digest(&req);
    pause_before_lock();
    board.with_board_lock(|| {
        let run = || -> Result<Value, String> {
            let _project = lead_cli::lock_project(&req.board_id, &req.authority_id)?;
            if let Some(refusal) = store.incomplete_transaction(&req.fence.claim.item)? { return Err(refusal); }
            let managed = store.load_managed()?;
            let mut state = state(&store, &req.board_id, &req.authority_id)?;
            state.request(&req.board_id, &req.authority_id, &req.contract)?;
            let replay = state.replay(&req.operation_id, session, &digest)?;
            if replay.as_ref().is_some_and(|v| v["state"] == "completed") {
                return Ok(json!({"effect": replay, "duplicate": true}));
            }
            let resolve = Command::new("git").args(["rev-parse", "--verify", &req.target]).output().map_err(|e| e.to_string())?;
            if !resolve.status.success() { return Err("target_unavailable".into()); }
            let target = String::from_utf8(resolve.stdout).map_err(|e| e.to_string())?.trim().to_string();
            // A recorded intent plus its exact ref result proves an already
            // completed effect. Finish its receipt even if a pause came later.
            if replay.is_some() && (target == req.new_sha || Command::new("git")
                .args(["merge-base", "--is-ancestor", &req.new_sha, &target]).output().map_err(|e| e.to_string())?.status.success()) {
                let result = state.record(&req.operation_id, session, digest.clone(), json!({"state": "completed", "target": req.target, "sha": req.new_sha}));
                persist(&store, session, state, "teams_effect_recovered", &result)?;
                return Ok(json!({"effect": result, "duplicate": true}));
            }
            let issues = board.load_issues().map_err(|e| e.to_string())?;
            teams::verify_final(&state, &managed, &issues, &req.fence)?;
            let issue = teams::item(&issues, &req.fence.claim.item)?;
            teams::verify_order(&crate::board_root(), issue, &issues)?;
            let root = teams::item(&issues, &state.assignments[&req.fence.assignment_id].selection.item)?;
            teams::verify_order(&crate::board_root(), root, &issues)?;
            let grants = store.load_grants()?;
            teams::staffing_current(&state.assignments[&req.fence.assignment_id], root, &grants)?;
            let authority = Authority::for_capability(session, issue, &grants, Capability::Integrate);
            responsibility::check_fence(&req.decision, &authority.decision)?;
            if !authority.coordinates() { return Err("missing_authority: current integration grant required".into()); }
            let submission = managed.items.get(&issue.id).and_then(|r| r.current_submission()).ok_or("submission_missing")?;
            if submission.key() != req.submission || submission.status != "submitted" { return Err("submission_changed".into()); }
            let ad = &state.assignments[&req.fence.assignment_id].admissions[&issue.id];
            let (_coord, reservation) = current_reservation(&req.board_id, &req.authority_id, ad)?;
            if Some(&reservation) != ad.reservation.as_ref() { return Err("stale_reservation: editing boundary changed before effect".into()); }
            if target != req.expected_sha { return Err("target_changed: rebuild and validate the candidate".into()); }
            let integration = req.integration.as_ref().ok_or("review_required: manna-integration/1 candidate and review binding required")?;
            if integration.action != "land" || integration.item != issue.id || integration.submission != req.submission
                || integration.base_sha != req.expected_sha || integration.candidate_sha != req.new_sha || integration.target != req.target
                || integration.team_fence.as_ref() != Some(&req.fence) || integration.decision.as_ref() != Some(&req.decision) {
                return Err("invalid_request: integration and Teams fences differ".into());
            }
            let policy_guard = super::integration_cli::PolicyGuard::acquire()?;
            super::integration_cli::verify(integration, issue, &managed, &grants, true)?;
            super::integration_cli::validate_receipt(integration)?;
            // Actual candidate changes must remain inside the admitted editing
            // boundary, including changes introduced by a conflict resolution.
            let changed = Command::new("git").args(["diff", "--name-only", "-z", &req.expected_sha, &req.new_sha, "--"])
                .output().map_err(|e| e.to_string())?;
            if !changed.status.success() { return Err("candidate_unavailable".into()); }
            let paths = reservation["paths"].as_array().ok_or("invalid_reservation")?;
            for bytes in changed.stdout.split(|b| *b == 0).filter(|s| !s.is_empty()) {
                let path = std::str::from_utf8(bytes).map_err(|_| "outside_reservation: non-UTF8 path")?;
                if !paths.iter().filter_map(Value::as_str).any(|p| p == "." || path == p || path.starts_with(&format!("{}/", p.trim_end_matches('/')))) {
                    return Err(format!("outside_reservation: {path}"));
                }
            }
            let pending = state.record(&req.operation_id, session, digest.clone(), json!({"state": "pending", "target": req.target,
                "expected_sha": req.expected_sha, "new_sha": req.new_sha, "fence": req.fence, "submission": req.submission}));
            persist(&store, session, state.clone(), "teams_effect_intent", &pending)?;
            fault("after_teams_effect_intent");
            let via = super::integration_cli::advance(integration)?;
            drop(policy_guard);
            fault("after_teams_effect");
            let completed = state.record(&req.operation_id, session, digest.clone(), json!({"state": "completed", "target": req.target, "sha": req.new_sha}));
            persist(&store, session, state, "teams_effect_completed", &completed)?;
            Ok(json!({"effect": completed, "duplicate": false, "accepted": false, "via": via}))
        };
        run().map_err(MannaError::MutationRejected)
    }).map_err(|e| e.to_string())
}

pub(super) fn integration_effect(
    board: &str, authority: &str, fence: teams::FinalFence,
    req: super::integration_cli::Request, session: &SessionIdentity,
) -> Result<Value, String> {
    let effect = EffectRequest {
        contract: teams::CONTRACT.into(), board_id: board.into(), authority_id: authority.into(),
        // One durable effect per validated gate. A resumed/rebuilt admission
        // can use a new fence; the old candidate stays recorded for recovery.
        operation_id: format!("mi:{}", responsibility::digest(&req)),
        fence, decision: req.decision.clone().ok_or("missing_authority: integration decision required")?,
        submission: req.submission.clone(), target: req.target.clone(),
        expected_sha: req.base_sha.clone(), new_sha: req.candidate_sha.clone(), integration: Some(req),
    };
    final_effect(effect, session)
}

pub fn cmd_teams(command: TeamCommands) -> ! {
    let output_json = match &command {
        TeamCommands::Plan { json, .. }
        | TeamCommands::Directory { json }
        | TeamCommands::Reconcile { json }
        | TeamCommands::Control { json, .. }
        | TeamCommands::Dispatch { json, .. }
        | TeamCommands::Bind { json, .. }
        | TeamCommands::Observe { json, .. }
        | TeamCommands::Reader { json, .. }
        | TeamCommands::Start { json, .. }
        | TeamCommands::Reassess { json, .. }
        | TeamCommands::Gate { json, .. } => *json,
    };
    let run = || -> Result<Value, String> {
        match command {
            TeamCommands::Directory { .. } | TeamCommands::Reconcile { .. } => {
                let reconcile = matches!(command, TeamCommands::Reconcile { .. });
                let board = open_board();
                if reconcile {
                    if let Some(state) = managed_store().load_managed()?.teams {
                        let session = require_session_identity();
                        mutate(
                            &state.board_id,
                            &state.authority_id,
                            &session,
                            "teams_reassess_requested",
                            |state, issues, _| {
                                Ok(json!({"interruption_requests": state.reconcile(issues)}))
                            },
                        )?;
                    }
                }
                let mut view = board
                    .with_board_lock(|| Ok(teams::directory(&crate::board_root(), &board.load_issues()?)))
                    .map_err(|e| e.to_string())?;
                if reconcile {
                    view["routing"] = catch_up();
                }
                Ok(view)
            }
            TeamCommands::Observe { assignment, .. } => observe_host(&assignment),
            TeamCommands::Gate { request, .. } => {
                final_effect(read(&request)?, &require_session_identity())
            }
            TeamCommands::Plan { request, .. } => {
                let req: Plan = read(&request)?;
                let session = require_session_identity();
                mutate(
                    &req.board_id,
                    &req.authority_id,
                    &session,
                    "teams_plan",
                    |state, issues, grants| {
                        for selection in &req.selections {
                            teams::verify_order(
                                &crate::board_root(),
                                teams::item(issues, &selection.item)?,
                                issues,
                            )?;
                        }
                        state.plan(&req, issues, grants, &session)
                    },
                )
            }
            command => {
                let action = match &command {
                    TeamCommands::Control { .. } => "control",
                    TeamCommands::Dispatch { .. } => "dispatch",
                    TeamCommands::Bind { .. } => "bind",
                    TeamCommands::Reader { .. } => "reader",
                    TeamCommands::Start { .. } => "start",
                    TeamCommands::Reassess { .. } => "reassess",
                    _ => unreachable!(),
                };
                let path = match command {
                    TeamCommands::Control { request, .. }
                    | TeamCommands::Dispatch { request, .. }
                    | TeamCommands::Bind { request, .. }
                    | TeamCommands::Reader { request, .. }
                    | TeamCommands::Start { request, .. }
                    | TeamCommands::Reassess { request, .. } => request,
                    _ => unreachable!(),
                };
                let req: Request = read(&path)?;
                let session = require_session_identity();
                if action == "start" {
                    return start_work(&req, &session);
                }
                mutate(
                    &req.board_id,
                    &req.authority_id,
                    &session,
                    &format!("teams_{action}"),
                    |state, issues, grants| {
                        state.request(&req.board_id, &req.authority_id, &req.contract)?;
                        if action == "control" {
                            // control owns its idempotence receipt and exact request digest.
                            return state.control(
                                required(&req.run, "run")?,
                                req.expected_generation,
                                *required(&req.paused, "paused")?,
                                required(&req.reason, "reason")?,
                                issues,
                                grants,
                                &session,
                                &req.operation_id,
                            );
                        }
                        let digest = responsibility::digest(&(action, &req));
                        if let Some(result) = state.replay(&req.operation_id, &session, &digest)? {
                            return Ok(result);
                        }
                        if action == "reader" {
                            if !session.is_operator() {
                                return Err("missing_authority: trusted host readers are operator registered".into());
                            }
                            let program = required(&req.program, "program")?;
                            let sha256 = required(&req.sha256, "sha256")?;
                            if digest_file(program)? != *sha256 {
                                return Err("invalid_reader: executable digest mismatch".into());
                            }
                            let home = std::env::var_os("HOME")
                                .ok_or("invalid_reader: operator home is missing")?;
                            let home = PathBuf::from(home)
                                .canonicalize()
                                .map_err(|e| e.to_string())?;
                            state.readers.insert(
                                required(&req.host, "host")?.clone(),
                                Reader {
                                    program: program.clone(),
                                    sha256: sha256.clone(),
                                    home,
                                },
                            );
                            return Ok(state.record(
                                &req.operation_id,
                                &session,
                                digest,
                                json!({"registered": req.host}),
                            ));
                        }
                        let a = assignment(state, &req)?.clone();
                        let issue = teams::item(issues, &a.selection.item)?;
                        let result = match action {
                            "dispatch" => {
                                teams::authorize(&session, issue, grants, Capability::Staff)?;
                                teams::verify_order(&crate::board_root(), issue, issues)?;
                                if state.paused(&a.id) {
                                    return Err("paused: no new launch admitted".into());
                                }
                                if a.launch.state != LaunchState::Requested {
                                    return Err("outcome_unknown: reconcile the original launch; do not start another worker".into());
                                }
                                if WorkOrder::of(issue)? != a.selection.work_order
                                    || issue.track != a.track
                                {
                                    return Err("scope_changed: reassess before launch".into());
                                }
                                state.assignments.get_mut(&a.id).unwrap().launch.state =
                                    LaunchState::Starting;
                                json!({"launch_admitted": true, "assignment": a.id, "launch_id": a.launch.id,
                                "generation": a.generation, "surface": a.surface, "selection": a.selection})
                            }
                            "bind" => {
                                if a.surface != Surface::Standalone {
                                    return Err("host_binding_missing: host assignment requires trusted host observation".into());
                                }
                                if a.launch.binding.is_some() {
                                    return Err(
                                        "assignment_conflict: assignment already bound".into()
                                    );
                                }
                                // Standalone adoption is explicit staffing, never ordinary claim impersonation.
                                teams::authorize(&session, issue, grants, Capability::Staff)?;
                                let b = Binding {
                                    worker: Principal::of(&session),
                                    host: a.selection.host.clone(),
                                    runtime: a.selection.runtime,
                                    conversation: required(&req.conversation, "conversation")?
                                        .clone(),
                                    incarnation: required(&req.incarnation, "incarnation")?.clone(),
                                    roster_entry: None,
                                    terminal_route: None,
                                    receipt: req.operation_id.clone(),
                                };
                                teams::valid_binding(&a, &b)?;
                                let record = state.assignments.get_mut(&a.id).unwrap();
                                record.launch.binding = Some(b);
                                record.launch.state = LaunchState::Established;
                                json!({"assignment": record})
                            }
                            "reassess" => {
                                teams::authorize(
                                    &session,
                                    issue,
                                    grants,
                                    if req.replace {
                                        Capability::Staff
                                    } else {
                                        Capability::Scope
                                    },
                                )?;
                                teams::authorize(&session, issue, grants, Capability::Staff)?;
                                teams::verify_order(&crate::board_root(), issue, issues)?;
                                teams::actionable(issue, issue.issue_type == IssueType::Track)?;
                                if req.reason.as_ref().is_none_or(|r| r.trim().is_empty()) {
                                    return Err(
                                        "invalid_request: reassessment reason is required".into()
                                    );
                                }
                                if req.replace
                                    && !matches!(
                                        a.launch.state,
                                        LaunchState::Absent | LaunchState::Stopped
                                    )
                                {
                                    return Err("execution_unknown: replacement requires trusted absent/stopped observation".into());
                                }
                                if a.admissions.values().any(|ad| {
                                    teams::item(issues, &ad.claim.item).is_ok_and(|i| {
                                        i.status != IssueStatus::Done && i.claimed_by.is_some()
                                    })
                                }) {
                                    return Err("active_claim: use the existing managed release/owner abandonment path before reassessment".into());
                                }
                                let new_order = required(&req.work_order, "work_order")?;
                                if new_order != &WorkOrder::of(issue)? {
                                    return Err("work_order_revised: reassessment is stale".into());
                                }
                                let selected = req
                                    .selected_items
                                    .clone()
                                    .unwrap_or_else(|| a.selected_orders.keys().cloned().collect());
                                if state.assignments.values().any(|other| {
                                    other.id != a.id
                                        && selected
                                            .iter()
                                            .any(|id| other.selected_orders.contains_key(id))
                                }) {
                                    return Err("assignment_conflict: selected work already has an assignment".into());
                                }
                                let mut orders = std::collections::BTreeMap::new();
                                let mut prerequisites = std::collections::BTreeMap::new();
                                let mut unfinished = false;
                                for id in selected {
                                    let child = teams::item(issues, &id)?;
                                    if child.id != issue.id
                                        && (issue.issue_type != IssueType::Track
                                            || child.track.as_deref() != Some(issue.id.as_str()))
                                    {
                                        return Err(
                                            "scope_changed: selected item is outside this track"
                                                .into(),
                                        );
                                    }
                                    if child.status == IssueStatus::Done
                                        && a.selected_orders.contains_key(&id)
                                    {
                                        teams::actionable_kind(child, false)?;
                                    } else {
                                        teams::actionable(child, false)?;
                                        unfinished = true;
                                    }
                                    teams::verify_order(&crate::board_root(), child, issues)?;
                                    prerequisites.insert(
                                        id.clone(),
                                        a.prerequisites.get(&id).cloned().unwrap_or_else(|| {
                                            teams::Prerequisites::of(child, issues)
                                        }),
                                    );
                                    orders.insert(id, WorkOrder::of(child)?);
                                }
                                if !unfinished {
                                    return Err("invalid_scope: staffing selection needs unfinished actionable work".into());
                                }
                                let paused = state.paused(&a.id);
                                let record = state.assignments.get_mut(&a.id).unwrap();
                                record.history.push(json!({"assignment": a, "reason": req.reason, "by": Principal::of(&session)}));
                                record.staffing_grant = Authority::for_capability(
                                    &session,
                                    issue,
                                    grants,
                                    Capability::Staff,
                                )
                                .grant;
                                record.generation += 1;
                                record.selection.work_order = new_order.clone();
                                record.track = issue.track.clone();
                                for interruption in &mut record.interruptions {
                                    if interruption.superseded_by.is_none()
                                        && (req.replace || !paused || !interruption.is_pause(&a.id))
                                    {
                                        interruption.superseded_by = Some(req.operation_id.clone());
                                    }
                                }
                                record.selected_orders = orders;
                                record.prerequisites = prerequisites;
                                record.admissions.clear();
                                if req.replace {
                                    record.attempt += 1;
                                    record.launch = teams::Launch {
                                        id: format!("launch-{}-{}", record.id, record.attempt),
                                        state: LaunchState::Requested,
                                        binding: None,
                                        observations: Vec::new(),
                                    };
                                } else if record.surface == Surface::Host {
                                    record.launch.state = LaunchState::Unknown;
                                }
                                json!({"assignment": record})
                            }
                            _ => unreachable!(),
                        };
                        Ok(state.record(&req.operation_id, &session, digest, result))
                    },
                )
            }
        }
    };
    let result = run().unwrap_or_else(|e| fail_team(&e, output_json));
    emit(result, output_json)
}

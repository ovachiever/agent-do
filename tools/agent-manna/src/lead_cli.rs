//! Versioned policy operations. No launch, process control or human impersonation.
use super::*;
use manna_core::responsibility::{self as lead, DelegationRequest, LeadRequest, Principal};
use serde::de::DeserializeOwned;
use serde_json::{json, Value};

#[derive(Subcommand)]
pub enum LeadCommands {
    /// Atomically appoint/transfer concrete scopes using manna-responsibility/1 JSON
    Apply {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Delegate a subset of an existing grant's delegable powers
    Delegate {
        #[arg(long)]
        request: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Shared appointments, history and pending review references (no Coord recursion)
    Directory {
        #[arg(long)]
        json: bool,
    },
    /// Resolve current ticket/track/project responsibility without launching anything
    Show {
        id: String,
        #[arg(long)]
        json: bool,
    },
    /// Read a caller-bound authority snapshot; consumers must fence its sources at effect
    Check {
        id: String,
        #[arg(long, value_enum)]
        capability: Capability,
        #[arg(long)]
        json: bool,
    },
}

fn fail_lead(message: &str, json_output: bool) -> ! {
    let reason = [
        "authority_unavailable",
        "stale_appointment",
        "scope_conflict",
        "operation_conflict",
        "missing_authority",
        "invalid_principal",
        "invalid_work",
        "invalid_scope",
        "unsupported_schema",
        "invalid_request",
    ]
    .into_iter()
    .find(|reason| message.contains(reason))
    .unwrap_or(if message.contains("incomplete") {
        "incomplete_transaction"
    } else {
        "source_unavailable"
    });
    let code = if matches!(
        reason,
        "invalid_request" | "invalid_scope" | "invalid_work" | "invalid_principal"
    ) {
        EXIT_USER_ERROR
    } else {
        EXIT_NEEDS_AUTHORIZATION
    };
    let value =
        json!({"success": false, "contract": lead::CONTRACT, "reason": reason, "error": message});
    if json_output {
        println!("{}", value);
        std::process::exit(code);
    }
    output_failure(value, code)
}

fn request<T: DeserializeOwned>(path: &Path) -> Result<T, String> {
    let text = if path == Path::new("-") {
        use std::io::Read;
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

fn coord_read(args: &[&str]) -> Result<Value, String> {
    let program = coord_program().ok_or("authority_unavailable: compatible Coord not found")?;
    // Reuse the bounded process reader used by state, with no shell/identity substitution.
    let value = manna_core::state::json_command(
        &crate::board_root(),
        &program,
        args,
        std::time::Duration::from_secs(5),
    )?;
    if value["success"] != true {
        return Err(value["error"]
            .as_str()
            .unwrap_or("Coord refused the operation")
            .into());
    }
    Ok(value)
}

pub(super) fn project_authority(board_id: &str, authority_id: &str) -> Result<PathBuf, String> {
    let view = coord_read(&["project", "inspect", "--json"])?;
    let root = std::fs::canonicalize(crate::board_root()).map_err(|e| e.to_string())?;
    if view["contract"] != "coord-project/1"
        || view["migration"]["phase"] != "active"
        || view["project"]["board_id"] != board_id
        || authority_id.is_empty()
        || view["project"]["authority_id"] != authority_id
        || view["project"]["root"].as_str() != root.to_str()
    {
        return Err("authority_unavailable: run at the active canonical project authority from coord project inspect; no worktree/replica fallback".into());
    }
    Ok(PathBuf::from(
        view["project"]["common_dir"]
            .as_str()
            .ok_or("canonical common directory unavailable")?,
    )
    .join("agent-do/coord-project.lock"))
}

pub(super) fn lock_project(board_id: &str, authority_id: &str) -> Result<std::fs::File, String> {
    use fs2::FileExt;
    let path = project_authority(board_id, authority_id)?;
    if path.is_symlink() {
        return Err("symlinked project gate".into());
    }
    let file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(&path)
        .map_err(|e| e.to_string())?;
    file.lock_exclusive().map_err(|e| e.to_string())?;
    if project_authority(board_id, authority_id)? != path {
        return Err("authority_unavailable: project route moved".into());
    }
    Ok(file)
}

/// Caller owns Manna's board lock. Keep this guard until the effect completes.
/// Legacy independent boards have no appointment route and retain their behavior.
pub(super) fn lock_recorded_authority(
    store: &ManagedStore,
) -> Result<Option<std::fs::File>, String> {
    let Some(id) = store.load_grants()?.authority_id else {
        return Ok(None);
    };
    let board_id = manna_core::federation::load_manifest(&crate::board_root(), None)?
        .ok_or("canonical board identity unavailable")?
        .board_id;
    lock_project(&board_id, &id).map(Some)
}

pub(super) fn lock_recovery_authority(
    store: &ManagedStore,
    pending: &[Intent],
) -> Result<Option<std::fs::File>, String> {
    let mut id = store.load_grants()?.authority_id;
    if let Some(teams) = store.load_managed()?.teams {
        if id.as_ref().is_some_and(|id| id != &teams.authority_id) {
            return Err("authority_unavailable: Teams and responsibility routes differ".into());
        }
        id = Some(teams.authority_id);
    }
    for teams in pending.iter().filter_map(|i| i.teams_after.as_ref()) {
        if id.as_ref().is_some_and(|id| id != &teams.authority_id) {
            return Err("authority_unavailable: recovery cannot change Teams authority".into());
        }
        id = Some(teams.authority_id.clone());
    }
    for intended in pending
        .iter()
        .filter_map(|i| i.grants_after.as_ref())
        .filter_map(|g| g.authority_id.as_ref())
    {
        if id.as_ref().is_some_and(|id| id != intended) {
            return Err(
                "authority_unavailable: recovery cannot change the recorded authority route".into(),
            );
        }
        id = Some(intended.clone());
    }
    let Some(id) = id else {
        return Ok(None);
    };
    let board_id = manna_core::federation::load_manifest(&crate::board_root(), None)?
        .ok_or("canonical board identity unavailable")?
        .board_id;
    lock_project(&board_id, &id).map(Some)
}

fn known_principal(principal: Option<&Principal>, store: &ManagedStore) -> Result<(), String> {
    let Some(p) = principal else {
        return Ok(());
    };
    p.validate()?;
    // An operator-issued identity binding remains usable when the session/host
    // is absent. Presence is not authority and transfer never needs the outgoing lead.
    let file = store.load_grants()?;
    if file
        .grants
        .iter()
        .any(|g| g.coordinator_id == p.session && g.coordinator_proof == p.proof)
        || file
            .appointments
            .values()
            .flatten()
            .any(|a| a.principal.as_ref() == Some(p))
    {
        return Ok(());
    }
    let peers = coord_read(&["peers", "--all", "--json"])?;
    if peers["peers"].as_array().is_some_and(|rows| {
        rows.iter()
            .any(|row| row["manna"]["session"] == p.session && row["manna"]["proof"] == p.proof)
    }) {
        return Ok(());
    }
    Err("invalid_principal: target has no existing proof binding in Coord or operator-issued grants; bind it with coord touch in that session".into())
}

pub fn cmd_lead(command: LeadCommands) -> ! {
    let board = open_board();
    let store = managed_store();
    match command {
        LeadCommands::Check {
            id,
            capability,
            json,
        } => {
            let session = require_session_identity();
            let result = board.with_locked_issue(&id, |issue, issues| {
                if let Some(refusal) = store.incomplete_transaction(&id)? { return Err(refusal); }
                let grants = store.load_grants()?;
                let authority = Authority::for_capability(&session, issue, &grants, capability);
                let view = lead::directory(&crate::board_root(), issues, None, None);
                if view["source"] != "available" { return Err(view["reason"].to_string()); }
                Ok(json!({"contract": lead::CONTRACT, "item": id, "capability": capability,
                    "authorized": authority.coordinates(), "principal": Principal::of(&session), "authority": authority,
                    "source_revision": view["source_revision"], "board_id": view["board_id"], "authority_id": view["authority_id"]}))
            });
            emit(
                result.unwrap_or_else(|e| fail_lead(&e.to_string(), json)),
                json,
            )
        }
        LeadCommands::Directory { json } | LeadCommands::Show { json, .. } => {
            let id = match &command {
                LeadCommands::Show { id, .. } => Some(id.as_str()),
                _ => None,
            };
            let result = board.with_board_lock(|| {
                let issues = board.load_issues()?;
                let mut view = lead::directory(&crate::board_root(), &issues, None, None);
                if view["source"] == "available" {
                    for issue in &issues {
                        view["work"][&issue.id]["claim"] = json!({
                            "session": issue.claimed_by, "proof": issue.claim_token_hash,
                            "status": issue.status
                        });
                    }
                }
                if let Some(id) = id {
                    if !issues.iter().any(|i| i.id == id) { return Err(MannaError::IssueNotFound(id.into())); }
                    Ok(json!({"responsibility": view["work"][id], "contract": lead::CONTRACT,
                        "source": view["source"], "reason": view["reason"], "board_id": view["board_id"]}))
                } else { Ok(view) }
            });
            emit(
                result.unwrap_or_else(|e| fail_lead(&e.to_string(), json)),
                json,
            )
        }
        LeadCommands::Apply {
            request: path,
            json,
        } => {
            let request: LeadRequest = request(&path).unwrap_or_else(|e| fail_lead(&e, json));
            let session = require_session_identity();
            project_authority(&request.board_id, &request.authority_id)
                .unwrap_or_else(|e| fail_lead(&e, json));
            known_principal(request.principal.as_ref(), &store)
                .unwrap_or_else(|e| fail_lead(&e, json));
            mutate(
                &board,
                &store,
                &session,
                &request.board_id,
                &request.authority_id,
                &request.operation_id,
                "lead_apply",
                json,
                |file, issues, board_id| lead::apply(file, issues, &session, board_id, &request),
            )
        }
        LeadCommands::Delegate {
            request: path,
            json,
        } => {
            let request: DelegationRequest = request(&path).unwrap_or_else(|e| fail_lead(&e, json));
            let session = require_session_identity();
            project_authority(&request.board_id, &request.authority_id)
                .unwrap_or_else(|e| fail_lead(&e, json));
            known_principal(Some(&request.principal), &store)
                .unwrap_or_else(|e| fail_lead(&e, json));
            mutate(
                &board,
                &store,
                &session,
                &request.board_id,
                &request.authority_id,
                &request.operation_id,
                "lead_delegate",
                json,
                |file, issues, board_id| lead::delegate(file, issues, &session, board_id, &request),
            )
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn mutate<F>(
    board: &MannaStore,
    store: &ManagedStore,
    session: &SessionIdentity,
    board_id: &str,
    authority_id: &str,
    operation_id: &str,
    action: &str,
    json: bool,
    apply: F,
) -> !
where
    F: FnOnce(&mut GrantFile, &[Issue], &str) -> Result<lead::Operation, String>,
{
    pause_before_lock();
    let result = board.with_board_lock(|| {
        let run = || -> Result<lead::Operation, String> {
            let _project_guard = lock_project(board_id, authority_id)?;
            if let Some(refusal) = store.incomplete_transaction(BOARD_SCOPE)? {
                return Err(refusal);
            }
            let issues = board.load_issues().map_err(|e| e.to_string())?;
            let canonical = manna_core::federation::load_manifest(&crate::board_root(), None)?
                .ok_or("canonical board identity unavailable")?;
            let mut grants = store.load_grants()?;
            let replay = grants.operations.contains_key(operation_id);
            let operation = apply(&mut grants, &issues, &canonical.board_id)?;
            if replay {
                return Ok(operation);
            }
            let event = lifecycle_event(
                action,
                BOARD_SCOPE,
                session,
                if session.is_operator() {
                    "operator"
                } else {
                    "grant"
                },
                None,
                None,
                None,
                Some(json!({"operation_id": operation_id, "result": operation})),
            );
            let intent = intent_for(session, BOARD_SCOPE, event, None, Some(grants));
            store.begin_transaction(&intent)?;
            fault("after_board_intent");
            store
                .finish_transaction(&intent)
                .map_err(|e| transaction_failed(&intent, e))?;
            Ok(operation)
        };
        run().map_err(MannaError::MutationRejected)
    });
    let operation = result.unwrap_or_else(|e| fail_lead(&e.to_string(), json));
    fault("after_lead_commit");
    // Never hold Manna's board lock while materializing the other store.
    // The persisted operation is the retry source if Coord is unavailable.
    emit(
        json!({"contract": lead::CONTRACT, "operation_id": operation_id, "operation": operation, "catch_up": catch_up()}),
        json,
    )
}

pub(super) fn catch_up() -> Value {
    coord_read(&["work", "sync", "--json"]).unwrap_or_else(|reason|
        json!({"source": "pending", "reason": reason, "next": "agent-do coord work sync --json"}))
}

//! Launch-environment inspection and running identity consistency (mn-ff9415).
//! Preflight has no identity/store/ancestry side effects and never emits values.

use manna_core::issue::SessionIdentity;
use serde_json::{json, Value};

use crate::IdentitySource;

pub const HEALTH_CONTRACT: &str = "session-identity-health/1";
const LAUNCH_CONTRACT: &str = include_str!("../../../lib/launch-identity.json");
const PIN_KEYS: [&str; 2] = ["MANNA_SESSION_ID", "MANNA_SESSION_TOKEN"];

fn nonempty(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|s| !s.trim().is_empty())
}

/// A complete pin follows the same validation as identity resolution. Presence
/// alone cannot prove intent: launchers must preserve a pair only on purpose.
fn pin_status() -> &'static str {
    match (nonempty(PIN_KEYS[0]), nonempty(PIN_KEYS[1])) {
        (Some(id), Some(token)) => {
            if SessionIdentity::from_token(&id, &token).is_ok() {
                "complete"
            } else {
                "invalid-pin"
            }
        }
        (Some(_), None) | (None, Some(_)) => "half-pinned",
        (None, None) => "absent",
    }
}

pub fn preflight() -> Value {
    // The build carries the authoritative list. A consumer can compare its
    // digest to the JSON it used to clear the environment before launching.
    use sha2::{Digest, Sha256};
    let contract: Value = serde_json::from_str(LAUNCH_CONTRACT)
        .expect("the checked-in launch identity contract must be valid JSON");
    let clear = contract["clear"].as_array().expect("launch clear list");
    let pin = pin_status();
    let present: Vec<Value> = clear
        .iter()
        .filter(|entry| std::env::var_os(entry["name"].as_str().expect("clear name")).is_some())
        .map(|entry| {
            let mut entry = entry.clone();
            let name = entry["name"].as_str().expect("clear name");
            entry["disposition"] = json!(if pin == "complete" && PIN_KEYS.contains(&name) {
                "pin"
            } else {
                "leak"
            });
            entry
        })
        .collect();
    let leaks: Vec<Value> = present
        .iter()
        .filter(|v| v["disposition"] == "leak")
        .cloned()
        .collect();
    let ready = leaks.is_empty();
    json!({
        "success": ready,
        "contract": "launch-preflight/1",
        "launch_contract": contract["contract"],
        "launch_contract_digest": format!("sha256:{:x}", Sha256::digest(LAUNCH_CONTRACT.as_bytes())),
        "ready": ready,
        "status": if !ready { "contaminated" } else if pin == "complete" { "pinned" } else { "clean" },
        "checked_count": clear.len(),
        "present": present,
        "leaks": leaks,
        "pin": {"status": pin, "variables": PIN_KEYS},
        "note": "Inspect the final environment before starting the runtime. Even empty clear-list variables are present. Only a complete valid explicit Manna pin is exempt; keep it only when deliberately assigned. No environment values are printed."
    })
}

pub fn unavailable(reason: &str) -> Value {
    json!({"contract": HEALTH_CONTRACT, "scope": "identity-consistency",
           "status": "unavailable", "ready": false, "reason": reason})
}

/// Manna's resolution is authoritative for pins and host bindings. For an
/// environment-borne identity, compare the full opaque ids, never the compact
/// public labels: distinct threads can have the same displayed prefix.
pub fn health(source: IdentitySource) -> Value {
    let (status, runtime, variable) = match source {
        IdentitySource::Explicit => ("pinned", None, None),
        IdentitySource::Host { runtime } => ("host-bound", Some(runtime), None),
        IdentitySource::Operator => ("operator", None, None),
        IdentitySource::Environment { runtime, variable } => {
            ("consistent", Some(runtime), Some(variable))
        }
    };
    let mut report = json!({"contract": HEALTH_CONTRACT, "scope": "identity-consistency",
                            "status": status, "ready": true, "issues": []});
    if let Some(runtime) = runtime {
        report["runtime"] = json!(runtime);
    }
    let Some(variable) = variable else {
        return report;
    };
    let thread = nonempty(variable).unwrap_or_default();
    let coord = nonempty("AGENT_DO_COORD_SESSION");
    report["runtime_identity"] = json!({"variable": variable, "id": thread});
    report["coord_session"] = json!(coord);
    let mut issues = Vec::new();
    if coord.as_ref().is_some_and(|id| id != &thread) {
        issues.push(json!({
            "kind": "coord-runtime-mismatch",
            "variables": [variable, "AGENT_DO_COORD_SESSION"],
            "read_by": "manna, coord",
            "why": "Manna reads the runtime thread while Coord is named by a different session. The launch environment was not cleared, or an override conflicts with the runtime."
        }));
    }
    // Cursor returns CLAUDE_SESSION_ID, but cannot remove an inherited thread
    // variable from ordinary commands. Report that disagreement even if the
    // caller did not carry a coord override.
    if matches!(variable, "CODEX_THREAD_ID" | "CLAUDE_THREAD_ID")
        && nonempty("CLAUDE_SESSION_ID").is_some_and(|id| id != thread)
    {
        issues.push(json!({
            "kind": "thread-session-mismatch",
            "variables": [variable, "CLAUDE_SESSION_ID"],
            "read_by": "manna, coord",
            "why": "The higher-priority thread variable disagrees with the session id returned by the Claude or Cursor hook. The runtime owning these variables cannot be established from this environment alone."
        }));
    }
    report["ready"] = json!(issues.is_empty());
    report["status"] = json!(if issues.is_empty() {
        "consistent"
    } else {
        "mismatch"
    });
    report["issues"] = json!(issues);
    report
}

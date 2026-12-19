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

fn normalized_id(value: &str) -> String {
    value
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .map(|c| c.to_ascii_lowercase())
        .collect()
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

/// Ordered environment identity candidates, validated against lib/runtimes.json.
pub const ENVIRONMENT_IDENTITIES: &[(&str, &str)] = &[
    ("codex", "CODEX_THREAD_ID"),
    ("droid", "DROID_SESSION_ID"),
    ("droid", "FACTORY_SESSION_ID"),
    ("cursor", "CURSOR_SESSION_ID"),
    ("amp", "AMP_THREAD_ID"),
    ("amp", "AMP_CURRENT_THREAD_ID"),
    ("claude", "CLAUDE_THREAD_ID"),
    ("claude", "CLAUDE_SESSION_ID"),
    ("claude", "CLAUDE_AGENT_ID"),
    ("claude", "CLAUDE_CODE_SESSION_ID"),
    ("opencode", "OPENCODE_SESSION_ID"),
];

/// Manna's resolution is authoritative for pins and host bindings. For an
/// environment-borne identity, compare the full opaque ids, never the compact
/// public labels: distinct threads can have the same displayed prefix.
pub fn health(source: IdentitySource) -> Value {
    let (status, mut runtime, mut variable) = match source {
        IdentitySource::Explicit => ("pinned", None, None),
        IdentitySource::Host { runtime } => ("host-bound", Some(runtime), None),
        IdentitySource::Operator => ("operator", None, None),
        IdentitySource::Environment { runtime, variable } => {
            ("consistent", Some(runtime), Some(variable))
        }
    };
    // A pin selects Manna's proof, not the runtime or Coord's name. Retain
    // that basis but still disclose disagreements in the carried identities.
    if matches!(source, IdentitySource::Explicit) {
        for &(name, key) in ENVIRONMENT_IDENTITIES {
            if nonempty(key).is_some() {
                runtime = Some(name);
                variable = Some(key);
                break;
            }
        }
    }
    let mut report = json!({"contract": HEALTH_CONTRACT, "scope": "identity-consistency",
                            "status": status, "basis": status, "ready": true, "issues": []});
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
    if coord
        .as_ref()
        .is_some_and(|id| normalized_id(id) != normalized_id(&thread))
    {
        issues.push(json!({
            "kind": "coord-runtime-mismatch",
            "variables": [variable, "AGENT_DO_COORD_SESSION"],
            "read_by": "manna, coord",
            "why": "The carried runtime thread and Coord session disagree. An inherited command override is a conflict; a hook payload may legitimately name a root session different from its thread. An explicit Manna pin does not establish ownership of that Coord row."
        }));
    }
    // The hook session takes precedence over Claude Code's native export.
    // Neither can remove an inherited thread variable from ordinary commands:
    // report a disagreement even without a coord override.
    let claude_session = ["CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID"]
        .into_iter()
        .find_map(|name| nonempty(name).map(|id| (name, id)));
    if let Some((claude_var, session)) = claude_session {
        if matches!(variable, "CODEX_THREAD_ID" | "CLAUDE_THREAD_ID")
            && normalized_id(&session) != normalized_id(&thread)
        {
            issues.push(json!({
                "kind": "thread-session-mismatch",
                "variables": [variable, claude_var],
                "read_by": "manna, coord",
                "why": "The higher-priority thread variable disagrees with the Claude or Cursor hook session or Claude Code's native session export. The runtime owning these variables cannot be established from this environment alone."
            }));
        }
    }
    report["ready"] = json!(issues.is_empty());
    report["status"] = json!(if issues.is_empty() {
        status
    } else {
        "mismatch"
    });
    report["issues"] = json!(issues);
    report
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn runtime_registry_matches_identity_and_operator_tables() {
        let registry: Value =
            serde_json::from_str(include_str!("../../../lib/runtimes.json")).unwrap();
        assert_eq!(registry["contract"], "agent-do-runtimes/1");
        let candidates: Vec<(&str, &str)> = registry["identity_variables"]
            .as_array()
            .unwrap()
            .iter()
            .map(|row| (row[1].as_str().unwrap(), row[0].as_str().unwrap()))
            .collect();
        assert_eq!(candidates, ENVIRONMENT_IDENTITIES);
        let launch: Value = serde_json::from_str(LAUNCH_CONTRACT).unwrap();
        for (runtime, variable) in candidates {
            assert!(crate::host::OPERATOR_AGENT_MARKERS.contains(&variable));
            assert!(launch["clear"]
                .as_array()
                .unwrap()
                .iter()
                .any(|row| row["name"] == variable));
            assert!(registry["runtimes"].get(runtime).is_some());
        }
        for runtime in registry["runtimes"].as_object().unwrap().keys() {
            let parsed: manna_core::staffing::DispatchRuntime = runtime.parse().unwrap();
            assert_eq!(parsed.to_string(), *runtime);
        }
    }
}

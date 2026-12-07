use serde_json::Value;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::process::Command;

#[test]
fn plan_json_skips_reconcile_drift_scan_while_observing_live_coord_state() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("repo");
    fs::create_dir_all(&root).unwrap();

    assert!(Command::new("git")
        .args(["init", "-q"])
        .current_dir(&root)
        .status()
        .unwrap()
        .success());

    let bin = env!("CARGO_BIN_EXE_manna-core");
    assert!(Command::new(bin)
        .arg("init")
        .current_dir(&root)
        .env("AGENT_DO_HOME", temp.path().join("home"))
        .status()
        .unwrap()
        .success());

    let spy_dir = temp.path().join("spy");
    fs::create_dir_all(&spy_dir).unwrap();
    let log_path = spy_dir.join("calls.log");
    let fake_agent_do = spy_dir.join("fake-agent-do");
    let script = format!(
        "#!/bin/sh\n\
         printf '%s\\n' \"$*\" >> '{}'\n\
         case \"$*\" in\n\
           'manna reconcile --json')\n\
             exit 99\n\
             ;;\n\
           'coord peers --all --json --observe')\n\
             printf '%s\\n' '{{\"success\":true,\"observed\":true,\"peers\":[{{\"agent_id\":\"session-123456789abc\",\"status\":\"active\",\"age\":\"1s ago\",\"age_seconds\":1,\"runtime\":\"codex\"}}]}}'\n\
             ;;\n\
           'coord claims --json --observe')\n\
             printf '%s\\n' '{{\"success\":true,\"observed\":true,\"claims\":[{{\"path\":\"src/lib.rs\",\"owner\":\"session-123456789abc\",\"owner_status\":\"active\",\"reason\":\"active lane\",\"strength\":\"soft\",\"updated_at\":\"2026-12-07T00:00:00Z\"}}]}}'\n\
             ;;\n\
           'coord drops --json --observe')\n\
             printf '%s\\n' '{{\"success\":true,\"observed\":true,\"drops\":[]}}'\n\
             ;;\n\
           'coord need list --all --json --observe')\n\
             printf '%s\\n' '{{\"success\":true,\"observed\":true,\"needs\":[]}}'\n\
             ;;\n\
           *)\n\
             exit 98\n\
             ;;\n\
         esac\n",
        log_path.display()
    );
    fs::write(&fake_agent_do, script).unwrap();
    let mut perms = fs::metadata(&fake_agent_do).unwrap().permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&fake_agent_do, perms).unwrap();

    let output = Command::new(bin)
        .args(["plan", "--json"])
        .current_dir(&root)
        .env("AGENT_DO_HOME", temp.path().join("home"))
        .env("MANNA_STATE_AGENT_DO", &fake_agent_do)
        .env_remove("MANNA_STATE_LIVE_DRIFT")
        .env_remove("MANNA_STATE_COORD_FILE")
        .output()
        .unwrap();

    assert!(
        output.status.success(),
        "manna plan --json failed: stdout={} stderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );

    let payload: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(payload["success"], true, "{payload}");

    let calls = fs::read_to_string(&log_path).unwrap();
    let lines: Vec<&str> = calls.lines().collect();
    assert!(
        !lines.iter().any(|line| line.contains("reconcile")),
        "manna plan --json must never invoke manna reconcile: {lines:?}"
    );
    for expected in [
        "coord peers --all --json --observe",
        "coord claims --json --observe",
        "coord drops --json --observe",
        "coord need list --all --json --observe",
    ] {
        assert!(
            lines.contains(&expected),
            "expected live Coord observation `{expected}`, saw {lines:?}"
        );
    }
}

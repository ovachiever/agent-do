//! Black-box refusal receipts against the built CLI, with real kernel ancestry.
//! Copies of this test executable are named as runtimes; no agent is launched.
use std::os::unix::fs::PermissionsExt;
use std::process::Command;

fn candidate() -> std::path::PathBuf {
    std::env::var_os("MANNA_GUI_CANDIDATE_BINARY")
        .map(Into::into)
        .unwrap_or_else(|| env!("CARGO_BIN_EXE_manna-core").into())
}

#[test]
fn agent_subshell_cannot_forge_gui_operator_with_all_markers_removed() {
    let temp = tempfile::TempDir::new().unwrap();
    let home = temp.path().canonicalize().unwrap();
    for runtime in [
        "claude",
        "codex",
        "agy",
        "opencode",
        "droid",
        "cursor-agent",
        "amp",
    ] {
        let executable = home.join(runtime);
        std::fs::copy(std::env::current_exe().unwrap(), &executable).unwrap();
        let output = Command::new(executable)
            .args([
                "--ignored",
                "--exact",
                "gui_operator_agent_child",
                "--nocapture",
            ])
            .env("MANNA_GUI_TEST_HOME", &home)
            .env("MANNA_GUI_TEST_RUNTIME", runtime)
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{runtime}: {}{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        println!(
            "Verified {runtime}: real CLI identity and done refused with all agent markers removed"
        );
    }
}

#[test]
#[ignore = "invoked only as a named kernel-process fixture"]
fn gui_operator_agent_child() {
    let home = std::env::var("MANNA_GUI_TEST_HOME").unwrap();
    let path = std::path::Path::new(&home)
        .join("Library/Application Support/org.holyghostty.app/HolyGhostty/manna-actor.json");
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    let token = "a".repeat(64);
    std::fs::write(
        &path,
        serde_json::json!({"session_id":"holy-forged", "token":token}).to_string(),
    )
    .unwrap();
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
    let mut command = Command::new(candidate());
    for marker in manna_core::host::OPERATOR_AGENT_MARKERS {
        command.env_remove(marker);
    }
    let output = command
        .args(["identity", "--json"])
        .env("HOME", &home)
        .env("MANNA_OPERATOR", "holy-gui")
        .env("MANNA_SESSION_ID", "holy-forged")
        .env("MANNA_SESSION_TOKEN", &token)
        .output()
        .unwrap();
    assert!(
        !output.status.success(),
        "an agent was elevated: {}",
        String::from_utf8_lossy(&output.stdout)
    );
    let reply: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_ne!(reply["operator"], true);
    assert_eq!(reply["success"], false);
    let runtime = std::env::var("MANNA_GUI_TEST_RUNTIME").unwrap();
    let runtime = if runtime == "agy" {
        "antigravity"
    } else if runtime == "cursor-agent" {
        "cursor"
    } else {
        &runtime
    };
    assert!(String::from_utf8_lossy(&output.stdout).contains(&format!("beneath {runtime}")));
    assert!(!String::from_utf8_lossy(&output.stdout).contains(&token));

    // Exercise the mutation too: identity refusal must leave a real open
    // item untouched, even when the forged pin matches the private fixture.
    let root = std::path::Path::new(&home).join(format!("board-{runtime}"));
    std::fs::create_dir(&root).unwrap();
    assert!(Command::new("git")
        .args(["init", "-q"])
        .current_dir(&root)
        .status()
        .unwrap()
        .success());
    for args in [vec!["init"], vec!["create", "operator forgery must refuse"]] {
        assert!(Command::new(candidate())
            .args(args)
            .current_dir(&root)
            .env("HOME", &home)
            .env("MANNA_OPERATOR", "0")
            .env("MANNA_SESSION_ID", "fixture-creator")
            .env("MANNA_SESSION_TOKEN", &token)
            .output()
            .unwrap()
            .status
            .success());
    }
    let rows = std::fs::read_to_string(root.join(".manna/issues.jsonl")).unwrap();
    let row: serde_json::Value = serde_json::from_str(rows.lines().next().unwrap()).unwrap();
    let mut done = Command::new(candidate());
    for marker in manna_core::host::OPERATOR_AGENT_MARKERS {
        done.env_remove(marker);
    }
    let output = done
        .args(["done", row["id"].as_str().unwrap()])
        .current_dir(&root)
        .env("HOME", &home)
        .env("MANNA_OPERATOR", "holy-gui")
        .env("MANNA_SESSION_ID", "holy-forged")
        .env("MANNA_SESSION_TOKEN", &token)
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert_eq!(
        std::fs::read_to_string(root.join(".manna/issues.jsonl")).unwrap(),
        rows
    );
}

#[test]
fn holy_prefix_and_environment_flag_are_not_operator_credentials() {
    for request in ["", "1", "holy-gui"] {
        let output = Command::new(candidate())
            .args(["identity", "--json"])
            .env("MANNA_SESSION_ID", "holy-forged")
            .env("MANNA_SESSION_TOKEN", "a".repeat(64))
            .env("MANNA_OPERATOR", request)
            .env("CODEX_THREAD_ID", "forged-subsession")
            .output()
            .unwrap();
        let reply: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_ne!(reply["operator"], true);
        if request == "holy-gui" {
            assert!(!output.status.success());
        } else {
            assert!(output.status.success());
            assert_eq!(reply["operator"], false);
        }
    }
}

//! CLI contract tests for same-owner idempotent `manna-core claim <id>`.

use std::fs;
use std::path::PathBuf;
use std::process::{Command, Output};

use serde_json::Value;

const TOKEN_A: &str = "claim-owner-token-0123456789abcdef0123456789abcdef";
const TOKEN_B: &str = "claim-other-token-fedcba9876543210fedcba9876543210";

struct ClaimFixture {
    temp: tempfile::TempDir,
    root: PathBuf,
}

impl ClaimFixture {
    fn new() -> Self {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("project");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(temp.path().join("home")).unwrap();

        let fixture = Self { temp, root };
        assert!(fixture
            .command("git", "worker-a", TOKEN_A, &["init", "-q", "-b", "main"])
            .status()
            .unwrap()
            .success());
        let init = fixture.manna("worker-a", TOKEN_A, &["init"]);
        assert!(
            init.status.success(),
            "init failed: {}\n{}",
            String::from_utf8_lossy(&init.stdout),
            String::from_utf8_lossy(&init.stderr)
        );
        fixture
    }

    fn command(&self, program: &str, session_id: &str, token: &str, args: &[&str]) -> Command {
        let mut command = Command::new(program);
        command
            .env_clear()
            .current_dir(&self.root)
            .args(args)
            .env("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
            .env("HOME", self.temp.path().join("home"))
            .env("AGENT_DO_HOME", self.temp.path().join("home/.agent-do"))
            .env("AGENT_DO_MANNA_AI", "0")
            .env("MANNA_OPERATOR", "0")
            .env("MANNA_SESSION_ID", session_id)
            .env("MANNA_SESSION_TOKEN", token)
            .env("MANNA_STATE_AGENT_DO", "none")
            .env("MANNA_STATE_LIVE_DRIFT", "0");
        command
    }

    fn manna(&self, session_id: &str, token: &str, args: &[&str]) -> Output {
        self.command(env!("CARGO_BIN_EXE_manna-core"), session_id, token, args)
            .output()
            .unwrap()
    }

    fn parse(output: &Output) -> Value {
        let combined = if !output.stdout.is_empty() {
            &output.stdout
        } else {
            &output.stderr
        };
        serde_json::from_slice(combined)
            .or_else(|_| serde_yaml::from_slice(combined))
            .unwrap_or_else(|error| {
                panic!(
                    "failed to parse output ({error}): stdout={} stderr={}",
                    String::from_utf8_lossy(&output.stdout),
                    String::from_utf8_lossy(&output.stderr)
                )
            })
    }
}

#[test]
fn cli_claim_is_idempotent_for_exact_authenticated_owner_and_refuses_others() {
    let fixture = ClaimFixture::new();

    let created = fixture.manna("lead", TOKEN_A, &["create", "Pre-claimed team item"]);
    assert!(created.status.success());
    let created_payload = ClaimFixture::parse(&created);
    let id = created_payload["issue"]["id"].as_str().unwrap().to_string();

    // First claim (e.g. `manna teams start` pre-claiming under worker's identity).
    let first = fixture.manna("worker-a", TOKEN_A, &["claim", &id]);
    assert_eq!(
        first.status.code(),
        Some(0),
        "first claim failed: stdout={} stderr={}",
        String::from_utf8_lossy(&first.stdout),
        String::from_utf8_lossy(&first.stderr)
    );
    let first_payload = ClaimFixture::parse(&first);
    assert_eq!(first_payload["success"], true);
    assert_eq!(first_payload["issue"]["status"], "in_progress");
    assert_eq!(first_payload["issue"]["claimed_by"], "worker-a");
    let first_claimed_at = first_payload["issue"]["claimed_at"]
        .as_str()
        .unwrap()
        .to_string();
    let ledger_after_first = fs::read_to_string(fixture.root.join(".manna/issues.jsonl")).unwrap();

    // Second claim in a row by the exact same session ID + token (e.g. worker verifying handoff).
    let second = fixture.manna("worker-a", TOKEN_A, &["claim", &id]);
    assert_eq!(
        second.status.code(),
        Some(0),
        "idempotent re-claim failed: stdout={} stderr={}",
        String::from_utf8_lossy(&second.stdout),
        String::from_utf8_lossy(&second.stderr)
    );
    let second_payload = ClaimFixture::parse(&second);
    assert_eq!(second_payload["success"], true);
    assert_eq!(second_payload["issue"]["status"], "in_progress");
    assert_eq!(second_payload["issue"]["claimed_by"], "worker-a");
    assert_eq!(
        second_payload["issue"]["claimed_at"].as_str(),
        Some(first_claimed_at.as_str())
    );
    let ledger_after_second = fs::read_to_string(fixture.root.join(".manna/issues.jsonl")).unwrap();
    assert_eq!(
        ledger_after_second, ledger_after_first,
        "idempotent re-claim must preserve the stored row untouched"
    );

    // Same visible session ID with a mismatched token must exit 2 and refuse.
    let wrong_token = fixture.manna("worker-a", TOKEN_B, &["claim", &id]);
    assert_eq!(wrong_token.status.code(), Some(2));
    let wrong_token_payload = ClaimFixture::parse(&wrong_token);
    assert_eq!(wrong_token_payload["success"], false);
    assert!(
        wrong_token_payload["error"]
            .as_str()
            .unwrap_or_default()
            .contains("Refusing claim: Cannot claim issue with status 'in_progress', must be 'open'"),
        "unexpected error payload: {wrong_token_payload}"
    );

    // Different session ID must exit 2 and refuse with the same fail-closed message.
    let other_worker = fixture.manna("worker-b", TOKEN_B, &["claim", &id]);
    assert_eq!(other_worker.status.code(), Some(2));
    let other_payload = ClaimFixture::parse(&other_worker);
    assert_eq!(other_payload["success"], false);
    assert!(
        other_payload["error"]
            .as_str()
            .unwrap_or_default()
            .contains("Refusing claim: Cannot claim issue with status 'in_progress', must be 'open'"),
        "unexpected error payload: {other_payload}"
    );
    assert_eq!(
        fs::read_to_string(fixture.root.join(".manna/issues.jsonl")).unwrap(),
        ledger_after_first
    );
}

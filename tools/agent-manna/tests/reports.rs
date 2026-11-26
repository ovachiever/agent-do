//! Executed CLI contract tests, with disposable Git boards and identities.
//! No runtime sessions, installed app, live board or model calls.
use std::fs;
use std::path::PathBuf;
use std::process::{Command, Output};

use chrono::Utc;
use manna_core::issue::SessionIdentity;
use manna_core::managed::{Grant, GrantFile, GrantScope, ManagedStore};
use serde_json::{json, Value};

const TOKEN: &str = "reports-fixture-012345678901234567890123456789";

struct Fixture {
    temp: tempfile::TempDir,
    root: PathBuf,
    id: String,
}

impl Fixture {
    fn command(&self, program: &str, actor: &str, args: &[&str]) -> Command {
        let mut command = Command::new(program);
        command
            .env_clear()
            .current_dir(&self.root)
            .args(args)
            .env("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
            .env("HOME", self.temp.path().join("home"))
            .env("AGENT_DO_HOME", self.temp.path().join("home/.agent-do"))
            .env("MANNA_SESSION_ID", actor)
            .env("MANNA_SESSION_TOKEN", format!("{TOKEN}-{actor}"))
            .env("MANNA_STATE_AGENT_DO", "none")
            .env("MANNA_STATE_LIVE_DRIFT", "0");
        command
    }
    fn output(&self, actor: &str, args: &[&str]) -> Output {
        self.command(env!("CARGO_BIN_EXE_manna-core"), actor, args)
            .output()
            .unwrap()
    }
    fn run(&self, actor: &str, args: &[&str]) -> Value {
        let output = self.output(actor, args);
        assert!(
            output.status.success(),
            "{}\n{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        serde_json::from_slice(&output.stdout)
            .or_else(|_| serde_yaml::from_slice(&output.stdout))
            .unwrap()
    }
    fn new(managed: bool) -> Self {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("project");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(temp.path().join("home")).unwrap();
        let mut f = Self {
            temp,
            root,
            id: String::new(),
        };
        assert!(f
            .command("git", "builder", &["init", "-q", "-b", "main"])
            .status()
            .unwrap()
            .success());
        f.run("builder", &["init"]);
        let track = f.run("builder", &["create", "Program", "--type", "track"])["issue"]["id"]
            .as_str()
            .unwrap()
            .to_string();
        f.id = f.run("builder", &["create", "Report work", "--track", &track])["issue"]["id"]
            .as_str()
            .unwrap()
            .into();
        fs::write(f.root.join("source.txt"), "fixture source\n").unwrap();
        assert!(f
            .command("git", "builder", &["add", "."])
            .status()
            .unwrap()
            .success());
        assert!(f
            .command(
                "git",
                "builder",
                &[
                    "-c",
                    "user.name=fixture",
                    "-c",
                    "user.email=fixture@example.test",
                    "commit",
                    "-qm",
                    "fixture"
                ]
            )
            .status()
            .unwrap()
            .success());
        if managed {
            let reviewer =
                SessionIdentity::from_token("reviewer", &format!("{TOKEN}-reviewer")).unwrap();
            // Fixture authority is test data, not impersonation of an operator.
            ManagedStore::new(&f.root)
                .save_grants(&GrantFile {
                    grants: vec![Grant {
                        id: "fixture-reviewer".into(),
                        coordinator_id: reviewer.id().into(),
                        coordinator_proof: reviewer.proof().into(),
                        scope: GrantScope {
                            items: vec![f.id.clone()],
                            ..Default::default()
                        },
                        reason: "isolated fixture".into(),
                        granted_at: Utc::now(),
                        granted_by: "fixture".into(),
                        revoked: None,
                        authority: None,
                    }],
                    ..Default::default()
                })
                .unwrap();
            f.run(
                "reviewer",
                &[
                    "managed", "require", &f.id, "--check", "source", "--check", "field", "--json",
                ],
            );
        }
        f.run("builder", &["claim", &f.id]);
        f
    }
    fn submit(&self, text: &str) -> String {
        fs::write(self.root.join("report.md"), text).unwrap();
        let result = self.run(
            "builder",
            &[
                "submit",
                &self.id,
                "--report",
                "report.md",
                "--revision",
                "HEAD",
                "--evidence",
                "fixture:test-receipt",
                "--json",
            ],
        );
        result["managed"]["submission"]["id"]
            .as_str()
            .or_else(|| result["report"]["id"].as_str())
            .unwrap()
            .into()
    }
    fn show(&self) -> Value {
        self.run("reader", &["show", &self.id, "--report", "--json"])
    }
    fn state(&self) -> Value {
        let state = self.run("reader", &["state", "--json", "--cached-drift"]);
        state["all"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row["id"] == self.id)
            .unwrap()
            .clone()
    }
    fn accept(&self, key: &str, check: &str) {
        self.run(
            "reviewer",
            &[
                "accept",
                &self.id,
                "--submission",
                key,
                "--attempt",
                "1",
                "--check",
                check,
                "--target",
                "main",
                "--evidence",
                "fixture:reviewed",
                "--repin",
                "--json",
            ],
        );
    }
}

#[test]
fn reports_managed_before_done_correction_resubmission_acceptance_and_history() {
    let f = Fixture::new(true);
    let first = f.submit("First complete report.\nEvidence and limitations.\n");
    let before = f.show();
    assert!(!fs::read_to_string(f.root.join(".manna/lifecycle.jsonl"))
        .unwrap()
        .contains("First complete report"));
    let first_revision = before["report_detail"]["selected"]["revision"].clone();
    assert_eq!(before["issue"]["status"], "in_progress");
    assert_eq!(
        before["report_detail"]["selected"]["text"],
        "First complete report.\nEvidence and limitations.\n"
    );
    assert_eq!(before["reports"], f.state()["reports"]);
    assert_eq!(
        before["reports"]["latest"]["decision_status"],
        "awaiting_review"
    );
    assert_eq!(
        before["report_detail"]["selected"]["evidence"],
        json!(["fixture:test-receipt"])
    );
    assert!(before["reports"]["work"]["uri"]
        .as_str()
        .unwrap()
        .starts_with("manna://mb-"));
    f.accept(&first, "source");
    assert_eq!(
        f.show()["reports"]["latest"]["decision_status"],
        "partially_accepted"
    );
    for reason in ["First correction", "Second correction"] {
        f.run(
            "reviewer",
            &["managed", "correct", &f.id, "--reason", reason, "--json"],
        );
    }
    let corrected = f.show();
    assert_eq!(corrected["reports"]["latest"]["id"], first);
    assert_eq!(corrected["reports"]["count"], 1);
    assert_eq!(
        corrected["reports"]["latest"]["decision_status"],
        "correction_requested"
    );
    let events = corrected["report_detail"]["events"].as_array().unwrap();
    assert_eq!(
        events.iter().filter(|e| e["action"] == "correct").count(),
        2
    );
    assert!(events
        .iter()
        .filter(|e| e["action"] == "correct")
        .all(|e| e["submission"] == first && e["revision"].is_string()));
    fs::write(f.root.join("source.txt"), "corrected fixture source\n").unwrap();
    assert!(f
        .command("git", "builder", &["add", "source.txt"])
        .status()
        .unwrap()
        .success());
    assert!(f
        .command(
            "git",
            "builder",
            &[
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "-qm",
                "correction"
            ]
        )
        .status()
        .unwrap()
        .success());
    let second = f.submit("Corrected complete report.\n");
    assert_ne!(
        f.show()["report_detail"]["selected"]["revision"],
        first_revision
    );
    assert_ne!(first, second);
    assert_eq!(
        f.show()["reports"]["latest"]["decision_status"],
        "awaiting_review"
    );
    assert!(!f.output("builder", &["done", &f.id]).status.success());
    let old = f.run(
        "reader",
        &["show", &f.id, "--report", "--submission", &first, "--json"],
    );
    assert_eq!(old["report_detail"]["selected"]["revision"], first_revision);
    assert_eq!(
        old["report_detail"]["selected"]["decision_status"],
        "superseded"
    );
    assert_eq!(
        old["report_detail"]["selected"]["correction"]["reason"],
        "Second correction"
    );
    assert_eq!(
        old["report_detail"]["selected"]["acceptances"][0]["counts_now"],
        false
    );
    f.accept(&second, "source");
    f.accept(&second, "field");
    let accepted = f.show();
    assert_eq!(accepted["reports"]["latest"]["decision_status"], "accepted");
    assert_eq!(accepted["report_detail"]["selected"]["attempt"], 1);
    let assessment = f.run("reviewer", &["assess", &f.id, "--json"]);
    f.run(
        "reviewer",
        &[
            "done",
            &f.id,
            "--assessment",
            assessment["assessment"].as_str().unwrap(),
        ],
    );
    let done = f.show();
    assert_eq!(done["report_detail"]["work_status"], "done");
    assert_eq!(done["report_detail"]["selected"]["id"], second);
    assert_eq!(done["reports"]["latest"]["decision_status"], "accepted");
    assert_eq!(
        done["report_detail"]["history"].as_array().unwrap().len(),
        2
    );
}

#[test]
fn reports_ordinary_capture_preserves_authority_completion_and_claim_attempts() {
    let f = Fixture::new(false);
    let first = f.submit("Ordinary result");
    assert!(!f.root.join(".manna/managed.json").exists());
    assert!(!f.root.join(".manna/coordinators.json").exists());
    assert_eq!(
        f.show()["reports"]["latest"]["decision_status"],
        "not_required"
    );
    assert_eq!(
        f.run("builder", &["assess", &f.id, "--json"])["managed"],
        false
    );
    assert!(!f
        .output(
            "stranger",
            &["submit", &f.id, "--report", "report.md", "--json"]
        )
        .status
        .success());
    assert!(!f
        .output(
            "builder",
            &[
                "managed",
                "correct",
                &f.id,
                "--reason",
                "invent authority",
                "--json"
            ]
        )
        .status
        .success());
    f.run("builder", &["abandon", &f.id]);
    assert_eq!(f.show()["reports"]["latest"]["current"], false);
    f.run("builder", &["claim", &f.id]);
    let second = f.submit("Second claim's result");
    assert_eq!(f.show()["reports"]["latest"]["attempt"], 2);
    assert_eq!(f.show()["reports"]["count"], 2);
    let old = f.run(
        "reader",
        &["show", &f.id, "--report", "--submission", &first, "--json"],
    );
    assert_eq!(old["report_detail"]["selected"]["text"], "Ordinary result");
    let done = f.run("builder", &["done", &f.id]);
    assert_eq!(done["authority"], "owner");
    assert_eq!(f.show()["report_detail"]["selected"]["id"], second);
    assert!(!f
        .output("builder", &["submit", &f.id, "--report", "report.md"])
        .status
        .success());
}

#[test]
fn reports_managed_release_keeps_the_old_attempt_readable() {
    let f = Fixture::new(true);
    let old = f.submit("First attempt result");
    f.run("builder", &["abandon", &f.id]);
    assert_eq!(f.show()["reports"]["latest"]["current"], false);
    f.run("builder", &["claim", &f.id]);
    let new = f.submit("Replacement attempt result");
    let current = f.show();
    assert_eq!(current["reports"]["latest"]["id"], new);
    assert_eq!(current["reports"]["latest"]["attempt"], 2);
    let historical = f.run(
        "reader",
        &["show", &f.id, "--report", "--submission", &old, "--json"],
    );
    assert_eq!(historical["report_detail"]["selected"]["attempt"], 1);
    assert_eq!(
        historical["report_detail"]["selected"]["text"],
        "First attempt result"
    );
    assert_eq!(
        historical["report_detail"]["selected"]["decision_status"],
        "superseded"
    );
}

#[test]
fn reports_large_text_stays_out_of_show_and_state_summaries() {
    for managed in [false, true] {
        let f = Fixture::new(managed);
        let text = "FULL REPORT ONLY ON DEMAND 🧭\n".repeat(40_000);
        let key = f.submit(&text);
        let summary = f.run("reader", &["show", &f.id, "--json"]);
        assert!(summary.to_string().len() < 6000);
        assert!(!summary.to_string().contains("FULL REPORT ONLY"));
        let state = f.state();
        assert!(state.to_string().len() < 10000);
        assert_eq!(state["reports"]["latest"]["id"], key);
        assert_eq!(state["reports"]["latest"]["report_bytes"], text.len());
        assert_eq!(f.show()["report_detail"]["selected"]["text"], text);
        assert!(!f
            .output(
                "reader",
                &[
                    "show",
                    &f.id,
                    "--report",
                    "--submission",
                    "missing",
                    "--json"
                ]
            )
            .status
            .success());
    }
}

#[test]
fn reports_legacy_missing_keys_and_evidence_are_readable_without_invented_acceptance() {
    let f = Fixture::new(true);
    let key = f.submit("Historical report");
    f.accept(&key, "source");
    let path = f.root.join(".manna/managed.json");
    let mut file: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    file["items"][&f.id]["submission"]
        .as_object_mut()
        .unwrap()
        .remove("id");
    file["items"][&f.id]["submission"]
        .as_object_mut()
        .unwrap()
        .remove("revision");
    file["items"][&f.id]["acceptances"][0]
        .as_object_mut()
        .unwrap()
        .remove("submission");
    fs::write(&path, serde_json::to_vec(&file).unwrap()).unwrap();
    let rows_path = f.root.join(".manna/issues.jsonl");
    let rows = fs::read_to_string(&rows_path)
        .unwrap()
        .lines()
        .map(|line| {
            let mut row: Value = serde_json::from_str(line).unwrap();
            if row["id"] == f.id {
                row["status"] = json!("done");
            }
            row.to_string() + "\n"
        })
        .collect::<String>();
    fs::write(rows_path, rows).unwrap();
    let old = f.show();
    assert_eq!(old["issue"]["status"], "done");
    let selected = &old["report_detail"]["selected"];
    assert!(selected["id"].as_str().unwrap().starts_with("legacy:1:"));
    assert_eq!(selected["text"], "Historical report");
    assert_eq!(selected["revision"], Value::Null);
    assert_eq!(selected["evidence"], json!([]));
    assert_eq!(selected["decision_status"], "awaiting_review");
    assert_eq!(
        old["report_detail"]["unbound_acceptances"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let raw = f.run("reader", &["managed", "history", &f.id, "--json"]);
    assert_eq!(raw["managed"]["submission"]["report"], "Historical report");
}

#[test]
fn reports_unavailable_and_empty_history_are_distinct() {
    let f = Fixture::new(false);
    let empty = f.show();
    assert_eq!(empty["reports"]["availability"], "available");
    assert_eq!(empty["reports"]["count"], 0);
    assert_eq!(empty["report_detail"]["selected"], Value::Null);
    fs::write(f.root.join(".manna/lifecycle.jsonl"), "{broken\n").unwrap();
    assert_eq!(f.state()["reports"]["availability"], "unavailable");
    let summary = f.run("reader", &["show", &f.id, "--json"]);
    assert_eq!(summary["reports"]["count"], Value::Null);
    assert!(!f
        .output("reader", &["show", &f.id, "--report", "--json"])
        .status
        .success());
    assert!(!f
        .output("reader", &["managed", "history", &f.id, "--json"])
        .status
        .success());
}

#[test]
fn reports_corrupt_journal_does_not_hide_managed_rules_from_old_clients() {
    let f = Fixture::new(true);
    f.submit("Managed report remains authoritative");
    fs::write(f.root.join(".manna/lifecycle.jsonl"), "{broken\n").unwrap();
    let row = f.state();
    assert_eq!(row["reports"]["availability"], "unavailable");
    assert_eq!(row["managed"]["required"], json!(["source", "field"]));
    assert_eq!(row["managed"]["submission"]["status"], "submitted");
}

#[test]
fn reports_ordinary_transaction_recovers_once_and_remains_unmanaged() {
    let f = Fixture::new(false);
    f.submit("Recoverable ordinary report");
    let store = ManagedStore::new(&f.root);
    let event = store
        .events_for(&f.id)
        .unwrap()
        .into_iter()
        .find(|event| event.action == "report")
        .unwrap();
    let actor = SessionIdentity::from_token("builder", &format!("{TOKEN}-builder")).unwrap();
    // The journal write succeeded but intent retirement did not, a real
    // supported recovery phase. Replaying must not append a second report.
    store
        .begin_transaction(&manna_core::managed::Intent {
            txn: event.txn.clone(),
            issue_id: f.id.clone(),
            action: event.action.clone(),
            started_at: event.at,
            actor: actor.id().into(),
            actor_proof: actor.proof().into(),
            record_after: None,
            grants_after: None,
            teams_after: None,
            event,
        })
        .unwrap();
    assert_eq!(f.show()["reports"]["availability"], "incomplete");
    assert_eq!(
        f.show()["reports"]["latest"]["decision_status"],
        "unavailable"
    );
    assert!(!f
        .output(
            "builder",
            &["submit", &f.id, "--report", "report.md", "--json"]
        )
        .status
        .success());
    f.run("builder", &["managed", "recover", &f.id, "--json"]);
    assert_eq!(f.show()["reports"]["availability"], "available");
    assert_eq!(f.show()["reports"]["count"], 1);
    assert!(!store.managed_path().exists());
    f.run("builder", &["done", &f.id]);
}

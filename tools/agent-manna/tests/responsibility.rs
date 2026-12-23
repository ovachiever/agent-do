//! Executed policy/CLI tests. Every board, Git tree, identity and Coord store
//! is disposable and outside live repository ancestors. No operator spoofing,
//! installed applications, harness launches or model calls.
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::BufRead;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};

use chrono::Utc;
use manna_core::issue::SessionIdentity;
use manna_core::managed::{Grant, GrantFile, GrantScope, ManagedStore};
use manna_core::responsibility::{self as lead, Capability, GrantAuthority};
use serde_json::{json, Value};

const TOKEN: &str = "fixture-only-012345678901234567890123456789";

fn identity(name: &str) -> SessionIdentity {
    SessionIdentity::from_token(name, &format!("{TOKEN}-{name}")).unwrap()
}

fn parse(out: Output) -> Value {
    assert!(
        out.status.success(),
        "stdout={}\nstderr={}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout)
        .or_else(|_| serde_yaml::from_slice(&out.stdout))
        .unwrap()
}

struct Fixture {
    temp: tempfile::TempDir,
    root: PathBuf,
    repo: PathBuf,
    board: String,
    authority: String,
    track: String,
    item: String,
    other: String,
    anchors: RefCell<BTreeMap<String, Child>>,
}

impl Drop for Fixture {
    fn drop(&mut self) {
        for anchor in self.anchors.get_mut().values_mut() {
            // EOF ends the fixture's cat process; reap it even after an assertion fails.
            drop(anchor.stdin.take());
            let _ = anchor.wait();
        }
    }
}

impl Fixture {
    fn command(&self, program: &Path, actor: &str) -> Command {
        let mut command = Command::new(program);
        // An unnamed caller outside an agent runtime is keyed to its process
        // anchor. Each fixture actor needs its own live anchor, so detached
        // execution cannot merge all of their different pins into one row.
        let mut anchors = self.anchors.borrow_mut();
        let anchor = anchors.entry(actor.to_string()).or_insert_with(|| {
            Command::new("cat")
                .stdin(Stdio::piped())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .unwrap()
        });
        let start = Command::new("ps")
            .args(["-p", &anchor.id().to_string(), "-o", "lstart="])
            .output()
            .unwrap();
        command
            .env_clear()
            .current_dir(&self.root)
            .env(
                "PATH",
                format!(
                    "{}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                    self.repo.display()
                ),
            )
            .env("HOME", self.temp.path().join("home"))
            .env("AGENT_DO_HOME", self.temp.path().join("home/.agent-do"))
            .env("MANNA_SESSION_ID", actor)
            .env("MANNA_SESSION_TOKEN", format!("{TOKEN}-{actor}"))
            .env("AGENT_DO_COORD_PID", anchor.id().to_string())
            .env(
                "AGENT_DO_COORD_PID_START",
                String::from_utf8(start.stdout).unwrap().trim(),
            )
            .env("MANNA_STATE_AGENT_DO", "none")
            .env("MANNA_STATE_LIVE_DRIFT", "0");
        command
    }
    fn cmd(&self, actor: &str, args: &[&str]) -> Command {
        let mut command = self.command(Path::new(env!("CARGO_BIN_EXE_manna-core")), actor);
        command.args(args);
        command
    }
    fn run(&self, actor: &str, args: &[&str]) -> Value {
        parse(self.cmd(actor, args).output().unwrap())
    }
    fn coord(&self, actor: &str, args: &[&str]) -> Value {
        parse(
            self.command(&self.repo.join("tools/agent-coord"), actor)
                .args(args)
                .output()
                .unwrap(),
        )
    }
    fn new() -> Self {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("project");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(temp.path().join("home")).unwrap();
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .to_path_buf();
        let mut f = Self {
            temp,
            root,
            repo,
            board: String::new(),
            authority: String::new(),
            track: String::new(),
            item: String::new(),
            other: String::new(),
            anchors: RefCell::new(BTreeMap::new()),
        };
        assert!(f
            .command(Path::new("git"), "builder")
            .args(["init", "-q", "-b", "main"])
            .status()
            .unwrap()
            .success());
        // Canonical production init/create/claim and sealing paths, in a throwaway board.
        let init = f.cmd("builder", &["init"]).output().unwrap();
        assert!(
            init.status.success(),
            "{}",
            String::from_utf8_lossy(&init.stderr)
        );
        f.track = f.run("builder", &["create", "Program", "--type", "track"])["issue"]["id"]
            .as_str()
            .unwrap()
            .into();
        f.item = f.run("builder", &["create", "Build feature", "--track", &f.track])["issue"]["id"]
            .as_str()
            .unwrap()
            .into();
        f.other = f.run("builder", &["create", "Other feature", "--track", &f.track])["issue"]
            ["id"]
            .as_str()
            .unwrap()
            .into();
        let project = f.coord(
            "builder",
            &[
                "project",
                "migrate",
                "--operation",
                "fixture-cutover",
                "--json",
            ],
        );
        f.board = project["project"]["board_id"].as_str().unwrap().into();
        f.authority = project["project"]["authority_id"].as_str().unwrap().into();
        // Fixture root grants are data, not fake operator CLI authentication.
        let grants = ["allocator", "lead-a", "lead-b", "reviewer", "builder"]
            .into_iter()
            .map(|name| {
                let session = identity(name);
                let caps = if name == "allocator" {
                    vec![Capability::Appoint, Capability::Transfer]
                } else if name == "reviewer" || name == "builder" {
                    vec![Capability::Configure]
                } else {
                    vec![
                        Capability::Configure,
                        Capability::Review,
                        Capability::Accept,
                        Capability::Release,
                    ]
                };
                Grant {
                    id: format!("grant-{name}"),
                    coordinator_id: name.into(),
                    coordinator_proof: session.proof().into(),
                    scope: GrantScope {
                        project: true,
                        ..Default::default()
                    },
                    reason: "isolated fixture authority".into(),
                    granted_at: Utc::now(),
                    granted_by: "fixture-operator".into(),
                    revoked: None,
                    authority: Some(GrantAuthority {
                        delegable: caps.clone(),
                        capabilities: caps,
                        parent: None,
                        appointment: None,
                    }),
                }
            })
            .collect();
        ManagedStore::new(&f.root)
            .save_grants(&GrantFile {
                version: 2,
                grants,
                ..Default::default()
            })
            .unwrap();
        let mut coord_actors = BTreeSet::new();
        for actor in ["allocator", "lead-a", "lead-b", "reviewer", "builder"] {
            let touched = f.coord(actor, &["touch", "--json"]);
            let id = touched["agent_id"].as_str().unwrap();
            assert!(
                coord_actors.insert(id.to_string()),
                "fixture actor {actor} reused Coord row {id}"
            );
        }
        fs::write(f.root.join("source.txt"), "fixture\n").unwrap();
        assert!(f
            .command(Path::new("git"), "builder")
            .args(["add", "."])
            .status()
            .unwrap()
            .success());
        assert!(f
            .command(Path::new("git"), "builder")
            .args([
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "-qm",
                "fixture base"
            ])
            .status()
            .unwrap()
            .success());
        f
    }
    fn request(
        &self,
        op: &str,
        action: &str,
        scope: &str,
        generation: u64,
        target: Option<&str>,
        mode: &str,
    ) -> Value {
        json!({"contract": lead::CONTRACT, "board_id": self.board, "authority_id": self.authority,
            "operation_id": op, "action": action, "selections": [{"scope": scope, "expected_generation": generation}],
            "mode": mode, "principal": target.map(|name| json!({"session": name, "proof": identity(name).proof()})),
            "briefs": [".handoff/brief.md"], "area": "Example area", "reason": "fixture appointment"})
    }
    fn write_request(&self, value: &Value) -> PathBuf {
        let path = self
            .temp
            .path()
            .join(format!("{}.json", value["operation_id"].as_str().unwrap()));
        fs::write(&path, value.to_string()).unwrap();
        path
    }
    fn apply(&self, value: &Value) -> Value {
        let path = self.write_request(value);
        self.run(
            "allocator",
            &[
                "lead",
                "apply",
                "--request",
                path.to_str().unwrap(),
                "--json",
            ],
        )
    }
    fn show(&self, id: &str) -> Value {
        self.run("builder", &["lead", "show", id, "--json"])["responsibility"].clone()
    }
    fn linked_worktree(&self) -> PathBuf {
        let path = self.temp.path().join("worker");
        let out = self
            .command(Path::new("git"), "builder")
            .args(["worktree", "add", "-q", "-b", "worker"])
            .arg(&path)
            .output()
            .unwrap();
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        assert!(path.join(".git").is_file());
        path
    }
    fn assert_completion_drop(&self, item: &str, action: &str) {
        let drops = self.coord("lead-a", &["drops", "--json"]);
        let matching: Vec<_> = drops["drops"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|drop| drop["for_work"]["item"] == item && drop["for_work"]["action"] == action)
            .collect();
        assert_eq!(matching.len(), 1, "{drops}");
        let drop = matching[0];
        assert_eq!(drop["for_work"]["role"], "lead");
        assert_eq!(drop["for_work"]["principal"]["session"], "lead-a");
        assert!(drop["for_agent_id"].is_string(), "{drop}");
        assert_eq!(drop["delivery"]["recipient"]["state"], "resolved");
    }
    fn deny(&self, actor: &str, args: &[&str], message: &str) {
        let out = self.cmd(actor, args).output().unwrap();
        assert!(
            !out.status.success(),
            "unexpected success: {}",
            String::from_utf8_lossy(&out.stdout)
        );
        assert!(
            String::from_utf8_lossy(&out.stdout).contains(message),
            "{}",
            String::from_utf8_lossy(&out.stdout)
        );
    }
}

#[test]
fn precedence_independence_multiple_scopes_conflict_and_coordinator() {
    let f = Fixture::new();
    assert_eq!(f.show(&f.item)["status"], "independent");
    f.apply(&f.request("project", "appoint", "project", 0, Some("lead-a"), "lead"));
    assert_eq!(
        f.show(&f.item)["appointment"]["principal"]["session"],
        "lead-a"
    );
    f.apply(&f.request(
        "track",
        "appoint",
        &format!("track:{}", f.track),
        0,
        Some("lead-b"),
        "lead",
    ));
    assert_eq!(
        f.show(&f.item)["appointment"]["principal"]["session"],
        "lead-b"
    );
    let mut both = f.request(
        "items",
        "appoint",
        &format!("item:{}", f.item),
        0,
        Some("lead-a"),
        "lead",
    );
    both["selections"]
        .as_array_mut()
        .unwrap()
        .push(json!({"scope": format!("item:{}", f.other), "expected_generation": 0}));
    f.apply(&both);
    assert_eq!(
        f.show(&f.other)["appointment"]["principal"]["session"],
        "lead-a"
    );
    let conflict = f.write_request(&f.request(
        "conflict",
        "appoint",
        &format!("item:{}", f.item),
        1,
        Some("lead-b"),
        "lead",
    ));
    f.deny(
        "allocator",
        &[
            "lead",
            "apply",
            "--request",
            conflict.to_str().unwrap(),
            "--json",
        ],
        "scope_conflict",
    );
    f.apply(&f.request(
        "independent",
        "transfer",
        &format!("item:{}", f.item),
        1,
        None,
        "independent",
    ));
    assert_eq!(f.show(&f.item)["status"], "independent");
    f.apply(&f.request(
        "coord",
        "appoint",
        "coordinator",
        0,
        Some("allocator"),
        "lead",
    ));
    assert_eq!(
        f.show(&f.other)["appointment"]["principal"]["session"],
        "lead-a"
    );
    assert_eq!(
        f.run(
            "allocator",
            &[
                "lead",
                "check",
                &f.other,
                "--capability",
                "accept",
                "--json"
            ]
        )["authorized"],
        false
    );
    let state = f.run("builder", &["state", "--json"]);
    assert!(state["responsibility"]["appointments"].is_object());
    assert!(state["all"]
        .as_array()
        .unwrap()
        .iter()
        .all(|v| v["responsibility"].is_object()));
}

#[test]
fn appointment_and_transfer_do_not_change_workers_and_preserve_approved_work() {
    let f = Fixture::new();
    f.run("builder", &["claim", &f.item]);
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    f.run(
        "lead-a",
        &[
            "managed", "require", &f.item, "--check", "source", "--check", "field", "--json",
        ],
    );
    let report = f.temp.path().join("report.md");
    fs::write(&report, "Verified fixture result").unwrap();
    let submit = f.run(
        "builder",
        &[
            "submit",
            &f.item,
            "--report",
            report.to_str().unwrap(),
            "--revision",
            "HEAD",
            "--json",
        ],
    );
    let sub = submit["managed"]["submission"]["id"].as_str().unwrap();
    f.run(
        "lead-a",
        &[
            "accept",
            &f.item,
            "--check",
            "source",
            "--target",
            "HEAD",
            "--evidence",
            "executed fixture",
            "--submission",
            sub,
            "--attempt",
            "1",
            "--json",
        ],
    );
    let board_before = fs::read(f.root.join(".manna/issues.jsonl")).unwrap();
    let managed_before = fs::read(f.root.join(".manna/managed.json")).unwrap();
    f.coord("lead-a", &["stop", "--note", "outgoing absent", "--json"]);
    f.apply(&f.request(
        "successor",
        "transfer",
        "project",
        1,
        Some("lead-b"),
        "lead",
    ));
    assert_eq!(
        board_before,
        fs::read(f.root.join(".manna/issues.jsonl")).unwrap()
    );
    assert_eq!(
        managed_before,
        fs::read(f.root.join(".manna/managed.json")).unwrap()
    );
    f.deny(
        "lead-a",
        &["managed", "correct", &f.item, "--reason", "stale", "--json"],
        "needs coordinator authority",
    );
    let record = ManagedStore::new(&f.root)
        .record_for(&f.item)
        .unwrap()
        .unwrap();
    assert_eq!(record.accepted_checks().len(), 1);
    assert_eq!(
        record.acceptances[0].reviewer.as_ref().unwrap().generations["project"],
        1
    );
    f.run(
        "lead-b",
        &[
            "accept",
            &f.item,
            "--check",
            "field",
            "--target",
            "HEAD",
            "--evidence",
            "field fixture",
            "--submission",
            sub,
            "--attempt",
            "1",
            "--json",
        ],
    );
}

#[test]
fn concurrent_transfer_has_one_winner_and_fences_an_inflight_decision() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    f.run(
        "lead-a",
        &["managed", "require", &f.item, "--check", "source", "--json"],
    );
    f.run("builder", &["claim", &f.item]);
    let report = f.temp.path().join("report.md");
    fs::write(&report, "submission").unwrap();
    f.run(
        "builder",
        &[
            "submit",
            &f.item,
            "--report",
            report.to_str().unwrap(),
            "--json",
        ],
    );
    let mut deciding = f
        .cmd(
            "lead-a",
            &[
                "managed",
                "correct",
                &f.item,
                "--reason",
                "old decision",
                "--json",
            ],
        )
        .env("MANNA_MANAGED_PAUSE_BEFORE_LOCK", "1.5")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut marker = String::new();
    std::io::BufReader::new(deciding.stderr.take().unwrap())
        .read_line(&mut marker)
        .unwrap();
    assert!(marker.contains("paused before board lock"), "{marker}");
    let path1 = f.write_request(&f.request(
        "transfer1",
        "transfer",
        "project",
        1,
        Some("lead-b"),
        "lead",
    ));
    let path2 = f.write_request(&f.request(
        "transfer2",
        "transfer",
        "project",
        1,
        Some("lead-b"),
        "lead",
    ));
    let a = f
        .cmd(
            "allocator",
            &[
                "lead",
                "apply",
                "--request",
                path1.to_str().unwrap(),
                "--json",
            ],
        )
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let b = f
        .cmd(
            "allocator",
            &[
                "lead",
                "apply",
                "--request",
                path2.to_str().unwrap(),
                "--json",
            ],
        )
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let results = [a.wait_with_output().unwrap(), b.wait_with_output().unwrap()];
    assert_eq!(results.iter().filter(|r| r.status.success()).count(), 1);
    assert!(!deciding.wait_with_output().unwrap().status.success());
    assert_eq!(
        ManagedStore::new(&f.root)
            .record_for(&f.item)
            .unwrap()
            .unwrap()
            .submission
            .unwrap()
            .status,
        "submitted"
    );
}

#[test]
fn delegation_is_bounded_by_proof_scope_capability_and_generation() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    let mut request = json!({"contract": lead::CONTRACT, "board_id": f.board, "authority_id": f.authority,
        "operation_id": "delegate", "parent": "grant-lead-a", "principal": {"session": "reviewer", "proof": identity("reviewer").proof()},
        "scope": {"items": [f.item]}, "capabilities": ["review"], "delegable": [],
        "appointment": {"scope": "project", "generation": 1}, "reason": "review only"});
    let path = f.write_request(&request);
    f.deny(
        "builder",
        &[
            "lead",
            "delegate",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ],
        "missing_authority",
    );
    f.run(
        "lead-a",
        &[
            "lead",
            "delegate",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ],
    );
    assert_eq!(
        f.run(
            "reviewer",
            &["lead", "check", &f.item, "--capability", "review", "--json"]
        )["authorized"],
        true
    );
    assert_eq!(
        f.run(
            "reviewer",
            &["lead", "check", &f.item, "--capability", "accept", "--json"]
        )["authorized"],
        false
    );
    assert_eq!(
        f.run(
            "reviewer",
            &[
                "lead",
                "check",
                &f.other,
                "--capability",
                "review",
                "--json"
            ]
        )["authorized"],
        false
    );
    request["operation_id"] = json!("too-much");
    request["capabilities"] = json!(["publish"]);
    let bad = f.write_request(&request);
    f.deny(
        "lead-a",
        &[
            "lead",
            "delegate",
            "--request",
            bad.to_str().unwrap(),
            "--json",
        ],
        "missing_authority",
    );
    f.apply(&f.request("transfer", "transfer", "project", 1, Some("lead-b"), "lead"));
    assert_eq!(
        f.run(
            "reviewer",
            &["lead", "check", &f.item, "--capability", "review", "--json"]
        )["authorized"],
        false
    );
    f.deny(
        "allocator",
        &[
            "coordinator",
            "grant",
            "--session",
            "allocator",
            "--proof",
            identity("allocator").proof(),
            "--project",
            "--reason",
            "self",
            "--json",
        ],
        "only the operator",
    );
}

#[test]
fn partial_board_transaction_recovers_once_and_catchup_is_replayable() {
    let f = Fixture::new();
    let request = f.request("fault", "appoint", "project", 0, Some("lead-a"), "lead");
    let path = f.write_request(&request);
    let out = f
        .cmd(
            "allocator",
            &[
                "lead",
                "apply",
                "--request",
                path.to_str().unwrap(),
                "--json",
            ],
        )
        .env("MANNA_MANAGED_FAULT", "after_board_intent")
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(70));
    assert_eq!(
        f.run("builder", &["lead", "directory", "--json"])["source"],
        "unavailable"
    );
    f.deny(
        "builder",
        &["managed", "recover", "board", "--json"],
        "needs the operator",
    );
    f.run("allocator", &["managed", "recover", "board", "--json"]);
    let events = f.coord("allocator", &["work", "sync", "--json"])["events"].clone();
    assert!(!events.as_array().unwrap().is_empty());
    assert_eq!(
        f.coord("allocator", &["work", "sync", "--json"])["events"],
        events
    );
    f.apply(&request); // Same request is its recorded result, not a second appointment.
    assert_eq!(f.show(&f.item)["appointment"]["generation"], 1);
    assert_eq!(
        ManagedStore::new(&f.root)
            .events_for("board")
            .unwrap()
            .iter()
            .filter(|e| e.action == "lead_apply")
            .count(),
        1
    );
    let mut wrong = request.clone();
    wrong["reason"] = json!("changed request");
    let bad = f.write_request(&wrong);
    f.deny(
        "allocator",
        &[
            "lead",
            "apply",
            "--request",
            bad.to_str().unwrap(),
            "--json",
        ],
        "operation_conflict",
    );
}

#[test]
fn routed_exchange_keeps_dispatched_recipient_and_successor_gets_pending_work() {
    let f = Fixture::new();
    let pending = f.coord(
        "builder",
        &[
            "work",
            "ask",
            &f.item,
            "--note",
            ".handoff/early-question.md",
            "--operation",
            "early-question",
            "--json",
        ],
    );
    assert_eq!(
        pending["drop"]["delivery"]["recipient"]["state"],
        "missing_lead"
    );
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    let old = f.coord(
        "builder",
        &[
            "work",
            "ask",
            &f.item,
            "--note",
            ".handoff/question.md",
            "--operation",
            "question",
            "--json",
        ],
    )["drop"]
        .clone();
    let id = old["id"].as_str().unwrap();
    let wake = f.coord("reviewer", &["drop", "wake", id, "--json"]);
    // The existing wake contract pins its recipient before transport.
    assert!(wake.to_string().contains("requested"));
    let request_id = wake["request"]["id"].as_str().unwrap();
    let entered = f.coord(
        "reviewer",
        &[
            "drop",
            "wake",
            id,
            "--request",
            request_id,
            "--dispatching",
            "isolated fixture transport boundary",
            "--json",
        ],
    );
    assert_eq!(entered["demand"]["notification"]["state"], "dispatching");
    let drops_before = f.coord("builder", &["drops", "--json"])["drops"]
        .as_array()
        .unwrap()
        .iter()
        .find(|v| v["id"] == id)
        .unwrap()
        .clone();
    f.apply(&f.request(
        "successor",
        "transfer",
        "project",
        1,
        Some("lead-b"),
        "lead",
    ));
    let drops = f.coord("builder", &["drops", "--json"]);
    let after = drops["drops"]
        .as_array()
        .unwrap()
        .iter()
        .find(|v| v["id"] == id)
        .unwrap();
    assert_eq!(old["for_agent_id"], after["for_agent_id"]);
    assert_eq!(drops_before["wake"], after["wake"]);
    assert_eq!(after["delivery"]["notification"]["state"], "dispatching");
    let new = f.coord(
        "builder",
        &[
            "work",
            "ask",
            &f.item,
            "--note",
            ".handoff/next.md",
            "--operation",
            "next-question",
            "--json",
        ],
    )["drop"]
        .clone();
    assert_ne!(new["for_agent_id"], old["for_agent_id"]);
    let directory = f.coord("builder", &["lead", "directory", "--json"]);
    assert!(directory["work"][&f.item]["pending_drops"]
        .as_array()
        .unwrap()
        .contains(&json!(id)));
    assert!(directory["work"][&f.item]["pending_drops"]
        .as_array()
        .unwrap()
        .contains(&pending["drop"]["id"]));
    assert_eq!(
        directory["work"][&f.item]["appointment"]["principal"]["session"],
        "lead-b"
    );
    let replay = f.coord(
        "builder",
        &[
            "work",
            "ask",
            &f.item,
            "--note",
            ".handoff/question.md",
            "--operation",
            "question",
            "--json",
        ],
    );
    assert_eq!(replay["drop"]["for_agent_id"], old["for_agent_id"]);
}

#[test]
fn presence_and_view_state_never_retire_responsibility_and_generation_survives_return() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    let issues = manna_core::store::MannaStore::new(&f.root)
        .load_issues()
        .unwrap();
    let item = issues.iter().find(|i| i.id == f.item).unwrap();
    let store = ManagedStore::new(&f.root);
    let expected = lead::decision_fence(&store.load_grants().unwrap(), item, &identity("lead-a"));
    let before = fs::read(store.grants_path()).unwrap();
    for (presence, status) in [
        ("idle", "appointed"),
        ("stale", "appointed"),
        ("unavailable", "host_unavailable"),
        ("dead", "needs_replacement"),
    ] {
        let peers = vec![
            json!({"manna": {"session": "lead-a", "proof": identity("lead-a").proof()}, "status": presence, "view_closed": true}),
        ];
        let view = lead::directory(&f.root, &issues, Some(&peers), None);
        assert_eq!(view["work"][&f.item]["status"], status);
        assert_eq!(view["work"][&f.item]["presence"], presence);
    }
    assert_eq!(
        lead::directory(&f.root, &issues, Some(&[]), None)["work"][&f.item]["status"],
        "missing_lead"
    );
    assert_eq!(
        lead::directory(&f.root, &issues, None, None)["coord_source"],
        "unavailable"
    );
    assert_eq!(before, fs::read(store.grants_path()).unwrap());
    f.apply(&f.request("away", "transfer", "project", 1, Some("lead-b"), "lead"));
    f.apply(&f.request("back", "transfer", "project", 2, Some("lead-a"), "lead"));
    let current = lead::decision_fence(&store.load_grants().unwrap(), item, &identity("lead-a"));
    assert!(lead::check_fence(&expected, &current)
        .unwrap_err()
        .contains("stale_appointment"));
}

#[test]
fn unavailable_authority_and_unknown_schema_never_become_independent_or_mutate() {
    let f = Fixture::new();
    let mut request = f.request("bad-route", "appoint", "project", 0, Some("lead-a"), "lead");
    request["authority_id"] = json!("wrong-authority");
    let path = f.write_request(&request);
    f.deny(
        "allocator",
        &[
            "lead",
            "apply",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ],
        "authority_unavailable",
    );
    let file = f.root.join(".manna/coordinators.json");
    let mut malformed: Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
    malformed["version"] = json!(999);
    fs::write(&file, malformed.to_string()).unwrap();
    assert_eq!(
        f.run("builder", &["lead", "directory", "--json"])["source"],
        "unavailable"
    );
    f.deny(
        "lead-a",
        &["managed", "require", &f.item, "--check", "source", "--json"],
        "unsupported coordinator schema",
    );
    malformed["version"] = json!(2);
    fs::write(&file, malformed.to_string()).unwrap();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    let mut missing_route: Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
    missing_route
        .as_object_mut()
        .unwrap()
        .remove("authority_id");
    fs::write(&file, missing_route.to_string()).unwrap();
    let before = fs::read(&file).unwrap();
    let view = f.run("builder", &["lead", "directory", "--json"]);
    assert_eq!(view["source"], "unavailable");
    assert!(view["reason"]
        .as_str()
        .unwrap()
        .contains("recorded project route"));
    let path =
        f.write_request(&f.request("second", "transfer", "project", 1, Some("lead-b"), "lead"));
    f.deny(
        "allocator",
        &[
            "lead",
            "apply",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ],
        "authority_unavailable",
    );
    assert_eq!(
        before,
        fs::read(&file).unwrap(),
        "an absent route cannot be silently re-created"
    );
}

#[test]
fn current_release_authority_works_with_reservations_and_former_lead_is_refused() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    f.run("builder", &["claim", &f.item]);
    let view = f.coord("builder", &["guard", "assignment", &f.item, "--json"]);
    let mut request = json!({"contract": "coord-reservation/1", "operation_id": "reserve",
        "authority_id": f.authority, "assignment": view["assignment"], "expected_generation": 0, "paths": ["source.txt"]});
    let path = f.write_request(&request);
    let reserved = f.coord(
        "builder",
        &[
            "guard",
            "reserve",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ],
    );
    assert_eq!(reserved["reservation"]["state"], "active");
    f.run("builder", &["abandon", &f.item]);
    f.apply(&f.request("transfer", "transfer", "project", 1, Some("lead-b"), "lead"));
    request["operation_id"] = json!("release");
    request["expected_generation"] = json!(1);
    request.as_object_mut().unwrap().remove("paths");
    request["reason"] = json!("claim ended");
    let path = f.write_request(&request);
    let refused = f
        .command(&f.repo.join("tools/agent-coord"), "lead-a")
        .args([
            "guard",
            "release",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ])
        .output()
        .unwrap();
    assert!(!refused.status.success());
    let released = f.coord(
        "lead-b",
        &[
            "guard",
            "release",
            "--request",
            path.to_str().unwrap(),
            "--json",
        ],
    );
    assert_eq!(released["reservation"]["state"], "released");
}

#[test]
fn failure_after_commit_recovers_notification_without_repeating_appointment() {
    let f = Fixture::new();
    let request = f.request(
        "notify-later",
        "appoint",
        "project",
        0,
        Some("lead-a"),
        "lead",
    );
    let path = f.write_request(&request);
    let out = f
        .cmd(
            "allocator",
            &[
                "lead",
                "apply",
                "--request",
                path.to_str().unwrap(),
                "--json",
            ],
        )
        .env("MANNA_MANAGED_FAULT", "after_lead_commit")
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(70));
    assert_eq!(f.show(&f.item)["appointment"]["generation"], 1);
    assert!(ManagedStore::new(&f.root)
        .load_intents()
        .unwrap()
        .intents
        .is_empty());
    let recovered = f.apply(&request);
    assert_eq!(recovered["catch_up"]["success"], true);
    let events = recovered["catch_up"]["events"].clone();
    assert!(!events.as_array().unwrap().is_empty());
    assert_eq!(
        f.coord("builder", &["work", "sync", "--json"])["events"],
        events
    );
    assert_eq!(
        ManagedStore::new(&f.root)
            .events_for("board")
            .unwrap()
            .len(),
        1
    );
}

#[test]
fn linked_worktree_submit_reads_relative_report_and_emits_lead_completion() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    let worktree = f.linked_worktree();
    parse(
        f.cmd("builder", &["claim", &f.item])
            .current_dir(&worktree)
            .output()
            .unwrap(),
    );
    fs::write(f.root.join("report.md"), "Wrong primary checkout report").unwrap();
    let report = "Verified result from the linked worker checkout";
    fs::write(worktree.join("report.md"), report).unwrap();
    let submitted = parse(
        f.cmd(
            "builder",
            &["submit", &f.item, "--report", "report.md", "--json"],
        )
        .current_dir(&worktree)
        .output()
        .unwrap(),
    );
    assert_eq!(submitted["success"], true);
    let events = ManagedStore::new(&f.root).events_for(&f.item).unwrap();
    let reports: Vec<_> = events
        .iter()
        .filter(|event| event.action == "report")
        .collect();
    assert_eq!(reports.len(), 1);
    assert_eq!(
        reports[0].detail.as_ref().unwrap()["report"]["report"],
        report
    );
    assert!(!worktree.join(".manna/lifecycle.jsonl").exists());
    f.assert_completion_drop(&f.item, "report");
}

#[test]
fn linked_worktree_unmanaged_done_emits_lead_completion_without_pending_outbox() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    let worktree = f.linked_worktree();
    parse(
        f.cmd("builder", &["claim", &f.other])
            .current_dir(&worktree)
            .output()
            .unwrap(),
    );
    let out = f
        .cmd("builder", &["done", &f.other])
        .current_dir(&worktree)
        .output()
        .unwrap();
    assert!(!String::from_utf8_lossy(&out.stdout).contains("Completion outbox pending"));
    assert!(!String::from_utf8_lossy(&out.stderr).contains("Completion outbox pending"));
    let done = parse(out);
    assert_eq!(done["issue"]["status"], "done");
    let events = ManagedStore::new(&f.root).events_for(&f.other).unwrap();
    assert_eq!(
        events.iter().filter(|event| event.action == "done").count(),
        1
    );
    assert!(!worktree.join(".manna/lifecycle.jsonl").exists());
    f.assert_completion_drop(&f.other, "done");
}

#[test]
fn copied_board_cannot_rebind_responsibility_to_a_replica_authority() {
    let f = Fixture::new();
    f.apply(&f.request("first", "appoint", "project", 0, Some("lead-a"), "lead"));
    f.run("builder", &["claim", &f.item]);
    assert!(f
        .command(Path::new("git"), "builder")
        .args(["add", ".manna"])
        .status()
        .unwrap()
        .success());
    assert!(f
        .command(Path::new("git"), "builder")
        .args([
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "fixture appointment"
        ])
        .status()
        .unwrap()
        .success());
    let replica = f.temp.path().join("replica");
    assert!(f
        .command(Path::new("git"), "builder")
        .args([
            "clone",
            "-q",
            f.root.to_str().unwrap(),
            replica.to_str().unwrap()
        ])
        .status()
        .unwrap()
        .success());
    let project = parse(
        f.command(&f.repo.join("tools/agent-coord"), "builder")
            .current_dir(&replica)
            .args(["project", "migrate", "--operation", "replica", "--json"])
            .output()
            .unwrap(),
    );
    assert_ne!(project["project"]["authority_id"], f.authority);
    assert!(replica.join(".git").is_dir());
    fs::write(replica.join("report.md"), "Detached replica report").unwrap();
    let out = f
        .cmd(
            "builder",
            &["submit", &f.item, "--report", "report.md", "--json"],
        )
        .current_dir(&replica)
        .output()
        .unwrap();
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stdout).contains("authority_unavailable"));
    assert!(!ManagedStore::new(&replica)
        .events_for(&f.item)
        .unwrap()
        .iter()
        .any(|event| event.action == "report"));
    let mut request = f.request(
        "replica-transfer",
        "transfer",
        "project",
        1,
        Some("lead-b"),
        "lead",
    );
    request["authority_id"] = project["project"]["authority_id"].clone();
    let path = f.write_request(&request);
    let out = f
        .cmd(
            "allocator",
            &[
                "lead",
                "apply",
                "--request",
                path.to_str().unwrap(),
                "--json",
            ],
        )
        .current_dir(&replica)
        .output()
        .unwrap();
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stdout).contains("different recorded project route"));
    assert_eq!(
        f.show(&f.item)["appointment"]["principal"]["session"],
        "lead-a"
    );
}

use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::process::{Command, Output};

use serde_json::Value;
use tempfile::TempDir;

const SESSION_ID: &str = "ses_staffing_test";
const SESSION_TOKEN: &str = "staffing-test-token-0123456789abcdef0123456789abcdef";

struct StaffingFixture {
    _temp: TempDir,
    repo: std::path::PathBuf,
    home: std::path::PathBuf,
}

impl StaffingFixture {
    fn new() -> Self {
        let temp = TempDir::new().unwrap();
        let repo = temp.path().join("repo");
        let home = temp.path().join("agent-do-home");
        fs::create_dir_all(&repo).unwrap();
        fs::create_dir_all(&home).unwrap();

        let git = |args: &[&str]| {
            let status = Command::new("git")
                .current_dir(&repo)
                .args(args)
                .status()
                .unwrap();
            assert!(status.success(), "git {:?} failed", args);
        };
        git(&["init", "-q"]);
        git(&["config", "user.email", "test@example.com"]);
        git(&["config", "user.name", "Test"]);

        let fixture = StaffingFixture {
            _temp: temp,
            repo,
            home,
        };
        let init = fixture.run(&["init"]);
        assert!(init.status.success(), "init failed: {:?}", init);
        fixture
    }

    fn write_staffing_yaml(&self, contents: &str) {
        let dir = self.home.join("manna");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("staffing.yaml"), contents).unwrap();
    }

    fn run(&self, args: &[&str]) -> Output {
        Command::new(Path::new(env!("CARGO_BIN_EXE_manna-core")))
            .current_dir(&self.repo)
            .env_remove("CODEX_THREAD_ID")
            .env_remove("CLAUDE_THREAD_ID")
            .env_remove("CLAUDE_SESSION_ID")
            .env_remove("CLAUDE_AGENT_ID")
            .env_remove("CLAUDE_CODE_SESSION_ID")
            .env_remove("OPENCODE_SESSION_ID")
            .env_remove("ANTIGRAVITY_CONVERSATION_ID")
            .env("AGENT_DO_HOME", &self.home)
            .env("MANNA_SESSION_ID", SESSION_ID)
            .env("MANNA_SESSION_TOKEN", SESSION_TOKEN)
            .env("MANNA_STATE_AGENT_DO", "none")
            .args(args)
            .output()
            .unwrap()
    }

    fn run_json(&self, args: &[&str]) -> Value {
        let output = self.run(args);
        assert!(
            output.status.success(),
            "manna {:?} failed ({}): stdout={} stderr={}",
            args,
            output.status,
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        serde_json::from_slice(&output.stdout).unwrap()
    }

    fn commit_board(&self) {
        for args in [
            &["add", ".manna", ".handoff"][..],
            &["commit", "-q", "-m", "chore: sync board"][..],
        ] {
            let out = Command::new("git")
                .current_dir(&self.repo)
                .args(args)
                .output()
                .unwrap();
            assert!(
                out.status.success(),
                "git {:?} failed: {}",
                args,
                String::from_utf8_lossy(&out.stderr)
            );
        }
    }
}

fn collect_nested_keys(value: &Value, out: &mut HashSet<String>) {
    match value {
        Value::Object(map) => {
            for (key, child) in map {
                out.insert(key.clone());
                collect_nested_keys(child, out);
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_nested_keys(item, out);
            }
        }
        _ => {}
    }
}

/// The policy this repository ships, resolved for an OpenCode worker.
#[test]
fn shipped_policy_staffs_opencode() {
    let fx = StaffingFixture::new();
    fx.write_staffing_yaml(include_str!("../staffing.yaml"));
    let created = fx.run_json(&["create", "OpenCode lane", "--runtime", "opencode", "--json"]);
    assert_eq!(created["issue"]["dispatch"]["runtime"], "opencode");
    let resolved = &created["dispatch_resolved"];
    assert_eq!(resolved["runtime"], "opencode");
    assert_eq!(resolved["model"], "openai/gpt-6-astra");
    assert_eq!(resolved["level"], "high");
    assert_eq!(resolved["isolation"], "worktree");
    let refused = fx.run(&[
        "create",
        "No such runtime",
        "--runtime",
        "unknown",
        "--json",
    ]);
    assert_eq!(refused.status.code(), Some(1));
}

#[test]
fn shipped_policy_staffs_new_runtimes_and_aliases() {
    let fx = StaffingFixture::new();
    fx.write_staffing_yaml(include_str!("../staffing.yaml"));
    for (runtime, alias, model) in [
        ("droid", "factory", "claude-opus-5-5"),
        ("cursor", "cursor-agent", "gpt-5"),
        ("amp", "ampcode", "openai/gpt-6-astra"),
    ] {
        for input in [runtime, alias] {
            let created = fx.run_json(&["create", "Runtime fixture", "--runtime", input, "--json"]);
            assert_eq!(created["issue"]["dispatch"]["runtime"], runtime);
            let resolved = &created["dispatch_resolved"];
            assert_eq!(resolved["runtime"], runtime);
            assert_eq!(resolved["model"], model);
            assert_eq!(resolved["level"], "high");
            assert_eq!(resolved["isolation"], "worktree");
        }
    }
}

/// Exercise the exact documented policy, which is also the host deliverable.
fn canonical_v2() -> String {
    let schema = include_str!("../SCHEMA.md");
    let (_, yaml) = schema.split_once("```yaml\nversion: 2\n").unwrap();
    format!("version: 2\n{}", yaml.split_once("```").unwrap().0)
}

#[test]
fn v2_intent_cli_overrides_clear_validation_and_missing_configuration() {
    let fx = StaffingFixture::new();
    fx.write_staffing_yaml(&canonical_v2());
    let created = fx.run_json(&["create", "Explicit lane", "--intent", " AUDIT ", "--json"]);
    let id = created["issue"]["id"].as_str().unwrap();
    let digest = &created["issue"]["handoff_digest"];
    assert_eq!(created["issue"]["dispatch"]["intent"], "audit");
    assert_eq!(created["dispatch_resolved"]["actor"], "builder");
    assert_eq!(created["dispatch_resolved"]["intent_source"], "explicit");
    assert_eq!(created["dispatch_resolved"]["model"], "gpt-6-astra");
    assert_eq!(created["dispatch_resolved"]["level"], "max");

    let switched = fx.run_json(&["update", id, "--runtime", "claude", "--json"]);
    assert_eq!(switched["dispatch_resolved"]["model"], "claude-fable-5-2");
    assert_eq!(switched["dispatch_resolved"]["level"], "max");
    assert_eq!(
        switched["dispatch_resolved"]["model_source"],
        "staffing_yaml"
    );
    assert_eq!(&switched["issue"]["handoff_digest"], digest);
    let overridden = fx.run_json(&[
        "update",
        id,
        "--dispatch-intent",
        "design",
        "--runtime",
        "codex",
        "--model",
        "custom-model",
        "--level",
        "low",
        "--isolation",
        "checkout",
        "--json",
    ]);
    let resolved = &overridden["dispatch_resolved"];
    assert_eq!(resolved["intent"], "design");
    assert_eq!(resolved["runtime"], "codex");
    assert_eq!(resolved["model"], "custom-model");
    assert_eq!(resolved["model_source"], "explicit");
    assert_eq!(resolved["level"], "low");
    assert_eq!(resolved["isolation"], "checkout");
    let cleared = fx.run_json(&["update", id, "--intent", "", "--json"]);
    assert!(cleared["issue"]["dispatch"].get("intent").is_none());
    assert_eq!(cleared["issue"]["dispatch"]["model"], "custom-model");
    fx.run_json(&["update", id, "--dispatch", "{intent: FEATURE}", "--json"]);
    let cleared = fx.run_json(&["update", id, "--dispatch-intent", "", "--json"]);
    assert!(cleared["issue"].get("dispatch").is_none());
    assert_eq!(&cleared["issue"]["handoff_digest"], digest);

    let alias = fx.run_json(&["create", "Alias", "--dispatch-intent", "feature", "--json"]);
    assert_eq!(alias["dispatch_resolved"]["runtime"], "claude");
    let explicit = fx.run_json(&[
        "create",
        "Create override",
        "--intent",
        "design",
        "--runtime",
        "claude",
        "--model",
        "create-model",
        "--level",
        "med",
        "--json",
    ]);
    assert_eq!(explicit["dispatch_resolved"]["model"], "create-model");
    assert_eq!(explicit["dispatch_resolved"]["level"], "med");
    assert_eq!(explicit["dispatch_resolved"]["runtime"], "claude");
    let op = fx.run_json(&["create", "Manual action", "--intent", "operator", "--json"]);
    assert!(op["dispatch_resolved"]["runtime"].is_null());
    assert_eq!(op["dispatch_resolved"]["intent_source"], "explicit");
    let op_worker = fx.run_json(&[
        "create",
        "Authored operator harness",
        "--actor",
        "operator",
        "--intent",
        "audit",
        "--json",
    ]);
    assert_eq!(op_worker["dispatch_resolved"]["runtime"], "codex");
    assert_eq!(op_worker["dispatch_resolved"]["actor"], "operator");

    for invalid in [
        "",
        "bad intent",
        "../audit",
        "a.b",
        "é",
        "a\nudit",
        &"a".repeat(65),
    ] {
        assert_eq!(
            fx.run(&["create", "Bad intent", "--intent", invalid, "--json"])
                .status
                .code(),
            Some(1)
        );
        if !invalid.is_empty() {
            assert_eq!(
                fx.run(&["update", id, "--intent", invalid, "--json"])
                    .status
                    .code(),
                Some(1)
            );
        }
    }
    assert!(!fx
        .run(&[
            "update",
            id,
            "--clear-dispatch",
            "--intent",
            "audit",
            "--json"
        ])
        .status
        .success());
    assert!(!fx
        .run(&["create", "Dream", "--type", "dream", "--intent", "feature", "--json"])
        .status
        .success());

    fs::remove_file(fx.home.join("manna/staffing.yaml")).unwrap();
    for (intent, runtime) in [
        ("audit", "codex"),
        ("systems_math", "codex"),
        ("data_arch", "antigravity"),
        ("design", "antigravity"),
        ("feature", "claude"),
        ("custom_task-1", "codex"),
    ] {
        let value = fx.run_json(&["update", id, "--intent", intent, "--json"]);
        assert_eq!(value["dispatch_resolved"]["runtime"], runtime);
        assert!(value["dispatch_resolved"]["model"].is_null());
        assert_eq!(value["dispatch_resolved"]["model_source"], "unconfigured");
    }
    fx.write_staffing_yaml(
        "version: 1\nruntimes:\n  antigravity:\n    flagship: configured-gemini\n    level: high\n",
    );
    let fallback = fx.run_json(&["update", id, "--intent", "data_arch", "--json"]);
    assert_eq!(fallback["dispatch_resolved"]["model"], "configured-gemini");
    assert_eq!(fallback["dispatch_resolved"]["level"], "high");
}

#[test]
fn v2_unannotated_board_classifies_all_outcomes_without_actor_or_ledger_writes() {
    let fx = StaffingFixture::new();
    fx.write_staffing_yaml(&canonical_v2());
    let track = fx.run_json(&["create", "Feature track", "--type", "track", "--json"]);
    let track_id = track["issue"]["id"].as_str().unwrap();
    let cases = [
        ("field check: Rust visual audit", "", "operator", "inferred", None),
        ("[DECISION] approve security: design", "", "operator", "inferred", None),
        ("[P1] [HUMAN] choose a lane", "", "operator", "inferred", None),
        ("Finish [FIELD CHECK] work", "", "operator", "inferred", None),
        ("[SECURITY] authority proofs", "", "audit", "inferred", Some("gpt-6-astra")),
        ("Design: design audit screenshot review", "", "design", "inferred", Some("gemini-4-carbon")),
        ("Parquet columnar store, Markdown renderer & lookup remediation: BTree indexes, shallow-merge cache bug, schedule coalescing, and fast projection lookup", "Query/lookup latency and Markdown table cleanup", "data_arch", "inferred", Some("gemini-4-carbon")),
        ("100k-tenant columnar storage architecture: compact zstd seed (~5 MB binary/zstd vs 404 MB run-record.json.gz), decoupled archive, and lean ~9 MB portable packets", "440 MB to 10 MB seed compression and <1s startup", "data_arch", "inferred", Some("gemini-4-carbon")),
        ("Numerical evaluator bounds & floating-point consensus: monotonic clocks, quorum partitions, 1-ULP OOB guard, and socket lock invariants", "Numerical monotonic quorum consensus rounding", "systems_math", "inferred", Some("gpt-6-astra")),
        ("[UX] [ROSTER] [BOARD] SwiftUI DEAI workflow", "", "feature", "inferred", Some("claude-fable-5-2")),
        ("A fresh undertaking", "", "systems_math", "default", Some("gpt-6-astra")),
        ("Exceed and reseed the cluster", "", "systems_math", "default", Some("gpt-6-astra")),
        ("DESIGN: rust", "", "design", "inferred", Some("gemini-4-carbon")),
        ("Rust", "markdown lookup", "data_arch", "inferred", Some("gemini-4-carbon")),
        ("Rust rust rust", "markdown", "systems_math", "inferred", Some("gpt-6-astra")),
    ];
    let mut ids = Vec::new();
    for (title, description, _, _, _) in cases {
        let item = fx.run_json(&["create", title, description, "--track", track_id, "--json"]);
        assert!(item["issue"].get("dispatch").is_none());
        ids.push(item["issue"]["id"].as_str().unwrap().to_string());
    }
    let done = fx.run_json(&["create", "Closed Rust work", "--json"]);
    let done_id = done["issue"]["id"].as_str().unwrap();
    assert!(fx.run(&["claim", done_id]).status.success());
    assert!(fx.run(&["done", done_id]).status.success());
    let dream = fx.run_json(&["create", "Visual dream", "--type", "dream", "--json"]);
    let waiting = fx.run_json(&["create", "Empty paired track", "--type", "track", "--json"]);
    // Model a historical umbrella track, which predates automatic pairing.
    let mut umbrella = track["issue"].clone();
    umbrella["id"] = Value::String("mn-00aaaa".into());
    umbrella.as_object_mut().unwrap().remove("prompt");
    umbrella.as_object_mut().unwrap().remove("handoff_digest");
    let ledger = fx.repo.join(".manna/issues.jsonl");
    let mut contents = fs::read_to_string(&ledger).unwrap();
    contents.push_str(&format!("{}\n", umbrella));
    fs::write(&ledger, &contents).unwrap();
    let before = fs::read(&ledger).unwrap();
    let state = fx.run_json(&["state", "--json", "--cached-drift"]);
    assert_eq!(
        state["staffing"]["defaults"]["default_intent"],
        "systems_math"
    );
    assert_eq!(
        state["staffing"]["runtimes"]["codex"]["model"],
        "gpt-6-astra"
    );
    assert_eq!(state["staffing"]["runtimes"]["codex"]["level"], "xhigh");
    assert_eq!(state["staffing"]["intents"]["audit"]["level"], "max");
    let mut keys = HashSet::new();
    collect_nested_keys(&state, &mut keys);
    assert!(!keys.contains("actor"), "unannotated state leaked actor");
    let listed = fx.run_json(&["list", "--json"]);
    for (id, (_, _, intent, source, model)) in ids.iter().zip(cases) {
        let shown = fx.run_json(&["show", id, "--json"]);
        let resolved = &shown["dispatch_resolved"];
        assert_eq!(resolved["intent"], intent, "{shown}");
        assert_eq!(resolved["intent_source"], source);
        assert_eq!(resolved["model"].as_str(), model);
        assert!(resolved.get("actor").is_none());
        let row = state["all"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row["id"] == *id)
            .unwrap();
        let listed_row = listed["issues"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row["id"] == *id)
            .unwrap();
        assert_eq!(&row["dispatch_resolved"], resolved);
        assert_eq!(&listed_row["dispatch_resolved"], resolved);
        if intent == "operator" {
            for field in [
                "runtime",
                "tier",
                "model",
                "model_source",
                "level",
                "isolation",
            ] {
                assert!(resolved[field].is_null(), "{field}: {resolved}");
            }
        }
    }
    for id in [
        done_id,
        dream["issue"]["id"].as_str().unwrap(),
        waiting["issue"]["id"].as_str().unwrap(),
        "mn-00aaaa",
    ] {
        assert!(fx
            .run_json(&["show", id, "--json"])
            .get("dispatch_resolved")
            .is_none());
        for (payload, key) in [(&state, "all"), (&listed, "issues")] {
            let row = payload[key]
                .as_array()
                .unwrap()
                .iter()
                .find(|row| row["id"] == id)
                .unwrap();
            assert!(row.get("dispatch_resolved").is_none(), "{row}");
        }
    }
    assert!(fx.run_json(&["show", track_id, "--json"])["dispatch_resolved"].is_object());
    assert_eq!(
        before,
        fs::read(&ledger).unwrap(),
        "read-time inference mutated the board"
    );
    fx.write_staffing_yaml("version: 2\ndefaults:\n  intent: missing\n");
    let invalid = fx.run_json(&["state", "--json", "--cached-drift"]);
    assert_eq!(invalid["staffing"]["valid"], false);
    assert!(invalid["all"]
        .as_array()
        .unwrap()
        .iter()
        .all(|row| row.get("dispatch_resolved").is_none()));
}

#[test]
fn create_show_list_and_state_resolve_staffing_yaml_without_hardcoded_model_rot() {
    let fx = StaffingFixture::new();

    // Un-annotated board without staffing.yaml: state --json exposes unconfigured
    // staffing defaults and never leaks serve/private keys.
    let track = fx.run_json(&["create", "Supervisor track", "--type", "track", "--json"]);
    let track_id = track["issue"]["id"].as_str().unwrap().to_string();
    let plain = fx.run_json(&[
        "create",
        "Plain item without dispatch",
        "--track",
        &track_id,
        "--json",
    ]);
    let plain_id = plain["issue"]["id"].as_str().unwrap().to_string();
    assert!(plain["issue"].get("dispatch").is_none());
    assert!(plain.get("dispatch_resolved").is_none());

    let unannotated_state = fx.run_json(&["state", "--json", "--cached-drift"]);
    assert_eq!(unannotated_state["staffing"]["present"], false);
    assert_eq!(unannotated_state["staffing"]["valid"], true);
    assert_eq!(
        unannotated_state["staffing"]["defaults"]["runtime"],
        "codex"
    );
    assert_eq!(
        unannotated_state["staffing"]["defaults"]["tier"],
        "flagship"
    );
    assert_eq!(unannotated_state["staffing"]["defaults"]["level"], "max");
    assert_eq!(
        unannotated_state["staffing"]["defaults"]["isolation"],
        "worktree"
    );
    assert!(unannotated_state["staffing"]["defaults"]["model"].is_null());
    assert_eq!(
        unannotated_state["staffing"]["defaults"]["model_source"],
        "unconfigured"
    );

    let mut nested = HashSet::new();
    collect_nested_keys(&unannotated_state, &mut nested);
    for forbidden in ["claim_token_hash", "legacy_migration", "act_token", "actor"] {
        assert!(
            !nested.contains(forbidden),
            "unexpected key '{forbidden}' in un-annotated state --json"
        );
    }

    // Install declarative ~/.agent-do/manna/staffing.yaml v1.
    fx.write_staffing_yaml(
        r#"
version: 1
defaults:
  runtime: codex
  tier: flagship
  level: max
  isolation: worktree
runtimes:
  codex:
    flagship: gpt-6-astra
    fast: gpt-5.6-luna
  claude:
    flagship: claude-fable-5-1
    fast: claude-sonnet-5
    level: xhigh
  antigravity:
    flagship: gemini-4-carbon-high
    fast: gemini-3-flash
    level: high
"#,
    );

    // Create a tier-backed builder item: issues.jsonl stores only tier, never the model string.
    let builder = fx.run_json(&[
        "create",
        "Build wave dispatch table",
        "Topological wave table",
        "--track",
        &track_id,
        "--actor",
        "builder",
        "--runtime",
        "claude",
        "--tier",
        "flagship",
        "--isolation",
        "worktree",
        "--wave-hint",
        "2",
        "--rationale",
        "Cross-lab UI lane",
        "--json",
    ]);
    let builder_id = builder["issue"]["id"].as_str().unwrap().to_string();
    assert_eq!(builder["issue"]["dispatch"]["actor"], "builder");
    assert_eq!(builder["issue"]["dispatch"]["runtime"], "claude");
    assert_eq!(builder["issue"]["dispatch"]["tier"], "flagship");
    assert!(builder["issue"]["dispatch"].get("model").is_none());
    assert_eq!(builder["issue"]["dispatch"]["wave_hint"], 2);
    assert_eq!(builder["dispatch_resolved"]["model"], "claude-fable-5-1");
    assert_eq!(
        builder["dispatch_resolved"]["model_source"],
        "staffing_yaml"
    );
    assert_eq!(builder["dispatch_resolved"]["level"], "xhigh");

    let raw_issues = fs::read_to_string(fx.repo.join(".manna/issues.jsonl")).unwrap();
    assert!(
        !raw_issues.contains("claude-fable-5-1"),
        "tier-resolved model must never be baked into issues.jsonl"
    );

    // Create an explicit-model reviewer item via --dispatch JSON + flag override.
    let reviewer = fx.run_json(&[
        "create",
        "Cross-lab review",
        "--track",
        &track_id,
        "--dispatch",
        r#"{"actor":"reviewer","runtime":"antigravity","tier":"fast","isolation":"checkout"}"#,
        "--model",
        "gemini-4-special",
        "--wave-hint",
        "3",
        "--json",
    ]);
    let reviewer_id = reviewer["issue"]["id"].as_str().unwrap().to_string();
    assert_eq!(reviewer["dispatch_resolved"]["actor"], "reviewer");
    assert_eq!(reviewer["dispatch_resolved"]["runtime"], "antigravity");
    assert_eq!(reviewer["dispatch_resolved"]["tier"], "fast");
    assert_eq!(reviewer["dispatch_resolved"]["model"], "gemini-4-special");
    assert_eq!(reviewer["dispatch_resolved"]["model_source"], "explicit");
    assert_eq!(reviewer["dispatch_resolved"]["level"], "high");
    assert_eq!(reviewer["dispatch_resolved"]["isolation"], "checkout");

    // Create an operator item: no synthetic runtime/model/isolation is invented.
    let operator = fx.run_json(&[
        "create",
        "field check: Cmd+W feel pass",
        "--track",
        &track_id,
        "--actor",
        "operator",
        "--wave-hint",
        "4",
        "--rationale",
        "Operator interactive verification",
        "--json",
    ]);
    let operator_id = operator["issue"]["id"].as_str().unwrap().to_string();
    assert_eq!(operator["dispatch_resolved"]["actor"], "operator");
    assert!(operator["dispatch_resolved"]["runtime"].is_null());
    assert!(operator["dispatch_resolved"]["model"].is_null());
    assert!(operator["dispatch_resolved"]["isolation"].is_null());
    assert_eq!(operator["dispatch_resolved"]["wave_hint"], 4);

    // Rotate model generation in staffing.yaml: show, list, and state immediately
    // pick up the new flagship model with zero board edits!
    let issues_before_rotation = fs::read_to_string(fx.repo.join(".manna/issues.jsonl")).unwrap();
    fx.write_staffing_yaml(
        r#"
version: 1
defaults:
  runtime: codex
  tier: flagship
  level: max
  isolation: worktree
runtimes:
  codex:
    flagship: gpt-7-hyperion
    fast: gpt-6-mini
  claude:
    flagship: claude-fable-6-0
    fast: claude-sonnet-6
    level: max
  antigravity:
    flagship: gemini-5-ultra
    fast: gemini-5-flash
    level: high
"#,
    );

    let shown = fx.run_json(&["show", &builder_id, "--json"]);
    assert_eq!(shown["dispatch_resolved"]["model"], "claude-fable-6-0");
    assert_eq!(shown["dispatch_resolved"]["level"], "max");

    let listed = fx.run_json(&["list", "--json"]);
    let listed_builder = listed["issues"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == builder_id)
        .unwrap();
    assert_eq!(
        listed_builder["dispatch_resolved"]["model"],
        "claude-fable-6-0"
    );
    let listed_plain = listed["issues"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == plain_id)
        .unwrap();
    assert!(listed_plain.get("dispatch").is_none());
    assert!(listed_plain.get("dispatch_resolved").is_none());

    let state = fx.run_json(&["state", "--json", "--cached-drift"]);
    assert_eq!(state["staffing"]["present"], true);
    assert_eq!(state["staffing"]["valid"], true);
    assert_eq!(state["staffing"]["defaults"]["model"], "gpt-7-hyperion");
    assert_eq!(
        state["staffing"]["runtimes"]["antigravity"]["flagship"],
        "gemini-5-ultra"
    );
    let state_rows = state["all"].as_array().unwrap();
    let state_builder = state_rows.iter().find(|r| r["id"] == builder_id).unwrap();
    assert_eq!(state_builder["dispatch"]["tier"], "flagship");
    assert_eq!(
        state_builder["dispatch_resolved"]["model"],
        "claude-fable-6-0"
    );
    let state_reviewer = state_rows.iter().find(|r| r["id"] == reviewer_id).unwrap();
    assert_eq!(
        state_reviewer["dispatch_resolved"]["model"],
        "gemini-4-special"
    );
    let state_operator = state_rows.iter().find(|r| r["id"] == operator_id).unwrap();
    assert_eq!(state_operator["dispatch_resolved"]["actor"], "operator");
    assert!(state_operator["dispatch_resolved"]["model"].is_null());

    let issues_after_rotation = fs::read_to_string(fx.repo.join(".manna/issues.jsonl")).unwrap();
    assert_eq!(issues_before_rotation, issues_after_rotation);
}

#[test]
fn update_patches_clears_preserves_strict_seal_and_enforces_validation() {
    let fx = StaffingFixture::new();
    fx.write_staffing_yaml(
        r#"
version: 1
runtimes:
  codex:
    flagship: gpt-6-astra
    fast: gpt-5.6-luna
"#,
    );

    let track = fx.run_json(&["create", "Track", "--type", "track", "--json"]);
    let track_id = track["issue"]["id"].as_str().unwrap().to_string();
    let created = fx.run_json(&[
        "create",
        "Mutable item",
        "--track",
        &track_id,
        "--runtime",
        "codex",
        "--tier",
        "flagship",
        "--wave-hint",
        "2",
        "--json",
    ]);
    let item_id = created["issue"]["id"].as_str().unwrap().to_string();

    // Partial update modifies tier and clears wave_hint while keeping runtime.
    let updated = fx.run_json(&[
        "update",
        &item_id,
        "--tier",
        "fast",
        "--wave-hint",
        "",
        "--level",
        "high",
        "--json",
    ]);
    assert_eq!(updated["issue"]["dispatch"]["runtime"], "codex");
    assert_eq!(updated["issue"]["dispatch"]["tier"], "fast");
    assert_eq!(updated["issue"]["dispatch"]["level"], "high");
    assert!(updated["issue"]["dispatch"].get("wave_hint").is_none());
    assert_eq!(updated["dispatch_resolved"]["model"], "gpt-5.6-luna");

    // Clear entire dispatch block with --clear-dispatch.
    let cleared = fx.run_json(&["update", &item_id, "--clear-dispatch", "--json"]);
    assert!(cleared["issue"].get("dispatch").is_none());
    assert!(cleared.get("dispatch_resolved").is_none());
    let raw_after_clear = fs::read_to_string(fx.repo.join(".manna/issues.jsonl")).unwrap();
    assert!(!raw_after_clear.contains("\"dispatch\""));

    // Synchronize & commit so strict lint checks the entire board cleanly.
    assert!(fx.run(&["sync"]).status.success());
    fx.commit_board();
    let lint = fx.run_json(&["lint", "--json"]);
    assert_eq!(lint["clean"], true, "expected clean lint: {lint}");

    // Dreams reject staffing metadata until promoted to an item.
    let bad_dream = fx.run(&[
        "create",
        "Parked spark",
        "--type",
        "dream",
        "--runtime",
        "codex",
        "--json",
    ]);
    assert_eq!(bad_dream.status.code(), Some(1));

    let dream = fx.run_json(&[
        "create",
        "Promotable spark",
        "--type",
        "dream",
        "--track",
        &track_id,
        "--json",
    ]);
    let dream_id = dream["issue"]["id"].as_str().unwrap().to_string();
    let bad_dream_update = fx.run(&["update", &dream_id, "--runtime", "codex", "--json"]);
    assert_eq!(bad_dream_update.status.code(), Some(1));

    // Converting dream -> item while attaching dispatch metadata succeeds atomically.
    let promoted = fx.run_json(&[
        "update",
        &dream_id,
        "--type",
        "item",
        "--runtime",
        "codex",
        "--tier",
        "flagship",
        "--isolation",
        "worktree",
        "--json",
    ]);
    assert_eq!(promoted["issue"]["status"], "open");
    assert_eq!(promoted["issue"]["dispatch"]["runtime"], "codex");
    assert_eq!(promoted["dispatch_resolved"]["model"], "gpt-6-astra");
    assert!(promoted["authorization"]
        .as_str()
        .unwrap()
        .starts_with("AUTHORIZED:"));

    // Validation errors fail closed with exit 1.
    for invalid in [
        &["create", "Bad actor", "--actor", "lead", "--json"][..],
        &["create", "Bad runtime", "--runtime", "unknown", "--json"][..],
        &["create", "Bad tier", "--tier", "flaghsip", "--json"][..],
        &["create", "Bad level", "--level", "ultra", "--json"][..],
        &["create", "Bad isolation", "--isolation", "docker", "--json"][..],
        &["create", "Zero wave", "--wave-hint", "0", "--json"][..],
        &["create", "Empty dispatch", "--dispatch", "{}", "--json"][..],
    ] {
        let out = fx.run(invalid);
        assert_eq!(
            out.status.code(),
            Some(1),
            "expected exit 1 for {:?}",
            invalid
        );
    }

    // Malformed staffing.yaml reports valid=false + error without crashing state --json.
    fx.write_staffing_yaml("version: 1\nruntimes:\n  unknown_lab:\n    flagship: x\n");
    let degraded = fx.run_json(&["state", "--json", "--cached-drift"]);
    assert_eq!(degraded["staffing"]["present"], true);
    assert_eq!(degraded["staffing"]["valid"], false);
    assert!(degraded["staffing"]["error"]
        .as_str()
        .unwrap()
        .contains("unknown_lab"));

    // Hand-corrupted wave_hint=0 in issues.jsonl is caught by manna lint.
    let ledger_path = fx.repo.join(".manna/issues.jsonl");
    let corrupted = fs::read_to_string(&ledger_path).unwrap().replace(
        r#""dispatch":{"runtime":"codex","tier":"flagship","isolation":"worktree"}"#,
        r#""dispatch":{"runtime":"codex","tier":"flagship","isolation":"worktree","wave_hint":0}"#,
    );
    fs::write(&ledger_path, corrupted).unwrap();
    let lint_bad = fx.run(&["lint", "--json"]);
    assert_eq!(lint_bad.status.code(), Some(1));
    let lint_json: Value = serde_json::from_slice(&lint_bad.stdout).unwrap();
    assert_eq!(lint_json["clean"], false);
    assert!(lint_json["findings"]
        .as_array()
        .unwrap()
        .iter()
        .any(|f| f["rule"] == "validate"
            && f["detail"]
                .as_str()
                .unwrap_or("")
                .contains("dispatch.wave_hint must be >= 1")));
}

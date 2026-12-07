//! Real macOS signature/ancestry receipts in a disposable HOME and board.
//! The fixture orphans itself; it never installs a launchd job or uses an app.
#![cfg(target_os = "macos")]

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

const TOKEN: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const ACTOR: &str = "holy-controller-fixture";

// stdout/stderr stay open through the double fork, so Command::output waits
// for the supervisor and CLI. The receipt records the CLI's actual exit code
// (the original parent only reports whether detaching succeeded). A deadline
// kills only the fixture's new process group, including a stuck CLI child.
const SUPERVISOR: &str = r#"
#include <stdio.h>
#include <stdlib.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

static void timeout(int signal_number) {
    (void)signal_number;
    kill(0, SIGKILL);
    _exit(124);
}

int main(int argc, char **argv) {
    if (argc < 4) return 100;
    pid_t first = fork();
    if (first < 0) return 101;
    if (first > 0) {
        int status;
        if (waitpid(first, &status, 0) != first) return 102;
        return WIFEXITED(status) ? WEXITSTATUS(status) : 103;
    }
    if (setsid() < 0) _exit(104);
    pid_t second = fork();
    if (second < 0) _exit(105);
    if (second > 0) _exit(0);
    signal(SIGALRM, timeout);
    alarm(30);
    while (getppid() != 1) usleep(1000);
    pid_t supervisor = getpid();
    pid_t parent = getppid();
    pid_t child = fork();
    if (child < 0) _exit(106);
    if (child == 0) {
        execv(argv[2], &argv[2]);
        _exit(107);
    }
    int status;
    if (waitpid(child, &status, 0) != child) _exit(108);
    FILE *receipt = fopen(argv[1], "w");
    if (!receipt) _exit(109);
    fprintf(receipt, "%d %d %d\n", supervisor, parent,
            WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status));
    if (fclose(receipt)) _exit(110);
    _exit(0);
}
"#;

struct Fixture {
    _temp: tempfile::TempDir,
    home: PathBuf,
    board: PathBuf,
    supervisor: PathBuf,
    credential: PathBuf,
}

fn success(output: Output) -> Output {
    assert!(
        output.status.success(),
        "stdout={}\nstderr={}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    output
}

fn reply(output: &Output) -> Value {
    serde_json::from_slice(&output.stdout)
        .or_else(|_| serde_yaml::from_slice(&output.stdout))
        .unwrap_or_else(|error| panic!("{error}: {}", String::from_utf8_lossy(&output.stdout)))
}

impl Fixture {
    fn command(&self, program: &Path) -> Command {
        let mut command = Command::new(program);
        command
            .env_clear()
            .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
            .env("HOME", &self.home)
            .env("AGENT_DO_HOME", self.home.join(".agent-do"))
            .env("AGENT_DO_MANNA_AI", "0")
            .env("MANNA_STATE_AGENT_DO", "none")
            .env("MANNA_STATE_LIVE_DRIFT", "0")
            .env("MANNA_SESSION_ID", ACTOR)
            .env("MANNA_SESSION_TOKEN", TOKEN)
            .env("MANNA_OPERATOR", "0")
            .current_dir(&self.board);
        command
    }

    fn setup(&self, args: &[&str]) -> Value {
        reply(&success(
            self.command(Path::new(env!("CARGO_BIN_EXE_manna-core")))
                .args(args)
                .output()
                .unwrap(),
        ))
    }

    fn new() -> Self {
        // Avoid /tmp's symlink and canonicalize every component for the
        // production credential reader's reject_symlink_components check.
        let temp = tempfile::Builder::new()
            .prefix("manna-host-controller-")
            .tempdir_in("/private/var/tmp")
            .unwrap();
        let home = temp.path().canonicalize().unwrap();
        let board = home.join("board");
        fs::create_dir(&board).unwrap();
        let supervisor = home.join("holy-host-controller-link");
        let source = home.join("supervisor.c");
        fs::write(&source, SUPERVISOR).unwrap();
        success(
            Command::new("/usr/bin/cc")
                .args(["-Wall", "-Wextra", "-Werror"])
                .arg(&source)
                .arg("-o")
                .arg(&supervisor)
                .output()
                .unwrap(),
        );
        let credential = home
            .join("Library/Application Support/org.holyghostty.app/HolyGhostty/manna-actor.json");
        fs::create_dir_all(credential.parent().unwrap()).unwrap();
        fs::write(
            &credential,
            json!({"session_id": ACTOR, "token": TOKEN}).to_string(),
        )
        .unwrap();
        fs::set_permissions(&credential, fs::Permissions::from_mode(0o600)).unwrap();
        let fixture = Self {
            _temp: temp,
            home,
            board,
            supervisor,
            credential,
        };
        success(
            fixture
                .command(Path::new("/usr/bin/git"))
                .args(["init", "-q"])
                .output()
                .unwrap(),
        );
        fixture.setup(&["init"]);
        fixture
    }

    fn sign(&self, identifier: &str) {
        success(
            Command::new("/usr/bin/codesign")
                .args(["--force", "-s", "-", "--identifier", identifier])
                .arg(&self.supervisor)
                .output()
                .unwrap(),
        );
    }

    fn operator(&self, args: &[&str], expected: i32) -> Value {
        let receipt = self.home.join("exit-receipt");
        if receipt.exists() {
            fs::remove_file(&receipt).unwrap();
        }
        let output = success(
            self.command(&self.supervisor)
                .env("MANNA_OPERATOR", "holy-gui")
                .arg(&receipt)
                .arg(env!("CARGO_BIN_EXE_manna-core"))
                .args(args)
                .output()
                .unwrap(),
        );
        let receipt =
            fs::read_to_string(receipt).expect("supervisor must finish within 30 seconds");
        let fields: Vec<i32> = receipt
            .split_whitespace()
            .map(|field| field.parse().unwrap())
            .collect();
        assert_eq!(fields.len(), 3);
        assert!(fields[0] > 1);
        assert_eq!(
            fields[1], 1,
            "supervisor must actually be parented by launchd"
        );
        assert_eq!(
            fields[2],
            expected,
            "{args:?}: {}{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        assert!(!String::from_utf8_lossy(&output.stdout).contains(TOKEN));
        assert!(!String::from_utf8_lossy(&output.stderr).contains(TOKEN));
        reply(&output)
    }
}

#[test]
fn signed_launchd_controller_authenticates_but_wrong_identifier_fails_closed() {
    let fixture = Fixture::new();
    fixture.sign("org.holyghostty.host-controller");
    let identity = fixture.operator(&["identity", "--json"], 0);
    assert_eq!(identity["operator"], true);

    // A valid origin still needs the exact private credential.
    fs::set_permissions(&fixture.credential, fs::Permissions::from_mode(0o644)).unwrap();
    let refused = fixture.operator(&["identity", "--json"], 2);
    assert_eq!(refused["success"], false);
    assert!(refused.to_string().contains("credential does not match"));
    fs::set_permissions(&fixture.credential, fs::Permissions::from_mode(0o600)).unwrap();

    let item = fixture.setup(&["create", "disposable operator closure"]);
    let id = item["issue"]["id"].as_str().unwrap();
    let coord = Path::new(env!("CARGO_MANIFEST_DIR")).join("../agent-coord");
    let project = reply(&success(
        fixture
            .command(&coord)
            .args([
                "project",
                "migrate",
                "--operation",
                "fixture-cutover",
                "--json",
            ])
            .output()
            .unwrap(),
    ));
    let reader = fixture.home.join("reader");
    fs::write(&reader, "#!/bin/sh\nexit 0\n").unwrap();
    fs::set_permissions(&reader, fs::Permissions::from_mode(0o700)).unwrap();
    let request = fixture.home.join("reader-request.json");
    fs::write(
        &request,
        json!({
            "contract": "manna-teams/1",
            "board_id": project["project"]["board_id"],
            "authority_id": project["project"]["authority_id"],
            "operation_id": "fixture-reader",
            "expected_generation": 0,
            "host": "fixture-host",
            "program": reader,
            "sha256": format!("sha256:{:x}", Sha256::digest(fs::read(&reader).unwrap()))
        })
        .to_string(),
    )
    .unwrap();
    let reader_args = [
        "teams",
        "reader",
        "--request",
        request.to_str().unwrap(),
        "--json",
    ];
    assert_eq!(fixture.operator(&reader_args, 0)["success"], true);

    // Re-sign the very same helper, after its previous incarnation exited.
    // Both reads and writes must refuse before the disposable board changes.
    fixture.sign("com.example.untrusted");
    let rows = fs::read(fixture.board.join(".manna/issues.jsonl")).unwrap();
    let managed = fs::read(fixture.board.join(".manna/managed.json")).unwrap();
    for args in [&["identity", "--json"][..], &reader_args, &["done", id]] {
        let refused = fixture.operator(args, 2);
        assert_eq!(refused["success"], false);
        assert_ne!(refused["operator"], true);
        assert!(refused
            .to_string()
            .contains("does not satisfy the code requirement"));
    }
    assert_eq!(
        fs::read(fixture.board.join(".manna/issues.jsonl")).unwrap(),
        rows
    );
    assert_eq!(
        fs::read(fixture.board.join(".manna/managed.json")).unwrap(),
        managed
    );

    fixture.sign("org.holyghostty.host-controller");
    let done = fixture.operator(&["done", id], 0);
    assert_eq!(done["success"], true);
    assert_eq!(done["issue"]["status"], "done");
    assert_eq!(done["authority"], "operator");
}

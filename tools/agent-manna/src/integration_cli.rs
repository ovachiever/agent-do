//! Review decisions stay in managed acceptances. MI owns candidates, receipts
//! and recovery; this module owns the short authority/approval/ref boundary.
use super::*;
use manna_core::managed::{IntegrationApproval, ManagedFile};
use manna_core::teams::{self, Claim, FinalFence};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::process::Command;

pub const CONTRACT: &str = "manna-integration/1";

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub contract: String,
    pub action: String,
    pub item: String,
    pub attempt: u32,
    pub submission: String,
    pub source_sha: String,
    pub claim: Claim,
    pub target: String,
    pub policy_digest: String,
    pub base_sha: String,
    pub candidate_sha: String,
    #[serde(default)]
    pub approval: Option<String>,
    #[serde(default)]
    pub decision: Option<responsibility::DecisionFence>,
    #[serde(default)]
    pub team_fence: Option<FinalFence>,
    #[serde(default)]
    pub entry: Option<String>,
    #[serde(default)]
    pub evidence: Option<String>,
}

fn output(args: &[&str], cwd: Option<&Path>) -> Result<Vec<u8>, String> {
    let mut cmd = Command::new("git");
    cmd.args(args);
    if let Some(path) = cwd {
        cmd.current_dir(path);
    }
    let out = cmd.output().map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!(
            "git refused: {}",
            String::from_utf8_lossy(&out.stderr)
        ));
    }
    Ok(out.stdout)
}

fn git_text(args: &[&str]) -> Result<String, String> {
    String::from_utf8(output(args, None)?)
        .map(|v| v.trim().to_string())
        .map_err(|e| e.to_string())
}

fn common() -> Result<PathBuf, String> {
    Ok(PathBuf::from(git_text(&[
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
    ])?))
}

/// Byte-exact path/mode/old-blob/new-blob transitions. No rename heuristic,
/// whitespace normalization, textconv, external diff or patch-id equivalence.
pub fn content_digest(base: &str, candidate: &str) -> Result<String, String> {
    let bytes = output(
        &[
            "diff-tree",
            "-r",
            "--raw",
            "-z",
            "--no-commit-id",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--abbrev=64",
            base,
            candidate,
            "--",
        ],
        None,
    )?;
    Ok(format!("sha256:{:x}", Sha256::digest(bytes)))
}

#[derive(Debug)]
pub struct Policy {
    pub digest: String,
    pub review: String,
    pub target: String,
    pub checks: Vec<String>,
}

pub fn policy() -> Result<Policy, String> {
    let path = common()?.join("config");
    let text = git_text(&[
        "config",
        "--file",
        path.to_str().ok_or("invalid config path")?,
        "--get-regexp",
        "^agent-do\\.integration\\.",
    ])?;
    let mut pairs = Vec::new();
    let mut values = std::collections::BTreeMap::<String, Vec<String>>::new();
    for line in text.lines() {
        let (key, value) = line.split_once(' ').unwrap_or((line, ""));
        let key = key
            .strip_prefix("agent-do.integration.")
            .ok_or("config_invalid")?;
        if ![
            "enabled",
            "target",
            "review-policy",
            "check",
            "authorized-by",
            "authorized-at",
            "enabled-by",
            "board-id",
            "workspace-root",
            "candidate-path",
            "disabled-reason",
            "disabled-at",
            "disabled-by",
        ]
        .contains(&key)
        {
            return Err(format!("config_invalid: unknown integration key {key}"));
        }
        pairs.push((key.to_string(), value.to_string()));
        values.entry(key.into()).or_default().push(value.into());
    }
    let one = |key: &str| -> Result<String, String> {
        let vals = values
            .get(key)
            .ok_or_else(|| format!("config_invalid: missing {key}"))?;
        if vals.len() != 1 {
            return Err(format!("config_invalid: duplicate {key}"));
        }
        Ok(vals[0].clone())
    };
    if !["true", "yes", "on", "1"].contains(&one("enabled")?.to_lowercase().as_str()) {
        return Err("config_disabled: integration is not enabled".into());
    }
    if one("authorized-by")?.trim().is_empty() {
        return Err("config_invalid: authority absent".into());
    }
    let checks = values
        .get("check")
        .cloned()
        .filter(|v| !v.is_empty())
        .ok_or("config_invalid: checks absent")?;
    let target = format!("refs/heads/{}", one("target")?);
    let review = if values.contains_key("review-policy") {
        one("review-policy")?
    } else {
        "checks-first".into()
    };
    if !["checks-first", "review-and-checks"].contains(&review.as_str()) {
        return Err("config_invalid: review policy".into());
    }
    pairs.sort();
    let material = pairs
        .iter()
        .map(|(k, v)| format!("{k}={v}"))
        .collect::<Vec<_>>()
        .join("\n");
    Ok(Policy {
        digest: format!("sha256:{:x}", Sha256::digest(material.as_bytes())),
        review,
        target,
        checks,
    })
}

/// Git's own config lock excludes even ordinary `git config` writers during
/// the final effect. Kernel lock + recognizable marker lets recovery retire
/// only our own abandoned guard, never a Git writer's lock.
pub struct PolicyGuard {
    path: PathBuf,
    file: std::fs::File,
}
impl PolicyGuard {
    pub fn acquire() -> Result<Self, String> {
        use fs2::FileExt;
        use std::io::Write;
        use std::os::unix::fs::MetadataExt;
        let path = common()?.join("config.lock");
        let marker = b"agent-do integration policy guard\n";
        for _ in 0..2 {
            match std::fs::OpenOptions::new()
                .read(true)
                .write(true)
                .create_new(true)
                .open(&path)
            {
                Ok(mut file) => {
                    file.lock_exclusive().map_err(|e| e.to_string())?;
                    file.write_all(marker).map_err(|e| e.to_string())?;
                    file.sync_all().map_err(|e| e.to_string())?;
                    return Ok(Self { path, file });
                }
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                    if path.is_symlink() {
                        return Err("config_busy: symlinked Git config lock".into());
                    }
                    let file = std::fs::OpenOptions::new()
                        .read(true)
                        .write(true)
                        .open(&path)
                        .map_err(|e| e.to_string())?;
                    file.try_lock_exclusive()
                        .map_err(|_| "config_busy: policy writer active")?;
                    if std::fs::read(&path).map_err(|e| e.to_string())? != marker
                        || file.metadata().map_err(|e| e.to_string())?.ino()
                            != std::fs::metadata(&path).map_err(|e| e.to_string())?.ino()
                    {
                        return Err(
                            "config_busy: existing Git config lock is not an abandoned MI guard"
                                .into(),
                        );
                    }
                    std::fs::remove_file(&path).map_err(|e| e.to_string())?;
                }
                Err(e) => return Err(e.to_string()),
            }
        }
        Err("config_busy: policy lock contended".into())
    }
}
impl Drop for PolicyGuard {
    fn drop(&mut self) {
        use std::os::unix::fs::MetadataExt;
        if self.file.metadata().ok().map(|m| m.ino())
            == std::fs::metadata(&self.path).ok().map(|m| m.ino())
        {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

fn valid_sha(s: &str) -> bool {
    [40, 64].contains(&s.len()) && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn binding(req: &Request, issue: &Issue, managed: &ManagedFile) -> Result<(), String> {
    if req.contract != CONTRACT
        || req.item != issue.id
        || !req.target.starts_with("refs/heads/")
        || ![&req.source_sha, &req.base_sha, &req.candidate_sha]
            .iter()
            .all(|s| valid_sha(s))
    {
        return Err("invalid_request: exact integration binding required".into());
    }
    if issue.status != IssueStatus::InProgress {
        return Err("item_closed: no current in-progress claim".into());
    }
    if Claim::of(issue, managed)? != req.claim || req.claim.attempt != req.attempt {
        return Err("claim_changed: exact claim, attempt and work order required".into());
    }
    if let Some(r) = managed.items.get(&req.item) {
        if r.release_interrupted(issue) {
            return Err("claim_changed: release incomplete".into());
        }
        let s = r
            .current_submission()
            .ok_or("stale_submission: no current submission")?;
        if s.key() != req.submission
            || s.revision.as_deref() != Some(&req.source_sha)
            || s.status != "submitted"
        {
            return Err("stale_submission: submission, revision or correction changed".into());
        }
    }
    Ok(())
}

pub fn team_fence(managed: &ManagedFile, item: &str) -> Result<Option<FinalFence>, String> {
    let Some(state) = &managed.teams else {
        return Ok(None);
    };
    let mut found = None;
    for a in state.assignments.values() {
        if let Some(ad) = a.admissions.get(item) {
            if found.is_some() {
                return Err("assignment_conflict: multiple admissions".into());
            }
            found = Some(teams::final_fence(state, a, ad)?);
        } else if a.selected_orders.contains_key(item) {
            return Err("admission_missing: assigned work has not started through Teams".into());
        }
    }
    Ok(found)
}

fn approval<'a>(
    req: &Request,
    managed: &'a ManagedFile,
    digest: &str,
) -> Result<&'a Acceptance, String> {
    let r = managed
        .items
        .get(&req.item)
        .ok_or("review_required: configure managed closure before reviewed integration")?;
    let matching = r
        .acceptances
        .iter()
        .rev()
        .filter(|a| a.attempt == req.attempt && a.submission == req.submission);
    let mut reason = "review_required: independent approval of this submission is missing";
    for a in matching {
        let Some(i) = &a.integration else {
            continue;
        };
        if req.approval.as_ref().is_some_and(|id| id != &i.id) {
            continue;
        }
        if i.invalidated.is_some() {
            reason = "approval_stale: submission superseded";
            continue;
        }
        if i.revoked.is_some() {
            reason = "approval_revoked: review again";
            continue;
        }
        if i.source_sha != req.source_sha
            || i.claim != req.claim
            || i.target != req.target
            || i.policy_digest != req.policy_digest
        {
            reason = "approval_stale: content, claim, work order, target or policy changed";
            continue;
        }
        if i.content_digest != digest {
            reason =
                "review_content_changed: candidate changes differ from approved blob transitions";
            continue;
        }
        let reviewer = a
            .reviewer
            .as_ref()
            .ok_or("approval_stale: reviewer appointment absent")?;
        if reviewer.work != req.item
            || reviewer.principal.proof == req.claim.worker.proof
            || a.by == req.claim.worker.session
        {
            return Err(
                "independent_review_required: author cannot approve its own changes".into(),
            );
        }
        return Ok(a);
    }
    Err(reason.into())
}

/// Caller holds board -> project -> Coord (when assigned) -> Git config.
/// Historical reviewer authority is deliberately NOT re-resolved on transfer.
pub fn verify(
    req: &Request,
    issue: &Issue,
    managed: &ManagedFile,
    grants: &GrantFile,
    require_approval: bool,
) -> Result<Value, String> {
    binding(req, issue, managed)?;
    let policy = policy()?;
    if policy.digest != req.policy_digest || policy.target != req.target {
        return Err("config_changed: policy or target changed".into());
    }
    let team = team_fence(managed, &req.item)?;
    if let (Some(state), Some(fence)) = (&managed.teams, &team) {
        let issues = open_board().load_issues().map_err(|e| e.to_string())?;
        teams::verify_final(state, managed, &issues, fence)?;
    }
    let supervised = responsibility::resolve(grants, issue)
        .is_some_and(|a| a.mode == responsibility::Mode::Lead);
    if supervised && policy.review != "review-and-checks" {
        return Err(
            "review_policy_required: supervised integration requires review-and-checks".into(),
        );
    }
    output(
        &[
            "merge-base",
            "--is-ancestor",
            &req.source_sha,
            &req.candidate_sha,
        ],
        None,
    )
    .map_err(|_| "review_content_changed: candidate does not contain submission")?;
    let digest = content_digest(&req.base_sha, &req.candidate_sha)?;
    let needed = policy.review == "review-and-checks";
    let verdict = if needed {
        approval(req, managed, &digest).map(Some)
    } else {
        Ok(None)
    };
    let (approval, blocker) = match verdict {
        Ok(a) => (a, None),
        Err(e) if !require_approval => (None, Some(e)),
        Err(e) => return Err(e),
    };
    Ok(
        json!({"contract": CONTRACT, "review_policy": policy.review, "approval": approval,
        "blocker": blocker, "content_digest": digest, "team_fence": team,
        "board_id": managed.teams.as_ref().map(|t| &t.board_id),
        "authority_id": managed.teams.as_ref().map(|t| &t.authority_id)}),
    )
}

/// A direct final-effect caller must present the MI intent and successful
/// exact-candidate receipts, not merely a hash and a claimed test result.
pub fn validate_receipt(req: &Request) -> Result<(), String> {
    let path = common()?.join("agent-do/integration/intent.json");
    let intent: Value = serde_json::from_slice(
        &std::fs::read(path).map_err(|e| format!("validation_missing: {e}"))?,
    )
    .map_err(|e| e.to_string())?;
    let policy = policy()?;
    if req.entry.is_none()
        || intent["entry"] != json!(req.entry)
        || intent["item"] != req.item
        || intent["candidate"] != req.candidate_sha
        || intent["base"] != req.base_sha
        || intent["source_sha"] != req.source_sha
        || intent["submission_id"] != req.submission
        || intent["attempt"] != req.attempt
        || intent["config_digest"] != req.policy_digest
        || format!("refs/heads/{}", intent["target"].as_str().unwrap_or("")) != req.target
        || intent["gate"] != json!(req)
        || intent["candidate_integrity"]["ok"] != true
    {
        return Err("validation_missing: intent does not bind this exact checked candidate".into());
    }
    let checks = intent["checks"]
        .as_array()
        .ok_or("validation_missing: checks absent")?;
    if checks.len() != policy.checks.len()
        || checks
            .iter()
            .zip(&policy.checks)
            .any(|(c, cmd)| c["ok"] != true || c["exit"] != 0 || c["command"] != *cmd)
    {
        return Err("validation_missing: required candidate checks did not succeed".into());
    }
    let path = Path::new(
        intent["candidate_path"]
            .as_str()
            .ok_or("validation_missing: candidate path absent")?,
    );
    let head = output(&["rev-parse", "--verify", "HEAD"], Some(path))?;
    if String::from_utf8_lossy(&head).trim() != req.candidate_sha
        || Command::new("git")
            .args(["symbolic-ref", "-q", "HEAD"])
            .current_dir(path)
            .output()
            .map_err(|e| e.to_string())?
            .status
            .success()
        || output(&["diff", "--quiet", &req.candidate_sha, "--"], Some(path)).is_err()
        || output(
            &["diff", "--cached", "--quiet", &req.candidate_sha, "--"],
            Some(path),
        )
        .is_err()
    {
        return Err("candidate_changed: checked worktree no longer equals candidate".into());
    }
    Ok(())
}

/// A native prepared transaction pins the expected old ref before touching
/// its checked-out tree. EOF without commit aborts the transaction in Git.
struct RefTransaction {
    child: std::process::Child,
    input: Option<std::process::ChildStdin>,
    output: std::io::BufReader<std::process::ChildStdout>,
}
impl RefTransaction {
    fn begin(req: &Request) -> Result<Self, String> {
        use std::process::Stdio;
        let mut child = Command::new("git")
            .args([
                "update-ref",
                "--no-deref",
                "--stdin",
                "-m",
                &format!(
                    "integrate {} {}",
                    req.item,
                    req.entry.as_deref().unwrap_or("")
                ),
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
        let input = child.stdin.take();
        let output = std::io::BufReader::new(child.stdout.take().ok_or("ref output absent")?);
        let mut tx = Self {
            child,
            input,
            output,
        };
        tx.send("start\n", "start: ok")?;
        tx.send(
            &format!(
                "update {} {} {}\nprepare\n",
                req.target, req.candidate_sha, req.base_sha
            ),
            "prepare: ok",
        )?;
        Ok(tx)
    }

    fn send(&mut self, command: &str, expected: &str) -> Result<(), String> {
        use std::io::{BufRead, Read, Write};
        let input = self.input.as_mut().ok_or("ref input closed")?;
        input
            .write_all(command.as_bytes())
            .and_then(|_| input.flush())
            .map_err(|e| e.to_string())?;
        let mut line = String::new();
        self.output
            .read_line(&mut line)
            .map_err(|e| e.to_string())?;
        if line.trim() != expected {
            let mut error = String::new();
            if let Some(stderr) = self.child.stderr.as_mut() {
                let _ = stderr.read_to_string(&mut error);
            }
            return Err(format!(
                "ref transaction refused: {} {}",
                line.trim(),
                error.trim()
            ));
        }
        Ok(())
    }
}
impl Drop for RefTransaction {
    fn drop(&mut self) {
        // Own child only. Closing stdin tells Git to abort any uncommitted
        // prepared transaction and release its locks; always reap the child.
        drop(self.input.take());
        let _ = self.child.wait();
    }
}

fn note_checkout_transition(req: &Request, holder: &Path) -> Result<(), String> {
    use std::io::Write;
    let path = common()?.join("agent-do/integration/intent.json");
    let mut intent: Value =
        serde_json::from_slice(&std::fs::read(&path).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
    if intent["gate"] != json!(req) {
        return Err("validation_missing: landing intent changed".into());
    }
    intent["checkout_transition"] =
        json!({"holder": holder, "base": req.base_sha, "candidate": req.candidate_sha});
    let pending = path.with_extension(format!("{}.tmp", std::process::id()));
    let mut file = std::fs::File::create(&pending).map_err(|e| e.to_string())?;
    file.write_all(&serde_json::to_vec_pretty(&intent).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    file.sync_all().map_err(|e| e.to_string())?;
    std::fs::rename(pending, path).map_err(|e| e.to_string())
}

pub fn advance(req: &Request) -> Result<String, String> {
    if git_text(&["rev-parse", "--verify", &req.target])? != req.base_sha {
        return Err("target_changed: rebuild candidate".into());
    }
    let trees = git_text(&["worktree", "list", "--porcelain"])?;
    let mut path = None;
    let mut holder = None;
    for line in trees.lines() {
        if let Some(p) = line.strip_prefix("worktree ") {
            path = Some(PathBuf::from(p));
        }
        if line == format!("branch {}", req.target) {
            holder = path.clone();
        }
    }
    let mut transaction = RefTransaction::begin(req).map_err(|error| {
        if git_text(&["rev-parse", "--verify", &req.target])
            .ok()
            .as_deref()
            != Some(&req.base_sha)
        {
            format!("target_changed: {error}")
        } else {
            format!("target_checkout_busy: {error}")
        }
    })?;
    if let Some(holder) = holder {
        // Keep Git's two-tree overwrite guard and unrelated dirty files, with
        // the target now locked at the exact validated old SHA. No stash/reset.
        for operation in [
            "MERGE_HEAD",
            "CHERRY_PICK_HEAD",
            "REVERT_HEAD",
            "rebase-merge",
            "rebase-apply",
            "sequencer",
        ] {
            let path = output(&["rev-parse", "--git-path", operation], Some(&holder))?;
            let path = PathBuf::from(String::from_utf8_lossy(&path).trim());
            if (if path.is_absolute() {
                path
            } else {
                holder.join(path)
            })
            .exists()
            {
                return Err(format!("target_checkout_busy: {operation} in progress"));
            }
        }
        note_checkout_transition(req, &holder)?;
        output(
            &["read-tree", "-u", "-m", &req.base_sha, &req.candidate_sha],
            Some(&holder),
        )
        .map_err(|e| format!("target_checkout_busy: {e}"))?;
        fault("after_integration_checkout");
        transaction.send("commit\n", "commit: ok")?;
        Ok(format!(
            "prepared git update-ref compare-and-swap with guarded checkout at {}",
            holder.display()
        ))
    } else {
        transaction.send("commit\n", "commit: ok")?;
        Ok("prepared git update-ref compare-and-swap".into())
    }
}

fn execute(req: Request, session: &SessionIdentity) -> Result<Value, String> {
    let board = open_board();
    let store = managed_store();
    let issues = board.load_issues().map_err(|e| e.to_string())?;
    let issue = teams::item(&issues, &req.item)?;
    let grants = store.load_grants()?;
    if req.action == "review" || req.action == "revoke" {
        let verb = if req.action == "review" {
            "integration review"
        } else {
            "integration revoke"
        };
        let initial = Authority::for_capability(session, issue, &grants, Capability::Review);
        let expected = req.decision.as_ref().unwrap_or(&initial.decision);
        let evidence = req
            .evidence
            .as_deref()
            .filter(|e| !e.trim().is_empty())
            .ok_or("invalid_request: review evidence or revocation reason required")?;
        let (record, _, _) = coordinator_mutation(
            &board,
            &store,
            &req.item,
            session,
            verb,
            expected,
            |issue, record, authority| {
                let _policy = PolicyGuard::acquire()?;
                let managed = store.load_managed()?;
                binding(&req, issue, &managed)?;
                if req.action == "revoke" {
                    let id = req
                        .approval
                        .as_ref()
                        .ok_or("invalid_request: approval id required")?;
                    let a = record
                        .acceptances
                        .iter_mut()
                        .filter_map(|a| a.integration.as_mut())
                        .find(|a| &a.id == id)
                        .ok_or("approval_missing")?;
                    a.revoked = Some(Revocation {
                        at: Utc::now(),
                        by: session.id().into(),
                        reason: evidence.into(),
                    });
                } else {
                    if session.proof() == req.claim.worker.proof
                        || session.id() == req.claim.worker.session
                    {
                        return Err(
                            "independent_review_required: author cannot approve its own submission"
                                .into(),
                        );
                    }
                    let p = policy()?;
                    if p.digest != req.policy_digest
                        || p.target != req.target
                        || p.review != "review-and-checks"
                    {
                        return Err(
                            "config_changed: exact review-and-checks policy required".into()
                        );
                    }
                    output(
                        &[
                            "merge-base",
                            "--is-ancestor",
                            &req.source_sha,
                            &req.candidate_sha,
                        ],
                        None,
                    )
                    .map_err(|_| "review_content_changed: candidate does not contain submission")?;
                    output(
                        &[
                            "merge-base",
                            "--is-ancestor",
                            &req.base_sha,
                            &req.candidate_sha,
                        ],
                        None,
                    )
                    .map_err(|_| "review_content_changed: reviewed base is not an ancestor")?;
                    let at = Utc::now();
                    let approval = IntegrationApproval {
                        id: transaction_id(&req.item, "integration_review", &at, session.id()),
                        source_sha: req.source_sha.clone(),
                        base_sha: req.base_sha.clone(),
                        reviewed_sha: req.candidate_sha.clone(),
                        content_digest: content_digest(&req.base_sha, &req.candidate_sha)?,
                        target: req.target.clone(),
                        policy_digest: req.policy_digest.clone(),
                        claim: req.claim.clone(),
                        grant: authority.grant.clone(),
                        revoked: None,
                        invalidated: None,
                    };
                    record.acceptances.push(Acceptance {
                        integration: Some(approval),
                        check: "integration".into(),
                        attempt: req.attempt,
                        submission: req.submission.clone(),
                        target_sha: req.base_sha.clone(),
                        by: session.id().into(),
                        authority: authority.level.clone(),
                        at,
                        evidence: evidence.into(),
                        reviewer: Some(authority.decision.clone()),
                    });
                }
                let changed = record.acceptances.iter().rev().find(|a| {
                    a.integration.as_ref().is_some_and(|i| {
                        req.action == "review" || req.approval.as_ref() == Some(&i.id)
                    })
                });
                Ok(lifecycle_event(
                    verb,
                    &req.item,
                    session,
                    &authority.level,
                    Some(req.attempt),
                    None,
                    Some(evidence),
                    Some(json!({"submission": req.submission, "approval": changed})),
                ))
            },
        )
        .map_err(|e| e.to_string())?;
        let warning = teams_cli::route_work_if_enabled(&store);
        return Ok(
            json!({"contract": CONTRACT, "managed": record, "warning": warning, "accepted": false}),
        );
    }
    if req.action == "land" {
        if let Some(fence) = &req.team_fence {
            let managed = store.load_managed()?;
            let state = managed.teams.as_ref().ok_or("assignment_missing")?;
            return teams_cli::integration_effect(
                &state.board_id,
                &state.authority_id,
                fence.clone(),
                req,
                session,
            );
        }
    } else if req.action != "inspect" {
        return Err("invalid_request: unknown integration action".into());
    }
    pause_before_lock();
    board
        .with_board_lock(|| {
            let run = || -> Result<Value, String> {
                let _project = lead_cli::lock_recorded_authority(&store)?;
                if let Some(e) = store.incomplete_transaction(&req.item)? {
                    return Err(e);
                }
                let issues = board.load_issues().map_err(|e| e.to_string())?;
                let issue = teams::item(&issues, &req.item)?;
                teams::verify_order(&crate::board_root(), issue, &issues)?;
                let managed = store.load_managed()?;
                let grants = store.load_grants()?;
                let authority =
                    Authority::for_capability(session, issue, &grants, Capability::Integrate);
                let _policy = if req.action == "land" {
                    Some(PolicyGuard::acquire()?)
                } else {
                    None
                };
                let mut view = verify(&req, issue, &managed, &grants, req.action == "land")?;
                view["decision"] = json!(authority.decision);
                if req.action == "land" {
                    if view["team_fence"] != Value::Null {
                        return Err("stale_assignment: team gate required".into());
                    }
                    // Existing checks-first independent workflows do not gain a
                    // coordinator requirement. Reviewed work requires Integrate.
                    if view["review_policy"] == "review-and-checks" {
                        responsibility::check_fence(
                            req.decision
                                .as_ref()
                                .ok_or("missing_authority: decision fence required")?,
                            &authority.decision,
                        )?;
                        if !authority.coordinates() {
                            return Err("missing_authority: integration grant required".into());
                        }
                    }
                    validate_receipt(&req)?;
                    view["via"] = json!(advance(&req)?);
                    view["accepted"] = json!(false);
                }
                Ok(view)
            };
            run().map_err(MannaError::MutationRejected)
        })
        .map_err(|e| e.to_string())
}

pub fn command(path: PathBuf, json_output: bool) -> ! {
    let result = (|| {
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
        let req = serde_json::from_str(&text).map_err(|e| format!("invalid_request: {e}"))?;
        execute(req, &require_session_identity())
    })();
    match result {
        Ok(value) => emit(value, json_output),
        Err(e) => fail(&e, EXIT_NEEDS_AUTHORIZATION, json_output),
    }
}

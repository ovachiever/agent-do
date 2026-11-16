//! Host-bound runtime sessions: which agent runtime a process runs under, and
//! the native conversation that runtime's own hook bound to it.
//!
//! Claude Code and Codex hand every tool shell one opaque session id through
//! the environment, and Manna derives its proof from that. The Antigravity CLI
//! (`agy`) does not: its conversation id reaches agent-do only on the stdin of
//! the hooks it runs (`conversationId`, documented at
//! https://antigravity.google/docs/hooks/). So for Antigravity the identity is
//! bound to the process, not carried in the environment:
//!
//! 1. the Antigravity hook hands its payload to `manna identity --bind-hook
//!    antigravity`, which records `conversationId` against the `agy` process
//!    found among its own ancestors, keyed by pid and start time;
//! 2. every later Manna call walks its ancestry the same way. When the nearest
//!    agent runtime above it is `agy`, the bound conversation is the session,
//!    and nothing inherited through the environment is consulted. A launching
//!    Claude or Codex session's variables therefore never name the actor, and
//!    neither does a terminal on stdin.
//!
//! A different `agy` process has a different pid or start time, so a recycled
//! pane or pid finds no binding and fails closed until its own hook runs. A
//! resumed conversation (`agy --conversation <id>`) is a new process whose
//! hook binds the same conversation id, which derives the same proof.
//!
//! The binding is a same-user file under `$AGENT_DO_HOME/manna/host-sessions`.
//! Like the machine-local key beside it, it prevents inheritance and confusion
//! between sessions; it is not a defense against a hostile process running as
//! the same user.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use chrono::{SecondsFormat, Utc};
use serde::{Deserialize, Serialize};

use crate::workflow::{reject_symlink_components, resolve_missing_leaf, sync_parent};

/// The Antigravity CLI as a Manna and coord runtime name.
pub const ANTIGRAVITY: &str = "antigravity";

/// The hook payload field that names the conversation
/// (https://antigravity.google/docs/hooks/, "Common input fields").
pub const ANTIGRAVITY_CONVERSATION_FIELD: &str = "conversationId";

/// Optional payload field naming the event (Antigravity CLI 1.5.4 changelog).
const ANTIGRAVITY_EVENT_FIELD: &str = "hookEventName";

/// A variable `agy` sets in the environment of every hook and every command
/// it runs (observed with agy 1.5.9 on 2026-11-16 in both). It is never read
/// as an identity: a command line can set it to anything. It is read as a
/// marker only, for the one case the ancestry cannot settle. Inside agy's
/// terminal sandbox `ps` is not permitted on macOS and host processes are
/// hidden on Linux, so a shell that carries this marker and cannot be shown to
/// run under a known runtime holds no identity at all, rather than the
/// environment's or the terminal's.
pub const ANTIGRAVITY_MARKER_ENV: &str = "ANTIGRAVITY_CONVERSATION_ID";

const BINDING_VERSION: u32 = 1;

/// Executable names the ancestry walk recognizes, and the runtime each is.
/// `claude` and `codex` are listed so the *nearest* runtime decides: an `agy`
/// started inside a Claude session is Antigravity, and a Claude session
/// started inside `agy` is Claude.
const RUNTIME_EXECUTABLES: [(&str, &str); 3] = [
    ("claude", "claude"),
    ("codex", "codex"),
    ("agy", ANTIGRAVITY),
];

/// Runtimes whose session is bound to the runtime process by its hook. The
/// others keep riding the environment exactly as before.
pub fn is_host_bound_runtime(runtime: &str) -> bool {
    runtime == ANTIGRAVITY
}

/// One row of the process table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProcessRow {
    pub pid: u32,
    pub ppid: u32,
    /// Start time as `ps` prints it under a fixed locale and time zone, with
    /// runs of whitespace collapsed. Compared for equality only.
    pub start: String,
    /// Executable base name, lower-cased, without a login-shell dash.
    pub name: String,
}

/// A snapshot of every process: enough to walk an ancestry and to tell one
/// incarnation of a pid from the next.
#[derive(Debug, Clone, Default)]
pub struct ProcessTable {
    rows: HashMap<u32, ProcessRow>,
}

/// The agent runtime process a caller hangs off.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HostRuntime {
    pub runtime: &'static str,
    pub pid: u32,
    pub start: String,
}

fn runtime_for_executable(name: &str) -> Option<&'static str> {
    RUNTIME_EXECUTABLES
        .iter()
        .find(|(executable, _)| *executable == name)
        .map(|(_, runtime)| *runtime)
}

fn executable_name(command: &str) -> String {
    let base = command.rsplit('/').next().unwrap_or(command);
    base.trim_start_matches('-').to_ascii_lowercase()
}

/// One `ps` call. `lstart` is formatted with the caller's locale and time
/// zone, and the start time is an equality key written by one process and
/// read by another, so both are pinned instead of inherited.
///
/// `Ok(None)` is a process that does not exist; `Err` is a `ps` that could
/// not run or answer at all (a sandbox that does not permit it).
fn ps_rows(selector: &[&str]) -> Result<Option<String>, String> {
    let mut failure = "no ps executable found".to_string();
    for program in ["/bin/ps", "/usr/bin/ps", "ps"] {
        let result = Command::new(program)
            .args(selector)
            .args(["-o", "pid=,ppid=,lstart=,comm="])
            .env("LC_ALL", "C")
            .env("LANG", "C")
            .env("TZ", "UTC")
            .stdin(Stdio::null())
            .stderr(Stdio::piped())
            .output();
        match result {
            Ok(output) if output.status.success() => {
                return Ok(Some(String::from_utf8_lossy(&output.stdout).into_owned()));
            }
            // `ps -p <pid>` exits 1 with nothing to say when no such process
            // exists. Anything it does say on stderr is a real failure.
            Ok(output) if output.stderr.iter().all(u8::is_ascii_whitespace) => return Ok(None),
            Ok(output) => {
                failure = format!(
                    "{} exited {}: {}",
                    program,
                    output.status,
                    String::from_utf8_lossy(&output.stderr).trim()
                );
            }
            Err(error) => failure = format!("{}: {}", program, error),
        }
    }
    Err(failure)
}

/// Split off the next whitespace-delimited token, returning it and the rest.
fn next_token(text: &str) -> Option<(&str, &str)> {
    let text = text.trim_start();
    if text.is_empty() {
        return None;
    }
    let end = text.find(char::is_whitespace).unwrap_or(text.len());
    Some((&text[..end], &text[end..]))
}

/// The `lstart` column is five tokens: weekday, month, day, time, year.
const LSTART_TOKENS: usize = 5;

impl ProcessTable {
    /// Every process. Used by tests; callers on a hot path want [`Self::ancestry`].
    pub fn snapshot() -> Result<Self, String> {
        Ok(Self::parse(&ps_rows(&["-ax"])?.unwrap_or_default()))
    }

    /// One process, by pid.
    fn query(pid: u32) -> Result<Option<ProcessRow>, String> {
        let Some(text) = ps_rows(&["-p", &pid.to_string()])? else {
            return Ok(None);
        };
        Ok(Self::parse(&text).rows.remove(&pid))
    }

    /// The rows from `pid` up to the nearest agent runtime, or to the root
    /// when there is none: one `ps` per ancestor instead of one over every
    /// process on the machine (measured 2026-11-16 with 1,655 processes: 3.5
    /// ms per ancestor against 70 ms for the whole table).
    pub fn ancestry(pid: u32) -> Result<Self, String> {
        let mut rows = HashMap::new();
        let mut cursor = pid;
        // Bounded by the chain: every step visits a pid not seen before.
        while cursor > 1 && !rows.contains_key(&cursor) {
            let Some(row) = Self::query(cursor)? else {
                break;
            };
            let parent = row.ppid;
            let is_runtime = cursor != pid && runtime_for_executable(&row.name).is_some();
            rows.insert(cursor, row);
            if is_runtime {
                break;
            }
            cursor = parent;
        }
        Ok(Self { rows })
    }

    pub fn parse(text: &str) -> Self {
        let mut rows = HashMap::new();
        for line in text.lines() {
            let Some((pid, rest)) = next_token(line) else {
                continue;
            };
            let Some((ppid, mut rest)) = next_token(rest) else {
                continue;
            };
            let (Ok(pid), Ok(ppid)) = (pid.parse::<u32>(), ppid.parse::<u32>()) else {
                continue;
            };
            let mut start = Vec::with_capacity(LSTART_TOKENS);
            for _ in 0..LSTART_TOKENS {
                let Some((token, after)) = next_token(rest) else {
                    break;
                };
                start.push(token);
                rest = after;
            }
            if start.len() != LSTART_TOKENS {
                continue;
            }
            let command = rest.trim();
            if command.is_empty() {
                continue;
            }
            rows.insert(
                pid,
                ProcessRow {
                    pid,
                    ppid,
                    start: start.join(" "),
                    name: executable_name(command),
                },
            );
        }
        Self { rows }
    }

    pub fn get(&self, pid: u32) -> Option<&ProcessRow> {
        self.rows.get(&pid)
    }

    pub fn is_empty(&self) -> bool {
        self.rows.is_empty()
    }

    /// The nearest ancestor of `from` that is an agent runtime. `from` itself
    /// never counts: a tool is not the runtime that runs it.
    pub fn nearest_runtime(&self, from: u32) -> Option<HostRuntime> {
        let mut seen = HashSet::new();
        let mut cursor = self.rows.get(&from)?.ppid;
        // Bounded by the table: every step visits a pid not seen before.
        while cursor > 1 && seen.insert(cursor) {
            let row = self.rows.get(&cursor)?;
            if let Some(runtime) = runtime_for_executable(&row.name) {
                return Some(HostRuntime {
                    runtime,
                    pid: row.pid,
                    start: row.start.clone(),
                });
            }
            cursor = row.ppid;
        }
        None
    }

    /// True while `pid` is the same incarnation that started at `start`.
    pub fn is_incarnation(&self, pid: u32, start: &str) -> bool {
        self.rows.get(&pid).is_some_and(|row| row.start == start)
    }
}

/// True while the live process `pid` is the incarnation that started at
/// `start`. A `ps` that cannot answer says nothing, which is not "gone".
fn incarnation_is_live(pid: u32, start: &str) -> Option<bool> {
    match ProcessTable::query(pid) {
        Ok(Some(row)) => Some(row.start == start),
        Ok(None) => Some(false),
        Err(_) => None,
    }
}

/// A conversation bound to one incarnation of a runtime process.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HostBinding {
    pub version: u32,
    pub runtime: String,
    pub pid: u32,
    pub pid_start: String,
    pub conversation: String,
    pub bound_at: String,
    /// The hook event that wrote the binding, when the payload named one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub event: Option<String>,
}

/// What the ancestry and the binding store say about this process.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HostSession {
    /// No host-bound runtime is the nearest runtime above this process (none
    /// at all, or Claude or Codex): the session rides the environment.
    Environment,
    /// The nearest runtime is host-bound and its hook bound a conversation.
    Bound {
        host: HostRuntime,
        binding: HostBinding,
    },
    /// The nearest runtime is host-bound and nothing usable is bound to this
    /// incarnation. Identity fails closed; `reason` says why.
    Unbound { host: HostRuntime, reason: String },
    /// The shell carries a host-bound runtime's marker, and no runtime could
    /// be found above it (the process table is unreadable, or shows none).
    /// Identity fails closed: neither the environment nor a terminal decides.
    Unverified {
        runtime: &'static str,
        reason: String,
    },
}

fn marker_present() -> bool {
    std::env::var(ANTIGRAVITY_MARKER_ENV).is_ok_and(|value| !value.trim().is_empty())
}

/// Antigravity conversation ids are UUIDs (hooks documentation: "The unique
/// UUID of the active agent conversation"). Anything else is refused, so a
/// display name or model label can never stand in for one.
pub fn is_conversation_id(value: &str) -> bool {
    const GROUPS: [usize; 5] = [8, 4, 4, 4, 12];
    let parts: Vec<&str> = value.split('-').collect();
    parts.len() == GROUPS.len()
        && parts.iter().zip(GROUPS).all(|(part, length)| {
            part.len() == length && part.bytes().all(|b| b.is_ascii_hexdigit())
        })
}

fn agent_do_home() -> Result<PathBuf, String> {
    std::env::var_os("AGENT_DO_HOME")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".agent-do")))
        .ok_or_else(|| {
            "cannot locate host session bindings without AGENT_DO_HOME or HOME".to_string()
        })
}

/// `$AGENT_DO_HOME/manna/host-sessions`, beside the session identity key.
pub fn host_sessions_dir() -> Result<PathBuf, String> {
    let dir = agent_do_home()?.join("manna").join("host-sessions");
    // Resolve the existing prefix first: the symlink refusal below is about
    // this store, not about `/tmp` or `/var` being aliases on macOS.
    let leaf = resolve_missing_leaf(dir.join("anchor"))?;
    leaf.parent()
        .map(Path::to_path_buf)
        .ok_or_else(|| "host session directory has no parent".to_string())
}

fn binding_path(dir: &Path, runtime: &str, pid: u32) -> PathBuf {
    dir.join(runtime).join(format!("{}.json", pid))
}

#[cfg(unix)]
fn private_to_owner(path: &Path) -> Result<bool, String> {
    use std::os::unix::fs::PermissionsExt;
    let mode = fs::metadata(path)
        .map_err(|error| format!("failed to inspect {}: {}", path.display(), error))?
        .permissions()
        .mode();
    Ok(mode & 0o077 == 0)
}

#[cfg(not(unix))]
fn private_to_owner(_path: &Path) -> Result<bool, String> {
    Ok(true)
}

#[cfg(unix)]
fn restrict(path: &Path, mode: u32) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(mode))
        .map_err(|error| format!("failed to protect {}: {}", path.display(), error))
}

#[cfg(not(unix))]
fn restrict(_path: &Path, _mode: u32) -> Result<(), String> {
    Ok(())
}

/// Read the binding for this incarnation of `host`. `Ok(None)` means nothing
/// was ever bound; `Err` means something is there and must not be trusted.
pub fn read_binding(dir: &Path, host: &HostRuntime) -> Result<Option<HostBinding>, String> {
    let path = binding_path(dir, host.runtime, host.pid);
    reject_symlink_components(&path, "host session binding")?;
    let metadata = match fs::symlink_metadata(&path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("failed to inspect {}: {}", path.display(), error)),
    };
    if !metadata.is_file() {
        return Err(format!(
            "host session binding is not a regular file: {}",
            path.display()
        ));
    }
    if !private_to_owner(&path)? {
        return Err(format!(
            "host session binding {} must not be readable by group or others",
            path.display()
        ));
    }
    let text = fs::read_to_string(&path)
        .map_err(|error| format!("failed to read {}: {}", path.display(), error))?;
    let binding: HostBinding = serde_json::from_str(&text)
        .map_err(|error| format!("invalid host session binding {}: {}", path.display(), error))?;
    if binding.version != BINDING_VERSION {
        return Err(format!(
            "unsupported host session binding version {} in {}",
            binding.version,
            path.display()
        ));
    }
    if binding.runtime != host.runtime || binding.pid != host.pid {
        return Err(format!(
            "host session binding {} names {} pid {}, not {} pid {}",
            path.display(),
            binding.runtime,
            binding.pid,
            host.runtime,
            host.pid
        ));
    }
    if binding.pid_start != host.start {
        // An earlier process that had this pid. Its conversation is not this
        // process's: the same answer as no binding at all.
        return Ok(None);
    }
    if !is_conversation_id(&binding.conversation) {
        return Err(format!(
            "host session binding {} carries a malformed conversation id",
            path.display()
        ));
    }
    Ok(Some(binding))
}

/// What a bind changed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BindOutcome {
    pub binding: HostBinding,
    /// False when this incarnation was already bound to this conversation.
    pub changed: bool,
    /// The conversation this incarnation was bound to before, when different.
    pub previous: Option<String>,
}

/// Bind `conversation` to this incarnation of `host`. The runtime's own hook
/// is the caller: it fires before the tool it gates, so the newest event is
/// the conversation the next tool call belongs to.
pub fn write_binding(
    dir: &Path,
    host: &HostRuntime,
    conversation: &str,
    event: Option<&str>,
) -> Result<BindOutcome, String> {
    if !is_conversation_id(conversation) {
        return Err(format!(
            "{} must be a conversation UUID; refusing to bind anything else",
            ANTIGRAVITY_CONVERSATION_FIELD
        ));
    }
    let existing = read_binding(dir, host).unwrap_or(None);
    if let Some(current) = &existing {
        if current.conversation == conversation {
            return Ok(BindOutcome {
                binding: current.clone(),
                changed: false,
                previous: None,
            });
        }
    }
    let runtime_dir = dir.join(host.runtime);
    reject_symlink_components(&runtime_dir, "host session directory")?;
    fs::create_dir_all(&runtime_dir)
        .map_err(|error| format!("failed to create {}: {}", runtime_dir.display(), error))?;
    restrict(dir, 0o700)?;
    restrict(&runtime_dir, 0o700)?;
    let binding = HostBinding {
        version: BINDING_VERSION,
        runtime: host.runtime.to_string(),
        pid: host.pid,
        pid_start: host.start.clone(),
        conversation: conversation.to_string(),
        bound_at: Utc::now().to_rfc3339_opts(SecondsFormat::Secs, true),
        event: event.map(str::to_string),
    };
    let mut body = serde_json::to_string_pretty(&binding)
        .map_err(|error| format!("failed to encode host session binding: {}", error))?;
    body.push('\n');
    let path = binding_path(dir, host.runtime, host.pid);
    write_private(&path, body.as_bytes())?;
    Ok(BindOutcome {
        binding,
        changed: true,
        previous: existing.map(|current| current.conversation),
    })
}

fn write_private(path: &Path, contents: &[u8]) -> Result<(), String> {
    use std::io::Write;
    let parent = path
        .parent()
        .ok_or_else(|| format!("path has no parent: {}", path.display()))?;
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or_else(|| format!("invalid file name: {}", path.display()))?;
    let temp = parent.join(format!(
        ".{}.{}.{}.tmp",
        name,
        std::process::id(),
        Utc::now().timestamp_nanos_opt().unwrap_or_default()
    ));
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        // Private from creation: the rename below never publishes a file that
        // was readable by anyone else, however briefly.
        options.mode(0o600);
    }
    let mut file = options
        .open(&temp)
        .map_err(|error| format!("failed to create {}: {}", temp.display(), error))?;
    if let Err(error) = file.write_all(contents).and_then(|_| file.sync_all()) {
        let _ = fs::remove_file(&temp);
        return Err(format!("failed to write {}: {}", temp.display(), error));
    }
    drop(file);
    if let Err(error) = fs::rename(&temp, path) {
        let _ = fs::remove_file(&temp);
        return Err(format!("failed to install {}: {}", path.display(), error));
    }
    sync_parent(path)
}

/// Drop bindings whose process incarnation is gone, as `gone` judges it.
/// Only incarnations positively known to be gone are touched, so a live
/// session never loses its binding here.
pub fn prune_bindings_where(dir: &Path, runtime: &str, gone: impl Fn(u32, &str) -> bool) {
    let Ok(entries) = fs::read_dir(dir.join(runtime)) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|ext| ext.to_str()) != Some("json") {
            continue;
        }
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        let Ok(binding) = serde_json::from_str::<HostBinding>(&text) else {
            continue;
        };
        if gone(binding.pid, &binding.pid_start) {
            let _ = fs::remove_file(&path);
        }
    }
}

/// Drop bindings of processes that have ended, asking `ps` about each one.
pub fn prune_bindings(dir: &Path, runtime: &str) {
    prune_bindings_where(dir, runtime, |pid, start| {
        incarnation_is_live(pid, start) == Some(false)
    });
}

/// Decide the host session from a process table and a binding directory.
/// `marker` is whether the caller's environment carries a host-bound
/// runtime's marker ([`ANTIGRAVITY_MARKER_ENV`]).
pub fn host_session_from(table: &ProcessTable, dir: &Path, pid: u32, marker: bool) -> HostSession {
    let Some(host) = table.nearest_runtime(pid) else {
        if marker {
            return HostSession::Unverified {
                runtime: ANTIGRAVITY,
                reason: "no agent runtime is visible among this process's ancestors".to_string(),
            };
        }
        return HostSession::Environment;
    };
    if !is_host_bound_runtime(host.runtime) {
        return HostSession::Environment;
    }
    match read_binding(dir, &host) {
        Ok(Some(binding)) => HostSession::Bound { host, binding },
        Ok(None) => HostSession::Unbound {
            reason: "no conversation is bound to this process".to_string(),
            host,
        },
        Err(reason) => HostSession::Unbound { host, reason },
    }
}

/// The host session of the calling process.
///
/// Without a host-bound runtime's marker in the environment, a process table
/// that cannot be read says nothing, and the environment path applies exactly
/// as it did before host-bound runtimes existed. With the marker, an
/// unreadable table is the terminal sandbox and nobody is identified.
pub fn resolve_host_session() -> HostSession {
    let marker = marker_present();
    let table = match ProcessTable::ancestry(std::process::id()) {
        Ok(table) => table,
        Err(reason) if marker => {
            return HostSession::Unverified {
                runtime: ANTIGRAVITY,
                reason: format!("the process table cannot be read ({})", reason),
            };
        }
        Err(_) => return HostSession::Environment,
    };
    let pid = std::process::id();
    match table.nearest_runtime(pid) {
        Some(host) if is_host_bound_runtime(host.runtime) => match host_sessions_dir() {
            Ok(dir) => host_session_from(&table, &dir, pid, marker),
            Err(reason) => HostSession::Unbound { host, reason },
        },
        // Claude or Codex is nearest: its own session, whatever an outer
        // agy left in the environment.
        Some(_) => HostSession::Environment,
        None => host_session_from(&table, Path::new(""), pid, marker),
    }
}

/// What refusing an unverified host session tells the reader to do.
pub fn unverified_message(reason: &str) -> String {
    format!(
        "this shell carries the Antigravity CLI's {} but cannot be shown to run under agy: {}. \
Inside agy's terminal sandbox the process table is not readable, so agent-do cannot tell which session this is and gives it none: \
neither a variable in the environment nor a terminal on stdin decides. Let agent-do run outside the sandbox \
(a `command(agent-do)` allow rule in Antigravity's permissions), or, if this is not an Antigravity shell at all, unset {}.",
        ANTIGRAVITY_MARKER_ENV, reason, ANTIGRAVITY_MARKER_ENV
    )
}

/// What refusing an unbound host session tells the reader to do.
pub fn unbound_message(host: &HostRuntime, reason: &str) -> String {
    format!(
        "this shell runs under the Antigravity CLI (agy pid {}), and no Antigravity conversation is bound to that process ({}). \
The agent-do Antigravity hook binds it from the conversationId agy passes to its hooks; install it with \
`./install.sh --antigravity`, register the one entry it names in ~/.gemini/config/hooks.json, then start or resume the conversation. \
Nothing inherited from a launching Claude or Codex session is used here, and a terminal on stdin does not make this the operator.",
        host.pid, reason
    )
}

/// Bind the conversation named by a runtime hook payload to the runtime
/// process above the caller.
pub fn bind_from_hook(runtime: &str, payload: &serde_json::Value) -> Result<BindOutcome, String> {
    if !is_host_bound_runtime(runtime) {
        return Err(format!(
            "{} sessions ride the environment; only {} binds through its hook",
            runtime, ANTIGRAVITY
        ));
    }
    let conversation = payload
        .get(ANTIGRAVITY_CONVERSATION_FIELD)
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .ok_or_else(|| {
            format!(
                "the hook payload carries no {}; nothing was bound",
                ANTIGRAVITY_CONVERSATION_FIELD
            )
        })?;
    let event = payload
        .get(ANTIGRAVITY_EVENT_FIELD)
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty());
    let table = ProcessTable::ancestry(std::process::id()).map_err(|error| {
        format!(
            "cannot read the process table to find the agy process: {}",
            error
        )
    })?;
    let host = table
        .nearest_runtime(std::process::id())
        .filter(|host| host.runtime == runtime)
        .ok_or_else(|| {
            "no agy process is the nearest agent runtime above this process; this is not an Antigravity CLI hook, and nothing was bound"
                .to_string()
        })?;
    let dir = host_sessions_dir()?;
    let outcome = write_binding(&dir, &host, conversation, event)?;
    if outcome.changed {
        // A new binding is when an earlier process's may have been left
        // behind; an unchanged one has nothing new to sweep after.
        prune_bindings(&dir, runtime);
    }
    Ok(outcome)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    const CONVERSATION: &str = "ec33ebf9-0cba-4100-8142-c61503f6c587";
    const OTHER: &str = "055a398f-db14-4c5f-abbb-1bf03f8120a7";

    fn table(text: &str) -> ProcessTable {
        ProcessTable::parse(text)
    }

    // A Claude session (pid 100) that launched agy (pid 200), which runs a
    // tool shell (300) and the tool (301). 400 is a tool of the Claude session.
    const NESTED: &str = "\
    1     0 Thu Nov 12 22:42:56 2026 /sbin/launchd
   50     1 Thu Nov 12 22:42:56 2026 tmux
  100    50 Mon Nov 16 09:11:52 2026 /opt/homebrew/bin/claude
  150   100 Mon Nov 16 09:12:00 2026 /bin/zsh
  200   150 Mon Nov 16 09:12:01 2026 /Users/someone/.local/bin/agy
  300   200 Mon Nov 16 09:12:05 2026 /bin/zsh
  301   300 Mon Nov  2 09:12:06 2026 /Users/someone/Application Support/tool
  400   100 Mon Nov 16 09:13:00 2026 -zsh
";

    #[test]
    fn parses_rows_with_padded_days_and_spaced_paths() {
        let parsed = table(NESTED);
        let tool = parsed.get(301).unwrap();
        assert_eq!(tool.ppid, 300);
        assert_eq!(tool.start, "Mon Nov 2 09:12:06 2026");
        assert_eq!(tool.name, "tool");
        assert_eq!(parsed.get(400).unwrap().name, "zsh");
        assert_eq!(parsed.get(200).unwrap().name, "agy");
        assert!(table("garbage\n12 x\n").is_empty());
    }

    #[test]
    fn nearest_runtime_decides_and_never_counts_the_caller() {
        let parsed = table(NESTED);
        let under_agy = parsed.nearest_runtime(301).unwrap();
        assert_eq!((under_agy.runtime, under_agy.pid), (ANTIGRAVITY, 200));
        assert_eq!(under_agy.start, "Mon Nov 16 09:12:01 2026");
        // agy itself hangs off the Claude session that launched it.
        assert_eq!(parsed.nearest_runtime(200).unwrap().runtime, "claude");
        // A tool of the Claude session is Claude's, with agy elsewhere in the tree.
        assert_eq!(parsed.nearest_runtime(400).unwrap().runtime, "claude");
        // No runtime above tmux, and an unknown pid says nothing.
        assert!(parsed.nearest_runtime(50).is_none());
        assert!(parsed.nearest_runtime(999).is_none());
    }

    #[test]
    fn reverse_nesting_is_the_inner_runtime() {
        let parsed = table(
            "    1     0 Thu Nov 12 22:42:56 2026 /sbin/launchd
  200     1 Mon Nov 16 09:12:01 2026 agy
  250   200 Mon Nov 16 09:12:02 2026 /bin/zsh
  260   250 Mon Nov 16 09:12:03 2026 codex
  270   260 Mon Nov 16 09:12:04 2026 /bin/bash
",
        );
        assert_eq!(parsed.nearest_runtime(270).unwrap().runtime, "codex");
        assert_eq!(parsed.nearest_runtime(250).unwrap().runtime, ANTIGRAVITY);
    }

    #[test]
    fn a_parent_cycle_ends_the_walk() {
        let parsed = table(
            "   10    11 Mon Nov 16 09:12:01 2026 /bin/zsh
   11    10 Mon Nov 16 09:12:01 2026 /bin/zsh
",
        );
        assert!(parsed.nearest_runtime(10).is_none());
    }

    #[test]
    fn conversation_ids_are_uuids_and_nothing_else() {
        assert!(is_conversation_id(CONVERSATION));
        assert!(is_conversation_id("EC33EBF9-0CBA-4100-8142-C61503F6C587"));
        for rejected in [
            "",
            "gemini-3.6-flash-medium",
            "ec33ebf90cba41008142c61503f6c587",
            "ec33ebf9-0cba-4100-8142-c61503f6c58",
            "ec33ebf9-0cba-4100-8142-c61503f6c587-extra",
            "zc33ebf9-0cba-4100-8142-c61503f6c587",
            "../../etc/passwd",
        ] {
            assert!(!is_conversation_id(rejected), "accepted {:?}", rejected);
        }
    }

    fn host(pid: u32, start: &str) -> HostRuntime {
        HostRuntime {
            runtime: ANTIGRAVITY,
            pid,
            start: start.to_string(),
        }
    }

    #[test]
    fn a_binding_belongs_to_one_incarnation() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let first = host(200, "Mon Nov 16 09:12:01 2026");
        assert_eq!(read_binding(&dir, &first), Ok(None));

        let outcome = write_binding(&dir, &first, CONVERSATION, Some("SessionStart")).unwrap();
        assert!(outcome.changed && outcome.previous.is_none());
        let stored = read_binding(&dir, &first).unwrap().unwrap();
        assert_eq!(stored.conversation, CONVERSATION);
        assert_eq!(stored.event.as_deref(), Some("SessionStart"));

        // The same pid, started at another time, is another process.
        let recycled = host(200, "Mon Nov 16 11:00:00 2026");
        assert_eq!(read_binding(&dir, &recycled), Ok(None));
        // And another pid has no binding of its own.
        assert_eq!(
            read_binding(&dir, &host(201, "Mon Nov 16 09:12:01 2026")),
            Ok(None)
        );
    }

    #[test]
    fn rebinding_reports_what_changed() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        write_binding(&dir, &runtime, CONVERSATION, None).unwrap();
        let same = write_binding(&dir, &runtime, CONVERSATION, Some("PreToolUse")).unwrap();
        assert!(!same.changed);
        // An unchanged bind keeps the record it found.
        assert_eq!(same.binding.event, None);
        let moved = write_binding(&dir, &runtime, OTHER, Some("PreToolUse")).unwrap();
        assert!(moved.changed);
        assert_eq!(moved.previous.as_deref(), Some(CONVERSATION));
        assert_eq!(
            read_binding(&dir, &runtime).unwrap().unwrap().conversation,
            OTHER
        );
    }

    #[test]
    fn a_label_is_never_bound() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        let error = write_binding(&dir, &runtime, "gemini-3.6-flash-medium", None).unwrap_err();
        assert!(error.contains("conversation UUID"), "{}", error);
        assert_eq!(read_binding(&dir, &runtime), Ok(None));
    }

    #[cfg(unix)]
    #[test]
    fn a_binding_others_can_read_or_that_is_a_symlink_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        write_binding(&dir, &runtime, CONVERSATION, None).unwrap();
        let path = binding_path(&dir, ANTIGRAVITY, 200);
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );

        fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(read_binding(&dir, &runtime)
            .unwrap_err()
            .contains("group or others"));

        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        let elsewhere = dir.join("elsewhere.json");
        fs::rename(&path, &elsewhere).unwrap();
        std::os::unix::fs::symlink(&elsewhere, &path).unwrap();
        assert!(read_binding(&dir, &runtime)
            .unwrap_err()
            .contains("symlink"));
    }

    #[test]
    fn a_tampered_binding_is_unbound_with_its_reason() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        write_binding(&dir, &runtime, CONVERSATION, None).unwrap();
        let path = binding_path(&dir, ANTIGRAVITY, 200);

        let mut value: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        value["conversation"] = serde_json::json!("claude-d108daca9f2d4c07");
        fs::write(&path, value.to_string()).unwrap();
        match host_session_from(&parsed, &dir, 301, false) {
            HostSession::Unbound { reason, .. } => {
                assert!(reason.contains("malformed"), "{}", reason)
            }
            other => panic!("a label in the binding must not resolve: {:?}", other),
        }

        value["conversation"] = serde_json::json!(CONVERSATION);
        value["pid"] = serde_json::json!(999);
        fs::write(&path, value.to_string()).unwrap();
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, false),
            HostSession::Unbound { .. }
        ));
    }

    #[test]
    fn host_session_follows_the_nearest_runtime() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        // Under agy with nothing bound: unbound, never the environment.
        match host_session_from(&parsed, &dir, 301, false) {
            HostSession::Unbound { host, .. } => assert_eq!(host.pid, 200),
            other => panic!("expected unbound, got {:?}", other),
        }
        let runtime = parsed.nearest_runtime(301).unwrap();
        write_binding(&dir, &runtime, CONVERSATION, Some("SessionStart")).unwrap();
        match host_session_from(&parsed, &dir, 301, false) {
            HostSession::Bound { binding, .. } => assert_eq!(binding.conversation, CONVERSATION),
            other => panic!("expected bound, got {:?}", other),
        }
        // The Claude session's own tool, and a shell under no runtime, are untouched.
        assert_eq!(
            host_session_from(&parsed, &dir, 400, false),
            HostSession::Environment
        );
        assert_eq!(
            host_session_from(&parsed, &dir, 50, false),
            HostSession::Environment
        );
    }

    #[test]
    fn a_marker_with_no_runtime_above_identifies_nobody() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        // A shell under tmux with no runtime above it: with agy's marker in
        // its environment it is unverified; without it, the environment path.
        match host_session_from(&parsed, &dir, 50, true) {
            HostSession::Unverified { runtime, .. } => assert_eq!(runtime, ANTIGRAVITY),
            other => panic!("expected unverified, got {:?}", other),
        }
        assert_eq!(
            host_session_from(&parsed, &dir, 50, false),
            HostSession::Environment
        );
        // A pid the table does not show at all (a namespace that hides the host).
        assert!(matches!(
            host_session_from(&parsed, &dir, 999, true),
            HostSession::Unverified { .. }
        ));
        // Under agy the marker changes nothing: the binding decides.
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, true),
            HostSession::Unbound { .. }
        ));
        let runtime = parsed.nearest_runtime(301).unwrap();
        write_binding(&dir, &runtime, CONVERSATION, None).unwrap();
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, true),
            HostSession::Bound { .. }
        ));
        // The refusal names the marker and both ways out.
        let message = unverified_message("the process table cannot be read");
        assert!(
            message.contains(ANTIGRAVITY_MARKER_ENV)
                && message.contains("outside the sandbox")
                && message.contains("unset")
        );
    }

    #[test]
    fn pruning_removes_only_dead_incarnations() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let live = parsed.nearest_runtime(301).unwrap();
        write_binding(&dir, &live, CONVERSATION, None).unwrap();
        write_binding(&dir, &host(777, "Mon Nov 16 08:00:00 2026"), OTHER, None).unwrap();
        // A pid that is alive again as another process.
        write_binding(&dir, &host(150, "Sun Nov 15 08:00:00 2026"), OTHER, None).unwrap();
        prune_bindings_where(&dir, ANTIGRAVITY, |pid, start| {
            !parsed.is_incarnation(pid, start)
        });
        assert!(binding_path(&dir, ANTIGRAVITY, 200).exists());
        assert!(!binding_path(&dir, ANTIGRAVITY, 777).exists());
        assert!(!binding_path(&dir, ANTIGRAVITY, 150).exists());
    }

    #[test]
    fn only_antigravity_binds_through_a_hook() {
        let payload = serde_json::json!({ "conversationId": CONVERSATION });
        assert!(bind_from_hook("claude", &payload)
            .unwrap_err()
            .contains("ride the environment"));
        let empty = serde_json::json!({ "conversationId": "  " });
        assert!(bind_from_hook(ANTIGRAVITY, &empty)
            .unwrap_err()
            .contains("no conversationId"));
    }

    #[test]
    fn the_real_process_table_is_readable_and_names_this_test() {
        let live = ProcessTable::snapshot().expect("ps runs under a pinned locale and time zone");
        let me = live
            .get(std::process::id())
            .expect("this process is in its own table");
        assert!(!me.start.is_empty() && me.start.split(' ').count() == LSTART_TOKENS);
        // Two snapshots agree on this incarnation's start time.
        let again = ProcessTable::snapshot().unwrap();
        assert!(again.is_incarnation(std::process::id(), &me.start));
    }

    #[test]
    fn the_ancestry_walk_agrees_with_the_whole_table() {
        let pid = std::process::id();
        let chain = ProcessTable::ancestry(pid).expect("one ps per ancestor");
        let whole = ProcessTable::snapshot().unwrap();
        let me = chain.get(pid).expect("the walk starts at this process");
        assert_eq!(Some(me), whole.get(pid), "the same row either way");
        // The walk stops at the nearest runtime, so it names the same one.
        assert_eq!(chain.nearest_runtime(pid), whole.nearest_runtime(pid));
        // A process that has ended is absent, not an error, and is gone.
        let mut child = Command::new("true")
            .spawn()
            .expect("a child that exits at once");
        let ended = child.id();
        child.wait().unwrap();
        assert_eq!(ProcessTable::query(ended), Ok(None));
        assert_eq!(incarnation_is_live(ended, &me.start), Some(false));
        assert_eq!(incarnation_is_live(pid, &me.start), Some(true));
        assert_eq!(
            incarnation_is_live(pid, "Thu Jan 1 00:00:00 1970"),
            Some(false)
        );
    }
}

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
//! A bind rests on what the kernel says, never on what a caller says
//! (mn-9c9959, independent review of 2026-11-16). The hook only nominates a
//! conversation; it is taken when all of these hold:
//!
//! - **The caller is a hook.** `agy` starts its hooks in its own process
//!   session and every tool command as the leader of a new one (measured with
//!   agy 1.5.9 on 2026-11-16, sandbox on and off). A process enters a session
//!   only by being forked into it, so nothing a tool command starts can ever
//!   share the `agy` process's session. A caller that does not is refused
//!   before its payload is read.
//! - **The process is the Antigravity CLI.** A process named `agy` proves
//!   nothing: any command can start one. The code the process runs must be
//!   the signed Antigravity CLI, checked against the kernel's own record of
//!   that process ([`SystemWitness`]).
//! - **That process is running that conversation.** Antigravity keeps a
//!   presence lock per conversation and the process running it holds the
//!   lock open (measured: from `SessionStart` through `Stop`). The named
//!   conversation is taken only when the kernel's open-file table shows this
//!   process holding its lock. A hook cannot name a conversation its own
//!   `agy` process is not running.
//! - **One process is one conversation.** The first conversation a process's
//!   hooks name is the only one it can ever be, and it is remembered before
//!   anything is asked about it. When a hook of the same process names
//!   another, nothing rebinds and nothing is checked: the record gains
//!   `conflict`, and every identity question beneath the process is refused
//!   for as long as it runs. What the second conversation is makes no
//!   difference. A subagent's conversation runs inside its parent's `agy`
//!   process: its hooks and its commands are that process's children,
//!   interleaved with the parent's, and the process holds no presence lock
//!   for it (measured with agy 1.5.9 in a native run on 2026-11-16, where
//!   the parent ran a command between two events of its own subagent;
//!   Antigravity documents the CLI's subagents as parallel background work
//!   the primary agent delegates while the session goes on, and as open to
//!   new instructions afterwards,
//!   https://antigravity.google/docs/subagents). Nothing the kernel records
//!   tells a subagent's command from its parent's, so a process that has
//!   hosted one identifies neither (mn-9c9959, independent re-review of
//!   2026-11-17: a hosted conversation that was merely passed over could
//!   take its parent's identity by changing one variable).
//! - **One conversation is one process at a time.** A conversation still
//!   bound to another running `agy` process is not taken a second time. A
//!   resume takes it once the earlier process has ended.
//!
//! Resolution adds two refusals of its own:
//!
//! - **A variable can only take identity away.** `agy` puts the conversation
//!   id in every command's environment. It is never used to choose a session.
//!   When it is present and names another conversation than the bound one,
//!   the command is refused. When it is absent, or names the bound one, it
//!   says nothing: a command sets its own variables, so only what the
//!   process's hooks named decides.
//! - **An `agy` process's tree is one session.** A runtime started beneath
//!   an `agy` process is not a session of its own. A `claude` or `codex`
//!   there would resolve from the environment and could hold a terminal;
//!   whatever is in that environment may have come through `agy`, and the
//!   terminal is `agy`'s. Another `agy` there could resume any conversation
//!   its launcher named. Both are refused, at the bind and at resolution.
//!
//! A different `agy` process has a different pid or start time, so a recycled
//! pane or pid finds no binding and fails closed until its own hook runs. A
//! resumed conversation (`agy --conversation <id>`) is a new process whose
//! hook binds the same conversation id, which derives the same proof.
//!
//! The binding is a same-user file under `$AGENT_DO_HOME/manna/host-sessions`.
//! Like the machine-local key beside it, it prevents inheritance and confusion
//! between sessions; it is not a defense against a process that writes that
//! file or reads that key directly.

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
/// as an identity: a command line can set it to anything. It only ever takes
/// identity away, in two cases:
///
/// - Inside agy's terminal sandbox `ps` is not permitted on macOS and host
///   processes are hidden on Linux, so a shell that carries this marker and
///   cannot be shown to run under a known runtime holds no identity at all,
///   rather than the environment's or the terminal's.
/// - Beneath an `agy` process that is bound to one conversation, a command
///   whose marker names another is not that conversation's command.
///
/// Its absence, and the bound conversation's own id in it, prove nothing:
/// either is one `env` away for any command beneath the process.
pub const ANTIGRAVITY_MARKER_ENV: &str = "ANTIGRAVITY_CONVERSATION_ID";

/// Version 2 added `conflict`; version 3 added `pending`. A binary that
/// knows only an earlier version refuses a later record instead of reading
/// past the field that withholds or withdraws the identity.
const BINDING_VERSION: u32 = 3;

/// Version 2 is still read: it says everything it said when it was written
/// (a conversation that was taken, and the conflict that withdrew it), and
/// forgetting a conflict because the format moved on would hand the process
/// back an identity. It is rewritten as version 3 the next time it changes.
const READABLE_BINDING_VERSIONS: [u32; 2] = [2, BINDING_VERSION];

/// Executable names the ancestry walk recognizes, and the runtime each is.
/// `claude` and `codex` are listed so the *nearest* runtime decides: an `agy`
/// started inside a Claude session is Antigravity, and a Claude session
/// started inside `agy` is Claude.
const RUNTIME_EXECUTABLES: [(&str, &str); 4] = [
    ("claude", "claude"),
    ("codex", "codex"),
    ("agy", ANTIGRAVITY),
    ("opencode", "opencode"),
];

/// Presence, including an empty value, withholds operator authority. These
/// are evidence of an agent context, never evidence of a human context.
pub const OPERATOR_AGENT_MARKERS: &[&str] = &[
    "CODEX_THREAD_ID",
    "CODEX_SESSION_ID",
    "CODEX_SANDBOX",
    "CLAUDE_THREAD_ID",
    "CLAUDE_SESSION_ID",
    "CLAUDE_AGENT_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDECODE",
    "CLAUDE_ENV_FILE",
    ANTIGRAVITY_MARKER_ENV,
    "AGY_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "OPENCODE",
    "OPENCODE_CLIENT",
    "AGENT_DO_HOOK_RUNTIME",
    "AGENT_DO_COORD_SESSION",
    "AGENT_DO_COORD_RUNTIME",
];

/// Unlike HostSession::Environment, this proves *absence* of every recognized
/// runtime. Environment also describes Claude/Codex with their markers removed.
pub fn operator_ancestry_guard(table: &ProcessTable, pid: u32) -> Result<(), String> {
    if !table.reaches_root(pid) {
        return Err("operator authority requires complete process ancestry".into());
    }
    if let Some(runtime) = table.nearest_runtime(pid) {
        return Err(format!(
            "operator authority is refused beneath {}",
            runtime.runtime
        ));
    }
    Ok(())
}

pub fn operator_environment_guard() -> Result<(), String> {
    operator_environment_from(|name| std::env::var_os(name).is_some())
}

fn operator_environment_from(present: impl Fn(&str) -> bool) -> Result<(), String> {
    if let Some(name) = OPERATOR_AGENT_MARKERS.iter().find(|name| present(name)) {
        return Err(format!(
            "operator authority is refused with agent marker {}",
            name
        ));
    }
    Ok(())
}

/// A Holy credential alone cannot elevate a shell. The origin must also be
/// the running GUI or an authenticated SSH account carrying its host-local
/// Holy credential. Code is checked against the kernel, not argv or PATH.
pub fn verify_gui_operator_origin(session: &HostSession) -> Result<(), String> {
    operator_environment_guard()?;
    let pid = std::process::id();
    let table = ProcessTable::ancestry(pid)?;
    operator_ancestry_guard(&table, pid)?;
    gui_operator_session_guard(session)?;
    gui_operator_origin_from(&table, pid, |origin, requirement| {
        verify_running_code(origin, requirement)?;
        let row = table.get(origin).ok_or("operator origin disappeared")?;
        if incarnation_is_live(origin, &row.start) != Some(true) {
            return Err("operator origin changed during verification".into());
        }
        Ok(())
    })
}

fn gui_operator_session_guard(session: &HostSession) -> Result<(), String> {
    if matches!(session, HostSession::Environment) {
        Ok(())
    } else {
        Err("GUI operator authority requires a fully observed, non-agent host session".into())
    }
}

fn gui_operator_origin_from(
    table: &ProcessTable,
    pid: u32,
    verify: impl Fn(u32, &str) -> Result<(), String>,
) -> Result<(), String> {
    operator_ancestry_guard(table, pid)?;
    let mut cursor = table
        .get(pid)
        .ok_or("caller is absent from process table")?
        .ppid;
    while cursor > 1 {
        let row = table
            .get(cursor)
            .ok_or("parent is absent from process table")?;
        let requirement = match row.name.as_str() {
            // Local development builds are ad-hoc signed. The private Holy
            // credential is required independently; a bundle identifier is
            // not a credential and never suffices on its own.
            "holy-ghostty" => Some("identifier \"org.holyghostty.app\" or identifier \"org.holyghostty.app.debug\""),
            "sshd" | "sshd-session" => Some("anchor apple and (identifier \"com.apple.sshd\" or identifier \"com.apple.sshd-session\")"),
            _ => None,
        };
        if let Some(requirement) = requirement {
            verify(row.pid, requirement)?;
            return Ok(());
        }
        cursor = row.ppid;
    }
    Err(
        "GUI operator authority requires a verified Holy GUI or authenticated Host Link SSH origin"
            .into(),
    )
}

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
///
/// Only the system's own `ps` is asked, by its path. One found through
/// `PATH` would be whatever the caller put there, and what it printed would
/// decide whether an agent runtime is above the caller: a command that kept
/// the system's from starting could supply its own and be shown a clean
/// ancestry.
fn ps_rows(selector: &[&str]) -> Result<Option<String>, String> {
    let mut failure = "no system ps at /bin/ps or /usr/bin/ps".to_string();
    for program in ["/bin/ps", "/usr/bin/ps"] {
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
            // exists. Anything it does say on stderr is a real failure, and
            // so is any other way of ending (a signal, another status): a
            // `ps` that died says nothing about whether the process exists.
            Ok(output)
                if output.status.code() == Some(1)
                    && output.stderr.iter().all(u8::is_ascii_whitespace) =>
            {
                return Ok(None)
            }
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

    /// The rows from `pid` up to the root: one `ps` per ancestor instead of
    /// one over every process on the machine (measured 2026-11-16 with 1,655
    /// processes: 3.5 ms per ancestor against 70 ms for the whole table).
    ///
    /// The walk does not stop at the nearest runtime. What is above it
    /// matters: a `claude` or `codex` beneath an `agy` process is not an
    /// ordinary Claude or Codex session ([`HostSession::Nested`]).
    pub fn ancestry(pid: u32) -> Result<Self, String> {
        let mut rows = HashMap::new();
        let mut cursor = pid;
        // Bounded by the chain: every step visits a pid not seen before.
        while cursor > 1 && !rows.contains_key(&cursor) {
            let Some(row) = Self::query(cursor)? else {
                break;
            };
            let parent = row.ppid;
            rows.insert(cursor, row);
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

    /// True when the table shows `from` and every ancestor of it up to the
    /// root. A table that cannot say what is above a process (it does not
    /// show the process, or the chain stops at a parent it has no row for)
    /// cannot say that no agent runtime is above it either.
    pub fn reaches_root(&self, from: u32) -> bool {
        let mut seen = HashSet::new();
        let mut cursor = from;
        // Bounded by the table: every step visits a pid not seen before.
        while seen.insert(cursor) {
            let Some(row) = self.rows.get(&cursor) else {
                return false;
            };
            if row.ppid <= 1 {
                return true;
            }
            cursor = row.ppid;
        }
        false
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

/// The POSIX session a process belongs to (`getsid(2)`).
///
/// A session is entered only at `fork`, from a parent already in it, or
/// created by `setsid`; no call moves a process into an existing one. That is
/// what makes it usable as provenance: see [`hook_provenance`].
#[cfg(unix)]
pub fn session_of(pid: u32) -> Result<u32, String> {
    extern "C" {
        fn getsid(pid: i32) -> i32;
    }
    let pid = i32::try_from(pid).map_err(|_| format!("pid {} is out of range", pid))?;
    // SAFETY: getsid takes a pid by value, reads no memory of ours, and
    // reports failure through its return value and errno.
    let session = unsafe { getsid(pid) };
    u32::try_from(session).map_err(|_| {
        format!(
            "getsid({}) failed: {}",
            pid,
            std::io::Error::last_os_error()
        )
    })
}

#[cfg(not(unix))]
pub fn session_of(_pid: u32) -> Result<u32, String> {
    Err("process sessions are not available on this platform".to_string())
}

/// Whether the calling process is one of `host`'s own hook processes.
///
/// `agy` starts a hook as a plain child in its own session and starts every
/// tool command as the leader of a new session on a pseudo-terminal (measured
/// with agy 1.5.9 on 2026-11-16: 16 hook processes and 3 tool commands with
/// the sandbox off, the same shape with it on). Whatever a tool command runs
/// inherits the tool's session or starts a newer one, so it can never be in
/// the session the `agy` process is in. A caller that shares it was started
/// by `agy` itself, outside any tool.
pub fn hook_provenance(host: &HostRuntime) -> Result<(), String> {
    let mine = session_of(std::process::id())?;
    let theirs = session_of(host.pid)?;
    if mine == theirs {
        return Ok(());
    }
    Err(format!(
        "this process runs in session {}, and the agy process (pid {}) runs in session {}",
        mine, host.pid, theirs
    ))
}

/// A second conversation a hook of the same process named: one the process
/// went on to run itself, or one it hosts beside the first (a subagent's).
/// The record does not say which, because it decides nothing.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BindingConflict {
    pub conversation: String,
    pub at: String,
    /// The hook event that named it, when the payload named one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub event: Option<String>,
}

/// Why the first conversation a process's hooks named is not its session.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Pending {
    /// `unchecked` while the checks are being made, then the refusal that
    /// answered them: `not-genuine`, `not-this-process`, `elsewhere` or
    /// `unavailable`.
    pub state: String,
    /// When the record came to say so.
    pub at: String,
}

/// What the hooks of one incarnation of a runtime process have named.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HostBinding {
    pub version: u32,
    pub runtime: String,
    pub pid: u32,
    pub pid_start: String,
    /// The first conversation a hook of this process named. It is the
    /// process's session once it has been taken (`pending` is absent), and
    /// it is never replaced by another.
    pub conversation: String,
    /// When the conversation was taken; while it is pending, when it was
    /// first named.
    pub bound_at: String,
    /// The hook event that wrote that, when the payload named one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub event: Option<String>,
    /// Set while the conversation is on record and has not been taken. It
    /// identifies nobody until a later event of the same conversation takes
    /// it; it is kept so that a different conversation named meanwhile is
    /// seen to be a second one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pending: Option<Pending>,
    /// Set once a hook of this process named another conversation. A
    /// conflicted binding identifies nobody and is never cleared: the process
    /// has run two conversations and no command beneath it can be told apart.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub conflict: Option<BindingConflict>,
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
    /// incarnation: no hook has named a conversation, the one named has not
    /// been taken, or the record cannot be trusted. Identity fails closed;
    /// `reason` says why.
    Unbound { host: HostRuntime, reason: String },
    /// Hooks of this one process have named two conversations, of whatever
    /// kind (a second one of its own, or a subagent's it hosts). Identity
    /// fails closed for every command beneath it, whichever it belongs to
    /// and whatever its environment says.
    Conflict {
        host: HostRuntime,
        binding: HostBinding,
    },
    /// The process is bound to one conversation and this command's marker
    /// names another. Identity fails closed for this command only.
    Mismatch {
        host: HostRuntime,
        binding: HostBinding,
        marker: String,
    },
    /// Claude or Codex is the nearest runtime, and a host-bound runtime is
    /// further up. The environment's session may have come through that
    /// runtime, and a terminal on stdin is that runtime's, so neither names
    /// the caller. Identity fails closed.
    Nested {
        inner: HostRuntime,
        outer: HostRuntime,
    },
    /// The shell carries a host-bound runtime's marker, and no runtime could
    /// be found above it (the process table is unreadable, or shows none),
    /// or a host-bound runtime is above it and what is above that could not
    /// be read. Identity fails closed: neither the environment nor a
    /// terminal decides.
    Unverified {
        runtime: &'static str,
        reason: String,
    },
    /// No marker, and what this process runs under could not be seen: the
    /// process table could not be read, or does not show this process's
    /// ancestry to the root. A session id in the environment still names a
    /// session, as it did before host-bound runtimes existed (a sandboxed
    /// Claude or Codex shell reads this way). A terminal on stdin does not
    /// make this the operator: a command beneath `agy` holds `agy`'s
    /// terminal, can drop the marker, and can keep `ps` from starting (a
    /// process limit in its own shell is enough), and would otherwise be
    /// handed root authority over the board.
    Unseen { reason: String },
}

/// The marker this process carries, when it carries one.
fn marker_value() -> Option<String> {
    std::env::var(ANTIGRAVITY_MARKER_ENV)
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
}

/// Conversation ids are UUIDs: hexadecimal, so letter case carries nothing.
fn same_conversation(left: &str, right: &str) -> bool {
    left.trim().eq_ignore_ascii_case(right.trim())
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
    if !READABLE_BINDING_VERSIONS.contains(&binding.version) {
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
    let conflicting = binding.conflict.as_ref().map(|c| c.conversation.as_str());
    if !is_conversation_id(&binding.conversation)
        || conflicting.is_some_and(|id| !is_conversation_id(id))
    {
        return Err(format!(
            "host session binding {} carries a malformed conversation id",
            path.display()
        ));
    }
    Ok(Some(binding))
}

/// Serialize binds for one runtime. Two hooks of one process can race (two
/// conversations starting tools at once); the read, the decision and the
/// write must be one step, or the later rename would silently replace the
/// earlier conversation instead of recording the conflict. The lock is held
/// only around those steps, never while the system is asked about a
/// process: a hook that has a second conversation to record must not wait
/// behind another process's code-signing check.
fn lock_bindings(runtime_dir: &Path) -> Result<fs::File, String> {
    use fs2::FileExt;
    let path = runtime_dir.join(".lock");
    let mut options = fs::OpenOptions::new();
    options.read(true).write(true).create(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let file = options
        .open(&path)
        .map_err(|error| format!("failed to open {}: {}", path.display(), error))?;
    file.lock_exclusive()
        .map_err(|error| format!("failed to lock {}: {}", path.display(), error))?;
    Ok(file)
}

/// The code-signing requirement the Antigravity CLI's code satisfies: the
/// designated requirement of agy 1.5.9 as `codesign -d -r-` printed it on
/// 2026-11-16 (Developer ID, Google LLC, team EQHXZ8M8AV, identifier `cli`).
/// A trust record can replace it ([`RuntimeTrust`]).
pub const ANTIGRAVITY_CODE_REQUIREMENT: &str = "identifier \"cli\" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"EQHXZ8M8AV\"";

/// Where the Antigravity CLI keeps its state beneath the user's home
/// (https://antigravity.google/docs/hooks/, `transcriptPath`:
/// "`~/.gemini/antigravity-cli` for Antigravity CLI").
const ANTIGRAVITY_APP_DATA: [&str; 2] = [".gemini", "antigravity-cli"];

/// A conversation's presence lock beneath the app data directory. Observed
/// with agy 1.5.9 on 2026-11-16: `presence/<conversation id>.lock`, held
/// open by the process running the conversation, in an interactive session
/// and in a headless run from `SessionStart` through `Stop`. A subagent's
/// conversation has none.
fn presence_lock(app_data_dir: &Path, conversation: &str) -> PathBuf {
    app_data_dir
        .join("presence")
        .join(format!("{}.lock", conversation))
}

/// What agent-do trusts about a host-bound runtime, kept beside the session
/// identity key in `$AGENT_DO_HOME/manna/host-runtimes.json`:
///
/// ```json
/// {"antigravity": {"code_requirement": "<codesign requirement>",
///                  "app_data_dir": "/Users/me/.gemini/antigravity-cli"}}
/// ```
///
/// Both fields are optional. The record lives in the same tree as the key
/// every proof is derived under, so pointing agent-do at another tree to
/// change what is trusted changes every proof with it and gains nothing.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct RuntimeTrust {
    /// The code requirement the runtime process's code must satisfy.
    /// Absent: [`ANTIGRAVITY_CODE_REQUIREMENT`].
    #[serde(default)]
    pub code_requirement: Option<String>,
    /// Where the runtime keeps its own state. Absent: derived from `HOME`,
    /// and only when the agent-do home is derived from `HOME` too.
    #[serde(default)]
    pub app_data_dir: Option<PathBuf>,
}

/// `$AGENT_DO_HOME/manna/host-runtimes.json`.
pub fn runtime_trust_path() -> Result<PathBuf, String> {
    resolve_missing_leaf(agent_do_home()?.join("manna").join("host-runtimes.json"))
}

#[cfg(unix)]
fn writable_by_others(path: &Path) -> Result<bool, String> {
    use std::os::unix::fs::PermissionsExt;
    let mode = fs::metadata(path)
        .map_err(|error| format!("failed to inspect {}: {}", path.display(), error))?
        .permissions()
        .mode();
    Ok(mode & 0o022 != 0)
}

#[cfg(not(unix))]
fn writable_by_others(_path: &Path) -> Result<bool, String> {
    Ok(false)
}

/// Read the trust record for `runtime`. No file is no record; a file that
/// cannot be trusted or read is an error, never a default.
pub fn load_runtime_trust(path: &Path, runtime: &str) -> Result<RuntimeTrust, String> {
    reject_symlink_components(path, "host runtime trust record")?;
    let text = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return Ok(RuntimeTrust::default())
        }
        Err(error) => return Err(format!("failed to read {}: {}", path.display(), error)),
    };
    if writable_by_others(path)? {
        return Err(format!(
            "host runtime trust record {} must not be writable by group or others",
            path.display()
        ));
    }
    let record: serde_json::Value = serde_json::from_str(&text).map_err(|error| {
        format!(
            "invalid host runtime trust record {}: {}",
            path.display(),
            error
        )
    })?;
    match record.get(runtime) {
        None | Some(serde_json::Value::Null) => Ok(RuntimeTrust::default()),
        Some(entry) => serde_json::from_value(entry.clone()).map_err(|error| {
            format!(
                "invalid {} entry in host runtime trust record {}: {}",
                runtime,
                path.display(),
                error
            )
        }),
    }
}

/// What can be established about a runtime process without taking anyone's
/// word for it. The bind consults nothing else.
pub trait RuntimeWitness {
    /// The process runs the runtime's own code.
    fn genuine(&self, host: &HostRuntime) -> Result<(), String>;
    /// The runtime's own state shows this very process running `conversation`.
    fn holds(&self, host: &HostRuntime, conversation: &str) -> Result<bool, String>;
    /// Whether the process `pid` that started at `start` is still running;
    /// `None` when that cannot be told.
    fn live(&self, pid: u32, start: &str) -> Option<bool>;
}

/// The witness the real bind uses: the kernel's record of the code a process
/// runs (through `codesign`) and of the files it holds open (through `lsof`).
pub struct SystemWitness {
    code_requirement: String,
    app_data_dir: PathBuf,
}

impl SystemWitness {
    /// The witness for `runtime`, from the trust record and its defaults.
    pub fn for_runtime(runtime: &str) -> Result<Self, String> {
        let path = runtime_trust_path()?;
        let record = load_runtime_trust(&path, runtime)?;
        let code_requirement = record
            .code_requirement
            .filter(|text| !text.trim().is_empty())
            .unwrap_or_else(|| ANTIGRAVITY_CODE_REQUIREMENT.to_string());
        let app_data_dir = match record.app_data_dir {
            Some(dir) => dir,
            // The default follows HOME, so it is offered only when the
            // agent-do home follows HOME too: an agent-do home named on its
            // own beside a HOME of the caller's choosing would let a process
            // point this check at state it made up.
            None if std::env::var_os("AGENT_DO_HOME").is_some() => {
                return Err(format!(
                    "AGENT_DO_HOME is set, and its trust record ({}) does not say where the Antigravity CLI keeps its state; \
`./install.sh --antigravity` records it",
                    path.display()
                ))
            }
            None => {
                let home = std::env::var_os("HOME").ok_or_else(|| {
                    "cannot locate the Antigravity CLI's state without HOME".to_string()
                })?;
                ANTIGRAVITY_APP_DATA
                    .iter()
                    .fold(PathBuf::from(home), |dir, part| dir.join(part))
            }
        };
        // The kernel reports open files by their resolved paths.
        let app_data_dir = fs::canonicalize(&app_data_dir).map_err(|error| {
            format!(
                "the Antigravity CLI's state directory {} cannot be resolved: {}",
                app_data_dir.display(),
                error
            )
        })?;
        Ok(Self {
            code_requirement,
            app_data_dir,
        })
    }
}

/// The lines `codesign -d` prints about one piece of code.
#[cfg(target_os = "macos")]
struct CodeDisplay {
    executable: Option<PathBuf>,
    cdhash: Option<String>,
}

/// `target` is a path, or `+<pid>` for the code a running process was
/// started from as the kernel holds it (codesign(1): "dynamic validation is
/// performed on that process"; it prints `Format=pid diskrep`).
#[cfg(target_os = "macos")]
fn codesign_display(target: &str) -> Result<CodeDisplay, String> {
    let output = Command::new("/usr/bin/codesign")
        .args(["-d", "--verbose=4", target])
        .stdin(Stdio::null())
        .output()
        .map_err(|error| format!("codesign could not run: {}", error))?;
    // codesign writes what it displays to stderr.
    let text = String::from_utf8_lossy(&output.stderr);
    if !output.status.success() {
        return Err(format!(
            "codesign could not describe {}: {}",
            target,
            text.trim()
        ));
    }
    let mut display = CodeDisplay {
        executable: None,
        cdhash: None,
    };
    for line in text.lines() {
        if let Some(value) = line.strip_prefix("Executable=") {
            display.executable = Some(PathBuf::from(value));
        } else if let Some(value) = line.strip_prefix("CDHash=") {
            display.cdhash = Some(value.trim().to_string());
        }
    }
    Ok(display)
}

/// The process `pid` runs code that satisfies `requirement`.
///
/// Three steps, so that neither a name nor a path is taken on trust: the
/// kernel's record of the running code gives its executable and code
/// directory hash; the file at that path must satisfy the requirement (a
/// requirement anchored at Apple's root cannot be met by a signature someone
/// made up); and that file's hash must be the hash the process is running,
/// so a file swapped in after the process started proves nothing.
#[cfg(target_os = "macos")]
fn verify_running_code(pid: u32, requirement: &str) -> Result<(), String> {
    let running = codesign_display(&format!("+{}", pid))?;
    let executable = running
        .executable
        .ok_or_else(|| format!("codesign named no executable for pid {}", pid))?;
    let running_hash = running
        .cdhash
        .ok_or_else(|| format!("codesign named no code directory hash for pid {}", pid))?;
    let verified = Command::new("/usr/bin/codesign")
        .arg("--verify")
        .arg(format!("-R={}", requirement))
        .arg(&executable)
        .stdin(Stdio::null())
        .output()
        .map_err(|error| format!("codesign could not run: {}", error))?;
    if !verified.status.success() {
        return Err(format!(
            "pid {} runs {}, which does not satisfy the code requirement ({})",
            pid,
            executable.display(),
            String::from_utf8_lossy(&verified.stderr).trim()
        ));
    }
    let on_disk = codesign_display(&executable.to_string_lossy())?.cdhash;
    if on_disk.as_deref() != Some(running_hash.as_str()) {
        return Err(format!(
            "pid {} is not running the code now at {}",
            pid,
            executable.display()
        ));
    }
    Ok(())
}

#[cfg(not(target_os = "macos"))]
fn verify_running_code(_pid: u32, _requirement: &str) -> Result<(), String> {
    Err(
        "this platform offers no supported code-signing identity to verify a running process; \
runtime and GUI operator code verification is available on macOS only"
            .to_string(),
    )
}

/// The files `pid` holds open, as the kernel lists them.
fn open_files(pid: u32) -> Result<Vec<PathBuf>, String> {
    let mut failure = "no lsof executable found".to_string();
    for program in ["/usr/sbin/lsof", "/usr/bin/lsof", "lsof"] {
        match Command::new(program)
            .args(["-a", "-p", &pid.to_string(), "-Fn"])
            .stdin(Stdio::null())
            .output()
        {
            Ok(output) => {
                // lsof exits nonzero when it could not describe every file
                // and still lists the rest; a listing is what counts.
                let files: Vec<PathBuf> = String::from_utf8_lossy(&output.stdout)
                    .lines()
                    .filter_map(|line| line.strip_prefix('n'))
                    .map(PathBuf::from)
                    .collect();
                if !files.is_empty() {
                    return Ok(files);
                }
                failure = format!(
                    "{} listed no open files for pid {} ({})",
                    program,
                    pid,
                    String::from_utf8_lossy(&output.stderr).trim()
                );
            }
            Err(error) => failure = format!("{}: {}", program, error),
        }
    }
    Err(failure)
}

impl RuntimeWitness for SystemWitness {
    fn genuine(&self, host: &HostRuntime) -> Result<(), String> {
        verify_running_code(host.pid, &self.code_requirement)
    }

    fn holds(&self, host: &HostRuntime, conversation: &str) -> Result<bool, String> {
        let lock = presence_lock(&self.app_data_dir, conversation);
        Ok(open_files(host.pid)?.iter().any(|file| file == &lock))
    }

    fn live(&self, pid: u32, start: &str) -> Option<bool> {
        incarnation_is_live(pid, start)
    }
}

/// Another incarnation's record that names `conversation` (as the one it
/// took, or as the one that conflicted it) while that incarnation is still
/// running. A conversation another process only has pending was never taken
/// there and holds nothing: two processes waiting on one conversation would
/// otherwise each keep the other out for good. A record that cannot be read
/// binds nobody and is passed over; an incarnation whose liveness cannot be
/// told is an error, never "gone".
fn bound_elsewhere(
    dir: &Path,
    host: &HostRuntime,
    conversation: &str,
    witness: &dyn RuntimeWitness,
) -> Result<Option<HostBinding>, String> {
    let Ok(entries) = fs::read_dir(dir.join(host.runtime)) else {
        return Ok(None);
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|ext| ext.to_str()) != Some("json") {
            continue;
        }
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        let Ok(other) = serde_json::from_str::<HostBinding>(&text) else {
            continue;
        };
        if !READABLE_BINDING_VERSIONS.contains(&other.version)
            || (other.pid == host.pid && other.pid_start == host.start)
        {
            continue;
        }
        let took_it =
            other.pending.is_none() && same_conversation(&other.conversation, conversation);
        let names_it = took_it
            || other
                .conflict
                .as_ref()
                .is_some_and(|conflict| same_conversation(&conflict.conversation, conversation));
        if !names_it {
            continue;
        }
        match witness.live(other.pid, &other.pid_start) {
            Some(false) => continue,
            Some(true) => return Ok(Some(other)),
            None => {
                return Err(format!(
                    "whether agy pid {}, which conversation {} is bound to, is still running could not be checked",
                    other.pid, conversation
                ))
            }
        }
    }
    Ok(None)
}

/// Why a bind was refused, in a word a caller can branch on and a sentence a
/// person can act on.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BindRefusal {
    /// `runtime`, `unavailable`, `nested`, `not-a-hook`, `payload`,
    /// `not-genuine`, `not-this-process`, `elsewhere` or `conflict`.
    pub state: &'static str,
    pub message: String,
}

impl BindRefusal {
    fn new(state: &'static str, message: impl Into<String>) -> Self {
        Self {
            state,
            message: message.into(),
        }
    }
}

/// What a bind did.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BindOutcome {
    /// The record as it stands.
    pub binding: HostBinding,
    /// False when this process was already bound to this conversation.
    pub changed: bool,
}

fn store_binding(dir: &Path, binding: &HostBinding) -> Result<(), String> {
    let mut body = serde_json::to_string_pretty(binding)
        .map_err(|error| format!("failed to encode host session binding: {}", error))?;
    body.push('\n');
    write_private(
        &binding_path(dir, &binding.runtime, binding.pid),
        body.as_bytes(),
    )
}

/// What the first locked step of a bind found for the conversation named.
enum Named {
    /// It is already this process's session.
    Taken(HostBinding),
    /// It is on record for this process and has not been taken.
    Pending,
}

/// Put what a hook named on the record, asking nothing of the system.
///
/// A second conversation is recorded as the conflict here, before anything
/// else happens and without a check that could fail or stall: this write is
/// what keeps a hosted conversation's command from being its host's, and a
/// hook is the only thing that sees the second conversation coming.
fn note_named(
    dir: &Path,
    host: &HostRuntime,
    conversation: &str,
    event: Option<&str>,
    now: &str,
) -> Result<Named, BindRefusal> {
    let store = |error: String| BindRefusal::new("unavailable", error);
    match read_binding(dir, host) {
        Ok(Some(current)) => {
            if current.conflict.is_some() {
                return Err(BindRefusal::new(
                    "conflict",
                    conflict_message(host, &current),
                ));
            }
            if !same_conversation(&current.conversation, conversation) {
                // It never replaces the first, taken or pending, and what it
                // is to the process is not asked: beneath one process the
                // two cannot be told apart either way.
                let conflicted = HostBinding {
                    version: BINDING_VERSION,
                    conflict: Some(BindingConflict {
                        conversation: conversation.to_string(),
                        at: now.to_string(),
                        event: event.map(str::to_string),
                    }),
                    ..current
                };
                store_binding(dir, &conflicted).map_err(store)?;
                return Err(BindRefusal::new(
                    "conflict",
                    conflict_message(host, &conflicted),
                ));
            }
            if current.pending.is_none() {
                return Ok(Named::Taken(current));
            }
            Ok(Named::Pending)
        }
        // Nothing on record, or a record that cannot be read (another
        // incarnation's, an unknown format, a damaged file): it binds
        // nobody, and what this hook names replaces it.
        Ok(None) | Err(_) => {
            let named = HostBinding {
                version: BINDING_VERSION,
                runtime: host.runtime.to_string(),
                pid: host.pid,
                pid_start: host.start.clone(),
                conversation: conversation.to_string(),
                bound_at: now.to_string(),
                event: event.map(str::to_string),
                pending: Some(Pending {
                    state: "unchecked".to_string(),
                    at: now.to_string(),
                }),
                conflict: None,
            };
            store_binding(dir, &named).map_err(store)?;
            Ok(Named::Pending)
        }
    }
}

/// Bind `conversation` to this incarnation of `host`, when `witness` shows
/// that process to be the runtime and to be running that conversation.
///
/// The first conversation a hook names is the only one the process can be,
/// and it goes on the record before anything is asked about it. It is taken
/// once the process is shown to be the runtime and to be running it, and no
/// other running process holds it; until then it is pending, identifies
/// nobody, and is asked about again at its next event. The same conversation
/// again, once taken, changes nothing and checks nothing. Another one is
/// never taken in its place and is never checked: the record keeps the
/// first, gains `conflict`, and stays that way for the life of the process,
/// whether the second is a conversation the process runs itself or one it
/// hosts. The caller must already be known to be a hook of `host`
/// ([`hook_provenance`]).
///
/// The store lock is held around each read-and-write and released while the
/// system is asked about the process, so recording a second conversation
/// never waits on another process's checks.
pub fn bind_conversation(
    dir: &Path,
    host: &HostRuntime,
    conversation: &str,
    event: Option<&str>,
    witness: &dyn RuntimeWitness,
) -> Result<BindOutcome, BindRefusal> {
    if !is_conversation_id(conversation) {
        return Err(BindRefusal::new(
            "payload",
            format!(
                "{} must be a conversation UUID; refusing to bind anything else",
                ANTIGRAVITY_CONVERSATION_FIELD
            ),
        ));
    }
    let store = |error: String| BindRefusal::new("unavailable", error);
    let runtime_dir = dir.join(host.runtime);
    reject_symlink_components(&runtime_dir, "host session directory").map_err(store)?;
    fs::create_dir_all(&runtime_dir).map_err(|error| {
        store(format!(
            "failed to create {}: {}",
            runtime_dir.display(),
            error
        ))
    })?;
    restrict(dir, 0o700).map_err(store)?;
    restrict(&runtime_dir, 0o700).map_err(store)?;
    let now = Utc::now().to_rfc3339_opts(SecondsFormat::Secs, true);

    // One: what the hook named, on the record.
    {
        let _serialized = lock_bindings(&runtime_dir).map_err(store)?;
        if let Named::Taken(binding) = note_named(dir, host, conversation, event, &now)? {
            return Ok(BindOutcome {
                binding,
                changed: false,
            });
        }
    }

    // Two: what the kernel says of the process, with the lock released.
    let verdict = witness
        .genuine(host)
        .map_err(|detail| {
            BindRefusal::new(
                "not-genuine",
                format!(
                    "the process named agy above this hook (pid {}) is not the Antigravity CLI agent-do trusts: {}. \
A name proves nothing; the code a process runs does. Nothing was bound.",
                    host.pid, detail
                ),
            )
        })
        .and_then(|()| match witness.holds(host, conversation) {
            Ok(true) => Ok(()),
            Ok(false) => Err(BindRefusal::new(
                "not-this-process",
                format!(
                    "agy pid {} is not running conversation {}: it does not hold Antigravity's presence lock for it. \
A conversation is taken only when Antigravity's own state shows this very process running it. Nothing was bound: \
the conversation is on record as the first this process's hooks named, no command beneath the process has an identity, \
and its next hook event asks again. A different conversation named here meanwhile leaves the process without one for good.",
                    host.pid, conversation
                ),
            )),
            Err(error) => Err(BindRefusal::new(
                "unavailable",
                format!(
                    "whether agy pid {} is running conversation {} could not be checked ({}); nothing was bound, \
and its next hook event asks again",
                    host.pid, conversation, error
                ),
            )),
        });

    // Three: the record as it stands now, and the verdict applied to it.
    let _serialized = lock_bindings(&runtime_dir).map_err(store)?;
    let current = match read_binding(dir, host) {
        Ok(Some(current)) => current,
        Ok(None) => {
            return Err(store(format!(
                "the record of agy pid {} was removed while conversation {} was being checked; nothing was bound, \
and its next hook event asks again",
                host.pid, conversation
            )))
        }
        Err(error) => return Err(store(error)),
    };
    if current.conflict.is_some() {
        // Another conversation's hook ran while this one was being checked.
        return Err(BindRefusal::new(
            "conflict",
            conflict_message(host, &current),
        ));
    }
    if !same_conversation(&current.conversation, conversation) {
        return Err(store(format!(
            "the record of agy pid {} came to name conversation {} while {} was being checked; nothing was bound",
            host.pid, current.conversation, conversation
        )));
    }
    if current.pending.is_none() {
        // Another event of this conversation took it meanwhile.
        return Ok(BindOutcome {
            binding: current,
            changed: false,
        });
    }
    // One conversation is one process at a time. While another process it
    // is bound to is still running, a second process taking it would be a
    // second actor under the first one's proof: the same conversation
    // resumed by whoever knew its id, beside the session already working.
    // Asked under the lock, so two processes cannot each find it free.
    let refusal = match verdict {
        Err(refusal) => Some(refusal),
        Ok(()) => match bound_elsewhere(dir, host, conversation, witness) {
            Ok(None) => None,
            Ok(Some(other)) => Some(BindRefusal::new(
                "elsewhere",
                format!(
                    "conversation {} is already bound to another running agy process (pid {}, since {}). \
A conversation is one process at a time: end that process, and this one's next hook event takes the conversation. \
Nothing was bound.",
                    conversation, other.pid, other.bound_at
                ),
            )),
            Err(error) => Some(store(error)),
        },
    };
    match refusal {
        Some(refusal) => {
            // The record says why, for the command that asks who it is.
            let already = current
                .pending
                .as_ref()
                .is_some_and(|pending| pending.state == refusal.state);
            if !already {
                let noted = HostBinding {
                    version: BINDING_VERSION,
                    pending: Some(Pending {
                        state: refusal.state.to_string(),
                        at: now,
                    }),
                    ..current
                };
                store_binding(dir, &noted).map_err(store)?;
            }
            Err(refusal)
        }
        None => {
            let binding = HostBinding {
                version: BINDING_VERSION,
                bound_at: now,
                event: event.map(str::to_string),
                pending: None,
                ..current
            };
            store_binding(dir, &binding).map_err(store)?;
            Ok(BindOutcome {
                binding,
                changed: true,
            })
        }
    }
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
/// Takes the bind lock, so a removal never lands on a record a hook of a new
/// process with a recycled pid is writing at that moment.
pub fn prune_bindings(dir: &Path, runtime: &str) {
    let runtime_dir = dir.join(runtime);
    if !runtime_dir.is_dir() {
        return;
    }
    let Ok(_serialized) = lock_bindings(&runtime_dir) else {
        return;
    };
    prune_bindings_where(dir, runtime, |pid, start| {
        incarnation_is_live(pid, start) == Some(false)
    });
}

/// The nearest host-bound runtime strictly above `pid`, through any other
/// runtime in between.
pub fn host_bound_above(table: &ProcessTable, pid: u32) -> Option<HostRuntime> {
    let mut cursor = pid;
    // Bounded by the chain: each step is a strict ancestor of the last.
    while let Some(above) = table.nearest_runtime(cursor) {
        if is_host_bound_runtime(above.runtime) {
            return Some(above);
        }
        cursor = above.pid;
    }
    None
}

/// Decide the host session from a process table and a binding directory.
/// `marker` is the value of a host-bound runtime's marker in the caller's
/// environment ([`ANTIGRAVITY_MARKER_ENV`]), when it carries one.
pub fn host_session_from(
    table: &ProcessTable,
    dir: &Path,
    pid: u32,
    marker: Option<&str>,
) -> HostSession {
    let Some(host) = table.nearest_runtime(pid) else {
        if marker.is_some() {
            return HostSession::Unverified {
                runtime: ANTIGRAVITY,
                reason: "no agent runtime is visible among this process's ancestors".to_string(),
            };
        }
        if !table.reaches_root(pid) {
            return HostSession::Unseen {
                reason: "the process table does not show this process's ancestry to the root"
                    .to_string(),
            };
        }
        return HostSession::Environment;
    };
    // A runtime with a host-bound runtime anywhere above it is not a session
    // of its own, whatever it is: Claude and Codex would otherwise keep
    // their environment-borne session there, and another agy its binding.
    if let Some(outer) = host_bound_above(table, host.pid) {
        return HostSession::Nested { inner: host, outer };
    }
    // No host-bound runtime was found above the nearest runtime. That is
    // only a finding when the table shows everything above it.
    let seen_above = table.reaches_root(host.pid);
    if !is_host_bound_runtime(host.runtime) {
        if !seen_above {
            return HostSession::Unseen {
                reason: format!(
                    "the process table does not show what is above the {} process (pid {})",
                    host.runtime, host.pid
                ),
            };
        }
        return HostSession::Environment;
    }
    if !seen_above {
        return HostSession::Unverified {
            runtime: ANTIGRAVITY,
            reason: format!(
                "the process table does not show what is above the agy process (pid {}), so whether it was itself started beneath another agy is unknown",
                host.pid
            ),
        };
    }
    match read_binding(dir, &host) {
        // Decided before the marker is looked at: beneath a process whose
        // hooks have named two conversations, a command that carries the
        // first one's id, or none, is no more the first one's than any other.
        Ok(Some(binding)) if binding.conflict.is_some() => HostSession::Conflict { host, binding },
        Ok(Some(binding)) if binding.pending.is_some() => HostSession::Unbound {
            reason: pending_reason(&binding),
            host,
        },
        Ok(Some(binding)) => match marker {
            // The marker never chooses a session. It can only show that this
            // command is not the bound conversation's.
            Some(marker) if !same_conversation(marker, &binding.conversation) => {
                HostSession::Mismatch {
                    host,
                    binding,
                    marker: marker.to_string(),
                }
            }
            _ => HostSession::Bound { host, binding },
        },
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
/// that cannot be read says nothing about a runtime: a session id in the
/// environment still names the session, as it did before host-bound
/// runtimes existed, and a terminal on stdin names nobody
/// ([`HostSession::Unseen`]). With the marker, an unreadable table is the
/// terminal sandbox and nobody is identified.
pub fn resolve_host_session() -> HostSession {
    let marker = marker_value();
    let table = match ProcessTable::ancestry(std::process::id()) {
        Ok(table) => table,
        Err(reason) if marker.is_some() => {
            return HostSession::Unverified {
                runtime: ANTIGRAVITY,
                reason: format!("the process table cannot be read ({})", reason),
            };
        }
        Err(reason) => {
            return HostSession::Unseen {
                reason: format!("the process table cannot be read ({})", reason),
            }
        }
    };
    let pid = std::process::id();
    // The binding store is consulted only when a host-bound runtime is the
    // nearest one; every other answer comes from the ancestry alone.
    let dir = match table.nearest_runtime(pid) {
        Some(host) if is_host_bound_runtime(host.runtime) => match host_sessions_dir() {
            Ok(dir) => dir,
            Err(reason) => return HostSession::Unbound { host, reason },
        },
        _ => PathBuf::new(),
    };
    host_session_from(&table, &dir, pid, marker.as_deref())
}

/// What refusing an unverified host session tells the reader to do.
pub fn unverified_message(reason: &str) -> String {
    format!(
        "this shell carries the Antigravity CLI's {marker} but cannot be shown to run under agy: {reason}. \
Inside agy's terminal sandbox the process table is not readable, so agent-do cannot tell which session this is and gives it none: \
neither a variable in the environment nor a terminal on stdin decides. agent-do identifies an Antigravity session only when its \
commands run outside that sandbox, which is a setting of the session (enableTerminalSandbox off; agy's auto mode turns it on). \
An allow rule such as command(agent-do) decides whether agy asks before running a command, not where the command runs. \
If this is not an Antigravity shell at all, unset {marker}.",
        marker = ANTIGRAVITY_MARKER_ENV,
        reason = reason
    )
}

/// Why a conversation that is on record and has not been taken leaves its
/// process unbound.
fn pending_reason(binding: &HostBinding) -> String {
    let (state, at) = binding
        .pending
        .as_ref()
        .map(|pending| (pending.state.as_str(), pending.at.as_str()))
        .unwrap_or(("unchecked", binding.bound_at.as_str()));
    let why = match state {
        "not-genuine" => "the process is not the Antigravity CLI agent-do trusts",
        "not-this-process" => "the process does not hold Antigravity's presence lock for it",
        "elsewhere" => "it is still bound to another running agy process",
        "unchecked" => "the checks that decide had not finished",
        _ => "the checks that decide could not be made",
    };
    format!(
        "its hook named conversation {} and that conversation has not been taken: as of {}, {}; its next hook event asks again",
        binding.conversation, at, why
    )
}

/// What refusing the operator's identity to a process whose ancestry could
/// not be seen says.
pub fn unseen_message(reason: &str) -> String {
    format!(
        "Manna session identity is not pinned, and Manna could not see what this process runs under: {reason}. \
A terminal on stdin makes a shell the operator's only when no agent runtime is above it, and that cannot be told here: \
a command an agent runs can hold its runtime's terminal and keep the process table from being read. \
So this is nobody. Run from your own terminal where `ps` works, start through an agent-do session hook, \
or export both MANNA_SESSION_ID and a secret MANNA_SESSION_TOKEN",
        reason = reason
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

/// What refusing a conflicted host session tells the reader to do.
pub fn conflict_message(host: &HostRuntime, binding: &HostBinding) -> String {
    let (second, at) = binding
        .conflict
        .as_ref()
        .map(|conflict| (conflict.conversation.as_str(), conflict.at.as_str()))
        .unwrap_or(("another conversation", "an earlier time"));
    format!(
        "this shell runs under the Antigravity CLI (agy pid {pid}), and that one process has run more than one conversation: \
its hooks named {first} first, then {second} at {at}. It makes no difference what the second is to the first \
(a subagent the session started, or any other conversation this process came to run): their commands run beneath \
the same process, and agent-do cannot tell which of them a command belongs to, whatever the command's environment says. \
So it gives none of them an identity here, for as long as this process runs: one agy process is one agent-do session. \
Nothing was changed for either conversation. To go on as one of them, end this agy process and resume that conversation \
in a process of its own (`agy --conversation <conversation id>`); its claims are still held by the same proof. \
A session that needs its agent-do identity does not start subagents.",
        pid = host.pid,
        first = binding.conversation,
        second = second,
        at = at
    )
}

/// What refusing a command whose marker names another conversation says.
pub fn mismatch_message(host: &HostRuntime, binding: &HostBinding, marker: &str) -> String {
    format!(
        "this command's {env} names conversation {marker}, and the agy process above it (pid {pid}) is bound to conversation {bound}. \
agent-do never lets that variable choose a session, and a command that is not the bound conversation's gets no identity. \
Nothing was changed by asking.",
        env = ANTIGRAVITY_MARKER_ENV,
        marker = marker,
        pid = host.pid,
        bound = binding.conversation
    )
}

/// What refusing a runtime started beneath a host-bound runtime says.
pub fn nested_message(inner: &HostRuntime, outer: &HostRuntime) -> String {
    let name = if inner.runtime == ANTIGRAVITY {
        "agy"
    } else {
        inner.runtime
    };
    format!(
        "this shell runs under {name} (pid {inner_pid}), which was itself started beneath the Antigravity CLI (agy pid {outer_pid}). \
An agy process's tree is one session, the conversation that process runs, and a runtime started inside it is not a session of its own: \
whatever names a session in this environment may have come through that agy process, a terminal on stdin here is agy's, \
and a session started from a tool could resume any conversation its launcher named. \
So agent-do gives this process no identity: not the environment's, not the operator's, and not a conversation's. \
Start {name} outside agy, or give a scripted lane an explicit MANNA_SESSION_ID and MANNA_SESSION_TOKEN.",
        name = name,
        inner_pid = inner.pid,
        outer_pid = outer.pid
    )
}

/// The runtime process a hook of `runtime` may bind: the nearest agent
/// runtime above the caller, when it is that runtime and the caller is one
/// of its own hook processes. Decided before any payload is looked at, so a
/// caller that is not a hook learns nothing about what it sent.
pub fn hook_host(runtime: &str) -> Result<HostRuntime, BindRefusal> {
    if !is_host_bound_runtime(runtime) {
        return Err(BindRefusal::new(
            "runtime",
            format!(
                "{} sessions ride the environment; only {} binds through its hook",
                runtime, ANTIGRAVITY
            ),
        ));
    }
    let table = ProcessTable::ancestry(std::process::id()).map_err(|error| {
        BindRefusal::new(
            "unavailable",
            format!(
                "cannot read the process table to find the agy process: {}",
                error
            ),
        )
    })?;
    let host = table
        .nearest_runtime(std::process::id())
        .filter(|host| host.runtime == runtime)
        .ok_or_else(|| {
            BindRefusal::new(
                "unavailable",
                "no agy process is the nearest agent runtime above this process; this is not an Antigravity CLI hook, and nothing was bound",
            )
        })?;
    if let Some(outer) = host_bound_above(&table, host.pid) {
        return Err(BindRefusal::new("nested", nested_message(&host, &outer)));
    }
    if !table.reaches_root(host.pid) {
        return Err(BindRefusal::new(
            "unavailable",
            format!(
                "the process table does not show what is above the agy process (pid {}), so whether it was itself started beneath another agy is unknown; nothing was bound",
                host.pid
            ),
        ));
    }
    hook_provenance(&host).map_err(|detail| {
        BindRefusal::new(
            "not-a-hook",
            format!(
                "identity --bind-hook is run by agy's own hooks and by nothing else: {}. agy starts its hooks in its own session \
and every tool command in a new one, so this is a command, not a hook. Nothing was read and nothing was bound; \
a session is whichever conversation agy's hooks named for its process, and no command chooses it.",
                detail
            ),
        )
    })?;
    Ok(host)
}

/// Bind the conversation named by a runtime hook payload to `host`, which
/// [`hook_host`] returned for this caller. The payload nominates; the
/// system witness decides.
pub fn bind_from_hook(
    host: &HostRuntime,
    payload: &serde_json::Value,
) -> Result<BindOutcome, BindRefusal> {
    let conversation = payload
        .get(ANTIGRAVITY_CONVERSATION_FIELD)
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .ok_or_else(|| {
            BindRefusal::new(
                "payload",
                format!(
                    "the hook payload carries no {}; nothing was bound",
                    ANTIGRAVITY_CONVERSATION_FIELD
                ),
            )
        })?;
    let event = payload
        .get(ANTIGRAVITY_EVENT_FIELD)
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty());
    let unavailable = |error: String| BindRefusal::new("unavailable", error);
    let dir = host_sessions_dir().map_err(unavailable)?;
    let witness = SystemWitness::for_runtime(host.runtime).map_err(unavailable)?;
    let outcome = bind_conversation(&dir, host, conversation, event, &witness)?;
    if outcome.changed {
        // A first bind is when an earlier process's record may have been
        // left behind; an unchanged one has nothing new to sweep after.
        prune_bindings(&dir, host.runtime);
    }
    Ok(outcome)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    const CONVERSATION: &str = "ec33ebf9-0cba-4100-8142-c61503f6c587";
    const OTHER: &str = "055a398f-db14-4c5f-abbb-1bf03f8120a7";
    const THIRD: &str = "11111111-2222-4333-8444-555555555555";

    fn gui_table(origin: &str, outer: &str) -> ProcessTable {
        table(&format!("10 1 Thu Nov 12 22:42:56 2026 {outer}\n20 10 Thu Nov 12 22:42:56 2026 {origin}\n30 20 Thu Nov 12 22:42:56 2026 manna-core\n"))
    }

    #[test]
    fn gui_operator_accepts_only_verified_gui_or_ssh_origins() {
        for origin in ["holy-ghostty", "sshd", "sshd-session"] {
            let table = gui_table(origin, "launchd");
            assert!(gui_operator_origin_from(&table, 30, |pid, requirement| {
                assert_eq!(pid, 20);
                assert!(requirement.contains("identifier"));
                Ok(())
            })
            .is_ok());
            assert!(
                gui_operator_origin_from(&table, 30, |_, _| Err("forged code".into())).is_err()
            );
        }
        assert!(gui_operator_origin_from(&gui_table("zsh", "launchd"), 30, |_, _| Ok(())).is_err());
    }

    #[test]
    fn gui_operator_rejects_agents_even_above_a_genuine_gui() {
        for runtime in ["claude", "codex", "agy", "opencode"] {
            let table = gui_table("holy-ghostty", runtime);
            assert!(gui_operator_origin_from(&table, 30, |_, _| panic!(
                "must refuse before code verification"
            ))
            .is_err());
            let table = gui_table(runtime, "holy-ghostty");
            assert!(gui_operator_origin_from(&table, 30, |_, _| panic!(
                "must refuse before code verification"
            ))
            .is_err());
        }
    }

    #[test]
    fn gui_operator_rejects_missing_cyclic_and_unseen_ancestry() {
        for text in ["", "30 99 Thu Nov 12 22:42:56 2026 manna-core\n", "30 20 Thu Nov 12 22:42:56 2026 manna-core\n20 30 Thu Nov 12 22:42:56 2026 holy-ghostty\n"] {
            assert!(gui_operator_origin_from(&table(text), 30, |_, _| panic!("unseen ancestry")).is_err());
        }
        assert!(gui_operator_session_guard(&HostSession::Environment).is_ok());
        assert!(gui_operator_session_guard(&HostSession::Unseen {
            reason: "fixture".into()
        })
        .is_err());
    }

    #[test]
    fn gui_operator_rejects_every_agent_marker_even_empty() {
        assert!(operator_environment_from(|_| false).is_ok());
        for marker in OPERATOR_AGENT_MARKERS {
            assert!(
                operator_environment_from(|name| name == *marker).is_err(),
                "{marker}"
            );
        }
    }

    /// A witness that says what the test tells it to.
    struct Witness {
        genuine: Result<(), String>,
        running: Vec<&'static str>,
        broken: bool,
        /// What is said of every other incarnation a record names.
        others_live: Option<bool>,
    }

    impl Witness {
        fn running(conversations: &[&'static str]) -> Self {
            Self {
                genuine: Ok(()),
                running: conversations.to_vec(),
                broken: false,
                others_live: Some(false),
            }
        }
    }

    impl RuntimeWitness for Witness {
        fn genuine(&self, _host: &HostRuntime) -> Result<(), String> {
            self.genuine.clone()
        }

        fn holds(&self, _host: &HostRuntime, conversation: &str) -> Result<bool, String> {
            if self.broken {
                return Err("the open files could not be listed".to_string());
            }
            Ok(self.running.contains(&conversation))
        }

        fn live(&self, _pid: u32, _start: &str) -> Option<bool> {
            self.others_live
        }
    }

    /// Bind with a witness that vouches for the process and for every
    /// conversation these tests name: what is exercised is the store's own
    /// rules. The witness's refusals have tests of their own.
    fn bind(
        dir: &Path,
        host: &HostRuntime,
        conversation: &'static str,
        event: Option<&str>,
    ) -> Result<BindOutcome, BindRefusal> {
        let witness = Witness::running(&[CONVERSATION, OTHER, THIRD]);
        bind_conversation(dir, host, conversation, event, &witness)
    }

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
        // Codex is nearest, but it was started beneath agy: it does not get
        // the environment's session (or a terminal's), with or without a
        // marker, and it is never the Antigravity conversation either.
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let outer = parsed.nearest_runtime(250).unwrap();
        bind(&dir, &outer, CONVERSATION, None).unwrap();
        for marker in [None, Some(CONVERSATION), Some(OTHER)] {
            match host_session_from(&parsed, &dir, 270, marker) {
                HostSession::Nested { inner, outer } => {
                    assert_eq!((inner.runtime, inner.pid), ("codex", 260));
                    assert_eq!((outer.runtime, outer.pid), (ANTIGRAVITY, 200));
                }
                other => panic!("a runtime beneath agy must be refused: {:?}", other),
            }
        }
        let message = nested_message(
            &parsed.nearest_runtime(270).unwrap(),
            &parsed.nearest_runtime(260).unwrap(),
        );
        assert!(
            message.contains("codex") && message.contains("agy pid 200"),
            "{}",
            message
        );
        // Another agy beneath agy is no more a session of its own than Codex
        // is, with or without a binding record of its own.
        let twice = table(
            "    1     0 Thu Nov 12 22:42:56 2026 /sbin/launchd
  200     1 Mon Nov 16 09:12:01 2026 agy
  250   200 Mon Nov 16 09:12:02 2026 /bin/zsh
  260   250 Mon Nov 16 09:12:03 2026 /Users/someone/.local/bin/agy
  270   260 Mon Nov 16 09:12:04 2026 /bin/bash
",
        );
        let inner_agy = twice.nearest_runtime(270).unwrap();
        assert_eq!((inner_agy.runtime, inner_agy.pid), (ANTIGRAVITY, 260));
        assert_eq!(host_bound_above(&twice, 260).unwrap().pid, 200);
        assert!(host_bound_above(&twice, 200).is_none());
        for bound in [false, true] {
            if bound {
                bind(&dir, &inner_agy, OTHER, None).unwrap();
            }
            match host_session_from(&twice, &dir, 270, Some(OTHER)) {
                HostSession::Nested { inner, outer } => {
                    assert_eq!((inner.runtime, inner.pid), (ANTIGRAVITY, 260));
                    assert_eq!(outer.pid, 200);
                }
                other => panic!("an agy beneath agy must be refused: {:?}", other),
            }
        }
        let message = nested_message(&inner_agy, &host_bound_above(&twice, 260).unwrap());
        assert!(
            message.contains("agy (pid 260)")
                && message.contains("was itself started beneath the Antigravity CLI (agy pid 200)"),
            "{}",
            message
        );
        // The outer agy's own commands are untouched by what runs beneath it.
        assert!(matches!(
            host_session_from(&twice, &dir, 250, Some(CONVERSATION)),
            HostSession::Bound { .. }
        ));
        // However deep the nesting, a host-bound runtime anywhere above decides.
        let deeper = table(
            "    1     0 Thu Nov 12 22:42:56 2026 /sbin/launchd
  200     1 Mon Nov 16 09:12:01 2026 agy
  250   200 Mon Nov 16 09:12:02 2026 /bin/zsh
  260   250 Mon Nov 16 09:12:03 2026 claude
  270   260 Mon Nov 16 09:12:04 2026 codex
  280   270 Mon Nov 16 09:12:05 2026 /bin/bash
",
        );
        assert!(matches!(
            host_session_from(&deeper, &dir, 280, None),
            HostSession::Nested { .. }
        ));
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

        let outcome = bind(&dir, &first, CONVERSATION, Some("SessionStart")).unwrap();
        assert!(outcome.changed && outcome.binding.conflict.is_none());
        let stored = read_binding(&dir, &first).unwrap().unwrap();
        assert_eq!(stored, outcome.binding);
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
    fn the_same_conversation_again_changes_nothing() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        bind(&dir, &runtime, CONVERSATION, None).unwrap();
        let same = bind(&dir, &runtime, CONVERSATION, Some("PreToolUse")).unwrap();
        assert!(!same.changed && same.binding.conflict.is_none());
        // An unchanged bind keeps the record it found.
        assert_eq!(same.binding.event, None);
        // Letter case is not a second conversation, and the same
        // conversation again asks the witness nothing: one that would refuse
        // everything changes nothing.
        let upper = CONVERSATION.to_ascii_uppercase();
        let nobody = Witness {
            genuine: Err("not asked".to_string()),
            running: Vec::new(),
            broken: true,
            others_live: Some(false),
        };
        let cased = bind_conversation(&dir, &runtime, &upper, None, &nobody).unwrap();
        assert!(!cased.changed && cased.binding.conflict.is_none());
        assert_eq!(cased.binding.conversation, CONVERSATION);
    }

    #[test]
    fn a_second_conversation_the_process_runs_conflicts_and_never_rebinds() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, Some("SessionStart")).unwrap();

        let refusal = bind(&dir, &runtime, OTHER, Some("PreToolUse")).unwrap_err();
        assert_eq!(refusal.state, "conflict");
        assert!(
            refusal.message.contains(CONVERSATION)
                && refusal.message.contains(OTHER)
                && refusal.message.contains("agy --conversation"),
            "{}",
            refusal.message
        );
        // The first conversation stays on the record; the second is the conflict.
        let stored = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(stored.conversation, CONVERSATION);
        let conflict = stored.conflict.clone().unwrap();
        assert_eq!(conflict.conversation, OTHER);
        assert_eq!(conflict.event.as_deref(), Some("PreToolUse"));

        // Nobody is identified beneath that process: not the first
        // conversation's command, not the second's, not one with no marker.
        for marker in [Some(CONVERSATION), Some(OTHER), None] {
            match host_session_from(&parsed, &dir, 301, marker) {
                HostSession::Conflict { host, binding } => {
                    assert_eq!(host.pid, 200);
                    assert_eq!(binding.conflict.as_ref().unwrap().conversation, OTHER);
                }
                other => panic!("a conflicted process must identify nobody: {:?}", other),
            }
        }

        // It is never cleared: the first conversation again, the second
        // again, a third. The record keeps the conflict it first recorded.
        for again in [CONVERSATION, OTHER, THIRD] {
            let refusal = bind(&dir, &runtime, again, Some("Stop")).unwrap_err();
            assert_eq!(refusal.state, "conflict", "{} was not refused", again);
            assert_eq!(read_binding(&dir, &runtime).unwrap().unwrap(), stored);
        }

        // Another process (the same conversation resumed, or the second one
        // started on its own) has its own record and is unaffected.
        let resumed = host(260, "Mon Nov 16 10:00:00 2026");
        let fresh = bind(&dir, &resumed, CONVERSATION, Some("PreInvocation")).unwrap();
        assert!(fresh.changed && fresh.binding.conflict.is_none());
        // And a later incarnation with the conflicted process's pid starts clean.
        let recycled = host(200, "Mon Nov 16 12:00:00 2026");
        let clean = bind(&dir, &recycled, OTHER, None).unwrap();
        assert!(clean.changed && clean.binding.conflict.is_none());
        assert_eq!(clean.binding.conversation, OTHER);
    }

    /// Every marker a command beneath the process could carry: its own
    /// conversation's, the other one's, and none at all.
    fn nobody_is_identified(parsed: &ProcessTable, dir: &Path, first: &str, second: &str) {
        for marker in [Some(first), Some(second), None] {
            match host_session_from(parsed, dir, 301, marker) {
                HostSession::Conflict { host, binding } => {
                    assert_eq!(host.pid, 200);
                    assert_eq!(binding.conversation, first);
                    assert_eq!(binding.conflict.as_ref().unwrap().conversation, second);
                }
                other => panic!(
                    "with marker {:?} a process that has met a second conversation must identify nobody: {:?}",
                    marker, other
                ),
            }
        }
    }

    #[test]
    fn a_conversation_the_process_only_hosts_ends_identity_beneath_it() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        // The process runs CONVERSATION and holds no lock for anything else:
        // OTHER is a subagent's conversation, hosted inside it.
        let witness = Witness::running(&[CONVERSATION]);
        let bound = bind_conversation(&dir, &runtime, CONVERSATION, Some("SessionStart"), &witness)
            .unwrap();
        assert!(bound.changed && bound.binding.pending.is_none());
        // Before the subagent exists, its parent's command is its parent's,
        // with the marker agy sets or with none.
        for marker in [Some(CONVERSATION), None] {
            assert!(matches!(
                host_session_from(&parsed, &dir, 301, marker),
                HostSession::Bound { .. }
            ));
        }

        // The subagent's first event. It is recorded without asking the
        // system anything: a witness that would refuse or fail every
        // question changes nothing about the outcome.
        let unasked = Witness {
            genuine: Err("not asked".to_string()),
            running: Vec::new(),
            broken: true,
            others_live: None,
        };
        let refusal =
            bind_conversation(&dir, &runtime, OTHER, Some("SessionStart"), &unasked).unwrap_err();
        assert_eq!(refusal.state, "conflict");
        assert!(
            refusal.message.contains(CONVERSATION)
                && refusal.message.contains(OTHER)
                && refusal.message.contains("subagent"),
            "{}",
            refusal.message
        );
        let stored = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(stored.conversation, CONVERSATION);
        assert_eq!(stored.conflict.as_ref().unwrap().conversation, OTHER);
        assert_eq!(stored.version, BINDING_VERSION);

        // The finding: the subagent's command with its marker removed, or
        // rewritten to its parent's, was the parent. Now it is nobody, and
        // so is every other command beneath that process.
        nobody_is_identified(&parsed, &dir, CONVERSATION, OTHER);

        // Never cleared: the parent's next event, the subagent's, a third.
        for again in [CONVERSATION, OTHER, THIRD] {
            let refusal =
                bind_conversation(&dir, &runtime, again, Some("Stop"), &witness).unwrap_err();
            assert_eq!(refusal.state, "conflict", "{} was not refused", again);
            assert_eq!(read_binding(&dir, &runtime).unwrap().unwrap(), stored);
        }

        // The parent resumed in a process of its own, once this one has
        // ended, is itself again.
        let resumed = host(260, "Mon Nov 16 10:00:00 2026");
        let fresh = bind_conversation(
            &dir,
            &resumed,
            CONVERSATION,
            Some("PreInvocation"),
            &witness,
        )
        .unwrap();
        assert!(fresh.changed && fresh.binding.conflict.is_none());
    }

    #[test]
    fn a_hosted_conversation_named_first_is_never_taken_and_still_counts() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        let witness = Witness::running(&[CONVERSATION]);

        // The first event this process's hooks deliver is the subagent's
        // (its parent's earlier ones were refused, or the hook is new here).
        let refusal =
            bind_conversation(&dir, &runtime, OTHER, Some("SessionStart"), &witness).unwrap_err();
        assert_eq!(refusal.state, "not-this-process");
        assert!(refusal.message.contains(OTHER) && refusal.message.contains("presence lock"));
        // It is on record, pending, and identifies nobody.
        let noted = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(noted.conversation, OTHER);
        assert_eq!(
            noted.pending.as_ref().map(|pending| pending.state.as_str()),
            Some("not-this-process")
        );
        for marker in [Some(OTHER), Some(CONVERSATION), None] {
            match host_session_from(&parsed, &dir, 301, marker) {
                HostSession::Unbound { reason, .. } => assert!(
                    reason.contains(OTHER) && reason.contains("presence lock"),
                    "{}",
                    reason
                ),
                other => panic!("a pending conversation must identify nobody: {:?}", other),
            }
        }
        // Asked again, it is still not taken, and the record is not rewritten.
        assert_eq!(
            bind_conversation(&dir, &runtime, OTHER, Some("PreInvocation"), &witness)
                .unwrap_err()
                .state,
            "not-this-process"
        );
        assert_eq!(read_binding(&dir, &runtime).unwrap().unwrap(), noted);

        // Then the conversation the process really runs is named. It is a
        // second conversation here, so it is not taken either: had the first
        // been forgotten, the subagent's command already running beneath
        // this process would have become its parent.
        let refusal = bind_conversation(
            &dir,
            &runtime,
            CONVERSATION,
            Some("PreInvocation"),
            &witness,
        )
        .unwrap_err();
        assert_eq!(refusal.state, "conflict");
        nobody_is_identified(&parsed, &dir, OTHER, CONVERSATION);
    }

    #[test]
    fn a_conversation_named_before_it_can_be_shown_is_taken_once_it_can() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();

        // Its lock does not show yet, then the listing fails, then it shows.
        let not_yet = Witness::running(&[]);
        let first = bind_conversation(&dir, &runtime, CONVERSATION, Some("SessionStart"), &not_yet)
            .unwrap_err();
        assert_eq!(first.state, "not-this-process");
        let blind = Witness {
            broken: true,
            ..Witness::running(&[])
        };
        let second = bind_conversation(&dir, &runtime, CONVERSATION, Some("PreInvocation"), &blind)
            .unwrap_err();
        assert_eq!(second.state, "unavailable");
        let noted = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(
            noted.pending.as_ref().map(|pending| pending.state.as_str()),
            Some("unavailable")
        );
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, Some(CONVERSATION)),
            HostSession::Unbound { .. }
        ));

        // The same conversation is not a second one: it is taken.
        let taken = bind(&dir, &runtime, CONVERSATION, Some("PreToolUse")).unwrap();
        assert!(
            taken.changed && taken.binding.pending.is_none() && taken.binding.conflict.is_none()
        );
        assert_eq!(taken.binding.event.as_deref(), Some("PreToolUse"));
        match host_session_from(&parsed, &dir, 301, Some(CONVERSATION)) {
            HostSession::Bound { binding, .. } => assert_eq!(binding, taken.binding),
            other => panic!("once shown, the conversation must resolve: {:?}", other),
        }
    }

    #[test]
    fn a_version_two_record_says_what_it_said() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, Some("SessionStart")).unwrap();
        let path = binding_path(&dir, ANTIGRAVITY, 200);
        let mut value: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();

        // A taken conversation, as the build before `pending` wrote it.
        value["version"] = serde_json::json!(2);
        fs::write(&path, value.to_string()).unwrap();
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, None),
            HostSession::Bound { .. }
        ));
        // The same conversation again leaves the older record as it is.
        assert!(!bind(&dir, &runtime, CONVERSATION, None).unwrap().changed);
        assert_eq!(read_binding(&dir, &runtime).unwrap().unwrap().version, 2);

        // Its conflict is not forgotten because the format moved on.
        value["conflict"] =
            serde_json::json!({ "conversation": OTHER, "at": "2026-11-16T00:00:00Z" });
        fs::write(&path, value.to_string()).unwrap();
        nobody_is_identified(&parsed, &dir, CONVERSATION, OTHER);
        assert_eq!(
            bind(&dir, &runtime, CONVERSATION, None).unwrap_err().state,
            "conflict"
        );

        // And an unconflicted one that meets a second conversation is
        // rewritten in the current format with the conflict on it.
        value.as_object_mut().unwrap().remove("conflict");
        fs::write(&path, value.to_string()).unwrap();
        assert_eq!(
            bind(&dir, &runtime, THIRD, Some("SessionStart"))
                .unwrap_err()
                .state,
            "conflict"
        );
        let stored = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(stored.version, BINDING_VERSION);
        assert_eq!(stored.conflict.unwrap().conversation, THIRD);
    }

    #[test]
    fn a_conversation_is_one_process_at_a_time() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let first = host(200, "Mon Nov 16 09:12:01 2026");
        let second = host(260, "Mon Nov 16 10:00:00 2026");
        bind(&dir, &first, CONVERSATION, Some("SessionStart")).unwrap();

        // The first process is still running: the same conversation, really
        // run by a second process too, is not taken there.
        let while_live = Witness {
            others_live: Some(true),
            ..Witness::running(&[CONVERSATION, OTHER, THIRD])
        };
        let refusal = bind_conversation(
            &dir,
            &second,
            CONVERSATION,
            Some("PreInvocation"),
            &while_live,
        )
        .unwrap_err();
        assert_eq!(refusal.state, "elsewhere");
        assert!(
            refusal.message.contains("pid 200") && refusal.message.contains(CONVERSATION),
            "{}",
            refusal.message
        );
        // It is on record for the second process as named and not taken.
        let pending_state = |runtime: &HostRuntime| {
            read_binding(&dir, runtime)
                .unwrap()
                .unwrap()
                .pending
                .map(|pending| pending.state)
        };
        assert_eq!(pending_state(&second).as_deref(), Some("elsewhere"));
        // A conversation nobody else holds is taken as ever, by a process
        // that has named no other.
        let apart = host(261, "Mon Nov 16 10:00:30 2026");
        assert!(bind_conversation(&dir, &apart, OTHER, None, &while_live).is_ok());
        fs::remove_file(binding_path(&dir, ANTIGRAVITY, 261)).unwrap();

        // Whether the first is still running cannot be told: nothing is
        // taken on a guess.
        let unknown = Witness {
            others_live: None,
            ..Witness::running(&[CONVERSATION])
        };
        let refusal = bind_conversation(&dir, &second, CONVERSATION, None, &unknown).unwrap_err();
        assert_eq!(refusal.state, "unavailable");
        assert_eq!(pending_state(&second).as_deref(), Some("unavailable"));

        // A process that only has the conversation pending holds nothing: a
        // third process waiting on the same conversation is refused for the
        // first one's sake, never for the second's.
        let waiting = host(262, "Mon Nov 16 10:01:00 2026");
        let refusal =
            bind_conversation(&dir, &waiting, CONVERSATION, None, &while_live).unwrap_err();
        assert_eq!(refusal.state, "elsewhere");
        assert!(refusal.message.contains("pid 200"), "{}", refusal.message);
        fs::remove_file(binding_path(&dir, ANTIGRAVITY, 200)).unwrap();
        // With the first one's record gone, both are waiting on nobody: the
        // one whose event comes first takes it, and then the other is kept out.
        let taken = bind_conversation(&dir, &waiting, CONVERSATION, None, &while_live).unwrap();
        assert!(taken.changed);
        let refusal =
            bind_conversation(&dir, &second, CONVERSATION, None, &while_live).unwrap_err();
        assert_eq!(refusal.state, "elsewhere");
        assert!(refusal.message.contains("pid 262"), "{}", refusal.message);
        fs::remove_file(binding_path(&dir, ANTIGRAVITY, 262)).unwrap();

        // The earlier processes have ended: this is a resume, and it binds.
        let resumed = bind(&dir, &second, CONVERSATION, Some("PreInvocation")).unwrap();
        assert!(
            resumed.changed
                && resumed.binding.conflict.is_none()
                && resumed.binding.pending.is_none()
        );

        // A process that came to run the conversation as its second one (and
        // is conflicted by it) holds it just the same while it runs.
        let third = host(300, "Mon Nov 16 11:00:00 2026");
        bind(&dir, &third, OTHER, None).unwrap();
        assert_eq!(
            bind(&dir, &third, THIRD, None).unwrap_err().state,
            "conflict"
        );
        let fourth = host(340, "Mon Nov 16 11:30:00 2026");
        let refusal = bind_conversation(&dir, &fourth, THIRD, None, &while_live).unwrap_err();
        assert_eq!(refusal.state, "elsewhere");
        assert!(refusal.message.contains("pid 300"), "{}", refusal.message);
        // The same process naming its own conversation again is never
        // "elsewhere": the unchanged path asks nothing.
        assert!(
            !bind_conversation(&dir, &second, CONVERSATION, None, &while_live)
                .unwrap()
                .changed
        );
    }

    #[test]
    fn a_process_that_is_not_the_runtime_is_never_bound() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        // Something named agy that even holds the conversation's lock open.
        let impostor = Witness {
            genuine: Err(
                "pid 200 runs /bin/bash, which does not satisfy the code requirement".to_string(),
            ),
            running: vec![CONVERSATION],
            broken: false,
            others_live: Some(false),
        };
        let refusal = bind_conversation(
            &dir,
            &runtime,
            CONVERSATION,
            Some("SessionStart"),
            &impostor,
        )
        .unwrap_err();
        assert_eq!(refusal.state, "not-genuine");
        assert!(
            refusal.message.contains("/bin/bash")
                && refusal.message.contains("A name proves nothing"),
            "{}",
            refusal.message
        );
        // What its hook named is on record and was not taken: nobody is
        // identified beneath it, and no running process is kept out of the
        // conversation by it.
        let noted = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(
            noted.pending.as_ref().map(|pending| pending.state.as_str()),
            Some("not-genuine")
        );
        match host_session_from(&parsed, &dir, 301, Some(CONVERSATION)) {
            HostSession::Unbound { reason, .. } => {
                assert!(reason.contains("not the Antigravity CLI"), "{}", reason)
            }
            other => panic!(
                "a process that is not the runtime must stay unbound: {:?}",
                other
            ),
        }
        let real = host(260, "Mon Nov 16 10:00:00 2026");
        let while_live = Witness {
            others_live: Some(true),
            ..Witness::running(&[CONVERSATION])
        };
        assert!(
            bind_conversation(&dir, &real, CONVERSATION, None, &while_live)
                .unwrap()
                .changed
        );
    }

    #[test]
    fn a_check_that_cannot_be_made_takes_nothing() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        let blind = Witness {
            genuine: Ok(()),
            running: Vec::new(),
            broken: true,
            others_live: Some(false),
        };
        // No binding yet: nothing is taken on a guess.
        let refusal = bind_conversation(&dir, &runtime, CONVERSATION, None, &blind).unwrap_err();
        assert_eq!(refusal.state, "unavailable");
        assert!(refusal.message.contains("could not be checked"));
        let noted = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(
            noted.pending.as_ref().map(|pending| pending.state.as_str()),
            Some("unavailable")
        );
        // Bound already: a second conversation needs no check to be a
        // second conversation. A system that answers nothing cannot delay
        // or lose the record of it.
        let bound = bind(&dir, &runtime, CONVERSATION, None).unwrap();
        assert!(bound.changed);
        let refusal =
            bind_conversation(&dir, &runtime, OTHER, Some("PreToolUse"), &blind).unwrap_err();
        assert_eq!(refusal.state, "conflict");
        let stored = read_binding(&dir, &runtime).unwrap().unwrap();
        assert_eq!(stored.conversation, CONVERSATION);
        assert_eq!(stored.conflict.unwrap().conversation, OTHER);
    }

    #[test]
    fn a_marker_only_ever_takes_identity_away() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, None).unwrap();

        // No marker, or the bound conversation's (in any letter case): bound.
        let upper = CONVERSATION.to_ascii_uppercase();
        for marker in [None, Some(CONVERSATION), Some(upper.as_str())] {
            match host_session_from(&parsed, &dir, 301, marker) {
                HostSession::Bound { binding, .. } => {
                    assert_eq!(binding.conversation, CONVERSATION)
                }
                other => panic!("expected bound with marker {:?}, got {:?}", marker, other),
            }
        }
        // Another conversation's marker, or something that is no id at all:
        // refused, and never resolved as the conversation the marker names.
        for marker in [OTHER, "gemini-3.6-flash-medium", "claude-0123456789abcdef"] {
            match host_session_from(&parsed, &dir, 301, Some(marker)) {
                HostSession::Mismatch {
                    binding,
                    marker: carried,
                    ..
                } => {
                    assert_eq!(binding.conversation, CONVERSATION);
                    assert_eq!(carried, marker);
                }
                other => panic!("marker {:?} must be refused, got {:?}", marker, other),
            }
        }
        // Looking changed nothing: the record is as the hook left it.
        let stored = read_binding(&dir, &runtime).unwrap().unwrap();
        assert!(stored.conversation == CONVERSATION && stored.conflict.is_none());
        let message = mismatch_message(&runtime, &stored, OTHER);
        assert!(
            message.contains(ANTIGRAVITY_MARKER_ENV)
                && message.contains(OTHER)
                && message.contains(CONVERSATION),
            "{}",
            message
        );
    }

    #[test]
    fn a_record_that_cannot_be_read_binds_nobody_and_is_replaced_by_the_hook() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let runtime = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, None).unwrap();
        let path = binding_path(&dir, ANTIGRAVITY, 200);

        // The format before `conflict` existed: this build does not read it.
        let mut value: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        value["version"] = serde_json::json!(1);
        fs::write(&path, value.to_string()).unwrap();
        match host_session_from(&parsed, &dir, 301, None) {
            HostSession::Unbound { reason, .. } => {
                assert!(reason.contains("unsupported"), "{}", reason)
            }
            other => panic!("an older record must not resolve: {:?}", other),
        }
        // A conflict naming something that is not a conversation id.
        value["version"] = serde_json::json!(BINDING_VERSION);
        value["conflict"] = serde_json::json!({ "conversation": "not-an-id", "at": "now" });
        fs::write(&path, value.to_string()).unwrap();
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, None),
            HostSession::Unbound { .. }
        ));
        // The hook's next bind replaces what could not be read.
        let outcome = bind(&dir, &runtime, OTHER, Some("PreInvocation")).unwrap();
        assert!(outcome.changed && outcome.binding.conflict.is_none());
        assert_eq!(
            read_binding(&dir, &runtime).unwrap().unwrap().conversation,
            OTHER
        );
    }

    #[test]
    fn an_ancestry_that_cannot_be_seen_is_not_a_clean_one() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let whole = table(NESTED);
        assert!(whole.reaches_root(301) && whole.reaches_root(400) && whole.reaches_root(50));
        assert!(!whole.reaches_root(999));

        // A plain shell with nothing above it but tmux and launchd, all of
        // it shown: the environment path, where a terminal is the operator's.
        assert_eq!(
            host_session_from(&whole, &dir, 50, None),
            HostSession::Environment
        );
        // The caller is not in its own table at all (`ps` could not be
        // started, or said nothing): what is above it is unknown.
        let nothing = table("");
        assert!(matches!(
            host_session_from(&nothing, &dir, 301, None),
            HostSession::Unseen { .. }
        ));
        // With agy's marker the same blindness is the terminal sandbox.
        assert!(matches!(
            host_session_from(&nothing, &dir, 301, Some(CONVERSATION)),
            HostSession::Unverified { .. }
        ));

        // The chain stops below the root: the tool and its shell are shown
        // and the shell's parent (the agy process) is not.
        let cut_below_agy = table(
            "  300   200 Mon Nov 16 09:12:05 2026 /bin/zsh
  301   300 Mon Nov  2 09:12:06 2026 /Users/someone/Application Support/tool
",
        );
        assert!(!cut_below_agy.reaches_root(301));
        assert!(matches!(
            host_session_from(&cut_below_agy, &dir, 301, None),
            HostSession::Unseen { .. }
        ));

        // Claude is the nearest runtime and what is above it is not shown:
        // an agy there would make this a nested session, so it is not the
        // environment path with a terminal either.
        let cut_above_claude = table(
            "  100    50 Mon Nov 16 09:11:52 2026 /opt/homebrew/bin/claude
  400   100 Mon Nov 16 09:13:00 2026 -zsh
",
        );
        match host_session_from(&cut_above_claude, &dir, 400, None) {
            HostSession::Unseen { reason } => assert!(reason.contains("claude"), "{}", reason),
            other => panic!(
                "an unseen ancestry above claude must be unseen: {:?}",
                other
            ),
        }

        // agy is the nearest runtime and what is above it is not shown: it
        // may itself have been started beneath another agy. Nobody.
        let cut_above_agy = table(
            "  200   150 Mon Nov 16 09:12:01 2026 /Users/someone/.local/bin/agy
  300   200 Mon Nov 16 09:12:05 2026 /bin/zsh
  301   300 Mon Nov  2 09:12:06 2026 /Users/someone/Application Support/tool
",
        );
        let runtime = cut_above_agy.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, None).unwrap();
        for marker in [None, Some(CONVERSATION)] {
            match host_session_from(&cut_above_agy, &dir, 301, marker) {
                HostSession::Unverified { reason, .. } => {
                    assert!(reason.contains("above the agy process"), "{}", reason)
                }
                other => panic!(
                    "a bound agy whose own ancestry is unseen identifies nobody: {:?}",
                    other
                ),
            }
        }
        // The same process with its ancestry shown is bound as ever.
        assert!(matches!(
            host_session_from(&whole, &dir, 301, None),
            HostSession::Bound { .. }
        ));

        let message = unseen_message("the process table cannot be read (fork failed)");
        assert!(
            message.contains("fork failed")
                && message.contains("operator")
                && message.contains("MANNA_SESSION_TOKEN"),
            "{}",
            message
        );
    }

    #[cfg(unix)]
    #[test]
    fn the_bind_lock_is_private_and_binds_do_not_interleave() {
        use std::os::unix::fs::PermissionsExt;
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        // Two conversations racing for one process: one is named first and
        // the other is the conflict, whichever thread wins. The first is
        // taken only if its checks finished before the second was named;
        // either way the second is on the record and nobody is identified.
        let workers: Vec<_> = [CONVERSATION, OTHER]
            .into_iter()
            .map(|conversation| {
                let dir = dir.clone();
                let runtime = runtime.clone();
                std::thread::spawn(move || bind(&dir, &runtime, conversation, None))
            })
            .collect();
        let outcomes: Vec<_> = workers
            .into_iter()
            .map(|worker| worker.join().unwrap())
            .collect();
        assert!(outcomes.iter().filter(|outcome| outcome.is_ok()).count() <= 1);
        assert!(outcomes
            .iter()
            .filter_map(|outcome| outcome.as_ref().err())
            .all(|refusal| refusal.state == "conflict"));
        assert!(outcomes.iter().any(|outcome| outcome.is_err()));
        let stored = read_binding(&dir, &runtime).unwrap().unwrap();
        let conflict = stored
            .conflict
            .clone()
            .expect("the second bind is recorded, never lost");
        let pair = [stored.conversation.as_str(), conflict.conversation.as_str()];
        assert!(
            pair == [CONVERSATION, OTHER] || pair == [OTHER, CONVERSATION],
            "{:?}",
            pair
        );
        for outcome in outcomes.iter().flatten() {
            // The one that was taken is the one named first.
            assert_eq!(outcome.binding.conversation, stored.conversation);
        }
        let lock = dir.join(ANTIGRAVITY).join(".lock");
        assert_eq!(
            fs::metadata(&lock).unwrap().permissions().mode() & 0o777,
            0o600
        );
        // The lock file is never mistaken for a binding.
        prune_bindings_where(&dir, ANTIGRAVITY, |_, _| false);
        assert!(lock.exists());
    }

    #[cfg(unix)]
    #[test]
    fn a_hook_shares_the_runtime_session_and_a_command_cannot() {
        let me = std::process::id();
        let mine = session_of(me).expect("getsid answers for this process");
        // A plain child is forked into this session, as agy forks its hooks.
        let mut child = Command::new("sleep")
            .arg("5")
            .spawn()
            .expect("a child to ask about");
        assert_eq!(session_of(child.id()), Ok(mine));
        child.kill().unwrap();
        child.wait().unwrap();
        // This process stands in for the runtime: a caller in its session passes.
        assert_eq!(hook_provenance(&host(me, "any")), Ok(()));
        // A process in another session (init leads its own) is not a hook of
        // it, and the refusal names both sessions.
        if mine != 1 {
            assert_eq!(session_of(1), Ok(1));
            let refusal = hook_provenance(&host(1, "any")).unwrap_err();
            assert!(
                refusal.contains(&format!("session {}", mine)) && refusal.contains("session 1"),
                "{}",
                refusal
            );
        }
        // A pid that names no process answers with an error, never a match.
        let mut ended = Command::new("true").spawn().unwrap();
        let gone = ended.id();
        ended.wait().unwrap();
        assert!(session_of(gone).is_err());
        assert!(hook_provenance(&host(gone, "any")).is_err());
    }

    #[test]
    fn a_label_is_never_bound() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        let error = bind(&dir, &runtime, "gemini-3.6-flash-medium", None).unwrap_err();
        assert_eq!(error.state, "payload");
        assert!(
            error.message.contains("conversation UUID"),
            "{}",
            error.message
        );
        assert_eq!(read_binding(&dir, &runtime), Ok(None));
    }

    #[cfg(unix)]
    #[test]
    fn a_binding_others_can_read_or_that_is_a_symlink_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let runtime = host(200, "Mon Nov 16 09:12:01 2026");
        bind(&dir, &runtime, CONVERSATION, None).unwrap();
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
        bind(&dir, &runtime, CONVERSATION, None).unwrap();
        let path = binding_path(&dir, ANTIGRAVITY, 200);

        let mut value: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        value["conversation"] = serde_json::json!("claude-0123456789abcdef");
        fs::write(&path, value.to_string()).unwrap();
        match host_session_from(&parsed, &dir, 301, None) {
            HostSession::Unbound { reason, .. } => {
                assert!(reason.contains("malformed"), "{}", reason)
            }
            other => panic!("a label in the binding must not resolve: {:?}", other),
        }

        value["conversation"] = serde_json::json!(CONVERSATION);
        value["pid"] = serde_json::json!(999);
        fs::write(&path, value.to_string()).unwrap();
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, None),
            HostSession::Unbound { .. }
        ));
    }

    #[test]
    fn host_session_follows_the_nearest_runtime() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        // Under agy with nothing bound: unbound, never the environment.
        match host_session_from(&parsed, &dir, 301, None) {
            HostSession::Unbound { host, .. } => assert_eq!(host.pid, 200),
            other => panic!("expected unbound, got {:?}", other),
        }
        let runtime = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, Some("SessionStart")).unwrap();
        match host_session_from(&parsed, &dir, 301, None) {
            HostSession::Bound { binding, .. } => assert_eq!(binding.conversation, CONVERSATION),
            other => panic!("expected bound, got {:?}", other),
        }
        // The Claude session's own tool, and a shell under no runtime, are untouched.
        assert_eq!(
            host_session_from(&parsed, &dir, 400, None),
            HostSession::Environment
        );
        assert_eq!(
            host_session_from(&parsed, &dir, 50, None),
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
        match host_session_from(&parsed, &dir, 50, Some(OTHER)) {
            HostSession::Unverified { runtime, .. } => assert_eq!(runtime, ANTIGRAVITY),
            other => panic!("expected unverified, got {:?}", other),
        }
        assert_eq!(
            host_session_from(&parsed, &dir, 50, None),
            HostSession::Environment
        );
        // A pid the table does not show at all (a namespace that hides the host).
        assert!(matches!(
            host_session_from(&parsed, &dir, 999, Some(OTHER)),
            HostSession::Unverified { .. }
        ));
        // Under agy a marker never stands in for a binding: with nothing
        // bound the process is unbound whatever the marker says, and once a
        // hook has bound the conversation the marker names, it agrees.
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, Some(CONVERSATION)),
            HostSession::Unbound { .. }
        ));
        let runtime = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &runtime, CONVERSATION, None).unwrap();
        assert!(matches!(
            host_session_from(&parsed, &dir, 301, Some(CONVERSATION)),
            HostSession::Bound { .. }
        ));
        // The refusal names the marker, the setting that decides, and the
        // way out for a shell that is not Antigravity's at all. It does not
        // offer an allow rule as a way out of the sandbox.
        let message = unverified_message("the process table cannot be read");
        assert!(
            message.contains(ANTIGRAVITY_MARKER_ENV)
                && message.contains("outside that sandbox")
                && message.contains("enableTerminalSandbox")
                && message.contains("not where the command runs")
                && message.contains("unset"),
            "{}",
            message
        );
    }

    #[test]
    fn pruning_removes_only_dead_incarnations() {
        let temp = TempDir::new().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        let parsed = table(NESTED);
        let live = parsed.nearest_runtime(301).unwrap();
        bind(&dir, &live, CONVERSATION, None).unwrap();
        bind(&dir, &host(777, "Mon Nov 16 08:00:00 2026"), OTHER, None).unwrap();
        // A pid that is alive again as another process.
        bind(&dir, &host(150, "Sun Nov 15 08:00:00 2026"), OTHER, None).unwrap();
        prune_bindings_where(&dir, ANTIGRAVITY, |pid, start| {
            !parsed.is_incarnation(pid, start)
        });
        assert!(binding_path(&dir, ANTIGRAVITY, 200).exists());
        assert!(!binding_path(&dir, ANTIGRAVITY, 777).exists());
        assert!(!binding_path(&dir, ANTIGRAVITY, 150).exists());
    }

    #[test]
    fn the_trust_record_is_read_strictly_or_not_at_all() {
        let temp = TempDir::new().unwrap();
        let path = temp
            .path()
            .canonicalize()
            .unwrap()
            .join("host-runtimes.json");
        // No record: the defaults apply.
        assert_eq!(
            load_runtime_trust(&path, ANTIGRAVITY),
            Ok(RuntimeTrust::default())
        );
        fs::write(
            &path,
            r#"{"version": 1, "antigravity": {"code_requirement": "identifier \"com.apple.bash\" and anchor apple", "app_data_dir": "/tmp/state"}, "claude": null}"#,
        )
        .unwrap();
        let trust = load_runtime_trust(&path, ANTIGRAVITY).unwrap();
        assert_eq!(
            trust.code_requirement.as_deref(),
            Some("identifier \"com.apple.bash\" and anchor apple")
        );
        assert_eq!(trust.app_data_dir, Some(PathBuf::from("/tmp/state")));
        // A runtime the record does not mention, or mentions as null.
        assert_eq!(
            load_runtime_trust(&path, "codex"),
            Ok(RuntimeTrust::default())
        );
        assert_eq!(
            load_runtime_trust(&path, "claude"),
            Ok(RuntimeTrust::default())
        );
        // A record that cannot be read as one is an error, never a default.
        fs::write(&path, "not json").unwrap();
        assert!(load_runtime_trust(&path, ANTIGRAVITY)
            .unwrap_err()
            .contains("invalid"));
        fs::write(&path, r#"{"antigravity": {"app_data_dir": 7}}"#).unwrap();
        assert!(load_runtime_trust(&path, ANTIGRAVITY)
            .unwrap_err()
            .contains("antigravity entry"));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::write(&path, r#"{"antigravity": {}}"#).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o664)).unwrap();
            assert!(load_runtime_trust(&path, ANTIGRAVITY)
                .unwrap_err()
                .contains("writable by group or others"));
        }
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn the_system_witness_reads_code_and_open_files_from_the_kernel() {
        let temp = TempDir::new().unwrap();
        let app = temp.path().canonicalize().unwrap();
        fs::create_dir_all(app.join("presence")).unwrap();
        let lock = presence_lock(&app, CONVERSATION);
        fs::write(&lock, "").unwrap();
        // A process that holds that conversation's presence lock open and
        // runs Apple's sleep, not the Antigravity CLI.
        let mut child = Command::new("/bin/sleep")
            .arg("30")
            .stdin(fs::File::open(&lock).unwrap())
            .spawn()
            .unwrap();
        let process = host(child.id(), "any");

        let witness = SystemWitness {
            code_requirement: "identifier \"com.apple.sleep\" and anchor apple".to_string(),
            app_data_dir: app.clone(),
        };
        let genuine = witness.genuine(&process);
        let holds = witness.holds(&process, CONVERSATION);
        let other = witness.holds(&process, OTHER);
        // Held against the code the Antigravity CLI must be, it is not it,
        // whatever it is called and whatever it holds open.
        let google = SystemWitness {
            code_requirement: ANTIGRAVITY_CODE_REQUIREMENT.to_string(),
            app_data_dir: app.clone(),
        };
        let impostor = google.genuine(&process);
        child.kill().unwrap();
        child.wait().unwrap();

        assert_eq!(genuine, Ok(()));
        assert_eq!(holds, Ok(true));
        assert_eq!(other, Ok(false));
        let refusal = impostor.unwrap_err();
        assert!(
            refusal.contains("/bin/sleep") && refusal.contains("does not satisfy"),
            "{}",
            refusal
        );
        // A process that has ended can be shown to be nothing.
        assert!(witness.genuine(&process).is_err());
        assert!(witness.holds(&process, CONVERSATION).is_err());
    }

    #[test]
    fn only_antigravity_binds_through_a_hook() {
        let refusal = hook_host("claude").unwrap_err();
        assert_eq!(refusal.state, "runtime");
        assert!(refusal.message.contains("ride the environment"));
        // A payload that names no conversation is refused before the store
        // is touched, whoever the host is.
        let empty = serde_json::json!({ "conversationId": "  " });
        let refusal = bind_from_hook(&host(200, "Mon Nov 16 09:12:01 2026"), &empty).unwrap_err();
        assert_eq!(refusal.state, "payload");
        assert!(refusal.message.contains("no conversationId"));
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

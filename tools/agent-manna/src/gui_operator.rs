//! Host desktop actor credential authentication for an explicit GUI
//! operator request. It never replaces the independent host/ancestry gate.
use std::fs::OpenOptions;
use std::io::Read;
use std::path::Path;

use serde::Deserialize;

use crate::issue::SessionIdentity;
use crate::workflow::reject_symlink_components;

pub const REQUEST: &str = "host-gui";
pub const LEGACY_REQUEST: &str = "holy-gui";

pub fn is_request(value: Option<&str>) -> bool {
    matches!(value, Some(REQUEST | LEGACY_REQUEST))
}

#[derive(Deserialize)]
struct HostActorIdentity {
    session_id: String,
    token: String,
}

pub fn authenticate(identity: &SessionIdentity) -> Result<(), String> {
    let home = std::env::var_os("HOME").ok_or("host operator credential home is unavailable")?;
    authenticate_at(identity, Path::new(&home))
}

fn authenticate_at(identity: &SessionIdentity, home: &Path) -> Result<(), String> {
    let candidates = [
        home.join("Library/Application Support/com.agent-do.host/AgentDoHost/manna-actor.json"),
        home.join("Library/Application Support/com.agent-do.host.debug/AgentDoHost/manna-actor.json"),
        home.join("Library/Application Support/org.holyghostty.app/HolyGhostty/manna-actor.json"),
        home.join("Library/Application Support/org.holyghostty.app.debug/HolyGhostty/manna-actor.json"),
    ];
    for path in candidates {
        if matches!(read_identity(&path), Ok(ref stored) if stored.id() == identity.id() && stored.proof() == identity.proof())
        {
            return Ok(());
        }
    }
    Err("GUI operator credential does not match a private host actor identity on this host".into())
}

fn read_identity(path: &Path) -> Result<SessionIdentity, String> {
    reject_symlink_components(path, "host actor credential")?;
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        #[cfg(target_os = "macos")]
        options.custom_flags(0x100 | 0x4); // O_NOFOLLOW | O_NONBLOCK
        #[cfg(target_os = "linux")]
        options.custom_flags(0x20000 | 0x800); // O_NOFOLLOW | O_NONBLOCK
    }
    let file = options
        .open(path)
        .map_err(|_| "host actor credential is unavailable")?;
    let info = file
        .metadata()
        .map_err(|_| "host actor credential metadata is unavailable")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        extern "C" {
            fn geteuid() -> u32;
        }
        if info.uid() != unsafe { geteuid() } || info.mode() & 0o777 != 0o600 {
            return Err("host actor credential must be private to this account".into());
        }
    }
    if !info.is_file() || info.len() > 4096 {
        return Err("host actor credential is not a bounded regular file".into());
    }
    let mut contents = Vec::new();
    file.take(4097)
        .read_to_end(&mut contents)
        .map_err(|_| "host actor credential is unreadable")?;
    if contents.len() > 4096 {
        return Err("host actor credential is too large".into());
    }
    let stored: HostActorIdentity =
        serde_json::from_slice(&contents).map_err(|_| "host actor credential is invalid")?;
    if !(stored.session_id.starts_with("host-") || stored.session_id.starts_with("holy-"))
        || stored.session_id.len() > 80
        || !stored
            .session_id
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        || stored.token.len() != 64
        || !stored
            .token
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err("host actor credential is invalid".into());
    }
    SessionIdentity::from_token(&stored.session_id, &stored.token)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, PermissionsExt};

    #[test]
    fn gui_operator_requires_the_exact_private_credential() {
        let tmp = tempfile::TempDir::new().unwrap();
        let home = tmp.path().canonicalize().unwrap();
        let path = home
            .join("Library/Application Support/org.holyghostty.app/HolyGhostty/manna-actor.json");
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        let token = "a".repeat(64);
        let actor = SessionIdentity::from_token("holy-fixture", &token).unwrap();
        assert!(authenticate_at(&actor, &home).is_err());
        std::fs::write(
            &path,
            serde_json::json!({"session_id": actor.id(), "token": token}).to_string(),
        )
        .unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        assert!(authenticate_at(&actor, &home).is_ok());
        assert!(!actor.is_operator(), "authentication alone never elevates");
        assert!(authenticate_at(
            &SessionIdentity::from_token("holy-fixture", &"b".repeat(64)).unwrap(),
            &home
        )
        .is_err());
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644)).unwrap();
        assert!(authenticate_at(&actor, &home).is_err());
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let moved = path.with_extension("original");
        std::fs::rename(&path, &moved).unwrap();
        symlink(&moved, &path).unwrap();
        assert!(authenticate_at(&actor, &home).is_err());
    }
}

//! Session registry discovery.
//!
//! Mirrors what the stock binary does (`SubprocessBridge::registry_dirs`,
//! `session_sort_key`, ``skipped session: process not running``): scan the
//! per-user registry, drop anything stale, sort deterministically.
//!
//! Registry ownership and private-file checks belong to this boundary; transport
//! authentication is handled by the Python client.

use std::io::Read;
use std::path::Path;

use ads_protocol::session::SessionRecord;

/// Everything found, plus why individual files were rejected — surfaced in
/// `list_sessions` so a silent empty list is never mysterious.
#[derive(Debug, Default, Clone)]
pub struct Discovery {
    pub sessions: Vec<SessionRecord>,
    pub skipped: Vec<Skipped>,
    pub dirs_scanned: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct Skipped {
    pub file: String,
    pub reason: String,
    /// The pid the record claimed, when one could be read. `#[serde(skip)]`: this is lookup data for
    /// `connect_session`, not client-visible output — adding a key to `skipped` would be an
    /// undeclared change to a payload the stock binary also emits.
    #[serde(skip)]
    pub pid: Option<u32>,
}

/// Records are named `<host>-<pid>.json`, and a skipped entry may be unreadable, so the file name is
/// the only place a pid can still be found. Parsed as a number, never matched as a substring — see
/// [`Skipped::pid`].
pub fn pid_from_file_name(name: &str) -> Option<u32> {
    let stem = name.strip_suffix(".json").unwrap_or(name);
    stem.rsplit('-').next()?.parse().ok()
}

pub fn discover(dir: &Path) -> Discovery {
    let mut out = Discovery::default();
    out.dirs_scanned.push(dir.display().to_string());
    let entries = match std::fs::read_dir(dir) {
        Ok(e) => e,
        Err(err) => {
            out.skipped.push(Skipped {
                file: dir.display().to_string(),
                reason: format!("cannot read directory: {err}"),
                pid: None,
            });
            return out;
        }
    };
    let mut found = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|s| s.to_str()) != Some("json") {
            continue; // "keys/" and any stray file
        }
        let name = path
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        let raw = match read_record(&path) {
            Ok(raw) => raw,
            Err(reason) => {
                out.skipped.push(Skipped {
                    file: name.clone(),
                    reason,
                    pid: pid_from_file_name(&name),
                });
                continue;
            }
        };
        let record: SessionRecord = match serde_json::from_str(&raw) {
            Ok(r) => r,
            Err(e) => {
                out.skipped.push(Skipped {
                    file: name.clone(),
                    reason: format!("bad json: {e}"),
                    pid: pid_from_file_name(&name),
                });
                continue;
            }
        };
        if record.schema_version != ads_protocol::session::SCHEMA_VERSION {
            out.skipped.push(Skipped {
                file: name.clone(),
                reason: format!("unsupported schema_version {}", record.schema_version),
                pid: Some(record.pid),
            });
            continue;
        }
        if record.rpyc_port == 0 && record.transport() == ads_protocol::session::Transport::TlsPsk {
            out.skipped.push(Skipped {
                file: name.clone(),
                reason: "rpyc_port is 0".into(),
                pid: Some(record.pid),
            });
            continue;
        }
        if !record.process_alive() {
            out.skipped.push(Skipped {
                file: name.clone(),
                reason: format!("process not running (pid {})", record.pid),
                pid: Some(record.pid),
            });
            continue;
        }
        if !key_file_ok(&record, dir) {
            out.skipped.push(Skipped {
                file: name.clone(),
                reason: "PSK file missing or wrong size".into(),
                pid: Some(record.pid),
            });
            continue;
        }
        found.push(record);
    }
    // Deterministic order: newest pid first, like the stock sort key.
    found.sort_by(|a, b| b.pid.cmp(&a.pid).then_with(|| a.id.cmp(&b.id)));
    out.sessions = found;
    out
}

/// Open once, reject links/devices/FIFOs, and enforce the limit while reading.
fn read_record(path: &Path) -> Result<String, String> {
    const MAX_BYTES: u64 = 64 * 1024;
    let mut options = std::fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.open(path).map_err(|e| format!("unreadable: {e}"))?;
    let metadata = file.metadata().map_err(|e| e.to_string())?;
    if !metadata.is_file() {
        return Err("record is not a regular file".into());
    }
    let mut raw = String::new();
    file.take(MAX_BYTES + 1)
        .read_to_string(&mut raw)
        .map_err(|e| e.to_string())?;
    if raw.len() as u64 > MAX_BYTES {
        return Err("record exceeds the 65536 byte limit".into());
    }
    Ok(raw)
}

/// The PSK must exist and be exactly [`ads_protocol::session::PSK_LENGTH`] bytes;
/// anything else cannot authenticate, so we do not offer the session.
fn key_file_ok(record: &SessionRecord, sessions_dir: &Path) -> bool {
    let path = record.key_path(sessions_dir);
    match std::fs::symlink_metadata(&path) {
        Ok(md) => md.is_file() && md.len() == ads_protocol::session::PSK_LENGTH as u64,
        Err(_) => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn tmp(name: &str) -> std::path::PathBuf {
        let p =
            std::env::temp_dir().join(format!("ads-mcp-classic-{}-{}", name, std::process::id()));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(p.join("keys")).unwrap();
        p
    }

    fn record(pid: u32, port: u16) -> SessionRecord {
        SessionRecord {
            schema_version: 1,
            id: pid as u64,
            host: "fedora".into(),
            exposed: false,
            workspace_path: "/tmp/demo_wrk".into(),
            workspace_name: "demo_wrk".into(),
            rpyc_port: port,
            version: "unknown".into(),
            pid,
            transport: None,
            provider_impl: None,
        }
    }

    fn write(dir: &Path, record: &SessionRecord, key: bool) {
        fs::write(
            dir.join(format!("{}-{}.json", record.host, record.pid)),
            serde_json::to_vec(record).unwrap(),
        )
        .unwrap();
        if key {
            fs::write(
                dir.join("keys")
                    .join(format!("{}-{}.key", record.host, record.rpyc_port)),
                vec![7u8; ads_protocol::session::PSK_LENGTH],
            )
            .unwrap();
        }
    }

    #[test]
    fn live_session_is_found() {
        let d = tmp("live");
        write(&d, &record(std::process::id(), 33655), true);
        let got = discover(&d);
        assert_eq!(got.sessions.len(), 1, "{:?}", got.skipped);
        assert_eq!(got.sessions[0].rpyc_port, 33655);
        assert_eq!(
            got.sessions[0].transport(),
            ads_protocol::session::Transport::TlsPsk
        );
    }

    #[test]
    fn dead_process_skipped_without_affecting_others() {
        let d = tmp("dead");
        write(&d, &record(std::process::id(), 1111), true);
        write(&d, &record(u32::MAX, 2222), true);
        let got = discover(&d);
        assert_eq!(got.sessions.len(), 1);
        assert_eq!(got.sessions[0].rpyc_port, 1111);
        assert!(got
            .skipped
            .iter()
            .any(|s| s.reason.contains("process not running")));
    }

    #[test]
    fn corrupt_json_and_bad_schema_are_skipped() {
        let d = tmp("corrupt");
        write(&d, &record(std::process::id(), 3), true);
        fs::write(d.join("fedora-999.json"), b"{not json").unwrap();
        fs::write(
            d.join("fedora-998.json"),
            r#"{"schema_version":99,"id":1,"host":"h","exposed":false,"workspace_path":"/x","workspace_name":"x","rpyc_port":9,"version":"u","pid":1}"#,
        )
        .unwrap();
        let got = discover(&d);
        assert_eq!(got.sessions.len(), 1);
        assert_eq!(got.skipped.len(), 2, "{:?}", got.skipped);
    }

    #[test]
    fn missing_or_short_key_is_rejected() {
        let d = tmp("key");
        write(&d, &record(std::process::id(), 4), false);
        assert!(discover(&d).sessions.is_empty());
        fs::write(d.join("keys/fedora-4.key"), b"too-short").unwrap();
        assert!(discover(&d).sessions.is_empty());
        fs::write(d.join("keys/fedora-4.key"), vec![1u8; 32]).unwrap();
        assert_eq!(discover(&d).sessions.len(), 1);
    }

    #[test]
    fn missing_directory_is_reported_not_fatal() {
        let got = discover(Path::new("/nonexistent/ads-sessions"));
        assert!(got.sessions.is_empty());
        assert_eq!(got.skipped.len(), 1);
    }

    #[test]
    #[cfg(unix)]
    fn symlink_and_directory_records_are_rejected() {
        let directory = tmp("non-regular");
        std::fs::create_dir(directory.join("folder.json")).unwrap();
        std::fs::write(directory.join("target"), "{}").unwrap();
        std::os::unix::fs::symlink(directory.join("target"), directory.join("link.json")).unwrap();
        let discovery = discover(&directory);
        assert!(discovery.sessions.is_empty());
        assert_eq!(discovery.skipped.len(), 2);
    }

    #[test]
    fn keys_directory_is_not_parsed_as_a_session() {
        let d = tmp("keysdir");
        write(&d, &record(std::process::id(), 5), true);
        fs::write(d.join("keys").join("stray.json"), b"{}").unwrap();
        let got = discover(&d);
        assert_eq!(got.sessions.len(), 1);
        assert!(
            !got.skipped.iter().any(|s| s.file == "stray.json"),
            "keys/ must be ignored"
        );
    }
}

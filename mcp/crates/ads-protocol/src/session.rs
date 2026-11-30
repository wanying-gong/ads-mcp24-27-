//! The session registry record an ADS GUI process publishes for us to find.
//!
//! Layout:
//! ```text
//! $HOME/hpeesof/de/sessions/<host>-<pid>.json     9 upstream fields, 0600
//! $HOME/hpeesof/de/sessions/keys/<host>-<port>.key  32-byte PSK, 0600
//! ```
//! We **add** two optional fields (`transport`, `impl`) so pre-2027 providers can
//! declare a different transport; absence means `tls_psk`, i.e. upstream
//! semantics, so files written by the stock 2027 provider still parse.

use serde::{Deserialize, Serialize};

/// `schema_version` written by the stock provider; we must stay at 1 to remain
/// readable by the native `ads-mcp` front-end.
pub const SCHEMA_VERSION: u32 = 1;

/// TLS-PSK identity used by the upstream rpyc service (`_rpyc.py`).
pub const PSK_IDENTITY: &str = "ads-rpyc";

/// PSK length in bytes (`_rpyc.py: PSK_LENGTH = 32`).
pub const PSK_LENGTH: usize = 32;

/// Which transport secures the rpyc connection behind this record.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum Transport {
    /// TLS 1.3 pre-shared-key (upstream 2027 behaviour; the default when the
    /// field is absent, which is what makes this extension backward compatible).
    #[default]
    TlsPsk,
    /// AF_UNIX socket broker + one-time token (our TIER-B/C path for the rpyc
    /// versions that cannot do TLS-PSK; see docs/RUNTIME_COMPATIBILITY.md).
    UnixToken,
    /// Local Windows named pipe with mutual HMAC authentication.
    NamedPipe,
}

impl Transport {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::TlsPsk => "tls_psk",
            Self::UnixToken => "unix_token",
            Self::NamedPipe => "named_pipe",
        }
    }
}

/// A discoverable ADS session. Field names and order mirror the upstream JSON so
/// that a file written by either implementation is readable by both.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionRecord {
    pub schema_version: u32,
    /// Stable numeric id surfaced to the model (`connect_session(session_id)`).
    pub id: u64,
    pub host: String,
    /// Upstream never exposes sessions over TCP; kept for schema parity.
    #[serde(default)]
    pub exposed: bool,
    pub workspace_path: String,
    pub workspace_name: String,
    pub rpyc_port: u16,
    /// ADS version string as reported by `keysight.ads.de.version()` — `"unknown"`
    /// when the provider could not ask the GUI.
    #[serde(default)]
    pub version: String,
    pub pid: u32,

    /// Our extension; absent ⇒ [`Transport::TlsPsk`].
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub transport: Option<Transport>,

    /// Which provider wrote this record (`"ads-mcp-classic"` vs upstream's
    /// implicit value). Purely diagnostic.
    #[serde(default, skip_serializing_if = "Option::is_none", rename = "impl")]
    pub provider_impl: Option<String>,
}

impl SessionRecord {
    pub fn transport(&self) -> Transport {
        self.transport.unwrap_or_default()
    }

    /// Is the hosting process still alive?
    ///
    /// Upstream uses `os.kill(pid, 0)` (`python.rs: "skipped session: process not
    /// running"`); on Linux `/proc/<pid>` presence is the equivalent zero-syscall
    /// check and avoids a libc dependency. A `pid` we do not own counts as alive —
    /// matching upstream, which cannot distinguish ownership either.
    pub fn process_alive(&self) -> bool {
        host_platform::process_alive(self.pid)
    }

    /// Identity beyond the pid, so a recycled pid does not make us reuse a stale
    /// session. Counterpart of `SubprocessBridge::session_identity_key` in the
    /// Keysight design (evidence: `nm keysight-tcd-mcp` symbol list).
    pub fn identity_key(&self) -> String {
        format!("{}:{}:{}", self.host, self.pid, self.rpyc_port)
    }

    /// Path of the PSK file that pairs with this record.
    pub fn key_path(&self, sessions_dir: &std::path::Path) -> std::path::PathBuf {
        // `host` comes from a JSON file in a group-writable directory, and the file we build here
        // is read and then offered on the wire as a 32-byte pre-shared key. Without a character
        // filter, `host: "../../../../home/u/.ssh/id_rsa"` turns "which key do I offer?" into an
        // arbitrary-file-read primitive. Invalid characters are replaced rather than rejected so
        // the result is a missing key file — an honest "cannot pair" — instead of a surprising
        // success against some other path.
        let safe_host: String = self
            .host
            .chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_' | ':') {
                    c
                } else {
                    '_'
                }
            })
            .collect();
        sessions_dir.join("keys").join(format!(
            "{safe_host}-{}.key",
            match self.transport() {
                Transport::TlsPsk => u32::from(self.rpyc_port),
                Transport::UnixToken | Transport::NamedPipe => self.pid,
            }
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Provider record shape with illustrative process and workspace values.
    const GOLDEN_UPSTREAM: &str = r#"{
        "schema_version": 1,
        "id": 649071,
        "host": "fedora",
        "exposed": false,
        "workspace_path": "/home/operator/demo/Compat_wrk",
        "workspace_name": "Compat_wrk",
        "rpyc_port": 46699,
        "version": "unknown",
        "pid": 649071
    }"#;

    #[test]
    fn parses_stock_provider_record() {
        let r: SessionRecord =
            serde_json::from_str(GOLDEN_UPSTREAM).expect("upstream record must parse");
        assert_eq!(r.pid, 649071);
        assert_eq!(r.rpyc_port, 46699);
        assert_eq!(
            r.transport(),
            Transport::TlsPsk,
            "missing field means upstream TLS-PSK"
        );
        assert_eq!(r.provider_impl, None);
    }

    #[test]
    fn round_trips_our_extensions() {
        let mut r: SessionRecord = serde_json::from_str(GOLDEN_UPSTREAM).unwrap();
        r.transport = Some(Transport::UnixToken);
        r.provider_impl = Some("ads-mcp-classic".into());
        let s = serde_json::to_string(&r).unwrap();
        assert!(s.contains(r#""transport":"unix_token""#), "{s}");
        assert!(s.contains(r#""impl":"ads-mcp-classic""#), "{s}");
        let back: SessionRecord = serde_json::from_str(&s).unwrap();
        assert_eq!(back, r);
    }

    #[test]
    fn absent_optional_fields_are_not_serialized() {
        let r: SessionRecord = serde_json::from_str(GOLDEN_UPSTREAM).unwrap();
        let s = serde_json::to_string(&r).unwrap();
        assert!(!s.contains("transport"));
        assert!(!s.contains("impl"));
        assert_eq!(
            s.matches(':').count(),
            9,
            "must stay a 9-field upstream record"
        );
    }

    #[test]
    fn key_path_matches_upstream_layout() {
        let r: SessionRecord = serde_json::from_str(GOLDEN_UPSTREAM).unwrap();
        let p = r.key_path(std::path::Path::new("/h/de/sessions"));
        assert_eq!(
            p,
            std::path::Path::new("/h/de/sessions/keys/fedora-46699.key")
        );
    }

    #[test]
    fn dead_process_is_detected() {
        let mut r: SessionRecord = serde_json::from_str(GOLDEN_UPSTREAM).unwrap();
        r.pid = std::process::id();
        assert!(r.process_alive());
        r.pid = u32::MAX;
        assert!(!r.process_alive());
    }

    /// The key path is built from `host`, which comes from a file in a group-writable directory,
    /// and the bytes read from it are offered as a TLS pre-shared key.
    #[test]
    fn a_hostile_host_cannot_walk_the_key_path_outside_the_sessions_dir() {
        let dir = std::path::Path::new("/home/u/hpeesof/de/sessions");
        let mut r: SessionRecord = serde_json::from_str(GOLDEN_UPSTREAM).unwrap();
        r.host = "../../../../home/u/.ssh/id_rsa".into();
        let p = r.key_path(dir);
        let s = p.to_string_lossy().to_string();
        // The property that matters: whatever `host` claims, the key is looked for in exactly one
        // place. `..` survives sanitising (dots are legal in hostnames) but `/` does not, so it can
        // only ever be part of a file name inside keys/, never a directory level.
        assert_eq!(
            p.parent().unwrap(),
            dir.join("keys"),
            "the key must stay under the sessions dir: {s}"
        );
        let file_name = p
            .file_name()
            .expect("a single file name")
            .to_string_lossy()
            .to_string();
        assert!(
            !file_name.contains('/'),
            "host cannot add a level: {file_name}"
        );
        assert!(file_name.ends_with("-46699.key"), "{file_name}");
        // A legitimate host is untouched, so real pairings are unaffected.
        let mut ok: SessionRecord = serde_json::from_str(GOLDEN_UPSTREAM).unwrap();
        ok.host = "fe80::1".into();
        assert_eq!(
            ok.key_path(dir).file_name().unwrap().to_str().unwrap(),
            "fe80::1-46699.key"
        );
    }
}

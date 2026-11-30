//! Failure classification shared by both sides of the wire.
//!
//! When the ADS GUI dies (or a user closes it) while we are attached, the rpyc
//! call raises one of a handful of Python exception names. The stock worker
//! recognises exactly these and treats them as "session went away" rather than
//! "your code failed" — the difference decides whether we drop the connection
//! and fall back to the discovery tool surface, or report a code error.

/// Exception names that mean "the remote session is gone".
///
/// Same list as `compat/ads_mcp_repl/worker.py` (`_CONNECTION_LOST_MARKERS`); keep them in
/// lockstep. Note where this used to point: `session_provider.py` has never contained the list.
pub const CONNECTION_LOST_MARKERS: &[&str] = &[
    "EOFError",
    "BrokenPipeError",
    "ConnectionResetError",
    "ConnectionRefusedError",
    "TimeoutError",
    "PingError",
];

/// Does this error text indicate the remote session disappeared?
///
/// Substring matching, which is why callers must not feed it arbitrary text: `TimeoutError` is an
/// ordinary exception in user code. Use [`names_connection_loss`] for anything that is not
/// already known to be a transport failure.
pub fn is_connection_lost(text: &str) -> bool {
    CONNECTION_LOST_MARKERS.iter().any(|m| text.contains(m))
}

/// Does this text *name* a transport exception as the exception of a failed call?
///
/// Accepted shapes are what a traceback or `type(exc).__name__ + ": " + str(exc)` produces:
/// `EOFError: ...`, `PingError`, or a fully qualified `rpyc.core.channel.EOFError: ...`, each at
/// the start of a line. Rejected: a line that merely mentions a marker, e.g. the perfectly healthy
/// `libfoo: ConnectionRefusedError while talking to the cache` — substring matching used to
/// classify that as a lost session, discard the worker, and destroy the user's REPL namespace.
pub fn names_connection_loss(text: &str) -> bool {
    CONNECTION_LOST_MARKERS
        .iter()
        .any(|marker| names_one_exception(text, marker))
}

fn names_one_exception(text: &str, marker: &str) -> bool {
    text.lines().any(|line| {
        let head = line.trim_start().split(':').next().unwrap_or("");
        !head.is_empty() && !head.contains(' ') && head.rsplit('.').next() == Some(marker)
    })
}

/// Front-end level errors.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("no session is connected; call connect_session or start_local_session first")]
    NoSession,
    #[error("no such session id: {0}")]
    NoSuchSession(u64),
    #[error("session {0} is registered but its process is not running")]
    StaleSession(u64),
    #[error("worker is not running")]
    NoWorker,
    #[error("worker did not answer within {0:?}")]
    Timeout(std::time::Duration),
    #[error("worker exited with status {0:?}")]
    WorkerExited(Option<i32>),
    #[error("worker protocol error: {0}")]
    Protocol(String),
    #[error("io: {0}")]
    Io(#[from] std::io::Error),
    #[error("json: {0}")]
    Json(#[from] serde_json::Error),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognises_all_markers() {
        for m in CONNECTION_LOST_MARKERS {
            assert!(
                is_connection_lost(&format!("Traceback...\n{m}: boom")),
                "{m}"
            );
        }
    }

    #[test]
    fn does_not_misread_user_errors() {
        assert!(!is_connection_lost("NameError: name 'x' is not defined"));
        assert!(!is_connection_lost("ValueError: invalid literal for int()"));
        assert!(!is_connection_lost(""), "empty must not count as lost");
    }

    #[test]
    fn a_mention_is_not_an_exception() {
        // The whole point of names_connection_loss: this text came from a *successful* run whose
        // library logged a retry, and the old substring rule discarded a healthy worker over it.
        assert!(!names_connection_loss(
            "libfoo: ConnectionRefusedError while talking to the cache"
        ));
        assert!(!names_connection_loss(
            "user raised TimeoutError on purpose"
        ));
        assert!(!names_connection_loss(""));
    }

    #[test]
    fn a_real_transport_exception_is_named() {
        for m in CONNECTION_LOST_MARKERS {
            assert!(names_connection_loss(&format!("{m}: boom")), "{m} plain");
            assert!(
                names_connection_loss(&format!(
                    "Traceback (most recent call last):\n  file x\n{m}: boom"
                )),
                "{m} in a traceback"
            );
            assert!(
                names_connection_loss(&format!("rpyc.core.channel.{m}: boom")),
                "{m} qualified"
            );
            assert!(names_connection_loss(m), "{m} bare");
        }
    }
}

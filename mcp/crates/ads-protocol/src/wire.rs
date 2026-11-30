//! The JSON-lines protocol between the front-end and its Python worker.
//!
//! The worker owns the GUI connection and Python namespace across requests.
//! The front-end replaces a failed worker before establishing a new session.

use serde::{Deserialize, Serialize};

/// One request from the front-end to the worker.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "method", rename_all = "snake_case")]
pub enum WorkerRequest {
    /// Attach to a GUI session's rpyc server.
    Connect {
        port: u16,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        host: Option<String>,
        /// `"tls_psk"` | `"unix_token"`; mirrors [`crate::session::Transport`].
        #[serde(default, skip_serializing_if = "Option::is_none")]
        transport: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        key_path: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        expected_pid: Option<u32>,
    },
    Disconnect,
    /// Start an in-process ADS session (imports `keysight.ads.de`, pulls a license).
    StartLocal,
    Execute {
        code: String,
    },
    WorkspaceSummary,
    Shutdown,
}

/// One response from the worker.
///
/// `success`/`stdout`/`stderr`/`error` are the shape the stock worker returns and
/// what models have been trained to expect; `result` carries structured payloads
/// (e.g. `workspace_summary`) as raw JSON.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct WorkerResponse {
    #[serde(default)]
    pub id: Option<u64>,
    #[serde(default)]
    pub success: bool,
    #[serde(default)]
    pub stdout: String,
    #[serde(default)]
    pub stderr: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<serde_json::Value>,
    /// `"remote"` when attached to a GUI, `"local"` for an in-process session.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ok: Option<bool>,
    /// Set only when the **worker's own** rpyc/transport call failed, i.e. the exception came from
    /// talking to ADS rather than from the user's code.
    ///
    /// `error` carries both kinds and `stderr` carries whatever the user printed, so neither can
    /// answer "did the session go away?" on its own; this field exists so they do not have to.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub transport_error: Option<String>,
}

impl WorkerResponse {
    pub fn ok(stdout: impl Into<String>) -> Self {
        Self {
            success: true,
            stdout: stdout.into(),
            ok: Some(true),
            ..Default::default()
        }
    }

    pub fn fail(error: impl Into<String>) -> Self {
        Self {
            success: false,
            error: Some(error.into()),
            ok: Some(false),
            ..Default::default()
        }
    }

    /// Did the ADS session itself go away?
    ///
    /// Only the worker can answer this, because only it knows whether the exception came from the
    /// rpyc call or from the user's code. Scanning `error`/`stderr` for marker names used to kill
    /// perfectly healthy sessions: a user's `raise TimeoutError("sim did not finish")` — or a
    /// library that merely logged `ConnectionRefusedError` — discarded the worker, destroyed the
    /// REPL namespace, and told the model the ADS session was lost (measured during review).
    ///
    /// So: trust `transport_error` when the worker provides it. For an older or stock-derived
    /// worker that does not, fall back to the error text — but never for a call that succeeded, and
    /// never for `stderr`, which is the user's own output.
    pub fn is_connection_lost(&self) -> bool {
        if let Some(t) = self.transport_error.as_deref() {
            return crate::errors::names_connection_loss(t);
        }
        // `success` is the code-level verdict; `ok` only means "the worker answered this request",
        // so it must not veto — the stock worker answers `ok: true` for a failed execute too.
        if self.success {
            return false;
        }
        self.error
            .as_deref()
            .map(crate::errors::names_connection_loss)
            .unwrap_or(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn structured_result_numbers_keep_their_float_bits() {
        // Synthetic values span adjacent representable numbers, signs and exponents.
        // No vendor output or engineering result is used as a fixture.
        let adjacent = (0..256).map(|offset| f64::from_bits(0x3fe8_0000_0000_0000 + offset));
        let extremes = [
            0.0,
            -0.0,
            f64::MIN_POSITIVE,
            f64::MAX,
            -f64::MIN_POSITIVE,
            -f64::MAX,
            1e-100,
            -1e100,
        ];
        let mut state = 0x5eed_u64;
        let varied = (0..1024).map(|_| {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
            f64::from_bits(0x3fe0_0000_0000_0000 | (state & 0x000f_ffff_ffff_ffff))
        });
        for value in adjacent.chain(extremes).chain(varied) {
            let response = WorkerResponse {
                success: true,
                result: Some(serde_json::json!({"measurements": [value]})),
                ..Default::default()
            };
            let encoded = serde_json::to_string(&response).unwrap();
            let decoded: WorkerResponse = serde_json::from_str(&encoded).unwrap();
            let actual = decoded.result.unwrap()["measurements"][0].as_f64().unwrap();
            assert_eq!(
                actual.to_bits(),
                value.to_bits(),
                "numeric round trip changed {value:?}"
            );
        }
    }

    #[test]
    fn request_uses_method_tag() {
        let r = WorkerRequest::Execute {
            code: "print(6*7)".into(),
        };
        let s = serde_json::to_string(&r).unwrap();
        assert_eq!(s, r#"{"method":"execute","code":"print(6*7)"}"#);
    }

    #[test]
    fn connect_round_trip() {
        let r = WorkerRequest::Connect {
            port: 33655,
            host: None,
            transport: Some("tls_psk".into()),
            key_path: None,
            expected_pid: None,
        };
        let s = serde_json::to_string(&r).unwrap();
        assert_eq!(
            s,
            r#"{"method":"connect","port":33655,"transport":"tls_psk"}"#
        );
        assert_eq!(serde_json::from_str::<WorkerRequest>(&s).unwrap(), r);
    }

    #[test]
    fn parses_stock_worker_response_verbatim() {
        // Observed worker fields; values are illustrative.
        let raw = r#"{"id":2,"mode":"remote","ok":true,"stderr":"","stdout":"executed in PID 649071\n","success":true}"#;
        let r: WorkerResponse = serde_json::from_str(raw).expect("stock worker output must parse");
        assert!(r.success);
        assert_eq!(r.mode.as_deref(), Some("remote"));
        assert_eq!(r.stdout, "executed in PID 649071\n");
        assert!(!r.is_connection_lost());
    }

    /// The worker says the rpyc call itself failed: the session is gone.
    #[test]
    fn connection_lost_is_recognised_from_the_transport_field() {
        let r = WorkerResponse {
            success: false,
            error: Some("EOFError: session closed".into()),
            transport_error: Some("EOFError: session closed".into()),
            ..Default::default()
        };
        assert!(r.is_connection_lost());
    }

    /// The decisive regression. A modern worker always answers `transport_error` — empty when
    /// nothing went wrong on its side — so a user exception is never mistaken for a lost session.
    /// Before this field existed, this exact response discarded the worker, destroyed the user's
    /// REPL namespace, and blamed ADS while the GUI sat there alive.
    #[test]
    fn a_user_timeout_is_not_a_lost_session() {
        let r = WorkerResponse {
            success: false,
            error: Some("TimeoutError: sim did not finish".into()),
            stdout: String::new(),
            stderr: "libfoo: ConnectionRefusedError while talking to the cache\n".into(),
            transport_error: Some(String::new()),
            ..Default::default()
        };
        assert!(
            !r.is_connection_lost(),
            "user code raised TimeoutError; the session must survive"
        );
    }

    /// Older or stock-derived workers do not send the field, so the error text is all we have.
    #[test]
    fn legacy_worker_still_detects_a_real_loss_but_not_a_healthy_run() {
        let lost = WorkerResponse {
            success: false,
            error: Some("EOFError: connection closed".into()),
            ..Default::default()
        };
        assert!(lost.is_connection_lost());

        // The user's own stderr is never evidence about the transport.
        let noisy = WorkerResponse {
            success: false,
            stderr: "warning: TimeoutError while retrying the cache\n".into(),
            ..Default::default()
        };
        assert!(!noisy.is_connection_lost());

        // And a successful call is never a lost session whatever it printed.
        let fine = WorkerResponse {
            success: true,
            stderr: "EOFError mentioned in a log line\n".into(),
            ..Default::default()
        };
        assert!(!fine.is_connection_lost());
    }
}

//! Stdio framing with native-compatible defaults and optional input hardening.
//!
//! The initial ADS 2027 release closes on malformed input. Update 0.1 drops
//! malformed lines and returns a structured error for an invalid handshake.
//! `--hardened` enables the 4 MiB cap and explicit malformed-frame errors.
//!
//! # Why the reader is a thread and not a task
//!
//! Reading stdin through tokio parks a blocking-pool task on the fd, and `Runtime::drop` — which is
//! what `#[tokio::main]` runs when `main` returns — waits for it. With a client that keeps stdin
//! open but has stopped sending, that turned every exit path into a hang: the observed symptom was a
//! rejected `initialize` leaving the process alive with stdout closed, which a host can only read as
//! a timeout. A plain OS thread costs nothing (it is not awaited by anything) and dies with the
//! process, so `main` returning is enough to end the program.
//!
//! Outbound ordering: replies are serialised as before, stdout still has exactly one writer, and
//! [`StdioShutdown::close`] flushes it before the process exits, so the last response of a session
//! cannot be lost to a racy shutdown.

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use rmcp::model::{ClientNotification, ClientRequest, JsonRpcMessage, RequestId};
use rmcp::service::{RxJsonRpcMessage, TxJsonRpcMessage};
use rmcp::transport::Transport;
use rmcp::RoleServer;
use serde_json::{json, Value};
use tokio::sync::mpsc;

/// JSON-RPC 2.0 "Invalid JSON was received by the server".
pub const PARSE_ERROR_CODE: i32 = -32700;

/// JSON-RPC 2.0 "The JSON sent is not a valid Request object".
pub const INVALID_REQUEST_CODE: i32 = -32600;

/// How many unread inbound lines we tolerate before the reader stops pulling.
const INBOUND_QUEUE: usize = 64;
const MAX_FRAME_BYTES: usize = 4 * 1024 * 1024;

/// A stdio transport that survives malformed input.
pub struct RobustStdio {
    incoming: mpsc::Receiver<RxJsonRpcMessage<RoleServer>>,
    outgoing: mpsc::Sender<String>,
    pending_replies: Option<Arc<Mutex<PendingReplies>>>,
}

#[derive(Default)]
struct PendingReplies {
    // The value records whether a cancellation arrived while the ID was pending.
    cancelled: HashMap<RequestId, bool>,
}

impl PendingReplies {
    fn observe(&mut self, message: &RxJsonRpcMessage<RoleServer>) {
        match message {
            JsonRpcMessage::Request(request)
                if !matches!(request.request, ClientRequest::InitializeRequest(_)) =>
            {
                self.cancelled.entry(request.id.clone()).or_insert(false);
            }
            JsonRpcMessage::Notification(notification) => {
                if let ClientNotification::CancelledNotification(cancel) =
                    &notification.notification
                {
                    if let Some(cancelled) = self.cancelled.get_mut(&cancel.params.request_id) {
                        *cancelled = true;
                    }
                }
            }
            _ => {}
        }
    }

    fn suppress(&mut self, reply: &TxJsonRpcMessage<RoleServer>) -> bool {
        let id = match reply {
            JsonRpcMessage::Response(response) => &response.id,
            JsonRpcMessage::Error(error) => &error.id,
            _ => return false,
        };
        self.cancelled.remove(id).unwrap_or(false)
    }
}

/// Handle for ending the outbound side cleanly; see [`RobustStdio::new`].
pub struct StdioShutdown {
    outgoing: Option<mpsc::Sender<String>>,
    writer: tokio::sync::oneshot::Receiver<()>,
}

impl StdioShutdown {
    /// Flush anything still queued and stop the writer task.
    pub async fn close(mut self) {
        // Dropping our sender is what ends the writer's `recv()` loop — but only after everything
        // already queued has been written, which is exactly the "answer the last request, then
        // leave" behaviour a stdio server owes its client.
        drop(self.outgoing.take());
        match tokio::time::timeout(Duration::from_secs(2), &mut self.writer).await {
            Ok(Ok(())) => {}
            Ok(Err(e)) => tracing::warn!(error = %e, "stdout writer thread ended abnormally"),
            Err(_) => tracing::warn!("stdout writer did not drain within 2 s"),
        }
    }
}

impl RobustStdio {
    /// Take stdin/stdout and start the reader thread and writer task.
    ///
    /// The returned [`StdioShutdown`] must be held by `main` and closed before the process exits.
    pub fn new() -> (Self, StdioShutdown) {
        Self::with_hardening(false)
    }

    /// Default framing follows the installed reference: a malformed line ends the
    /// stream. Recovery and the 4 MiB input cap are an explicit operator choice.
    pub fn with_hardening(hardened: bool) -> (Self, StdioShutdown) {
        Self::with_protocol(hardened, false)
    }

    pub fn with_protocol(hardened: bool, updated_contract: bool) -> (Self, StdioShutdown) {
        let (in_tx, in_rx) = mpsc::channel::<RxJsonRpcMessage<RoleServer>>(INBOUND_QUEUE);
        let (out_tx, mut out_rx) = mpsc::channel::<String>(INBOUND_QUEUE);

        // -- inbound: a plain thread, blocked on stdin; see the module comment.
        let reader_tx = in_tx;
        let reader_out = out_tx.clone();
        let pending_replies =
            updated_contract.then(|| Arc::new(Mutex::new(PendingReplies::default())));
        let reader_replies = pending_replies.clone();
        std::thread::Builder::new()
            .name("ads-mcp-stdin".into())
            .spawn(move || {
                let mut line = String::new();
                let mut reader = BufReader::new(std::io::stdin());
                let mut awaiting_initialize = updated_contract;
                loop {
                    line.clear();
                    let read = if hardened {
                        reader
                            .by_ref()
                            .take(MAX_FRAME_BYTES as u64 + 1)
                            .read_line(&mut line)
                    } else {
                        reader.read_line(&mut line)
                    };
                    match read {
                        Ok(0) => {
                            tracing::debug!("stdin closed");
                            break;
                        }
                        Ok(_) => {}
                        Err(e) => {
                            // A read error is not something we can talk around; report on stderr so
                            // the client never sees a partial frame on stdout.
                            tracing::error!(error = %e, "cannot read stdin; ending the session");
                            break;
                        }
                    }
                    if hardened && line.len() > MAX_FRAME_BYTES {
                        let _ = reader_out.blocking_send(error_line(
                            None,
                            INVALID_REQUEST_CODE,
                            "JSON-RPC frame exceeds the 4 MiB limit; closing the session",
                        ));
                        break;
                    }
                    let trimmed = line.trim_end_matches(['\n', '\r']);
                    if trimmed.trim().is_empty() {
                        if hardened || updated_contract {
                            continue;
                        }
                        break;
                    }
                    if awaiting_initialize {
                        if let Ok(message) = serde_json::from_str::<Value>(trimmed) {
                            if let Some(id) = message.get("id").filter(|id| id.is_string() || id.is_number()) {
                                let valid = message["method"] == "initialize"
                                    && serde_json::from_value::<rmcp::model::InitializeRequestParams>(
                                        message["params"].clone(),
                                    ).is_ok();
                                if !valid {
                                    let _ = reader_out.blocking_send(error_line(
                                        Some(id.clone()), -32602,
                                        "request _meta is missing or has malformed required fields: io.modelcontextprotocol/protocolVersion, io.modelcontextprotocol/clientCapabilities",
                                    ));
                                    break;
                                }
                                awaiting_initialize = false;
                            }
                        }
                    }
                    let reply = match serde_json::from_str::<RxJsonRpcMessage<RoleServer>>(trimmed)
                    {
                        Ok(msg) => {
                            // Record cancellation at stdin, before the service schedules the
                            // notification handler. The worker still completes the request.
                            if let Some(replies) = &reader_replies {
                                replies.lock().unwrap().observe(&msg);
                            }
                            // Back-pressure rather than unbounded buffering: `blocking_send` parks
                            // this thread while the service has INBOUND_QUEUE lines pending, so a
                            // host cannot make us buffer an unbounded amount of unread input. Safe
                            // here precisely because this is a plain thread, not an async context.
                            if reader_tx.blocking_send(msg).is_err() {
                                tracing::debug!("service gone; stopping the reader");
                                break;
                            }
                            continue;
                        }
                        Err(err) if hardened => reject_line(trimmed, &err),
                        Err(_) if updated_contract => continue,
                        Err(_) => break,
                    };
                    if reader_tx.is_closed() {
                        break;
                    }
                    let _ = reader_out.blocking_send(reply);
                }
            })
            .expect("spawn the stdin reader thread");

        // -- outbound: the single owner of stdout.
        let (finished, writer) = tokio::sync::oneshot::channel();
        std::thread::Builder::new()
            .name("ads-mcp-stdout".into())
            .spawn(move || {
                let stdout = std::io::stdout();
                let mut stdout = stdout.lock();
                while let Some(line) = out_rx.blocking_recv() {
                    if let Err(error) = stdout
                        .write_all(line.as_bytes())
                        .and_then(|_| stdout.write_all(b"\n"))
                        .and_then(|_| stdout.flush())
                    {
                        tracing::error!(%error, "stdout channel closed");
                        break;
                    }
                }
                let _ = finished.send(());
            })
            .expect("spawn stdout writer");

        (
            Self {
                incoming: in_rx,
                outgoing: out_tx.clone(),
                pending_replies,
            },
            StdioShutdown {
                outgoing: Some(out_tx),
                writer,
            },
        )
    }
}

impl Default for RobustStdio {
    fn default() -> Self {
        Self::new().0
    }
}

/// The answer to a line we could not accept.
///
/// Two cases, and they deserve different answers. A line that is not JSON at all has no id to echo
/// (`-32700`, `id: null`). A line that *is* JSON but is not a valid message — a JSON-RPC 1.0 field
/// set, a batch array, `params` of the wrong shape — usually still carries the id the host is
/// waiting on, and replying `id: null` to a host blocked on id 1 is a hang wearing a reply.
///
/// The offending bytes deliberately stay out of the message: it is arbitrary input from the wire,
/// and echoing it back would let a host put whatever it likes into our stdout.
fn reject_line(line: &str, err: &serde_json::Error) -> String {
    tracing::debug!(error = %err, line = %preview(line), "line is not a JSON-RPC message");
    match echoable_id(line) {
        Some(id) => error_line(
            Some(id),
            INVALID_REQUEST_CODE,
            "the message received on stdin is not a valid JSON-RPC 2.0 request",
        ),
        None => error_line(
            None,
            PARSE_ERROR_CODE,
            "parse error: the line received on stdin is not a JSON-RPC 2.0 message",
        ),
    }
}

/// The `id` a rejected line is waiting on, if it has one.
///
/// Only a scalar id is honoured: an object or array id is not something we can meaningfully echo,
/// and JSON-RPC requires `null` in that case anyway.
fn echoable_id(line: &str) -> Option<Value> {
    let value: Value = serde_json::from_str(line).ok()?;
    match value.get("id") {
        Some(id @ (Value::Number(_) | Value::String(_))) => Some(id.clone()),
        _ => None,
    }
}

fn error_line(id: Option<Value>, code: i32, message: &str) -> String {
    json!({
        "jsonrpc": "2.0",
        "id": id.unwrap_or(Value::Null),
        "error": { "code": code, "message": message }
    })
    .to_string()
}

/// Char-safe one-line preview for the log (byte slicing here would panic on such input).
fn preview(line: &str) -> String {
    let mut chars = line.chars();
    let head: String = chars.by_ref().take(80).collect();
    if chars.next().is_some() {
        format!("{head}…")
    } else {
        head
    }
}

impl Transport<RoleServer> for RobustStdio {
    type Error = std::io::Error;

    fn send(
        &mut self,
        item: TxJsonRpcMessage<RoleServer>,
    ) -> impl std::future::Future<Output = Result<(), Self::Error>> + Send + 'static {
        // Bound pending responses as well as inbound requests. The dedicated writer thread
        // does not keep Tokio's blocking pool alive when a client stops draining stdout.
        let outgoing = self.outgoing.clone();
        let suppress = self
            .pending_replies
            .as_ref()
            .is_some_and(|replies| replies.lock().unwrap().suppress(&item));
        async move {
            if suppress {
                return Ok(());
            }
            let line = serde_json::to_string(&item)
                .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
            outgoing
                .send(line)
                .await
                .map_err(|_| std::io::Error::from(std::io::ErrorKind::BrokenPipe))
        }
    }

    fn receive(
        &mut self,
    ) -> impl std::future::Future<Output = Option<RxJsonRpcMessage<RoleServer>>> + Send {
        self.incoming.recv()
    }

    /// Dropping the receiver is the whole teardown: the reader thread sees the closed channel and
    /// stops forwarding, and the writer task exits when its last sender goes away.
    fn close(&mut self) -> impl std::future::Future<Output = Result<(), Self::Error>> + Send {
        self.incoming.close();
        std::future::ready(Ok(()))
    }

    fn name() -> std::borrow::Cow<'static, str> {
        "robust-stdio".into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_parse_error_reply_is_the_json_rpc_shape() {
        let v: Value = serde_json::from_str(&error_line(None, PARSE_ERROR_CODE, "nope")).unwrap();
        assert_eq!(v["jsonrpc"], "2.0");
        assert!(v["id"].is_null(), "an unparseable line has no id to echo");
        assert_eq!(v["error"]["code"], -32700);
        let v: Value =
            serde_json::from_str(&error_line(Some(json!(7)), INVALID_REQUEST_CODE, "nope"))
                .unwrap();
        assert_eq!(v["id"], 7, "a rejected request is answered as that request");
        assert_eq!(v["error"]["code"], -32600);
    }

    #[test]
    fn a_line_that_is_not_json_gets_the_parse_error() {
        let err = serde_json::from_str::<Value>("this is not json").unwrap_err();
        let v: Value = serde_json::from_str(&reject_line("this is not json", &err)).unwrap();
        assert_eq!(v["error"]["code"], -32700);
        assert!(v["id"].is_null());
    }

    #[test]
    fn only_a_scalar_id_is_echoed() {
        assert_eq!(
            echoable_id(r#"{"jsonrpc":"1.0","id":9,"method":"ping"}"#),
            Some(json!(9))
        );
        assert_eq!(echoable_id(r#"{"id":"abc"}"#), Some(json!("abc")));
        assert_eq!(echoable_id("this is not json"), None);
        assert_eq!(
            echoable_id(r#"{"id":{"evil":true}}"#),
            None,
            "object ids are not echoed"
        );
        assert_eq!(
            echoable_id(r#"[{"id":1}]"#),
            None,
            "a batch has no single id"
        );
        assert_eq!(
            echoable_id(r#"{"method":"x"}"#),
            None,
            "a notification has no id"
        );
    }

    #[tokio::test]
    async fn cancellation_filters_only_the_matching_pending_reply() {
        for updated_contract in [false, true] {
            let (outgoing, mut stdout) = mpsc::channel(4);
            let mut transport = RobustStdio {
                incoming: mpsc::channel(1).1,
                outgoing,
                pending_replies: updated_contract
                    .then(|| Arc::new(Mutex::new(PendingReplies::default()))),
            };
            if let Some(replies) = &transport.pending_replies {
                let mut replies = replies.lock().unwrap();
                for frame in [
                    json!({"method": "ping", "id": 1}),
                    json!({"method": "ping", "id": "1"}),
                    json!({"method": "notifications/cancelled", "params": {"requestId": 1}}),
                    json!({"method": "notifications/cancelled", "params": {"requestId": 2}}),
                    json!({"method": "ping", "id": 2}),
                ] {
                    let mut frame = frame;
                    frame["jsonrpc"] = json!("2.0");
                    replies.observe(&serde_json::from_value(frame).unwrap());
                }
            }
            for id in [json!(1), json!("1"), json!(2)] {
                // Error replies use the same cancellation rule as successful results.
                let payload = if id == json!(1) {
                    json!({"error": {"code": -32602, "message": "bad arguments"}})
                } else {
                    json!({"result": {}})
                };
                let mut reply = payload;
                reply["jsonrpc"] = json!("2.0");
                reply["id"] = id;
                transport
                    .send(serde_json::from_value(reply).unwrap())
                    .await
                    .unwrap();
            }
            let mut ids = Vec::new();
            while let Ok(frame) = stdout.try_recv() {
                ids.push(serde_json::from_str::<Value>(&frame).unwrap()["id"].clone());
            }
            let expected = if updated_contract {
                vec![json!("1"), json!(2)]
            } else {
                vec![json!(1), json!("1"), json!(2)]
            };
            assert_eq!(ids, expected);
            if let Some(replies) = &transport.pending_replies {
                assert!(replies.lock().unwrap().cancelled.is_empty());
            }
        }
    }

    #[test]
    fn previews_cut_on_characters() {
        assert_eq!(preview("short"), "short");
        let p = preview(&"é".repeat(200));
        assert_eq!(p.chars().count(), 81);
        assert!(p.ends_with('…'));
    }

    #[test]
    fn the_transport_name_is_ours() {
        // Diagnostic only, but it is what shows up in rmcp's errors, so a rename should be a choice.
        assert_eq!(
            <RobustStdio as Transport<RoleServer>>::name(),
            "robust-stdio"
        );
    }
}

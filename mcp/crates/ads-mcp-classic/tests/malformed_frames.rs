//! Explicit --hardened framing: malformed lines receive errors and preserve the
//! session; oversized input is rejected with bounded buffering. Native default
//! stream closure is checked separately by verify_protocol_matrix.py. These tests
//! drive the real binary with a hand-written peer, without a client library that
//! could normalize malformed input for us.

use serde_json::{json, Value};
use std::process::Stdio;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};

const BIN: &str = env!("CARGO_BIN_EXE_ads-mcp-classic");

#[tokio::test]
async fn an_oversized_unterminated_frame_is_rejected_with_bounded_input() {
    let mut peer = Peer::start().await;
    peer.stdin
        .write_all(&vec![b'x'; 4 * 1024 * 1024 + 1])
        .await
        .unwrap();
    let reply = peer.read_line().await.expect("size rejection is answered");
    let reply: Value = serde_json::from_str(&reply).unwrap();
    assert_eq!(reply["error"]["code"], -32600);
    assert!(reply["error"]["message"]
        .as_str()
        .unwrap()
        .contains("4 MiB"));
    tokio::time::timeout(std::time::Duration::from_secs(5), peer.child.wait())
        .await
        .expect("oversized input closes the session")
        .unwrap();
}

struct Peer {
    child: Child,
    stdin: ChildStdin,
    lines: tokio::io::Lines<BufReader<ChildStdout>>,
}

impl Peer {
    /// Spawn the server and complete the `initialize` handshake.
    async fn start() -> Self {
        let mut child = Command::new(BIN)
            .arg("--no-docs")
            .arg("--hardened")
            .env("ADS_MCP_CLASSIC_LOG", "error")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .expect("binary spawns");
        let stdin = child.stdin.take().expect("stdin piped");
        let stdout = child.stdout.take().expect("stdout piped");
        let mut peer = Self {
            child,
            stdin,
            lines: BufReader::new(stdout).lines(),
        };
        peer.send(&json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": { "name": "malformed-frames", "version": "1" }
            }
        }))
        .await;
        let reply = peer.read_line().await.expect("initialize is answered");
        assert!(
            reply.contains("\"result\""),
            "handshake must succeed before we test anything: {reply}"
        );
        peer.send(&json!({"jsonrpc":"2.0","method":"notifications/initialized"}))
            .await;
        peer
    }

    async fn send(&mut self, value: &Value) {
        self.stdin
            .write_all(value.to_string().as_bytes())
            .await
            .unwrap();
        self.stdin.write_all(b"\n").await.unwrap();
        self.stdin.flush().await.unwrap();
    }

    /// Send raw bytes as one line — the point of the exercise is to send things that are not
    /// valid JSON-RPC, which `send` cannot express.
    async fn send_raw(&mut self, raw: &str) {
        self.stdin.write_all(raw.as_bytes()).await.unwrap();
        self.stdin.write_all(b"\n").await.unwrap();
        self.stdin.flush().await.unwrap();
    }

    async fn read_line(&mut self) -> Option<String> {
        tokio::time::timeout(std::time::Duration::from_secs(15), self.lines.next_line())
            .await
            .ok()?
            .ok()
            .flatten()
    }

    async fn ping(&mut self, id: i64) -> Option<String> {
        self.send(&json!({"jsonrpc":"2.0","id":id,"method":"ping"}))
            .await;
        self.read_line().await
    }

    async fn alive(&mut self) -> bool {
        !matches!(self.child.try_wait(), Ok(Some(_)))
    }
}

/// The core contract: a bad line is *answered*, and the session is still there afterwards.
///
/// `expected_code`/`expected_id` are what JSON-RPC prescribes for that line: text that is not JSON
/// at all gets `-32700` with `id: null`; JSON that merely is not a valid message gets `-32600`
/// against the id the host is waiting on — replying `id: null` to a client blocked on id 9 is a
/// hang wearing a reply.
async fn assert_bad_line_is_answered(raw: &str, expected_code: i64, expected_id: Value) {
    let mut peer = Peer::start().await;
    peer.send_raw(raw).await;
    let reply = peer
        .read_line()
        .await
        .unwrap_or_else(|| panic!("{raw:?}: a malformed line must still get a reply"));
    let v: Value = serde_json::from_str(&reply)
        .unwrap_or_else(|e| panic!("{raw:?}: stdout must stay pure JSON: {e}: {reply}"));
    assert_eq!(
        v["error"]["code"], expected_code,
        "{raw:?}: expected {expected_code}, got {v}"
    );
    assert_eq!(v["id"], expected_id, "{raw:?}: wrong id in {v}");
    assert!(
        !reply.contains("this is not json") && !reply.contains(raw),
        "{raw:?}: the offending bytes must not be echoed back to the client"
    );
    let ping = peer
        .ping(7)
        .await
        .unwrap_or_else(|| panic!("{raw:?}: the session died behind the bad line"));
    assert!(
        ping.contains("\"result\""),
        "{raw:?}: ping should still work, got {ping}"
    );
    assert!(peer.alive().await, "{raw:?}: process exited");
}

#[tokio::test]
async fn garbage_is_answered_and_the_session_survives() {
    assert_bad_line_is_answered("this is not json", -32700, Value::Null).await;
}

#[tokio::test]
async fn a_json_rpc_1_0_message_is_answered_against_its_own_id() {
    assert_bad_line_is_answered(
        r#"{"jsonrpc":"1.0","id":9,"method":"ping"}"#,
        -32600,
        json!(9),
    )
    .await;
}

#[tokio::test]
async fn a_missing_json_rpc_field_is_answered() {
    // Whichever layer ends up owning this case, the host must not be left without a reply to the
    // request it actually sent.
    let mut peer = Peer::start().await;
    peer.send_raw(r#"{"id":91,"method":"ping"}"#).await;
    let reply = peer
        .read_line()
        .await
        .unwrap_or_else(|| panic!("a request without `jsonrpc` must still be answered"));
    let v: Value = serde_json::from_str(&reply).expect("stdout stays pure JSON");
    assert!(v["error"].is_object(), "expected an error reply, got {v}");
    assert_eq!(v["id"], json!(91), "the reply must answer the request sent");
    assert!(peer.alive().await, "process exited");
}

#[tokio::test]
async fn a_batch_array_is_answered() {
    // JSON-RPC 2.0 batches are not supported by this server (nor by stock); "not supported" has to
    // be a reply, not a vanished session. A batch has no single id, so it is answered as id: null.
    assert_bad_line_is_answered(
        r#"[{"jsonrpc":"2.0","id":1,"method":"ping"}]"#,
        -32700,
        Value::Null,
    )
    .await;
}

#[tokio::test]
async fn params_of_the_wrong_shape_are_answered_against_their_own_id() {
    assert_bad_line_is_answered(
        r#"{"jsonrpc":"2.0","id":"nine","method":"tools/list","params":[1,2]}"#,
        -32600,
        json!("nine"),
    )
    .await;
}

#[tokio::test]
async fn a_truncated_object_is_answered() {
    assert_bad_line_is_answered(r#"{"jsonrpc":"2.0","id":9,"meth"#, -32700, Value::Null).await;
}

/// Stray newlines are not messages. Answering them would turn every host that pads its output into
/// a stream of parse errors, so the deliberate choice is to ignore them — but ignoring must not
/// cost us the session either.
#[tokio::test]
async fn blank_lines_are_ignored_and_the_session_survives() {
    let mut peer = Peer::start().await;
    peer.send_raw("").await;
    peer.send_raw("   ").await;
    let ping = peer
        .ping(11)
        .await
        .expect("blank lines must not disturb the session");
    assert!(ping.contains("\"result\""), "{ping}");
    assert!(
        ping.contains("\"id\":11"),
        "and not be mistaken for a reply: {ping}"
    );
}

/// Regression for the `preview()` byte-slice panic: `validate_args` renders the offending value in
/// an error message, so any client could panic the request task by putting a multi-byte string
/// where a typed parameter was expected — and because the panic unwound the task, the call never
/// received any response at all.
#[tokio::test]
async fn a_multi_byte_argument_gets_an_error_and_not_a_hang() {
    let mut peer = Peer::start().await;
    let evil = format!("a{}", "😀".repeat(200));
    peer.send(&json!({
        "jsonrpc": "2.0",
        "id": 21,
        "method": "tools/call",
        "params": { "name": "connect_session", "arguments": { "session_id": evil } }
    }))
    .await;
    let reply = peer
        .read_line()
        .await
        .expect("the call must be answered, not swallowed by a panic");
    let v: Value = serde_json::from_str(&reply).expect("stdout stays pure JSON");
    assert!(
        v["error"].is_object() || v["result"]["isError"] == json!(true),
        "must be reported as a failure: {v}"
    );
    let ping = peer
        .ping(22)
        .await
        .expect("session must survive a hostile argument");
    assert!(ping.contains("\"result\""), "{ping}");
    assert!(
        peer.alive().await,
        "process exited after a hostile argument"
    );
}

/// The same class of input against every typed parameter, so the fix cannot be a special case for
/// one field.
#[tokio::test]
async fn every_typed_parameter_survives_multi_byte_input() {
    let evil = "é".repeat(300);
    let cases: &[(&str, Value)] = &[
        ("connect_session", json!({"session_id": evil})),
        ("execute_python", json!({"code": evil})),
        ("search_docs", json!({"query": evil})),
        ("get_docs", json!({"path": evil})),
    ];
    let mut peer = Peer::start().await;
    for (name, args) in cases {
        peer.send(&json!({
            "jsonrpc": "2.0", "id": 30, "method": "tools/call",
            "params": { "name": name, "arguments": args }
        }))
        .await;
        let reply = peer
            .read_line()
            .await
            .unwrap_or_else(|| panic!("{name}: no reply for a multi-byte argument"));
        assert!(
            reply.contains("\"result\"") || reply.contains("\"error\""),
            "{name}: expected a JSON-RPC reply, got {reply}"
        );
    }
    assert!(peer.alive().await, "process exited");
}
